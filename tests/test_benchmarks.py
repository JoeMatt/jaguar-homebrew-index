import copy
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import common  # noqa: E402
import polite_http  # noqa: E402
import run_benchmarks as rb  # noqa: E402

ROM = b"JAGUAR-TEST-ROM" * 64
ROM_SHA = hashlib.sha256(ROM).hexdigest()
NOW = "2026-12-16T04:00:00Z"
RAW = {
    "frames": 3600, "gameFps": {"avg": "30", "min": 19.99961}, "hostFps": {"avg": 412.3456},
    "frameTimeMs": {"avg": 2.4, "p50": 2.3, "p95": 3.1, "p99": 4, "max": 9.8, "stddev": 1},
    "busContention": {"cpu": 0.31, "gpu": 0.42, "dsp": 0.08, "blit": 0.15, "op": 0.04, "cd": 0.5},
    "emulator": {"name": "virtualjaguar-libretro", "version": "3.16.0", "commit": "ABC1234"},
    "somethingNew": [1, 2, 3],
}


def maintainer_only(pub):
    pub = copy.deepcopy(pub)
    for acct in pub["accounts"]:
        acct["proof"]["method"] = "maintainer"
    return pub


class Base(unittest.TestCase):
    def setUp(self):
        self.pub = common.load_json(REPO / "publishers" / "example-dev.json")
        self.entry = common.load_json(REPO / "entries" / "example-dev" / "jag-demo.json")
        self.entry["releases"][0]["assets"][0]["sha256"] = ROM_SHA  # 1.1.0 ntsc is the fake ROM
        self.entry["releases"][0]["assets"][0]["fileSize"] = len(ROM)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "repo"
        self.out = Path(tmp.name) / "out"
        self.save()

    def save(self):
        common.write_json(self.root / "publishers" / "example-dev.json", self.pub)
        common.write_json(self.root / "entries" / "example-dev" / "jag-demo.json", self.entry)

    def good_run(self, **over):
        run = rb.normalize(RAW, version="1.1.0", variant="ntsc", sha256=ROM_SHA, measured_at=NOW, video="ntsc",
                           emulator={"name": "vj"}, runner={"os": "ubuntu-24.04", "cpu": "x86_64"})
        run.update(over)
        return run


class EligibilityTests(Base):
    def variants(self, entry=None, pub=None, **kw):
        return [(r["version"], a["variant"]) for r, a in rb.eligible_assets(entry or self.entry, pub or self.pub, **kw)]

    def test_latest_release_free_direct_roms_only(self):
        self.assertEqual(self.variants(), [("1.1.0", "ntsc"), ("1.1.0", "pal")])
        self.assertIn(("1.0.0", "ntsc"), self.variants(all_releases=True))
        reasons = {a["variant"]: why for _r, a, why in rb.classify(self.entry, self.pub)}
        self.assertIn("landing page", reasons["cd"])

    def test_paid_asset_is_skipped(self):
        self.entry["releases"][0]["assets"][0]["access"] = "paid"
        self.assertEqual(self.variants(), [("1.1.0", "pal")])
        self.assertIn("paid", rb.asset_skip_reason(self.entry["releases"][0]["assets"][0]))

    def test_opt_out(self):
        self.entry["allowBenchmark"] = False
        self.assertEqual(self.variants(), [])
        self.assertIn("opted out", rb.entry_skip_reason(self.entry, self.pub))

    def test_maintainer_only_publisher_needs_a_redistributable_licence(self):
        pub = maintainer_only(self.pub)
        self.entry["license"] = "Proprietary"
        self.assertEqual(self.variants(pub=pub), [])
        self.assertIn("licence", rb.entry_skip_reason(self.entry, pub))
        self.assertEqual(len(self.variants()), 2)  # a verified author may have any licence
        self.entry["license"] = "MIT"
        self.assertEqual(len(self.variants(pub=pub)), 2)


class NormalizeTests(Base):
    def test_maps_rounds_and_ignores_unknown_keys(self):
        run = self.good_run()
        self.assertEqual(run["gameFps"], {"avg": 30.0, "min": 20.0})
        self.assertEqual(run["hostFps"], {"avg": 412.346})
        self.assertEqual(run["frameTimeMs"], {"avg": 2.4, "p50": 2.3, "p95": 3.1, "p99": 4.0, "max": 9.8})
        self.assertEqual(run["busContention"], {"m68k": 0.31, "gpu": 0.42, "dsp": 0.08, "blitter": 0.15, "op": 0.04})
        self.assertEqual(run["bottleneck"], "gpu")
        self.assertEqual(run["emulator"], {"name": "virtualjaguar-libretro", "version": "3.16.0", "commit": "abc1234"})
        self.assertEqual((run["frames"], run["source"], run["video"]), (3600, "ci", "ntsc"))
        self.assertEqual(rb.run_errors(run), [])

    def test_tolerates_missing_and_bad_blocks(self):
        raw = {"game_fps_avg": 60, "hostFps": "fast", "busContention": {"gpu": 7, "dsp": True}, "frameTimeMs": None}
        run = rb.normalize(raw, version="1.0", variant="pal", sha256=ROM_SHA, measured_at=NOW, frames=100,
                           emulator={"name": "vj", "commit": "not-hex"})
        self.assertEqual(run["gameFps"], {"avg": 60.0})
        self.assertEqual(run["frames"], 100)
        for key in ("hostFps", "frameTimeMs", "busContention", "bottleneck"):
            self.assertNotIn(key, run)
        self.assertEqual(run["emulator"], {"name": "vj"})
        self.assertEqual(rb.run_errors(run), [])
        empty = rb.normalize({}, version="1.0", variant="pal", sha256=ROM_SHA, measured_at=NOW, emulator={"name": "vj"})
        self.assertTrue(any("at least one" in e for e in rb.run_errors(empty)))

    def test_parse_output_and_placeholders(self):
        self.assertEqual(rb.parse_output('booting...\n{"gameFps": 30}\n'), {"gameFps": 30})
        with self.assertRaises(rb.BenchError):
            rb.parse_output("no json here")


