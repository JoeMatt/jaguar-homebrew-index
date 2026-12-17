#!/usr/bin/env python3
"""Render the static site into dist/ (stdlib only). Every value from the data files is untrusted:
text goes through html.escape, links are emitted only when they are plain https URLs."""
from __future__ import annotations

import html
import os
import re
import shutil
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

import build_catalog
import common
from generate_feeds import SITE_DESC, SITE_TITLE, clean, release_anchor

SITE_SRC = Path(__file__).resolve().parent.parent / "site"
DEFAULT_REPO = "https://github.com/OWNER/jaguar-homebrew-index"
NO_FILES = ("This index hosts no files. Every download links to the publisher's own release page or file; "
            "checksums are listed so you can verify what you fetched.")
PLATFORM = {"github": "GitHub", "codeberg": "Codeberg", "itch": "itch.io", "patreon": "Patreon", "url": "Website"}
ACCESS = {"free": "Free", "name-your-price": "Name your price", "paid": "Paid", "patron": "Patrons"}
AI = {"none": "None declared", "some": "Some AI assistance", "substantial": "Substantial AI assistance",
      "undisclosed": "Not disclosed"}
MEDIA = {"rom": "Cartridge ROM", "cd": "Jaguar CD"}
TESTED = {"hardware": "Real Jaguar", "emulator": "Emulator"}
CHIPS = {"m68k": "68000", "gpu": "GPU", "dsp": "DSP", "blitter": "Blitter", "op": "Object processor"}
SORTS = (("newest", "Newest"), ("votes", "Most voted"), ("title", "Title"))
BENCH_NOTE = ("Game frame rate and bus share are read from the emulated machine, so they depend on how accurate the "
              "emulator is and can differ from a real console. Host speed (how fast the emulator itself ran) is not "
              "console performance and is not shown. Runs marked sample are placeholders, not measurements.")
