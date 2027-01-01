"""KORA's own secret store (1.13).

Every building block is either the one the company has, or KORA's own. A company with a secret manager puts
credentials into the environment of the process that needs them, as before. A company without one enters them
in the dashboard, and they are kept here:

* encrypted with AES-256-GCM. The key comes from KORA_SECRET_KEY (32 characters or more, the same on every
  instance), or, for one installation on SQLite, from a key file next to the database that only KORA's user
  reads. The database alone gives nothing back.
* bound to the address they were entered for. A secret is handed out only for a call to that address
  (scheme, host and port). Whoever changes the address of a system or of a model endpoint has to enter the
  secret again; the old one is never sent to the new address. The binding is part of what is encrypted, so
  changing it in the database makes the entry unreadable.
* write-only for people. No endpoint, log line or audit entry carries a value; the dashboard shows that a
  secret is set, since when and by whom.

Two stores exist. The gateway process keeps the credentials of systems (with a gateway service that is the
service's own database, so the core never holds them). The core keeps the keys of the AI engine, because the
core is what calls the model.
"""
from __future__ import annotations
import base64, hashlib, hmac, ipaddress, json, logging, os, re, socket, time
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("kora.secrets")
MAX_VALUE = 8192
KEY_FILE = "secret.key"


class SecretError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def origin(url: str | None) -> str:
    """Scheme, host and port of an address in one spelling, e.g. https://erp.example.com or http://10.0.0.5:8069.
    The empty string for something that is no http(s) address and no mailbox (imaps)."""
    try:
        u = urlsplit(str(url or "").strip())
        host, port = (u.hostname or "").lower().rstrip("."), u.port
    except ValueError:
        return ""
    if u.scheme.lower() not in ("http", "https", "imaps") or not host:      # imaps: a docked mailbox (1.38)
        return ""
    if ":" in host:
        host = f"[{host}]"
    if port in (None, {"http": 80, "https": 443, "imaps": 993}[u.scheme.lower()]):
        return f"{u.scheme.lower()}://{host}"
    return f"{u.scheme.lower()}://{host}:{port}"


INTERNAL_SUFFIXES = (".local", ".internal", ".lan", ".intranet", ".corp", ".home.arpa", ".localdomain")
METADATA_HOSTS = {"metadata", "metadata.google.internal", "instance-data", "metadata.azure.internal"}


def _ip(host: str):
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return None
    return ip.ipv4_mapped or ip if ip.version == 6 else ip


# Metadata and platform services of cloud providers that are not link-local addresses
METADATA_ADDRESSES = {ipaddress.ip_address(a) for a in ("fd00:ec2::254", "192.0.0.192", "100.100.100.200", "168.63.129.16")}
NUMBER_HOST = re.compile(r"(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+))*", re.I)     # 134744072, 0x08080808, 010.1.1.1 ...


def _never(ip) -> bool:
    """Addresses no system of a company lives at: the metadata service of a cloud (link-local, and the few that
    are not), 0.0.0.0, multicast."""
    # (::1 counts as reserved in Python's tables; it is this machine, where a system of a small company may well run)
    return ip.is_link_local or ip.is_unspecified or ip.is_multicast or (ip.is_reserved and not ip.is_loopback) or ip in METADATA_ADDRESSES


def url_problem(url, what: str = "address") -> str | None:
    """Why an address entered in the dashboard is refused, or None. An address from a file is the operator's own
    business; one typed into a web page gets these checks, because the page can be reached by more people:

    * https, or http only inside the own network (a private address, localhost, a name without a dot or with an
      internal ending): a credential does not travel over the internet in clear
    * no user or password inside the address, no fragment
    * never the metadata service of a cloud platform or another link-local address"""
    if not isinstance(url, str) or not url.strip():
        return f"{what} is missing"
    if len(url) > 2000 or any(c.isspace() or ord(c) < 32 for c in url):
        return f"{what} must be one address without spaces"
    try:
        u = urlsplit(url)
        host = (u.hostname or "").lower().rstrip(".")
        u.port
    except ValueError:
        return f"{what} is not a valid address"
    if u.scheme.lower() not in ("https", "http") or not host:
        return f"{what} must start with https:// (or http:// inside the own network)"
    if not host.isascii():      # a full stop that only looks like one makes an outside name read as a name without a dot
        return f"{what}: write the name of the host in plain letters (an international name in its xn-- form)"
    if u.username is not None or u.password is not None:
        return f"{what} must not carry a user or password; credentials are entered as secrets"
    if u.fragment:
        return f"{what} must not have a # part"
    ip = _ip(host)
    if ip is None and NUMBER_HOST.fullmatch(host):    # a number some resolvers read as an address, e.g. 134744072
        return f"{what}: write the address of the host as a name or as a plain IP address"
    if host in METADATA_HOSTS or (ip is not None and _never(ip)):
        return f"{what} points to an address that is never a business system ({host})"
    if u.scheme.lower() == "http":
        inside = (ip is not None and (ip.is_private or ip.is_loopback)) or host == "localhost" or (ip is None and "." not in host) \
            or host.endswith(INTERNAL_SUFFIXES)
        if not inside:
            return f"{what} must use https://; plain http:// is only accepted inside the own network"
    return None


