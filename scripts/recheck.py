"""Nightly recheck: re-verify publisher account proofs and re-check every entry's links.

CLI: python3 scripts/recheck.py [--report PATH] [--no-checksums]
Writes link-health.json, updates proof.lastCheckedAt / failCount / status. Never deletes data.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import check_links
import common
import ownership
import polite_http

RECHECKABLE = ("repo-file", "page-token", "well-known")
FAIL_LIMIT = 3
HEALTH_FILE = "link-health.json"


def recheck(root=None, *, fetch=polite_http.fetch, sha256_stream=polite_http.sha256_stream,
            verify_checksums=True) -> dict:
    """Run the recheck on `root`. Returns {"health", "failures", "changed", "report"}."""
    root = Path(root or common.ROOT)
    publishers = common.load_publishers(root)
    blocked_hosts = common.load_blocklist(root)["hosts"]
    proofs: dict[str, dict] = {}
    changed = False
    lines_bad: list[str] = []

    for slug, pub in publishers.items():
        before = json.dumps(pub, sort_keys=True)
        for acct in pub.get("accounts") or []:
            proof = acct.get("proof")
            if not isinstance(proof, dict):
                continue
            key = f"{slug}:{acct.get('platform')}:{acct.get('account')}"
            if proof.get("method") not in RECHECKABLE:
                proofs[key] = {"ok": True, "detail": "not recheckable"}
                continue
            if proof.get("status") not in ("verified", "failing"):
                proofs[key] = {"ok": True, "detail": f"skipped (status {proof.get('status')})"}
                continue
            probe = {"platform": acct.get("platform"), "account": acct.get("account"), "url": acct.get("url"),
                     "location": proof.get("location") or acct.get("url")}
            result = ownership.verify(probe, token=proof.get("token") or "", fetch=fetch, env={})
            proofs[key] = {"ok": result.ok, "detail": result.detail}
            proof["lastCheckedAt"] = common.today()
            if result.ok:
                proof["failCount"] = 0
                proof["status"] = "verified"
            else:
                proof["failCount"] = int(proof.get("failCount") or 0) + 1
                if proof["failCount"] >= FAIL_LIMIT:
                    proof["status"] = "failing"
                lines_bad.append(f"- proof `{key}` failed ({proof['failCount']}x, status {proof['status']}): {result.detail}")
        if json.dumps(pub, sort_keys=True) != before:
            common.write_json(common.publisher_path(slug, root), pub)
            changed = True

    entries: dict[str, list[dict]] = {}
    for entry in common.load_entries(root):
        found = check_links.check_entry_with(entry, publisher=publishers.get(entry.get("publisher")), fetch=fetch,
                                             sha256_stream=sha256_stream, verify_checksums=verify_checksums,
                                             blocked_hosts=blocked_hosts)
        entry_id = entry.get("id", "?")
        entries[entry_id] = [{"path": f.path, "level": f.level, "message": f.message} for f in found]
        lines_bad += [f"- `{entry_id}` [{f.level}] {f.path}: {f.message}" for f in found]

    health = {"checkedAt": common.now_iso(), "entries": entries, "proofs": proofs}
    health_path = root / HEALTH_FILE
    try:
        old = common.load_json(health_path) if health_path.exists() else None
    except ValueError:
        old = None
    if not isinstance(old, dict) or old.get("entries") != entries or old.get("proofs") != proofs:
        changed = True
    common.write_json(health_path, health)

    failed_proofs = sum(1 for p in proofs.values() if not p["ok"])
    bad_entries = sum(1 for fs in entries.values() if any(f["level"] == "error" for f in fs))
    failures = failed_proofs + bad_entries
    report = "\n".join([
        "# Nightly recheck", "",
        f"Checked {len(proofs)} account proof(s) and {len(entries)} entr{'y' if len(entries) == 1 else 'ies'} "
        f"at {health['checkedAt']}.", "",
        f"- Failed proofs: {failed_proofs}",
        f"- Entries with errors: {bad_entries}", "",
        "## Details" if lines_bad else "Everything checked out.", *lines_bad, ""])
    return {"health": health, "failures": failures, "changed": changed, "report": report}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--report", metavar="PATH")
    ap.add_argument("--no-checksums", action="store_true")
    args = ap.parse_args(argv)
    out = recheck(verify_checksums=not args.no_checksums)
    print(out["report"])
    if args.report:
        Path(args.report).write_text(out["report"], encoding="utf-8")
    gh_out = os.environ.get("GITHUB_OUTPUT")
    if gh_out:
        with open(gh_out, "a", encoding="utf-8") as fh:
            fh.write(f"failures={out['failures']}\nchanged={'true' if out['changed'] else 'false'}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
