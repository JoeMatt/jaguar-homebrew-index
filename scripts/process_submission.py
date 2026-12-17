#!/usr/bin/env python3
"""Turn a "Submit an entry" or "Add a release" issue form into data files plus a review report.

Env: ISSUE_BODY, ISSUE_NUMBER, ISSUE_AUTHOR, optional REPORT_PATH, APPROVED_BY, ATTESTATION_TOKEN.
Outputs ($GITHUB_OUTPUT): status=ok|needs-info|rejected, branch, paths, title.
The workflow (not this script) commits, pushes and opens the pull request. Nothing is ever merged here.
Issue text is attacker-controlled: it is only parsed as data, and quoted in the report.
"""
from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import common
import issue_form

KINDS = ("game", "demo", "utility", "port", "hack", "prototype", "tool")
STATUSES = ("released", "beta", "wip")
PROVENANCE = ("original", "port", "hack", "conversion")
DISTRIBUTION = {"full rom": "full-rom", "patch": "patch"}
PATCH_FORMATS = frozenset({"bps", "ips", "ups", "xdelta", "vcdiff", "ppf", "aps", "page"})  # same as validate.PATCH_FORMATS
AI_LEVELS = ("none", "some", "substantial", "undisclosed")
MEDIA = ("rom", "cd")
ACCESS = ("free", "name-your-price", "paid", "patron")
DIRECT_EXT = ("j64", "jag", "rom", "abs", "cof", "bin", "cdi", "cue", "iso", "zip", "7z",
              "bps", "ips", "ups", "xdelta", "vcdiff", "ppf", "aps")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
ENTRY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}/[a-z0-9][a-z0-9-]{0,63}$")
ACCOUNT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
CONFIRMATIONS = 2
LICENSE_ALIASES = {"freeware": "freeware", "proprietary": "proprietary"}  # dropdown labels start with these words
TESTED_ON = {"real jaguar": ["hardware"], "emulator": ["emulator"], "both": ["hardware", "emulator"], "not tested yet": []}
CONTENT_RULES = (("no atari bios", "Tick \"Contains no Atari BIOS or boot ROM code\": entries that include BIOS or boot ROM code cannot be listed."),
                 ("no data from commercial games", "Tick \"Contains no data from commercial games\": entries with ripped graphics, sound or code cannot be listed."))


@dataclass
class Outcome:
    status: str  # ok | needs-info | rejected
    report: str
    paths: list[str] = field(default_factory=list)
    title: str = ""
    branch: str = ""


@dataclass
class Check:
    """Stand-in for ownership.Result when a maintainer approved or an earlier proof is reused."""
    ok: bool
    method: str
    detail: str
    needs_maintainer: bool = False


@dataclass
class Deps:
    verify: object
    sha256_stream: object
    check_entry: object
    validate_entry: object
    platform_of: object
    url_in_scope: object = None
    validate_publisher: object = None


# ---------------------------------------------------------------- shared helpers (also used by process_claim)

def is_https(url: str) -> bool:
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and bool(parsed.hostname) and not parsed.username and " " not in url


def account_from_url(url: str, platform_of) -> dict | None:
    """Build {"platform","account","url","location"} from a repo / page URL, or None when unusable."""
    url = issue_form.one_line(url, 500)
    if not is_https(url):
        return None
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p]
    platform = platform_of(url)
    if platform in ("github", "codeberg"):
        if not parts:
            return None
        name, home = parts[0], f"https://{host}/{parts[0]}"
    elif platform == "itch":
        if not host.endswith(".itch.io"):
            return None
        name, home = host[: -len(".itch.io")], f"https://{host}"
    elif platform == "patreon":
        if parts and parts[0] in ("c", "cw") and len(parts) > 1:
            parts = parts[1:]
        if not parts:
            return None
        name, home = parts[0].lower(), f"https://www.patreon.com/{parts[0]}"
    else:
        platform, name, home = "url", host, f"https://{host}"
    if not ACCOUNT_RE.match(name):
        return None
    return {"platform": platform, "account": name, "url": home, "location": url}


def proof_for(account: dict, result, issue_number: int) -> dict:
    today = common.today()
    return {
        "method": result.method,
        "location": account.get("location") or account["url"],
        "token": common.token_for_issue(issue_number),
        "issue": int(issue_number),
        "verifiedAt": today,
        "lastCheckedAt": today,
        "status": "verified",
        "failCount": 0,
    }


