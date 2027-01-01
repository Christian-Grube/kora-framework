"""Gateways: the only way a worker reaches a business system.

A gateway is a Python module in the project's gateways/ folder. It registers a fixed list of commands.
Each command has a level (read, draft, act). The worker passes only the command name, arguments and
its job number. The gateway loads the identity from the job in the store, checks the skill's permission
profile, applies the data scope, writes the audit record and calls the system with credentials the
worker never sees. Draft commands do not change anything: they create an approval; the change is
applied only after a human approves.

Two ways to run gateways:
  local   gateways are loaded into the KORA process (development, small installations)
  remote  gateways run in their own service (kora gateway), the only place that holds system
          credentials. The core sends a signed, short-lived job ticket with every call; the service
          checks it and enforces the skill's commands and levels a second time. See gateway_server.py.
"""
from __future__ import annotations
import contextvars, hashlib, hmac, importlib.util, inspect, json, os, sys, threading, time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

REGISTRY: dict[str, "Gateway"] = {}
# While a system from the dashboard is checked it is built into its own dict, not into the registry: a system
# that is only being looked at never answers a call.
_BUILD: contextvars.ContextVar[dict | None] = contextvars.ContextVar("kora_gateway_build", default=None)
RULES = None                  # approvalrules.Rules: drafts the operator lets through without a person (1.28)
SYSTEMS = None                # systems.Systems of this process, where gateways run here (local mode, gateway service)


@dataclass
class Command:
    name: str
    level: str
    fn: Callable
    description: str
    params: dict
    apply: Callable | None = None       # for draft commands: runs after approval
    view: dict | None = None            # 1.36: how the person sees it: a list, a record or a form (views.py)


@dataclass
class Context:
    """What a gateway command sees. Built by KORA from the job, never by the worker."""
    job: int
    user: str
    roles: list
    scope: dict
    skill: str
    store: Any = None

    def secret(self, name: str) -> str:
        """Secrets come from the environment or a vault adapter, never from the model or the skill."""
        v = os.environ.get(name)
        if v is None:
            raise KeyError(f"secret {name} not configured")
        return v


class Gateway:
    def __init__(self, name: str, description: str = "", scope: list | None = None, identity: str = "technical"):
        """scope: the keys of the person's data scope this gateway's code filters by (1.30), e.g. ["region"];
        None says nothing, and kora check names every command a role with a scope reaches. identity: "person"
        where the system sees the person who asked (principal propagation), "technical" where it sees KORA."""
        if identity not in ("technical", "person"):
            raise ValueError("identity must be technical or person")
        self.name, self.description = name, description
        self.scope_keys = None if scope is None else list(scope)
        self.identity = identity
        self.commands: dict[str, Command] = {}
        self.managed = False                # True: docked in the dashboard, kept in the database (systems.py)
        target = _BUILD.get()
        (REGISTRY if target is None else target)[name] = self

    def command(self, name: str, level: str = "read", description: str = "", params: dict | None = None, view=None):
        """view (1.36): {"kind": "list" | "record" | "form", ...}: KORA shows the command's result or its parameters
        to the person, and no model reads what is shown. See views.py."""
        if level not in ("read", "draft", "act"):
            raise ValueError(level)
        from .views import declared
        shown = declared(view, params, level, f"{self.name}.{name}")
        def deco(fn):
            self.commands[name] = Command(name, level, fn, description or (fn.__doc__ or "").strip(), params or {}, view=shown)
            return fn
        return deco

    def on_approve(self, name: str):
        def deco(fn):
            self.commands[name].apply = fn
            return fn
        return deco


def load_gateways(folder: Path) -> dict[str, Gateway]:
    for p in sorted(folder.glob("*.py")):
        if p.name.startswith("_"):
            continue
        spec = importlib.util.spec_from_file_location(f"kora_gw_{p.stem}", p)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
    from .connectors import load_connector          # declarative REST/OData gateways
    for p in sorted([*folder.glob("*.yaml"), *folder.glob("*.yml")]):
        if not p.name.startswith("_"):
            load_connector(p)
    return REGISTRY


def find(full: str) -> tuple[Gateway, Command]:
    gw, _, cmd = full.partition(".")
    if gw not in REGISTRY or cmd not in REGISTRY[gw].commands:
        raise KeyError(f"unknown gateway command {full}")
    return REGISTRY[gw], REGISTRY[gw].commands[cmd]


def tool_name(full: str) -> str:
    return full.replace(".", "__")