CSP = ("default-src 'self'; img-src 'self' https:; style-src 'self'; script-src 'self'; "
       "base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def safe_url(url) -> str:
    return url if isinstance(url, str) and re.match(r"^https://[^\s\"'<>\\]+$", url) else ""


def repo_url() -> str:
    return safe_url(os.environ.get("REPO_URL", "").rstrip("/")) or DEFAULT_REPO


def ext_link(url, text, cls: str = "") -> str:
    """An outbound link, or just the text when the URL is not a plain https URL."""
    url = safe_url(url)
    if not url:
        return esc(text)
    attr = f' class="{esc(cls)}"' if cls else ""
    return f'<a{attr} href="{esc(url)}" rel="noopener nofollow">{esc(text)}</a>'


def entry_href(entry: dict) -> str:
    return f"/entries/{quote(entry['publisher'])}/{quote(entry['slug'])}/"


def pub_href(slug: str) -> str:
    return f"/publishers/{quote(slug)}/"


def badge(verified: bool) -> str:
    if verified:
        return ' <span class="badge ok" title="At least one account ownership proof is verified">verified</span>'
    return ' <span class="badge">unverified</span>'


def human_size(size) -> str:
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        return ""
    value, unit = float(size), "B"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            break
        value /= 1024
    return f"{value:.0f} {unit}" if unit == "B" or value >= 100 else f"{value:.1f} {unit}"


def page(title: str, body: str, *, path: str, description: str = "", head: str = "", robots: str = "") -> str:
    site = build_catalog.site_url()
    full = title if title == SITE_TITLE else f"{title} | {SITE_TITLE}"
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(full)}</title>
<meta name="description" content="{esc(description or SITE_DESC)}">
{robots}<link rel="canonical" href="{esc(site + path)}">
<link rel="stylesheet" href="/style.css">
<link rel="alternate" type="application/rss+xml" title="{esc(SITE_TITLE)} (RSS)" href="{esc(site)}/feed.xml">
<link rel="alternate" type="application/feed+json" title="{esc(SITE_TITLE)} (JSON Feed)" href="{esc(site)}/feed.json">
{head}<script src="/app.js" defer></script>
</head>
<body>
<a class="skip" href="#main">Skip to content</a>
<header class="site">
<a class="brand" href="/"><span aria-hidden="true">&#9670;</span> {esc(SITE_TITLE)}</a>
<nav aria-label="Site">
<a href="/">Browse</a>
<a href="/games/">Games</a>
<a href="/feed.xml">RSS</a>
<a href="/catalog.json">JSON</a>
<a href="{esc(repo_url())}/issues/new/choose" rel="noopener">Submit</a>
</nav>
</header>
<main id="main">
{body}
</main>
<footer>
<p>{esc(NO_FILES)}</p>
<p><a href="/llms.txt">llms.txt</a> &middot; <a href="/publishers.json">publishers.json</a> &middot; <a href="{esc(repo_url())}" rel="noopener">Source and data</a></p>
</footer>
</body>
</html>
"""


def _media(summary: dict) -> list[str]:
    return [m for m in (summary.get("hardware") or {}).get("media") or [] if isinstance(m, str)]


def _int(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def sort_key(summary: dict) -> tuple[str, str]:
    """Newest first: latest release date, then updatedAt."""
    return str((summary.get("latestRelease") or {}).get("date", "")), str(summary.get("updatedAt", ""))


def row_attrs(summary: dict) -> str:
    """data- attributes that app.js filters and sorts on (it never reads anything else from a row)."""
    date, updated = sort_key(summary)
    values = {"id": summary["id"], "kind": summary.get("kind", ""), "media": " ".join(_media(summary)),
              "publisher": summary["publisher"], "date": date, "updated": updated,
              "votes": _int(summary.get("votes")), "title": str(summary.get("title", "")).lower()}
    return " ".join(f'data-{key}="{esc(value)}"' for key, value in values.items())


def votes_html(summary: dict) -> str:
    count, issue = _int(summary.get("votes")), _int(summary.get("issue"))
    link = (f' &middot; <a href="{esc(repo_url())}/issues/{issue}" rel="noopener" '
            f'title="Vote with a thumbs-up reaction on the submission issue">Vote</a>') if issue else ""
    return f'<p class="meta votes">{count} {"vote" if count == 1 else "votes"}{link}</p>'


def fmt_num(value) -> str:
    value = build_catalog.num(value)
    return "" if value is None else f"{round(value, 1):g}"


def chip_label(value) -> str:
    return CHIPS.get(value, value[:20]) if isinstance(value, str) else ""


def card(summary: dict) -> str:
    media = _media(summary)
    latest = summary.get("latestRelease") or {}
    bits = [esc(summary.get("kind", ""))] + [esc(MEDIA.get(m, m)) for m in media]
    if latest.get("version"):
        bits.append(f"v{esc(latest['version'])} <time>{esc(latest.get('date', ''))}</time>")
    tags = "".join(f"<li>{esc(t)}</li>" for t in summary.get("tags") or [])
    return (
        f'<li class="card" {row_attrs(summary)}>'
        f'<h3><a href="{esc(entry_href(summary))}">{esc(summary.get("title", ""))}</a></h3>'
        f'<p class="meta">by <a href="{esc(pub_href(summary["publisher"]))}">{esc(summary.get("publisherName", ""))}</a>'
        f'{badge(bool(summary.get("publisherVerified")))}</p>'
        f'<p>{esc(summary.get("summary", ""))}</p>'
        f'<p class="meta">{" &middot; ".join(b for b in bits if b)}</p>'
        + (f'<ul class="tags">{tags}</ul>' if tags else "") + votes_html(summary) + "</li>"
    )


def game_row(summary: dict) -> str:
    bench = summary.get("benchmark") or {}
    fps = fmt_num(bench.get("gameFps"))
    lead = f'<strong>{esc(fps)}</strong> fps' if fps else '<span class="na">not measured</span>'
    chip = chip_label(bench.get("bottleneck"))
    if chip:
        lead += f' <span class="badge chip" title="Busiest chip on the bus in the newest run">{esc(chip)}</span>'
    if bench.get("sample") is True:
        lead += ' <span class="badge" title="Placeholder numbers, not a measurement">sample</span>'
    labels = [summary.get("kind", "")] + [MEDIA.get(m, m) for m in _media(summary)]
    labels += [TESTED[t] for t in summary.get("testedOn") or [] if t in TESTED]
    badges = "".join(f'<span class="badge">{esc(label)}</span> ' for label in labels if label)
    return (
        f'<li class="row" {row_attrs(summary)}>'
        f'<p class="fps">{lead}</p>'
        f'<div><h3><a href="{esc(entry_href(summary))}">{esc(summary.get("title", ""))}</a></h3>'
        f'<p>{esc(summary.get("summary", ""))}</p>'
        f'<p class="meta">{badges}by <a href="{esc(pub_href(summary["publisher"]))}">{esc(summary.get("publisherName", ""))}</a></p></div>'
        f'{votes_html(summary)}</li>'
    )


def _options(values, labels=None) -> str:
    return "".join(f'<option value="{esc(v)}">{esc((labels or {}).get(v, v))}</option>' for v in values)


def _filters(summaries: list[dict], pubs: dict) -> str:
    """Search, filter and sort controls; shown only when app.js runs. The list below is already sorted newest first."""
    kinds = sorted({s.get("kind", "") for s in summaries} - {""})
    pub_names = {slug: pub.get("displayName") or slug for slug, pub in pubs.items()}
    used = sorted({s["publisher"] for s in summaries}, key=lambda s: pub_names.get(s, s).lower())
    return f"""<form class="filters" role="search" aria-label="Filter entries">
