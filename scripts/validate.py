#!/usr/bin/env python3
"""Validate publisher and entry files against schema/*.json (stdlib only).

The schema files are the single source of truth; this module carries a small validator for the
JSON Schema subset they use, plus the cross-file checks from specs/CONTRACT.md.
CLI: python3 scripts/validate.py [FILE...]   (no args = everything), exit 1 on errors.
"""
from __future__ import annotations

import datetime as _dt
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

import common

SCHEMA_DIR = Path(__file__).resolve().parent.parent / "schema"
_TYPES = {
    "object": dict, "array": list, "string": str, "boolean": bool,
    "integer": int, "number": (int, float), "null": type(None),
}
_URL_BAD = re.compile(r"[\s\"'<>\\\x00-\x1f]")
_schemas: dict[str, dict] = {}


def load_schema(name: str) -> dict:
    if name not in _schemas:
        _schemas[name] = common.load_json(SCHEMA_DIR / f"{name}.schema.json")
    return _schemas[name]


def _is_type(value, name: str) -> bool:
    if name in ("integer", "number") and isinstance(value, bool):
        return False
    return isinstance(value, _TYPES[name])


def is_https_url(value) -> bool:
    if not isinstance(value, str) or not value.startswith("https://") or _URL_BAD.search(value):
        return False
    try:
        return bool(urlsplit(value).hostname)
    except ValueError:
        return False


def _join(path: str, key) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    return f"{path}.{key}" if path else str(key)