def resolves_badly(url: str) -> str | None:
    """Checked again when a call goes out: the name of an address that looked fine must not lead to the metadata
    service or another address no system lives at. Returns the reason, or None."""
    import socket
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return "not a valid address"
    ip = _ip(host)
    if ip is not None:
        return f"{host} is not an address of a business system" if _never(ip) else None
    try:
        found = {a[4][0] for a in socket.getaddrinfo(host, None)}
    except OSError:
        return None                                   # does not resolve: the call itself will say so
    for a in found:
        ip = _ip(a.split("%")[0])
        if ip is not None and _never(ip):
            return f"{host} leads to {a}, which is not an address of a business system"
    return None


def checked_addresses(host: str) -> list[str]:
    """The addresses a connection to host is made to: resolved once, looked at, and then used. Checking a name and
    connecting to it are otherwise two lookups, and a name can answer differently the second time."""
    ip = _ip(host)
    if ip is not None:
        if _never(ip):
            raise PermissionError(f"{host} is not an address of a business system")
        return [host.strip("[]")]
    found = list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)))
    for a in found:
        ip = _ip(a.split("%")[0])
        if ip is not None and _never(ip):
            raise PermissionError(f"{host} leads to {a}, which is not an address of a business system")
    if not found:
        raise OSError(f"{host} does not resolve")
    return found


def connect_checked(host: str, port: int, timeout, source=None):
    """A TCP connection to one of the checked addresses of host, the first that answers."""
    last: Exception | None = None
    for a in checked_addresses(host):
        try:
            return socket.create_connection((a, port), timeout, source)
        except OSError as e:
            last = e
    raise last or OSError(f"{host} does not resolve")


def proxied() -> bool:
    """True if this process sends its calls through a proxy from the environment. The proxy then resolves the
    names, and the address check before each call is what KORA can do."""
    import urllib.request
    return bool(urllib.request.getproxies())


