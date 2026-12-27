"""A2A (Agent2Agent protocol, JSON-RPC binding) in both directions.

Outbound: another company's or vendor's agent as a gateway. KORA sends it a message and waits for the
task to end. Its answer is untrusted text and goes through the guard like any tool result.

    # gateways/travel.yaml
    gateway: travel
    type: a2a
    description: The travel agency's booking agent
    agent_card_url: https://agents.example.com/travel/.well-known/agent-card.json   # or agent_card_url_env
    auth: { type: oauth2, token_url: https://login.example.com/token, client_id_env: TRAVEL_ID, client_secret_env: TRAVEL_SECRET }
    allowed_hosts: [api.example.com]      # only if the card's endpoint is on another host than the card itself
    forward_user: true                    # send the requester (and on approval the approver) as message metadata
    timeout: 120                          # how long to wait for the remote task
    commands:
      ask:
        level: read                       # the remote agent may only answer questions
        description: Ask about trains, flights and hotels
      book:
        level: draft                      # the message is sent only after a human approves it
        description: Ask the agent to book a trip
        summary: "Booking request: {text}"

Every command takes `text` (the message) and optionally `context_id` (continue an earlier exchange).

Inbound: KORA as an A2A server. The agent card is at /.well-known/agent-card.json, the JSON-RPC
endpoint at /a2a (see server.py). Callers authenticate like every other front end; remote agents
can ask, never approve.
"""
from __future__ import annotations
import logging, os, time, uuid
from pathlib import Path
from typing import Any
import httpx

from .gateway import Gateway

log = logging.getLogger("kora.a2a")
TERMINAL = {"completed", "failed", "canceled", "rejected", "input-required", "auth-required", "unknown"}
MAX_TEXT = 20_000


class A2AError(RuntimeError):
    pass


def text_of(parts: list | None) -> str:
    out = []
    if not isinstance(parts, list):                 # malformed message: no text, the caller gets a clear error
        return ""
    for p in parts:
        if not isinstance(p, dict):
            continue
        if p.get("kind", "text") == "text" and isinstance(p.get("text"), str):
            out.append(p["text"])
        elif p.get("kind") == "data" or "data" in p:
            import json
            out.append(json.dumps(p.get("data"), ensure_ascii=False))
    return "\n".join(out)


def task_text(task: dict) -> str:
    """What the remote agent said: its artifacts, else the last status message."""
    if task.get("kind") == "message" or "parts" in task:
        return text_of(task.get("parts"))
    parts = [text_of(a.get("parts")) for a in task.get("artifacts") or []]
    msg = (task.get("status") or {}).get("message") or {}
    return "\n".join(p for p in parts if p) or text_of(msg.get("parts"))