<label>Search <input type="search" id="q" name="q" autocomplete="off" placeholder="Title, tag, publisher"></label>
<label>Kind <select id="kind" name="kind"><option value="">All</option>{_options(kinds)}</select></label>
<label>Media <select id="media" name="media"><option value="">All</option>{_options(["rom", "cd"], MEDIA)}</select></label>
<label>Publisher <select id="publisher" name="publisher"><option value="">All</option>{_options(used, pub_names)}</select></label>
<label>Sort <select id="sort" name="sort">{_options([k for k, _ in SORTS], dict(SORTS))}</select></label>
</form>
<p class="meta" id="count" aria-live="polite">{len(summaries)} {"entry" if len(summaries) == 1 else "entries"}</p>"""


def render_index(summaries: list[dict], pubs: dict) -> str:
    body = f"""<h1>Atari Jaguar homebrew, straight from the people who made it</h1>
<p class="lede">{esc(NO_FILES)}</p>
{_filters(summaries, pubs)}
<ul class="cards" id="entries">
{chr(10).join(card(s) for s in summaries)}
</ul>
<p id="empty" hidden>No entries match those filters.</p>"""
    return page(SITE_TITLE, body, path="/")


def render_games(summaries: list[dict], pubs: dict) -> str:
    body = f"""<p class="crumbs"><a href="/">Browse</a> / Games</p>
<h1>Games list</h1>
<p class="lede">One row per entry, led by its measured frame rate and the busiest chip where a benchmark run exists.</p>
<p class="meta">{esc(BENCH_NOTE)} Vote for an entry with a thumbs-up reaction on its submission issue; counts refresh nightly.</p>
{_filters(summaries, pubs)}
<ol class="rows" id="entries">
{chr(10).join(game_row(s) for s in summaries)}
</ol>
<p id="empty" hidden>No entries match those filters.</p>"""
    return page("Games list", body, path="/games/",
                description="Every Atari Jaguar homebrew entry in one list, with measured frame rate, bottleneck and votes.")


def _dl(rows: list[tuple[str, str]]) -> str:
    """rows are (plain label, already-escaped HTML value); empty values are dropped."""
    return "<dl>" + "".join(f"<dt>{esc(k)}</dt><dd>{v}</dd>" for k, v in rows if v) + "</dl>"


def _asset_row(asset: dict) -> str:
    url = safe_url(asset.get("downloadURL"))
    if asset.get("direct") is True:
        action = ext_link(url, "Download", "button") if url else "Link unavailable"
        sha = f'<code class="sha">{esc(asset.get("sha256", ""))}</code>'
        size = f'{esc(human_size(asset.get("fileSize")))}<br><small>{esc(asset.get("fileSize", ""))} bytes</small>'
    else:
        where = {"itch": "itch.io", "patreon": "Patreon"}.get(asset.get("platform"), "the publisher's site")
        action = ext_link(url, f"Get it on {where}", "button alt") if url else "Link unavailable"
        sha, size = '<span class="meta">on the publisher\'s page</span>', ""
    return (f'<tr><td>{esc(asset.get("variant", ""))}</td><td>{esc(asset.get("label", ""))}</td>'
            f'<td>{esc(asset.get("format", ""))}</td><td>{size}</td><td>{sha}</td>'
            f'<td>{esc(ACCESS.get(asset.get("access"), asset.get("access", "")))}</td><td>{action}</td></tr>')


def _release(rel: dict) -> str:
    version = rel.get("version", "")
    links = [ext_link(rel.get(key), text) for key, text in (("notesURL", "Release notes"), ("sourceURL", "Release page"))
             if safe_url(rel.get(key))]
    rows = "".join(_asset_row(a) for a in rel.get("assets") or [] if isinstance(a, dict))
    return f"""<section class="release" id="{esc(release_anchor(version))}">
