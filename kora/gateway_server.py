"""The gateway service: the only process that holds system credentials.

    KORA_HOME=/app/demo KORA_GATEWAY_SECRET=... kora gateway        # port KORA_GATEWAY_PORT, default 8710

It loads the project's gateways (Python modules and YAML connectors) and answers three calls from the
KORA core, each with a ticket signed by the core:

    GET  /v1/catalog   which commands exist (level, description, parameters)
    POST /v1/call      run one command for one job
    POST /v1/apply     carry out an approved draft

The service trusts nothing but the ticket. It checks signature and expiry and enforces, independently of
the core, that the command belongs to the job's skill and that the skill's permission profile allows its
level. Every call is written as one JSON line to stdout (or KORA_GATEWAY_AUDIT). Keep the port inside the
cluster network; it never needs to be reachable from outside.
"""
from __future__ import annotations
import json, logging, os, sys, time
from pathlib import Path
from typing import Any
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

from . import gateway
from .ticket import TicketError, secret_from_env, verify
from . import __version__ as VERSION

log = logging.getLogger("kora.gateway")


class CallIn(BaseModel):
    ticket: str
    command: str
    args: dict = {}


class ApplyIn(BaseModel):
    ticket: str


def _audit(out, **rec):
    out.write(json.dumps({"ts": round(time.time(), 3), **rec}, default=str) + "\n")
    out.flush()


def create_gateway_app(home: Path | None = None, secret: bytes | None = None, audit_to=None) -> FastAPI:
    home = Path(home or os.environ.get("KORA_HOME", ".")).resolve()
    secret = secret or secret_from_env()
    if audit_to is None:
        path = os.environ.get("KORA_GATEWAY_AUDIT")
        audit_to = open(path, "a", buffering=1) if path else sys.stdout
    gateway.REGISTRY.clear()
    gateway.load_gateways(home / "gateways")
    catalog = gateway.local_catalog()
    app = FastAPI(title="KORA gateway service", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)

    def check(token: str, kind: str) -> dict:
        try:
            return verify(token, secret, kind)
        except TicketError as e:
            _audit(audit_to, kind="gateway.ticket_refused", reason=str(e))
            raise HTTPException(401, str(e))

    @app.get("/v1/health")
    def health():
        return {"ok": True, "version": VERSION, "commands": len(catalog)}

    @app.get("/v1/catalog")
    def get_catalog(x_kora_ticket: str = Header(...)):
        check(x_kora_ticket, "catalog")
        return catalog

    @app.post("/v1/call")
    def call(body: CallIn):
        c = check(body.ticket, "job")
        rec = {"job": c.get("job"), "user": c.get("user"), "skill": c.get("skill"), "command": body.command}
        spec = catalog.get(body.command)
        if spec is None:
            _audit(audit_to, kind="gateway.denied", reason="unknown command", **rec)
            raise HTTPException(404, f"unknown command {body.command}")
        if body.command not in c.get("commands", []):
            _audit(audit_to, kind="gateway.denied", reason="not in skill", **rec)
            raise HTTPException(403, f"skill {c.get('skill')} may not call {body.command}")
        if spec["level"] not in c.get("levels", []):
            _audit(audit_to, kind="gateway.denied", reason=f"level {spec['level']}", **rec)
            raise HTTPException(403, f"skill {c.get('skill')} may not use {spec['level']} command {body.command}")
        args = {k: v for k, v in body.args.items() if k in set(spec["accepts"])}
        try:
            result = gateway.run_local(c, body.command, args)
        except KeyError as e:          # e.g. secret not configured
            _audit(audit_to, kind="gateway.error", error=str(e), **rec)
            raise HTTPException(500, str(e))
        except Exception as e:
            _audit(audit_to, kind="gateway.error", error=str(e), **rec)
            raise HTTPException(502, f"{body.command} failed: {e}")
        _audit(audit_to, kind="gateway.call", level=spec["level"], args=args, scope=c.get("scope"), **rec)
        return {"result": result}

    applied: set = set()          # approvals this service has carried out: a replayed or repeated ticket is refused

    @app.post("/v1/apply")
    def apply(body: ApplyIn):
        c = check(body.ticket, "apply")
        rec = {"approval": c.get("approval"), "by": c.get("by"), "command": c.get("command")}
        if c.get("approval") is None or c.get("approval") in applied:
            _audit(audit_to, kind="gateway.denied", reason="approval missing or already applied", **rec)
            raise HTTPException(409, "this approval was already applied")
        applied.add(c.get("approval"))
        spec = catalog.get(c.get("command"))
        if spec is None or spec["level"] != "draft":
            _audit(audit_to, kind="gateway.denied", reason="not a draft command", **rec)
            raise HTTPException(403, "only draft commands can be applied")
        try:
            result = gateway.apply_local(c["command"], c.get("payload") or {})
        except Exception as e:
            applied.discard(c.get("approval"))           # nothing happened: a later approval may try again
            _audit(audit_to, kind="gateway.error", error=str(e), **rec)
            raise HTTPException(502, f"apply failed: {e}")
        _audit(audit_to, kind="gateway.applied", **rec)
        return {"result": result}

    return app


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(create_gateway_app(), host=os.environ.get("KORA_GATEWAY_HOST", "127.0.0.1"),
                port=int(os.environ.get("KORA_GATEWAY_PORT", "8710")))