class A2AClient:
    def __init__(self, spec: dict, client: httpx.Client | None = None):
        from .connectors import RestConnector                  # reuse its auth (bearer, api_key, oauth2, basic)
        self.spec = spec
        self.auth = RestConnector({**spec, "forward_user": None}, client)
        self.client = client or httpx.Client(timeout=30)
        self.own_client = client is None
        self.timeout = float(spec.get("timeout", 120))
        self.poll = float(spec.get("poll_seconds", 1.0))
        self._endpoint: str | None = spec.get("url")

    def _h(self, to: str) -> tuple[dict, Any]:
        self.auth.guard(to)
        h, auth = self.auth._headers(None, to=to)
        h["Content-Type"] = "application/json"
        return h, auth

    @property
    def endpoint(self) -> str:
        if not self._endpoint:
            card_url = self.spec.get("agent_card_url") or os.environ.get(self.spec.get("agent_card_url_env") or "")
            if not card_url:
                raise KeyError(f"{self.spec['gateway']}: agent_card_url not configured")
            h, auth = self._h(card_url)
            r = self.client.get(card_url, headers=h, auth=auth)
            if r.status_code >= 400:
                raise A2AError(f"{self.spec['gateway']}: agent card answered {r.status_code}")
            card = r.json()
            if not card.get("url"):
                raise A2AError(f"{self.spec['gateway']}: agent card has no url")
            # the card decides where messages and KORA's credentials for this agent go: only to the host the card
            # itself came from, unless kora's own configuration names the other host (allowed_hosts)
            from urllib.parse import urlsplit
            there, here = urlsplit(str(card["url"])), urlsplit(card_url)
            allowed = {here.netloc.lower(), *(str(h).lower() for h in self.spec.get("allowed_hosts") or [])}
            if there.scheme not in ("https", "http") or there.netloc.lower() not in allowed or \
                    (here.scheme == "https" and there.scheme != "https"):
                raise A2AError(f"{self.spec['gateway']}: the agent card points to {there.scheme}://{there.netloc}, not to "
                               f"the host it came from ({here.netloc}). Name that host under allowed_hosts if it is right.")
            self._endpoint = card["url"]
        return self._endpoint

    def rpc(self, method: str, params: dict) -> dict:
        to = self.endpoint
        h, auth = self._h(to)
        r = self.client.post(to, json={"jsonrpc": "2.0", "id": uuid.uuid4().hex, "method": method,
                                                  "params": params}, headers=h, auth=auth)
        if r.status_code >= 400:
            raise A2AError(f"{self.spec['gateway']}: {method} answered {r.status_code}: {r.text[:200]}")
        m = r.json()
        if "error" in m:
            raise A2AError(f"{self.spec['gateway']}: {method}: {m['error'].get('message')}")
        return m["result"]

    def send(self, text: str, context_id: str | None, metadata: dict | None) -> dict:
        msg = {"kind": "message", "role": "user", "messageId": uuid.uuid4().hex, "parts": [{"kind": "text", "text": text}]}
        if context_id:
            msg["contextId"] = context_id
        if metadata:
            msg["metadata"] = metadata
        res = self.rpc("message/send", {"message": msg, "configuration": {"blocking": True}})
        end = time.time() + self.timeout
        while res.get("kind") != "message" and (res.get("status") or {}).get("state") not in TERMINAL:
            if time.time() >= end:
                return {"state": "timeout", "task_id": res.get("id"), "context_id": res.get("contextId"),
                        "text": f"The remote agent has not finished within {self.timeout:.0f} s."}
            time.sleep(self.poll)
            res = self.rpc("tasks/get", {"id": res["id"]})
        state = "completed" if res.get("kind") == "message" else res["status"]["state"]
        return {"state": state, "task_id": res.get("id") if res.get("kind") != "message" else None,
                "context_id": res.get("contextId"), "text": task_text(res)[:MAX_TEXT]}


def load_a2a(spec: dict, path: Path, client: httpx.Client | None = None) -> Gateway:
    from .connectors import render, _MISSING
    from . import schema
    commands = schema.items(f"{path.name}: commands", spec.get("commands"), "commands")
    if not commands:
        raise ValueError(f"{path.name}: an A2A gateway needs commands")
    a2a = A2AClient(spec, client)
    gw = Gateway(spec["gateway"], spec.get("description", ""))
    gw.a2a = a2a
    params = {"text": {"type": "string", "required": True, "description": "The message for the remote agent"},
              "context_id": {"type": "string", "description": "Continue an earlier exchange (context_id of its answer)"}}

    def meta(user, approver=None):
        if not spec.get("forward_user"):
            return None
        return {"kora/user": user, **({"kora/approved_by": approver} if approver else {})}

    def register(name: str, c: dict):
        level = c.get("level", "read")
        if level not in ("read", "draft", "act"):
            raise ValueError(f"{spec['gateway']}.{name}: unknown level {level}")

        def fn(ctx, text: str = "", context_id: str | None = None):
            if not text.strip():
                raise ValueError("missing parameter: text")
            text = text[:MAX_TEXT]
            if level == "draft":
                s = render(c.get("summary") or f"Message to {spec['gateway']}: {{text}}", {"text": text, "user": ctx.user})
                return {"summary": (s if s is not _MISSING else text)[:500],
                        "payload": {"text": text, "context_id": context_id, "user": ctx.user}}
            return a2a.send(text, context_id, meta(ctx.user))

        fn.accepts = list(params)
        fn.__name__ = name.replace(".", "_")
        gw.command(name, level=level, description=c.get("description", name), params=params)(fn)
        if level == "draft":
            gw.on_approve(name)(lambda p: a2a.send(p["text"], p.get("context_id"), meta(p.get("user"), p.get("approved_by"))))

    for name, c in commands.items():
        where = f"{path.name}: command {name}"
        c = schema.known(where, c, schema.A2A_COMMAND)
        schema.level(where, c, explicit=True)         # a message to another agent: no default level
        register(name, c)
    return gw


