#!/usr/bin/env python3
"""Write feed.xml (RSS 2.0) and feed.json (JSON Feed 1.1), site-wide and per publisher (stdlib only)."""
from __future__ import annotations

import datetime as _dt
import html
import json
import re
import sys
import xml.etree.ElementTree as ET
from email.utils import format_datetime
from pathlib import Path

import build_catalog
import common

ATOM = "http://www.w3.org/2005/Atom"
SITE_TITLE = "Jaguar Homebrew Index"
SITE_DESC = "New and updated self-hosted Atari Jaguar homebrew releases. The index hosts no files; it links to each publisher's own downloads."
LIMIT = 50
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f￾￿]")
ACCESS = {"free": "free", "name-your-price": "name your price", "paid": "paid", "patron": "patrons only"}


def clean(value) -> str:
    """Text that is legal in XML 1.0."""
    return _CTRL.sub("", "" if value is None else str(value))


def https(url) -> str:
    return url if isinstance(url, str) and re.match(r"^https://[^\s\"'<>\\]+$", url) else ""


def _rfc822(date: str) -> str:
    try:
        day = _dt.date.fromisoformat(str(date)[:10])
    except ValueError:
        return ""
    return format_datetime(_dt.datetime(day.year, day.month, day.day, tzinfo=_dt.timezone.utc), usegmt=True)


def release_anchor(version) -> str:
    return "release-" + (common.slugify(str(version)) or "x")


def release_items(entries: list[dict], limit: int = LIMIT) -> list[tuple[dict, dict]]:
    items = [(e, r) for e in entries for r in e.get("releases") or []]
    items.sort(key=lambda t: (t[0]["id"], str(t[1].get("version", ""))))
    items.sort(key=lambda t: str(t[1].get("date", "")), reverse=True)
    return items[:limit]


def _asset_line(asset: dict) -> str:
    label = asset.get("label") or asset.get("variant", "")
    how = "direct download" if asset.get("direct") else "on the publisher's page"
    return f"{label} ({asset.get('variant', '')}, {asset.get('format', '')}, {ACCESS.get(asset.get('access'), 'see page')}, {how})"


def _item(entry: dict, rel: dict, pubs: dict) -> dict:
    """One feed item as plain data shared by the RSS and JSON writers."""
    pub = pubs[entry["publisher"]]
    version = str(rel.get("version", ""))
    channel = rel.get("channel", "")
    title = f"{entry.get('title', '')} {version}" + (f" ({channel})" if channel not in ("", "stable") else "")
    assets = [a for a in rel.get("assets") or [] if isinstance(a, dict) and https(a.get("downloadURL"))]
    lines = [_asset_line(a) for a in assets]
    return {
        "guid": f"{entry['id']}@{version}",
        "url": f"{build_catalog.entry_url(entry)}#{release_anchor(version)}",
        "title": title,
        "date": str(rel.get("date", "")),
        "summary": entry.get("summary", ""),
        "notes": rel.get("notes", ""),
        "lines": lines,
        "assets": assets,
        "entry": entry,
        "version": version,
        "channel": channel,
        "author": pub.get("displayName") or entry["publisher"],
        "authorURL": build_catalog.publisher_url(entry["publisher"]),
    }