def from_tool_name(name: str) -> str:
    return name.replace("__", ".")


class GatewayError(Exception):
    pass


class GatewayUnavailable(GatewayError):
    """The gateway service cannot be reached. Nothing was carried out; a draft stays pending."""


class AlreadyApplied(GatewayError):
    """The gateway service carried this approval out on an earlier attempt (the answer got lost on the way)."""


class ApplyRunning(GatewayError):
    """The gateway service is carrying this draft out right now (an earlier try whose answer has not come yet)."""


class ApplyInterrupted(GatewayError):
    """The gateway service stopped while it carried this draft out; nobody knows how far it got."""


class ApplyFailed(GatewayError):
    """The target system refused or failed to carry out an approved draft. Nothing was recorded as applied."""


class SignInRequired(GatewayError):
    """The action signs in to the target system as the approver, who has no sign-in token here."""


LEVELS = ("read", "draft", "act")


def local_catalog() -> dict[str, dict]:
    """What the loaded gateways offer: level, description, parameters. No functions, no secrets."""
    out = {}
    for g in REGISTRY.values():
        for c in g.commands.values():
            accepts = sorted(set(inspect.signature(c.fn).parameters) - {"ctx"}) if not getattr(c.fn, "accepts", None) else list(c.fn.accepts)
            entry = {"level": c.level, "description": c.description, "params": c.params, "accepts": accepts,
                     "applies": c.apply is not None}
            if c.view:
                entry["view"] = c.view
            if getattr(c.fn, "describe", None):          # MCP tools: parameters and text come from the server
                entry.update(c.fn.describe())
            out[f"{g.name}.{c.name}"] = entry
    return out


def _secret_names(spec) -> set[str]:
    """Names of the environment variables a YAML gateway reads: every *_env value, and env of stdio MCP servers."""
    out: set[str] = set()
    if isinstance(spec, dict):
        for k, v in spec.items():
            if k.endswith("_env") and isinstance(v, str) and v:
                out.add(v)
            elif k == "env" and isinstance(v, list):
                out.update(x for x in v if isinstance(x, str))
            elif k == "env" and isinstance(v, dict):
                out.update(str(x) for x in v)
            else:
                out |= _secret_names(v)
    elif isinstance(spec, list):
        for v in spec:
            out |= _secret_names(v)
    return out


def _host(url: str | None) -> str | None:
    """Scheme and host only: paths and queries can carry tokens."""
    if not url:
        return None
    from urllib.parse import urlsplit
    u = urlsplit(url)
    return f"{u.scheme}://{u.hostname}" + (f":{u.port}" if u.port else "") if u.hostname else None


def local_gateways() -> dict[str, dict]:
    """What kind of system each loaded gateway talks to, where, and whether its credentials are set.
    Never the values of credentials, never paths or queries of URLs."""
    out = {}
    for g in REGISTRY.values():
        kind = getattr(g, "kind", "python")
        spec = getattr(g, "spec", None) or {}
        env = lambda key: spec.get(key) or os.environ.get(spec.get(key + "_env") or "")
        if kind == "rest":
            target = _host(env("base_url"))
        elif kind == "mcp":
            target = _host(env("url")) if spec.get("transport", "http") != "stdio" else f"stdio: {spec.get('command', '?')}"
        elif kind == "a2a":
            target = _host(env("agent_card_url") or spec.get("url"))
        elif kind == "mailbox":
            target = str(spec.get("host") or "") or None
        else:
            target = None
        out[g.name] = {"kind": kind, "description": g.description, "target": target,
                       "secrets": {n: bool(os.environ.get(n)) for n in sorted(_secret_names(spec))},
                       "commands": sorted(g.commands), "source": "dashboard" if getattr(g, "managed", False) else "files"}
    if SYSTEMS is not None:                  # KORA's own secret store: what is set there, what can be entered there
        SYSTEMS.describe(out)
    return out


# The sign-in token of the person a command runs for, for gateways that sign in as that person (principal
# propagation). Set only around one command, never stored in the context, a payload, the audit or a ticket.
ASSERTION: contextvars.ContextVar[str | None] = contextvars.ContextVar("kora_assertion", default=None)


def current_assertion() -> str | None:
    return ASSERTION.get()