class MeasureTests(Base):
    def run_measure(self, download=None, run=None, **kw):
        self.calls = []

        def fake_download(url, dest, max_bytes):
            Path(dest).write_bytes(ROM)
            return ROM_SHA, len(ROM)

        def fake_run(argv, timeout):
            self.calls.append(argv)
            self.assertTrue(Path(argv[2]).is_file())  # the ROM exists while the emulator runs
            return dict(RAW)

        return rb.measure(self.root, self.out, cmd="vj --rom {rom} --frames={frames} --video {video}",
                          download=download or fake_download, run=run or fake_run, now=NOW, **kw)

    def test_end_to_end_with_fake_runner(self):
        rows = self.run_measure(entry_ids=["example-dev/jag-demo", "nobody/nothing"])
        status = {(r["version"], r["variant"]): r for r in rows}
        self.assertEqual(status[("1.1.0", "ntsc")]["status"], "measured")
        self.assertIn("checksum mismatch", status[("1.1.0", "pal")]["detail"])  # fake ROM is not the PAL file
        self.assertIn("landing page", status[("1.1.0", "cd")]["detail"])
        self.assertEqual(status[("", "")]["detail"], "no such entry")
        self.assertEqual(len(self.calls), 1)
        argv = self.calls[0]
        self.assertEqual((argv[0], argv[3], argv[5]), ("vj", "--frames=3600", "ntsc"))
        self.assertTrue(argv[2].endswith("rom.j64"))
        self.assertFalse(Path(argv[2]).exists())  # deleted afterwards
        files = sorted(p.name for p in self.out.iterdir())
        self.assertEqual(files, ["example-dev__jag-demo__1.1.0__ntsc.json", "report.md"])
        data = common.load_json(self.out / files[0])
        self.assertEqual(data["entry"], "example-dev/jag-demo")
        self.assertEqual(rb.run_errors(data["run"]), [])
        self.assertIn("1 measured", (self.out / "report.md").read_text())

    def test_checksum_mismatch_skips_without_running(self):
        def tampered(url, dest, max_bytes):
            Path(dest).write_bytes(b"evil")
            return hashlib.sha256(b"evil").hexdigest(), 4

        rows = self.run_measure(download=tampered)
        self.assertEqual(self.calls, [])
        self.assertTrue(all(r["status"] == "skipped" for r in rows))
        self.assertEqual([p.name for p in self.out.iterdir()], ["report.md"])

    def test_failures_are_reported_not_raised(self):
        def boom(argv, timeout):
            raise rb.BenchError("timed out after 180 s")

        def offline(url, dest, max_bytes):
            raise polite_http.FetchError("HTTP 404")

        rows = self.run_measure(run=boom)
        self.assertIn("timed out", [r for r in rows if r["status"] == "failed"][0]["detail"])
        self.assertTrue(all(r["status"] == "skipped" for r in self.run_measure(download=offline)))

    def test_real_subprocess_runner(self):
        code = "import json; print('loading'); print(json.dumps({'gameFps': 30}))"
        self.assertEqual(rb.run_emulator([sys.executable, "-c", code], 30), {"gameFps": 30})
        for code, timeout in (("import sys; sys.exit(3)", 30), ("import time; time.sleep(5)", 0.5)):
            with self.assertRaises(rb.BenchError):
                rb.run_emulator([sys.executable, "-c", code], timeout)
        with self.assertRaises(rb.BenchError):
            rb.run_emulator(["/nonexistent/vj-bench"], 5)

    def test_download_helper_caps_size(self):
        dest = self.root / "rom.bin"
        resp = polite_http.Response(status=200, body=ROM)
        self.assertEqual(rb.download("https://example.com/a.j64", dest, 4096, fetch=lambda *a, **k: resp),
                         (ROM_SHA, len(ROM)))
        with self.assertRaises(polite_http.FetchError):
            rb.download("https://example.com/a.j64", dest, 10, fetch=lambda *a, **k: resp)

    def test_cli_needs_bench_cmd(self):
        with mock.patch.dict(os.environ, {"BENCH_CMD": ""}), redirect_stdout(io.StringIO()):
            with mock.patch("sys.stderr", io.StringIO()):
                self.assertEqual(rb.main(["--measure", "--all", "--out", str(self.out)], root=self.root), 1)


