"""Small, careful HTTP client for the index bots (urllib only).

- https only, port 443 only, public hostnames only (SSRF guard), re-checked on every redirect hop.
- Never raises on HTTP status: 4xx/5xx come back as a Response. Network trouble raises FetchError.
- GITHUB_TOKEN (when set) is sent only to api.github.com and dropped on redirects elsewhere.
"""
from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import common

MAX_REDIRECTS = 5
GITHUB_API_HOST = "api.github.com"
_BLOCKED_SUFFIXES = (".local", ".internal", ".lan", ".localhost", ".localdomain", ".home.arpa")
_HOST_RE = re.compile(r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,61}[a-z0-9]$")


class FetchError(Exception):
    """Network error, disallowed URL, or redirect to a disallowed URL."""


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    url: str = ""

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 400


def host_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def is_public_https_url(url) -> bool:
    if not isinstance(url, str) or not url or len(url) > 2048:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ch == "\\" for ch in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    if parts.scheme != "https" or parts.username is not None or parts.password is not None:
        return False
    if port not in (None, 443):
        return False
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
        return False
    try:
        ipaddress.ip_address(host.strip("[]"))
        return False
    except ValueError:
        pass
    # Needs a dot and an alphabetic TLD: also rejects decimal/hex/short IPv4 forms and IPv6.
    return bool(_HOST_RE.match(host))


class _GuardedRedirects(urllib.request.HTTPRedirectHandler):
    max_redirections = MAX_REDIRECTS

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        hops = getattr(req, "jhi_hops", 0) + 1
        if hops > MAX_REDIRECTS:
            raise FetchError(f"too many redirects (more than {MAX_REDIRECTS})")
        newurl = urljoin(req.full_url, newurl)
        if not is_public_https_url(newurl):
            raise FetchError(f"redirect to a disallowed URL: {newurl[:200]}")
        method = req.get_method()
        if method not in ("GET", "HEAD"):
            raise FetchError(f"refusing to follow a redirect for {method}")
        new_headers = {k: v for k, v in req.header_items() if k.lower() not in ("host", "authorization")}
        if host_of(newurl) == GITHUB_API_HOST and os.environ.get("GITHUB_TOKEN"):
            new_headers["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
        new = urllib.request.Request(newurl, headers=new_headers, method=method,
                                     origin_req_host=req.origin_req_host, unverifiable=True)
        new.jhi_hops = hops
        return new


_opener = None


def _get_opener():
    global _opener
    if _opener is None:
        _opener = urllib.request.build_opener(_GuardedRedirects)
    return _opener


def _open(url: str, method: str, timeout: float, headers: dict | None):
    """Return an open response object (also for 4xx/5xx). Raises FetchError."""
    if not is_public_https_url(url):
        raise FetchError(f"disallowed URL: {str(url)[:200]}")
    hdrs = {"User-Agent": common.USER_AGENT, "Accept": "*/*"}
    hdrs.update(headers or {})
    hdrs = {k: v for k, v in hdrs.items() if k.lower() != "authorization"}
    if host_of(url) == GITHUB_API_HOST and os.environ.get("GITHUB_TOKEN"):
        hdrs["Authorization"] = "Bearer " + os.environ["GITHUB_TOKEN"]
    req = urllib.request.Request(url, headers=hdrs, method=method.upper())
    try:
        return _get_opener().open(req, timeout=timeout)
    except urllib.error.HTTPError as err:  # a status, not a failure
        return err
    except FetchError:
        raise
    except Exception as exc:  # URLError, timeouts, TLS, bad status lines, ...
        raise FetchError(f"{method} {url[:200]} failed: {exc}") from exc


def _headers(resp) -> dict[str, str]:
    return {k.lower(): v for k, v in (resp.headers.items() if resp.headers else [])}


def fetch(url, *, method="GET", max_bytes=2_000_000, timeout=20, headers=None) -> Response:
    resp = _open(url, method, timeout, headers)
    try:
        try:
            body = b"" if method.upper() == "HEAD" else resp.read(max_bytes)
        except Exception as exc:
            raise FetchError(f"reading {url[:200]} failed: {exc}") from exc
        status = getattr(resp, "status", None) or resp.getcode()
        return Response(status=int(status), headers=_headers(resp), body=body or b"", url=resp.geturl() or url)
    finally:
        resp.close()


def sha256_stream(url, *, max_bytes=64 * 1024 * 1024, timeout=120) -> tuple[str, int]:
    resp = _open(url, "GET", timeout, None)
    try:
        status = int(getattr(resp, "status", None) or resp.getcode())
        if status != 200:
            raise FetchError(f"GET {url[:200]} returned HTTP {status}")
        declared = _headers(resp).get("content-length", "")
        if declared.isdigit() and int(declared) > max_bytes:
            raise FetchError(f"file is larger than the {max_bytes} byte limit ({declared} bytes)")
        digest, size = hashlib.sha256(), 0
        try:
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise FetchError(f"file is larger than the {max_bytes} byte limit")
                digest.update(chunk)
        except FetchError:
            raise
        except Exception as exc:
            raise FetchError(f"reading {url[:200]} failed: {exc}") from exc
        return digest.hexdigest(), size
    finally:
        resp.close()