def stored_account(account: dict, result, issue_number: int) -> dict:
    return {"platform": account["platform"], "account": account["account"], "url": account["url"],
            "proof": proof_for(account, result, issue_number)}


def _same(a: str, b: str) -> bool:
    return (a or "").lower() == (b or "").lower()


def verified_accounts(publisher: dict) -> list[dict]:
    return [a for a in publisher.get("accounts", []) if (a.get("proof") or {}).get("status") == "verified"]


def has_account(publisher: dict, account: dict) -> bool:
    return any(a.get("platform") == account["platform"] and _same(a.get("account"), account["account"])
               for a in verified_accounts(publisher))


def owned_by(publisher: dict, issue_author: str) -> bool:
    return bool(issue_author) and any(a.get("platform") == "github" and _same(a.get("account"), issue_author)
                                      for a in verified_accounts(publisher))


def pick_publisher(publishers: dict, issue_author: str, display_name: str) -> tuple[str, bool]:
    """(slug, matched_by_author). An existing publisher verified for the issue author wins over the typed name."""
    for slug, pub in sorted(publishers.items()):
        if owned_by(pub, issue_author):
            return slug, True
    return common.slugify(display_name), False


def check_account(account: dict, *, verify, issue_number: int, issue_author: str, approved_by: str,
                  attestation_token: str | None):
    if approved_by:
        return Check(True, "maintainer", f"approved by @{approved_by}")
    try:
        return verify(account, token=common.token_for_issue(issue_number), issue_author=issue_author,
                      attestation_token=attestation_token or None)
    except Exception as exc:  # a broken checker must not look like a pass
        return Check(False, "error", f"verification could not run: {type(exc).__name__}")


def how_to_verify(account: dict, issue_number: int) -> list[str]:
    token = common.token_for_issue(issue_number)
    platform = account["platform"]
    out = [f"We could not confirm that you control {issue_form.md(account.get('location') or account['url'])}.", ""]
    if platform in ("github", "codeberg"):
        out.append(f"1. Commit a file named `{common.VERIFY_FILE}` to the root of the repository's default branch "
                   f"containing exactly `{token}`.")
        if platform == "github":
            out.append("   (Or open this issue from the GitHub account that owns the repository: that verifies automatically.)")
    elif platform == "itch":
        out.append(f"1. Put the text `{token}` anywhere on your itch.io game page or profile page.")
    elif platform == "patreon":
        out.append("1. Sign in with the Patreon verification page, then paste the attestation it gives you into the "
                   "\"Patreon attestation\" field (edit this issue).")
    else:
        out.append(f"1. Publish `{token}` as plain text at `https://{account['account']}{common.WELL_KNOWN_PATH}`.")
    out += ["2. Comment `/verify` on this issue.", "",
            "You can remove the file or text again after the entry is merged, but keeping it lets the nightly "
            "recheck confirm the link stays yours."]
    return out


def render(heading: str, verified: list[str], human: list[str], findings: list[str], intro: list[str] | None = None) -> str:
    out = [f"## {heading}", ""]
    if intro:
        out += intro + [""]
    for title, items in (("Verified", verified), ("Needs a human look", human), ("Findings", findings)):
        out += [f"### {title}", ""] + ([f"- {item}" for item in items] or ["- Nothing."]) + [""]
    out.append("_This report was written by the submission bot. A maintainer reviews every pull request; nothing is merged automatically._")
    return "\n".join(out) + "\n"


def finding_lines(findings) -> list[str]:
    out = []
    for f in findings or []:
        level = str(getattr(f, "level", "warning")).upper()
        out.append(f"**{level}** {issue_form.md(getattr(f, 'path', ''))}: {issue_form.md(getattr(f, 'message', f), 300)}")
    return out


def rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


# ---------------------------------------------------------------- assets

