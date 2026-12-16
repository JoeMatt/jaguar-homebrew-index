"""Signed ownership attestations from the Patreon OAuth Worker (stdlib only).

Format: jhi1.<b64url(JSON payload)>.<b64url(HMAC-SHA256(secret, "jhi1." + payloadB64))>  (no padding)
The Worker (workers/patreon-oauth) signs; the Action verifies with the same ATTESTATION_SECRET.
verify() only proves the token is genuine and unexpired: the caller must still compare
platform / account / issue with the claim it is checking.

CLI (for workflows): ATTESTATION_SECRET=... python3 scripts/attestation.py < token.txt
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import sys
import time

PREFIX = "jhi1"
_B64URL_RE = re.compile(r"[A-Za-z0-9_-]+")


class AttestationError(Exception):
    """The attestation is malformed, forged, expired or incomplete (message = short reason)."""


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    # Strict: urlsafe_b64decode silently skips junk characters, so check the alphabet first
    # and insist on the canonical (unpadded, no stray bits) spelling.
    if not _B64URL_RE.fullmatch(text) or len(text) % 4 == 1:
        raise AttestationError("bad base64")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except ValueError as exc:
        raise AttestationError("bad base64") from exc
    if _b64url_encode(raw) != text:
        raise AttestationError("bad base64")
    return raw


def _mac(secret: str, message: str) -> str:
    if not isinstance(secret, str) or not secret:
        raise AttestationError("no secret configured")
    digest = hmac.new(secret.encode("utf-8"), message.encode("ascii"), hashlib.sha256).digest()
    return _b64url_encode(digest)


def sign_raw(payload_json: str, secret: str) -> str:
    """Sign an already-serialised payload (used by tests and the cross-language vector)."""
    body = _b64url_encode(payload_json.encode("utf-8"))
    return f"{PREFIX}.{body}.{_mac(secret, f'{PREFIX}.{body}')}"


def sign(payload: dict, secret: str) -> str:
    # ensure_ascii=False so the bytes match JavaScript's JSON.stringify for non-ASCII text.
    return sign_raw(json.dumps(payload, separators=(",", ":"), ensure_ascii=False), secret)


def _is_int(value) -> bool:
    return type(value) is int


def _check_payload(payload, now: int) -> None:
    if not isinstance(payload, dict):
        raise AttestationError("payload is not an object")
    if not _is_int(payload.get("v")) or payload["v"] != 1:
        raise AttestationError("unsupported version")
    for key in ("platform", "account", "userId"):
        if not isinstance(payload.get(key), str) or not payload[key]:
            raise AttestationError(f"missing field: {key}")
    for key in ("campaignId", "campaignURL"):
        if key not in payload or not (payload[key] is None or isinstance(payload[key], str)):
            raise AttestationError(f"missing field: {key}")
    if not _is_int(payload.get("issue")) or payload["issue"] < 1:
        raise AttestationError("missing field: issue")
    for key in ("iat", "exp"):
        if not _is_int(payload.get(key)):
            raise AttestationError(f"missing field: {key}")
    if payload["exp"] <= now:
        raise AttestationError("expired")


def verify(token: str, secret: str, *, now: int | None = None) -> dict:
    """Return the payload of a genuine, unexpired token; raise AttestationError otherwise."""
    if not isinstance(token, str):
        raise AttestationError("not a string")
    parts = token.strip().split(".")
    if len(parts) != 3:
        raise AttestationError("wrong segment count")
    prefix, body, signature = parts
    if prefix != PREFIX:
        raise AttestationError("wrong prefix")
    raw = _b64url_decode(body)
    _b64url_decode(signature)
    # HMAC over the received payload segment exactly as sent (never re-serialised).
    expected = _mac(secret, f"{PREFIX}.{body}")
    if not hmac.compare_digest(expected.encode("ascii"), signature.encode("ascii")):
        raise AttestationError("bad signature")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except ValueError as exc:  # UnicodeDecodeError and JSONDecodeError are both ValueErrors
        raise AttestationError("bad JSON") from exc
    _check_payload(payload, int(time.time()) if now is None else int(now))
    return payload


def main() -> int:
    token = sys.stdin.read()
    try:
        payload = verify(token, os.environ.get("ATTESTATION_SECRET", ""))
    except AttestationError as exc:
        print(f"attestation rejected: {exc}", file=sys.stderr)
        return 1
    json.dump(payload, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
