# Benchmarks

A GitHub Actions job runs each eligible ROM headless through Virtual Jaguar and stores the numbers next to the
entry, in `benchmarks/<publisher>/<slug>.json` (schema: `schema/benchmark.schema.json`). The site build publishes
that sidecar with the entry. Code: `scripts/run_benchmarks.py`, workflow: `.github/workflows/benchmark.yml`.

## What is measured

One run per (release version, variant); a newer run replaces the older one.

| Field | Meaning | Describes |
| --- | --- | --- |
| `gameFps.avg/min` | Frames the game itself presents per emulated second: what a player sees on a console | the emulated machine |
| `busContention.<chip>` | Share of bus time per chip, 0..1. Chips: `m68k`, `gpu`, `dsp`, `blitter`, `op` | the emulated machine |
| `bottleneck` | The chip with the largest share (computed here, not taken from the emulator) | the emulated machine |
| `hostFps.avg` | How fast the emulator ran | the CI runner |
| `frameTimeMs.avg/p50/p95/p99/max` | Wall-clock time per emulated frame | the CI runner |
| `frames`, `video` | Frames run (default 3600 = 60 s NTSC) and the video mode used | the run |
| `sha256` | The exact file measured: the same checksum the entry lists | the run |
| `emulator`, `runner`, `measuredAt` | Emulator name/version/commit, runner OS/CPU, UTC time | the run |
| `source` | `ci`, or `hardware` (reserved for real-console measurements) | the run |
| `sample` | `true` marks made-up demo data, as in `benchmarks/example-dev/jag-demo.json` | the run |

Every metric block is optional; a run needs at least one of `gameFps`, `frameTimeMs`, `busContention`.

**Honesty note.** `hostFps` and `frameTimeMs` say how fast the emulator ran on a shared CI machine. They are not
console performance, vary from run to run, and are only good for spotting unusually heavy titles. `gameFps` and
`busContention` describe the emulated Jaguar, so they are only as right as the emulator is accurate: label them
"measured in Virtual Jaguar <version>", never "on a Jaguar". The run is unattended from power-on with no input, so it
measures boot, title and attract mode, not gameplay.

## Which files are measured

All of these must hold (`eligible_assets`; the report says why anything was skipped):

1. The entry does not set `"allowBenchmark": false` (the publisher's opt-out).
2. The asset is `direct: true`, `access: "free"`, has a `sha256`, and its format is one of
   `j64 jag rom abs cof bin`. Landing pages, paid, name-your-price and patron files are never fetched.
3. Rights: the publisher has a verified account whose proof method is not `maintainer` (the author submitted it
   themselves), **or** the entry's `license` is in the redistributable SPDX list in the script (MIT, BSD, Apache-2.0,
   GPL, LGPL, MPL-2.0, Zlib, Unlicense, CC0-1.0, CC-BY-4.0, CC-BY-SA-4.0, ...).
4. Not hidden, not on the blocklist. Only the latest release, at most 16 MiB.

The download must match the entry's `sha256` before the emulator starts; a mismatch is skipped and reported. The ROM
lives in a temp folder for the length of the run and is then deleted: never stored, cached or uploaded.

## What the runner must print

`BENCH_CMD` is split with `shlex` and run without a shell; `{rom}`, `{frames}` and `{video}` (`ntsc`/`pal`) are
substituted in each argument. Exit status 0 and one JSON object on stdout (earlier log lines are tolerated; the last
line starting with `{` is used). Expected keys, all optional, unknown keys ignored:

```json
{"frames": 3600,
 "gameFps": {"avg": 30.0, "min": 20.0},
 "hostFps": {"avg": 412.3},
 "frameTimeMs": {"avg": 2.4, "p50": 2.3, "p95": 3.1, "p99": 4.0, "max": 9.8},
 "busContention": {"m68k": 0.31, "gpu": 0.42, "dsp": 0.08, "blitter": 0.15, "op": 0.04},
 "emulator": {"name": "virtualjaguar-libretro", "version": "3.16.0", "commit": "abc1234"}}
```

Shares are fractions (0..1), not percentages; out-of-range or non-numeric values are dropped, numbers are rounded to
3 decimals. Flat snake_case names (`game_fps_avg`, `frame_time_ms_p95`, ...) and the chip aliases `cpu`/`68k`,
`blit`, `objectProcessor` are accepted too. This format is **not final**: the mapping is one table (`RAW_MAP`,
`BUS_KEYS`, `CHIP_ALIASES`) at the top of `scripts/run_benchmarks.py`.

## Security: two jobs

- `measure` executes third-party code (the ROM, inside the emulator). It has `contents: read`, no secrets, no
  persisted git credentials, a scrubbed environment for the emulator process, and a timeout. Its only output is an
  artifact of small JSON files.
- `publish` never runs a ROM. It treats the artifact as untrusted: a result is kept only if it validates against the
  schema, has `source: "ci"` and no `sample` flag, names an existing entry, and its (version, variant, sha256) match
  an eligible file of that entry. It writes its own report for the pull request body (the artifact's `report.md` is
  shown only in the measure job's summary), then pushes `benchmarks/update` and opens or updates one pull request.
  A maintainer merges; nothing is automatic. A re-run with the same file, emulator and emulated results changes
  nothing, so there is no weekly noise.

The whole workflow is skipped until the repository variable `BENCH_CMD` is set. `VJ_REF` pins the emulator revision.

## Run locally

```sh
BENCH_CMD='/path/to/vj-headless --bench --frames {frames} --video {video} --json {rom}' \
  python3 scripts/run_benchmarks.py --measure --all --out /tmp/bench
python3 scripts/run_benchmarks.py --ingest /tmp/bench        # merges into benchmarks/
```

Options: `--entry publisher/slug` (repeatable) instead of `--all`, `--frames N`, `--timeout SECONDS` (180),
`--max-bytes N`, `--skip-measured` (skip files whose sha256 already has a run). The flags in the example command are
placeholders.

## Open items

- The real CLI flags and the build step: both wait on the per-chip profiler pull request (draft). The workflow's
  build step is a marked TODO.
- Run the emulator without network access (for example `unshare -n` or bubblewrap inside `BENCH_CMD`).
- Jaguar CD images (`cdi`, `cue`/`bin` sets): not measured yet; needs a BIOS and multi-file downloads.
- Real-hardware submissions (`source: "hardware"`): field reserved; needs a submission form and a review rule.
- Scripted input (a movie file per entry) so gameplay, not the attract mode, is measured.
- Entry opt-out: `allowBenchmark` is read from the entry; the entry schema and submission form have to carry it.
