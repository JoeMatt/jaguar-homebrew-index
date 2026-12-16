#!/usr/bin/env python3
"""Headless emulator benchmarks for index entries (stdlib only). See specs/BENCHMARKS.md.

Two modes, run by two separate CI jobs:
  --measure [--entry ID ...] [--all] --out DIR   download each eligible ROM, verify its sha256, run $BENCH_CMD
                                                 on it, write one raw result JSON per run + report.md into DIR.
  --ingest DIR [--report PATH]                   treat DIR as untrusted, keep only results that validate and match
                                                 an eligible asset, merge them into benchmarks/<publisher>/<slug>.json.
ROMs are downloaded to a temp folder and deleted after the run: never stored, never uploaded.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import common
import polite_http
import validate

BENCH_DIR = "benchmarks"
DEFAULT_FRAMES = 3600
DEFAULT_TIMEOUT = 180
DEFAULT_MAX_BYTES = 16 * 1024 * 1024
MAX_STDOUT = 1024 * 1024
MAX_RESULT_FILES = 2000
MAX_RESULT_BYTES = 64 * 1024
ROM_FORMATS = {"j64", "jag", "rom", "abs", "cof", "bin"}
REDISTRIBUTABLE = {s.lower() for s in (
    "MIT", "MIT-0", "ISC", "0BSD", "BSD-2-Clause", "BSD-3-Clause", "Apache-2.0", "Zlib", "Unlicense",
    "GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0-only", "GPL-3.0-or-later", "LGPL-2.1-only", "LGPL-2.1-or-later",
    "LGPL-3.0-only", "LGPL-3.0-or-later", "MPL-2.0", "CC0-1.0", "CC-BY-4.0", "CC-BY-SA-4.0",
)}
CHIPS = ("m68k", "gpu", "dsp", "blitter", "op")
METRICS = ("gameFps", "frameTimeMs", "busContention")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}/[a-z0-9][a-z0-9-]{0,63}$")
_LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]{0,39}$")
_COMMIT_RE = re.compile(r"^[0-9a-f]{7,40}$")

# --- Raw emulator JSON -> run object. The profiler's output is not final: change the mapping HERE. ---------------
# (run field, upper bound, candidate raw keys; dotted = nested; first one holding a usable number wins)
RAW_MAP = (
    ("frames", 10_000_000, ("frames", "framesRun", "frame_count")),
    ("gameFps.avg", 240, ("gameFps.avg", "game_fps_avg", "gameFps")),
    ("gameFps.min", 240, ("gameFps.min", "game_fps_min")),
    ("hostFps.avg", 1e6, ("hostFps.avg", "host_fps_avg", "hostFps")),
    ("frameTimeMs.avg", 1e6, ("frameTimeMs.avg", "frame_time_ms_avg")),
    ("frameTimeMs.p50", 1e6, ("frameTimeMs.p50", "frame_time_ms_p50")),
    ("frameTimeMs.p95", 1e6, ("frameTimeMs.p95", "frame_time_ms_p95")),
    ("frameTimeMs.p99", 1e6, ("frameTimeMs.p99", "frame_time_ms_p99")),
    ("frameTimeMs.max", 1e6, ("frameTimeMs.max", "frame_time_ms_max")),
)
BUS_KEYS = ("busContention", "bus_contention", "bus")
CHIP_ALIASES = {"m68k": ("m68k", "68k", "cpu"), "gpu": ("gpu",), "dsp": ("dsp",),
                "blitter": ("blitter", "blit"), "op": ("op", "objectProcessor", "object_processor")}
# -----------------------------------------------------------------------------------------------------------------


class BenchError(Exception):
    """The emulator command failed, timed out, or printed something unusable."""


# ---------------------------------------------------------------- eligibility

def author_verified(publisher: dict | None) -> bool:
    """True when the author proved an account themselves (not a maintainer /approve)."""
    for acct in (publisher or {}).get("accounts") or []:
        proof = acct.get("proof") if isinstance(acct, dict) else None
        if isinstance(proof, dict) and proof.get("status") == "verified" and proof.get("method") != "maintainer":
            return True
    return False


def latest_release(entry: dict) -> dict | None:
    releases = [r for r in entry.get("releases") or [] if isinstance(r, dict)]
    return max(releases, key=lambda r: str(r.get("date") or "")) if releases else None


def entry_skip_reason(entry: dict, publisher: dict | None) -> str:
    """Why nothing in this entry may be benchmarked ("" = the entry itself is fine)."""
    if entry.get("allowBenchmark", True) is False:
        return "the publisher opted out (allowBenchmark: false)"
    if not isinstance(publisher, dict):
        return "unknown publisher"
    if publisher.get("hidden"):
        return "the publisher is hidden"
    if not author_verified(publisher) and str(entry.get("license") or "").strip().lower() not in REDISTRIBUTABLE:
        return "not submitted by a verified author and the licence is not a known redistributable one"
    return ""


def asset_skip_reason(asset: dict) -> str:
    if asset.get("direct") is not True:
        return "landing page, not a direct download"
    if asset.get("access") != "free":
        return f"access is '{asset.get('access')}', not free"
    if asset.get("format") not in ROM_FORMATS:
        return f"format '{asset.get('format')}' is not a cartridge/ROM image"
    if not re.fullmatch(r"[0-9a-f]{64}", str(asset.get("sha256") or "")):
        return "no sha256 to verify the download against"
    return ""


def classify(entry: dict, publisher: dict | None, *, all_releases: bool = False) -> list[tuple[dict, dict, str]]:
    """(release, asset, reason) for every asset considered; reason "" = eligible."""
    releases = [r for r in entry.get("releases") or [] if isinstance(r, dict)]
    if not all_releases:
        releases = [r for r in [latest_release(entry)] if r]
    blocked = entry_skip_reason(entry, publisher)
    out = []
    for rel in releases:
        seen = set()
        for asset in rel.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            reason = blocked or asset_skip_reason(asset)
            if not reason and asset.get("variant") in seen:
                reason = "another file of the same variant is measured instead"
            if not reason:
                seen.add(asset.get("variant"))
            out.append((rel, asset, reason))
    return out


def eligible_assets(entry: dict, publisher: dict | None, *, all_releases: bool = False) -> list[tuple[dict, dict]]:
    return [(rel, asset) for rel, asset, reason in classify(entry, publisher, all_releases=all_releases) if not reason]


# ---------------------------------------------------------------- normalise

def _dig(raw, dotted: str):
    for part in dotted.split("."):
        if not isinstance(raw, dict) or part not in raw:
            return None
        raw = raw[part]
    return raw


def _num(value, hi: float = 1e6):
    if isinstance(value, str):
        try:
            value = float(value.strip())
        except ValueError:
            return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value) or not 0 <= value <= hi:
        return None
    return round(float(value), 3)


def _label(value) -> str:
    value = value.strip()[:40] if isinstance(value, str) else ""
    return value if _LABEL_RE.match(value) else ""


def bottleneck_of(bus: dict) -> str:
    """Chip with the largest share (first in CHIPS order on a tie); "" when there is no data."""
    present = [c for c in CHIPS if c in bus]
    return max(present, key=lambda c: bus[c]) if present else ""


def normalize(raw: dict, *, version: str, variant: str, sha256: str, measured_at: str | None = None,
              video: str | None = None, frames: int | None = None, emulator: dict | None = None,
              runner: dict | None = None, source: str = "ci") -> dict:
    """Map the emulator's JSON to a run object. Missing blocks are left out, unknown keys ignored."""
    raw = raw if isinstance(raw, dict) else {}
    run: dict = {"version": version, "variant": variant, "sha256": sha256,
                 "measuredAt": measured_at or common.now_iso(), "source": source}
    emu, raw_emu = {}, raw.get("emulator") if isinstance(raw.get("emulator"), dict) else {}
    for key in ("name", "version", "commit"):
        value = raw_emu.get(key) or (emulator or {}).get(key)
        value = value.strip().lower()[:40] if key == "commit" and isinstance(value, str) else _label(value)
        if value and (key != "commit" or _COMMIT_RE.match(value)):
            emu[key] = value
    run["emulator"] = emu
    run_env = {k: _label(v) for k, v in (runner or {}).items() if k in ("os", "cpu") and _label(v)}
    if run_env:
        run["runner"] = run_env
    if video in ("ntsc", "pal"):
        run["video"] = video
    blocks: dict = {}
    for field, hi, candidates in RAW_MAP:
        value = next((n for n in (_num(_dig(raw, c), hi) for c in candidates) if n is not None), None)
        if value is None:
            continue
        if field == "frames":
            if value >= 1:
                blocks["frames"] = int(value)
        else:
            block, key = field.split(".")
            blocks.setdefault(block, {})[key] = value
    if "frames" not in blocks and isinstance(frames, int) and frames > 0:
        blocks["frames"] = frames
    raw_bus = next((raw[k] for k in BUS_KEYS if isinstance(raw.get(k), dict)), {})
    bus = {}
    for chip in CHIPS:
        value = next((n for n in (_num(raw_bus.get(a), 1) for a in CHIP_ALIASES[chip]) if n is not None), None)
        if value is not None:
            bus[chip] = value
    if bus:
        blocks["busContention"] = bus
        blocks["bottleneck"] = bottleneck_of(bus)
    for block in ("gameFps", "hostFps", "frameTimeMs"):  # avg is the one required number of each block
        if block in blocks and "avg" not in blocks[block]:
            del blocks[block]
    for key in ("frames", "gameFps", "hostFps", "frameTimeMs", "busContention", "bottleneck"):
        if key in blocks:
            run[key] = blocks[key]
    return run