<h3>Version {esc(version)} <span class="badge">{esc(rel.get("channel", ""))}</span> <time>{esc(rel.get("date", ""))}</time></h3>
{f'<p>{esc(rel.get("notes"))}</p>' if rel.get("notes") else ""}
{f'<p class="meta">{" &middot; ".join(links)}</p>' if links else ""}
<div class="scroll"><table>
<thead><tr><th scope="col">Variant</th><th scope="col">Label</th><th scope="col">Format</th><th scope="col">Size</th><th scope="col">SHA-256</th><th scope="col">Access</th><th scope="col">Download</th></tr></thead>
<tbody>{rows}</tbody>
</table></div>
</section>"""


def _bench_row(run: dict) -> str:
    text = lambda v, limit=40: esc(v[:limit]) if isinstance(v, str) else ""  # noqa: E731
    block = lambda key: run.get(key) if isinstance(run.get(key), dict) else {}  # noqa: E731
    fps, bus, emu = block("gameFps"), block("busContention"), block("emulator")
    avg, low = fmt_num(fps.get("avg")), fmt_num(fps.get("min"))
    rate = " / ".join(part for part in (avg and f"{avg} avg", low and f"{low} min") if part) or "not measured"
    shares = []
    for chip, label in CHIPS.items():
        share = build_catalog.num(bus.get(chip))
        if share is not None and share <= 1:
            shares.append(f"{esc(label)} {share * 100:.0f}%")
    emulator = " ".join(part for part in (text(emu.get("name")), text(emu.get("version")),
                                          text(emu.get("commit"), 7) and f"({text(emu.get('commit'), 7)})") if part)
    sample = ' <span class="badge">sample</span>' if run.get("sample") is True else ""
    return (f'<tr><td>{text(run.get("version"))}{sample}</td><td>{text(run.get("variant"))}</td><td>{esc(rate)}</td>'
            f'<td>{esc(chip_label(run.get("bottleneck")))}</td><td>{", ".join(shares)}</td><td>{emulator}</td>'
            f'<td><time>{text(run.get("measuredAt"), 10)}</time></td></tr>')


def render_benchmarks(runs: list[dict]) -> str:
    if not runs:
        return ""
    return f"""<h2 id="benchmarks">Benchmarks</h2>
