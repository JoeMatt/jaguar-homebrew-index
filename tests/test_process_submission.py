import json
import os
import sys
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
os.environ["JHI_TODAY"] = "2026-12-16"

import process_submission as ps  # noqa: E402

SHA = "ab" * 32


@dataclass
class Result:
    ok: bool
    method: str = "issue-author"
    detail: str = "issue author owns the repository"
    needs_maintainer: bool = False


@dataclass
class Finding:
    level: str
    path: str
    message: str


def platform_of(url):
    host = urlparse(url).hostname or ""
    for name, suffix in (("github", "github.com"), ("codeberg", "codeberg.org"), ("itch", "itch.io"), ("patreon", "patreon.com")):
        if host == suffix or host.endswith("." + suffix):
            return name
    return "url"


def make_deps(ok=True, errors=(), findings=(), in_scope=True, calls=None):
    calls = calls if calls is not None else {}

    def verify(account, *, token, issue_author=None, attestation_token=None):
        calls["verify"] = {"account": account, "token": token, "issue_author": issue_author, "attestation": attestation_token}
        return Result(ok) if ok else Result(False, "none", "token file not found")

    def sha256_stream(url):
        calls.setdefault("sha", []).append(url)
        return SHA, 2097152

    return ps.Deps(verify=verify, sha256_stream=sha256_stream,
                   check_entry=lambda entry, publisher=None: list(findings),
                   validate_entry=lambda entry, publishers=None: list(errors),
                   platform_of=platform_of, url_in_scope=lambda url, pub: in_scope)


def body(**over):
    f = {
        "Publisher display name": "Jane Coder", "Title": "Star Raid", "One-line summary": "A shooter.",
        "Description": "Longer text.\n\nSecond paragraph.", "Kind": "game", "Status": "released", "License": "MIT",
        "Project URL": "https://github.com/janecoder/star-raid", "Release version": "1.0.0", "Release date": "2026-12-01",
        "Assets": "ntsc | NTSC ROM | https://github.com/janecoder/star-raid/releases/download/v1.0.0/star-raid.j64\n"
                  "cd | CD image | https://janecoder.itch.io/star-raid",
        "Media": "- [x] rom (cartridge ROM)\n- [ ] cd (Jaguar CD image)", "Provenance": "original", "Port of": "_No response_",
        "AI assistance": "none", "Patreon attestation": "_No response_",
        "Other licence": "_No response_", "Tested on": "Both",
        "Content rules": "- [x] Contains no Atari BIOS or boot ROM code\n"
                         "- [x] Contains no data from commercial games (no ripped graphics, sound or code)",
        "Benchmarks": "- [ ] OK to run my free ROM headless in CI to publish benchmark numbers (downloaded, run, discarded; never re-hosted)",
        "Confirmations": "- [x] I am the author or publish this with the author's permission\n"
                         "- [x] I understand the index only links to files I host and I can remove my entry at any time",
    }
    f.update(over)
    return "\n\n".join(f"### {k}\n\n{v}" for k, v in f.items()) + "\n"


RELEASE_BODY = ("### Entry id\n\njane-coder/star-raid\n\n### Release version\n\n{version}\n\n### Release date\n\n2026-12-10\n\n"
                "### Release notes\n\nBug fixes.\n\n### Assets\n\n"
                "pal | PAL ROM | https://github.com/janecoder/star-raid/releases/download/v1.1.0/star-raid-pal.j64 | " + SHA + "\n")


class SubmissionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "publishers").mkdir()
        (self.root / "entries").mkdir()
        self.addCleanup(self._tmp.cleanup)

    def run_new(self, text=None, author="janecoder", **kw):
        deps = kw.pop("deps", None) or make_deps()
        return ps.process(text or body(), 7, author, root=self.root, deps=deps, **kw)

    def load(self, rel):
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def test_new_entry_writes_publisher_and_entry(self):
        calls = {}
        out = self.run_new(deps=make_deps(calls=calls))
        self.assertEqual(out.status, "ok", out.report)
        self.assertEqual(out.branch, "submission/issue-7")
        self.assertEqual(out.paths, ["publishers/jane-coder.json", "entries/jane-coder/star-raid.json"])
        self.assertIn("Star Raid", out.title)
        self.assertEqual(calls["verify"]["token"], "jhi-verify-7")
        self.assertEqual(calls["verify"]["issue_author"], "janecoder")
        self.assertEqual(calls["verify"]["account"]["platform"], "github")
        self.assertEqual(calls["verify"]["account"]["account"], "janecoder")
        pub = self.load("publishers/jane-coder.json")
        proof = pub["accounts"][0]["proof"]
        self.assertEqual((proof["method"], proof["status"], proof["token"], proof["issue"], proof["verifiedAt"]),
                         ("issue-author", "verified", "jhi-verify-7", 7, "2026-12-16"))
        entry = self.load("entries/jane-coder/star-raid.json")
        self.assertEqual(entry["id"], "jane-coder/star-raid")
        self.assertEqual(entry["hardware"]["media"], ["rom"])
        self.assertEqual(entry["provenance"]["portOf"], "")
        direct, page = entry["releases"][0]["assets"]
        self.assertEqual((direct["direct"], direct["format"], direct["sha256"], direct["fileSize"]), (True, "j64", SHA, 2097152))
        self.assertFalse(page["direct"])
        self.assertNotIn("sha256", page)
        self.assertEqual(len(calls["sha"]), 1)
        for section in ("### Verified", "### Needs a human look", "### Findings"):
            self.assertIn(section, out.report)
        self.assertIn("New publisher", out.report)

    def test_unverified_needs_info_and_writes_nothing(self):
        out = self.run_new(deps=make_deps(ok=False), author="someone-else")
        self.assertEqual(out.status, "needs-info")
        self.assertIn("jhi-verify-7", out.report)
        self.assertIn(".jaguar-homebrew-index", out.report)
        self.assertIn("/verify", out.report)
        self.assertEqual(out.paths, [])
        self.assertEqual(list(self.root.rglob("*.json")), [])

    def test_maintainer_approval_forces_method(self):
        calls = {}
        out = self.run_new(deps=make_deps(ok=False, calls=calls), author="someone-else", approved_by="maint")
        self.assertEqual(out.status, "ok", out.report)
        self.assertNotIn("verify", calls)
        self.assertEqual(self.load("publishers/jane-coder.json")["accounts"][0]["proof"]["method"], "maintainer")

    def test_validation_errors_reject_and_roll_back(self):
        out = self.run_new(deps=make_deps(errors=["releases[0].assets[0]: sha256 required"]))
        self.assertEqual(out.status, "rejected")
        self.assertIn("sha256 required", out.report)
        self.assertEqual(list(self.root.rglob("*.json")), [])
        self.assertFalse((self.root / "entries" / "jane-coder").exists())

    def test_human_look_flags_and_findings(self):
        text = body(Provenance="port", **{"Port of": "Some DOS game", "AI assistance": "some",
                    "Assets": "ntsc | ROM | https://files.example.net/star-raid.j64\npatron | Early build | https://www.patreon.com/posts/123 | | patron"})
        out = self.run_new(text, deps=make_deps(in_scope=False, findings=[Finding("warning", "releases[0].assets[0]", "slow host")]))
        self.assertEqual(out.status, "ok", out.report)
        for needle in ("Out-of-scope", "Patron asset", "Provenance is", "AI assistance", "slow host"):
            self.assertIn(needle, out.report)

    def test_hostile_text_is_quoted_in_report(self):
        out = self.run_new(body(**{"Publisher display name": "Jane @everyone [x](https://evil.example)"}), deps=make_deps(ok=False))
        self.assertNotIn("[x](https://evil.example)", out.report.replace("`Jane @everyone [x](https://evil.example)`", ""))

    def test_bad_form_values_need_info(self):
        out = self.run_new(body(Kind="rm -rf", **{"Project URL": "http://insecure.example/x",
                                                  "Confirmations": "- [ ] I am the author\n- [ ] I understand"}))
        self.assertEqual(out.status, "needs-info")
        self.assertIn("Kind", out.report)
        self.assertIn("Project URL", out.report)
        self.assertIn("confirmation", out.report)

    def test_new_fields_are_mapped(self):
        out = self.run_new()
        entry = self.load("entries/jane-coder/star-raid.json")
        self.assertEqual((entry["license"], entry["testedOn"], entry["allowBenchmark"]), ("MIT", ["hardware", "emulator"], False))
        cases = (("Freeware (free to download, all rights reserved)", "", "Real Jaguar", "freeware", ["hardware"]),
                 ("Proprietary (paid or closed)", "", "Emulator", "proprietary", ["emulator"]),
                 ("Other", "Zlib", "Not tested yet", "Zlib", []))
        for n, (picked, other, tested, want, want_tested) in enumerate(cases):
            text = body(Title=f"Game {n}", License=picked, **{
                "Other licence": other or "_No response_", "Tested on": tested,
                "Benchmarks": "- [x] OK to run my free ROM headless in CI to publish benchmark numbers"})
            out = self.run_new(text)
            self.assertEqual(out.status, "ok", out.report)
            entry = self.load(f"entries/jane-coder/game-{n}.json")
            self.assertEqual((entry["license"], entry["testedOn"], entry["allowBenchmark"]), (want, want_tested, True))

    def test_patch_submission_is_mapped(self):
        self.assertEqual(self.load_after_new()["distribution"], "full-rom")
        text = body(Title="Flag EVO", Kind="hack", Provenance="hack", Distribution="Patch",
                    **{"Base ROM": "Checkered Flag (World)", "Base ROM CRC32": "0123ABCD", "Port of": "Checkered Flag (Atari)",
                       "Assets": "patch | BPS patch | https://github.com/janecoder/flag-evo/releases/download/v1/flag-evo.bps | " + SHA})
        out = self.run_new(text)
        self.assertEqual(out.status, "ok", out.report)
        entry = self.load("entries/jane-coder/flag-evo.json")
        self.assertEqual((entry["distribution"], entry["patchBase"]), ("patch", {"title": "Checkered Flag (World)", "crc32": "0123abcd"}))
        self.assertIn("Patch for", out.report)

    def test_patch_needs_base_rom_and_patch_format(self):
        out = self.run_new(body(Title="No Base", Distribution="Patch"))
        self.assertEqual(out.status, "needs-info")
        self.assertIn("Base ROM", out.report)
        out = self.run_new(body(Title="Rom Patch", Kind="hack", Provenance="hack", Distribution="Patch",
                                **{"Base ROM": "Some Game (World)"}))
        self.assertNotEqual(out.status, "ok")
        self.assertIn("a patch entry links only patch files", out.report)

    def load_after_new(self):
        self.assertEqual(self.run_new().status, "ok")
        return self.load("entries/jane-coder/star-raid.json")

    def test_content_rules_and_other_licence_need_info(self):
        out = self.run_new(body(License="Other", **{
            "Tested on": "On the moon",
            "Content rules": "- [x] Contains no Atari BIOS or boot ROM code\n- [ ] Contains no data from commercial games"}))
        self.assertEqual(out.status, "needs-info")
        self.assertIn("Contains no data from commercial games", out.report)
        self.assertNotIn("Atari BIOS", out.report)
        self.assertIn("Other licence", out.report)
        self.assertIn("Tested on", out.report)
        out = self.run_new(body(**{"Content rules": "_No response_"}))
        self.assertEqual(out.status, "needs-info")
        self.assertIn("Contains no Atari BIOS or boot ROM code", out.report)
        self.assertEqual(list(self.root.rglob("*.json")), [])

    def test_existing_publisher_matched_by_issue_author(self):
        self.run_new()
        out = self.run_new(body(Title="Second Game", **{"Publisher display name": "Totally Different"}))
        self.assertEqual(out.status, "ok", out.report)
        self.assertEqual(out.paths, ["entries/jane-coder/second-game.json"])
        self.assertEqual(len(self.load("publishers/jane-coder.json")["accounts"]), 1)

    def test_name_squatting_on_existing_publisher_is_stopped(self):
        self.run_new()
        text = body(Title="Fake Game", **{"Project URL": "https://github.com/mallory/fake"})
        out = self.run_new(text, author="mallory")
        self.assertEqual(out.status, "needs-info")
        self.assertIn("already used", out.report)
        self.assertFalse((self.root / "entries" / "jane-coder" / "fake-game.json").exists())

    def test_duplicate_entry_points_to_release_form(self):
        self.run_new()
        out = self.run_new()
        self.assertEqual(out.status, "needs-info")
        self.assertIn("Add a release", out.report)

    def test_add_release_prepends(self):
        self.run_new()
        out = ps.process(RELEASE_BODY.format(version="1.1.0"), 9, "JaneCoder", root=self.root, deps=make_deps())
        self.assertEqual(out.status, "ok", out.report)
        self.assertEqual(out.paths, ["entries/jane-coder/star-raid.json"])
        entry = self.load("entries/jane-coder/star-raid.json")
        self.assertEqual([r["version"] for r in entry["releases"]], ["1.1.0", "1.0.0"])
        self.assertEqual(entry["releases"][0]["assets"][0]["sha256"], SHA)
        self.assertEqual(entry["releases"][0]["notes"], "Bug fixes.")

    def test_add_release_rejects_duplicate_version(self):
        self.run_new()
        out = ps.process(RELEASE_BODY.format(version="1.0.0"), 9, "janecoder", root=self.root, deps=make_deps())
        self.assertEqual(out.status, "rejected")
        self.assertEqual(len(self.load("entries/jane-coder/star-raid.json")["releases"]), 1)

    def test_add_release_requires_owner(self):
        self.run_new()
        out = ps.process(RELEASE_BODY.format(version="1.1.0"), 9, "mallory", root=self.root, deps=make_deps())
        self.assertEqual(out.status, "needs-info")
        self.assertEqual(len(self.load("entries/jane-coder/star-raid.json")["releases"]), 1)

    def test_add_release_rolls_back_on_validation_error(self):
        self.run_new()
        before = (self.root / "entries/jane-coder/star-raid.json").read_text(encoding="utf-8")
        out = ps.process(RELEASE_BODY.format(version="1.1.0"), 9, "janecoder", root=self.root, deps=make_deps(errors=["bad"]))
        self.assertEqual(out.status, "rejected")
        self.assertEqual((self.root / "entries/jane-coder/star-raid.json").read_text(encoding="utf-8"), before)

    def test_entry_id_cannot_escape_the_tree(self):
        text = RELEASE_BODY.format(version="1.1.0").replace("jane-coder/star-raid", "../../etc/passwd")
        out = ps.process(text, 9, "janecoder", root=self.root, deps=make_deps())
        self.assertEqual(out.status, "needs-info")

    def test_account_from_url(self):
        cases = {
            "https://github.com/JaneCoder/star-raid": ("github", "JaneCoder", "https://github.com/JaneCoder"),
            "https://janecoder.itch.io/star-raid": ("itch", "janecoder", "https://janecoder.itch.io"),
            "https://www.patreon.com/c/JaneCoder": ("patreon", "janecoder", "https://www.patreon.com/JaneCoder"),
            "https://jane.example/games/": ("url", "jane.example", "https://jane.example"),
        }
        for url, (platform, name, home) in cases.items():
            acc = ps.account_from_url(url, platform_of)
            self.assertEqual((acc["platform"], acc["account"], acc["url"], acc["location"]), (platform, name, home, url))
        for bad in ("http://github.com/a/b", "javascript:alert(1)", "https://github.com/", ""):
            self.assertIsNone(ps.account_from_url(bad, platform_of))


if __name__ == "__main__":
    unittest.main()