def run_errors(run) -> list[str]:
    """Schema errors plus the rules JSON Schema cannot say (empty == valid run)."""
    schema = validate.load_schema("benchmark")
    errors = validate.check_schema(schema["$defs"]["run"], run, "", schema)
    if errors or not isinstance(run, dict):
        return errors
    if not any(run.get(m) for m in METRICS):
        errors.append("needs at least one of " + ", ".join(METRICS))
    if "bottleneck" in run and run["bottleneck"] != bottleneck_of(run.get("busContention") or {}):
        errors.append("bottleneck: is not the chip with the largest busContention share")
    return errors


def sidecar_errors(doc) -> list[str]:
    errors = validate.check_schema(validate.load_schema("benchmark"), doc)
    if errors or not isinstance(doc, dict):
        return errors
    keys = [(r["version"], r["variant"]) for r in doc["runs"]]
    if len(set(keys)) != len(keys):
        errors.append("runs: more than one run for the same (version, variant)")
    for i, run in enumerate(doc["runs"]):
        errors += [f"runs[{i}]: {e}" for e in run_errors(run)]
    return errors


# ---------------------------------------------------------------- measure

def download(url: str, dest: Path, max_bytes: int = DEFAULT_MAX_BYTES, *, fetch=polite_http.fetch) -> tuple[str, int]:
    """Download `url` to `dest` with a size cap. Returns (sha256 hex, size). Raises polite_http.FetchError."""
    resp = fetch(url, max_bytes=max_bytes + 1, timeout=120)
    if resp.status != 200:
        raise polite_http.FetchError(f"HTTP {resp.status}")
    if len(resp.body) > max_bytes:
        raise polite_http.FetchError(f"larger than the {max_bytes} byte limit")
    Path(dest).write_bytes(resp.body)
    return hashlib.sha256(resp.body).hexdigest(), len(resp.body)


