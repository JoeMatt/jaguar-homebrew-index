#!/usr/bin/env python3
"""Build catalog.json, publishers.json and the static JSON API under dist/ (stdlib only).

Also holds the helpers the other builders share: load_visible(), entry_summary(), publisher_summary().
"""
from __future__ import annotations

import copy
import json
import math
import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

import common


def site_url() -> str:
    return (os.environ.get("SITE_URL") or common.SITE_URL).rstrip("/")


def dist_dir(root=None, dist=None) -> Path:
    return Path(dist) if dist else Path(root or common.ROOT) / common.DIST_DIR


def is_verified(pub: dict) -> bool:
    return any(isinstance(a, dict) and (a.get("proof") or {}).get("status") == "verified"
               for a in pub.get("accounts") or [])


def _blocked(url, hosts: list[str]) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower() if isinstance(url, str) else ""
    except ValueError:
        return True
    return any(host == h or host.endswith("." + h) for h in hosts)


def _slug_ok(value) -> bool:
    return isinstance(value, str) and bool(common.SLUG_RE.match(value))


def load_visible(root=None) -> tuple[dict[str, dict], list[dict]]:
    """Publishers and entries that may be published: not hidden, not blocklisted, sane slugs."""
    block = common.load_blocklist(root)
    hosts = [h.lower() for h in block["hosts"]]
    pubs = {
        slug: pub for slug, pub in common.load_publishers(root).items()
        if isinstance(pub, dict) and _slug_ok(slug) and pub.get("slug") == slug
        and not pub.get("hidden") and slug not in block["publishers"]
    }
    entries = []
    for entry in common.load_entries(root):
        pub, slug = entry.get("publisher"), entry.get("slug")
        if not (_slug_ok(pub) and _slug_ok(slug)) or pub not in pubs:
            continue
        if entry.get("id") != f"{pub}/{slug}" or entry["id"] in block["entries"]:
            continue
        entry = copy.deepcopy(entry)
        for rel in entry.get("releases") or []:
            rel["assets"] = [a for a in rel.get("assets") or [] if not _blocked(a.get("downloadURL"), hosts)]
        entries.append(entry)
    entries.sort(key=lambda e: e["id"])
    entries.sort(key=lambda e: str(e.get("updatedAt", "")), reverse=True)
    return pubs, entries


def latest_release(entry: dict) -> dict | None:
    releases = entry.get("releases") or []
    return max(releases, key=lambda r: str(r.get("date", ""))) if releases else None


def entry_url(entry: dict) -> str:
    return f"{site_url()}/entries/{entry['publisher']}/{entry['slug']}/"


def publisher_url(slug: str) -> str:
    return f"{site_url()}/publishers/{slug}/"


