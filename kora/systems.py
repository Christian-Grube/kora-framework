"""Systems docked in the dashboard (1.13).

A system in the gateways folder is part of the installation: a YAML file (or Python) that changes with a
deployment, with credentials from the environment. A company without that machinery docks a system while KORA
runs: someone with the right `connections: manage` enters the same YAML in the dashboard, and the credentials go
into KORA's own secret store (secretstore.py). This module lives in the process that runs the gateways (the
gateway service, or the core in local mode). It keeps such systems in that process's database and loads them
next to the ones from files.

What can be docked this way is narrower than what a file may say, because a web page is easier to reach than
the file system of the server:

* kinds rest (REST and OData), mcp over HTTP, and a2a. No Python, and no MCP server started as a program.
* addresses are written out, pass the checks of secretstore.url_problem, and are checked again when a call
  goes out. Nothing is read from an environment variable: the names under auth are names in the secret store.
* sign-in types none, basic, bearer, api_key, oauth2 and on_behalf_of. The types that read the platform's
  service bindings stay with files.

What a docked system may do is still decided elsewhere: its commands are usable only by a skill that lists them,
a skill only by the roles that name it, and the level of every command (read, draft, act) is checked for every
call. KORA_SYSTEMS_DASHBOARD=off switches docking off; systems then come from files only.
"""
from __future__ import annotations
import json, logging, os, re, threading, time
from pathlib import Path
import yaml

from . import connectors, gateway, schema
from .secretstore import SecretError, SecretStore, origin, pinned_client, url_problem

log = logging.getLogger("kora.systems")
NAME = re.compile(r"[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*")
SECRET_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,63}")
HEADER = re.compile(r"[A-Za-z0-9-]{1,64}")
HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,250}[a-z0-9])?(:\d{1,5})?")
MAX_TEXT = 60_000
MAX_COMMANDS = 200
KINDS = ("rest", "mcp", "a2a", "mailbox")
AUTH_TYPES = ("none", "basic", "bearer", "api_key", "oauth2", "on_behalf_of")
NOT_HERE = {"base_url_env": "write the address itself (base_url)", "url_env": "write the address itself (url)",
            "agent_card_url_env": "write the address itself (agent_card_url)",
            "openapi": "an OpenAPI description is a file; it belongs to a system in the gateways folder",
            "command": "an MCP server started as a program belongs to a system in the gateways folder",
            "args": "an MCP server started as a program belongs to a system in the gateways folder",
            "env": "an MCP server started as a program belongs to a system in the gateways folder"}
AUTH_NOT_HERE = ("destination", "service", "service_env", "connectivity", "connectivity_env", "principal_propagation", "user_token")
NO_HEADER = {"host", "content-length", "transfer-encoding", "connection", "cookie", "content-type",
             # headers that servers and proxies write into their access logs, or that mean something else on the way
             "user-agent", "referer", "origin", "proxy-authorization", "upgrade", "te", "trailer", "via", "expect",
             "range", "forwarded", "accept", "accept-encoding"}
METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD")
WRITES = ("PUT", "PATCH", "DELETE")                 # never a read, whatever the text says
MAX_SPEC = 200_000                                  # characters of the specification once it is read


class _Plain(yaml.SafeLoader):
    """YAML without anchors and aliases. A short text with aliases can stand for millions of values; a system
    description has no use for them."""

    def compose_node(self, parent, index):
        if self.check_event(yaml.events.AliasEvent):
            raise yaml.YAMLError("anchors and aliases (& and *) cannot be used here; write the value out")
        return super().compose_node(parent, index)


def read(text: str):
    """The specification a text describes. yaml.YAMLError if it is not YAML this module accepts."""
    if "&" in text or "*" in text:                  # only then can there be an alias; the plain loader is the usual one
        spec = yaml.load(text, Loader=_Plain)       # nosec B506 - a SafeLoader, narrowed further
    else:
        spec = yaml.safe_load(text)
    if len(json.dumps(spec, default=str)) > MAX_SPEC:
        raise yaml.YAMLError("the description is too large")
    return spec