_ENV_KEEP = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH",
             "SDL_VIDEODRIVER", "SDL_AUDIODRIVER", "XDG_RUNTIME_DIR")


def run_emulator(argv: list[str], timeout: float = DEFAULT_TIMEOUT) -> dict:
    """Run the benchmark command (no shell, scrubbed environment) and return the JSON object it printed."""
    env = {k: v for k, v in os.environ.items() if k in _ENV_KEEP or k.startswith("VJ_")}
    try:
        proc = subprocess.run(argv, timeout=timeout, shell=False, capture_output=True, text=True, errors="replace",
                              stdin=subprocess.DEVNULL, env=env)
    except subprocess.TimeoutExpired:
        raise BenchError(f"timed out after {timeout:g} s") from None
    except OSError as exc:
        raise BenchError(f"could not start the emulator command: {exc.strerror or exc}") from None
    if proc.returncode != 0:
        raise BenchError(f"emulator exited with status {proc.returncode}")
    return parse_output(proc.stdout)


def parse_output(stdout: str) -> dict:
    if len(stdout) > MAX_STDOUT:
        raise BenchError("emulator printed more than 1 MiB")
    lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("{")]
    for text in [stdout] + lines[-1:]:  # the whole output, else the last line that looks like an object
        try:
            data = json.loads(text)
        except ValueError:
            continue
        if isinstance(data, dict):
            return data
    raise BenchError("emulator did not print a JSON object on stdout")


