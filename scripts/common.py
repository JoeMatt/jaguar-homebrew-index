"""Shared paths and helpers for the Jaguar homebrew index scripts (stdlib only)."""
from __future__ import annotations

import datetime as _dt
import json
import os
import re
from pathlib import Path

ROOT = Path(os.environ.get("JHI_ROOT") or Path(__file__).resolve().parent.parent)
PUBLISHERS_DIR = "publishers"
ENTRIES_DIR = "entries"
DIST_DIR = "dist"
VERIFY_FILE = ".jaguar-homebrew-index"
WELL_KNOWN_PATH = "/.well-known/jaguar-homebrew-index.txt"
TOKEN_PREFIX = "jhi-verify-"
SITE_URL = (os.environ.get("SITE_URL") or "https://jaguar-homebrew.example").rstrip("/")
USER_AGENT = "jaguar-homebrew-index-bot/0.1"
PLATFORMS = ("github", "codeberg", "itch", "patreon", "url")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}[a-z0-9]$|^[a-z0-9]$")


def token_for_issue(issue_number: int | str) -> str:
    return f"{TOKEN_PREFIX}{int(issue_number)}"


def today() -> str:
    """Today's date as YYYY-MM-DD (UTC). Tests may pin it with JHI_TODAY."""
    return os.environ.get("JHI_TODAY") or _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")


def now_iso() -> str:
    pinned = os.environ.get("JHI_TODAY")
    if pinned:
        return f"{pinned}T00:00:00Z"
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:64].strip("-")


def load_json(path: str | Path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path: str | Path, obj) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, indent=2, ensure_ascii=False)
        fh.write("\n")


def publisher_path(slug: str, root: str | Path | None = None) -> Path:
    return Path(root or ROOT) / PUBLISHERS_DIR / f"{slug}.json"


def entry_path(publisher: str, slug: str, root: str | Path | None = None) -> Path:
    return Path(root or ROOT) / ENTRIES_DIR / publisher / f"{slug}.json"


def load_publishers(root: str | Path | None = None) -> dict[str, dict]:
    base = Path(root or ROOT) / PUBLISHERS_DIR
    out: dict[str, dict] = {}
    for path in sorted(base.glob("*.json")):
        out[path.stem] = load_json(path)
    return out


def load_entries(root: str | Path | None = None) -> list[dict]:
    base = Path(root or ROOT) / ENTRIES_DIR
    entries = [load_json(p) for p in sorted(base.glob("*/*.json"))]
    return sorted(entries, key=lambda e: e.get("id", ""))


def load_blocklist(root: str | Path | None = None) -> dict[str, list[str]]:
    path = Path(root or ROOT) / "blocklist.json"
    data = load_json(path) if path.exists() else {}
    return {key: list(data.get(key, [])) for key in ("publishers", "hosts", "entries")}


def load_votes(root: str | Path | None = None) -> dict[str, int]:
    """{entry id: thumbs-up count} from votes.json (written by scripts/update_votes.py); {} when missing or malformed."""
    path = Path(root or ROOT) / "votes.json"
    try:
        votes = load_json(path).get("votes", {}) if path.exists() else {}
    except (OSError, ValueError, AttributeError):
        return {}
    if not isinstance(votes, dict):
        return {}
    return {k: v for k, v in votes.items() if isinstance(v, int) and not isinstance(v, bool) and v >= 0}