def run_local(claims: dict, full: str, args: dict, store=None, assertion: str | None = None) -> Any:
    """Execute one command in this process. Used by the local backend and by the gateway service."""
    gw, cmd = find(full)
    ctx = Context(job=claims["job"], user=claims["user"], roles=claims.get("roles", []), scope=claims.get("scope", {}),
                  skill=claims["skill"], store=store)
    token = ASSERTION.set(assertion)
    try:
        return cmd.fn(ctx, **args)
    finally:
        ASSERTION.reset(token)


def apply_local(full: str, payload: dict, assertion: str | None = None) -> Any:
    """Carry out an approved draft. The assertion is the approver's sign-in: an approved draft runs as the approver."""
    gw, cmd = find(full)
    token = ASSERTION.set(assertion)
    try:
        return cmd.apply(payload) if cmd.apply else {"note": "approved, nothing to apply"}
    finally:
        ASSERTION.reset(token)


class LocalBackend:
    kind = "local"

    def catalog(self) -> dict:
        return local_catalog()

    def gateways(self) -> dict:
        return local_gateways()

    def call(self, claims: dict, full: str, args: dict, store=None, assertion: str | None = None) -> Any:
        return run_local(claims, full, args, store, assertion)

    def apply(self, full: str, payload: dict, approval: int, by: str, assertion: str | None = None) -> Any:
        return apply_local(full, payload, assertion)

    def manage(self, op: str, **kw) -> dict:
        """Dock, change, test or remove a system, or put a secret into the store (systems.py)."""
        from . import systems
        return systems.run(SYSTEMS, op, **kw)

    def refresh(self) -> bool:
        return bool(SYSTEMS is not None and SYSTEMS.refresh())


