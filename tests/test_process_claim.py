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

import process_claim as pc  # noqa: E402
import process_submission as ps  # noqa: E402


@dataclass
class Result:
    ok: bool
    method: str
    detail: str
    needs_maintainer: bool = False


def platform_of(url):
    host = urlparse(url).hostname or ""
    for name, suffix in (("github", "github.com"), ("codeberg", "codeberg.org"), ("itch", "itch.io"), ("patreon", "patreon.com")):
        if host == suffix or host.endswith("." + suffix):
            return name
    return "url"


def make_deps(ok_platforms=("github",), errors=(), calls=None):
    calls = calls if calls is not None else []

    def verify(account, *, token, issue_author=None, attestation_token=None):
        calls.append((account["platform"], account["account"], token, attestation_token))
        if account["platform"] in ok_platforms:
            return Result(True, "repo-file" if account["platform"] == "github" else "page-token", "token found")
        return Result(False, "none", "token not found")

    return ps.Deps(verify=verify, sha256_stream=None, check_entry=None, validate_entry=None, platform_of=platform_of,
                   validate_publisher=lambda pub: list(errors))


def body(**over):
    f = {
        "Publisher display name": "Jane Coder",
        "Bio": "I write Jaguar games.\nSince 1994.",
        "Links": "Website | https://jane.example\nhttps://mastodon.example/@jane",
        "Account URLs": "https://github.com/janecoder/star-raid\nhttps://janecoder.itch.io",
        "Patreon attestation": "_No response_",
    }
    f.update(over)
    return "\n\n".join(f"### {k}\n\n{v}" for k, v in f.items()) + "\n"


class ClaimTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "publishers").mkdir()
        self.addCleanup(self._tmp.cleanup)

    def claim(self, text=None, author="janecoder", number=3, **kw):
        deps = kw.pop("deps", None) or make_deps()
        return pc.process(text or body(), number, author, root=self.root, deps=deps, **kw)

    def load(self):
        return json.loads((self.root / "publishers/jane-coder.json").read_text(encoding="utf-8"))

    def test_verified_accounts_kept_unverified_left_out(self):
        calls = []
        out = self.claim(deps=make_deps(calls=calls))
        self.assertEqual(out.status, "ok", out.report)
        self.assertEqual((out.branch, out.paths), ("claim/issue-3", ["publishers/jane-coder.json"]))
        self.assertEqual([c[0] for c in calls], ["github", "itch"])
        self.assertEqual(calls[0][2], "jhi-verify-3")
        pub = self.load()
        self.assertEqual([(a["platform"], a["account"]) for a in pub["accounts"]], [("github", "janecoder")])
        self.assertEqual(pub["accounts"][0]["proof"]["location"], "https://github.com/janecoder/star-raid")
        self.assertEqual(pub["bio"], "I write Jaguar games. Since 1994.")
        self.assertEqual(pub["links"], [{"label": "Website", "url": "https://jane.example"},
                                        {"label": "mastodon.example", "url": "https://mastodon.example/@jane"}])
        self.assertIn("Not verified, left out", out.report)
        self.assertIn("New publisher", out.report)

    def test_nothing_verified_needs_info(self):
        out = self.claim(deps=make_deps(ok_platforms=()))
        self.assertEqual(out.status, "needs-info")
        self.assertIn("jhi-verify-3", out.report)
        self.assertIn("/verify", out.report)
        self.assertFalse((self.root / "publishers/jane-coder.json").exists())

    def test_second_claim_adds_account_to_own_profile(self):
        self.claim()
        out = self.claim(body(**{"Account URLs": "https://janecoder.itch.io", "Bio": "_No response_", "Links": "_No response_"}),
                         number=5, deps=make_deps(ok_platforms=("itch",)))
        self.assertEqual(out.status, "ok", out.report)
        pub = self.load()
        self.assertEqual([a["platform"] for a in pub["accounts"]], ["github", "itch"])
        self.assertEqual(pub["accounts"][1]["proof"]["token"], "jhi-verify-5")
        self.assertEqual(pub["bio"], "I write Jaguar games. Since 1994.")
        self.assertIn("Update publisher", out.title)

    def test_stranger_cannot_extend_existing_profile(self):
        self.claim()
        before = (self.root / "publishers/jane-coder.json").read_text(encoding="utf-8")
        out = self.claim(body(**{"Account URLs": "https://github.com/mallory/x"}), author="mallory", number=6)
        self.assertEqual(out.status, "needs-info")
        self.assertIn("already used", out.report)
        self.assertEqual((self.root / "publishers/jane-coder.json").read_text(encoding="utf-8"), before)

    def test_maintainer_approval(self):
        calls = []
        out = self.claim(deps=make_deps(ok_platforms=(), calls=calls), approved_by="maint")
        self.assertEqual(out.status, "ok", out.report)
        self.assertEqual(calls, [])
        self.assertEqual({a["proof"]["method"] for a in self.load()["accounts"]}, {"maintainer"})
        self.assertIn("approved by maintainer", out.report)

    def test_validation_error_rejects(self):
        out = self.claim(deps=make_deps(errors=["bio too long"]))
        self.assertEqual(out.status, "rejected")
        self.assertIn("bio too long", out.report)
        self.assertFalse((self.root / "publishers/jane-coder.json").exists())

    def test_missing_fields(self):
        out = self.claim(body(**{"Account URLs": "_No response_"}))
        self.assertEqual(out.status, "needs-info")
        self.assertIn("at least one account URL", out.report)

    def test_attestation_is_passed_through(self):
        calls = []
        self.claim(body(**{"Account URLs": "https://www.patreon.com/janecoder", "Patreon attestation": "jhi1.aaa.bbb"}),
                   deps=make_deps(ok_platforms=("patreon",), calls=calls))
        self.assertEqual(calls[0], ("patreon", "janecoder", "jhi-verify-3", "jhi1.aaa.bbb"))


if __name__ == "__main__":
    unittest.main()
