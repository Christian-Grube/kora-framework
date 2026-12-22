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


@dataclass
class Command:
    name: str
    level: str
    fn: Callable
    description: str
    params: dict
    apply: Callable | None = None       # for draft commands: runs after approval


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
    def __init__(self, name: str, description: str = ""):
        self.name, self.description = name, description
        self.commands: dict[str, Command] = {}
        REGISTRY[name] = self

    def command(self, name: str, level: str = "read", description: str = "", params: dict | None = None):
        if level not in ("read", "draft", "act"):
            raise ValueError(level)
        def deco(fn):
            self.commands[name] = Command(name, level, fn, description or (fn.__doc__ or "").strip(), params or {})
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
        else:
            target = None
        out[g.name] = {"kind": kind, "description": g.description, "target": target,
                       "secrets": {n: bool(os.environ.get(n)) for n in sorted(_secret_names(spec))},
                       "commands": sorted(g.commands)}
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
                raise AlreadyApplied(f"gateway service: {detail}")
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

    # The person's sign-in token travels next to the ticket, not inside it: the ticket carries only its hash,
    # so the gateway service can tell it belongs to this ticket, and the token never sits in a signed blob.
    def call(self, claims: dict, full: str, args: dict, store=None, assertion: str | None = None) -> Any:
        from .ticket import sign
        extra = {"assertion_sha256": assertion_hash(assertion)} if assertion else {}
        t = sign({**claims, **extra, "kind": "job"}, self.secret, self.ttl)
        body = {"ticket": t, "command": full, "args": args, **({"assertion": assertion} if assertion else {})}
        return self._post("/v1/call", body)["result"]

    def apply(self, full: str, payload: dict, approval: int, by: str, assertion: str | None = None) -> Any:
        from .ticket import sign
        extra = {"assertion_sha256": assertion_hash(assertion)} if assertion else {}
        t = sign({"kind": "apply", "command": full, "payload": payload, "approval": approval, "by": by, **extra},
                 self.secret, 60)
        return self._post("/v1/apply", {"ticket": t, **({"assertion": assertion} if assertion else {})})["result"]


def assertion_hash(assertion: str) -> str:
    return hashlib.sha256(assertion.encode()).hexdigest()


BACKEND: LocalBackend | RemoteBackend = LocalBackend()


def use(backend) -> None:
    global BACKEND
    BACKEND = backend


def command_spec(full: str) -> dict:
    spec = BACKEND.catalog().get(full)
    if spec is None:
        raise KeyError(f"unknown gateway command {full}")
    return spec


