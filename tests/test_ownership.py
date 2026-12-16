import os
import sys
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import ownership  # noqa: E402
import polite_http  # noqa: E402
from polite_http import FetchError, Response  # noqa: E402

TOKEN = "jhi-verify-7"


def fake_fetch(pages):
    """pages: url -> (status, text) | Exception. Unknown URLs are 404. Records calls in .calls."""
    def fetch(url, **kwargs):
        fetch.calls.append(url)
        hit = pages.get(url, (404, ""))
        if isinstance(hit, Exception):
            raise hit
        return Response(status=hit[0], headers={}, body=hit[1].encode(), url=url)
    fetch.calls = []
    return fetch


def gh(location="https://github.com/Dev/game", account="dev"):
    return {"platform": "github", "account": account, "url": "https://github.com/dev", "location": location}


RAW = "https://raw.githubusercontent.com/Dev/game/HEAD/.jaguar-homebrew-index"


class PoliteUrlTests(unittest.TestCase):
    def test_public_https_only(self):
        for good in ("https://example.com/a", "https://example.com:443/a", "https://a.b.itch.io"):
            self.assertTrue(polite_http.is_public_https_url(good), good)
        for bad in ("http://example.com", "https://example.com:8443/", "https://user:pw@example.com/",
                    "https://user@example.com/", "https://127.0.0.1/", "https://[::1]/", "https://2130706433/",
                    "https://0x7f.0.0.1/", "https://localhost/", "https://box.local/", "https://svc.internal/",
                    "https://nas.lan/", "https://intranet/", "ftp://example.com", "", None, "https://exa mple.com/",
                    "https://169.254.169.254/latest"):
            self.assertFalse(polite_http.is_public_https_url(bad), bad)

    def test_fetch_refuses_disallowed_url_without_network(self):
        with self.assertRaises(FetchError):
            polite_http.fetch("http://example.com/")
        with self.assertRaises(FetchError):
            polite_http.sha256_stream("https://10.0.0.1/file")


class GithubTests(unittest.TestCase):
    def test_issue_author_is_owner(self):
        fetch = fake_fetch({})
        r = ownership.verify(gh(), token=TOKEN, issue_author="DEV", fetch=fetch)
        self.assertTrue(r.ok)
        self.assertEqual(r.method, "issue-author")
        self.assertEqual(fetch.calls, [])

    def test_public_org_member(self):
        fetch = fake_fetch({"https://api.github.com/orgs/Dev/public_members/alice": (204, "")})
        r = ownership.verify(gh(), token=TOKEN, issue_author="alice", fetch=fetch)
        self.assertEqual((r.ok, r.method), (True, "issue-author"))

    def test_repo_file(self):
        fetch = fake_fetch({RAW: (200, f"hello\n{TOKEN}\n")})
        r = ownership.verify(gh(), token=TOKEN, issue_author="mallory", fetch=fetch)
        self.assertEqual((r.ok, r.method), (True, "repo-file"))

    def test_whole_token_only(self):
        fetch = fake_fetch({RAW: (200, "jhi-verify-71 xjhi-verify-7 jhi-verify-7-b")})
        r = ownership.verify(gh(), token=TOKEN, fetch=fetch)
        self.assertFalse(r.ok)
        self.assertFalse(r.needs_maintainer)
        self.assertIn(TOKEN, r.detail)

    def test_missing_file_and_wrong_owner(self):
        r = ownership.verify(gh(), token=TOKEN, fetch=fake_fetch({}))
        self.assertEqual((r.ok, r.method), (False, "repo-file"))
        r = ownership.verify(gh(location="https://github.com/other/game"), token=TOKEN, issue_author="other",
                             fetch=fake_fetch({}))
        self.assertFalse(r.ok)
        r = ownership.verify(gh(location="https://evil.example/dev/game"), token=TOKEN, fetch=fake_fetch({}))
        self.assertFalse(r.ok)

    def test_network_error_needs_maintainer(self):
        r = ownership.verify(gh(), token=TOKEN, fetch=fake_fetch({RAW: FetchError("boom")}))
        self.assertFalse(r.ok)
        self.assertTrue(r.needs_maintainer)


