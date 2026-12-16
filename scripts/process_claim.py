#!/usr/bin/env python3
"""Turn a "Claim a publisher profile" issue form into a publishers/<slug>.json change plus a review report.

Env: ISSUE_BODY, ISSUE_NUMBER, ISSUE_AUTHOR, optional REPORT_PATH, APPROVED_BY, ATTESTATION_TOKEN.
Outputs ($GITHUB_OUTPUT): status=ok|needs-info|rejected, branch, paths, title.
Each account URL is verified separately; unverified ones are listed in the report and left out.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import common
import issue_form
import process_submission as ps
from process_submission import Deps, Outcome

MAX_ACCOUNTS = 10
MAX_LINKS = 10
BIO_LIMIT = 500


def parse_links(text: str) -> tuple[list[dict], list[str]]:
    """Lines of `Label | https://url` (or a bare URL) -> ([{"label","url"}], problems)."""
    links, problems = [], []
    for line in issue_form.lines(text)[:MAX_LINKS]:
        cols = [c.strip() for c in line.split("|")]
        url = cols[-1]
        if not ps.is_https(url):
            problems.append(f"Link skipped (not an https URL): {issue_form.md(line)}")
            continue
        label = issue_form.one_line(cols[0], 40) if len(cols) > 1 and cols[0] else (urlparse(url).hostname or "Link")
        links.append({"label": label, "url": url})
    return links, problems


def process(body: str, issue_number: int, issue_author: str, *, root, deps: Deps, approved_by: str = "",
            attestation_token: str | None = None) -> Outcome:
    issue_number, issue_author, root = int(issue_number), issue_author or "", Path(root)
    branch = f"claim/issue-{issue_number}"
    heading = f"Publisher claim from issue #{issue_number}"
    fields = issue_form.parse(body)
    display = issue_form.one_line(fields.get("Publisher display name", ""), 80)
    urls = issue_form.lines(fields.get("Account URLs", ""))[:MAX_ACCOUNTS]
    publishers = common.load_publishers(root)
    slug, by_author = ps.pick_publisher(publishers, issue_author, display)
    problems = []
    if not display or not slug:
        problems.append("Publisher display name is required and must contain letters or digits.")
    if not urls:
        problems.append("List at least one account URL (one per line).")
    if problems:
        return Outcome("needs-info", ps.render(heading, [], [], problems, ["Please edit the issue to fix these."]), branch=branch)

    existing = publishers.get(slug)
    attestation_token = attestation_token or fields.get("Patreon attestation", "") or None
    verified, human, findings, good, howto = [], [], [], [], []
    for url in urls:
        account = ps.account_from_url(url, deps.platform_of)
        if account is None:
            findings.append(f"Not a usable https account URL, left out: {issue_form.md(url, 300)}")
            continue
        if existing and ps.has_account(existing, account):
            findings.append(f"Already verified for `{slug}`, unchanged: {issue_form.md(url, 300)}")
            continue
        if any(g[0]["platform"] == account["platform"] and g[0]["account"].lower() == account["account"].lower() for g in good):
            continue
        result = ps.check_account(account, verify=deps.verify, issue_number=issue_number, issue_author=issue_author,
                                  approved_by=approved_by, attestation_token=attestation_token)
        if result.ok:
            good.append((account, result))
            verified.append(f"{account['platform']} account {issue_form.md(account['account'])} via `{result.method}`: "
                            f"{issue_form.md(result.detail, 300)}")
        else:
            findings.append(f"Not verified, left out: {issue_form.md(url, 300)} ({issue_form.md(result.detail, 300)})")
            howto += ps.how_to_verify(account, issue_number) + [""]

    owner = existing is not None and (by_author or bool(approved_by))
    if existing and not owner:
        return Outcome("needs-info", ps.render(heading, [], [], [
            f"The publisher name {issue_form.md(display)} is already used by `{slug}`."],
            ["Open the claim from a GitHub account that is already verified for that publisher, pick a different "
             "display name, or ask a maintainer to comment `/approve`."]), branch=branch)
    if not good:
        return Outcome("needs-info", ps.render(heading, [], [], findings, howto or ["No new account could be verified."]), branch=branch)

    today = common.today()
    links, link_problems = parse_links(fields.get("Links", ""))
    findings += link_problems
    bio = issue_form.one_line(fields.get("Bio", ""), BIO_LIMIT)
    publisher = dict(existing) if existing else {"slug": slug, "displayName": display, "bio": "", "avatarURL": "",
                                                 "links": [], "accounts": [], "hidden": False, "addedAt": today}
    if existing is None:
        human.append(f"New publisher {issue_form.md(slug)}: check the name and that it does not impersonate anyone.")
    if bio:
        publisher["bio"] = bio
    if links:
        publisher["links"] = links
    if bio or links:
        human.append("Bio and links are free text from the claimant: read them before merging.")
    publisher["accounts"] = list(publisher.get("accounts", [])) + [ps.stored_account(a, r, issue_number) for a, r in good]
    if any(r.method == "maintainer" for _, r in good):
        human.append(f"Accounts were approved by maintainer @{approved_by} without an automatic proof.")

    try:
        errors = list(deps.validate_publisher(publisher)) if deps.validate_publisher else []
    except Exception as exc:
        errors = [f"validator crashed: {type(exc).__name__}"]
    if errors:
        return Outcome("rejected", ps.render(heading, verified, [], [f"**ERROR** {issue_form.md(e, 300)}" for e in errors] + findings,
                                             ["The profile does not pass validation, so no pull request was opened."]), branch=branch)
    path = common.publisher_path(slug, root)
    common.write_json(path, publisher)
    title = issue_form.one_line(f"{'Update' if existing else 'Add'} publisher {publisher.get('displayName') or display} (#{issue_number})", 120)
    report = ps.render(heading, verified, human, findings, [f"Publisher `{slug}`, {len(good)} account(s) added."])
    return Outcome("ok", report, [ps.rel(path, root)], title, branch)


def main() -> int:
    # Sibling modules are imported here (not at the top) so tests can run without them.
    import ownership
    import validate
    deps = Deps(verify=ownership.verify, sha256_stream=None, check_entry=None, validate_entry=None,
                platform_of=ownership.platform_of, url_in_scope=ownership.url_in_scope,
                validate_publisher=validate.validate_publisher)
    try:
        number = int(os.environ.get("ISSUE_NUMBER", ""))
    except ValueError:
        print("ISSUE_NUMBER is required", file=sys.stderr)
        return 2
    outcome = process(os.environ.get("ISSUE_BODY", ""), number, os.environ.get("ISSUE_AUTHOR", ""), root=common.ROOT,
                      deps=deps, approved_by=os.environ.get("APPROVED_BY", "").strip(),
                      attestation_token=os.environ.get("ATTESTATION_TOKEN") or None)
    ps.emit(outcome)
    print(f"status={outcome.status}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