class RemoteBackend:
    """Talks to the gateway service. Holds the ticket signing secret, no system credential."""
    kind = "remote"

    def __init__(self, url: str, secret: bytes, client=None, ttl: int = 660):
        import httpx
        self.url, self.secret, self.ttl = url.rstrip("/"), secret, ttl
        self.http = client or httpx.Client(base_url=self.url, timeout=120)
        self._catalog: dict | None = None

    def _post(self, path: str, body: dict) -> Any:
        import httpx
        try:
            r = self.http.post(path, json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            raise GatewayUnavailable(f"gateway service not reachable ({type(e).__name__}); nothing was carried out") from e
        except httpx.TransportError as e:                     # sent, but no answer: the service may have acted
            raise GatewayUnavailable(f"no answer from the gateway service ({type(e).__name__}); it is not known "
                                     "whether the call was carried out") from e
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = r.text[:300]
            if r.status_code == 409 and path == "/v1/apply":
                # only the service's explicit word counts as proof that the draft was carried out
                kind = {"applied": AlreadyApplied, "running": ApplyRunning,
                        "interrupted": ApplyInterrupted}.get(r.headers.get("x-kora-apply", ""), GatewayError)
                raise kind(f"gateway service: {detail}")
            raise GatewayError(f"gateway service: {detail}")
        return r.json()

    def catalog(self, wait: float = 0) -> dict:
        if self._catalog is None:
            from .ticket import sign
            end = time.time() + wait
            while True:
                try:
                    r = self.http.get("/v1/catalog", headers={"X-KORA-Ticket": sign({"kind": "catalog"}, self.secret, 60)})
                    r.raise_for_status()
                    self._catalog = r.json()
                    break
                except Exception as e:                        # service still starting
                    if time.time() >= end:
                        raise GatewayError(f"gateway service at {self.url} not reachable: {e}")
                    time.sleep(1)
        return self._catalog

    def gateways(self) -> dict:
        from .ticket import sign
        r = self.http.get("/v1/gateways", headers={"X-KORA-Ticket": sign({"kind": "catalog"}, self.secret, 60)})
        r.raise_for_status()
        return r.json()

    def refresh(self) -> bool:
        """Ask the service again what can be called (a system may have been docked through another core instance).
        True if the answer differs. When the service does not answer, what is known stays."""
        from .ticket import sign
        try:
            r = self.http.get("/v1/catalog", headers={"X-KORA-Ticket": sign({"kind": "catalog"}, self.secret, 60)})
            r.raise_for_status()
            new = r.json()
        except Exception:
            return False
        changed, self._catalog = new != self._catalog, new
        return changed

    def manage(self, op: str, by: str | None = None, name: str | None = None, text: str | None = None,
               value: str | None = None, secret: str | None = None, expect: int | None = None) -> dict:
        """The same as LocalBackend.manage, carried out by the gateway service. A specification and a secret travel
        next to the ticket; the ticket carries their hashes, so nothing else can be attached to it. The secret is
        not kept here: this process passes it on once."""
        import httpx
        from .systems import SystemsError
        from .ticket import sign
        claims = {"kind": "manage", "op": op, "by": by, "name": name, "secret": secret, "expect": expect,
                  "jti": os.urandom(16).hex(),       # the service carries out a ticket that changes something once
                  **({"text_sha256": assertion_hash(text)} if text is not None else {}),
                  **({"value_sha256": assertion_hash(value)} if value is not None else {})}
        body = {"ticket": sign(claims, self.secret, 60), **({"text": text} if text is not None else {}),
                **({"value": value} if value is not None else {})}
        try:
            r = self.http.post("/v1/manage", json=body)
        except httpx.TransportError as e:
            raise GatewayUnavailable(f"gateway service not reachable ({type(e).__name__})") from e
        if r.status_code >= 400:
            try:
                d = r.json().get("detail")
            except ValueError:
                d = None
            if isinstance(d, dict):
                raise SystemsError(str(d.get("message")), list(d.get("problems") or []), r.status_code)
            if r.status_code == 404:
                raise SystemsError("the gateway service is older than 1.13 and cannot dock systems; update it", status=409)
            raise GatewayError(f"gateway service: {d or r.status_code}")
        if op in ("save", "remove"):
            self.refresh()
        return r.json()

    # The person's sign-in token travels next to the ticket, not inside it: the ticket carries only its hash,
    # so the gateway service can tell it belongs to this ticket, and the token never sits in a signed blob.
    def call(self, claims: dict, full: str, args: dict, store=None, assertion: str | None = None) -> Any:
        from .ticket import sign
        extra = {"assertion_sha256": assertion_hash(assertion)} if assertion else {}
        t = sign({**claims, **extra, "kind": "job"}, self.secret, self.ttl)
        body = {"ticket": t, "command": full, "args": args, **({"assertion": assertion} if assertion else {})}
        return self._post("/v1/call", body)["result"]

    def apply(self, full: str, payload: dict, approval: int, by: str, assertion: str | None = None,
              draft: str | None = None, created: float | None = None) -> Any:
        from .ticket import sign
        extra = {"assertion_sha256": assertion_hash(assertion)} if assertion else {}
        t = sign({"kind": "apply", "command": full, "payload": payload, "approval": approval, "by": by,
                  "draft": draft, "created": created, **extra}, self.secret, 60)
        return self._post("/v1/apply", {"ticket": t, **({"assertion": assertion} if assertion else {})})["result"]

    def applied(self, approval: int, draft: str, created: float | None) -> str | None:
        """What the gateway service knows about a draft: done, running, unknown or None."""
        from .ticket import sign
        t = sign({"kind": "applied", "approval": approval, "draft": draft, "created": created}, self.secret, 60)
        return self._post("/v1/applied", {"ticket": t}).get("state")


def fingerprint(a: dict) -> str:
    """What makes a draft this draft and no other: its number, when it was created, the command and the content.
    The gateway service remembers drafts by this value; the number alone would repeat in another database."""
    return hashlib.sha256(json.dumps([a["id"], a["created"], a["gateway"], a["command"], a["payload"]],
                                     sort_keys=True, default=str).encode()).hexdigest()


def assertion_hash(assertion: str) -> str:
    return hashlib.sha256(assertion.encode()).hexdigest()


BACKEND: LocalBackend | RemoteBackend = LocalBackend()


def use(backend) -> None:
    global BACKEND
    BACKEND = backend


CACHE = None                  # readcache.ReadCache of this process, or None: results of read commands for a few seconds (1.25)


def use_cache(cache) -> None:
    global CACHE
    CACHE = cache


def forget(gateway: str) -> None:
    """Something may have changed in this gateway's system: its cached read results go."""
    if CACHE is not None:
        CACHE.clear(gateway)


def command_spec(full: str) -> dict:
    spec = BACKEND.catalog().get(full)
    if spec is None:
        raise KeyError(f"unknown gateway command {full}")
    return spec


def tool_spec(full: str) -> dict:
    c = command_spec(full)
    props, req = {}, []
    view = c.get("view") or {}
    for k, v in (c.get("params") or {}).items():
        spec = dict(v) if isinstance(v, dict) else {"type": v}
        if spec.pop("required", False) and view.get("kind") != "form":   # a form: the person fills in what is missing
            req.append(k)
        props[k] = spec
    if view.get("kind") == "list":                       # the worker may set the first query; the rows go to the person
        cols = view["columns"]
        props["filters"] = {"type": "array", "items": {"type": "array"},
                            "description": "Optional. Entries [column, op, value]; op is eq, contains, min or max. Columns: "
                                           + ", ".join(n for n, x in cols.items() if x["filter"])}
        props["sort"] = {"type": "string", "description": "Optional. A column, with a leading minus for descending. Columns: "
                                                          + ", ".join(n for n, x in cols.items() if x["sort"])}
    if view:
        note = {"form": "KORA shows the person a form for whatever is missing.",
                "list": "KORA shows the list to the person; you do not get the rows.",
                "record": "KORA shows the record to the person; you do not get its content."}[view["kind"]]
        return {"name": tool_name(full), "description": f"[{c['level']}] {c['description']} {note}",
                "input_schema": {"type": "object", "properties": props, "required": req}}
    return {"name": tool_name(full), "description": f"[{c['level']}] {c['description']}",
            "input_schema": {"type": "object", "properties": props, "required": req}}


def invoke(store, skills: dict, job_id: int, full: str, args: dict | None = None) -> Any:
    """Called on behalf of a worker. The worker supplies nothing but job number, command and arguments.
    Identity, scope and allowed commands come from the job in the store."""
    job = store.job(job_id)
    if not job or job["status"] != "running":
        raise GatewayError(f"job {job_id} is not running")
    skill = skills[job["skill"]]
    if full not in skill.gateway_commands and full != skill.precheck:
        store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.denied", command=full)
        raise GatewayError(f"skill {skill.name} may not call {full}")
    spec = command_spec(full)
    if not skill.allows(spec["level"]):
        store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.denied", command=full, level=spec["level"])
        raise GatewayError(f"profile {skill.permission} does not allow {spec['level']} command {full}")
    from . import guard
    if spec["level"] == "act" and job.get("flags"):
        store.audit(user=job["user"], job=job_id, skill=skill.name, kind="guard.blocked", command=full)
        raise GatewayError(f"{full} refused: this job has read content that looks manipulated, so nothing may take effect "
                           "without a human. Create a draft instead.")
    if spec.get("view") and job.get("source") != "view":    # 1.36: a worker asks for something the person is shown
        from . import views
        try:
            told = views.intercept(store, job, skill, full, spec, args or {})
        except (views.ViewError, ValueError) as e:
            raise GatewayError(f"{full}: {e}") from None
        if told is not None:
            return told
    clean = {k: v for k, v in (args or {}).items() if k in set(spec.get("accepts") or [])}
    claims = {"job": job_id, "user": job["user"], "roles": job["roles"], "scope": job["scope"], "skill": skill.name,
              "commands": skill.gateway_commands + ([skill.precheck] if skill.precheck else []),
              "levels": [lv for lv in LEVELS if skill.allows(lv)]}
    assertion = store.assertion(job["turn"]) if job.get("turn") and hasattr(store, "assertion") else None
    direct = job.get("source") == "view"        # 1.36: a person's click. What comes back goes to that person, to no model
    cache = CACHE if spec["level"] == "read" else None
    seconds = cache.seconds(full) if cache is not None else 0
    key = cache.key(full, clean, claims) if seconds else None
    cached, result = cache.get(key) if key else (False, None)
    try:
        if not cached:
            result = BACKEND.call(claims, full, clean, store, **({"assertion": assertion} if assertion else {}))
            if key:                             # the raw answer: the guard checks it again on every hit
                cache.put(key, full, result, seconds)
    except Exception as e:
        store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.error", command=full,
                    level=spec["level"], error=_short_error(e), backend=BACKEND.kind)
        # the error text can quote the system's answer, and the worker reads it: the guard scans it like a result
        verdict = guard.GUARD.scan("" if direct else str(e), skill.local_only)
        if verdict.suspect:
            store.taint(job_id, {"command": full, "rules": verdict.rules, "evidence": verdict.explain()})
            store.audit(user=job["user"], job=job_id, skill=skill.name, kind="guard.suspect", command=full,
                        rules=verdict.rules, evidence=verdict.explain(), mode=guard.GUARD.mode)
            if guard.GUARD.mode == "block":
                raise GatewayError(f"{full} failed; the error text looks like manipulated content and is not shown") from None
        raise
    if spec["level"] != "draft" and not direct:  # the guard protects models; a view's rows reach none
        result, verdict = guard.GUARD.check(result, skill.local_only)
        if verdict.suspect:
            store.taint(job_id, {"command": full, "rules": verdict.rules, "evidence": verdict.explain()})
            store.audit(user=job["user"], job=job_id, skill=skill.name, kind="guard.suspect", command=full,
                        rules=verdict.rules, evidence=verdict.explain(), mode=guard.GUARD.mode)
            job = store.job(job_id)
    if spec["level"] == "draft":
        if not isinstance(result, dict) or "summary" not in result:
            raise GatewayError(f"draft command {full} must return {{'summary': ..., 'payload': ...}}")
        gname, _, cname = full.partition(".")
        shown = result["summary"]
        verdict = guard.GUARD.scan(str(shown), skill.local_only, rules_only=direct)  # the summary can quote the system (a mail's subject): the worker reads it
        if verdict.suspect:
            store.taint(job_id, {"command": full, "rules": verdict.rules, "evidence": verdict.explain()})
            store.audit(user=job["user"], job=job_id, skill=skill.name, kind="guard.suspect", command=full,
                        rules=verdict.rules, evidence=verdict.explain(), mode=guard.GUARD.mode)
            job = store.job(job_id)
            if guard.GUARD.mode == "block":     # the approver still sees it, with the warning
                shown = "(not shown: the summary of this draft looks like manipulated text)"
        warning = None
        if job.get("flags"):
            warning = ("Created by a job that read content which looks manipulated: "
                       + " | ".join(f"{f['command']}: {f.get('evidence') or ', '.join(f.get('rules') or [])}" for f in job["flags"][:3])
                       + ". Check the draft carefully before approving.")
        key = result.get("key")                 # what the draft is about, named by the gateway: "reply to mail 7"
        key = str(key)[:200] if isinstance(key, (str, int)) and not isinstance(key, bool) and str(key).strip() else None
        same = (store.open_draft_like(gname, cname, result.get("payload", {}), key=key)
                if hasattr(store, "open_draft_like") and not store.waited_on(job_id, job.get("turn")) else None)
        if same:                                # the same action already waits for a human: no second draft
            store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.draft_exists", command=full,
                        approval=same)
            other = (store.approval(same) or {}).get("user") != job["user"]
            return {"approval": same, "status": "already waiting for human approval (same draft as before, not created again)"
                    + ("; it was requested by someone else, so its outcome is not shown to you. Ask an approver if you "
                       "need to know whether it was carried out." if other else ""),
                    "summary": shown}
        aid = store.add_approval(job=job_id, user=job["user"], gateway=gname, command=cname,
                                 summary=result["summary"], payload=result.get("payload", {}), warning=warning, key=key)
        result = {"approval": aid, "status": "waiting for human approval", "summary": shown}
        notify("approval.created", approval_view(store.approval(aid)))
        rule = by_rule(store, aid, job, skill.name)
        if rule:
            result = {"approval": aid, "status": f"carried out without a person: the operator's rule {rule!r} approved it",
                      "summary": shown}
    if spec["level"] == "act":                  # something changed there: no stale figures from the cache
        forget(full.partition(".")[0])
    store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.call", command=full,
                args=clean, scope=job["scope"], level=spec["level"], backend=BACKEND.kind, **({"cached": True} if cached else {}))
    return result