class SystemsError(Exception):
    def __init__(self, message: str, problems: list[str] | None = None, status: int = 400):
        super().__init__(message)
        self.problems, self.status = problems or [], status


def kind_of(spec: dict) -> str:
    return str(spec.get("type", "rest"))


def commands_of(spec: dict) -> dict:
    """The commands a specification offers, by name: under `tools` for an MCP server, else under `commands`."""
    if kind_of(spec) == "mailbox":                     # the same four for every mailbox (mailbox.py)
        from .mailbox import commands
        return commands(spec)
    c = spec.get("tools" if kind_of(spec) == "mcp" else "commands")
    return c if isinstance(c, dict) else {}


def targets(spec: dict, env: bool = False) -> list[str]:
    """The addresses calls of this system go to (scheme, host, port). env: also read *_env names, for a system
    from a file."""
    kind, out = kind_of(spec), []
    if kind == "mailbox":
        from .mailbox import target
        return [origin(target(spec))] if origin(target(spec)) else []
    keys = {"rest": ("base_url",), "mcp": ("url",), "a2a": ("agent_card_url", "url")}.get(kind, ())
    for k in keys:
        v = spec.get(k) or (os.environ.get(str(spec.get(k + "_env") or "")) if env else None)
        if isinstance(v, str) and origin(v):
            out.append(origin(v))
    if kind == "a2a":                                  # the card may name another host, if the specification allows it
        schemes = sorted({o.split("://")[0] for o in out}) or ["https"]
        for h in spec.get("allowed_hosts") or []:
            out += [f"{s}://{str(h).lower()}" for s in schemes]
    return sorted({origin(o) for o in out if origin(o)})


def secret_origins(spec: dict, env: bool = False) -> dict[str, list[str]]:
    """Every secret a specification names, with the addresses it is bound to: the system itself for a user, a
    password, a token or a key. A client id and a client secret are sent to the token endpoint, but the token they
    buy is sent to the system; they are bound to both, so they are not used on once the system moves."""
    out: dict[str, set] = {}
    a = spec.get("auth") if isinstance(spec.get("auth"), dict) else {}
    there = targets(spec, env)

    def add(name, where):
        if isinstance(name, str) and name:
            out.setdefault(name, set()).update(where)
    t = a.get("type", "none")
    if t == "basic":
        add(a.get("user_env"), there); add(a.get("password_env"), there)
    elif t == "bearer":
        add(a.get("token_env"), there)
    elif t == "api_key":
        add(a.get("key_env"), there)
    for part in (a, a.get("user_token") if isinstance(a.get("user_token"), dict) else {}):
        if part.get("token_url") and (part is not a or t in ("oauth2", "on_behalf_of")):
            add(part.get("client_id_env"), [origin(part["token_url"]), *there])
            add(part.get("client_secret_env"), [origin(part["token_url"]), *there])
    return {k: sorted(o for o in v if o) for k, v in out.items()}


