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
    # 1.41: setting KORA up from an MCP client. Everything here proposes; people release in the dashboard.
    {"name": "setup_options", "description": "What a skill can be made of in this installation: the model names, the commands of the docked systems with their level (read, draft, act), the knowledge texts and the roles. Read this before you write a skill. Needs skill_library: edit.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "skills", "description": "The skills of the library. Without a name: the list. With a name: that skill with its text, commands and state.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}}}},
    {"name": "skill_check", "description": "Check the text of a skill (a SKILL.md: front matter with name, description, model, permission, gateways; then the instruction) without proposing it. Returns the problems and what it would change. Changes nothing.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "content": {"type": "string", "description": "The whole SKILL.md text."}},
                     "required": ["name", "content"]}},
    {"name": "skill_propose", "description": "Propose a new skill or a changed one. Workers use it only after a person has released the proposal in the dashboard (page Skills, Proposals); a new skill is usable only by roles that name it. Run skill_check first. Never put a credential into a skill.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "content": {"type": "string", "description": "The whole SKILL.md text."},
                                                      "note": {"type": "string", "description": "What changed and why, for the person who releases it."}},
                     "required": ["name", "content"]}},
    {"name": "skill_proposals", "description": "The skill proposals that wait for a release, and the ones decided lately.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "skill_cases", "description": "Set the test cases of a skill for the skill bench, as YAML (cases: [{name, task, expect: {calls, no_calls, contains, not_contains}}]). Use only entries that exist in the systems; a placeholder in << >> must be filled in by a person before a comparison runs.",
     "inputSchema": {"type": "object", "properties": {"name": {"type": "string"}, "content": {"type": "string", "description": "The test cases as YAML."}},
                     "required": ["name", "content"]}},
    {"name": "systems", "description": "The systems KORA is connected to, each with its commands and their level, the changes that wait for a release, and examples of system descriptions to start from. Names of credentials and whether they are set, never a value. Needs connections: manage or admin.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "system_check", "description": "Check the description of a system without proposing it. It is YAML: gateway (the name), description, base_url (or type: mcp | a2a | mailbox with its address), auth with the NAMES of its secrets (key_env, token_env ...), and commands, each with description, path, level (read, draft, act) and params. The tool systems returns examples to start from. Returns what it would dock, or the problems. Changes nothing.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "The description of the system as YAML."}}, "required": ["text"]}},
    {"name": "system_propose", "description": "Propose a system with its commands, or a change to one. Nothing is docked: a person releases it in the dashboard (page Connections) and enters the secrets there. The description names secrets, it never holds their values: do not pass a password, key or token to this tool.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "description": "The description of the system as YAML."},
                                                      "expect": {"type": "integer", "description": "The version you read, when you change a docked system."}},
                     "required": ["text"]}},
]
MOST = 60000     # characters of one tool result
SETUP = ("setup_options", "skills", "skill_check", "skill_propose", "skill_proposals", "skill_cases", "system_check", "system_propose")


def _name(v) -> str:
    """A name that becomes part of an address: nothing that could lead elsewhere."""
    v = str(v or "")
    if not v or len(v) > 80 or any(c.isspace() or ord(c) < 32 or c in "/\\?#%" for c in v) or v in (".", ".."):
        raise Refused("that is not a valid name")
    return v


def _setup(c, name: str, args: dict):
    """The tools of 1.41: each is one call of the API, with the rights of the caller."""
    if name == "setup_options":
        return c.get("/v1/library/options")
    if name == "skills":
        return c.get("/v1/library/skills/" + _name(args["name"])) if args.get("name") else c.get("/v1/library/skills")
    if name == "skill_check":
        return c.post("/v1/library/proposals/check", json={"name": _name(args["name"]), "content": str(args["content"])})
    if name == "skill_propose":
        return c.post("/v1/library/proposals", json={"name": _name(args["name"]), "content": str(args["content"]), "note": args.get("note")})
    if name == "skill_proposals":
        return c.get("/v1/library/proposals")
    if name == "skill_cases":
        return c.post(f"/v1/library/skills/{_name(args['name'])}/cases", json={"content": str(args["content"])})
    if name == "system_check":
        return c.post("/v1/admin/connections/systems/check", json={"text": str(args["text"])})
    if name == "system_propose":
        body = {"text": str(args["text"])}
        if isinstance(args.get("expect"), int) and not isinstance(args.get("expect"), bool):
            body["expect"] = args["expect"]
        return c.post("/v1/admin/connections/systems/propose", json=body)
    return None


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
        elif name == "systems":
            r = c.get("/v1/admin/connections")
            if r.status_code >= 400:
                raise Refused(_detail(r))
            d = r.json()
            dock = d.get("docking") or {}
            return json.dumps({"systems": d.get("gateways"), "waiting": dock.get("changes"), "four_eyes": dock.get("four_eyes"),
                               "examples": [{"label": t.get("label"), "text": t.get("text")} for t in dock.get("templates") or []]}, indent=1, default=str)[:MOST]
        elif name in SETUP:
            r = _setup(c, name, args)
            if r.status_code >= 400:
                raise Refused(_detail(r))
            return json.dumps(r.json(), indent=1, default=str, ensure_ascii=False)[:MOST]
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