def use_rules(rules) -> None:
    """The approval rules of this installation (approvalrules.Rules); runtime.Kora sets them at start."""
    global RULES
    RULES = rules


def by_rule(store, aid: int, job: dict, skill: str) -> str | None:
    """Let a rule of the operator approve a new draft. Returns the rule's name, or None: the draft waits for a person.
    The lock keeps max_per_day within this process; it is held while the draft is carried out."""
    if RULES is None or not RULES.rules:
        return None
    full = None
    with RULES.lock():
        a = store.approval(aid)
        full = f"{a['gateway']}.{a['command']}"
        rule, why = RULES.pick(store, a, job, skill)
        if rule is None:
            if why:
                store.audit(user=job["user"], job=job["id"], skill=skill, kind="approval.rule_skipped", approval=aid,
                            command=full, reason=why)
            return None
        try:
            decide(store, aid, rule.decider, "approve", via="rule")
        except GatewayError as e:              # not carried out: the draft is pending again and waits for a person
            store.audit(user=job["user"], job=job["id"], skill=skill, kind="approval.rule_failed", approval=aid,
                        command=full, rule=rule.name, error=_short_error(e))
            return None
    return rule.name


def _apply_error(e: Exception) -> GatewayError:
    """Turn what went wrong while carrying out a draft into a clear error. The draft is pending again."""
    from .connectors import NoSignIn
    if isinstance(e, NoSignIn) or "signs in as the person" in str(e):
        return SignInRequired("this action signs in to the target system as the approver, and there is no sign-in "
                              "token for you here (dev mode, API key or expired sign-in). Sign in through the identity "
                              "provider and approve again. The draft is still pending.")
    if isinstance(e, GatewayUnavailable):
        return GatewayUnavailable(f"{e}. The draft is still pending; approving it again is safe, because the gateway "
                                  "service carries out an approval only once.")
    if isinstance(e, GatewayError):
        return ApplyFailed(f"{e} The draft is still pending.")
    return ApplyFailed(f"carrying out the draft failed ({_short_error(e)}). The draft is still pending.")