<div class="scroll"><table>
<thead><tr><th scope="col">Version</th><th scope="col">Variant</th><th scope="col">Game fps</th><th scope="col">Bottleneck</th><th scope="col">Bus share</th><th scope="col">Emulator</th><th scope="col">Measured</th></tr></thead>
<tbody>{"".join(_bench_row(r) for r in runs)}</tbody>
</table></div>
<p class="meta">{esc(BENCH_NOTE)}</p>"""


def _distribution_text(entry: dict) -> str:
    if entry.get("distribution") != "patch":
        return "Full ROM"
    base = entry.get("patchBase") or {}
    detail = ", ".join(x for x in (base.get("region"), base.get("version")) if x)
    crc = f" (CRC32 {base['crc32']})" if base.get("crc32") else ""
    return esc(f"Patch for {base.get('title', '')}" + (f" [{detail}]" if detail else "") + crc
               + ". Bring your own copy of the base ROM.")


def render_entry(entry: dict, pub: dict, summary: dict | None = None, runs: list[dict] | None = None) -> str:
    hw = entry.get("hardware") or {}
    prov = entry.get("provenance") or {}
    media = entry.get("media") or {}
    players = hw.get("players") or {}
    lo, hi = players.get("min"), players.get("max")
    join = lambda items, labels=None: esc(", ".join((labels or {}).get(i, str(i)) for i in items or []))  # noqa: E731
    hardware = _dl([
        ("Media", join(hw.get("media"), MEDIA)),
        ("Video", join([str(v).upper() for v in hw.get("video") or []])),
        ("Players", esc(f"{lo}" if lo == hi else f"{lo} to {hi}") if lo else ""),
        ("Requires", join(hw.get("requires"))),
        ("Optional", join(hw.get("optional"))),
    ])
    kind = prov.get("type", "")
    provenance = _dl([
        ("Origin", esc(kind.capitalize()) + (f' of {esc(prov["portOf"])}' if prov.get("portOf") else "")),
        ("Distribution", _distribution_text(entry)),
        ("AI assistance", esc(AI.get(prov.get("aiAssisted"), "Not disclosed"))),
        ("Rights statement", esc(prov.get("rightsStatement", ""))),
        ("Notes", esc(prov.get("notes", ""))),
    ])
    sources = [ext_link(s.get("url"), PLATFORM.get(s.get("platform"), "Source")) for s in entry.get("sources") or []
               if isinstance(s, dict) and safe_url(s.get("url"))]
    facts = _dl([
        ("Kind", esc(entry.get("kind", ""))),
        ("Status", esc(entry.get("status", ""))),
        ("Authors", join(entry.get("authors"))),
        ("License", esc(entry.get("license", ""))),
        ("Source code", "Available" if entry.get("sourceAvailable") else ""),
        ("Homepage", ext_link(entry.get("homepageURL"), "Project homepage") if safe_url(entry.get("homepageURL")) else ""),
        ("Published on", ", ".join(sources)),
        ("Tags", join(entry.get("tags"))),
        ("Added", esc(entry.get("addedAt", ""))),
        ("Updated", esc(entry.get("updatedAt", ""))),
    ])
    shots = [u for u in [media.get("boxartURL")] + list(media.get("screenshotURLs") or []) if safe_url(u)]
    gallery = "".join(f'<img src="{esc(u)}" alt="Screenshot of {esc(entry.get("title", ""))}" loading="lazy" '
                      f'referrerpolicy="no-referrer">' for u in shots[:8])
    releases = "\n".join(_release(r) for r in entry.get("releases") or [] if isinstance(r, dict))
    site = build_catalog.site_url()
    api = f'{site}/api/v1/entries/{entry["publisher"]}/{entry["slug"]}.json'
    tested = build_catalog.tested_on(entry)
    top = [f"Licence: {esc(entry.get('license'))}" if entry.get("license") else "",
           "Tested on: " + esc(", ".join(TESTED[t] for t in tested) if tested else
                               "Not tested yet" if entry.get("testedOn") == [] else "not stated")]
    summary = summary or build_catalog.entry_summary(entry, pub)
    body = f"""<p class="crumbs"><a href="/">Browse</a> / <a href="{esc(pub_href(entry["publisher"]))}">{esc(pub.get("displayName") or entry["publisher"])}</a></p>
