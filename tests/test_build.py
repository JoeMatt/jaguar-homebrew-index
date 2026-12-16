import json
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import build_catalog  # noqa: E402
import build_site  # noqa: E402
import common  # noqa: E402
import generate_feeds  # noqa: E402

EVIL = "<script>alert(1)</script>"


class BuildTests(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in ("JHI_TODAY", "SITE_URL", "REPO_URL")}
        os.environ.update({"JHI_TODAY": "2026-12-16", "SITE_URL": "https://jhi.test",
                           "REPO_URL": "https://github.com/someone/jaguar-homebrew-index"})
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.dist = self.root / "out"
        self.pub = common.load_json(REPO / "publishers" / "example-dev.json")
        self.entry = common.load_json(REPO / "entries" / "example-dev" / "jag-demo.json")
        common.write_json(self.root / "publishers" / "example-dev.json", self.pub)
        common.write_json(self.root / "entries" / "example-dev" / "jag-demo.json", self.entry)

    def tearDown(self):
        self._tmp.cleanup()
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def build(self):
        build_catalog.main([], root=self.root, dist=self.dist)
        generate_feeds.main([], root=self.root, dist=self.dist)
        build_site.main([], root=self.root, dist=self.dist)

    def read(self, rel):
        return (self.dist / rel).read_text(encoding="utf-8")

    def test_all_outputs_exist(self):
        self.build()
        for rel in (
            "catalog.json", "catalog.min.json", "publishers.json",
            "api/v1/entries/example-dev/jag-demo.json", "api/v1/publishers/example-dev.json",
            "feed.xml", "feed.json", "publishers/example-dev/feed.xml", "publishers/example-dev/feed.json",
            "index.html", "entries/example-dev/jag-demo/index.html", "publishers/example-dev/index.html",
            "games/index.html", "404.html", "style.css", "app.js", "sitemap.xml", "robots.txt", "llms.txt", "_headers",
        ):
            self.assertTrue((self.dist / rel).is_file(), rel)
        self.assertFalse((self.root / "dist").exists(), "must only write to the dist it was given")

    def test_catalog_and_api(self):
        self.build()
        catalog = json.loads(self.read("catalog.json"))
        self.assertEqual(catalog, json.loads(self.read("catalog.min.json")))
        self.assertEqual((catalog["version"], catalog["totalEntries"]), (1, 1))
        self.assertEqual(catalog["lastUpdated"], "2026-12-16T00:00:00Z")
        summary = catalog["entries"][0]
        for key in ("id", "slug", "publisher", "publisherName", "publisherVerified", "title", "summary", "kind",
                    "status", "tags", "hardware", "license", "iconURL", "latestRelease", "releaseCount",
                    "addedAt", "updatedAt", "url", "apiURL"):
            self.assertIn(key, summary)
        self.assertIs(summary["publisherVerified"], True)
        self.assertEqual(summary["latestRelease"]["version"], "1.1.0")
        self.assertEqual(len(summary["latestRelease"]["assets"]), 3)
        self.assertEqual(summary["releaseCount"], 2)
        self.assertEqual(summary["url"], "https://jhi.test/entries/example-dev/jag-demo/")
        self.assertEqual(summary["apiURL"], "https://jhi.test/api/v1/entries/example-dev/jag-demo.json")
        full = json.loads(self.read("api/v1/entries/example-dev/jag-demo.json"))
        self.assertEqual(len(full["releases"]), 2)
        self.assertEqual(full["publisherInfo"]["displayName"], "Example Dev")
        pub = json.loads(self.read("api/v1/publishers/example-dev.json"))
        self.assertEqual([e["id"] for e in pub["entries"]], ["example-dev/jag-demo"])
        self.assertEqual(json.loads(self.read("publishers.json"))["publishers"][0]["entryCount"], 1)

    def test_feeds(self):
        self.build()
        for rel in ("feed.xml", "publishers/example-dev/feed.xml"):
            channel = ET.parse(self.dist / rel).getroot().find("channel")
            items = channel.findall("item")
            self.assertEqual(len(items), 2, rel)
            self.assertEqual(channel.find("{http://www.w3.org/2005/Atom}link").get("rel"), "self")
            first = items[0]
            self.assertEqual(first.findtext("title"), "Jag Demo 1.1.0")
            self.assertEqual(first.findtext("guid"), "example-dev/jag-demo@1.1.0")
            self.assertEqual(first.find("guid").get("isPermaLink"), "false")
            self.assertEqual(first.findtext("pubDate"), "Fri, 20 Nov 2026 00:00:00 GMT")
            self.assertIn("NTSC cartridge ROM", first.findtext("description"))
            self.assertIn("name your price", first.findtext("description"))
            enclosure = first.find("enclosure")
            self.assertTrue(enclosure.get("url").endswith("/v1.1.0/jag-demo-ntsc.j64"))
            self.assertEqual((enclosure.get("length"), enclosure.get("type")), ("2097152", "application/octet-stream"))
        feed = json.loads(self.read("feed.json"))
        self.assertEqual(feed["version"], "https://jsonfeed.org/version/1.1")
        self.assertEqual(len(feed["items"]), 2)
        item = feed["items"][0]
        self.assertEqual(item["id"], "example-dev/jag-demo@1.1.0")
        self.assertEqual(len(item["attachments"]), 2)
        self.assertEqual(item["_jaguar"]["entryId"], "example-dev/jag-demo")
        self.assertEqual((item["_jaguar"]["version"], item["_jaguar"]["channel"]), ("1.1.0", "stable"))
        self.assertEqual(len(item["_jaguar"]["assets"]), 3)
        self.assertEqual(item["_jaguar"]["assets"][0]["sha256"], "0" * 63 + "1")

    def test_site_pages(self):
        self.build()
        index = self.read("index.html")
        self.assertIn('href="/entries/example-dev/jag-demo/"', index)
        self.assertIn('type="application/rss+xml"', index)
        self.assertIn("https://github.com/someone/jaguar-homebrew-index/issues/new/choose", index)
        self.assertIn("hosts no files", index)
        self.assertNotIn("<script>", index)  # only the external, deferred app.js
        self.assertNotIn(" style=", index)
        entry = self.read("entries/example-dev/jag-demo/index.html")
        self.assertIn("<code class=\"sha\">" + "0" * 63 + "1</code>", entry)
        self.assertIn('rel="noopener nofollow">Download</a>', entry)
        self.assertIn("Get it on itch.io", entry)
        self.assertIn("None declared", entry)
        self.assertIn("All code and art are the publisher&#x27;s own work.", entry)
        self.assertIn('id="release-1-1-0"', entry)
        self.assertIn("verified", entry)
        pub = self.read("publishers/example-dev/index.html")
        self.assertIn("https://jhi.test/publishers/example-dev/feed.xml", pub)
        self.assertIn("Placeholder publisher", pub)
        headers = self.read("_headers")
        self.assertIn("Access-Control-Allow-Origin: *", headers)
        self.assertIn("default-src 'self'; img-src 'self' https:; style-src 'self'", headers)
        self.assertNotIn("unsafe-inline", headers)
        locs = [n.text for n in ET.parse(self.dist / "sitemap.xml").getroot().iter()
                if n.tag.endswith("loc")]
        self.assertIn("https://jhi.test/entries/example-dev/jag-demo/", locs)
        self.assertIn("Sitemap: https://jhi.test/sitemap.xml", self.read("robots.txt"))
        self.assertIn("https://jhi.test/catalog.json", self.read("llms.txt"))

    def test_untrusted_text_is_escaped(self):
        self.entry.update({"title": EVIL, "summary": f"Summary {EVIL}", "description": f'"><img src=x onerror=1>{EVIL}'})
        self.entry["releases"][0]["notes"] = EVIL
        self.entry["releases"][0]["assets"][0]["label"] = EVIL
        self.entry["releases"][0]["assets"][2]["downloadURL"] = "javascript:alert(1)"
        self.entry["homepageURL"] = "http://insecure.example/"
        self.pub.update({"displayName": f"Dev {EVIL}", "bio": EVIL})
        common.write_json(self.root / "publishers" / "example-dev.json", self.pub)
        common.write_json(self.root / "entries" / "example-dev" / "jag-demo.json", self.entry)
        self.build()
        for rel in ("index.html", "entries/example-dev/jag-demo/index.html", "publishers/example-dev/index.html"):
            page = self.read(rel)
            self.assertNotIn("<script>alert", page, rel)
            self.assertNotIn("<img src=x", page, rel)
            self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page, rel)
            self.assertNotIn("javascript:", page, rel)
            self.assertNotIn("http://insecure.example", page, rel)
        raw = self.read("feed.xml")
        self.assertNotIn("<script>alert", raw)
        item = ET.fromstring(raw).find("channel").find("item")
        self.assertEqual(item.findtext("title"), f"{EVIL} 1.1.0")
        self.assertNotIn("<script>", item.findtext("description"))  # HTML-escaped inside the XML text too
        self.assertIn("&lt;script&gt;", item.findtext("description"))
        feed = json.loads(self.read("feed.json"))
        self.assertEqual(feed["items"][0]["title"], f"{EVIL} 1.1.0")
        self.assertNotIn("javascript:alert(1)", json.dumps(feed["items"][0]["attachments"]))

    RUN = {"version": "1.1.0", "variant": "ntsc", "measuredAt": "2026-12-15T04:00:00Z", "source": "ci", "sample": True,
           "emulator": {"name": "virtualjaguar-libretro", "version": "3.16.0", "commit": "abc1234def"},
           "frames": 3600, "gameFps": {"avg": 30.0, "min": 20.0}, "hostFps": {"avg": 412.3},
           "busContention": {"m68k": 0.31, "gpu": 0.42, "dsp": 0.08, "blitter": 0.15, "op": 0.04}, "bottleneck": "gpu"}

    def sidecar(self, runs, entry="example-dev/jag-demo"):
        common.write_json(self.root / "benchmarks" / "example-dev" / "jag-demo.json",
                          {"entry": entry, "updatedAt": "2026-12-15", "runs": runs})

    def test_votes_and_benchmark_default_to_nothing(self):
        self.build()
        summary = json.loads(self.read("catalog.json"))["entries"][0]
        self.assertEqual((summary["votes"], summary["benchmark"], summary["testedOn"], summary["issue"]), (0, None, [], 1))
        full = json.loads(self.read("api/v1/entries/example-dev/jag-demo.json"))
        self.assertEqual((full["votes"], full["benchmarks"]), (0, []))
        games = self.read("games/index.html")
        self.assertIn("not measured", games)
        self.assertIn("0 votes", games)
        self.assertNotIn('id="benchmarks"', self.read("entries/example-dev/jag-demo/index.html"))

    def test_votes_and_benchmark_sidecar(self):
        self.entry["testedOn"] = ["emulator", "hardware"]
        common.write_json(self.root / "entries" / "example-dev" / "jag-demo.json", self.entry)
        common.write_json(self.root / "votes.json", {"updatedAt": "2026-12-16T00:00:00Z", "votes": {"example-dev/jag-demo": 12}})
        old = dict(self.RUN, version="1.0.0", measuredAt="2026-11-01T04:00:00Z", sample=False,
                   gameFps={"avg": "59.94"}, bottleneck="blitter")
        self.sidecar([old, self.RUN, "junk", 7])
        self.build()
        summary = json.loads(self.read("catalog.json"))["entries"][0]
        self.assertEqual(summary["votes"], 12)
        self.assertEqual(summary["testedOn"], ["hardware", "emulator"])
        self.assertEqual(summary["benchmark"], {"gameFps": 30.0, "bottleneck": "gpu", "measuredAt": "2026-12-15T04:00:00Z",
                                                "source": "ci", "sample": True})
        full = json.loads(self.read("api/v1/entries/example-dev/jag-demo.json"))
        self.assertEqual((full["votes"], [r["version"] for r in full["benchmarks"]]), (12, ["1.1.0", "1.0.0"]))
        games = self.read("games/index.html")
        for needle in ("<strong>30</strong> fps", ">GPU</span>", ">sample</span>", "12 votes", ">demo</span>",
                       ">Cartridge ROM</span>", ">Real Jaguar</span>", 'href="/entries/example-dev/jag-demo/"',
                       'href="https://github.com/someone/jaguar-homebrew-index/issues/1"'):
            self.assertIn(needle, games)
        entry = self.read("entries/example-dev/jag-demo/index.html")
        for needle in ('id="benchmarks"', "30 avg / 20 min", "59.9 avg", "GPU 42%", "68000 31%", "Object processor 4%",
                       "virtualjaguar-libretro 3.16.0 (abc1234)", "<time>2026-12-15</time>", "depend on how accurate",
                       "Licence: MIT", "Tested on: Real Jaguar, Emulator", "12 votes"):
            self.assertIn(needle, entry)
        self.assertNotIn("412", entry)  # host speed is not console performance
        self.assertNotIn("abc1234def", entry)

    def test_malformed_sidecars_are_ignored(self):
        cases = ("[not json", '{"entry": "someone-else/game", "runs": [{"gameFps": {"avg": 60}}]}', '{"runs": "many"}', "[]",
                 '{"runs": [{"gameFps": "fast", "bottleneck": 7, "measuredAt": null, "busContention": [1], "emulator": "x"}]}',
                 '{"runs": [{"gameFps": {"avg": -5, "min": NaN}}]}',
                 '{"runs": [{"gameFps": {"avg": -5, "min": "1e999"}, "busContention": {"gpu": 7, "dsp": "0.5"}, "sample": "yes"}]}')
        path = self.root / "benchmarks" / "example-dev" / "jag-demo.json"
        path.parent.mkdir(parents=True)
        for n, raw in enumerate(cases):
            path.write_text(raw, encoding="utf-8")
            self.build()
            bench = json.loads(self.read("catalog.json"))["entries"][0]["benchmark"]
            if n < 4 or "NaN" in raw:
                self.assertIsNone(bench, raw)
                self.assertNotIn("NaN", self.read("api/v1/entries/example-dev/jag-demo.json"))
            else:
                self.assertEqual((bench["gameFps"], bench["bottleneck"], bench["sample"]), (None, None, False), raw)
                self.assertIn("not measured", self.read("games/index.html"))
        self.assertIn("DSP 50%", self.read("entries/example-dev/jag-demo/index.html"))
        self.assertNotIn("700%", self.read("entries/example-dev/jag-demo/index.html"))

    def test_games_page_nav_sort_and_escaping(self):
        self.entry.update({"title": EVIL, "summary": f"Summary {EVIL}", "issue": "7); alert(1"})
        common.write_json(self.root / "entries" / "example-dev" / "jag-demo.json", self.entry)
        common.write_json(self.root / "votes.json", {"votes": {"example-dev/jag-demo": "<b>9</b>"}})
        self.sidecar([dict(self.RUN, version=EVIL, variant=EVIL, bottleneck=EVIL, measuredAt=EVIL,
                           emulator={"name": EVIL, "version": EVIL, "commit": EVIL})])
        self.build()
        games = self.read("games/index.html")
        entry = self.read("entries/example-dev/jag-demo/index.html")
        for page in (games, entry):
            self.assertNotIn("<script>alert", page)
            self.assertNotIn("alert(1", page.replace("alert(1)&lt;", ""))
            self.assertNotIn("<b>9", page)
            self.assertNotIn(" style=", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", games)
        self.assertIn('data-title="&lt;script&gt;alert(1)&lt;/script&gt;"', games)
        self.assertNotIn("/issues/", games.split('id="entries"')[1])  # no vote link without a real issue number
        self.assertEqual(games.count("<script"), 1)  # only the external, deferred app.js
        for rel in ("index.html", "games/index.html"):
            page = self.read(rel)
            self.assertIn('<select id="sort" name="sort"><option value="newest">Newest</option>'
                          '<option value="votes">Most voted</option><option value="title">Title</option></select>', page)
            for attr in ('data-id="example-dev/jag-demo"', 'data-date="2026-11-20"', 'data-updated="2026-12-15"',
                         'data-votes="0"', 'data-kind="demo"', 'data-media="rom cd"'):
                self.assertIn(attr, page, rel)
        for rel in ("index.html", "games/index.html", "404.html", "entries/example-dev/jag-demo/index.html",
                    "publishers/example-dev/index.html"):
            self.assertIn('<a href="/games/">Games</a>', self.read(rel), rel)
        locs = [n.text for n in ET.parse(self.dist / "sitemap.xml").getroot().iter() if n.tag.endswith("loc")]
        self.assertIn("https://jhi.test/games/", locs)
        llms = self.read("llms.txt")
        for needle in ("https://jhi.test/games/", "`votes`", "`benchmark`", "`benchmarks`", "`testedOn`"):
            self.assertIn(needle, llms)
        app = (REPO / "site" / "app.js").read_text(encoding="utf-8")
        for needle in ("getElementById('sort')", "'votes'", "appendChild"):
            self.assertIn(needle, app)
        self.assertNotIn("innerHTML", app)

    def test_site_lists_are_newest_release_first(self):
        other = json.loads(json.dumps(self.entry))
        other.update({"id": "example-dev/older", "slug": "older", "title": "Older", "updatedAt": "2026-12-16"})
        other["releases"] = [dict(other["releases"][1])]
        common.write_json(self.root / "entries" / "example-dev" / "older.json", other)
        self.build()
        for rel in ("index.html", "games/index.html"):
            page = self.read(rel)
            self.assertLess(page.index('data-id="example-dev/jag-demo"'), page.index('data-id="example-dev/older"'), rel)

    def test_hidden_and_blocklisted_are_left_out(self):
        hidden = dict(self.pub, slug="hidden-dev", hidden=True)
        blocked = dict(self.pub, slug="blocked-dev")
        for pub in (hidden, blocked):
            common.write_json(self.root / "publishers" / f"{pub['slug']}.json", pub)
            entry = dict(self.entry, id=f"{pub['slug']}/jag-demo", publisher=pub["slug"])
            common.write_json(self.root / "entries" / pub["slug"] / "jag-demo.json", entry)
        second = dict(self.entry, id="example-dev/second", slug="second", title="Second", updatedAt="2026-12-16")
        banned = dict(self.entry, id="example-dev/banned", slug="banned", title="Banned")
        common.write_json(self.root / "entries" / "example-dev" / "second.json", second)
        common.write_json(self.root / "entries" / "example-dev" / "banned.json", banned)
        common.write_json(self.root / "blocklist.json",
                          {"publishers": ["blocked-dev"], "hosts": [], "entries": ["example-dev/banned"]})
        self.build()
        catalog = json.loads(self.read("catalog.json"))
        self.assertEqual([e["id"] for e in catalog["entries"]], ["example-dev/second", "example-dev/jag-demo"])
        self.assertEqual([p["slug"] for p in json.loads(self.read("publishers.json"))["publishers"]], ["example-dev"])
        for rel in ("publishers/hidden-dev", "publishers/blocked-dev", "entries/hidden-dev",
                    "entries/example-dev/banned", "api/v1/entries/blocked-dev", "api/v1/publishers/hidden-dev.json"):
            self.assertFalse((self.dist / rel).exists(), rel)
        self.assertNotIn("Banned", self.read("index.html"))
        self.assertEqual(len(ET.parse(self.dist / "feed.xml").getroot().find("channel").findall("item")), 4)


if __name__ == "__main__":
    unittest.main()
