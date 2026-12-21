"""Declarative REST/OData gateways: one YAML file per system instead of Python.

    # gateways/erp.yaml
    gateway: erp
    description: Orders and quotes in the ERP
    base_url_env: ERP_URL                 # or base_url: https://...
    auth:                                 # credentials only by name; values come from the environment
      type: oauth2                        # basic | bearer | api_key | oauth2 (client credentials) | none
      token_url: https://login.example.com/oauth/token
      client_id_env: ERP_CLIENT_ID
      client_secret_env: ERP_CLIENT_SECRET
      scope: api://erp/.default
    forward_user: X-On-Behalf-Of          # optional: tell the system whose request it is
    forward_approver: X-Approved-By       # optional: on an approved draft, who approved it
    openapi: erp-openapi.yaml             # optional: the system's OpenAPI description; kora check compares every command with it
    commands:
      orders.open:
        level: read
        description: Open orders of one customer
        params: { customer: { type: string, required: true } }
        method: GET
        path: /orders
        query: { customer: "{customer}", region: "{scope.region}", status: open }
        pick: items                       # part of the JSON answer the worker gets
      quote.create:
        level: draft                      # creates an approval; the POST runs only after a human approves
        summary: "Quote for {customer}: {amount} EUR"
        params: { customer: { type: string, required: true }, amount: { type: number, required: true } }
        method: POST
        path: /quotes
        body: { customer: "{customer}", amount: "{amount}", requested_by: "{user}" }

Placeholders: {param}, {user}, {scope.key}. A value that is only one placeholder keeps its type.
A query parameter whose scope value is missing is left out (no scope means no restriction).
"""
from __future__ import annotations
import os, re, threading, time
from urllib.parse import quote
from pathlib import Path
from typing import Any
import httpx, yaml

from .gateway import Gateway

_PH = re.compile(r"\{([a-zA-Z0-9_.]+)\}")
_MISSING = object()


def _lookup(name: str, vals: dict) -> Any:
    cur: Any = vals
    for part in name.split("."):
        if not isinstance(cur, dict) or part not in cur or cur[part] is None:
            return _MISSING
        cur = cur[part]
    return cur


def render(tpl: Any, vals: dict) -> Any:
    if isinstance(tpl, dict):
        out = {}
        for k, v in tpl.items():
            r = render(v, vals)
            if r is not _MISSING:
                out[k] = r
        return out
    if isinstance(tpl, list):
        return [x for x in (render(v, vals) for v in tpl) if x is not _MISSING]
    if not isinstance(tpl, str):
        return tpl
    whole = _PH.fullmatch(tpl)
    if whole:
        return _lookup(whole.group(1), vals)
    missing = False
    def sub(m):
        nonlocal missing
        v = _lookup(m.group(1), vals)
        if v is _MISSING:
            missing = True
            return ""
        return str(v)
    s = _PH.sub(sub, tpl)
    return _MISSING if missing else s


def render_path(tpl: str, vals: dict) -> Any:
    """Like render, for the path of a URL: every inserted value is percent-encoded (also / ? # %), so a value
    the model supplies stays inside its own path segment. '.' and '..' are refused: they would move up the path."""
    if not isinstance(tpl, str):
        raise ValueError("path must be a string")
    missing = False
    def sub(m):
        nonlocal missing
        v = _lookup(m.group(1), vals)
        if v is _MISSING:
            missing = True
            return ""
        if isinstance(v, (dict, list)):
            raise ValueError(f"path value {m.group(1)} must be a single value")
        s = str(v)
        if s in (".", "..") or not s:
            raise ValueError(f"path value {m.group(1)} is not allowed: {s!r}")
        return quote(s, safe="")
    s = _PH.sub(sub, tpl)
    return _MISSING if missing else s


def _env(name: str | None) -> str:
    if not name:
        raise KeyError("credential name missing in connector config")
    v = os.environ.get(name)
    if v is None:
        raise KeyError(f"secret {name} not configured")
    return v


def pick(data: Any, path: str | None) -> Any:
    if not path:
        return data
    for part in path.split("."):
        if isinstance(data, list) and part.isdigit():
            data = data[int(part)]
        elif isinstance(data, dict):
            data = data.get(part)
        else:
            return None
    return data