def restrictions(spec) -> list[str]:
    """What a system docked in the dashboard may not say. An empty list: nothing."""
    if not isinstance(spec, dict):
        return ["the text must be a mapping (gateway: name, ...)"]
    out = []
    name, kind = spec.get("gateway"), kind_of(spec)
    if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > 40 or "__" in name:
        out.append("gateway: the name has up to 40 characters: lower case letters, digits, and single - or _ between them")
    if kind not in KINDS:
        return out + [f"type: {kind!r} cannot be docked here; use one of {', '.join(KINDS)}"]
    if kind == "mailbox":
        from . import mailbox
        bad = url_problem(f"https://{spec.get('host')}", "host") if isinstance(spec.get("host"), str) else None
        a = spec.get("auth") if isinstance(spec.get("auth"), dict) else {}
        for k in ("user_env", "password_env"):
            if not (isinstance(a.get(k), str) and SECRET_NAME.fullmatch(a[k])):
                out.append(f"auth.{k}: the name of the secret is missing")
        return out + mailbox.problems(spec) + ([bad] if bad and not any(p.startswith("host:") for p in mailbox.problems(spec)) else [])
    for k, why in NOT_HERE.items():
        if k in spec:
            out.append(f"{k}: {why}")
    if kind == "mcp" and spec.get("transport", "http") != "http":
        out.append("transport: only http can be docked here")
    need = {"rest": ("base_url",), "mcp": ("url",), "a2a": ()}[kind]
    for k in need:
        if not spec.get(k):
            out.append(f"{k}: the address is missing")
    if kind == "a2a" and not (spec.get("agent_card_url") or spec.get("url")):
        out.append("agent_card_url: the address of the agent card is missing")
    for k in ("base_url", "url", "agent_card_url"):
        if spec.get(k) is not None:
            bad = url_problem(spec[k], k)
            if bad:
                out.append(bad)
    hosts = spec.get("allowed_hosts")
    if hosts is not None:
        # a host the card may name is called with the scheme of the card: plain http only where http is allowed at all
        schemes = sorted({str(spec.get(k) or "").split("://")[0].lower() for k in ("agent_card_url", "url") if spec.get(k)} & {"http", "https"}) or ["https"]
        if not isinstance(hosts, list) or len(hosts) > 20 or any(not isinstance(h, str) or not HOST.fullmatch(h.lower()) for h in hosts):
            out.append("allowed_hosts: a list of up to 20 host names (host or host:port)")
        else:
            out += [bad for h in hosts for s in schemes for bad in [url_problem(f"{s}://{h}", "allowed_hosts")] if bad]
    a = spec.get("auth")
    if a is not None and not isinstance(a, dict):
        return out + ["auth: must be a mapping"]
    a = a or {}
    t = a.get("type", "none")
    if t not in AUTH_TYPES:
        out.append(f"auth.type: {t!r} cannot be used here; use one of {', '.join(AUTH_TYPES)}")
    for k in AUTH_NOT_HERE:
        if k in a:
            out.append(f"auth.{k}: belongs to a system in the gateways folder")
    if t in ("oauth2", "on_behalf_of") or a.get("token_url") is not None:
        bad = url_problem(a.get("token_url"), "auth.token_url")
        if bad:
            out.append(bad)
    wanted = {"basic": ("user_env", "password_env"), "bearer": ("token_env",), "api_key": ("key_env",),
              "oauth2": ("client_id_env", "client_secret_env"), "on_behalf_of": ("client_id_env", "client_secret_env")}.get(t, ())
    for k in wanted:
        if not a.get(k):
            out.append(f"auth.{k}: the name of the secret is missing")
    for k, v in a.items():
        if k.endswith("_env") and not (isinstance(v, str) and SECRET_NAME.fullmatch(v)):
            out.append(f"auth.{k}: the name of a secret has letters, digits and _ and starts with a letter")
    for where, v in (("auth.header", a.get("header")), ("forward_user", spec.get("forward_user")),
                     ("forward_approver", spec.get("forward_approver"))):
        if isinstance(v, bool) and where != "auth.header" and kind != "rest":
            continue                                # an MCP server and an agent get the person in the message itself
        if v is not None and (not isinstance(v, str) or not HEADER.fullmatch(v) or v.lower() in NO_HEADER):
            out.append(f"{where}: not a header name that can be used here")
        elif isinstance(v, str) and where != "auth.header" and v.lower() in ("authorization", str(a.get("header", "X-API-Key")).lower()):
            out.append(f"{where}: this header carries the sign-in of the system; the person needs a header of their own")
    for k in ("timeout", "poll_seconds"):
        v = spec.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not 0 < v <= 300):
            out.append(f"{k}: a number of seconds up to 300")
    cmds = commands_of(spec)
    if len(cmds) > MAX_COMMANDS:
        out.append(f"at most {MAX_COMMANDS} commands in one system")
    for cname, c in cmds.items():
        if not isinstance(cname, str) or not re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z0-9_]+)*", cname) or "__" in cname or len(cname) > 60:
            out.append(f"command {cname!r}: names have lower case letters, digits and _, parts separated by a dot")
        if kind == "rest" and isinstance(c, dict):
            p = c.get("path")
            if not isinstance(p, str) or not p.startswith("/") or p.startswith("//") or "\\" in p or any(ch.isspace() for ch in p):
                out.append(f"command {cname}: path starts with one / and has no spaces")
            m = str(c.get("method", "GET")).upper()
            if m not in METHODS:
                out.append(f"command {cname}: method must be one of {', '.join(METHODS)}")
            elif m in WRITES and c.get("level", "read") == "read":
                out.append(f"command {cname}: {m} changes something, so its level is draft or act, not read")
    return out