def _short_error(e: Exception) -> str:
    """Error text for the audit: type and first line, without URL queries, which can carry tokens."""
    import re
    text = re.sub(r"\?[^\s'\"]*", "?…", str(e).splitlines()[0] if str(e) else "")
    return f"{type(e).__name__}: {text}"[:200]


def notify(event: str, data: dict) -> None:
    """Tell another application about approvals (KORA_WEBHOOK_URL). The body is signed with
    HMAC-SHA256 over the raw JSON (header X-KORA-Signature: sha256=<hex>, secret KORA_WEBHOOK_SECRET).
    Sent in the background; a failing receiver never blocks a worker."""
    url = os.environ.get("KORA_WEBHOOK_URL")
    if not url:
        return
    body = json.dumps({"event": event, "data": data, "ts": time.time()}, default=str).encode()
    headers = {"Content-Type": "application/json", "X-KORA-Event": event}
    secret = os.environ.get("KORA_WEBHOOK_SECRET")
    if secret:
        headers["X-KORA-Signature"] = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    threading.Thread(target=_post, args=(url, body, headers), daemon=True, name="webhook").start()


def _post(url: str, body: bytes, headers: dict) -> None:
    import httpx
    for attempt in range(3):
        try:
            if httpx.post(url, content=body, headers=headers, timeout=10).status_code < 500:
                return
        except httpx.HTTPError:
            pass
        time.sleep(2 ** attempt)