class RestConnector:
    def __init__(self, spec: dict, client: httpx.Client | None = None):
        self.spec = spec
        self.auth = spec.get("auth") or {"type": "none"}
        self.client = client
        self._token: tuple[str, float] | None = None
        self._lock = threading.Lock()

    @property
    def base_url(self) -> str:
        return (self.spec.get("base_url") or _env(self.spec.get("base_url_env"))).rstrip("/")

    def _http(self) -> httpx.Client:
        return self.client or httpx.Client(timeout=float(self.spec.get("timeout", 30)))

    def _headers(self, user: str | None, approver: str | None = None) -> tuple[dict, Any]:
        h, auth, a = {"Accept": "application/json"}, None, self.auth
        t = a.get("type", "none")
        if t == "basic":
            auth = (_env(a.get("user_env")), _env(a.get("password_env")))
        elif t == "bearer":
            h["Authorization"] = "Bearer " + _env(a.get("token_env"))
        elif t == "api_key":
            h[a.get("header", "X-API-Key")] = _env(a.get("key_env"))
        elif t == "oauth2":
            h["Authorization"] = "Bearer " + self._oauth_token()
        elif t != "none":
            raise ValueError(f"unknown auth type {t}")
        if user and self.spec.get("forward_user"):
            h[self.spec["forward_user"]] = user
        if approver and self.spec.get("forward_approver"):
            h[self.spec["forward_approver"]] = approver
        return h, auth

    def _oauth_token(self) -> str:
        with self._lock:
            if self._token and self._token[1] > time.time() + 30:
                return self._token[0]
            a = self.auth
            data = {"grant_type": "client_credentials", "client_id": _env(a.get("client_id_env")),
                    "client_secret": _env(a.get("client_secret_env"))}
            if a.get("scope"):
                data["scope"] = a["scope"]
            r = self._http().post(a["token_url"], data=data)
            r.raise_for_status()
            d = r.json()
            self._token = (d["access_token"], time.time() + float(d.get("expires_in", 300)))
            return self._token[0]

    def request(self, req: dict, user: str | None, approver: str | None = None) -> Any:
        h, auth = self._headers(user, approver)
        r = self._http().request(req.get("method", "GET"), self.base_url + req["path"], params=req.get("query") or None,
                                 json=req.get("body"), headers=h, auth=auth)
        if r.status_code >= 400:
            raise RuntimeError(f"{self.spec['gateway']}: {req.get('method', 'GET')} {req['path']} answered {r.status_code}: {r.text[:200]}")
        if not r.content:
            return {"status": r.status_code}
        try:
            return r.json()
        except ValueError:
            return {"status": r.status_code, "text": r.text[:2000]}


def load_connector(path: Path, client: httpx.Client | None = None) -> Gateway | None:
    spec = yaml.safe_load(path.read_text()) or {}
    if "gateway" not in spec and ("openapi" in spec or "swagger" in spec):
        return None                                   # a system's OpenAPI description lying next to its connector
    if "gateway" not in spec:
        raise ValueError(f"{path.name}: 'gateway' name missing")
    kind = spec.get("type", "rest")
    if kind == "mcp":                                 # an MCP server as gateway (mcp_client.py)
        from .mcp_client import load_mcp
        return _tag(load_mcp(spec, path, client), "mcp", spec)
    if kind == "a2a":                                 # a remote agent as gateway (a2a.py)
        from .a2a import load_a2a
        return _tag(load_a2a(spec, path, client), "a2a", spec)
    if kind != "rest":
        raise ValueError(f"{path.name}: unknown type {kind}")
    conn = RestConnector(spec, client)
    conn.file = path
    gw = Gateway(spec["gateway"], spec.get("description", ""))
    gw.connector = conn
    for name, c in (spec.get("commands") or {}).items():
        _register(gw, conn, name, c)
    return _tag(gw, "rest", spec)


def _tag(gw: Gateway, kind: str, spec: dict) -> Gateway:
    """Remember what kind of system a YAML gateway talks to, for the connections view."""
    gw.kind, gw.spec = kind, spec
    return gw


def _register(gw: Gateway, conn: RestConnector, name: str, c: dict):
    level = c.get("level", "read")
    params = c.get("params") or {}

    def build(ctx, kw) -> dict:
        vals = {**kw, "user": ctx.user, "scope": ctx.scope or {}}
        return {"method": c.get("method", "GET").upper(), "path": render_path(c["path"], vals),
                "query": render(c.get("query") or {}, vals), "body": render(c["body"], vals) if "body" in c else None}

    def fn(ctx, **kw):
        missing = [p for p, s in params.items() if isinstance(s, dict) and s.get("required") and p not in kw]
        if missing:
            raise ValueError(f"missing parameter: {', '.join(missing)}")
        req = build(ctx, kw)
        if req["path"] is _MISSING:
            raise ValueError("path needs a value that is missing")
        if level == "draft":
            vals = {**kw, "user": ctx.user, "scope": ctx.scope or {}}
            summary = render(c.get("summary") or f"{req['method']} {req['path']}", vals)
            return {"summary": summary if summary is not _MISSING else f"{req['method']} {req['path']}",
                    "payload": {**req, "user": ctx.user}}
        return pick(conn.request(req, ctx.user), c.get("pick"))

    fn.accepts = list(params)
    fn.__name__ = name.replace(".", "_")
    gw.command(name, level=level, description=c.get("description", name), params=params)(fn)
    if level == "draft":
        gw.on_approve(name)(lambda payload: pick(conn.request(payload, payload.get("user"), payload.get("approved_by")), c.get("pick")))