def render_rss(title: str, description: str, home: str, self_url: str, items: list[dict]) -> bytes:
    ET.register_namespace("atom", ATOM)
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = clean(title)
    ET.SubElement(channel, "link").text = home
    ET.SubElement(channel, "description").text = clean(description)
    ET.SubElement(channel, "language").text = "en"
    ET.SubElement(channel, "lastBuildDate").text = _rfc822(common.now_iso())
    ET.SubElement(channel, f"{{{ATOM}}}link", {"href": self_url, "rel": "self", "type": "application/rss+xml"})
    for it in items:
        node = ET.SubElement(channel, "item")
        ET.SubElement(node, "title").text = clean(it["title"])
        ET.SubElement(node, "link").text = it["url"]
        ET.SubElement(node, "guid", {"isPermaLink": "false"}).text = clean(it["guid"])
        if _rfc822(it["date"]):
            ET.SubElement(node, "pubDate").text = _rfc822(it["date"])
        # RSS readers treat <description> as HTML, so the data is HTML-escaped first, then XML-escaped by ElementTree.
        body = f"<p>{html.escape(clean(it['summary']))}</p>"
        if it["notes"]:
            body += f"<p>{html.escape(clean(it['notes']))}</p>"
        if it["lines"]:
            body += "<ul>" + "".join(f"<li>{html.escape(clean(line))}</li>" for line in it["lines"]) + "</ul>"
        ET.SubElement(node, "description").text = body
        ET.SubElement(node, "category").text = clean(it["entry"].get("kind", ""))
        free = next((a for a in it["assets"] if a.get("direct") is True and a.get("access") == "free"), None)
        if free:
            ET.SubElement(node, "enclosure", {
                "url": free["downloadURL"], "length": str(int(free.get("fileSize") or 0)),
                "type": "application/octet-stream",
            })
    ET.indent(rss)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(rss, encoding="utf-8") + b"\n"


def render_json(title: str, description: str, home: str, self_url: str, items: list[dict]) -> dict:
    out = []
    for it in items:
        entry = it["entry"]
        text = "\n".join(filter(None, [it["summary"], it["notes"]] + [f"- {line}" for line in it["lines"]]))
        row = {
            "id": it["guid"],
            "url": it["url"],
            "title": it["title"],
            "content_text": text,
            "summary": it["summary"],
            "authors": [{"name": it["author"], "url": it["authorURL"]}],
            "tags": entry.get("tags") or [],
            "attachments": [
                {"url": a["downloadURL"], "mime_type": "application/octet-stream",
                 "title": a.get("label") or a.get("variant", ""), "size_in_bytes": a.get("fileSize")}
                for a in it["assets"] if a.get("direct") is True
            ],
            "_jaguar": {
                "entryId": entry["id"], "version": it["version"], "channel": it["channel"],
                "kind": entry.get("kind", ""), "hardware": entry.get("hardware") or {},
                "apiURL": f"{build_catalog.site_url()}/api/v1/entries/{entry['publisher']}/{entry['slug']}.json",
                "assets": it["assets"],
            },
        }
        if re.match(r"^\d{4}-\d{2}-\d{2}$", it["date"]):
            row["date_published"] = f"{it['date']}T00:00:00Z"
        icon = https((entry.get("media") or {}).get("iconURL"))
        if icon:
            row["image"] = icon
        out.append(row)
    return {
        "version": "https://jsonfeed.org/version/1.1", "title": title, "home_page_url": home,
        "feed_url": self_url, "description": description, "language": "en", "items": out,
    }


def _write(folder: Path, title: str, description: str, home: str, items: list[dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    base = home.rstrip("/")
    (folder / "feed.xml").write_bytes(render_rss(title, description, home, f"{base}/feed.xml", items))
    doc = render_json(title, description, home, f"{base}/feed.json", items)
    (folder / "feed.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def build(root=None, dist=None) -> int:
    out = build_catalog.dist_dir(root, dist)
    pubs, entries = build_catalog.load_visible(root)
    site = build_catalog.site_url()
    items = [_item(e, r, pubs) for e, r in release_items(entries)]
    _write(out, SITE_TITLE, SITE_DESC, f"{site}/", items)
    for slug, pub in sorted(pubs.items()):
        own = [_item(e, r, pubs) for e, r in release_items([e for e in entries if e["publisher"] == slug])]
        name = pub.get("displayName") or slug
        _write(out / "publishers" / slug, f"{name} on {SITE_TITLE}",
               f"Jaguar homebrew releases published by {name}.", build_catalog.publisher_url(slug), own)
    return len(items)


def main(argv: list[str] | None = None, root=None, dist=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    count = build(root, dist or (args[0] if args else None))
    print(f"feeds: {count} release item(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