def num(value) -> float | None:
    """A finite, non-negative number from untrusted JSON (numeric strings are accepted), else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        value = float(value)
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def load_benchmarks(entry: dict, root=None) -> list[dict]:
    """Runs from the sidecar benchmarks/<publisher>/<slug>.json, newest first. The file is untrusted:
    anything missing or malformed yields [] (or drops that run) instead of failing the build."""
    path = Path(root or common.ROOT) / "benchmarks" / entry["publisher"] / f"{entry['slug']}.json"
    try:
        doc = common.load_json(path) if path.is_file() else None
        json.dumps(doc, allow_nan=False)  # NaN / Infinity would make the published JSON invalid
    except (OSError, ValueError, RecursionError):
        return []
    if not isinstance(doc, dict) or doc.get("entry", entry["id"]) != entry["id"] or not isinstance(doc.get("runs"), list):
        return []
    runs = [r for r in doc["runs"] if isinstance(r, dict)][:100]
    return sorted(runs, key=lambda r: str(r.get("measuredAt", "")), reverse=True)


def benchmark_summary(runs: list[dict]) -> dict | None:
    if not runs:
        return None
    run = runs[0]
    fps = run.get("gameFps")
    text = lambda v: v[:40] if isinstance(v, str) and v else None  # noqa: E731
    return {"gameFps": num(fps.get("avg")) if isinstance(fps, dict) else None, "bottleneck": text(run.get("bottleneck")),
            "measuredAt": text(run.get("measuredAt")) or "", "source": text(run.get("source")) or "",
            "sample": run.get("sample") is True}


def tested_on(entry: dict) -> list[str]:
    value = entry.get("testedOn")
    return [t for t in ("hardware", "emulator") if isinstance(value, list) and t in value]


def issue_number(entry: dict) -> int | None:
    issue = entry.get("issue")
    return issue if isinstance(issue, int) and not isinstance(issue, bool) and issue > 0 else None


def summaries_for(entries: list[dict], pubs: dict, root=None) -> tuple[list[dict], dict[str, list[dict]]]:
    """(summaries with votes and benchmark filled in, {entry id: benchmark runs})."""
    votes = common.load_votes(root)
    runs = {e["id"]: load_benchmarks(e, root) for e in entries}
    return [entry_summary(e, pubs[e["publisher"]], votes.get(e["id"], 0), runs[e["id"]]) for e in entries], runs


def entry_summary(entry: dict, pub: dict, votes: int = 0, runs: list[dict] | None = None) -> dict:
    latest = latest_release(entry)
    return {
        "id": entry["id"],
        "slug": entry["slug"],
        "publisher": entry["publisher"],
        "publisherName": pub.get("displayName") or entry["publisher"],
        "publisherVerified": is_verified(pub),
        "title": entry.get("title", ""),
        "summary": entry.get("summary", ""),
        "kind": entry.get("kind", ""),
        "status": entry.get("status", ""),
        "distribution": entry.get("distribution", "full-rom"),
        "tags": entry.get("tags") or [],
        "hardware": entry.get("hardware") or {},
        "license": entry.get("license", ""),
        "iconURL": (entry.get("media") or {}).get("iconURL", ""),
        "latestRelease": latest and {
            "version": latest.get("version", ""), "date": latest.get("date", ""),
            "channel": latest.get("channel", ""), "assets": latest.get("assets") or [],
        },
        "releaseCount": len(entry.get("releases") or []),
        "votes": votes,
        "issue": issue_number(entry),
        "testedOn": tested_on(entry),
        "benchmark": benchmark_summary(runs or []),
        "addedAt": entry.get("addedAt", ""),
        "updatedAt": entry.get("updatedAt", ""),
        "url": entry_url(entry),
        "apiURL": f"{site_url()}/api/v1/entries/{entry['publisher']}/{entry['slug']}.json",
    }


def publisher_summary(pub: dict, entry_count: int = 0) -> dict:
    slug = pub["slug"]
    return {
        "slug": slug,
        "displayName": pub.get("displayName") or slug,
        "bio": pub.get("bio", ""),
        "avatarURL": pub.get("avatarURL", ""),
        "links": pub.get("links") or [],
        "verified": is_verified(pub),
        "accounts": [
            {"platform": a.get("platform", ""), "account": a.get("account", ""), "url": a.get("url", ""),
             "verified": (a.get("proof") or {}).get("status") == "verified",
             "method": (a.get("proof") or {}).get("method", "")}
            for a in pub.get("accounts") or [] if isinstance(a, dict)
        ],
        "entryCount": entry_count,
        "addedAt": pub.get("addedAt", ""),
        "url": publisher_url(slug),
        "apiURL": f"{site_url()}/api/v1/publishers/{slug}.json",
        "feedURL": f"{publisher_url(slug)}feed.xml",
        "jsonFeedURL": f"{publisher_url(slug)}feed.json",
    }


def build(root=None, dist=None) -> dict:
    out = dist_dir(root, dist)
    pubs, entries = load_visible(root)
    summaries, runs = summaries_for(entries, pubs, root)
    counts: dict[str, int] = {}
    for s in summaries:
        counts[s["publisher"]] = counts.get(s["publisher"], 0) + 1
    pub_summaries = {slug: publisher_summary(pub, counts.get(slug, 0)) for slug, pub in sorted(pubs.items())}
    stamp = common.now_iso()
    catalog = {"version": 1, "lastUpdated": stamp, "totalEntries": len(summaries), "entries": summaries}

    common.write_json(out / "catalog.json", catalog)
    (out / "catalog.min.json").write_text(
        json.dumps(catalog, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    common.write_json(out / "publishers.json", {
        "version": 1, "lastUpdated": stamp, "totalPublishers": len(pub_summaries),
        "publishers": list(pub_summaries.values()),
    })
    for entry, summary in zip(entries, summaries):
        full = dict(entry)
        full.update({"url": summary["url"], "apiURL": summary["apiURL"], "votes": summary["votes"],
                     "benchmarks": runs[entry["id"]],
                     "publisherInfo": pub_summaries[entry["publisher"]]})
        common.write_json(out / "api" / "v1" / "entries" / entry["publisher"] / f"{entry['slug']}.json", full)
    for slug, summary in pub_summaries.items():
        doc = dict(summary)
        doc["entries"] = [s for s in summaries if s["publisher"] == slug]
        common.write_json(out / "api" / "v1" / "publishers" / f"{slug}.json", doc)
    return catalog


def main(argv: list[str] | None = None, root=None, dist=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    catalog = build(root, dist or (args[0] if args else None))
    print(f"catalog: {catalog['totalEntries']} entries -> {dist_dir(root, dist or (args[0] if args else None))}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
