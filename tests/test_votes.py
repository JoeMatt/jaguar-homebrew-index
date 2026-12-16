import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import common  # noqa: E402
import polite_http  # noqa: E402
import update_votes  # noqa: E402


def response(status=200, body=None):
    raw = json.dumps(body if body is not None else {}).encode()
    return polite_http.Response(status=status, headers={}, body=raw, url="https://api.github.com/")


class VotesTests(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("JHI_TODAY", "GITHUB_REPOSITORY", "GITHUB_TOKEN", "GITHUB_OUTPUT")}
        os.environ["JHI_TODAY"] = "2026-12-16"
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        for slug, issue in (("alpha", 3), ("beta", 9), ("gamma", None), ("delta", True)):
            entry = {"id": f"dev/{slug}", "slug": slug, "publisher": "dev"}
            if issue is not None:
                entry["issue"] = issue
            common.write_json(self.root / "entries" / "dev" / f"{slug}.json", entry)
        self.calls = []

    def tearDown(self):
        self._tmp.cleanup()
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def fetcher(self, answers):
        def fetch(url, *, headers=None, **kwargs):
            self.calls.append((url, headers or {}))
            answer = answers[url.rsplit("/", 1)[1]]
            if isinstance(answer, Exception):
                raise answer
            return answer
        return fetch

    def test_load_votes_defaults_and_ignores_junk(self):
        self.assertEqual(common.load_votes(self.root), {})
        common.write_json(self.root / "votes.json", {"votes": {"a/b": 2, "c/d": "9", "e/f": True, "g/h": -1}})
        self.assertEqual(common.load_votes(self.root), {"a/b": 2})
        (self.root / "votes.json").write_text("[not json", encoding="utf-8")
        self.assertEqual(common.load_votes(self.root), {})

    def test_reads_thumbs_up_for_entries_with_an_issue(self):
        fetch = self.fetcher({"3": response(body={"reactions": {"+1": 4, "-1": 1}}), "9": response(body={"reactions": {"+1": 0}})})
        votes, changed, failures = update_votes.update(self.root, repo="someone/index", token="t0ken", fetch=fetch)
        self.assertEqual((votes, changed, failures), ({"dev/alpha": 4, "dev/beta": 0}, True, []))
        self.assertEqual([url for url, _ in self.calls], ["https://api.github.com/repos/someone/index/issues/3",
                                                          "https://api.github.com/repos/someone/index/issues/9"])
        self.assertEqual(self.calls[0][1]["Authorization"], "Bearer t0ken")
        doc = common.load_json(self.root / "votes.json")
        self.assertEqual(doc, {"updatedAt": "2026-12-16T00:00:00Z", "votes": {"dev/alpha": 4, "dev/beta": 0}})
        self.assertNotIn("t0ken", json.dumps(doc))

    def test_failures_keep_the_previous_count(self):
        common.write_json(self.root / "votes.json", {"updatedAt": "2026-12-01T00:00:00Z",
                                                     "votes": {"dev/alpha": 7, "dev/beta": 2, "dev/removed": 5}})
        fetch = self.fetcher({"3": polite_http.FetchError("offline"), "9": response(status=403, body={"message": "rate limit"})})
        votes, changed, failures = update_votes.update(self.root, repo="someone/index", fetch=fetch)
        self.assertEqual(votes, {"dev/alpha": 7, "dev/beta": 2})
        self.assertEqual(failures, ["dev/alpha", "dev/beta"])
        self.assertTrue(changed)  # the entry that no longer exists was dropped
        self.assertNotIn("Authorization", self.calls[0][1])
        fetch = self.fetcher({"3": response(body={"reactions": {"+1": "lots"}}), "9": response(body=[])})
        self.assertEqual(update_votes.update(self.root, repo="someone/index", fetch=fetch)[:2], (votes, False))
        self.assertEqual(common.load_json(self.root / "votes.json")["updatedAt"], "2026-12-16T00:00:00Z")

    def test_cli_writes_github_output_and_rejects_a_bad_repository(self):
        output = self.root / "gh-output"
        os.environ.update({"GITHUB_REPOSITORY": "someone/index", "GITHUB_OUTPUT": str(output)})
        os.environ.pop("GITHUB_TOKEN", None)
        fetch = self.fetcher({"3": response(body={"reactions": {"+1": 1}}), "9": response(body={"reactions": {"+1": 2}})})
        self.assertEqual(update_votes.main([], root=self.root, fetch=fetch), 0)
        self.assertEqual(update_votes.main([], root=self.root, fetch=fetch), 0)
        self.assertEqual(output.read_text(encoding="utf-8"), "changed=true\nchanged=false\n")
        os.environ["GITHUB_REPOSITORY"] = "someone/index/../../x?y"
        self.calls.clear()
        self.assertEqual(update_votes.main([], root=self.root, fetch=fetch), 2)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
