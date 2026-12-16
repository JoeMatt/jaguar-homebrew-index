"""Verify that a publisher controls an account (GitHub, Codeberg, itch.io, Patreon, own website).

`needs_maintainer` is True when automation could not decide (network trouble, bot wall, missing
secret, unknown platform) and False when it decided "no" (token absent, wrong owner, bad attestation).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

import common
import polite_http

_NAME = r"[A-Za-z0-9][A-Za-z0-9_.-]*"
_NAME_RE = re.compile(rf"^{_NAME}$")
_GITHUB_HOSTS = ("github.com", "www.github.com", "raw.githubusercontent.com", "objects.githubusercontent.com",
                 "gist.github.com", "codeload.github.com")


@dataclass
class Result:
    ok: bool
    method: str
    detail: str
    needs_maintainer: bool = False


def _host(url: str) -> str:
    return polite_http.host_of(url or "")


def _segments(url: str) -> list[str]:
    try:
        return [s for s in urlsplit(url or "").path.split("/") if s]
    except ValueError:
        return []


def has_token(text: str, token: str) -> bool:
    """Whole-token match: jhi-verify-1 must not match jhi-verify-12."""
    if not token or not text:
        return False
    return re.search(rf"(?<![A-Za-z0-9_-]){re.escape(token)}(?![A-Za-z0-9_-])", text) is not None


def platform_of(url: str) -> str:
    host = _host(url)
    if host in _GITHUB_HOSTS or host.endswith(".github.com") or host.endswith(".githubusercontent.com"):
        return "github"
    if host == "codeberg.org" or host.endswith(".codeberg.org"):
        return "codeberg"
    if host == "itch.io" or host.endswith(".itch.io"):
        return "itch"
    if host == "patreon.com" or host.endswith(".patreon.com"):
        return "patreon"
    return "url"


def url_in_scope(url: str, publisher: dict) -> bool:
    if not polite_http.is_public_https_url(url):
        return False
    host, segs = _host(url), _segments(url)
    first = segs[0].lower() if segs else ""
    for acct in (publisher or {}).get("accounts") or []:
        if ((acct.get("proof") or {}).get("status")) != "verified":
            continue
        name, platform = str(acct.get("account") or "").lower(), acct.get("platform")
        if not name:
            continue
        if platform == "github" and host in ("github.com", "www.github.com", "raw.githubusercontent.com") and first == name:
            return True
        if platform == "codeberg" and host == "codeberg.org" and first == name:
            return True
        if platform == "itch" and host == f"{name}.itch.io":
            return True
        if platform == "patreon" and host in ("patreon.com", "www.patreon.com") and first == name:
            return True
        if platform == "url" and host == name:
            return True
    return False


def _owner_repo(url: str, host: str) -> tuple[str, str] | None:
    """(owner, repo) from https://<host>/<owner>[/<repo>]; repo is '' for a profile URL."""
    if not polite_http.is_public_https_url(url) or _host(url) not in (host, "www." + host):
        return None
    segs = _segments(url)
    if not segs or not _NAME_RE.match(segs[0]):
        return None
    repo = segs[1] if len(segs) > 1 else ""
    if repo.endswith(".git"):
        repo = repo[:-4]
    if repo and not _NAME_RE.match(repo):
        return None
    return segs[0], repo


def _get(fetch, url: str):
    """(response, None) or (None, error text)."""
    try:
        return fetch(url), None
    except polite_http.FetchError as exc:
        return None, str(exc)


def _token_at(fetch, url: str, token: str, method: str, what: str) -> Result:
    resp, err = _get(fetch, url)
    if resp is None:
        return Result(False, method, f"Could not fetch {what} ({url}): {err}", True)
    if resp.status == 404:
        return Result(False, method, f"{what} was not found at {url}. Add it with the text `{token}` and try again.")
    if resp.status != 200:
        return Result(False, method, f"{what} at {url} returned HTTP {resp.status}; a maintainer can check it by hand.", True)
    if has_token(resp.text, token):
        return Result(True, method, f"Found `{token}` in {what} at {url}.")
    return Result(False, method, f"{what} at {url} does not contain `{token}`.")


def _verify_github(account, token, issue_author, fetch) -> Result:
    name = str(account.get("account") or "")
    parsed = _owner_repo(account.get("location") or account.get("url") or "", "github.com")
    if not parsed:
        return Result(False, "repo-file", "Expected a repository URL like https://github.com/<owner>/<repo>.")
    owner, repo = parsed
    if owner.lower() != name.lower():
        return Result(False, "repo-file", f"The repository belongs to `{owner}`, not to the claimed account `{name}`.")
    author = (issue_author or "").strip()
    if author and author.lower() == owner.lower():
        return Result(True, "issue-author", f"The issue was opened by @{author}, who owns github.com/{owner}.")
    if author and re.match(r"^[A-Za-z0-9-]+$", author):
        resp, _ = _get(fetch, f"https://api.github.com/orgs/{owner}/public_members/{author}")
        if resp is not None and resp.status == 204:
            return Result(True, "issue-author", f"@{author} is a public member of the GitHub organization `{owner}`.")
    if not repo:
        return Result(False, "repo-file",
                      f"Give a repository under github.com/{owner} that contains the file `{common.VERIFY_FILE}`.")
    url = f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/{common.VERIFY_FILE}"
    return _token_at(fetch, url, token, "repo-file", f"The file `{common.VERIFY_FILE}`")


