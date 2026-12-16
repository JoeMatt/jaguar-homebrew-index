#!/usr/bin/env python3
"""Nightly: read the thumbs-up count on each entry's submission issue and write votes.json (stdlib only).

A vote is a "+1" reaction on the issue an entry was submitted from, so "most voted" needs no server.
Env: GITHUB_REPOSITORY (owner/name), optional GITHUB_TOKEN. Appends changed=true|false to $GITHUB_OUTPUT.
A failed request keeps the previous count; nothing is ever deleted except counts for entries that are gone.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import common
import polite_http

REPO_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")
API = "https://api.github.com/repos/{repo}/issues/{number}"


def _count(response) -> int | None:
    """The "+1" reaction total from an issue API response, or None when it cannot be read."""
    if getattr(response, "status", 0) != 200:
        return None
    try:
        value = json.loads(response.text)["reactions"]["+1"]
    except (ValueError, KeyError, TypeError):
        return None
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def update(root=None, *, repo: str, token: str = "", fetch=polite_http.fetch) -> tuple[dict, bool, list[str]]:
    """Returns (votes, changed, failures). Writes votes.json only when a count changed or the file is missing."""
    base = Path(root or common.ROOT)
    if not REPO_RE.match(repo or ""):
        raise ValueError("GITHUB_REPOSITORY must look like owner/name")
    previous = common.load_votes(base)
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    votes: dict[str, int] = {}
    failures: list[str] = []
    for entry in common.load_entries(base):
        entry_id, issue = entry.get("id"), entry.get("issue")
        if not isinstance(entry_id, str) or not isinstance(issue, int) or isinstance(issue, bool) or issue < 1:
            continue
        try:
            count = _count(fetch(API.format(repo=repo, number=issue), headers=headers))
        except polite_http.FetchError:
            count = None
        if count is None:
            failures.append(entry_id)
            if entry_id in previous:
                votes[entry_id] = previous[entry_id]
        else:
            votes[entry_id] = count
    path = base / "votes.json"
    changed = votes != previous or not path.exists()
    if changed:
        common.write_json(path, {"updatedAt": common.now_iso(), "votes": dict(sorted(votes.items()))})
    return votes, changed, failures


def main(argv=None, root=None, fetch=polite_http.fetch) -> int:
    try:
        votes, changed, failures = update(root, repo=os.environ.get("GITHUB_REPOSITORY", ""),
                                          token=os.environ.get("GITHUB_TOKEN", ""), fetch=fetch)
    except ValueError as exc:
        print(f"votes: {exc}", file=sys.stderr)
        return 2
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"changed={'true' if changed else 'false'}\n")
    print(f"votes: {len(votes)} entr{'y' if len(votes) == 1 else 'ies'}, {len(failures)} kept from the last run, "
          f"{'updated' if changed else 'unchanged'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