<h1>{esc(entry.get("title", ""))}</h1>
<p class="meta">by <a href="{esc(pub_href(entry["publisher"]))}">{esc(pub.get("displayName") or entry["publisher"])}</a>{badge(build_catalog.is_verified(pub))}</p>
<p class="meta">{" &middot; ".join(t for t in top if t)}</p>
{votes_html(summary)}
<p class="lede">{esc(entry.get("summary", ""))}</p>
{f'<p>{esc(entry.get("description"))}</p>' if entry.get("description") else ""}
{f'<div class="gallery">{gallery}</div>' if gallery else ""}
<div class="grid">
<section><h2>Details</h2>{facts}</section>
<section><h2>Hardware</h2>{hardware}</section>
<section><h2>Provenance</h2>{provenance}</section>
</div>
<h2>Releases</h2>
{releases}
{render_benchmarks(runs or [])}
<p class="meta">Machine-readable: <a href="{esc(api)}">entry JSON</a></p>"""
    head = f'<link rel="alternate" type="application/json" title="Entry JSON" href="{esc(api)}">\n'
    return page(entry.get("title", ""), body, path=entry_href(entry), description=entry.get("summary", ""), head=head)


def render_publisher(pub: dict, summaries: list[dict]) -> str:
    slug = pub["slug"]
    name = pub.get("displayName") or slug
    site = build_catalog.site_url()
    links = "".join(f"<li>{ext_link(l.get('url'), l.get('label', 'Link'))}</li>" for l in pub.get("links") or []
                    if isinstance(l, dict) and safe_url(l.get("url")))
    accounts = ""
    for acct in pub.get("accounts") or []:
        if not isinstance(acct, dict):
            continue
        proof = acct.get("proof") or {}
        ok = proof.get("status") == "verified"
        detail = f' <span class="meta">via {esc(proof.get("method", ""))}, last checked {esc(proof.get("lastCheckedAt", ""))}</span>' if ok else ""
        accounts += (f'<li>{esc(PLATFORM.get(acct.get("platform"), "Account"))}: '
                     f'{ext_link(acct.get("url"), acct.get("account", ""))}{badge(ok)}{detail}</li>')
    feed, jfeed = f"{site}{pub_href(slug)}feed.xml", f"{site}{pub_href(slug)}feed.json"
    avatar = safe_url(pub.get("avatarURL"))
    body = f"""<p class="crumbs"><a href="/">Browse</a> / Publishers</p>
