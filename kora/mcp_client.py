"""MCP servers as gateways: KORA is the MCP client, the MCP server is one more business system.

    # gateways/wiki.yaml
    gateway: wiki
    type: mcp
    description: Company wiki
    transport: http                       # http (streamable HTTP) | stdio
    url_env: WIKI_MCP_URL                 # or url: https://...
    auth: { type: bearer, token_env: WIKI_MCP_TOKEN }    # same auth types as REST connectors
    forward_user: true                    # send the requester (and on approval the approver) in _meta
    timeout: 30
    tools:                                # allowlist: only these tools exist for KORA
      search:      { level: read, description: Search pages }
      page.get:    { level: read, tool: get_page }       # KORA name page.get, MCP tool get_page
      page.create:
        level: draft                      # creates an approval; the tool runs only after a human approves
        summary: "New wiki page {title}"
        fixed: { space: "{scope.space}" } # set by KORA, the model cannot override them

    # stdio: a local MCP server started by KORA
    transport: stdio
    command: npx
    args: ["-y", "@example/mcp-server"]
    env: [EXAMPLE_TOKEN]                  # names only; passed on from KORA's environment

Tools the server offers but the allowlist does not name are never shown to a worker (logged once).
Parameters come from the server's tools/list; declare `params` per tool to be independent of it.
"""
from __future__ import annotations
import itertools, json, logging, os, queue, subprocess, threading, time
from pathlib import Path
from typing import Any
import httpx

from .gateway import Gateway

log = logging.getLogger("kora.mcp")
PROTOCOL = "2025-06-18"


class McpError(RuntimeError):
    pass


class _TriedJustNow(McpError):
    """The server did not answer a moment ago; it is not asked again for every tool of the allowlist."""


RETRY_AFTER = 30          # seconds until an MCP server that gave no tool list is asked again


def _env(name: str | None) -> str:
    if not name or name not in os.environ:
        raise KeyError(f"secret {name} not configured")
    return os.environ[name]


