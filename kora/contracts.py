"""Contract tests: do the commands of a YAML connector still fit the system they call?

A connector names the OpenAPI description of its system:

    openapi: erp-openapi.yaml     # a file next to the connector, or
    openapi: /openapi.json        # a path on the live system, fetched with the connector's own credentials

`kora check` then compares every command with it: does the path exist, does it accept the method, are all
query parameters and body fields the system requires filled, and does the command send anything the system
does not know. Pointing at the live description catches changes on the system side before a worker runs
into them; run it in CI or on a schedule.
"""
from __future__ import annotations
import json, re
from dataclasses import dataclass
from pathlib import Path
import yaml


@dataclass
class Issue:
    gateway: str
    command: str
    level: str          # error | warn
    text: str

    def line(self) -> str:
        return f"{self.level.upper():5} {self.gateway}.{self.command}: {self.text}"


def load_spec(conn) -> dict:
    ref = conn.spec.get("openapi")
    if ref.startswith(("http://", "https://")) or ref.startswith("/"):
        url = ref if ref.startswith("http") else conn.base_url + ref
        h, auth = conn._headers(None)
        r = conn._http().get(url, headers=h, auth=auth)
        r.raise_for_status()
        text = r.text
    else:
        text = (Path(conn.file).parent / ref).read_text()
    return json.loads(text) if text.lstrip().startswith("{") else yaml.safe_load(text)


def _ref(spec: dict, node):
    seen = 0
    while isinstance(node, dict) and "$ref" in node and seen < 20:
        cur = spec
        for part in node["$ref"].lstrip("#/").split("/"):
            cur = cur.get(part, {}) if isinstance(cur, dict) else {}
        node, seen = cur, seen + 1
    return node


def _match(paths: dict, path: str, prefix: str) -> str | None:
    """Find the OpenAPI path template for a command path such as /orders/{customer}."""
    probe = re.sub(r"\{[^}]+\}", "X", path.split("?")[0]).rstrip("/") or "/"
    for tpl in paths:
        for full in (tpl, prefix + tpl):
            rx = "^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(full.rstrip("/") or "/")) + "$"
            if re.match(rx, probe):
                return tpl
    return None


def _placeholders_only(value) -> bool:
    return isinstance(value, str) and re.fullmatch(r"\{[a-zA-Z0-9_.]+\}", value) is not None


def check_connector(gw_name: str, conn) -> list[Issue]:
    try:
        spec = load_spec(conn)
    except Exception as e:
        return [Issue(gw_name, "*", "error", f"OpenAPI description not readable: {e}")]
    paths = spec.get("paths") or {}
    servers = spec.get("servers") or [{}]
    prefix = re.sub(r"^[a-z]+://[^/]+", "", servers[0].get("url", "") or "").rstrip("/")
    out = []
    for name, c in (conn.spec.get("commands") or {}).items():
        method = c.get("method", "GET").lower()
        tpl = _match(paths, c["path"], prefix)
        if not tpl:
            out.append(Issue(gw_name, name, "error", f"path {c['path']} not in the system's description"))
            continue
        op = (paths[tpl] or {}).get(method)
        if not op:
            out.append(Issue(gw_name, name, "error", f"{method.upper()} not allowed on {tpl} (system offers: "
                                                     + ", ".join(m.upper() for m in paths[tpl] if m in ("get", "post", "put", "patch", "delete")) + ")"))
            continue
        params = [_ref(spec, p) for p in (paths[tpl].get("parameters") or []) + (op.get("parameters") or [])]
        q_known = {p["name"]: p for p in params if p.get("in") == "query"}
        sent_q = c.get("query") or {}
        for pname, p in q_known.items():
            if p.get("required") and pname not in sent_q:
                out.append(Issue(gw_name, name, "error", f"query parameter {pname!r} is required by the system but not sent"))
        for k in sent_q:
            if k not in q_known:
                out.append(Issue(gw_name, name, "warn", f"query parameter {k!r} is unknown to the system"))
        body = c.get("body")
        rb = _ref(spec, op.get("requestBody") or {})
        schema = _ref(spec, ((rb.get("content") or {}).get("application/json") or {}).get("schema") or {})
        if rb.get("required") and body is None:
            out.append(Issue(gw_name, name, "error", "the system requires a request body, the command sends none"))
        if isinstance(body, dict) and schema:
            props = schema.get("properties") or {}
            for req in schema.get("required") or []:
                if req not in body:
                    out.append(Issue(gw_name, name, "error", f"body field {req!r} is required by the system but not sent"))
            for k, v in body.items():
                if props and k not in props:
                    lvl = "error" if schema.get("additionalProperties") is False else "warn"
                    out.append(Issue(gw_name, name, lvl, f"body field {k!r} is unknown to the system"))
                elif k in props and not _placeholders_only(v) and props[k].get("enum") and v not in props[k]["enum"]:
                    out.append(Issue(gw_name, name, "error", f"body field {k!r}: value {v!r} not allowed ({props[k]['enum']})"))
        if op.get("deprecated"):
            out.append(Issue(gw_name, name, "warn", f"{method.upper()} {tpl} is marked deprecated by the system"))
    return out


def check_all(registry: dict) -> tuple[list[Issue], list[str]]:
    """Check every loaded YAML connector that names an OpenAPI description. Returns (issues, checked gateways)."""
    issues, checked = [], []
    for name, gw in registry.items():
        conn = getattr(gw, "connector", None)
        if conn is not None and conn.spec.get("openapi"):
            checked.append(name)
            issues += check_connector(name, conn)
    return issues, checked