def parse_assets(text: str, *, platform_of, sha256_stream) -> tuple[list[dict], list[str]]:
    """Lines of `variant | label | URL | sha256 (optional) | access (optional)` -> (assets, problems)."""
    assets, problems = [], []
    for number, line in enumerate(issue_form.lines(text), 1):
        cols = [c.strip() for c in line.split("|")]
        if len(cols) < 3:
            problems.append(f"Asset line {number}: expected `variant | label | URL | sha256 (optional)`.")
            continue
        variant, label, url = common.slugify(cols[0]), issue_form.one_line(cols[1], 120), cols[2]
        sha = cols[3].lower() if len(cols) > 3 else ""
        access = cols[4].lower() if len(cols) > 4 and cols[4] else ""
        if not variant or not is_https(url):
            problems.append(f"Asset line {number}: needs a variant and an https URL.")
            continue
        ext = Path(urlparse(url).path).suffix.lower().lstrip(".")
        direct = ext in DIRECT_EXT
        platform = platform_of(url)
        if not access:
            access = "patron" if platform == "patreon" else "free"
        if access not in ACCESS:
            problems.append(f"Asset line {number}: access must be one of {', '.join(ACCESS)}.")
            continue
        asset = {"variant": variant, "label": label or variant, "format": ext if direct else "page",
                 "platform": platform, "downloadURL": url, "direct": direct, "access": access}
        if direct:
            if sha and not SHA_RE.match(sha):
                problems.append(f"Asset line {number}: sha256 must be 64 hex characters.")
                continue
            try:
                digest, size = sha256_stream(url)
            except Exception as exc:
                problems.append(f"Asset line {number}: could not download the file to checksum it ({type(exc).__name__}).")
                digest, size = "", None
            if size is not None:
                asset["fileSize"] = int(size)
            if sha or digest:
                asset["sha256"] = sha or digest  # a stated checksum is kept as-is; check_links compares it
        assets.append(asset)
    if not assets and not problems:
        problems.append("No assets were listed.")
    return assets, problems


def human_flags(entry: dict, release: dict, publisher: dict, *, new_publisher: bool, url_in_scope) -> list[str]:
    flags = []
    if new_publisher:
        flags.append(f"New publisher {issue_form.md(publisher['slug'])}: check the name and that it does not impersonate anyone.")
    for asset in release.get("assets", []):
        url = asset["downloadURL"]
        if asset.get("access") in ("paid", "patron"):
            flags.append(f"{asset['access'].capitalize()} asset {issue_form.md(asset['variant'])}: confirm the page is the author's own.")
        if asset.get("direct") and url_in_scope is not None:
            try:
                in_scope = url_in_scope(url, publisher)
            except Exception:
                in_scope = False
            if not in_scope:
                flags.append(f"Out-of-scope download URL (not under a verified account): {issue_form.md(url, 300)}")
    if entry.get("distribution") == "patch":
        flags.append(f"Patch for {issue_form.md((entry.get('patchBase') or {}).get('title'))}: check that no asset is a patched or base ROM.")
    prov = entry.get("provenance", {})
    if prov.get("type") in ("port", "hack", "conversion"):
        flags.append(f"Provenance is {issue_form.md(prov.get('type'))} of {issue_form.md(prov.get('portOf'))}: check the rights to the original.")
    if prov.get("aiAssisted") not in (None, "none"):
        flags.append(f"AI assistance: {issue_form.md(prov.get('aiAssisted'))}.")
    return flags


# ---------------------------------------------------------------- main flows

def process(body: str, issue_number: int, issue_author: str, *, root, deps: Deps, approved_by: str = "",
            attestation_token: str | None = None) -> Outcome:
    fields = issue_form.parse(body)
    handler = _add_release if "Entry id" in fields else _new_entry
    outcome = handler(fields, int(issue_number), issue_author or "", Path(root), deps, approved_by or "",
                      attestation_token)
    outcome.branch = f"submission/issue-{int(issue_number)}"
    return outcome


def _choice(fields: dict, label: str, allowed: tuple, problems: list[str]) -> str:
    value = fields.get(label, "").strip().lower()
    if value not in allowed:
        problems.append(f"{label}: pick one of {', '.join(allowed)}.")
    return value


def _distribution(fields: dict, problems: list[str]) -> tuple[str, dict | None]:
    """Distribution dropdown (blank means full ROM) and, for a patch, the base ROM it applies to."""
    picked = issue_form.one_line(fields.get("Distribution", ""), 40).lower().split(" (", 1)[0].strip()
    dist = DISTRIBUTION.get(picked or "full rom")
    if dist is None:
        problems.append("Distribution: pick Full ROM or Patch.")
        return "full-rom", None
    if dist == "full-rom":
        return dist, None
    title = issue_form.one_line(fields.get("Base ROM", ""), 120)
    if not title:
        problems.append("Base ROM: a patch must name the exact game, region and version it applies to.")
        return dist, None
    base = {"title": title}
    crc = fields.get("Base ROM CRC32", "").strip().lower()
    if crc:
        if len(crc) == 8 and all(c in "0123456789abcdef" for c in crc):
            base["crc32"] = crc
        else:
            problems.append("Base ROM CRC32: use 8 hex digits.")
    return dist, base