def _verify_codeberg(account, token, fetch) -> Result:
    name = str(account.get("account") or "")
    parsed = _owner_repo(account.get("location") or account.get("url") or "", "codeberg.org")
    if not parsed or not parsed[1]:
        return Result(False, "repo-file", "Expected a repository URL like https://codeberg.org/<owner>/<repo>.")
    owner, repo = parsed
    if owner.lower() != name.lower():
        return Result(False, "repo-file", f"The repository belongs to `{owner}`, not to the claimed account `{name}`.")
    api = f"https://codeberg.org/api/v1/repos/{owner}/{repo}"
    resp, err = _get(fetch, api)
    if resp is None:
        return Result(False, "repo-file", f"Could not reach the Codeberg API ({api}): {err}", True)
    if resp.status == 404:
        return Result(False, "repo-file", f"Codeberg has no public repository {owner}/{repo}.")
    if resp.status != 200:
        return Result(False, "repo-file", f"The Codeberg API returned HTTP {resp.status} for {owner}/{repo}.", True)
    try:
        branch = json.loads(resp.text).get("default_branch") or ""
    except (ValueError, AttributeError):
        branch = ""
    if not branch or not re.match(r"^[A-Za-z0-9._/-]+$", branch) or ".." in branch:
        return Result(False, "repo-file", f"Could not read the default branch of {owner}/{repo} from Codeberg.", True)
    url = f"https://codeberg.org/{owner}/{repo}/raw/branch/{branch}/{common.VERIFY_FILE}"
    return _token_at(fetch, url, token, "repo-file", f"The file `{common.VERIFY_FILE}`")


def _verify_itch(account, token, fetch) -> Result:
    name = str(account.get("account") or "").lower()
    location = account.get("location") or account.get("url") or ""
    if not re.match(r"^[a-z0-9][a-z0-9-]*$", name):
        return Result(False, "page-token", f"`{name}` is not a valid itch.io account name.")
    if not polite_http.is_public_https_url(location) or _host(location) != f"{name}.itch.io":
        return Result(False, "page-token", f"The page to check must be on https://{name}.itch.io.")
    return _token_at(fetch, location, token, "page-token", "The itch.io page")


def _verify_url(account, token, fetch) -> Result:
    host = str(account.get("account") or "").lower().strip()
    url = f"https://{host}{common.WELL_KNOWN_PATH}"
    if not host or "/" in host or not polite_http.is_public_https_url(url) or _host(url) != host:
        return Result(False, "well-known", f"`{host}` is not a public https hostname.")
    return _token_at(fetch, url, token, "well-known", "The verification file")


def _verify_patreon(account, token, attestation_token, env) -> Result:
    name = str(account.get("account") or "").lower()
    if not attestation_token or not attestation_token.strip():
        return Result(False, "oauth", "No Patreon attestation was pasted; sign in through the Patreon link "
                      "and paste the code, or ask a maintainer to approve by hand.", True)
    secret = (env or {}).get("ATTESTATION_SECRET")
    if not secret:
        return Result(False, "oauth", "ATTESTATION_SECRET is not configured, so the Patreon attestation "
                      "cannot be checked automatically.", True)
    try:
        import attestation
    except ImportError:
        return Result(False, "oauth", "The attestation module is not available.", True)
    try:
        payload = attestation.verify(attestation_token.strip(), secret)
    except attestation.AttestationError as exc:
        return Result(False, "oauth", f"The Patreon attestation was rejected: {exc}")
    match = re.search(r"(\d+)$", token or "")
    issue = int(match.group(1)) if match else None
    if payload.get("platform", "patreon") != "patreon":
        return Result(False, "oauth", "The attestation is not for Patreon.")
    if str(payload.get("account") or "").lower() != name or not name:
        return Result(False, "oauth", f"The attestation is for Patreon account `{payload.get('account')}`, "
                      f"not `{name}`.")
    if issue is None or isinstance(payload.get("issue"), bool) or payload.get("issue") != issue:
        return Result(False, "oauth", f"The attestation was issued for issue #{payload.get('issue')}, not for this one.")
    return Result(True, "oauth", f"Patreon sign-in confirmed control of `{name}` for issue #{issue}.")


def verify(account: dict, *, token: str, issue_author: str | None = None, attestation_token: str | None = None,
           fetch=polite_http.fetch, env=os.environ) -> Result:
    platform = (account or {}).get("platform")
    if not str((account or {}).get("account") or "").strip():
        return Result(False, "none", "No account name was given.")
    if platform != "patreon" and not (token or "").startswith(common.TOKEN_PREFIX):
        return Result(False, "none", "No verification token is available for this account.", True)
    if platform == "github":
        return _verify_github(account, token, issue_author, fetch)
    if platform == "codeberg":
        return _verify_codeberg(account, token, fetch)
    if platform == "itch":
        return _verify_itch(account, token, fetch)
    if platform == "url":
        return _verify_url(account, token, fetch)
    if platform == "patreon":
        return _verify_patreon(account, token, attestation_token, env)
    return Result(False, "none", f"Platform `{platform}` cannot be verified automatically; a maintainer has to approve it.", True)