def shape(spec: dict, name: str, c) -> str:
    """What a command does at the system, in a few words: the method and path of a REST call, the tool of an MCP server."""
    c = c if isinstance(c, dict) else {}
    if kind_of(spec) == "rest":
        return f"{str(c.get('method', 'GET')).upper()} {c.get('path', '')}"[:200]
    if kind_of(spec) == "mcp":
        return f"tool {c.get('tool', name)}"[:200]
    if kind_of(spec) == "mailbox":
        return {"draft": "writes into the drafts folder, never sends"}.get(name, "reads over IMAP, marks nothing as read")
    return ""


def notes(spec: dict) -> list[str]:
    """What a reviewer should look at twice. Nothing here stops a system from being docked."""
    out = []
    if kind_of(spec) == "rest":
        for name, c in commands_of(spec).items():
            if isinstance(c, dict) and str(c.get("method", "GET")).upper() == "POST" and c.get("level", "read") == "read":
                out.append(f"{name} is a POST at level read: it runs without approval, so it must only read")
    return out


def sign_in_address(spec: dict | None) -> str | None:
    a = (spec or {}).get("auth") if isinstance((spec or {}).get("auth"), dict) else {}
    v = a.get("token_url")
    return str(v).split("?")[0][:200] if isinstance(v, str) and v else None


def diff(old: dict | None, new: dict | None) -> dict:
    """What changes between two specifications, in terms a reviewer decides on: commands and their levels, the
    addresses calls go to, and how the system is signed in to."""
    a, b = commands_of(old or {}), commands_of(new or {})
    lv = lambda c: (c or {}).get("level", "read") if isinstance(c, dict) else "read"
    keys = lambda x, y: sorted(str(k) for k in set(x) | set(y) if x.get(k) != y.get(k))[:20]
    part = lambda c: c if isinstance(c, dict) else {}
    out = {"added": [{"command": k, "level": lv(b[k]), "does": shape(new or {}, k, b[k])} for k in sorted(set(b) - set(a))],
           "removed": sorted(set(a) - set(b)),
           "levels": [{"command": k, "from": lv(a[k]), "to": lv(b[k])} for k in sorted(set(a) & set(b)) if lv(a[k]) != lv(b[k])],
           # a command that keeps its name and level can still become another call: say what it did and what it does
           "changed": [{"command": k, "from": shape(old or {}, k, a[k]), "to": shape(new or {}, k, b[k]), "keys": keys(part(a[k]), part(b[k]))}
                       for k in sorted(set(a) & set(b)) if a[k] != b[k]]}
    if old is None or new is None:
        return out
    ta, tb = targets(old), targets(new)
    if ta != tb:
        out["targets"] = {"from": ta, "to": tb}
    aa, ab = (old.get("auth") if isinstance(old.get("auth"), dict) else {}), (new.get("auth") if isinstance(new.get("auth"), dict) else {})
    sa, sb = aa.get("type", "none"), ab.get("type", "none")
    if sa != sb:
        out["sign_in"] = {"from": sa, "to": sb}
    if sign_in_address(old) != sign_in_address(new):
        # where client id and secret are sent, and with on_behalf_of the sign-in token of every person who calls
        out["sign_in_address"] = {"from": sign_in_address(old), "to": sign_in_address(new)}
    rest = [k for k in keys(aa, ab) if k not in ("type", "token_url")]
    if rest:
        out["auth"] = rest
    other = [k for k in keys(old, new) if k not in ("auth", "commands", "tools", "description", "base_url", "url", "agent_card_url", "gateway")]
    if other:
        out["settings"] = other
    return out


class Said(RuntimeError):
    """A failure of the connection test in KORA's own words, safe to show."""
    kora = True