def _license(fields: dict, problems: list[str]) -> str:
    """Dropdown value -> stored licence: Freeware/Proprietary -> lower-case keyword, Other -> the typed value."""
    picked = issue_form.one_line(fields.get("License", ""), 80)
    first = picked.split(" ", 1)[0].lower()
    if first in LICENSE_ALIASES:
        return LICENSE_ALIASES[first]
    if picked.lower() == "other":
        other = issue_form.one_line(fields.get("Other licence", ""), 60)
        if not other:
            problems.append("Other licence: name the licence when License is set to Other.")
        return other
    return picked[:60]


def _tested_on(fields: dict, problems: list[str]) -> list[str]:
    value = fields.get("Tested on", "").strip().lower()
    if value and value not in TESTED_ON:
        problems.append("Tested on: pick one of Real Jaguar, Emulator, Both, Not tested yet.")
    return list(TESTED_ON.get(value, []))


def _release(fields: dict, assets: list[dict], problems: list[str], notes: str = "") -> dict:
    version = issue_form.one_line(fields.get("Release version", ""), 40)
    date = fields.get("Release date", "").strip() or common.today()
    if not version:
        problems.append("Release version is required.")
    if not DATE_RE.match(date):
        problems.append("Release date must be YYYY-MM-DD.")
    return {"version": version, "date": date, "channel": "stable", "notes": notes, "notesURL": "",
            "sourceURL": "", "assets": assets}


