"""Signed, short-lived tickets between the KORA core and the gateway service.

A ticket says what one job may do: whose request it is (user, roles, data scope), which skill runs,
which gateway commands and levels that skill may use, and until when. The core signs it with
HMAC-SHA256; the gateway service checks signature and expiry and enforces the content on its own.
The worker never holds a ticket and never holds a system credential.
"""
from __future__ import annotations
import base64, hashlib, hmac, json, os, secrets, time


class TicketError(Exception):
    pass


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def secret_from_env() -> bytes:
    s = os.environ.get("KORA_GATEWAY_SECRET", "")
    if not s and os.environ.get("KORA_GATEWAY_SECRET_FILE"):
        s = secret_file(os.environ["KORA_GATEWAY_SECRET_FILE"])
    if len(s) < 32:
        raise TicketError("KORA_GATEWAY_SECRET must be set to at least 32 characters (same value in core and gateway)")
    return s.encode()


def secret_file(path: str, wait: float = 10.0) -> str:
    """The shared secret from a file both services can read (1.35.1, the demo's docker compose): the first one to
    start writes a random value, readable by its own user only, and every later start reads it. Written whole under
    another name and then linked, so nobody reads half a value; two first starts at once end with the same value."""
    deadline = time.monotonic() + wait
    while True:
        try:
            with open(path, encoding="utf-8") as f:
                s = f.read().strip()
            if len(s) >= 32:
                return s
            raise TicketError(f"{path} holds no usable secret (at least 32 characters): remove it to have a new one written")
        except FileNotFoundError:
            pass
        tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}"
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except OSError as e:
            if time.monotonic() < deadline:     # a read-only reader waits for the service that may write it
                time.sleep(0.2)
                continue
            raise TicketError(f"no gateway secret: {path} does not exist and cannot be written ({e.strerror}); set "
                              f"KORA_GATEWAY_SECRET or start the gateway first") from None
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(secrets.token_urlsafe(48) + "\n")
            try:
                os.link(tmp, path)              # fails if another start was faster: then its value counts
            except FileExistsError:
                pass
        finally:
            os.unlink(tmp)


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
