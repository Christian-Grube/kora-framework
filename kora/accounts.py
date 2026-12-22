"""People who sign in to KORA itself (auth.mode: local).

A company with an identity provider uses it (auth.mode: oidc). A company without one keeps its people here:
administrators add users in the dashboard, give them roles from roles.yaml, and people sign in with a password
and, where the policy asks for it, a code from an authenticator app.

What is kept, and how:

* a password only as an scrypt hash with its own salt (N=2^15, r=8, p=3), never the password;
* the secret of an authenticator app encrypted (AES-GCM) with KORA_SECRET_KEY, or, for a single SQLite
  installation without that variable, with a key file next to the database that only KORA's user may read;
* recovery codes, sessions and personal tokens only as SHA-256 of a long random value;
* no address of the device that signed in. Counting failed attempts per address happens in memory.

Nobody registers themselves. The first administrator is created with a one-time setup code that KORA writes to
its log while there is no user, or on the command line (`kora user add`). A forgotten password is reset by an
administrator, the last administrator's on the command line (`kora user reset`).
"""
from __future__ import annotations
import base64, hashlib, hmac, ipaddress, json, logging, os, re, secrets, struct, threading, time
from pathlib import Path

from .access import AccessDenied, Identity

log = logging.getLogger("kora.accounts")

NAME = re.compile(r"^[a-z0-9][a-z0-9._@-]{1,63}$")
SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 3
MAX_PASSWORD = 256                       # characters; hashing megabytes would be a way to keep the server busy
FAILS_BEFORE_PAUSE = 5
DEVICE_DAYS = 180                        # how long a browser that signed in once is remembered (see login)
DEVICE_TRIES = 10                        # failed attempts from such a browser before it is forgotten
MAX_KEYS = 20_000                        # addresses and names counted in memory at the same time
PAUSE_MAX = 900                          # seconds; a pause never locks a person out for longer
TEMP_PASSWORD_HOURS = 72
SETUP_CODE_MINUTES = 60
TOKEN_PREFIX = "kora_pat_"               # nosec B105: marks the kind of token, it is no secret
ALPHABET = "abcdefghjkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"      # no 0 O 1 l I
COMMON = {"password", "passwort", "123456789012", "1234567890123", "qwertyuiopas", "qwertzuiopas", "letmeinletmein",
          "changemechangeme", "administrator", "welcome12345", "willkommen123", "iloveyou1234", "password1234",
          "passwort1234", "kora12345678", "adminadmin12", "summer202612", "winter202612"}
GENERIC = "Sign-in failed. Check name and password. After several failed attempts sign-in pauses for some minutes."
MFA_POLICIES = ("off", "optional", "admins", "all")


class AccountError(Exception):
    def __init__(self, message: str, status: int = 400, need: str | None = None):
        super().__init__(message)
        self.status, self.need = status, need


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def network(address: str) -> str:
    """What attempts are counted by: the address, for IPv6 the /64 it lies in (one customer line has billions)."""
    try:
        ip = ipaddress.ip_address(address)
        ip = ip.ipv4_mapped or ip if ip.version == 6 else ip
        return str(ipaddress.ip_network((ip, 64), strict=False).network_address) if ip.version == 6 else str(ip)
    except ValueError:
        return address or "?"


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, maxmem=96 * 1024 * 1024, dklen=32)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${_b64(salt)}${_b64(h)}"


def verify_password(password: str, stored: str | None) -> bool:
    try:
        kind, n, r, p, salt, want = (stored or "").split("$")
        n, r, p = int(n), int(r), int(p)
        if kind != "scrypt" or not (2 ** 14 <= n <= 2 ** 17 and r == 8 and 1 <= p <= 16):
            return False
        got = hashlib.scrypt(password.encode(), salt=base64.b64decode(salt), n=n, r=r, p=p, maxmem=1100 * n * r + 2 ** 20, dklen=32)
        return hmac.compare_digest(got, base64.b64decode(want))
    except (ValueError, TypeError):
        return False


def totp(secret: bytes, step: int) -> str:
    """RFC 6238 with the usual settings: SHA-1, 30 seconds, six digits."""
    mac = hmac.new(secret, struct.pack(">Q", step), "sha1").digest()
    at = mac[-1] & 15
    return f"{(struct.unpack('>I', mac[at:at + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