class _Session:
    """Minimal MCP client: initialize, tools/list, tools/call. Connects on first use."""

    def __init__(self, spec: dict):
        self.spec, self.timeout = spec, float(spec.get("timeout", 30))
        self._ids = itertools.count(1)
        self._lock = threading.RLock()
        self._ready = False
        self._tools: dict | None = None
        self._retry_at = 0.0

    def _rpc(self, method: str, params: dict | None = None) -> Any:
        raise NotImplementedError

    def _notify(self, method: str) -> None:
        raise NotImplementedError

    def _reset(self) -> None:
        self._ready = False

    def _init(self) -> None:
        with self._lock:
            if self._ready:
                return
            self._rpc("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                     "clientInfo": {"name": "kora", "version": "1"}}, init=True)
            self._notify("notifications/initialized")
            self._ready = True

    def tools(self) -> dict:
        with self._lock:
            if self._tools is None:
                if time.time() < self._retry_at:
                    raise _TriedJustNow(f"{self.spec['gateway']}: no tool list a moment ago")
                try:
                    self._init()
                    out, cursor = {}, None
                    while True:
                        r = self._rpc("tools/list", {"cursor": cursor} if cursor else {})
                        out.update({t["name"]: t for t in r.get("tools", [])})
                        cursor = r.get("nextCursor")
                        if not cursor:
                            break
                except Exception:
                    self._retry_at = time.time() + RETRY_AFTER
                    raise
                self._tools = out
            return self._tools

    def call(self, name: str, arguments: dict, meta: dict | None = None) -> Any:
        self._init()
        params = {"name": name, "arguments": arguments}
        if meta:
            params["_meta"] = meta
        r = self._rpc("tools/call", params)
        texts = [c.get("text", "") for c in r.get("content") or [] if c.get("type") == "text"]
        if r.get("isError"):
            raise McpError(f"{self.spec['gateway']}.{name}: " + (" ".join(texts)[:500] or "tool error"))
        if r.get("structuredContent") is not None:
            return r["structuredContent"]
        return "\n".join(texts)


class HttpSession(_Session):
    """Streamable HTTP: one POST per message, answer as JSON or as a short SSE stream."""

    def __init__(self, spec: dict, client: httpx.Client | None = None):
        super().__init__(spec)
        from .connectors import RestConnector                # reuse its auth (bearer, api_key, oauth2, basic)
        self.auth = RestConnector({**spec, "forward_user": None}, client)
        self.client = client or httpx.Client(timeout=self.timeout)
        self.own_client = client is None
        self.session_id: str | None = None
        self.version = PROTOCOL

    @property
    def url(self) -> str:
        return self.spec.get("url") or _env(self.spec.get("url_env"))

    def _headers(self) -> tuple[dict, Any]:
        self.auth.guard(self.url)
        h, auth = self.auth._headers(None, to=self.url)
        h["Accept"] = "application/json, text/event-stream"
        h["Content-Type"] = "application/json"
        h["MCP-Protocol-Version"] = self.version
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h, auth

    def _post(self, body: dict) -> httpx.Response:
        h, auth = self._headers()
        return self.client.post(self.url, json=body, headers=h, auth=auth, timeout=self.timeout)

    def _notify(self, method: str) -> None:
        self._post({"jsonrpc": "2.0", "method": method})

    def _reset(self) -> None:
        super()._reset()
        self.session_id = None

    def _rpc(self, method: str, params: dict | None = None, init: bool = False, retry: bool = True) -> Any:
        mid = next(self._ids)
        r = self._post({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
        if r.status_code == 404 and self.session_id and retry and not init:
            self._reset()                                     # session expired on the server: start a new one
            self._init()
            return self._rpc(method, params, retry=False)
        if r.status_code >= 400:
            raise McpError(f"{self.spec['gateway']}: {method} answered {r.status_code}: {r.text[:200]}")
        if init:
            self.session_id = r.headers.get("mcp-session-id") or self.session_id
        msg = _pick(r, mid)
        if "error" in msg:
            raise McpError(f"{self.spec['gateway']}: {method}: {msg['error'].get('message')}")
        if init:
            self.version = msg["result"].get("protocolVersion", PROTOCOL)
        return msg["result"]


def _pick(r: httpx.Response, mid: int) -> dict:
    """The JSON-RPC answer with our id, from a JSON body or from an event stream."""
    if r.headers.get("content-type", "").startswith("text/event-stream"):
        for block in r.text.replace("\r\n", "\n").split("\n\n"):
            data = "\n".join(l[5:].lstrip() for l in block.split("\n") if l.startswith("data:"))
            if not data:
                continue
            m = json.loads(data)
            if isinstance(m, dict) and m.get("id") == mid and ("result" in m or "error" in m):
                return m
        raise McpError(f"no answer to request {mid} in the event stream")
    m = r.json()
    if isinstance(m, list):
        m = next((x for x in m if x.get("id") == mid), {})
    if m.get("id") != mid:
        raise McpError(f"answer does not match request {mid}")
    return m


class StdioSession(_Session):
    """A local MCP server process: one JSON message per line on stdin and stdout."""

    def __init__(self, spec: dict):
        super().__init__(spec)
        self.proc: subprocess.Popen | None = None
        self.inbox: queue.Queue = queue.Queue()

    def _start(self) -> None:
        env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "SYSTEMROOT") if k in os.environ}
        names = self.spec.get("env") or []
        pairs = names.items() if isinstance(names, dict) else [(n, n) for n in names]
        for child, source in pairs:                           # values only from KORA's environment, by name
            env[child] = _env(source)
        self.proc = subprocess.Popen([self.spec["command"], *[str(a) for a in self.spec.get("args") or []]],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     env=env, text=True, bufsize=1)
        self.inbox = queue.Queue()
        threading.Thread(target=self._read, args=(self.proc, self.inbox), daemon=True, name="mcp-stdio").start()

    @staticmethod
    def _read(proc, inbox):
        for line in proc.stdout:
            line = line.strip()
            if line:
                try:
                    inbox.put(json.loads(line))
                except ValueError:
                    log.warning("mcp stdio: ignored a line that is not JSON")
        inbox.put(None)

    def _send(self, msg: dict) -> None:
        if self.proc is None or self.proc.poll() is not None:
            self._ready = False
            self._start()
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method})

    def _rpc(self, method: str, params: dict | None = None, init: bool = False) -> Any:
        with self._lock:
            if not init and (self.proc is None or self.proc.poll() is not None):
                self._ready = False
                self._init()
            mid = next(self._ids)
            self._send({"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}})
            while True:
                try:
                    m = self.inbox.get(timeout=self.timeout)
                except queue.Empty:
                    raise McpError(f"{self.spec['gateway']}: no answer to {method} within {self.timeout:.0f} s")
                if m is None:
                    raise McpError(f"{self.spec['gateway']}: the MCP server process ended")
                if "method" in m and "id" in m:               # a request from the server: KORA offers nothing
                    reply = {"result": {}} if m["method"] == "ping" else {"error": {"code": -32601, "message": "not supported"}}
                    self._send({"jsonrpc": "2.0", "id": m["id"], **reply})
                    continue
                if m.get("id") != mid:
                    continue                                  # notifications, late answers
                if "error" in m:
                    raise McpError(f"{self.spec['gateway']}: {method}: {m['error'].get('message')}")
                return m["result"]

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()


def _params_from_schema(schema: dict) -> dict:
    req = set(schema.get("required") or [])
    out = {}
    for k, v in (schema.get("properties") or {}).items():
        p = {x: v[x] for x in ("type", "description", "enum", "items") if x in v}
        if k in req:
            p["required"] = True
        out[k] = p
    return out


def load_mcp(spec: dict, path: Path, client: httpx.Client | None = None) -> Gateway:
    transport = spec.get("transport", "http")
    if transport == "http":
        session = HttpSession(spec, client)
    elif transport == "stdio":
        if not spec.get("command"):
            raise ValueError(f"{path.name}: stdio needs a command")
        session = StdioSession(spec)
    else:
        raise ValueError(f"{path.name}: unknown transport {transport}")
    from . import schema
    allow = schema.items(f"{path.name}: tools", spec.get("tools"), "tools")
    if not allow:
        raise ValueError(f"{path.name}: an MCP gateway needs a tools allowlist")
    gw = Gateway(spec["gateway"], spec.get("description", ""))
    gw.mcp = session
    remote_names = {name: (c or {}).get("tool", name) for name, c in allow.items()}
    warned = set()

    def server_tools() -> dict:
        tools = session.tools()
        extra = sorted(set(tools) - set(remote_names.values()))
        if extra and "extra" not in warned:
            warned.add("extra")
            log.info("%s: MCP tools not in the allowlist, not offered: %s", spec["gateway"], ", ".join(extra))
        return tools

    for name, c in allow.items():
        where = f"{path.name}: tool {name}"
        c = schema.known(where, c, schema.MCP_TOOL)
        schema.level(where, c, explicit=True)         # an MCP tool can do anything: no default level
        _register(gw, session, spec, name, c, remote_names[name], server_tools, warned)
    return gw


def _register(gw: Gateway, session: _Session, spec: dict, name: str, c: dict, remote: str, server_tools, warned: set):
    from .connectors import render, _MISSING
    level = c.get("level", "read")
    if level not in ("read", "draft", "act"):
        raise ValueError(f"{spec['gateway']}.{name}: unknown level {level}")
    fixed = c.get("fixed") or {}
    gname = spec["gateway"]

    def describe() -> dict:
        params, desc = c.get("params"), c.get("description")
        if params is None or desc is None:
            try:
                t = server_tools().get(remote)
            except _TriedJustNow:                             # already reported for another tool of this server
                t = None
            except Exception as e:                            # server down: offer what the YAML says
                log.warning("%s: tools/list failed: %s", gname, e)
                t = None
            else:
                if t is None and f"missing:{remote}" not in warned:
                    warned.add(f"missing:{remote}")
                    log.warning("%s: allowlisted tool %s is not offered by the server", gname, remote)
            if t:
                if params is None:
                    params = _params_from_schema(t.get("inputSchema") or {})
                desc = desc or t.get("description") or remote
                if level == "read" and (t.get("annotations") or {}).get("readOnlyHint") is False and f"ro:{remote}" not in warned:
                    warned.add(f"ro:{remote}")
                    log.warning("%s: %s is allowlisted as read, but the server says it changes data", gname, remote)
        params = {k: v for k, v in (params or {}).items() if k not in fixed}
        return {"params": params, "accepts": sorted(params), "description": desc or remote}

    def meta(user, approver=None):
        if not spec.get("forward_user"):
            return None
        return {"kora/user": user, **({"kora/approved_by": approver} if approver else {})}

    def fn(ctx, **kw):
        vals = {**kw, "user": ctx.user, "scope": ctx.scope or {}}
        args = {k: v for k, v in kw.items() if k not in fixed}
        if fixed:
            args.update(render(fixed, vals))                  # set by KORA (scope, user), never by the model
        if level == "draft":
            summary = render(c.get("summary") or f"{gname}.{name}", vals)
            if summary is _MISSING:
                summary = f"{gname}.{name}"
            return {"summary": summary, "payload": {"tool": remote, "arguments": args, "user": ctx.user}}
        return session.call(remote, args, meta(ctx.user))

    fn.describe = describe
    fn.__name__ = name.replace(".", "_")
    gw.command(name, level=level, description=c.get("description", remote), params=c.get("params") or {})(fn)
    if level == "draft":
        gw.on_approve(name)(lambda p: session.call(p["tool"], p["arguments"], meta(p.get("user"), p.get("approved_by"))))