<h1>{f'<img class="avatar" src="{esc(avatar)}" alt="" referrerpolicy="no-referrer"> ' if avatar else ""}{esc(name)}{badge(build_catalog.is_verified(pub))}</h1>
{f'<p class="lede">{esc(pub.get("bio"))}</p>' if pub.get("bio") else ""}
<div class="grid">
<section><h2>Links</h2><ul>{links or "<li>None listed</li>"}</ul></section>
<section><h2>Accounts</h2><ul>{accounts or "<li>None listed</li>"}</ul></section>
<section><h2>Subscribe</h2><ul><li><a href="{esc(feed)}">RSS feed</a></li><li><a href="{esc(jfeed)}">JSON Feed</a></li><li><a href="{esc(site)}/api/v1/publishers/{esc(quote(slug))}.json">Publisher JSON</a></li></ul></section>
</div>
<h2>Entries</h2>
<ul class="cards">
{chr(10).join(card(s) for s in summaries) or "<li>No entries yet.</li>"}
</ul>"""
    head = (f'<link rel="alternate" type="application/rss+xml" title="{esc(name)} (RSS)" href="{esc(feed)}">\n'
            f'<link rel="alternate" type="application/feed+json" title="{esc(name)} (JSON Feed)" href="{esc(jfeed)}">\n')
    return page(name, body, path=pub_href(slug), description=pub.get("bio") or f"Jaguar homebrew by {name}", head=head)


def render_sitemap(summaries: list[dict], pubs: dict) -> bytes:
    site = build_catalog.site_url()
    root = ET.Element("urlset", {"xmlns": "http://www.sitemaps.org/schemas/sitemap/0.9"})
    rows = [(f"{site}/", common.today()), (f"{site}/games/", common.today())]
    rows += [(site + entry_href(s), s.get("updatedAt", "")) for s in summaries]
    rows += [(site + pub_href(slug), "") for slug in sorted(pubs)]
    for loc, lastmod in rows:
        node = ET.SubElement(root, "url")
        ET.SubElement(node, "loc").text = loc
        if re.match(r"^\d{4}-\d{2}-\d{2}$", str(lastmod)):
            ET.SubElement(node, "lastmod").text = lastmod
    ET.indent(root)
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8") + b"\n"


def _line(value) -> str:
    return re.sub(r"\s+", " ", clean(value)).replace("[", "(").replace("]", ")").strip()


def render_llms(summaries: list[dict]) -> str:
    site = build_catalog.site_url()
    lines = [
        f"# {SITE_TITLE}", "",
        "> An index of self-hosted Atari Jaguar homebrew. It stores links and SHA-256 checksums only and hosts no "
        "game files; every download points at the publisher's own page or release file.", "",
        "## Machine-readable data", "",
        f"- [Catalog]({site}/catalog.json): every entry with its latest release and assets",
        f"- [Catalog, minified]({site}/catalog.min.json)",
        f"- [Publishers]({site}/publishers.json)",
        f"- Entry detail: {site}/api/v1/entries/<publisher>/<slug>.json",
        f"- Publisher detail: {site}/api/v1/publishers/<slug>.json",
        f"- [RSS feed]({site}/feed.xml) and [JSON Feed]({site}/feed.json): newest {50} releases",
        f"- Per publisher: {site}/publishers/<slug>/feed.xml and feed.json",
        f"- [Games list]({site}/games/): one row per entry with measured frame rate, bottleneck and votes", "",
        "## Fields worth knowing", "",
        "- `votes` (catalog and entry detail): thumbs-up reactions on the entry's submission issue, refreshed nightly; 0 when none",
        "- `benchmark` (catalog): newest run as gameFps (average, or null), bottleneck (m68k, gpu, dsp, blitter, op, or null), "
        "measuredAt, source, sample; null when the entry has never been measured",
        "- `benchmarks` (entry detail): every run with frame times and bus share per chip. Numbers come from an emulator, "
        "not a console, and runs with `sample: true` are placeholders",
        "- `testedOn`: hardware, emulator, both, or empty when not tested yet", "",
        "## Entries", "",
    ]
    lines += [f"- [{_line(s.get('title'))}]({site}{entry_href(s)}): {_line(s.get('summary'))} "
              f"({_line(s.get('kind'))}, by {_line(s.get('publisherName'))})" for s in summaries]
    return "\n".join(lines) + "\n"


def render_headers() -> str:
    cors = "  Access-Control-Allow-Origin: *\n  Cache-Control: public, max-age=300, must-revalidate\n"
    return (
        "/*\n"
        f"  Content-Security-Policy: {CSP}\n"
        "  X-Content-Type-Options: nosniff\n"
        "  Referrer-Policy: strict-origin-when-cross-origin\n"
        "  X-Frame-Options: DENY\n"  # no Cache-Control here: Pages joins headers from every matching rule
        + "".join(f"{pattern}\n{cors}" for pattern in (
            "/*.json", "/api/*", "/feed.xml", "/publishers/*/feed.xml", "/publishers/*/feed.json"))
        + "/style.css\n  Cache-Control: public, max-age=3600\n"
        "/app.js\n  Cache-Control: public, max-age=3600\n"
    )


def _put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def build(root=None, dist=None) -> int:
    out = build_catalog.dist_dir(root, dist)
    pubs, entries = build_catalog.load_visible(root)
    summaries, runs = build_catalog.summaries_for(entries, pubs, root)
    summaries.sort(key=sort_key, reverse=True)  # stable: ties keep the catalog order
    by_id = {s["id"]: s for s in summaries}
    site = build_catalog.site_url()
    _put(out / "index.html", render_index(summaries, pubs))
    _put(out / "games" / "index.html", render_games(summaries, pubs))
    for entry in entries:
        _put(out / "entries" / entry["publisher"] / entry["slug"] / "index.html",
             render_entry(entry, pubs[entry["publisher"]], by_id[entry["id"]], runs[entry["id"]]))
    for slug, pub in pubs.items():
        _put(out / "publishers" / slug / "index.html",
             render_publisher(pub, [s for s in summaries if s["publisher"] == slug]))
    _put(out / "404.html", page("Not found", '<h1>Page not found</h1>\n<p>That page is not in the index. '
                                '<a href="/">Browse all entries</a>.</p>', path="/404.html",
                                robots='<meta name="robots" content="noindex">\n'))
    for name in ("style.css", "app.js"):
        shutil.copyfile(SITE_SRC / name, out / name)
    (out / "sitemap.xml").write_bytes(render_sitemap(summaries, pubs))
    _put(out / "robots.txt", f"User-agent: *\nAllow: /\n\nSitemap: {site}/sitemap.xml\n")
    _put(out / "llms.txt", render_llms(summaries))
    _put(out / "_headers", render_headers())
    return len(entries)


def main(argv: list[str] | None = None, root=None, dist=None) -> int:
    args = sys.argv[1:] if argv is None else argv
    count = build(root, dist or (args[0] if args else None))
    print(f"site: {count} entry page(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
