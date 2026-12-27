"""KORA as an MCP server (stdio). Any MCP client (Claude Code, Claude Desktop, IDEs) can hand work to KORA.

The MCP server forwards to the KORA API with the caller's identity:
  KORA_URL    e.g. http://localhost:8080
  KORA_TOKEN  a bearer token (OIDC mode), or
  KORA_USER   a dev user name (dev mode)
"""
from __future__ import annotations
import json, os, sys
import httpx
from . import __version__

TOOLS = [
    {"name": "ask", "description": "Hand a business question or task to KORA. The orchestrator splits it into jobs that run in parallel and returns one answer.",
     "inputSchema": {"type": "object", "properties": {
         "text": {"type": "string", "description": "The request, in full sentences."},
         "context": {"type": "string", "description": "Facts from the current conversation the orchestrator does not know."},
         "conversation": {"type": "integer", "description": "Continue an existing conversation."},
         "wait": {"type": "boolean", "description": "Wait up to 4 minutes for the answer (default true)."}},
         "required": ["text"]}},
    {"name": "answer", "description": "Fetch the answer of an earlier turn.",
     "inputSchema": {"type": "object", "properties": {"turn": {"type": "integer"}}, "required": ["turn"]}},
    {"name": "status", "description": "What KORA is doing right now: queue, running workers, pending approvals.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "approvals", "description": "Drafts that wait for a human decision (quotes, mails, orders). Approvers see all, others their own.",
     "inputSchema": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["pending", "applied", "rejected", "expired", "all"], "description": "Default pending."}}}},
    {"name": "decide", "description": "Approve or reject one draft. Only after the person has clearly said so; approving applies it in the target system.",
     "inputSchema": {"type": "object", "properties": {
         "id": {"type": "integer"}, "decision": {"type": "string", "enum": ["approve", "reject"]},
         "note": {"type": "string", "description": "Comment, or the reason for a rejection."}},
         "required": ["id", "decision"]}},
    {"name": "schedule", "description": "Admin: scheduler entries with next and last run. With action pause, resume or run for one entry.",
     "inputSchema": {"type": "object", "properties": {
         "entry": {"type": "integer"}, "action": {"type": "string", "enum": ["list", "pause", "resume", "run"]}}}},
]


def _client() -> httpx.Client:
    h = {}
    if os.environ.get("KORA_TOKEN"):
        h["Authorization"] = "Bearer " + os.environ["KORA_TOKEN"]
    if os.environ.get("KORA_USER"):
        h["X-KORA-User"] = os.environ["KORA_USER"]
    return httpx.Client(base_url=os.environ.get("KORA_URL", "http://localhost:8080"), headers=h, timeout=300)


class Refused(Exception):
    """KORA said no (403, 404, 409 ...): reported to the MCP client as a tool error (isError)."""


def _detail(r) -> str:
    try:
        d = r.json().get("detail")
    except ValueError:
        d = None
    return f"{r.status_code}: {d or r.text[:300]}"


def call(name: str, args: dict) -> str:
    with _client() as c:
        if name == "ask":
            text = args["text"]
            ctx = [{"role": "user", "text": str(args["context"])[:20000]}] if args.get("context") else None
            r = c.post("/api/ask", json={"text": text, "conversation": args.get("conversation"), "context": ctx,
                                         "wait": 240 if args.get("wait", True) else 0})
        elif name == "answer":
            r = c.get(f"/api/turns/{int(args['turn'])}")
        elif name == "status":
            r = c.get("/api/status")
            if r.status_code >= 400:
                raise Refused(_detail(r))
            s = r.json()
            return json.dumps({k: s.get(k) for k in ("load", "queue", "running", "approvals", "today")}, indent=1, default=str)
        elif name == "approvals":
            r = c.get("/v1/approvals", params={"status": args.get("status", "pending")})
            if r.status_code >= 400:
                raise Refused(_detail(r))
            rows = r.json()
            return "\n".join(f"#{a['id']} [{a['status']}] {a['action']} for {a['requested_by']}: {a['summary']}" for a in rows) or "nothing waiting"
        elif name == "decide":
            if args.get("decision") not in ("approve", "reject"):      # it becomes part of the address: nothing else
                raise Refused("decision must be approve or reject")
            r = c.post(f"/v1/approvals/{int(args['id'])}/{args['decision']}", json={"note": args.get("note")})
            if r.status_code >= 400:
                raise Refused(_detail(r))
            return json.dumps(r.json(), indent=1, default=str)
        elif name == "schedule":
            act = args.get("action", "list")
            if act == "list":
                r = c.get("/v1/admin/schedule")
            else:
                if act not in ("pause", "resume", "run"):
                    raise Refused("action must be list, pause, resume or run")
                r = c.post(f"/v1/admin/schedule/{int(args['entry'])}/{act}")
            if r.status_code >= 400:
                raise Refused(_detail(r))
            return json.dumps(r.json(), indent=1, default=str)
        else:
            raise ValueError(name)
        if r.status_code >= 400:
            raise Refused(_detail(r))
        d = r.json()
        if d.get("status") == "answered" and d.get("local_only"):
            # 1.35: an MCP client is a model, often in the cloud; the answer of a local skill stays in KORA
            return ("This answer draws on data that stays on local models, so it is not passed to this client. "
                    f"Read it in the KORA dashboard (conversation {d['conversation']}, turn {d['turn']}).")
        if d.get("status") == "answered":
            return d["answer"] + f"\n\n(conversation {d['conversation']}, turn {d['turn']})"
        return f"Still working (status {d['status']}). Fetch later with answer(turn={d['turn']})."


def main():
    out = sys.stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        try:                                  # a line that is no JSON-RPC message must not end the server
            msg = json.loads(line)
        except (ValueError, RecursionError):
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}) + "\n"); out.flush()
            continue
        if not isinstance(msg, dict):
            out.write(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}) + "\n"); out.flush()
            continue
        mid, method = msg.get("id"), msg.get("method")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
        if "id" not in msg:
            continue                          # a notification is never answered, whatever its method
        if method == "ping":
            res = {}
        elif method == "initialize":
            res = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "kora", "version": __version__}}
        elif method == "tools/list":
            res = {"tools": TOOLS}
        elif method == "tools/call":
            p = params
            try:
                if not isinstance(p.get("name"), str):
                    raise ValueError("tools/call needs the name of a tool")
                res = {"content": [{"type": "text", "text": call(p["name"], p.get("arguments") or {})}]}
            except Refused as e:
                res = {"content": [{"type": "text", "text": f"KORA refused: {e}"}], "isError": True}
            except Exception as e:
                res = {"content": [{"type": "text", "text": f"KORA error: {e}"}], "isError": True}
        else:
            out.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}) + "\n"); out.flush()
            continue
        out.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n"); out.flush()


if __name__ == "__main__":
    main()
