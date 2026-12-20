"""Gateways: the only way a worker reaches a business system.

A gateway is a Python module in the project's gateways/ folder. It registers a fixed list of commands.
Each command has a level (read, draft, act). The worker passes only the command name, arguments and
its job number. The gateway loads the identity from the job in the store, checks the skill's permission
profile, applies the data scope, writes the audit record and calls the system with credentials the
worker never sees. Draft commands do not change anything: they create an approval; the change is
applied only after a human approves.
"""
from __future__ import annotations
import hashlib, hmac, importlib.util, inspect, json, os, sys, threading, time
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


def tool_spec(full: str) -> dict:
    gw, cmd = find(full)
    props, req = {}, []
    for k, v in cmd.params.items():
        spec = dict(v) if isinstance(v, dict) else {"type": v}
        if spec.pop("required", False):
            req.append(k)
        props[k] = spec
    return {"name": tool_name(full), "description": f"[{cmd.level}] {cmd.description}",
            "input_schema": {"type": "object", "properties": props, "required": req}}


class GatewayError(Exception):
    pass


def invoke(store, skills: dict, job_id: int, full: str, args: dict | None = None) -> Any:
    """Called on behalf of a worker. The worker supplies nothing but job number, command and arguments."""
    job = store.job(job_id)
    if not job or job["status"] != "running":
        raise GatewayError(f"job {job_id} is not running")
    skill = skills[job["skill"]]
    if full not in skill.gateway_commands and full != skill.precheck:
        store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.denied", command=full)
        raise GatewayError(f"skill {skill.name} may not call {full}")
    gw, cmd = find(full)
    if not skill.allows(cmd.level):
        store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.denied", command=full, level=cmd.level)
        raise GatewayError(f"profile {skill.permission} does not allow {cmd.level} command {full}")
    ctx = Context(job=job_id, user=job["user"], roles=job["roles"], scope=job["scope"], skill=skill.name, store=store)
    args = args or {}
    accepted = set(inspect.signature(cmd.fn).parameters) - {"ctx"}
    clean = {k: v for k, v in args.items() if k in accepted}
    result = cmd.fn(ctx, **clean)
    if cmd.level == "draft":
        if not isinstance(result, dict) or "summary" not in result:
            raise GatewayError(f"draft command {full} must return {{'summary': ..., 'payload': ...}}")
        aid = store.add_approval(job=job_id, user=job["user"], gateway=gw.name, command=cmd.name,
                                 summary=result["summary"], payload=result.get("payload", {}))
        result = {"approval": aid, "status": "waiting for human approval", "summary": result["summary"]}
        notify("approval.created", approval_view(store.approval(aid)))
    store.audit(user=job["user"], job=job_id, skill=skill.name, kind="gateway.call", command=full,
                args=clean, scope=job["scope"], level=cmd.level)
    return result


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
            "decided": a.get("decided"), "note": a.get("note")}


def decide(store, aid: int, decided_by: str, decision: str, note: str | None = None, *,
           self_approval: bool = False, via: str | None = None) -> dict:
    """The one place where a human decision on a draft is carried out. approve runs the gateway's
    apply function, reject only records the reason. Both are audited and announced by webhook."""
    if decision not in ("approve", "reject"):
        raise GatewayError("decision must be approve or reject")
    a = store.approval(aid)
    if not a or a["status"] != "pending":
        raise GatewayError(f"approval {aid} is not pending")
    if decision == "approve" and a["user"] == decided_by and not self_approval:
        raise GatewayError("four-eyes principle: a draft from your own request needs another approver")
    if decision == "reject":
        store.x("UPDATE approvals SET status='rejected', decided_by=?, decided=?, note=? WHERE id=? AND status='pending'",
                (decided_by, time.time(), note, aid))
        store.audit(user=decided_by, job=a["job"], skill=None, kind="approval.rejected", approval=aid, note=note, via=via)
        result = None
    else:
        gw, cmd = find(f"{a['gateway']}.{a['command']}")
        result = cmd.apply(a["payload"]) if cmd.apply else {"note": "approved, nothing to apply"}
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
