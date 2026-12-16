"""Check an entry's links: reachability, blocklist, checksums and publisher scope.

CLI: python3 scripts/check_links.py [--all | FILE...] [--no-checksums] [--json OUT]
"""
from __future__ import annotations

import argparse
import sys
from dataclasses import asdict, dataclass

import common
import ownership
import polite_http


@dataclass
class Finding:
    level: str  # "error" | "warning"
    path: str
    message: str


def _host_blocked(host: str, blocked: set[str]) -> bool:
    return any(host == b or host.endswith("." + b) for b in blocked)


def _reach(url: str, fetch, cache: dict) -> str | None:
    """None when reachable (2xx/3xx), otherwise a short reason. One request per URL per entry."""
    if url in cache:
        return cache[url]
    try:
        resp = fetch(url, method="HEAD")
        if resp.status in (403, 405, 501):
            resp = fetch(url, method="GET", max_bytes=1024, headers={"Range": "bytes=0-0"})
        reason = None if 200 <= resp.status < 400 else f"HTTP {resp.status}"
    except polite_http.FetchError as exc:
        reason = str(exc)
    cache[url] = reason
    return reason


def check_entry_with(entry: dict, *, publisher: dict | None, fetch, sha256_stream, verify_checksums: bool,
                     blocked_hosts) -> list[Finding]:
    findings: list[Finding] = []
    blocked = {str(h).lower() for h in blocked_hosts or []}
    cache: dict = {}

    def usable(url, path: str, level: str) -> bool:
        if not polite_http.is_public_https_url(url):
            findings.append(Finding(level, path, f"not a public https URL: {str(url)[:200]}"))
            return False
        if _host_blocked(polite_http.host_of(url), blocked):
            findings.append(Finding("error", path, f"host is on the blocklist: {polite_http.host_of(url)}"))
            return False
        return True

    for r, release in enumerate(entry.get("releases") or []):
        for a, asset in enumerate((release or {}).get("assets") or []):
            base = f"releases[{r}].assets[{a}]"
            path, url = f"{base}.downloadURL", (asset or {}).get("downloadURL")
            if not usable(url, path, "error"):
                continue
            direct = bool(asset.get("direct"))
            if direct and publisher is not None and not ownership.url_in_scope(url, publisher):
                findings.append(Finding("warning", path, "direct download is not under one of the publisher's "
                                        "verified accounts; a reviewer should confirm the publisher controls it"))
            reason = _reach(url, fetch, cache)
            if reason:
                findings.append(Finding("error", path, f"not reachable: {reason}"))
                continue
            if not (direct and verify_checksums):
                continue
            try:
                digest, size = sha256_stream(url)
            except polite_http.FetchError as exc:
                findings.append(Finding("error", path, f"could not download for checksum: {exc}"))
                continue
            want = str(asset.get("sha256") or "").lower()
            if digest.lower() != want:
                findings.append(Finding("error", f"{base}.sha256", f"sha256 mismatch: file is {digest}, entry says {want or '(none)'}"))
            if asset.get("fileSize") != size:
                findings.append(Finding("error", f"{base}.fileSize", f"fileSize mismatch: file is {size} bytes, entry says {asset.get('fileSize')}"))

    extra = [("homepageURL", entry.get("homepageURL"))]
    extra += [(f"sources[{i}].url", (s or {}).get("url")) for i, s in enumerate(entry.get("sources") or [])]
    for path, url in extra:
        if not url or not usable(url, path, "warning"):
            continue
        reason = _reach(url, fetch, cache)
        if reason:
            findings.append(Finding("warning", path, f"not reachable: {reason}"))
    return findings


def check_entry(entry: dict, *, publisher: dict | None = None, fetch=polite_http.fetch,
                sha256_stream=polite_http.sha256_stream, verify_checksums=True) -> list[Finding]:
    return check_entry_with(entry, publisher=publisher, fetch=fetch, sha256_stream=sha256_stream,
                            verify_checksums=verify_checksums, blocked_hosts=common.load_blocklist()["hosts"])


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("files", nargs="*")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--no-checksums", action="store_true")
    ap.add_argument("--json", metavar="OUT")
    args = ap.parse_args(argv)
    if not args.all and not args.files:
        ap.error("give entry files or --all")
    entries = common.load_entries() if args.all else [common.load_json(f) for f in args.files]
    publishers = common.load_publishers()
    report, errors = {}, 0
    for entry in entries:
        found = check_entry(entry, publisher=publishers.get(entry.get("publisher")),
                            verify_checksums=not args.no_checksums)
        report[entry.get("id", "?")] = [asdict(f) for f in found]
        errors += sum(1 for f in found if f.level == "error")
        print(f"{entry.get('id', '?')}: {'ok' if not found else str(len(found)) + ' finding(s)'}")
        for f in found:
            print(f"  [{f.level}] {f.path}: {f.message}")
    if args.json:
        common.write_json(args.json, report)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