def video_for(entry: dict, asset: dict) -> str:
    hardware = entry.get("hardware") if isinstance(entry.get("hardware"), dict) else {}
    return "pal" if "pal" in str(asset.get("variant") or "").split("-") or hardware.get("video") == ["pal"] else "ntsc"


def default_emulator(env=os.environ) -> dict:
    return {"name": env.get("BENCH_EMULATOR_NAME") or "virtualjaguar-libretro",
            "version": env.get("BENCH_EMULATOR_VERSION") or "", "commit": env.get("BENCH_EMULATOR_COMMIT") or ""}


def default_runner(env=os.environ) -> dict:
    return {"os": env.get("BENCH_RUNNER_OS") or f"{platform.system()}-{platform.release()}".lower(),
            "cpu": platform.machine() or "unknown"}


def measure_asset(entry: dict, release: dict, asset: dict, *, argv: list[str], frames: int, timeout: float,
                  max_bytes: int, download=download, run=run_emulator, emulator=None, runner=None,
                  now: str | None = None) -> tuple[str, str, dict | None]:
    """Returns (status, detail, run): status is measured | skipped | failed."""
    if isinstance(asset.get("fileSize"), int) and asset["fileSize"] > max_bytes:
        return "skipped", f"file is larger than the {max_bytes} byte cap", None
    video = video_for(entry, asset)
    tmp = tempfile.mkdtemp(prefix="jhi-bench-")
    try:
        rom = Path(tmp) / f"rom.{asset['format']}"
        try:
            digest, _size = download(asset["downloadURL"], rom, max_bytes)
        except polite_http.FetchError as exc:
            return "skipped", f"download failed: {str(exc)[:200]}", None
        if digest != asset["sha256"]:
            return "skipped", "checksum mismatch: the download is not the file the entry lists (not run)", None
        args = [a.replace("{rom}", str(rom)).replace("{frames}", str(frames)).replace("{video}", video) for a in argv]
        try:
            raw = run(args, timeout)
        except BenchError as exc:
            return "failed", str(exc)[:200], None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)  # the ROM is never kept
    result = normalize(raw, version=release["version"], variant=asset["variant"], sha256=asset["sha256"],
                       measured_at=now, video=video, frames=frames, emulator=emulator, runner=runner)
    errors = run_errors(result)
    if errors:
        return "failed", "unusable emulator output: " + "; ".join(errors)[:200], None
    return "measured", "", result


def sidecar_path(entry_id: str, root: str | Path | None = None) -> Path:
    publisher, slug = entry_id.split("/")
    return Path(root or common.ROOT) / BENCH_DIR / publisher / f"{slug}.json"


def _load_sidecar(entry_id: str, root) -> dict:
    try:
        doc = common.load_json(sidecar_path(entry_id, root))
    except (OSError, ValueError):
        doc = None
    return doc if isinstance(doc, dict) and isinstance(doc.get("runs"), list) else {"runs": []}


