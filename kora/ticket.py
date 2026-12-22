"""Signed, short-lived tickets between the KORA core and the gateway service.

A ticket says what one job may do: whose request it is (user, roles, data scope), which skill runs,
which gateway commands and levels that skill may use, and until when. The core signs it with
HMAC-SHA256; the gateway service checks signature and expiry and enforces the content on its own.
The worker never holds a ticket and never holds a system credential.
"""
from __future__ import annotations
import base64, hashlib, hmac, json, os, time


class TicketError(Exception):
    pass


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def secret_from_env() -> bytes:
    s = os.environ.get("KORA_GATEWAY_SECRET", "")
    if len(s) < 32:
        raise TicketError("KORA_GATEWAY_SECRET must be set to at least 32 characters (same value in core and gateway)")
    return s.encode()


def sign(claims: dict, secret: bytes, ttl: int) -> str:
    now = int(time.time())
    body = _b64(json.dumps({**claims, "iat": now, "exp": now + int(ttl)}, separators=(",", ":"), default=str).encode())
    sig = _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def verify(token: str, secret: bytes, kind: str) -> dict:
    try:
        body, sig = token.split(".")
        body.encode("ascii")
    except (AttributeError, ValueError):
        raise TicketError("malformed ticket")
    want = _b64(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig.encode("utf-8", "replace"), want.encode()):     # bytes: str raises on non-ASCII
        raise TicketError("bad ticket signature")
    try:
        claims = json.loads(_unb64(body))
    except (ValueError, UnicodeDecodeError):
        raise TicketError("malformed ticket")
    if not isinstance(claims, dict) or not isinstance(claims.get("exp", 0), (int, float)):
        raise TicketError("malformed ticket")
    if claims.get("exp", 0) < time.time():
        raise TicketError("ticket expired")
    if claims.get("kind") != kind:
        raise TicketError(f"ticket is for {claims.get('kind')!r}, not {kind!r}")
    return claims