class IngestTests(Base):
    def drop(self, name, data):
        self.out.mkdir(parents=True, exist_ok=True)
        text = data if isinstance(data, str) else json.dumps(data)
        (self.out / name).write_text(text, encoding="utf-8")

    def sidecar(self):
        return common.load_json(rb.sidecar_path("example-dev/jag-demo", self.root))

    def test_rejects_junk_unknown_entry_and_mismatched_sha(self):
        good = self.good_run()
        self.drop("a.json", "not json {")
        self.drop("b.json", {"entry": "example-dev/jag-demo", "run": dict(good, extra=1)})
        self.drop("c.json", {"entry": "nobody/nothing", "run": good})
        self.drop("d.json", {"entry": "example-dev/jag-demo", "run": dict(good, sha256="f" * 64)})
        self.drop("e.json", {"entry": "../../etc/passwd", "run": good})
        self.drop("f.json", {"entry": "example-dev/jag-demo", "run": dict(good, source="hardware")})
        self.drop("g.json", {"entry": "example-dev/jag-demo", "run": dict(good, bottleneck="dsp")})
        self.drop("h.json", {"entry": "example-dev/jag-demo", "run": dict(good, variant="cd")})
        changed, rows = rb.ingest(self.out, self.root)
        self.assertFalse(changed)
        self.assertEqual([r["status"] for r in rows], ["rejected"] * 8)
        self.assertFalse((self.root / "benchmarks").exists())

    def test_rejects_results_for_entries_that_are_not_eligible(self):
        self.entry["allowBenchmark"] = False
        self.save()
        self.drop("a.json", {"entry": "example-dev/jag-demo", "run": self.good_run()})
        self.assertEqual(rb.ingest(self.out, self.root)[0], False)

    def test_merges_and_replaces_same_version_variant(self):
        sample = common.load_json(REPO / "benchmarks" / "example-dev" / "jag-demo.json")
        old_pal = dict(sample["runs"][0], variant="pal", sha256="0" * 63 + "2", sample=False)
        common.write_json(rb.sidecar_path("example-dev/jag-demo", self.root),
                          dict(sample, runs=[old_pal, sample["runs"][0]]))
        self.drop("a.json", {"entry": "example-dev/jag-demo", "run": self.good_run()})
        out_file = self.root / "gh_output"
        with mock.patch.dict(os.environ, {"GITHUB_OUTPUT": str(out_file), "JHI_TODAY": "2026-12-16"}):
            with redirect_stdout(io.StringIO()):
                code = rb.main(["--ingest", str(self.out), "--report", str(self.root / "report.md")], root=self.root)
        self.assertEqual(code, 0)
        self.assertEqual(out_file.read_text(), "changed=true\n")
        self.assertIn("updated", (self.root / "report.md").read_text())
        doc = self.sidecar()
        self.assertEqual(rb.sidecar_errors(doc), [])
        self.assertEqual(doc["updatedAt"], "2026-12-16")
        self.assertEqual([(r["version"], r["variant"]) for r in doc["runs"]], [("1.1.0", "ntsc"), ("1.1.0", "pal")])
        self.assertEqual(doc["runs"][0]["sha256"], ROM_SHA)  # the sample run was replaced
        self.assertNotIn("sample", doc["runs"][0])
        # Same emulated results again (only the timestamp differs): nothing to commit.
        self.drop("a.json", {"entry": "example-dev/jag-demo", "run": self.good_run(measuredAt="2026-12-23T04:00:00Z")})
        changed, rows = rb.ingest(self.out, self.root)
        self.assertFalse(changed)
        self.assertEqual(rows[0]["status"], "unchanged")

    def test_measure_then_ingest_round_trip(self):
        def fake_download(url, dest, max_bytes):
            Path(dest).write_bytes(ROM)
            return ROM_SHA, len(ROM)

        rb.measure(self.root, self.out, cmd="vj {rom}", download=fake_download, run=lambda argv, t: dict(RAW), now=NOW)
        changed, rows = rb.ingest(self.out, self.root, today="2026-12-16")
        self.assertTrue(changed)
        self.assertEqual([r["status"] for r in rows], ["added"])
        self.assertEqual(self.sidecar()["runs"][0]["bottleneck"], "gpu")


class SampleTests(unittest.TestCase):
    def test_sample_sidecar_validates(self):
        doc = common.load_json(REPO / "benchmarks" / "example-dev" / "jag-demo.json")
        self.assertEqual(rb.sidecar_errors(doc), [])
        self.assertTrue(doc["runs"][0]["sample"])
        bad = copy.deepcopy(doc)
        bad["runs"][0]["busContention"]["gpu"] = 1.5
        bad["runs"][0]["note"] = "x"
        self.assertEqual(len(rb.sidecar_errors(bad)), 2)
        dup = dict(doc, runs=doc["runs"] * 2)
        self.assertTrue(any("same (version, variant)" in e for e in rb.sidecar_errors(dup)))


if __name__ == "__main__":
    unittest.main()
