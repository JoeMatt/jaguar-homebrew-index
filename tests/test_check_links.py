import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "scripts"))

import check_links  # noqa: E402
import common  # noqa: E402
from polite_http import FetchError, Response  # noqa: E402

SHA = "a" * 64
ROM = "https://github.com/dev/game/releases/download/v1/game.j64"
PAGE = "https://dev.itch.io/game"
PUB = {"slug": "dev", "accounts": [{"platform": "github", "account": "dev", "proof": {"status": "verified"}},
                                   {"platform": "itch", "account": "dev", "proof": {"status": "verified"}}]}


def entry(**asset_overrides):
    rom = {"variant": "ntsc", "format": "j64", "downloadURL": ROM, "direct": True, "access": "free",
           "fileSize": 10, "sha256": SHA}
    rom.update(asset_overrides)
    return {"id": "dev/game", "publisher": "dev", "homepageURL": "https://example.com/game",
            "sources": [{"platform": "itch", "url": PAGE}],
            "releases": [{"version": "1.0", "assets": [rom, {"variant": "cd", "format": "cdi", "downloadURL": PAGE,
                                                               "direct": False, "access": "paid"}]}]}


def fetcher(statuses=None):
    statuses = statuses or {}

    def fetch(url, *, method="GET", **kwargs):
        fetch.calls.append((method, url))
        status = statuses.get((method, url), statuses.get(url, 200))
        if isinstance(status, Exception):
            raise status
        return Response(status=status, headers={}, body=b"", url=url)
    fetch.calls = []
    return fetch


def hasher(digest=SHA, size=10):
    def sha256_stream(url, **kwargs):
        sha256_stream.calls.append(url)
        if isinstance(digest, Exception):
            raise digest
        return digest, size
    sha256_stream.calls = []
    return sha256_stream


def run(e, **kw):
    kw.setdefault("publisher", PUB)
    kw.setdefault("fetch", fetcher())
    kw.setdefault("sha256_stream", hasher())
    with mock.patch.object(common, "load_blocklist", return_value={"publishers": [], "hosts": ["bad.example"], "entries": []}):
        return check_links.check_entry(e, **kw)


class CheckEntryTests(unittest.TestCase):
    def test_clean_entry(self):
        fetch, sha = fetcher(), hasher()
        self.assertEqual(run(entry(), fetch=fetch, sha256_stream=sha), [])
        self.assertEqual(sha.calls, [ROM])  # only direct assets are hashed
        self.assertEqual([u for _, u in fetch.calls].count(PAGE), 1)  # one request per URL

    def test_checksum_and_size_mismatch(self):
        found = run(entry(), sha256_stream=hasher("b" * 64, 11))
        self.assertEqual({(f.level, f.path) for f in found},
                         {("error", "releases[0].assets[0].sha256"), ("error", "releases[0].assets[0].fileSize")})

    def test_no_checksums(self):
        sha = hasher(FetchError("should not be called"))
        self.assertEqual(run(entry(), sha256_stream=sha, verify_checksums=False), [])
        self.assertEqual(sha.calls, [])

    def test_bad_and_blocked_urls(self):
        for url in ("http://github.com/dev/game/a.j64", "https://127.0.0.1/a.j64", "https://cdn.bad.example/a.j64"):
            fetch = fetcher()
            found = run(entry(downloadURL=url), fetch=fetch)
            self.assertEqual([(f.level, f.path) for f in found], [("error", "releases[0].assets[0].downloadURL")], url)
            self.assertNotIn(url, [u for _, u in fetch.calls])

    def test_unreachable_asset_is_error(self):
        found = run(entry(), fetch=fetcher({ROM: 404}))
        self.assertEqual([(f.level, f.path) for f in found], [("error", "releases[0].assets[0].downloadURL")])
        self.assertIn("404", found[0].message)
        found = run(entry(), fetch=fetcher({ROM: FetchError("timed out")}))
        self.assertEqual(found[0].level, "error")

    def test_head_fallback_to_get(self):
        fetch = fetcher({("HEAD", ROM): 405})
        self.assertEqual(run(entry(), fetch=fetch), [])
        self.assertIn(("GET", ROM), fetch.calls)

    def test_out_of_scope_is_warning(self):
        url = "https://files.example.org/game.j64"
        found = run(entry(downloadURL=url))
        self.assertEqual([(f.level, f.path) for f in found], [("warning", "releases[0].assets[0].downloadURL")])
        self.assertEqual(run(entry(downloadURL=url), publisher=None), [])

    def test_homepage_and_sources_are_warnings(self):
        found = run(entry(), fetch=fetcher({"https://example.com/game": 500, PAGE: 404}))
        levels = {(f.level, f.path) for f in found}
        self.assertIn(("warning", "homepageURL"), levels)
        self.assertIn(("warning", "sources[0].url"), levels)
        self.assertIn(("error", "releases[0].assets[1].downloadURL"), levels)


if __name__ == "__main__":
    unittest.main()