def _new_entry(fields, issue_number, issue_author, root, deps, approved_by, attestation_token) -> Outcome:
    heading = f"Submission from issue #{issue_number}"
    problems: list[str] = []
    display = issue_form.one_line(fields.get("Publisher display name", ""), 80)
    title = issue_form.one_line(fields.get("Title", ""), 120)
    project_url = issue_form.one_line(fields.get("Project URL", ""), 500)
    if not display or not title:
        problems.append("Publisher display name and Title are required.")
    if len(issue_form.checked(fields.get("Confirmations", ""))) < CONFIRMATIONS:
        problems.append("Both confirmation boxes must be ticked.")
    rules = " ".join(issue_form.checked(fields.get("Content rules", ""))).lower()
    problems += [message for needle, message in CONTENT_RULES if needle not in rules]
    license_id = _license(fields, problems)
    tested_on = _tested_on(fields, problems)
    allow_benchmark = any("benchmark" in c.lower() for c in issue_form.checked(fields.get("Benchmarks", "")))
    kind = _choice(fields, "Kind", KINDS, problems)
    status = _choice(fields, "Status", STATUSES, problems)
    prov_type = _choice(fields, "Provenance", PROVENANCE, problems)
    distribution, patch_base = _distribution(fields, problems)
    ai = _choice(fields, "AI assistance", AI_LEVELS, problems)
    account = account_from_url(project_url, deps.platform_of)
    if account is None:
        problems.append("Project URL must be an https link to your repository, itch.io page, Patreon page or own site.")

    publishers = common.load_publishers(root)
    pub_slug, by_author = pick_publisher(publishers, issue_author, display)
    slug = common.slugify(title)
    if not pub_slug or not slug:
        problems.append("The publisher name and the title must contain letters or digits.")
    elif common.entry_path(pub_slug, slug, root).exists():
        problems.append(f"Entry `{pub_slug}/{slug}` already exists. Use the \"Add a release\" form to add a version.")
    if problems:
        return Outcome("needs-info", render(heading, [], [], problems, ["Please edit the issue to fix these, then it is processed again."]))

    existing = publishers.get(pub_slug)
    attestation_token = attestation_token or fields.get("Patreon attestation", "") or None
    result = check_account(account, verify=deps.verify, issue_number=issue_number, issue_author=issue_author,
                           approved_by=approved_by, attestation_token=attestation_token)
    if not result.ok and existing and by_author and has_account(existing, account):
        # Only the publisher's own verified GitHub account may lean on an earlier proof.
        result = Check(True, "existing-proof", f"account already verified for publisher {pub_slug}")
    if not result.ok:
        intro = how_to_verify(account, issue_number)
        if getattr(result, "needs_maintainer", False):
            intro += ["", "This kind of link cannot be checked automatically; a maintainer can comment `/approve` after a manual check."]
        return Outcome("needs-info", render(heading, [], [], [f"Ownership check: {issue_form.md(result.detail, 300)}"], intro))
    if existing and not by_author and not has_account(existing, account) and not approved_by:
        return Outcome("needs-info", render(heading, [], [], [
            f"The publisher name {issue_form.md(display)} is already used by `{pub_slug}` and this project is not under one of its verified accounts."],
            ["Pick a different publisher display name, or first add this account with the \"Claim a publisher profile\" form "
             "from an account that is already verified for that publisher."]))

    assets, asset_problems = parse_assets(fields.get("Assets", ""), platform_of=deps.platform_of, sha256_stream=deps.sha256_stream)
    today = common.today()
    release_problems: list[str] = []
    if distribution == "patch":
        release_problems += [
            f"Asset {issue_form.md(a['variant'])}: a patch entry links only patch files (BPS, IPS, UPS, xdelta) or a patcher page, not `.{a['format']}`."
            for a in assets if a.get("format") not in PATCH_FORMATS]
    release = _release(fields, assets, release_problems)
    if release_problems or not assets:
        return Outcome("needs-info", render(heading, [], [], release_problems + asset_problems,
                                            ["Please edit the issue to fix these, then it is processed again."]))
    new_publisher = existing is None
    publisher = existing or {"slug": pub_slug, "displayName": display, "bio": "", "avatarURL": "", "links": [],
                             "accounts": [], "hidden": False, "addedAt": today}
    written: list[Path] = []
    restore: dict[Path, str] = {}
    pub_path = common.publisher_path(pub_slug, root)
    if result.method != "existing-proof" and not has_account(publisher, account):
        if pub_path.exists():
            restore[pub_path] = pub_path.read_text(encoding="utf-8")
        publisher = dict(publisher, accounts=list(publisher.get("accounts", [])) + [stored_account(account, result, issue_number)])
        common.write_json(pub_path, publisher)
        written.append(pub_path)

    media = [m for m in MEDIA if any(c.lower().startswith(m) for c in issue_form.checked(fields.get("Media", "")))]
    entry = {
        "id": f"{pub_slug}/{slug}", "slug": slug, "publisher": pub_slug, "title": title,
        "summary": issue_form.one_line(fields.get("One-line summary", ""), 200),
        "description": fields.get("Description", "")[:5000],
        "kind": kind, "status": status, "distribution": distribution,
        **({"patchBase": patch_base} if patch_base else {}),
        "authors": [publisher.get("displayName") or display],
        "license": license_id,
        "sourceAvailable": account["platform"] in ("github", "codeberg"),
        "homepageURL": project_url,
        "sources": [{"platform": account["platform"], "url": project_url, "primary": True}],
        "hardware": {"media": media, "requires": [], "optional": [], "players": {"min": 1, "max": 1}, "video": []},
        "tags": [], "testedOn": tested_on, "allowBenchmark": allow_benchmark,
        "media": {"iconURL": "", "boxartURL": "", "screenshotURLs": [], "videoURL": ""},
        "provenance": {"type": prov_type, "portOf": issue_form.one_line(fields.get("Port of", ""), 200), "aiAssisted": ai,
                       "rightsStatement": "Submitter states they are the author or publish with the author's permission.",
                       "notes": ""},
        "releases": [release], "addedAt": today, "updatedAt": today, "submittedBy": issue_author, "issue": issue_number,
    }
    ent_path = common.entry_path(pub_slug, slug, root)
    common.write_json(ent_path, entry)
    written.append(ent_path)
    verified = [f"Publisher {issue_form.md(pub_slug)} controls {issue_form.md(account['location'], 300)} "
                f"({account['platform']}, method `{result.method}`): {issue_form.md(result.detail, 300)}"]
    return _finish(heading, f"Add {title} by {publisher.get('displayName') or display} (#{issue_number})", entry, release,
                   publisher, dict(publishers, **{pub_slug: publisher}), verified, asset_problems, written, restore,
                   root, deps, new_publisher)