# ---------------------------------------------------------------- inbound: KORA as A2A server

STATE = {"answered": "completed", "failed": "failed"}           # everything else is still working


def agent_card(kora, base_url: str, version: str) -> dict:
    """Public description of KORA for other agents: names and descriptions of the skills, how to sign in.
    No permission profiles, gateways, models or roles."""
    acc = kora.cfg.auth or {}
    schemes, security = {}, []
    if acc.get("mode") == "oidc" and acc.get("issuer"):
        schemes["oidc"] = {"type": "openIdConnect",
                           "openIdConnectUrl": acc["issuer"].rstrip("/") + "/.well-known/openid-configuration"}
        security.append({"oidc": []})
    if getattr(kora.cfg, "api_keys", None):
        schemes["apiKey"] = {"type": "apiKey", "in": "header", "name": "X-API-Key"}
        security.append({"apiKey": []})
    skills = [{"id": s.name, "name": s.name, "description": s.description,
               "tags": [str(k) for k in (s.keywords or [])][:10]}
              for _, s in sorted(kora.skills.items())
              if not getattr(s, "companies", None) and not getattr(s, "local_only", False)]   # 1.34, 1.35
    inst = getattr(kora.cfg, "installation", "")
    return {"protocolVersion": "0.3.0", "name": f"KORA {inst}" if inst else "KORA", "version": version,
            "description": (f"KORA for {kora.cfg.company}. Ask questions or hand over tasks in plain language. "
                            "Requests run under the caller's roles; anything with outside effect is only drafted "
                            "and waits for a person's approval inside KORA."),
            "url": base_url.rstrip("/") + "/a2a", "preferredTransport": "JSONRPC",
            "capabilities": {"streaming": False, "pushNotifications": False, "stateTransitionHistory": False},
            "defaultInputModes": ["text/plain"], "defaultOutputModes": ["text/plain"],
            "securitySchemes": schemes, "security": security, "skills": skills}


LOCAL_WITHHELD = ("This answer draws on data that stays on local models, and another agent is no place for it. "
                  "A person can read it in KORA.")


def task_view(turn: dict, pending: list[str], local: bool = False) -> dict:
    """local (1.35): the answer holds data of a local_only skill; an agent may run on any model, so it gets a note."""
    state = STATE.get(turn["status"], "working")
    task = {"kind": "task", "id": str(turn["id"]), "contextId": str(turn["conversation"]),
            "status": {"state": state, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(turn.get("finished") or time.time()))}}
    if state in ("completed", "failed"):
        text = LOCAL_WITHHELD if local else (turn.get("answer") or "")
        if pending:
            text += ("\n\nWaiting for approval by a person in KORA (agents cannot approve): " + "; ".join(pending))
        task["artifacts"] = [{"artifactId": f"answer-{turn['id']}", "name": "answer", "parts": [{"kind": "text", "text": text}]}]
        task["status"]["message"] = {"kind": "message", "role": "agent", "messageId": f"status-{turn['id']}",
                                     "parts": [{"kind": "text", "text": text}]}
    if pending:
        task["metadata"] = {"kora/pendingApprovals": pending}
    return task