def measure(root: str | Path | None, out_dir: str | Path, *, entry_ids: list[str] | None = None, cmd: str,
            frames: int = DEFAULT_FRAMES, timeout: float = DEFAULT_TIMEOUT, max_bytes: int = DEFAULT_MAX_BYTES,
            skip_measured: bool = False, download=download, run=run_emulator, emulator: dict | None = None,
            runner: dict | None = None, now: str | None = None) -> list[dict]:
    """Benchmark every eligible asset; write raw results + report.md into out_dir. Returns the report rows."""
    root, out_dir = Path(root or common.ROOT), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    argv = shlex.split(cmd)
    if not argv:
        raise BenchError("BENCH_CMD is empty")
    publishers, block = common.load_publishers(root), common.load_blocklist(root)
    entries = {e["id"]: e for e in common.load_entries(root) if isinstance(e, dict) and ID_RE.match(str(e.get("id")))}
    rows: list[dict] = []

    def row(entry_id, version, variant, status, detail=""):
        rows.append({"entry": entry_id, "version": version, "variant": variant, "status": status, "detail": detail})

    for entry_id in sorted(entries) if entry_ids is None else entry_ids:
        entry = entries.get(entry_id)
        if entry is None:
            row(entry_id, "", "", "skipped", "no such entry")
            continue
        if entry_id in block["entries"] or entry.get("publisher") in block["publishers"]:
            row(entry_id, "", "", "skipped", "on the blocklist")
            continue
        done = {(r.get("version"), r.get("variant"), r.get("sha256")) for r in _load_sidecar(entry_id, root)["runs"]
                if isinstance(r, dict) and not r.get("sample")} if skip_measured else set()
        for release, asset, reason in classify(entry, publishers.get(entry.get("publisher"))):
            version, variant = str(release.get("version")), str(asset.get("variant"))
            if reason:
                row(entry_id, version, variant, "skipped", reason)
            elif (version, variant, asset.get("sha256")) in done:
                row(entry_id, version, variant, "skipped", "this file already has a measurement")
            else:
                status, detail, result = measure_asset(
                    entry, release, asset, argv=argv, frames=frames, timeout=timeout, max_bytes=max_bytes,
                    download=download, run=run, emulator=emulator or default_emulator(),
                    runner=runner or default_runner(), now=now)
                if result:
                    name = f"{entry_id.replace('/', '__')}__{version}__{variant}.json"
                    common.write_json(out_dir / name, {"entry": entry_id, "run": result})
                    detail = _summary(result)
                row(entry_id, version, variant, status, detail)
    (out_dir / "report.md").write_text(render_report("Benchmark run", rows), encoding="utf-8")
    return rows


def _summary(run: dict) -> str:
    parts = []
    if "gameFps" in run:
        parts.append(f"game {run['gameFps']['avg']:g} fps")
    if "hostFps" in run:
        parts.append(f"host {run['hostFps']['avg']:g} fps")
    if "bottleneck" in run:
        parts.append(f"bottleneck {run['bottleneck']}")
    return ", ".join(parts)


def _cell(text) -> str:
    return re.sub(r"[^A-Za-z0-9 ._+:,;()'/-]", " ", str(text))[:160]


def render_report(title: str, rows: list[dict]) -> str:
    counts = {s: sum(r["status"] == s for r in rows) for s in sorted({r["status"] for r in rows})}
    lines = [f"## {title}", "", ", ".join(f"{n} {s}" for s, n in counts.items()) or "Nothing to do.", ""]
    if rows:
        lines += ["| Entry | Version | Variant | Status | Detail |", "| --- | --- | --- | --- | --- |"]
        lines += [f"| {_cell(r['entry'])} | {_cell(r['version'])} | {_cell(r['variant'])} | {_cell(r['status'])} "
                  f"| {_cell(r['detail'])} |" for r in rows]
    lines += ["", "Host fps and frame times describe the emulator on a shared CI runner, not a console. "
              "See specs/BENCHMARKS.md."]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- ingest (input is untrusted)

_STABLE = ("sha256", "emulator", "video", "frames", "gameFps", "busContention", "bottleneck")