def tool_spec(full: str) -> dict:
    c = command_spec(full)
    props, req = {}, []
    for k, v in (c.get("params") or {}).items():
        spec = dict(v) if isinstance(v, dict) else {"type": v}
        if spec.pop("required", False):
            req.append(k)
        props[k] = spec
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
    clean = {k: v for k, v in (args or {}).items() if k in set(spec.get("accepts") or [])}
    claims = {"job": job_id, "user": job["user"], "roles": job["roles"], "scope": job["scope"], "skill": skill.name,
              "commands": skill.gateway_commands + ([skill.precheck] if skill.precheck else []),
              "levels": [lv for lv in LEVELS if skill.allows(lv)]}
    assertion = store.assertion(job["turn"]) if job.get("turn") and hasattr(store, "assertion") else None
    try:
        result = BACKEND.call(claims, full, clean, store, **({"assertion": assertion} if assertion else {}))
    except Exception as e:
        store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.error", command=full,
                    level=spec["level"], error=_short_error(e), backend=BACKEND.kind)
        # the error text can quote the system's answer, and the worker reads it: the guard scans it like a result
        verdict = guard.GUARD.scan(str(e))
        if verdict.suspect:
            store.taint(job_id, {"command": full, "rules": verdict.rules, "evidence": verdict.explain()})
            store.audit(user=job["user"], job=job_id, skill=skill.name, kind="guard.suspect", command=full,
                        rules=verdict.rules, evidence=verdict.explain(), mode=guard.GUARD.mode)
            if guard.GUARD.mode == "block":
                raise GatewayError(f"{full} failed; the error text looks like manipulated content and is not shown") from None
        raise
    if spec["level"] != "draft":
        result, verdict = guard.GUARD.check(result)
        if verdict.suspect:
            store.taint(job_id, {"command": full, "rules": verdict.rules, "evidence": verdict.explain()})
            store.audit(user=job["user"], job=job_id, skill=skill.name, kind="guard.suspect", command=full,
                        rules=verdict.rules, evidence=verdict.explain(), mode=guard.GUARD.mode)
            job = store.job(job_id)
    if spec["level"] == "draft":
        if not isinstance(result, dict) or "summary" not in result:
            raise GatewayError(f"draft command {full} must return {{'summary': ..., 'payload': ...}}")
        gname, _, cname = full.partition(".")
        warning = None
        if job.get("flags"):
            warning = ("Created by a job that read content which looks manipulated: "
                       + " | ".join(f"{f['command']}: {f.get('evidence') or ', '.join(f.get('rules') or [])}" for f in job["flags"][:3])
                       + ". Check the draft carefully before approving.")
        same = (store.open_draft_like(gname, cname, result.get("payload", {}))
                if hasattr(store, "open_draft_like") and not store.waited_on(job_id, job.get("turn")) else None)
        if same:                                # the same action already waits for a human: no second draft
            store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.draft_exists", command=full,
                        approval=same)
            other = (store.approval(same) or {}).get("user") != job["user"]
            return {"approval": same, "status": "already waiting for human approval (same draft as before, not created again)"
                    + ("; it was requested by someone else, so its outcome is not shown to you. Ask an approver if you "
                       "need to know whether it was carried out." if other else ""),
                    "summary": result["summary"]}
        aid = store.add_approval(job=job_id, user=job["user"], gateway=gname, command=cname,
                                 summary=result["summary"], payload=result.get("payload", {}), warning=warning)
        result = {"approval": aid, "status": "waiting for human approval", "summary": result["summary"]}
        notify("approval.created", approval_view(store.approval(aid)))
    store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.call", command=full,
                args=clean, scope=job["scope"], level=spec["level"], backend=BACKEND.kind)
    return result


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


def decide(store, aid: int, decided_by: str, decision: str, note: str | None = None, *,
           self_approval: bool = False, via: str | None = None, assertion: str | None = None) -> dict:
    """The one place where a human decision on a draft is carried out. approve runs the gateway's
    apply function, reject only records the reason. Both are audited and announced by webhook."""
    if decision not in ("approve", "reject"):
        raise GatewayError("decision must be approve or reject")
    a = store.approval(aid)
    if not a or a["status"] != "pending":
        raise GatewayError(f"approval {aid} is not pending")
    if decision == "approve" and a["user"] == decided_by and (not self_approval or a.get("warning")):
        raise GatewayError("four-eyes principle: a draft from your own request needs another approver"
                           + (" (always, when the draft carries a warning)" if self_approval else ""))
    if decision == "reject":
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
        try:
            result = BACKEND.apply(f"{a['gateway']}.{a['command']}", {**a["payload"], "approved_by": decided_by}, aid, decided_by,
                                   **({"assertion": assertion} if assertion else {}))
        except AlreadyApplied:
            # an earlier approval reached the gateway service and its answer got lost: the action is done, so the
            # draft must not stay pending (it would be refused on every further try and finally expire)
            result = {"status": "carried out on an earlier attempt; the answer of that attempt did not arrive"}
            store.x("UPDATE approvals SET status='applied', decided_by=?, decided=?, result=?, note=? WHERE id=?",
                    (decided_by, time.time(), json.dumps(result), note, aid))
            store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.applied", approval=aid,
                        command=f"{a['gateway']}.{a['command']}", note=note, via=via, recovered=True)
            view = approval_view(store.approval(aid))
            notify("approval.decided", view)
            return {**view, "result": result}
        except Exception as e:
            store.x("UPDATE approvals SET status='pending', decided_by=NULL, decided=NULL WHERE id=? AND status='applying'", (aid,))
            store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.failed", approval=aid,
                        command=f"{a['gateway']}.{a['command']}", error=_short_error(e), via=via)
            raise _apply_error(e) from e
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