def check_schema(schema: dict, value, path: str = "", root: dict | None = None) -> list[str]:
    """Return error strings for `value` against the supported JSON Schema subset."""
    root = root or schema
    errors: list[str] = []

    def err(message: str, at: str = path) -> None:
        errors.append(f"{at}: {message}" if at else message)

    ref = schema.get("$ref")
    if ref:
        if not ref.startswith("#/$defs/") or ref[8:] not in root.get("$defs", {}):
            raise ValueError(f"unsupported $ref {ref!r}")
        errors += check_schema(root["$defs"][ref[8:]], value, path, root)
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, n) for n in names):
            err(f"expected {' or '.join(names)}, got {type(value).__name__}")
            return errors
    if "const" in schema and (value != schema["const"] or type(value) is not type(schema["const"])):
        err(f"must be {json.dumps(schema['const'])}")
    if "enum" in schema and value not in schema["enum"]:
        err(f"{json.dumps(value)[:60]} is not one of {', '.join(map(str, schema['enum']))}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            err(f"must be at least {schema['minLength']} character(s)")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            err(f"must be at most {schema['maxLength']} characters (got {len(value)})")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            err(f"{value[:60]!r} does not match pattern {schema['pattern']}")
        fmt = schema.get("format")
        if fmt == "uri" and not is_https_url(value):
            err(f"{value[:80]!r} must be a valid https:// URL")
        elif fmt == "date":
            try:
                _dt.date.fromisoformat(value)
            except ValueError:
                err(f"{value[:20]!r} is not a valid YYYY-MM-DD date")
    if _is_type(value, "number"):
        if "minimum" in schema and value < schema["minimum"]:
            err(f"must be >= {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            err(f"must be <= {schema['maximum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            err(f"needs at least {schema['minItems']} item(s)")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            err(f"has more than {schema['maxItems']} items")
        if schema.get("uniqueItems"):
            seen = [json.dumps(v, sort_keys=True) for v in value]
            if len(set(seen)) != len(seen):
                err("items must be unique")
        if "items" in schema:
            for i, item in enumerate(value):
                errors += check_schema(schema["items"], item, _join(path, i), root)
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                err(f"missing required property '{key}'")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, item in value.items():
            if key in props:
                errors += check_schema(props[key], item, _join(path, key), root)
            elif extra is False:
                err(f"unknown property '{key}'")
            elif isinstance(extra, dict):
                errors += check_schema(extra, item, _join(path, key), root)
    if "if" in schema and not check_schema(schema["if"], value, path, root):
        errors += check_schema(schema.get("then", {}), value, path, root)
    elif "if" in schema and "else" in schema:
        errors += check_schema(schema["else"], value, path, root)
    return errors


def _host(url) -> str:
    try:
        return (urlsplit(url).hostname or "").lower() if isinstance(url, str) else ""
    except ValueError:
        return ""


def _blocked_host(url, hosts) -> str:
    host = _host(url)
    return next((h for h in hosts if host and (host == h.lower() or host.endswith("." + h.lower()))), "")


def _blocklist(blocklist):
    if blocklist is not None:
        return {k: list(blocklist.get(k, [])) for k in ("publishers", "hosts", "entries")}
    try:
        return common.load_blocklist()
    except (OSError, ValueError):
        return {"publishers": [], "hosts": [], "entries": []}


def validate_publisher(pub: dict, *, path: str | Path | None = None, blocklist: dict | None = None) -> list[str]:
    errors = check_schema(load_schema("publisher"), pub)
    if not isinstance(pub, dict):
        return errors
    block = _blocklist(blocklist)
    slug = pub.get("slug")
    if path is not None and isinstance(slug, str) and Path(path).stem != slug:
        errors.append(f"slug: '{slug}' does not match file name '{Path(path).name}'")
    if slug in block["publishers"]:
        errors.append(f"slug: publisher '{slug}' is on the blocklist")
    seen = set()
    for i, acct in enumerate(pub.get("accounts") or []):
        if not isinstance(acct, dict):
            continue
        key = (acct.get("platform"), str(acct.get("account", "")).lower())
        if key in seen:
            errors.append(f"accounts[{i}]: duplicate account {key[0]}:{key[1]}")
        seen.add(key)
        for field, url in (("url", acct.get("url")), ("proof.location", (acct.get("proof") or {}).get("location"))):
            bad = _blocked_host(url, block["hosts"])
            if bad:
                errors.append(f"accounts[{i}].{field}: host '{bad}' is on the blocklist")
    return errors


PATCH_FORMATS = frozenset({"bps", "ips", "ups", "xdelta", "vcdiff", "ppf", "aps", "page"})


def validate_entry(entry: dict, publishers: dict | None = None, *, path: str | Path | None = None,
                   blocklist: dict | None = None) -> list[str]:
    """Errors for one entry. `publishers` (slug -> publisher) enables the publisher-exists check."""
    errors = check_schema(load_schema("entry"), entry)
    if not isinstance(entry, dict):
        return errors
    block = _blocklist(blocklist)
    eid, slug, pub = entry.get("id"), entry.get("slug"), entry.get("publisher")
    if isinstance(slug, str) and isinstance(pub, str):
        if eid != f"{pub}/{slug}":
            errors.append(f"id: '{eid}' must equal '<publisher>/<slug>' ('{pub}/{slug}')")
        if path is not None:
            p = Path(path)
            if (p.parent.name, p.stem) != (pub, slug):
                errors.append(f"id: '{pub}/{slug}' does not match file path '{p.parent.name}/{p.name}'")
        if publishers is not None and pub not in publishers:
            errors.append(f"publisher: '{pub}' has no publishers/{pub}.json")
        if pub in block["publishers"]:
            errors.append(f"publisher: '{pub}' is on the blocklist")
    if isinstance(eid, str) and eid in block["entries"]:
        errors.append(f"id: entry '{eid}' is on the blocklist")
    players = (entry.get("hardware") or {}).get("players") if isinstance(entry.get("hardware"), dict) else None
    if isinstance(players, dict) and _is_type(players.get("min"), "integer") and _is_type(players.get("max"), "integer"):
        if players["min"] > players["max"]:
            errors.append("hardware.players: min is greater than max")
    urls = [("homepageURL", entry.get("homepageURL"))]
    for i, src in enumerate(entry.get("sources") or []):
        if isinstance(src, dict):
            urls.append((f"sources[{i}].url", src.get("url")))
    versions: set[str] = set()
    for r, rel in enumerate(entry.get("releases") or []):
        if not isinstance(rel, dict):
            continue
        version = rel.get("version")
        if isinstance(version, str):
            if version.lower() in versions:
                errors.append(f"releases[{r}].version: duplicate release version '{version}'")
            versions.add(version.lower())
        combos = set()
        for a, asset in enumerate(rel.get("assets") or []):
            if not isinstance(asset, dict):
                continue
            where = f"releases[{r}].assets[{a}]"
            combo = (asset.get("variant"), asset.get("format"))
            if all(isinstance(c, str) for c in combo):
                if combo in combos:
                    errors.append(f"{where}: duplicate (variant, format) ({combo[0]}, {combo[1]}) in release '{version}'")
                combos.add(combo)
            urls.append((f"{where}.downloadURL", asset.get("downloadURL")))
    errors += _distribution_errors(entry)
    for where, url in urls:
        bad = _blocked_host(url, block["hosts"])
        if bad:
            errors.append(f"{where}: host '{bad}' is on the blocklist")
    return errors


def _distribution_errors(entry: dict) -> list[str]:
    """A patch never ships a ROM; a hack of someone else's game is only listed as a patch."""
    dist = entry.get("distribution", "full-rom")
    prov = entry.get("provenance") if isinstance(entry.get("provenance"), dict) else {}
    errors = []
    if dist == "full-rom":
        if "patchBase" in entry:
            errors.append("patchBase: only a patch entry names a base ROM")
        if prov.get("type") == "hack" or entry.get("kind") == "hack":
            errors.append("distribution: a hack of another game must be listed as a patch, not a full ROM")
    elif dist == "patch":
        for r, rel in enumerate(entry.get("releases") or []):
            for a, asset in enumerate((rel.get("assets") or []) if isinstance(rel, dict) else []):
                fmt = asset.get("format") if isinstance(asset, dict) else None
                if isinstance(fmt, str) and fmt not in PATCH_FORMATS:
                    errors.append(f"releases[{r}].assets[{a}].format: '{fmt}' is not a patch format "
                                  f"({', '.join(sorted(PATCH_FORMATS))}); a patch entry never links a ROM")
    return errors


def entry_warnings(entry: dict) -> list[str]:
    """Non-fatal findings for the human reviewer."""
    dates = [r.get("date") for r in entry.get("releases") or [] if isinstance(r, dict)]
    if all(isinstance(d, str) for d in dates) and dates != sorted(dates, reverse=True):
        return ["releases: not sorted newest first"]
    return []


def _kind(path: Path) -> str:
    parts = path.resolve().parts
    if common.PUBLISHERS_DIR in parts[-2:-1]:
        return "publisher"
    return "entry" if len(parts) >= 3 and parts[-3] == common.ENTRIES_DIR else ""


def validate_files(paths: list[Path], root: Path | None = None) -> tuple[list[str], list[str]]:
    """Return (error lines, warning lines), each formatted `path: message`."""
    root = Path(root or common.ROOT)
    errors: list[str] = []
    warnings: list[str] = []
    try:
        publishers = common.load_publishers(root)
        blocklist = common.load_blocklist(root)
    except (OSError, ValueError) as exc:
        return [f"{root}: cannot load publishers/blocklist: {exc}"], []
    for path in paths:
        try:
            shown = str(path.resolve().relative_to(root.resolve()))
        except ValueError:
            shown = str(path)
        try:
            data = common.load_json(path)
        except (OSError, ValueError) as exc:
            errors.append(f"{shown}: cannot read JSON: {exc}")
            continue
        kind = _kind(path)
        if kind == "publisher":
            found = validate_publisher(data, path=path, blocklist=blocklist)
        elif kind == "entry":
            found = validate_entry(data, publishers, path=path, blocklist=blocklist)
            warnings += [f"{shown}: warning: {w}" for w in (entry_warnings(data) if isinstance(data, dict) else [])]
        else:
            found = ["not under publishers/ or entries/<publisher>/; cannot tell which schema applies"]
        errors += [f"{shown}: {m}" for m in found]
    return errors, warnings


def all_files(root: Path | None = None) -> list[Path]:
    root = Path(root or common.ROOT)
    return sorted((root / common.PUBLISHERS_DIR).glob("*.json")) + sorted((root / common.ENTRIES_DIR).glob("*/*.json"))


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    paths = [Path(a) for a in args] if args else all_files(root)
    errors, warnings = validate_files(paths, root)
    for line in warnings + errors:
        print(line)
    print(f"validated {len(paths)} file(s): {len(errors)} error(s), {len(warnings)} warning(s)", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