class Systems:
    def __init__(self, store, files=None, enabled: bool | None = None):
        self.store, self.secrets = store, SecretStore(store)
        self.files = set(gateway.REGISTRY if files is None else files)      # names taken by the gateways folder
        off = os.environ.get("KORA_SYSTEMS_DASHBOARD", "").strip().lower() in ("0", "off", "false", "no")
        self.enabled = (not off) if enabled is None else enabled
        self.loaded: dict[str, int] = {}                # name -> version in force in this process
        self.meta: dict[str, dict] = {}
        self.broken: dict[str, str] = {}                # stored system that could not be loaded -> why
        self.version = 0                                # goes up whenever the registry changed
        self._stamp, self._checked = None, 0.0
        self._lock = threading.RLock()

    # ------------------------------------------------------------------ in force
    def install(self) -> "Systems":
        """Make this the systems and the secret store of the process."""
        connectors.SECRETS = self.secret
        gateway.SYSTEMS = self
        self.refresh(force=True)
        return self

    def secret(self, system, name: str, to: str, need=None) -> str | None:
        try:
            return self.secrets.get(f"system:{system}", name, to, need)
        except SecretError as e:
            raise KeyError(str(e)) from None

    def build(self, spec: dict, name: str):
        """The gateway a specification describes, not registered anywhere."""
        made: dict = {}
        token = gateway._BUILD.set(made)
        try:
            gw = connectors.load_spec(spec, Path(f"system {name}"))
        finally:
            gateway._BUILD.reset(token)
        if gw is None:
            raise ValueError("this is the description of an interface, not a system (gateway: name is missing)")
        gw.managed = True
        for part in (getattr(gw, "connector", None), getattr(gw, "mail", None), getattr(getattr(gw, "mcp", None), "auth", None),
                     getattr(getattr(gw, "a2a", None), "auth", None)):
            if part is not None:
                part.managed = True
        for client in (getattr(gw, "mcp", None), getattr(gw, "a2a", None)):
            if client is not None and getattr(client, "own_client", False):
                client.client.close()               # made before this was known to be a docked system:
                client.client = pinned_client(30.0)  # connect to the checked address only
        return gw

    def stamp(self):
        r = self.store.one("SELECT max(updated) u, count(*) n FROM systems")
        return (r["u"], r["n"])

    def refresh(self, force: bool = False) -> bool:
        """Bring the gateways of this process in line with the database. True if something changed."""
        if not self.enabled:
            return False
        with self._lock:
            self._checked = time.time()
            stamp = self.stamp()
            if stamp == self._stamp and not force:
                return False
            self._stamp = stamp
            rows = {r["name"]: r for r in self.store.q("SELECT name, content, version, updated, updated_by FROM systems ORDER BY name")}
            broken = {}
            for name, r in rows.items():
                self.meta[name] = {"version": r["version"], "updated": r["updated"], "updated_by": r["updated_by"]}
                if self.loaded.get(name) == r["version"] and name in gateway.REGISTRY:
                    continue
                try:
                    if name in self.files:
                        raise ValueError("a gateway from the gateways folder has this name")
                    spec = read(r["content"])
                    wrong = restrictions(spec)
                    if wrong or spec.get("gateway") != name:
                        raise ValueError("; ".join(wrong) or "the name does not fit the entry")
                    gateway.REGISTRY[name] = self.build(spec, name)
                    self.loaded[name] = r["version"]
                except Exception as e:                   # kept, shown as broken, and never in the way of the others
                    broken[name] = str(e)[:300]
                    if self.loaded.pop(name, None) is not None:
                        gateway.REGISTRY.pop(name, None)
                    log.warning("system %s from the dashboard is not in force: %s", name, broken[name])
            for name in [n for n in self.loaded if n not in rows]:
                gateway.REGISTRY.pop(name, None)
                del self.loaded[name]
                self.meta.pop(name, None)
            self.broken = broken
            self.version += 1
            return True

    def maybe_refresh(self, every: float = 5.0) -> None:
        if self.enabled and time.time() - self._checked > every:    # another instance of the service may have changed something
            self.refresh()

    # ------------------------------------------------------------------ what is there
    def describe(self, out: dict) -> None:
        """Add to the list of gateways what only this module knows: which secrets can be entered in the dashboard,
        which are set and where they come from, and the systems that are stored but not in force."""
        for name, info in out.items():
            g = gateway.REGISTRY.get(name)
            spec = getattr(g, "spec", None) or {}
            managed = bool(getattr(g, "managed", False))
            stored = self.secrets.status(f"system:{name}") if getattr(g, "kind", "python") in KINDS else {}
            can = secret_origins(spec, env=not managed) if getattr(g, "kind", "python") in KINDS else {}
            detail = {}
            for n in sorted(set(info.get("secrets") or {}) | set(can)):
                here = stored.get(n)
                fits = bool(here) and set(can.get(n, [])) <= set(here["origins"]) and bool(can.get(n))
                in_env = (not managed) and os.environ.get(n) is not None
                detail[n] = {"from": "environment" if in_env else "store" if fits else None,
                             "enterable": self.enabled and n in can and bool(can[n]),
                             "stale": bool(here) and not fits, "origins": can.get(n, []),
                             "updated": here["updated"] if here else None, "updated_by": here["updated_by"] if here else None}
            info["secrets"] = {n: d["from"] is not None for n, d in detail.items()}
            info["secret_info"] = detail
            if managed:
                info.update(self.meta.get(name, {}))
        for name, why in self.broken.items():
            out[name] = {"kind": "?", "description": "", "target": None, "secrets": {}, "secret_info": {}, "commands": [],
                         "source": "dashboard", "broken": why, **self.meta.get(name, {})}

    def info(self) -> dict:
        """Whether docking is possible in this process, and why not."""
        if not self.enabled:
            return {"enabled": False, "why": "KORA_SYSTEMS_DASHBOARD is off: systems come from the gateways folder only"}
        try:
            self.secrets._key()
        except SecretError as e:
            return {"enabled": True, "secrets": False, "why": str(e)}
        return {"enabled": True, "secrets": True}

    def get(self, name: str) -> dict:
        r = self.store.one("SELECT name, content, version, updated, updated_by FROM systems WHERE name=?", (name,))
        if r is None:
            if name in gateway.REGISTRY:
                raise SystemsError(f"{name} comes from the gateways folder; it is changed there", status=409)
            raise SystemsError(f"no system {name}", status=404)
        return {"name": r["name"], "text": r["content"], "version": r["version"], "updated": r["updated"], "updated_by": r["updated_by"]}

    # ------------------------------------------------------------------ check, save, remove
    def check(self, text) -> dict:
        """Read a specification and say what it would dock. Changes nothing."""
        if not isinstance(text, str) or not text.strip():
            raise SystemsError("the text of the system is missing")
        if len(text) > MAX_TEXT:
            raise SystemsError(f"the text is longer than {MAX_TEXT} characters")
        try:
            spec = read(text)
        except yaml.YAMLError as e:
            mark = getattr(e, "problem_mark", None)
            own = str(e) if not mark and len(str(e)) < 120 else ""       # this module's own refusals say why
            raise SystemsError(own or "not valid YAML" + (f" (line {mark.line + 1})" if mark else "")) from None
        problems = restrictions(spec)
        name = spec.get("gateway") if isinstance(spec, dict) else None
        if not problems and (name in self.files or (name in gateway.REGISTRY and name not in self.loaded and name not in self.broken)):
            problems.append(f"gateway: a system named {name} comes from the gateways folder; choose another name")
        gw = None
        if not problems:
            try:
                gw = self.build(spec, name)
            except (ValueError, KeyError, TypeError) as e:
                problems.append(str(e).replace(f"system {name}: ", ""))
        if problems:
            raise SystemsError("the system cannot be docked like this", problems)
        old = self.store.one("SELECT content, version FROM systems WHERE name=?", (name,))
        try:
            before = read(old["content"]) if old else None
        except yaml.YAMLError:                       # what is stored cannot be read: the new text replaces it as a whole
            before = None
        before = before if isinstance(before, dict) or before is None else {}
        cmds = commands_of(spec)
        return {"name": name, "kind": kind_of(spec), "description": gw.description, "targets": targets(spec),
                "sign_in": {"type": (spec.get("auth") or {}).get("type", "none"), "address": sign_in_address(spec)},
                "commands": [{"name": c.name, "level": c.level, "description": c.description, "does": shape(spec, c.name, cmds.get(c.name))}
                             for c in gw.commands.values()],
                "secrets": secret_origins(spec), "version": old["version"] if old else 0, "exists": bool(old),
                "changes": diff(before, spec), "notes": notes(spec)}

    def save(self, by: str | None, text: str, expect: int | None = None) -> dict:
        self._on()
        info = self.check(text)
        name, now = info["name"], time.time()
        with self.store.tx():
            if self.store.d.lock_sql:
                self.store.q(self.store.d.lock_sql, ("connections",))
            old = self.store.one("SELECT version FROM systems WHERE name=?", (name,))
            have = old["version"] if old else 0
            if expect is not None and expect != have:
                raise SystemsError(f"{name} was changed in the meantime (version {have}); look at it again", status=409)
            if old:
                self.store.x("UPDATE systems SET content=?, version=?, updated=?, updated_by=? WHERE name=?", (text, have + 1, now, by, name))
            else:
                self.store.x("INSERT INTO systems(name,content,version,created,created_by,updated,updated_by) VALUES(?,?,?,?,?,?,?)",
                             (name, text, 1, now, by, now, by))
        for n in set(self.secrets.status(f"system:{name}")) - set(info["secrets"]):
            self.secrets.drop(f"system:{name}", n)       # a secret the system no longer names is not kept
        self.refresh(force=True)
        if name in self.broken:
            raise SystemsError(f"{name} was saved but is not in force: {self.broken[name]}", status=500)
        return {**info, "version": have + 1}

    def remove(self, by: str | None, name: str) -> dict:
        self._on()
        if not self.store.one("SELECT name FROM systems WHERE name=?", (name,)):
            raise SystemsError(f"no system {name} docked in the dashboard", status=404)
        with self.store.tx():
            self.store.x("DELETE FROM systems WHERE name=?", (name,))
            self.secrets.drop(f"system:{name}")
        self.refresh(force=True)
        return {"name": name}

    def _on(self) -> None:
        if not self.enabled:
            raise SystemsError("docking systems in the dashboard is switched off (KORA_SYSTEMS_DASHBOARD)", status=409)

    # ------------------------------------------------------------------ secrets
    def _spec(self, system: str) -> tuple[dict, bool]:
        g = gateway.REGISTRY.get(system)
        if g is None or getattr(g, "kind", "python") not in KINDS:
            raise SystemsError(f"no system {system} whose secrets can be entered here", status=404)
        return getattr(g, "spec", None) or {}, bool(getattr(g, "managed", False))

    def set_secret(self, by: str | None, system: str, name: str, value) -> dict:
        self._on()
        spec, managed = self._spec(system)
        where = secret_origins(spec, env=not managed).get(name)
        if where is None:
            raise SystemsError(f"{system} names no secret {name}", status=404)
        try:
            out = self.secrets.put(f"system:{system}", name, value, where, by)
        except SecretError as e:
            raise SystemsError(str(e), status=e.status) from None
        self._forget(system)
        return out

    def drop_secret(self, by: str | None, system: str, name: str) -> dict:
        self._on()
        self._spec(system)
        if not self.secrets.drop(f"system:{system}", name):
            raise SystemsError(f"{system} has no secret {name} in the store", status=404)
        self._forget(system)
        return {"name": name}

    def _forget(self, system: str) -> None:
        """Tokens and sessions made with the old credentials are not used on."""
        g = gateway.REGISTRY.get(system)
        for part in (getattr(g, "connector", None), getattr(getattr(g, "mcp", None), "auth", None),
                     getattr(getattr(g, "a2a", None), "auth", None)):
            if part is not None:
                part._token = None
                part._tokens = connectors._TokenCache()
        try:
            if getattr(g, "mcp", None) is not None:
                g.mcp._reset()
        except Exception:                               # nosec B110: a session that cannot be reset starts anew by itself
            pass

    # ------------------------------------------------------------------ test
    def test(self, name: str) -> dict:
        """Try the connection: sign in and ask the system for an answer. Says which step worked and how the system
        answered (a status), never what it answered."""
        g = gateway.REGISTRY.get(name)
        if g is None:
            raise SystemsError(f"no system {name}", status=404)
        kind, steps, t0 = getattr(g, "kind", "python"), [], time.time()

        def step(what: str, fn) -> bool:
            try:
                steps.append({"step": what, "ok": True, "detail": fn()})
                return True
            except Exception as e:
                if isinstance(e, (KeyError, PermissionError)):
                    text = str(e).strip("'\"")[:200]        # KORA's own words: a missing secret, a refused address
                elif isinstance(e, (RuntimeError, ValueError)) and getattr(e, "kora", False):
                    text = str(e)[:200]
                else:                                       # anything else may quote what the system sent, or a header
                    said = re.search(r"answered (\d{3})\b", str(e))
                    text = f"the system answered with status {said.group(1)}" if said else f"it did not work ({type(e).__name__})"
                steps.append({"step": what, "ok": False, "detail": text})
                return False
        if kind == "rest":
            conn, box = g.connector, {}

            def sign_in():
                box["p"] = conn.prepare(None)
                return {"none": "no sign-in needed"}.get(conn.auth.get("type", "none"), f"credentials complete ({conn.auth.get('type')})")

            def reach():
                p = box["p"]
                conn.guard(p["base"])
                http = conn._http(p["proxy"])
                try:
                    r = http.request("GET", p["base"], headers=p["headers"], auth=p["auth"], params=p["query"] or None, timeout=10)
                finally:
                    if http is not conn.client:
                        http.close()
                if r.status_code in (401, 403):
                    raise Said(f"the system refused the credentials (status {r.status_code})")
                if r.status_code >= 500:
                    raise Said(f"the system answered with status {r.status_code}")
                return f"the system answered (status {r.status_code})"
            step("sign-in", sign_in) and step("reach the system", reach)
        elif kind == "mcp":
            def tools():
                try:
                    g.mcp._reset()
                except Exception:                           # nosec B110
                    pass
                offered = g.mcp.tools()
                want = {(c or {}).get("tool", n) for n, c in commands_of(g.spec).items()}
                missing = sorted(want - set(offered))
                if missing:
                    raise Said("the server does not offer: " + ", ".join(missing)[:150])
                return f"{len(offered)} tools offered, all {len(want)} listed ones are there"
            step("list the tools", tools)
        elif kind == "mailbox":
            box = {}

            def sign_in():
                box["r"] = g.mail.test()
                return box["r"][0][1]
            step("sign-in", sign_in) and step("folders", lambda: box["r"][1][1])
        elif kind == "a2a":
            step("read the agent card", lambda: f"messages go to {origin(g.a2a.endpoint)}")
        else:
            steps.append({"step": "test", "ok": False, "detail": "a gateway written in Python cannot be tested from here"})
        return {"name": name, "ok": all(s["ok"] for s in steps), "steps": steps, "ms": int((time.time() - t0) * 1000)}


def run(systems: Systems | None, op: str, by: str | None = None, name: str | None = None, text: str | None = None,
        value: str | None = None, secret: str | None = None, expect: int | None = None) -> dict:
    """One management call, the same in local mode and in the gateway service."""
    if systems is None:
        raise SystemsError("this process keeps no systems of its own (it needs a database)", status=409)
    if op == "info":
        return systems.info()
    if op == "get":
        return systems.get(str(name))
    if op == "check":
        return systems.check(text)
    if op == "save":
        return systems.save(by, text, expect)
    if op == "remove":
        return systems.remove(by, str(name))
    if op == "secret.set":
        return systems.set_secret(by, str(name), str(secret), value)
    if op == "secret.drop":
        return systems.drop_secret(by, str(name), str(secret))
    if op == "test":
        return systems.test(str(name))
    raise SystemsError(f"unknown operation {op!r}", status=400)