class Accounts:
    def __init__(self, kora):
        self.kora, self.cfg, self.store, self.access = kora, kora.cfg, kora.store, kora.access
        a = self.cfg.auth or {}
        self.session_hours = float(a.get("session_hours", 12))
        self.idle_minutes = float(a.get("idle_minutes", 60))
        m = a.get("mfa", "admins")
        self.mfa = ({False: "off", True: "all"}[m]) if isinstance(m, bool) else m      # YAML reads a bare off as false
        self.allow_http = a.get("allow_http") is True
        self.password_min = int(a.get("password_min", 12))
        self._hashing = threading.BoundedSemaphore(4)          # scrypt takes 32 MiB each; more at once would be a lever
        self._tries: dict[str, list[float]] = {}               # address or unknown name -> times of failed attempts
        self._lock = threading.Lock()
        self._per_name = [threading.Lock() for _ in range(64)]  # one sign-in per name at a time: no burst past the pause
        self._dummy = hash_password(secrets.token_urlsafe(16))  # compared against when the name is unknown

    # ------------------------------------------------------------------ small things
    def _audit(self, kind: str, user: str | None, **detail):
        self.store.audit(user=user, job=None, skill=None, kind=kind, **detail)

    def _user(self, name: str) -> dict | None:
        return self.store.one("SELECT * FROM local_users WHERE name=?", (str(name).strip().lower(),))

    def count(self) -> int:
        return self.store.q("SELECT count(*) n FROM local_users")[0]["n"]

    def _verify(self, password: str, stored: str | None) -> bool:
        if not isinstance(password, str) or len(password) > MAX_PASSWORD:
            return False
        if not self._hashing.acquire(timeout=10):
            raise AccountError("too many sign-ins at once, try again in a moment", 503)
        try:
            return verify_password(password, stored or self._dummy) and bool(stored)
        finally:
            self._hashing.release()

    def _hash(self, password: str) -> str:
        if not self._hashing.acquire(timeout=10):
            raise AccountError("too many sign-ins at once, try again in a moment", 503)
        try:
            return hash_password(password)
        finally:
            self._hashing.release()

    def check_password(self, password, name: str = "") -> None:
        """Length counts, not character classes. A short list of the most common choices is refused."""
        if not isinstance(password, str) or len(password) < self.password_min:
            raise AccountError(f"the password needs at least {self.password_min} characters; a sentence of a few words is a good one")
        if len(password) > MAX_PASSWORD:
            raise AccountError(f"the password may have at most {MAX_PASSWORD} characters")
        low = password.lower()
        if low in COMMON or len(set(low)) < 5 or (name and name.split("@")[0] in low and len(name.split("@")[0]) >= 4):
            raise AccountError("this password is too easy to guess: it is a common one, repeats few characters or contains the name")

    def _roles(self, roles) -> list[str]:
        if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
            raise AccountError("roles must be a list of role names")
        unknown = [r for r in roles if r not in self.cfg.roles]
        if unknown:
            raise AccountError(f"unknown role {', '.join(unknown)}; roles are defined in roles.yaml")
        return sorted(set(roles))

    def _attrs(self, attrs) -> dict:
        attrs = attrs or {}
        if not isinstance(attrs, dict) or not all(isinstance(k, str) and isinstance(v, (str, int, float)) and len(str(v)) <= 200 for k, v in attrs.items()) or len(attrs) > 20:
            raise AccountError("attributes must be a small mapping of names to values, e.g. region: west")
        return {k.strip(): v for k, v in attrs.items() if k.strip()}

    def identity(self, row: dict) -> Identity:
        """Roles come from the account, not from directory groups; scope values a role takes from the directory
        come from the attributes of the account."""
        roles = [r for r in json.loads(row["roles"] or "[]") if r in self.cfg.roles]        # a role removed from roles.yaml gives nothing
        attrs = json.loads(row["attrs"] or "{}")
        scope = {}
        for r in roles:
            for k, v in ((self.cfg.roles.get(r) or {}).get("scope") or {}).items():
                if v == "from-directory":
                    if attrs.get(k) in (None, ""):
                        raise AccessDenied(f"role {r} needs the attribute {k!r}, and the account of {row['name']} has none. "
                                           f"An administrator sets it under Users.")
                    v = attrs[k]
                scope[k] = v
        return self.access.grant(Identity(user=row["name"], groups=[], roles=list(roles), scope=scope), roles)

    def person(self, name: str, ready: bool = False) -> Identity | None:
        """The roles an account has now, without a sign-in (a trusted system names the person, or steps that
        waited for an approval run). None when there is no such account or it is disabled, and with ready also while
        the person still has to change a temporary password or set up the authenticator the rules ask for."""
        row = self._user(name) if isinstance(name, str) and NAME.match(name.strip().lower()) else None
        if not row or not row["active"] or (ready and self._limited(row)):
            return None
        return self.identity(row)

    def _is_admin(self, row: dict) -> bool:
        return any((self.cfg.roles.get(r) or {}).get("admin") for r in json.loads(row["roles"] or "[]"))

    def _admins(self, without: str | None = None) -> int:
        return sum(1 for u in self.store.q("SELECT * FROM local_users WHERE active=1") if u["name"] != without and self._is_admin(u))

    def needs_mfa(self, row: dict) -> bool:
        return self.mfa == "all" or (self.mfa == "admins" and self._is_admin(row))

    def _limited(self, row: dict) -> str | None:
        """What the person has to do before anything else: change a temporary password, or set up the
        authenticator app the policy asks for. Looked up at every request, so it follows a change of roles."""
        return "password" if row["must_change"] else ("mfa" if self.needs_mfa(row) and not row["totp_on"] else None)

    def view(self, row: dict, tokens: bool = False) -> dict:
        out = {"user": row["name"], "display": row["display"] or "", "roles": json.loads(row["roles"] or "[]"),
               "attrs": json.loads(row["attrs"] or "{}"), "active": bool(row["active"]), "mfa": bool(row["totp_on"]),
               "must_change": bool(row["must_change"]), "created": row["created"], "created_by": row["created_by"],
               "last_login": row["last_login"], "admin": self._is_admin(row), "password_changed": row["pw_changed"],
               "paused_until": row["locked_until"] if (row["locked_until"] or 0) > time.time() else None}
        if tokens:
            out["tokens"] = self.tokens(row["name"])
        return out

    # ------------------------------------------------------------------ the key for secrets at rest
    def _key(self) -> bytes:
        k = os.environ.get("KORA_SECRET_KEY", "")
        if k:
            if len(k) < 32:
                raise AccountError("KORA_SECRET_KEY must have at least 32 characters", 503)
            return hashlib.sha256(k.encode()).digest()
        if self.store.kind != "sqlite" or not isinstance(self.cfg.database, Path):
            raise AccountError("set KORA_SECRET_KEY (32 characters or more, the same on every instance) to use authenticator apps", 503)
        path = self.cfg.database.parent / "secret.key"      # one installation, one file: next to the database, for KORA's user only
        if not path.exists():
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as f:
                    f.write(os.urandom(32))
                log.warning("created %s to encrypt authenticator secrets; keep it with the database, or set KORA_SECRET_KEY", path.name)
            except FileExistsError:
                pass
        key = path.read_bytes()
        if len(key) != 32:
            raise AccountError("the key file next to the database is damaged; set KORA_SECRET_KEY", 503)
        return key

    def _seal(self, name: str, secret: bytes) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = os.urandom(12)
        return _b64(nonce + AESGCM(self._key()).encrypt(nonce, secret, name.encode()))

    def _open(self, name: str, sealed: str | None) -> bytes | None:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        key = self._key()                            # no key at all is a fault of the installation, not a wrong code
        try:
            raw = base64.b64decode(sealed or "")
            return AESGCM(key).decrypt(raw[:12], raw[12:], name.encode())
        except Exception:                            # key changed, or the row was moved to another account
            return None

    def _rc(self, code: str) -> str:
        """A recovery code as it is stored: keyed, so a copy of the database alone does not give the codes back."""
        return hmac.new(self._key(), b"rc:" + code.replace("-", "").strip().lower().encode(), "sha256").hexdigest()

    def _serial(self) -> None:
        """Inside a transaction: one change to the accounts at a time, also across instances."""
        if self.store.d.lock_sql:
            self.store.q(self.store.d.lock_sql, ("accounts",))

    # ------------------------------------------------------------------ attempts
    def _take(self, key: str, limit: int, window: float) -> float:
        """Count an attempt before the work is done, so many requests at once count in full. 429 at the limit.
        A sign-in that succeeds gives its attempt back; a failed one stays counted."""
        now = time.time()
        with self._lock:
            if len(self._tries) > MAX_KEYS:
                for k in [k for k, ts in self._tries.items() if not ts or ts[-1] < now - 900]:
                    del self._tries[k]
                if len(self._tries) > MAX_KEYS:        # still full: forget the half that was quiet the longest
                    for k in sorted(self._tries, key=lambda k: self._tries[k][-1])[:MAX_KEYS // 2]:
                        del self._tries[k]
            recent = [t for t in self._tries.get(key, []) if t > now - window]
            self._tries[key] = recent
            if len(recent) >= limit:
                raise AccountError("too many sign-in attempts, try again in a few minutes", 429)
            recent.append(now)
            return now

    def _give_back(self, taken: list) -> None:
        with self._lock:
            for key, stamp in taken:
                if stamp in self._tries.get(key, []):
                    self._tries[key].remove(stamp)

    def _prove(self, name: str, password) -> None:
        """The own password once more, before something about the own account changes."""
        key = "p:" + name
        taken = [(key, self._take(key, 10, 300))]
        if not self._verify(password if isinstance(password, str) else "", self._user(name)["pw"]):
            raise AccountError("the password is not right", 403)
        self._give_back(taken)

    def _device(self, token, name: str) -> dict | None:
        """The browser sent the mark of an earlier sign-in to this account."""
        if not token or not isinstance(token, str) or len(token) > 200:
            return None
        d = self.store.one("SELECT * FROM local_devices WHERE id=?", (_sha("dev:" + token),))
        return d if d and d["user"] == name and d["created"] > time.time() - DEVICE_DAYS * 86400 else None

    def _failed(self, row: dict | None, reason: str, device: dict | None = None, counts: bool = False) -> None:
        """Write a failed attempt down. Every path does the same amount of work, so the time an answer takes does
        not tell an unknown name from a paused account or a wrong password. The count goes up in the database
        itself, so attempts at the same moment, also on several instances, all count."""
        name, pause = row["name"] if row else "", 0
        with self.store.tx():
            if device is not None and counts:           # a known browser: its own count, the account is not paused by it
                self.store.x("UPDATE local_devices SET failed=coalesce(failed,0)+1 WHERE id=?", (device["id"],))
                self.store.x("DELETE FROM local_devices WHERE id=? AND failed>=?", (device["id"], DEVICE_TRIES))
            else:
                self.store.x("UPDATE local_users SET failed=coalesce(failed,0)+? WHERE name=?", (1 if counts else 0, name))
                fails = (self.store.one("SELECT failed FROM local_users WHERE name=?", (name,)) or {}).get("failed") or 0
                if counts and fails >= FAILS_BEFORE_PAUSE:
                    pause = min(PAUSE_MAX, 30 * 2 ** min(fails - FAILS_BEFORE_PAUSE, 10))
                    self.store.x("UPDATE local_users SET locked_until=? WHERE name=?", (time.time() + pause, name))
        self._audit("login.failed", name or None, reason=reason, pause_seconds=pause or None)     # never the typed name: it may be a password

    # ------------------------------------------------------------------ sign-in
    def login(self, name, password, code=None, address: str = "", device: str | None = None) -> dict:
        """Returns {token, csrf, user, limited, device}. Every failure reads the same, whatever was wrong.

        Failed attempts pause an account, and anybody who knows a name can cause that. So a browser that signed in
        to the account before carries a mark (device): attempts with it are counted on their own and are not held
        up by the pause strangers caused. The mark opens nothing by itself."""
        if not isinstance(name, str) or not isinstance(password, str) or len(name) > 100:
            raise AccountError(GENERIC, 401)
        name, address = name.strip().lower(), "a:" + network(address)
        if len(password) > MAX_PASSWORD or not NAME.match(name):      # no account can match: counted by address only,
            self._take(address, 30, 300)                              # nothing happens to the name
            self._failed(None, "malformed")
            raise AccountError(GENERIC, 401)
        known = self._device(device, name)
        per_name = "n:" + _sha(name)[:16]                         # counted for every name, known or not: the answer
        if known is None:                                         # must not tell which names have an account
            taken = [(address, self._take(address, 30, 300)), (per_name, self._take(per_name, 10, 300))]
        else:
            taken = [("d:" + known["id"][:16], self._take("d:" + known["id"][:16], DEVICE_TRIES, 300))]
        with self._per_name[int(_sha(name)[:8], 16) % len(self._per_name)]:
            row, now = self._user(name), time.time()
            wrong = None
            if row is None or not row["active"]:
                wrong = "disabled" if row else "unknown name"
            elif known is None and (row["locked_until"] or 0) > now:
                wrong = "paused"
            if wrong:
                self._verify(password, None)                      # the same work as for a real account
                self._failed(row, wrong)
                raise AccountError(GENERIC, 401)
            if not self._verify(password, row["pw"]):
                self._failed(row, "password", known, counts=True)
                raise AccountError(GENERIC, 401)
            if row["must_change"] and (row["temp_until"] or 0) and row["temp_until"] < now:
                self._failed(row, "temporary password expired", known, counts=True)
                raise AccountError(GENERIC, 401)
            mfa = False
            if row["totp_on"]:
                if code in (None, ""):
                    self._give_back(taken)                        # the password was right: no failed attempt
                    raise AccountError("Enter the code from your authenticator app.", 401, need="code")
                if not self._code_ok(row, str(code)):
                    self._failed(row, "code", known, counts=True)
                    raise AccountError(GENERIC, 401)
                mfa = True
            limited = self._limited(row)
            if known is None or (row["locked_until"] or 0) <= now:
                self.store.x("UPDATE local_users SET failed=0, locked_until=NULL, last_login=? WHERE name=?", (now, name))
            else:                                                 # a pause strangers caused stays as it is for them
                self.store.x("UPDATE local_users SET last_login=? WHERE name=?", (now, name))
            if known is not None:
                self.store.x("UPDATE local_devices SET failed=0 WHERE id=?", (known["id"],))
            self.store.x("DELETE FROM local_sessions WHERE expires<?", (now,))
            s = self._session(name, mfa)
            mark = None
            if known is None:
                mark = secrets.token_urlsafe(32)
                self.store.x("INSERT INTO local_devices(id,user,created,failed) VALUES(?,?,?,0)", (_sha("dev:" + mark), name, now))
                old = self.store.q("SELECT id FROM local_devices WHERE user=? ORDER BY created DESC", (name,))[10:]
                for d in old:                                     # ten browsers per person are remembered
                    self.store.x("DELETE FROM local_devices WHERE id=?", (d["id"],))
        self._give_back(taken)
        self._audit("login.ok", name, mfa=mfa, limited=limited)
        return {**s, "user": name, "limited": limited, "device": mark}

    def _session(self, name: str, mfa: bool) -> dict:
        """A new session with a new random value: the one before a sign-in or a password change never carries over."""
        token, csrf, now = secrets.token_urlsafe(32), secrets.token_urlsafe(24), time.time()
        self.store.x("INSERT INTO local_sessions(id,user,csrf,created,seen,expires,mfa) VALUES(?,?,?,?,?,?,?)",
                     (_sha(token), name, csrf, now, now, now + self.session_hours * 3600, int(mfa)))
        return {"token": token, "csrf": csrf}

    def _code_ok(self, row: dict, code: str) -> bool:
        code = code.replace(" ", "").replace("-", "").strip()
        if not code.isascii() or not 6 <= len(code) <= 40:
            return False
        if len(code) == 6 and code.isdigit():
            secret = self._open(row["name"], row["totp"])
            if not secret:
                return False
            now = int(time.time() // 30)
            for step in (now, now - 1, now + 1):
                if step > (row["totp_last"] or 0) and hmac.compare_digest(totp(secret, step), code):
                    # a code counts once: only the request that moves the mark forward wins
                    return bool(self.store.changed("UPDATE local_users SET totp_last=? WHERE name=? AND coalesce(totp_last,0)<?", (step, row["name"], step)))
            return False
        want, left = self._rc(code), json.loads(row["recovery"] or "[]")
        if len(code) >= 10 and want in left:
            left.remove(want)
            used = row["rc_used"] or 0             # a code counts once: only the request that moves the count forward wins
            if self.store.changed("UPDATE local_users SET recovery=?, rc_used=? WHERE name=? AND coalesce(rc_used,0)=?", (json.dumps(left), used + 1, row["name"], used)):
                self._audit("user.recovery_code.used", row["name"], left=len(left))
                return True
        return False

    def session(self, token: str | None) -> tuple[Identity, dict] | None:
        """The person behind a session cookie, with the session row; None when there is none or it ended."""
        if not token or not isinstance(token, str) or len(token) > 200:
            return None
        now = time.time()
        s = self.store.one("SELECT * FROM local_sessions WHERE id=?", (_sha(token),))
        if not s or s["expires"] < now or s["seen"] < now - self.idle_minutes * 60:
            if s:
                self.store.x("DELETE FROM local_sessions WHERE id=?", (s["id"],))
            return None
        row = self._user(s["user"])
        if not row or not row["active"]:
            self.store.x("DELETE FROM local_sessions WHERE user=?", (s["user"],))
            return None
        if s["seen"] < now - 60:
            self.store.x("UPDATE local_sessions SET seen=? WHERE id=?", (now, s["id"]))
        s = {**s, "limited": self._limited(row)}
        if s["limited"]:                              # nothing but the own account until that is done: no roles needed
            return Identity(user=row["name"]), s
        return self.identity(row), s

    def logout(self, token: str | None, everywhere: bool = False) -> None:
        s = self.store.one("SELECT * FROM local_sessions WHERE id=?", (_sha(token or ""),))
        if not s:
            return
        if everywhere:
            self.store.x("DELETE FROM local_sessions WHERE user=?", (s["user"],))
        else:
            self.store.x("DELETE FROM local_sessions WHERE id=?", (s["id"],))
        self._audit("logout", s["user"], everywhere=everywhere)

    # ------------------------------------------------------------------ own account
    def me(self, name: str, session: dict) -> dict:
        row = self._user(name)
        return {**self.view(row, tokens=True), "csrf": session["csrf"], "limited": session["limited"], "mfa_policy": self.mfa,
                "mfa_required": self.needs_mfa(row), "recovery_left": len(json.loads(row["recovery"] or "[]")),
                "password_min": self.password_min, "session_expires": session["expires"], "idle_minutes": int(self.idle_minutes)}

    def change_password(self, name: str, old, new, session: dict) -> dict:
        """Returns a new session; every other session of the person ends."""
        self._prove(name, old)
        self.check_password(new, name)
        if old == new:
            raise AccountError("the new password must differ from the current one")
        self.store.x("UPDATE local_users SET pw=?, must_change=0, temp_until=NULL, pw_changed=? WHERE name=?", (self._hash(new), time.time(), name))
        self.store.x("DELETE FROM local_sessions WHERE user=?", (name,))
        self._audit("user.password.changed", name)
        return {**self._session(name, bool(session["mfa"])), "limited": self._limited(self._user(name))}

    def mfa_begin(self, name: str, password) -> dict:
        """A new secret for an authenticator app. It counts only after mfa_confirm proved the app shows the right code."""
        if self.mfa == "off":
            raise AccountError("authenticator apps are switched off in kora.yaml (auth.mfa: off)", 409)
        self._prove(name, password)
        secret = os.urandom(20)
        self.store.x("UPDATE local_users SET totp_new=? WHERE name=?", (self._seal(name, secret), name))
        text = base64.b32encode(secret).decode().rstrip("=")
        issuer = ("KORA " + re.sub(r"[^A-Za-z0-9 ._-]", "", self.cfg.company or "")[:24].strip()).strip()
        from urllib.parse import quote
        from . import qr
        uri = f"otpauth://totp/{quote(issuer)}:{quote(name)}?secret={text}&issuer={quote(issuer)}&digits=6&period=30"
        return {"secret": " ".join(text[i:i + 4] for i in range(0, len(text), 4)), "qr": qr.matrix(uri)}

    def mfa_confirm(self, name: str, code, session: dict) -> dict:
        row = self._user(name)
        secret = self._open(name, row["totp_new"]) if row["totp_new"] else None
        taken = [("p:" + name, self._take("p:" + name, 10, 300))]
        code = str(code or "").replace(" ", "")
        now = int(time.time() // 30)
        fits = [s for s in (now, now - 1, now + 1) if secret and code.isascii() and hmac.compare_digest(totp(secret, s), code)]
        if not fits:
            raise AccountError("this code does not fit. Check the time on your phone and try the next code.", 403)
        self._give_back(taken)
        codes = ["-".join("".join(secrets.choice("abcdefghjkmnpqrstuvwxyz23456789") for _ in range(5)) for _ in range(2)) for _ in range(8)]
        self.store.x("UPDATE local_users SET totp=?, totp_new=NULL, totp_on=1, totp_last=?, recovery=?, rc_used=0 WHERE name=?",
                     (row["totp_new"], fits[0], json.dumps([self._rc(c) for c in codes]), name))      # the code just used counts as used
        self.store.x("UPDATE local_sessions SET mfa=1 WHERE id=?", (session["id"],))
        self.store.x("DELETE FROM local_sessions WHERE user=? AND id<>?", (name, session["id"]))
        self._audit("user.mfa.enabled", name)
        return {"recovery_codes": codes}

    def mfa_disable(self, name: str, password) -> None:
        row = self._user(name)
        if self.needs_mfa(row):
            raise AccountError("your account needs an authenticator app (auth.mfa in kora.yaml); set up a new one instead", 409)
        self._prove(name, password)
        self.store.x("UPDATE local_users SET totp=NULL, totp_new=NULL, totp_on=0, recovery=NULL WHERE name=?", (name,))
        self._audit("user.mfa.disabled", name)

    # ------------------------------------------------------------------ personal tokens for tools (command line, MCP, REST)
    def tokens(self, name: str) -> list[dict]:
        return self.store.q("SELECT id, name, created, last_used, expires FROM local_tokens WHERE user=? ORDER BY id", (name,))

    def token_create(self, name: str, label, days) -> dict:
        label = str(label or "").strip()[:60]
        if not label:
            raise AccountError("give the token a name, e.g. the tool that will use it")
        if not isinstance(days, int) or isinstance(days, bool) or not 1 <= days <= 366:
            raise AccountError("a token is valid for 1 to 366 days")
        if len(self.tokens(name)) >= 10:
            raise AccountError("ten tokens per person; revoke one you no longer use", 409)
        value, now = TOKEN_PREFIX + secrets.token_urlsafe(32), time.time()
        tid = self.store.x("INSERT INTO local_tokens(user,name,hash,created,expires) VALUES(?,?,?,?,?)", (name, label, _sha(value), now, now + days * 86400))
        self._audit("user.token.created", name, token=label, days=days)
        return {"id": tid, "name": label, "token": value, "expires": now + days * 86400}

    def token_revoke(self, name: str, tid: int, by: str | None = None) -> None:
        if not self.store.changed("DELETE FROM local_tokens WHERE id=? AND user=?", (tid, str(name).strip().lower())):
            raise AccountError("no such token", 404)
        self._audit("user.token.revoked", by or name, account=name, token_id=tid)

    def token_identity(self, value: str) -> Identity | None:
        """The person behind a personal token. A token acts as the person, with the roles the person has now, but
        cannot change accounts: that needs a sign-in."""
        if not value.startswith(TOKEN_PREFIX) or len(value) > 200:
            return None
        now = time.time()
        t = self.store.one("SELECT * FROM local_tokens WHERE hash=?", (_sha(value),))
        if not t or (t["expires"] or 0) < now:
            return None
        row = self._user(t["user"])
        if not row or not row["active"] or self._limited(row):      # as at the dashboard: first the password, the authenticator
            return None
        if (t["last_used"] or 0) < now - 300:
            self.store.x("UPDATE local_tokens SET last_used=? WHERE id=?", (now, t["id"]))
        ident = self.identity(row)
        ident.via = "token:" + t["name"]
        return ident

    # ------------------------------------------------------------------ administrators: users
    def users(self) -> list[dict]:
        return [self.view(u) for u in self.store.q("SELECT * FROM local_users ORDER BY name")]

    def _new_temp(self) -> str:
        return "-".join("".join(secrets.choice(ALPHABET) for _ in range(5)) for _ in range(4))

    def create(self, by: str | None, name, display="", roles=None, attrs=None, password: str | None = None) -> dict:
        """A new account. Without a password it gets a temporary one that must be changed at the first sign-in;
        the answer carries it once."""
        name = str(name or "").strip().lower()
        if not NAME.match(name):
            raise AccountError("a user name has 2 to 64 characters: lower case letters, digits, and . _ - @")
        if name == (self.cfg.scheduler_identity or {}).get("user", "kora-scheduler") or name in {x for k in self.cfg.api_keys for x in (k.get("name"), k.get("user"))}:
            raise AccountError("this name is taken by a technical identity in kora.yaml", 409)
        if self._user(name):
            raise AccountError(f"the user {name} exists already", 409)
        roles, attrs = self._roles(roles or []), self._attrs(attrs)
        try:                                          # a role that needs an attribute the account lacks: say so now
            self.identity({"name": name, "roles": json.dumps(roles), "attrs": json.dumps(attrs)})
        except AccessDenied as e:
            raise AccountError(str(e)) from None
        temp = None
        if password is None:
            temp = password = self._new_temp()
        else:
            self.check_password(password, name)
        now = time.time()
        try:
            self.store.x("INSERT INTO local_users(name,display,pw,roles,attrs,active,must_change,temp_until,totp_on,failed,created,created_by,pw_changed) "
                         "VALUES(?,?,?,?,?,1,?,?,0,0,?,?,?)",
                         (name, str(display or "").strip()[:80], self._hash(password), json.dumps(roles), json.dumps(attrs), int(bool(temp)),
                          now + TEMP_PASSWORD_HOURS * 3600 if temp else None, now, by, now))
        except self.store.b.integrity_errors:        # somebody added the same name a moment ago
            raise AccountError(f"the user {name} exists already", 409) from None
        row = self._user(name)
        self._audit("user.created", by, account=name, roles=roles)
        return {**self.view(row), "temporary_password": temp, "temporary_hours": TEMP_PASSWORD_HOURS if temp else None}

    def update(self, by: str, name: str, display=None, roles=None, attrs=None, active=None) -> dict:
        with self.store.tx():                         # check and write are one step: two administrators who take the
            self._serial()                            # right from each other at the same moment cannot both succeed
            row = self._user(name)
            if not row:
                raise AccountError(f"no user {name}", 404)
            name, changed = row["name"], {}
            if roles is not None:
                roles = self._roles(roles)
                if roles != sorted(json.loads(row["roles"] or "[]")):
                    if name == by:
                        raise AccountError("nobody changes their own roles; another administrator does that", 409)
                    changed["roles"] = roles
            if active is not None and bool(active) != bool(row["active"]):
                if name == by:
                    raise AccountError("nobody disables their own account; another administrator does that", 409)
                changed["active"] = int(bool(active))
            if display is not None and str(display).strip()[:80] != (row["display"] or ""):
                changed["display"] = str(display).strip()[:80]
            if attrs is not None and self._attrs(attrs) != json.loads(row["attrs"] or "{}"):
                if name == by:                        # attributes set what a role lets a person see
                    raise AccountError("nobody changes their own attributes; another administrator does that", 409)
                changed["attrs"] = self._attrs(attrs)
            if not changed:
                return self.view(row)
            after = {**row, **{k: (json.dumps(v) if k in ("roles", "attrs") else v) for k, v in changed.items()}}
            if self._is_admin(row) and row["active"] and not (self._is_admin(after) and after["active"]) and self._admins(without=name) == 0:
                raise AccountError("this is the last active administrator; give the right to another account first", 409)
            if after["active"]:
                try:
                    self.identity(after)
                except AccessDenied as e:
                    raise AccountError(str(e)) from None
            for k, v in changed.items():
                self.store.x(f"UPDATE local_users SET {k}=? WHERE name=?", (json.dumps(v) if k in ("roles", "attrs") else v, name))   # nosec B608: k is one of four column names above
            if changed.get("active") == 0:
                for t in ("local_sessions", "local_tokens", "local_devices"):
                    self.store.x(f"DELETE FROM {t} WHERE user=?", (name,))     # nosec B608: three fixed table names
            if "active" in changed and changed["active"]:
                self.store.x("UPDATE local_users SET failed=0, locked_until=NULL WHERE name=?", (name,))
        self._audit("user.updated", by, account=name, **{k: v for k, v in changed.items() if k != "attrs"}, attrs=sorted(changed["attrs"]) if "attrs" in changed else None)
        return self.view(self._user(name))

    def reset_password(self, by: str | None, name: str) -> dict:
        """A temporary password, shown once. Sessions and tokens of the account end; a pause after failed attempts too."""
        row = self._user(name)
        if not row:
            raise AccountError(f"no user {name}", 404)
        temp = self._new_temp()
        with self.store.tx():
            self.store.x("UPDATE local_users SET pw=?, must_change=1, temp_until=?, failed=0, locked_until=NULL, pw_changed=? WHERE name=?",
                         (self._hash(temp), time.time() + TEMP_PASSWORD_HOURS * 3600, time.time(), row["name"]))
            self.store.x("DELETE FROM local_sessions WHERE user=?", (row["name"],))
            self.store.x("DELETE FROM local_tokens WHERE user=?", (row["name"],))
            self.store.x("DELETE FROM local_devices WHERE user=?", (row["name"],))
        self._audit("user.password.reset", by, account=row["name"])
        return {"user": row["name"], "temporary_password": temp, "temporary_hours": TEMP_PASSWORD_HOURS}

    def reset_mfa(self, by: str | None, name: str) -> None:
        """The person lost the phone: the authenticator is removed, and has to be set up again where the policy asks for one."""
        row = self._user(name)
        if not row:
            raise AccountError(f"no user {name}", 404)
        if by is not None and row["name"] == by:
            raise AccountError("nobody removes their own authenticator this way; another administrator does that, or use the account dialog", 409)
        with self.store.tx():
            self.store.x("UPDATE local_users SET totp=NULL, totp_new=NULL, totp_on=0, recovery=NULL WHERE name=?", (row["name"],))
            self.store.x("DELETE FROM local_sessions WHERE user=?", (row["name"],))
        self._audit("user.mfa.reset", by, account=row["name"])

    def delete(self, by: str, name: str) -> None:
        with self.store.tx():
            self._serial()
            row = self._user(name)
            if not row:
                raise AccountError(f"no user {name}", 404)
            if row["name"] == by:
                raise AccountError("nobody deletes their own account", 409)
            if self._is_admin(row) and row["active"] and self._admins(without=row["name"]) == 0:
                raise AccountError("this is the last active administrator", 409)
            for t in ("local_sessions", "local_tokens", "local_devices"):
                self.store.x(f"DELETE FROM {t} WHERE user=?", (row["name"],))     # nosec B608: three fixed table names
            self.store.x("DELETE FROM local_users WHERE name=?", (row["name"],))
        self._audit("user.deleted", by, account=row["name"])

    # ------------------------------------------------------------------ the first administrator
    def setup_code(self) -> str | None:
        """While there is no user: a new one-time code for the setup page. KORA writes it to its log, nowhere else."""
        if self.count():
            return None
        code = "-".join("".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(4)) for _ in range(3))
        self.store.upsert("local_state", "name", "setup", mark=_sha("setup:" + code), expires=time.time() + SETUP_CODE_MINUTES * 60)
        return code

    def setup_open(self) -> bool:
        return self.count() == 0

    def setup(self, code, name, password, address: str = "") -> dict:
        """Create the first administrator. Works once, with the code from the log, while there is no user."""
        taken = [("s:" + network(address), self._take("s:" + network(address), 10, 600))]
        st = self.store.one("SELECT mark, expires FROM local_state WHERE name='setup'")
        given = _sha("setup:" + str(code or "").strip().upper())
        if self.count() or not st or (st["expires"] or 0) < time.time() or not hmac.compare_digest(given.encode(), (st["mark"] or "").encode()):
            raise AccountError("the setup code is not right or no longer valid. KORA writes a new one to its log at every start "
                               "while there is no user; `kora user setup-code` prints one too.", 403)
        admin_roles = sorted(r for r, spec in self.cfg.roles.items() if (spec or {}).get("admin"))
        if not admin_roles:
            raise AccountError("roles.yaml has no role with admin: true; add one, then create the first administrator", 409)
        name = str(name or "").strip().lower()
        if not NAME.match(name):
            raise AccountError("a user name has 2 to 64 characters: lower case letters, digits, and . _ - @")
        self.check_password(password, name)          # before the code is used up: a refused password costs nothing
        with self.store.tx():                        # two people with the code at once: one of them wins
            if not self.store.changed("DELETE FROM local_state WHERE name='setup' AND mark=?", (st["mark"],)):
                raise AccountError("the setup code was just used", 409)
            out = self.create(None, name, roles=admin_roles, password=password)
        self._give_back(taken)
        self._audit("setup.done", out["user"], roles=admin_roles)
        return out