def _add_release(fields, issue_number, issue_author, root, deps, approved_by, attestation_token) -> Outcome:
    heading = f"New release from issue #{issue_number}"
    entry_id = fields.get("Entry id", "").strip().lower()
    if not ENTRY_ID_RE.match(entry_id):
        return Outcome("needs-info", render(heading, [], [], ["Entry id must look like `publisher/slug`."]))
    pub_slug, slug = entry_id.split("/")
    ent_path = common.entry_path(pub_slug, slug, root)
    publishers = common.load_publishers(root)
    publisher = publishers.get(pub_slug)
    if not ent_path.exists() or publisher is None:
        return Outcome("rejected", render(heading, [], [], [f"No entry `{entry_id}` exists. Use the \"Submit an entry\" form first."]))
    if approved_by:
        verified = [f"Maintainer @{approved_by} approved this release for `{entry_id}`."]
    elif owned_by(publisher, issue_author):
        verified = [f"Issue author is a verified GitHub account of publisher `{pub_slug}`."]
    else:
        return Outcome("needs-info", render(heading, [], [], [f"Only publisher `{pub_slug}` can add releases to `{entry_id}`."], [
            "Open this issue from a GitHub account that is verified for that publisher (add one with the "
            "\"Claim a publisher profile\" form), or ask a maintainer to comment `/approve`."]))
    original = ent_path.read_text(encoding="utf-8")
    entry = common.load_json(ent_path)
    problems: list[str] = []
    assets, asset_problems = parse_assets(fields.get("Assets", ""), platform_of=deps.platform_of, sha256_stream=deps.sha256_stream)
    release = _release(fields, assets, problems, notes=fields.get("Release notes", "")[:5000])
    if any(str(r.get("version")) == release["version"] for r in entry.get("releases", [])):
        return Outcome("rejected", render(heading, verified, [], [f"Release {issue_form.md(release['version'])} already exists for `{entry_id}`."]))
    if problems or not assets:
        return Outcome("needs-info", render(heading, verified, [], problems + asset_problems))
    entry["releases"] = [release] + list(entry.get("releases", []))
    entry["updatedAt"] = common.today()
    common.write_json(ent_path, entry)
    title = f"Add {entry.get('title', slug)} {release['version']} (#{issue_number})"
    return _finish(heading, title, entry, release, publisher, publishers, verified, asset_problems, [ent_path],
                   {ent_path: original}, root, deps, False)


def _finish(heading, title, entry, release, publisher, publishers, verified, findings, written, restore, root, deps,
            new_publisher) -> Outcome:
    try:
        errors = list(deps.validate_entry(entry, publishers))
    except Exception as exc:
        errors = [f"validator crashed: {type(exc).__name__}"]
    if errors:
        for path in written:  # undo: restore edited files, delete new ones
            if path in restore:
                path.write_text(restore[path], encoding="utf-8")
            elif path.exists():
                path.unlink()
                if path.parent.name not in (common.PUBLISHERS_DIR, common.ENTRIES_DIR) and not any(path.parent.iterdir()):
                    path.parent.rmdir()
        lines = [f"**ERROR** {issue_form.md(e, 300)}" for e in errors] + [issue_form.md(p, 300) for p in findings]
        return Outcome("rejected", render(heading, verified, [], lines,
                                          ["The submission does not pass validation, so no pull request was opened. Edit the issue to fix it."]))
    try:
        link_findings = finding_lines(deps.check_entry(entry, publisher=publisher))
    except Exception as exc:
        link_findings = [f"**WARNING** link check could not run ({type(exc).__name__})"]
    human = human_flags(entry, release, publisher, new_publisher=new_publisher, url_in_scope=deps.url_in_scope)
    report = render(heading, verified, human, [issue_form.md(p, 300) for p in findings] + link_findings,
                    [f"Entry `{entry['id']}`, release {issue_form.md(release['version'])}, {len(release['assets'])} asset(s)."])
    return Outcome("ok", report, [rel(p, root) for p in written], issue_form.one_line(title, 120))


def emit(outcome: Outcome) -> None:
    issue_form.write_report(outcome.report)
    issue_form.write_outputs({"status": outcome.status, "branch": outcome.branch,
                              "paths": " ".join(outcome.paths), "title": outcome.title})


def main() -> int:
    # Sibling modules are imported here (not at the top) so tests can run without them.
    import check_links
    import ownership
    import polite_http
    import validate
    deps = Deps(verify=ownership.verify, sha256_stream=polite_http.sha256_stream, check_entry=check_links.check_entry,
                validate_entry=validate.validate_entry, platform_of=ownership.platform_of,
                url_in_scope=ownership.url_in_scope)
    try:
        number = int(os.environ.get("ISSUE_NUMBER", ""))
    except ValueError:
        print("ISSUE_NUMBER is required", file=sys.stderr)
        return 2
    outcome = process(os.environ.get("ISSUE_BODY", ""), number, os.environ.get("ISSUE_AUTHOR", ""), root=common.ROOT,
                      deps=deps, approved_by=os.environ.get("APPROVED_BY", "").strip(),
                      attestation_token=os.environ.get("ATTESTATION_TOKEN") or None)
    emit(outcome)
    print(f"status={outcome.status}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