def pinned_client(timeout: float = 30.0):
    """An HTTP client for systems docked in the dashboard: every connection goes to the address that was checked
    (checked_address), TLS still verifies the name. Behind a proxy from the environment an ordinary client."""
    import httpx
    try:
        import httpcore                               # what httpx connects with; always there with the versions KORA names
    except ImportError:
        httpcore = None
    if proxied() or httpcore is None:
        return httpx.Client(timeout=timeout)

    class Backend(httpcore.NetworkBackend):
        def __init__(self):
            self.inner = httpcore.SyncBackend()

        def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
            last: Exception | None = None
            for a in checked_addresses(host):           # a name with an IPv6 and an IPv4 address: the first that answers
                try:
                    return self.inner.connect_tcp(a, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
                except (httpcore.ConnectError, httpcore.ConnectTimeout) as e:
                    last = e
            raise last or httpcore.ConnectError(f"{host} does not resolve")

        def connect_unix_socket(self, path, timeout=None, socket_options=None):
            raise PermissionError("no socket file is used for a system")

        def sleep(self, seconds: float) -> None:
            self.inner.sleep(seconds)
    transport = httpx.HTTPTransport()
    pool = getattr(transport, "_pool", None)
    if not hasattr(pool, "_network_backend"):         # another httpx than the ones KORA is tested with: the check
        log.warning("this version of httpx cannot be told where to connect; addresses are checked before each call only")
        return httpx.Client(timeout=timeout)          # before each call (resolves_badly) is what is left
    pool._network_backend = Backend()                 # httpcore asks this for every new connection
    return httpx.Client(timeout=timeout, transport=transport, trust_env=False)


def master_key(store) -> bytes:
    """The key everything KORA encrypts is derived from: KORA_SECRET_KEY, or a file next to a SQLite database."""
    k = os.environ.get("KORA_SECRET_KEY", "")
    if k:
        if len(k) < 32:
            raise SecretError("KORA_SECRET_KEY must have at least 32 characters", 503)
        return hashlib.sha256(k.encode()).digest()
    target = str(getattr(store, "target", "") or "")
    if getattr(store, "kind", None) != "sqlite" or "://" in target or not target or target == ":memory:":
        raise SecretError("set KORA_SECRET_KEY (32 characters or more, the same on every instance)", 503)
    path = Path(target).parent / KEY_FILE             # one installation, one file: next to the database, for KORA's user only
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(os.urandom(32))
            log.warning("created %s to encrypt what KORA keeps secret; keep it with the database, or set KORA_SECRET_KEY", path.name)
        except FileExistsError:
            pass
    key = path.read_bytes()
    if len(key) != 32:
        raise SecretError("the key file next to the database is damaged; set KORA_SECRET_KEY", 503)
    return key


class SecretStore:
    """Secrets by scope and name. A scope is one system ("system:erp") or the AI engine ("engine")."""

    def __init__(self, store):
        self.store = store

    def _key(self) -> bytes:
        return hmac.new(master_key(self.store), b"kora secret store 1", "sha256").digest()   # its own key, not the master

    @staticmethod
    def _aad(scope: str, name: str, origins: list[str]) -> bytes:
        return json.dumps([scope, name, origins]).encode()

    @staticmethod
    def _id(scope: str, name: str) -> str:
        return hashlib.sha256(json.dumps([scope, name]).encode()).hexdigest()

    def put(self, scope: str, name: str, value, origins, by: str | None) -> dict:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        if not isinstance(value, str):
            raise SecretError("the secret must be text")
        value = value.strip()
        if not value or len(value) > MAX_VALUE:
            raise SecretError(f"the secret must have 1 to {MAX_VALUE} characters")
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            # a line break inside (a wrapped key pasted from a mail) cannot be sent in a header, and the error of the
            # HTTP library would quote the value
            raise SecretError("the secret contains a line break or another control character; enter it as one line")
        origins = sorted({o for o in origins if o})
        if not origins:
            raise SecretError("there is no address this secret belongs to; set the address first")
        nonce = os.urandom(12)
        sealed = base64.b64encode(nonce + AESGCM(self._key()).encrypt(nonce, value.encode(), self._aad(scope, name, origins))).decode()
        now, sid = time.time(), self._id(scope, name)
        with self.store.tx():
            if self.store.changed("UPDATE secrets SET sealed=?, origins=?, updated=?, updated_by=? WHERE id=?",
                                  (sealed, json.dumps(origins), now, by, sid)) == 0:
                self.store.x("INSERT INTO secrets(id,scope,name,sealed,origins,created,updated,updated_by) VALUES(?,?,?,?,?,?,?,?)",
                             (sid, scope, name, sealed, json.dumps(origins), now, now, by))
        return {"name": name, "origins": origins, "updated": now, "updated_by": by}

    def get(self, scope: str, name: str, to: str, need=None) -> str | None:
        """The value, for a call to the address `to`. None if there is no such secret. SecretError if it was
        entered for another address, or cannot be read with the key this process has.

        need: further addresses the secret must have been entered for. A client secret is sent to the token
        endpoint, but the token it buys is sent to the system; so it is handed out only while the system is where
        it was when the secret was entered."""
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        row = self.store.one("SELECT sealed, origins FROM secrets WHERE id=?", (self._id(scope, name),))
        if row is None:
            return None
        origins = json.loads(row["origins"] or "[]")
        if origin(to) not in origins or any(origin(n) not in origins for n in need or ()):
            there = sorted({origin(to), *(origin(n) for n in need or ())} - set(origins) - {""})
            raise SecretError(f"the secret {name} was entered for {', '.join(origins)} and is not used for "
                              f"{', '.join(there) or 'this address'}; enter it again for the new address", 409)
        try:
            raw = base64.b64decode(row["sealed"])
            return AESGCM(self._key()).decrypt(raw[:12], raw[12:], self._aad(scope, name, origins)).decode()
        except SecretError:
            raise
        except Exception:
            raise SecretError(f"the secret {name} cannot be read with the key of this installation; enter it again", 409) from None

    def status(self, scope: str) -> dict[str, dict]:
        """Which secrets of a scope are set, for which addresses, since when and by whom. Never a value."""
        return {r["name"]: {"origins": json.loads(r["origins"] or "[]"), "updated": r["updated"], "updated_by": r["updated_by"]}
                for r in self.store.q("SELECT name, origins, updated, updated_by FROM secrets WHERE scope=? ORDER BY name", (scope,))}

    def drop(self, scope: str, name: str | None = None) -> int:
        if name is None:
            return self.store.changed("DELETE FROM secrets WHERE scope=?", (scope,))
        return self.store.changed("DELETE FROM secrets WHERE id=?", (self._id(scope, name),))

    def stamp(self):
        r = self.store.one("SELECT max(updated) u, count(*) n FROM secrets")
        return (r["u"], r["n"])