def ingest(in_dir: str | Path, root: str | Path | None = None, *, today: str | None = None) -> tuple[bool, list[dict]]:
    """Merge validated results from in_dir into the sidecars. Returns (changed, report rows)."""
    root, in_dir = Path(root or common.ROOT), Path(in_dir)
    publishers, block = common.load_publishers(root), common.load_blocklist(root)
    rows: list[dict] = []
    accepted: dict[str, list[dict]] = {}
    entries: dict[str, dict] = {}
    files = sorted(p for p in in_dir.glob("*.json") if p.is_file() and not p.is_symlink()) if in_dir.is_dir() else []
    for path in files[:MAX_RESULT_FILES]:
        shown = _cell(path.name)

        def reject(why, entry_id="", run=None):
            run = run if isinstance(run, dict) else {}
            rows.append({"entry": entry_id or shown, "version": run.get("version", ""),
                         "variant": run.get("variant", ""), "status": "rejected", "detail": why})

        try:
            if path.stat().st_size > MAX_RESULT_BYTES:
                raise ValueError("file too large")
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            reject("not a small JSON file")
            continue
        if not isinstance(data, dict) or set(data) != {"entry", "run"}:
            reject("not a result file ({entry, run})")
            continue
        entry_id, run = data["entry"], data["run"]
        if not isinstance(entry_id, str) or not ID_RE.match(entry_id):
            reject("bad entry id")
            continue
        errors = run_errors(run)
        if errors:
            reject("invalid run: " + errors[0], entry_id)
            continue
        if run["source"] != "ci" or run.get("sample"):
            reject("only real CI measurements are accepted here", entry_id, run)
            continue
        if entry_id not in entries:
            try:
                entries[entry_id] = common.load_json(common.entry_path(*entry_id.split("/"), root=root))
            except (OSError, ValueError):
                entries[entry_id] = None
        entry = entries[entry_id]
        if not isinstance(entry, dict) or entry.get("id") != entry_id:
            reject("unknown entry", entry_id, run)
            continue
        if entry_id in block["entries"] or entry.get("publisher") in block["publishers"]:
            reject("entry is on the blocklist", entry_id, run)
            continue
        known = {(str(rel.get("version")), a.get("variant"), a.get("sha256"))
                 for rel, a in eligible_assets(entry, publishers.get(entry.get("publisher")), all_releases=True)}
        if (run["version"], run["variant"], run["sha256"]) not in known:
            reject("does not match an eligible file of the entry (version, variant, sha256)", entry_id, run)
            continue
        accepted.setdefault(entry_id, []).append(run)

    changed = False
    for entry_id, runs in sorted(accepted.items()):
        doc = _load_sidecar(entry_id, root)
        merged = {(r.get("version"), r.get("variant")): r for r in doc["runs"] if isinstance(r, dict)}
        touched = False
        for run in runs:
            key = (run["version"], run["variant"])
            old = merged.get(key)
            if old and not old.get("sample") and all(old.get(k) == run.get(k) for k in _STABLE):
                status, detail = "unchanged", "same file, emulator and emulated results as the stored run"
            else:
                merged[key], touched = run, True
                status, detail = ("updated" if old else "added"), _summary(run)
            rows.append({"entry": entry_id, "version": key[0], "variant": key[1], "status": status, "detail": detail})
        if touched:
            order = [(str(rel.get("version")), a.get("variant")) for rel in entries[entry_id].get("releases") or []
                     if isinstance(rel, dict) for a in rel.get("assets") or [] if isinstance(a, dict)]
            ranked = sorted(merged, key=lambda k: (order.index(k) if k in order else len(order), str(k)))
            common.write_json(sidecar_path(entry_id, root), {
                "entry": entry_id, "updatedAt": today or common.today(), "runs": [merged[k] for k in ranked]})
            changed = True
    return changed, rows


# ---------------------------------------------------------------- CLI

def _output(name: str, value: str) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(f"{name}={value}\n")


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--measure", action="store_true")
    mode.add_argument("--ingest", metavar="DIR")
    ap.add_argument("--entry", action="append", default=[], metavar="ID")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--out", metavar="DIR")
    ap.add_argument("--report", metavar="PATH", help="ingest: write the markdown summary here")
    ap.add_argument("--frames", type=int, default=DEFAULT_FRAMES)
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    ap.add_argument("--skip-measured", action="store_true", help="skip files whose sha256 already has a run")
    args = ap.parse_args(argv)

    if args.ingest:
        changed, rows = ingest(args.ingest, root)
        report = render_report("Benchmark results", rows)
        if args.report:
            Path(args.report).write_text(report, encoding="utf-8")
        print(report)
        _output("changed", "true" if changed else "false")
        return 0

    cmd = os.environ.get("BENCH_CMD", "").strip()
    if not cmd:
        print("BENCH_CMD is not set; nothing can be measured.", file=sys.stderr)
        return 1
    if not args.out or args.all == bool(args.entry) or args.frames < 1:
        ap.error("--measure needs --out DIR, a positive --frames, and either --all or --entry ID")
    rows = measure(root, args.out, entry_ids=None if args.all else args.entry, cmd=cmd, frames=args.frames,
                   timeout=args.timeout, max_bytes=args.max_bytes, skip_measured=args.skip_measured)
    print((Path(args.out) / "report.md").read_text(encoding="utf-8"))
    _output("measured", str(sum(r["status"] == "measured" for r in rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
