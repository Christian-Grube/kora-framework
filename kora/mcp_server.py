"""KORA as an MCP server (stdio). Any MCP client (Claude Code, Claude Desktop, IDEs) can hand work to KORA.

The MCP server forwards to the KORA API with the caller's identity:
  KORA_URL    e.g. http://localhost:8080
  KORA_TOKEN  a bearer token (OIDC mode), or
  KORA_USER   a dev user name (dev mode)
"""
from __future__ import annotations
import json, os, sys
import httpx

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
]


def _client() -> httpx.Client:
    h = {}
    if os.environ.get("KORA_TOKEN"):
        h["Authorization"] = "Bearer " + os.environ["KORA_TOKEN"]
    if os.environ.get("KORA_USER"):
        h["X-KORA-User"] = os.environ["KORA_USER"]
    return httpx.Client(base_url=os.environ.get("KORA_URL", "http://localhost:8080"), headers=h, timeout=300)


def call(name: str, args: dict) -> str:
    with _client() as c:
        if name == "ask":
            text = args["text"] + (f"\n\nContext: {args['context']}" if args.get("context") else "")
            r = c.post("/api/ask", json={"text": text, "conversation": args.get("conversation"),
                                         "wait": 240 if args.get("wait", True) else 0})
        elif name == "answer":
            r = c.get(f"/api/turns/{int(args['turn'])}")
        elif name == "status":
            s = c.get("/api/status").json()
            return json.dumps({k: s[k] for k in ("queue", "running", "approvals", "today")}, indent=1, default=str)
        else:
            raise ValueError(name)
        r.raise_for_status()
        d = r.json()
        if d.get("status") == "answered":
            return d["answer"] + f"\n\n(conversation {d['conversation']}, turn {d['turn']})"
        return f"Still working (status {d['status']}). Fetch later with answer(turn={d['turn']})."


def main():
    out = sys.stdout
    for line in sys.stdin:
        if not line.strip():
            continue
        msg = json.loads(line)
        mid, method = msg.get("id"), msg.get("method")
        if method == "initialize":
            res = {"protocolVersion": msg["params"].get("protocolVersion", "2025-06-18"),
                   "capabilities": {"tools": {}}, "serverInfo": {"name": "kora", "version": "1.0.0"}}
        elif method == "tools/list":
            res = {"tools": TOOLS}
        elif method == "tools/call":
            p = msg["params"]
            try:
                res = {"content": [{"type": "text", "text": call(p["name"], p.get("arguments") or {})}]}
            except Exception as e:
                res = {"content": [{"type": "text", "text": f"KORA error: {e}"}], "isError": True}
        elif mid is None:
            continue                          # notifications
        else:
            out.write(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found"}}) + "\n"); out.flush()
            continue
        out.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n"); out.flush()


if __name__ == "__main__":
    main()
