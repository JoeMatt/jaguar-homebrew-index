import copy
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import common  # noqa: E402
import validate  # noqa: E402

EMPTY_BLOCK = {"publishers": [], "hosts": [], "entries": []}


class ValidateTests(unittest.TestCase):
    def setUp(self):
        self.pub = common.load_json(REPO / "publishers" / "example-dev.json")
        self.entry = common.load_json(REPO / "entries" / "example-dev" / "jag-demo.json")
        self.pubs = {"example-dev": self.pub}

    def entry_errors(self, entry, **kwargs):
        kwargs.setdefault("blocklist", EMPTY_BLOCK)
        return validate.validate_entry(entry, self.pubs, **kwargs)

    def assertHasError(self, errors, needle):
        self.assertTrue(any(needle in e for e in errors), f"{needle!r} not in {errors}")

    def test_examples_are_valid(self):
        self.assertEqual(validate.validate_publisher(self.pub, blocklist=EMPTY_BLOCK), [])
        self.assertEqual(self.entry_errors(self.entry, path=REPO / "entries/example-dev/jag-demo.json"), [])
        self.assertEqual(validate.entry_warnings(self.entry), [])

    def test_direct_asset_needs_checksum_and_size(self):
        asset = self.entry["releases"][0]["assets"][0]
        del asset["sha256"], asset["fileSize"]
        errors = self.entry_errors(self.entry)
        self.assertHasError(errors, "releases[0].assets[0]: missing required property 'sha256'")
        self.assertHasError(errors, "releases[0].assets[0]: missing required property 'fileSize'")

    def make_patch(self):
        e = copy.deepcopy(self.entry)
        e.update(kind="hack", distribution="patch", patchBase={"title": "Checkered Flag (World)", "crc32": "0123abcd"})
        e["provenance"]["type"] = "hack"
        for rel in e["releases"]:
            for asset in rel["assets"]:
                asset["format"] = "bps"
        return e

    def test_distribution_defaults_to_full_rom(self):
        self.assertNotIn("distribution", self.entry)
        e = self.make_patch()
        del e["distribution"]
        self.assertHasError(self.entry_errors(e), "must be listed as a patch")

    def test_patch_entry_is_valid(self):
        self.assertEqual(self.entry_errors(self.make_patch()), [])

    def test_patch_needs_base_rom(self):
        e = self.make_patch()
        del e["patchBase"]
        self.assertHasError(self.entry_errors(e), "missing required property 'patchBase'")

    def test_patch_never_links_a_rom(self):
        e = self.make_patch()
        e["releases"][0]["assets"][0]["format"] = "j64"
        self.assertHasError(self.entry_errors(e), "'j64' is not a patch format")

    def test_hack_cannot_be_a_full_rom(self):
        e = self.make_patch()
        e["distribution"] = "full-rom"
        errors = self.entry_errors(e)
        self.assertHasError(errors, "must be listed as a patch")
        self.assertHasError(errors, "only a patch entry names a base ROM")

    def test_bad_base_rom_checksum(self):
        e = self.make_patch()
        e["patchBase"]["crc32"] = "XYZ"
        self.assertTrue(any(err.startswith("patchBase.crc32") for err in self.entry_errors(e)), self.entry_errors(e))

    def test_landing_page_asset_needs_no_checksum(self):
        self.assertNotIn("sha256", self.entry["releases"][0]["assets"][2])
        self.assertEqual(self.entry_errors(self.entry), [])

    def test_bad_enum_url_checksum_and_unknown_property(self):
        self.entry["kind"] = "movie"
        self.entry["homepageURL"] = "http://example.com"
        self.entry["sources"][0]["url"] = "javascript:alert(1)"
        self.entry["releases"][0]["assets"][0]["sha256"] = "ABC"
        self.entry["surprise"] = 1
        errors = self.entry_errors(self.entry)
        self.assertHasError(errors, "kind: \"movie\" is not one of game, demo")
        self.assertHasError(errors, "homepageURL:")
        self.assertHasError(errors, "sources[0].url: 'javascript:alert(1)' must be a valid https:// URL")
        self.assertHasError(errors, "releases[0].assets[0].sha256:")
        self.assertHasError(errors, "unknown property 'surprise'")

    def test_tested_on_and_allow_benchmark(self):
        for tested in ([], ["hardware"], ["emulator", "hardware"]):
            self.entry.update({"testedOn": tested, "allowBenchmark": bool(tested)})
            self.assertEqual(self.entry_errors(self.entry), [], tested)
        self.entry.update({"testedOn": ["hardware", "hardware"], "allowBenchmark": "yes"})
        errors = self.entry_errors(self.entry)
        self.assertHasError(errors, "testedOn")
        self.assertHasError(errors, "allowBenchmark: expected boolean, got str")
        self.entry.update({"testedOn": ["dreamcast"], "allowBenchmark": True})
        self.assertHasError(self.entry_errors(self.entry), 'testedOn[0]: "dreamcast" is not one of hardware, emulator')
        self.entry["testedOn"] = "hardware"
        self.assertHasError(self.entry_errors(self.entry), "testedOn: expected array, got str")

    def test_types_and_length_caps(self):
        self.entry["title"] = "x" * 121
        self.entry["releases"][0]["assets"][0]["fileSize"] = "2097152"
        self.entry["releases"][1]["date"] = "2026-13-45"
        errors = self.entry_errors(self.entry)
        self.assertHasError(errors, "title: must be at most 120 characters")
        self.assertHasError(errors, "fileSize: expected integer, got str")
        self.assertHasError(errors, "releases[1].date:")

    def test_id_and_path_consistency(self):
        entry = copy.deepcopy(self.entry)
        entry["id"] = "example-dev/other"
        self.assertHasError(self.entry_errors(entry), "must equal '<publisher>/<slug>'")
        errors = self.entry_errors(self.entry, path="entries/someone-else/jag-demo.json")
        self.assertHasError(errors, "does not match file path")

    def test_unknown_publisher(self):
        errors = validate.validate_entry(self.entry, {}, blocklist=EMPTY_BLOCK)
        self.assertHasError(errors, "publisher: 'example-dev' has no publishers/example-dev.json")
        self.assertEqual(validate.validate_entry(self.entry, None, blocklist=EMPTY_BLOCK), [])

    def test_duplicate_versions_and_variants(self):
        self.entry["releases"][1]["version"] = "1.1.0"
        self.entry["releases"][0]["assets"][1]["variant"] = "ntsc"
        errors = self.entry_errors(self.entry)
        self.assertHasError(errors, "duplicate release version '1.1.0'")
        self.assertHasError(errors, "duplicate (variant, format) (ntsc, j64)")

    def test_unsorted_releases_is_only_a_warning(self):
        self.entry["releases"].reverse()
        self.assertEqual(self.entry_errors(self.entry), [])
        self.assertEqual(validate.entry_warnings(self.entry), ["releases: not sorted newest first"])

    def test_blocklist(self):
        self.assertHasError(self.entry_errors(self.entry, blocklist={"publishers": ["example-dev"]}), "blocklist")
        self.assertHasError(self.entry_errors(self.entry, blocklist={"entries": ["example-dev/jag-demo"]}), "blocklist")
        errors = self.entry_errors(self.entry, blocklist={"hosts": ["itch.io"]})
        self.assertHasError(errors, "host 'itch.io' is on the blocklist")
        errors = validate.validate_publisher(self.pub, blocklist={"publishers": ["example-dev"]})
        self.assertHasError(errors, "on the blocklist")

    def test_publisher_errors(self):
        self.pub["accounts"][0]["platform"] = "gitlab"
        self.pub["accounts"][1]["proof"]["status"] = "trusted"
        self.pub["links"][0]["url"] = "ftp://example.com"
        del self.pub["displayName"]
        errors = validate.validate_publisher(self.pub, path="publishers/wrong-name.json", blocklist=EMPTY_BLOCK)
        self.assertHasError(errors, "accounts[0].platform:")
        self.assertHasError(errors, "accounts[1].proof.status:")
        self.assertHasError(errors, "links[0].url:")
        self.assertHasError(errors, "missing required property 'displayName'")
        self.assertHasError(errors, "does not match file name")

    def test_cli_on_a_temp_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            common.write_json(root / "publishers" / "example-dev.json", self.pub)
            common.write_json(root / "entries" / "example-dev" / "jag-demo.json", self.entry)
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(validate.main([], root=root), 0)
            self.assertEqual(out.getvalue(), "")
            self.entry["status"] = "finished"
            common.write_json(root / "entries" / "example-dev" / "jag-demo.json", self.entry)
            (root / "entries" / "example-dev" / "broken.json").write_text("{not json", encoding="utf-8")
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(validate.main([], root=root), 1)
            lines = out.getvalue().splitlines()
            self.assertTrue(any(l.startswith("entries/example-dev/jag-demo.json: status:") for l in lines), lines)
            self.assertTrue(any(l.startswith("entries/example-dev/broken.json: cannot read JSON") for l in lines), lines)

    def test_schema_files_are_draft_2020_12(self):
        for name in ("publisher", "entry"):
            schema = json.loads((REPO / "schema" / f"{name}.schema.json").read_text(encoding="utf-8"))
            self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
            self.assertIs(schema["additionalProperties"], False)


if __name__ == "__main__":
    unittest.main()