class OtherPlatformTests(unittest.TestCase):
    def test_codeberg(self):
        acct = {"platform": "codeberg", "account": "dev", "url": "https://codeberg.org/dev",
                "location": "https://codeberg.org/dev/game"}
        pages = {"https://codeberg.org/api/v1/repos/dev/game": (200, '{"default_branch": "trunk"}'),
                 "https://codeberg.org/dev/game/raw/branch/trunk/.jaguar-homebrew-index": (200, TOKEN)}
        r = ownership.verify(acct, token=TOKEN, fetch=fake_fetch(pages))
        self.assertEqual((r.ok, r.method), (True, "repo-file"))
        self.assertFalse(ownership.verify(acct, token="jhi-verify-8", fetch=fake_fetch(pages)).ok)

    def test_itch(self):
        acct = {"platform": "itch", "account": "dev", "url": "https://dev.itch.io",
                "location": "https://dev.itch.io/game"}
        r = ownership.verify(acct, token=TOKEN, fetch=fake_fetch({"https://dev.itch.io/game": (200, f"<p>{TOKEN}</p>")}))
        self.assertEqual((r.ok, r.method), (True, "page-token"))
        r = ownership.verify(acct, token=TOKEN, fetch=fake_fetch({"https://dev.itch.io/game": (403, "bot wall")}))
        self.assertEqual((r.ok, r.needs_maintainer), (False, True))
        acct["location"] = "https://other.itch.io/game"
        self.assertFalse(ownership.verify(acct, token=TOKEN, fetch=fake_fetch({})).ok)

    def test_well_known(self):
        acct = {"platform": "url", "account": "jag.example.com", "url": "https://jag.example.com"}
        url = "https://jag.example.com/.well-known/jaguar-homebrew-index.txt"
        r = ownership.verify(acct, token=TOKEN, fetch=fake_fetch({url: (200, TOKEN + "\n")}))
        self.assertEqual((r.ok, r.method), (True, "well-known"))
        bad = {"platform": "url", "account": "127.0.0.1", "url": "https://127.0.0.1"}
        fetch = fake_fetch({})
        self.assertFalse(ownership.verify(bad, token=TOKEN, fetch=fetch).ok)
        self.assertEqual(fetch.calls, [])

    def test_unknown_platform(self):
        r = ownership.verify({"platform": "gitlab", "account": "dev"}, token=TOKEN, fetch=fake_fetch({}))
        self.assertEqual((r.ok, r.needs_maintainer), (False, True))


class PatreonTests(unittest.TestCase):
    ACCT = {"platform": "patreon", "account": "JagDev", "url": "https://www.patreon.com/JagDev"}

    def _stub(self, payload=None, error=None):
        mod = types.ModuleType("attestation")

        class AttestationError(Exception):
            pass

        def verify(token, secret, now=None):
            if error or secret != "s3cret":
                raise AttestationError(error or "bad signature")
            return payload
        mod.AttestationError, mod.verify = AttestationError, verify
        return mock.patch.dict(sys.modules, {"attestation": mod})

    def test_ok(self):
        with self._stub({"platform": "patreon", "account": "jagdev", "issue": 7}):
            r = ownership.verify(self.ACCT, token=TOKEN, attestation_token="jhi1.x.y", env={"ATTESTATION_SECRET": "s3cret"})
        self.assertEqual((r.ok, r.method), (True, "oauth"))

    def test_wrong_issue_account_or_signature(self):
        env = {"ATTESTATION_SECRET": "s3cret"}
        with self._stub({"platform": "patreon", "account": "jagdev", "issue": 70}):
            self.assertFalse(ownership.verify(self.ACCT, token=TOKEN, attestation_token="t", env=env).ok)
        with self._stub({"platform": "patreon", "account": "someone", "issue": 7}):
            self.assertFalse(ownership.verify(self.ACCT, token=TOKEN, attestation_token="t", env=env).ok)
        with self._stub(error="expired"):
            r = ownership.verify(self.ACCT, token=TOKEN, attestation_token="t", env=env)
        self.assertFalse(r.ok)
        self.assertIn("expired", r.detail)

    def test_no_secret_or_no_attestation(self):
        with self._stub({"account": "jagdev", "issue": 7}):
            for kwargs in ({"attestation_token": "t", "env": {}}, {"attestation_token": None, "env": {"ATTESTATION_SECRET": "s3cret"}}):
                r = ownership.verify(self.ACCT, token=TOKEN, **kwargs)
                self.assertEqual((r.ok, r.needs_maintainer), (False, True))


class ScopeTests(unittest.TestCase):
    PUB = {"accounts": [
        {"platform": "github", "account": "Dev", "proof": {"status": "verified"}},
        {"platform": "itch", "account": "dev", "proof": {"status": "verified"}},
        {"platform": "url", "account": "jag.example.com", "proof": {"status": "verified"}},
        {"platform": "patreon", "account": "jagdev", "proof": {"status": "verified"}},
        {"platform": "codeberg", "account": "pending-dev", "proof": {"status": "failing"}},
    ]}

    def test_in_scope(self):
        for url in ("https://github.com/dev/game/releases/download/v1/game.j64",
                    "https://raw.githubusercontent.com/dev/game/main/game.j64", "https://dev.itch.io/game",
                    "https://jag.example.com/files/game.rom", "https://www.patreon.com/jagdev"):
            self.assertTrue(ownership.url_in_scope(url, self.PUB), url)

    def test_out_of_scope(self):
        for url in ("https://github.com/developer/game/a.j64", "https://github.com.evil.example/dev/a.j64",
                    "https://codeberg.org/pending-dev/game/a.j64", "https://evil.itch.io/game",
                    "https://sub.jag.example.com/a.rom", "http://jag.example.com/a.rom", "https://github.com/"):
            self.assertFalse(ownership.url_in_scope(url, self.PUB), url)

    def test_platform_of(self):
        cases = {"https://github.com/a/b": "github", "https://raw.githubusercontent.com/a/b/HEAD/x": "github",
                 "https://codeberg.org/a/b": "codeberg", "https://dev.itch.io/g": "itch",
                 "https://www.patreon.com/dev": "patreon", "https://example.com/x": "url",
                 "https://notgithub.com/a": "url"}
        for url, want in cases.items():
            self.assertEqual(ownership.platform_of(url), want, url)


if __name__ == "__main__":
    unittest.main()