def approval_view(a: dict) -> dict:
    return {"id": a["id"], "status": a["status"], "summary": a["summary"], "action": f"{a['gateway']}.{a['command']}",
            "requested_by": a["user"], "job": a["job"], "created": a["created"], "decided_by": a.get("decided_by"),
            "decided": a.get("decided"), "note": a.get("note"), "warning": a.get("warning")}


NO_ANSWER = ("An earlier approval of this draft got no answer from the gateway service, so it may have been carried "
             "out. Approve again to find out: it is carried out once only, and an earlier success is reported.")
INTERRUPTED = ("An earlier approval of this draft was interrupted while it was being carried out. "
               "Check the target system before approving again.")


def decide(store, aid: int, decided_by: str, decision: str, note: str | None = None, *,
           self_approval: bool = False, via: str | None = None, assertion: str | None = None) -> dict:
    """The one place where a human decision on a draft is carried out. approve runs the gateway's
    apply function, reject only records the reason. Both are audited and announced by webhook."""
    if decision not in ("approve", "reject"):
        raise GatewayError("decision must be approve or reject")
    a = store.approval(aid)
    if not a or a["status"] != "pending":
        raise GatewayError(f"approval {aid} is not pending")
    # a note about an earlier try is no doubt about the content: only the guard's warning ends self-approval
    doubt = (a.get("warning") or "").replace(NO_ANSWER, "").replace(INTERRUPTED, "").strip()
    if decision == "approve" and a["user"] == decided_by and (not self_approval or doubt):
        raise GatewayError("four-eyes principle: a draft from your own request needs another approver"
                           + (" (always, when the draft carries a warning)" if self_approval else ""))
    remote = getattr(BACKEND, "kind", "") == "remote"
    draft = {"draft": fingerprint(a), "created": a["created"]} if remote else {}
    full = f"{a['gateway']}.{a['command']}"

    def recovered() -> dict:
        """An earlier approval reached the gateway service and its answer got lost: the action is done, so the draft
        is recorded as applied (pending, it would be refused on every further try and finally expire)."""
        result = {"status": "carried out on an earlier attempt; the answer of that attempt did not arrive"}
        forget(a["gateway"])
        store.x("UPDATE approvals SET status='applied', decided_by=?, decided=?, result=?, note=? WHERE id=?",
                (decided_by, time.time(), json.dumps(result), note, aid))
        store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.applied", approval=aid,
                    command=full, note=note, via=via, recovered=True)
        view = approval_view(store.approval(aid))
        notify("approval.decided", view)
        return {**view, "result": result}

    def pending_again(warning: str | None = None):
        store.x("UPDATE approvals SET status='pending', decided_by=NULL, decided=NULL WHERE id=? AND status='applying'", (aid,))
        if warning and warning not in (a.get("warning") or ""):
            store.x("UPDATE approvals SET warning=? WHERE id=?", (f"{a['warning']} {warning}" if a.get("warning") else warning, aid))

    if decision == "reject":
        if remote:
            # "rejected: nothing was changed" must be true. If an approval was tried before, ask the service first.
            tried = any(n in (a.get("warning") or "") for n in (NO_ANSWER, INTERRUPTED))
            try:
                state = BACKEND.applied(aid, draft["draft"], a["created"])
            except GatewayUnavailable as e:
                if tried:
                    raise GatewayUnavailable(f"{e}. An earlier approval of this draft may have been carried out, and "
                                             "the gateway service cannot be asked right now, so the rejection was "
                                             "not recorded. Try again when the service answers.") from e
                state = None
            if state == "done":
                if not store.changed("UPDATE approvals SET status='applying', decided_by=?, decided=? WHERE id=? AND status='pending'",
                                     (decided_by, time.time(), aid)):
                    raise GatewayError(f"approval {aid} is not pending")
                recovered()
                raise AlreadyApplied("this draft was carried out on an earlier approval whose answer did not arrive, "
                                     "so it cannot be rejected. It is now recorded as applied.")
            if state == "running":
                raise ApplyRunning("an earlier approval of this draft is being carried out right now. Wait until it "
                                   "has ended, then decide again.")
        if not store.changed("UPDATE approvals SET status='rejected', decided_by=?, decided=?, note=? WHERE id=? AND status='pending'",
                             (decided_by, time.time(), note, aid)):
            raise GatewayError(f"approval {aid} is not pending")
        store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.rejected", approval=aid, note=note, via=via)
        result = None
    else:
        # claim the draft first: of two approvers clicking at once (or a retried request) only one gets here
        if not store.changed("UPDATE approvals SET status='applying', decided_by=?, decided=? WHERE id=? AND status='pending'",
                             (decided_by, time.time(), aid)):
            raise GatewayError(f"approval {aid} is not pending")
        forget(a["gateway"])                    # from here on the system may change: reads ask it again
        try:
            result = BACKEND.apply(full, {**a["payload"], "approved_by": decided_by}, aid, decided_by,
                                   **({"assertion": assertion} if assertion else {}), **draft)
        except AlreadyApplied:
            return recovered()
        except ApplyRunning:
            pending_again()
            raise ApplyRunning("an earlier approval of this draft is still being carried out by the gateway service. "
                               "Nothing was started a second time. Wait until it has ended, then decide again: the "
                               "draft is then either applied or pending.") from None
        except ApplyInterrupted:
            pending_again(INTERRUPTED)
            store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.interrupted", approval=aid, command=full, via=via)
            raise ApplyInterrupted("the gateway service stopped while it carried this draft out on an earlier approval; "
                                   "it is not known how far it got. Check the target system. Approve again only if "
                                   "nothing happened there; otherwise reject the draft with a note.") from None
        except Exception as e:
            # sent, but no answer: the draft says so to the next person who looks at it
            forget(a["gateway"])
            pending_again(NO_ANSWER if isinstance(e, GatewayUnavailable) and "not known" in str(e) else None)
            store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.failed", approval=aid,
                        command=full, error=_short_error(e), via=via)
            raise _apply_error(e) from e
        forget(a["gateway"])                    # a read that ran while it was carried out may hold the old state
        store.x("UPDATE approvals SET status='applied', decided_by=?, decided=?, result=?, note=? WHERE id=?",
                (decided_by, time.time(), json.dumps(result, default=str), note, aid))
        store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.applied", approval=aid,
                    command=f"{a['gateway']}.{a['command']}", note=note, via=via)
    view = approval_view(store.approval(aid))
    notify("approval.decided", view)
    return {**view, "result": result}


def apply_approval(store, aid: int, decided_by: str) -> Any:
    """Kept for callers of 1.1: approve without a note."""
    return decide(store, aid, decided_by, "approve", self_approval=True)["result"]
