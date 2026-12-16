import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import recheck  # noqa: E402
from polite_http import Response  # noqa: E402

SHA = "c" * 64
ROM = "https://github.com/dev/game/releases/download/v1/game.j64"
RAW = "https://raw.githubusercontent.com/dev/game/HEAD/.jaguar-homebrew-index"


def proof(method, location, **extra):
    base = {"method": method, "location": location, "token": "jhi-verify-3", "issue": 3,
            "verifiedAt": "2026-01-01", "lastCheckedAt": "2026-01-01", "status": "verified", "failCount": 0}
    base.update(extra)
    return base


class RecheckTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"JHI_TODAY": "2026-12-16"})
        env.start()
        self.addCleanup(env.stop)
        self.write("publishers/dev.json", {"slug": "dev", "accounts": [
            {"platform": "github", "account": "dev", "url": "https://github.com/dev",
             "proof": proof("repo-file", "https://github.com/dev/game")},
            {"platform": "patreon", "account": "dev", "url": "https://www.patreon.com/dev", "proof": proof("oauth", "")},
        ]})
        self.write("entries/dev/game.json", {"id": "dev/game", "publisher": "dev", "homepageURL": "",
                                             "releases": [{"version": "1", "assets": [
                                                 {"downloadURL": ROM, "direct": True, "sha256": SHA, "fileSize": 4}]}]})
        self.write("blocklist.json", {"publishers": [], "hosts": [], "entries": []})

    def write(self, rel, obj):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj), encoding="utf-8")

    def read(self, rel):
        return json.loads((self.root / rel).read_text(encoding="utf-8"))

    def run_once(self, token_present=True, rom_status=200, digest=SHA):
        def fetch(url, **kwargs):
            if url == RAW:
                return Response(200 if token_present else 404, {}, b"jhi-verify-3\n" if token_present else b"", url)
            return Response(rom_status if url == ROM else 200, {}, b"", url)
        return recheck.recheck(self.root, fetch=fetch, sha256_stream=lambda url, **kw: (digest, 4))

    def test_all_good(self):
        out = self.run_once()
        self.assertEqual(out["failures"], 0)
        health = self.read("link-health.json")
        self.assertEqual(health["checkedAt"], "2026-12-16T00:00:00Z")
        self.assertEqual(health["entries"], {"dev/game": []})
        self.assertEqual(health["proofs"]["dev:github:dev"]["ok"], True)
        self.assertEqual(health["proofs"]["dev:patreon:dev"], {"ok": True, "detail": "not recheckable"})
        accounts = self.read("publishers/dev.json")["accounts"]
        self.assertEqual(accounts[0]["proof"]["lastCheckedAt"], "2026-12-16")
        self.assertEqual(accounts[1]["proof"]["lastCheckedAt"], "2026-01-01")  # point-in-time proof untouched
        self.assertTrue(out["changed"])
        self.assertFalse(self.run_once()["changed"])  # same day, same result: nothing to commit

    def test_three_failures_flip_to_failing_and_recover(self):
        for expected_count, expected_status in ((1, "verified"), (2, "verified"), (3, "failing")):
            out = self.run_once(token_present=False)
            p = self.read("publishers/dev.json")["accounts"][0]["proof"]
            self.assertEqual((p["failCount"], p["status"]), (expected_count, expected_status))
        self.assertGreaterEqual(out["failures"], 1)
        self.assertIn("dev:github:dev", out["report"])
        # the failing account no longer puts the ROM in scope -> reviewer warning, not an error
        self.assertEqual([f["level"] for f in self.read("link-health.json")["entries"]["dev/game"]], ["warning"])
        self.run_once()
        p = self.read("publishers/dev.json")["accounts"][0]["proof"]
        self.assertEqual((p["failCount"], p["status"]), (0, "verified"))
        self.assertEqual(len(self.read("publishers/dev.json")["accounts"]), 2)  # never deletes data

    def test_entry_errors_are_recorded(self):
        out = self.run_once(digest="d" * 64)
        self.assertEqual(out["failures"], 1)
        found = self.read("link-health.json")["entries"]["dev/game"]
        self.assertEqual([(f["level"], f["path"]) for f in found], [("error", "releases[0].assets[0].sha256")])
        out = self.run_once(rom_status=404)
        self.assertIn("404", out["report"])

    def test_main_writes_outputs(self):
        gh_out, report = self.root / "gh.out", self.root / "report.md"
        result = {"health": {}, "failures": 2, "changed": True, "report": "# Nightly recheck\n"}
        with mock.patch.object(recheck, "recheck", return_value=result) as fn, \
                mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(gh_out)}), \
                mock.patch("builtins.print"):
            self.assertEqual(recheck.main(["--report", str(report), "--no-checksums"]), 0)
        fn.assert_called_once_with(verify_checksums=False)
        self.assertEqual(gh_out.read_text(), "failures=2\nchanged=true\n")
        self.assertTrue(report.read_text().startswith("# Nightly recheck"))


if __name__ == "__main__":
    unittest.main()
