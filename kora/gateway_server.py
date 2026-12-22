"""The gateway service: the only process that holds system credentials.

    KORA_HOME=/app/demo KORA_GATEWAY_SECRET=... kora gateway        # port KORA_GATEWAY_PORT, default 8710

It loads the project's gateways (Python modules and YAML connectors) and answers these calls from the
KORA core, each with a ticket signed by the core:

    GET  /v1/catalog   which commands exist (level, description, parameters)
    GET  /v1/gateways  kind and host of each gateway, whether its credentials are set (not their values)
    POST /v1/call      run one command for one job
    POST /v1/apply     carry out an approved draft
    POST /v1/manage    dock, change, test or remove a system from the dashboard, and take a secret for the
                       secret store (systems.py, secretstore.py). A secret comes in once and never goes out.

The service trusts nothing but the ticket. It checks signature and expiry and enforces, independently of
the core, that the command belongs to the job's skill and that the skill's permission profile allows its
level. Every call is written as one JSON line to stdout (or KORA_GATEWAY_AUDIT). Keep the port inside the
cluster network; it never needs to be reachable from outside.

An approval is carried out once. The service remembers the drafts it carries out in a small SQLite file,
KORA_HOME/data/gateway-applied.db, so a restart does not forget them (mount that directory as a volume). A
draft is known by a fingerprint of its number, creation time, command and content, so the number of another
database's draft is never mistaken for it; while a draft is being carried out, a second try is told so.
With several instances set KORA_GATEWAY_DB (same forms as KORA_DB_URL): the instances then share that list
in the database, and a ticket replayed against another instance is refused as well. KORA_GATEWAY_DB=memory
keeps the list in memory only (tests; a restart forgets it).
"""
from __future__ import annotations
import hmac, json, logging, os, sys, threading, time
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
    assertion: str | None = None        # the person's sign-in, for gateways with principal propagation


class ApplyIn(BaseModel):
    ticket: str
    assertion: str | None = None        # the approver's sign-in


class ManageIn(BaseModel):
    ticket: str
    text: str | None = None             # the specification of a system; the ticket names its hash
    value: str | None = None            # a secret for the store; the ticket names its hash


def _audit(out, **rec):
    from .store import scrub
    from .vault import private_mode
    if private_mode():                      # who called what, when and how it went; never the arguments' values
        rec = scrub(rec)
    out.write(json.dumps({"ts": round(time.time(), 3), **rec}, default=str) + "\n")
    out.flush()


class _MemoryApplied:
    """The list of drafts in memory (tests; a restart forgets it). Same answers as Store.begin_apply."""

    def __init__(self):
        self._d: dict[str, list] = {}           # draft -> [started, done]
        self._lock = threading.Lock()

    def apply_state(self, draft, approval=None, created=None, stale: float = 900):
        with self._lock:
            r = self._d.get(draft)
            if not r:
                return None
            return "done" if r[1] else ("running" if time.time() - r[0] < stale else "unknown")

    def begin_apply(self, draft, approval=None, created=None, stale: float = 900) -> str:
        with self._lock:
            r = self._d.get(draft)
            if r:
                return "done" if r[1] else ("running" if time.time() - r[0] < stale else "unknown")
            self._d[draft] = [time.time(), None]
            return "new"

    def end_apply(self, draft, ok: bool):
        with self._lock:
            if ok and draft in self._d:
                self._d[draft][1] = time.time()
            else:
                self._d.pop(draft, None)


def _applied_store(home: Path):
    """Where applied approvals are remembered: KORA_GATEWAY_DB, else a SQLite file under KORA_HOME/data that
    survives a restart. Falls back to memory, with a warning, only if that directory cannot be written."""
    db = os.environ.get("KORA_GATEWAY_DB", "").strip()
    if db.lower() == "memory":
        return _MemoryApplied()
    from .store import Store
    if db:
        return Store(db)
    path = home / "data" / "gateway-applied.db"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        return Store(path)
    except OSError as e:
        log.warning("cannot keep applied approvals in %s (%s): kept in memory, a restart forgets them", path, e)
        return _MemoryApplied()


def create_gateway_app(home: Path | None = None, secret: bytes | None = None, audit_to=None, applied_store=None) -> FastAPI:
    home = Path(home or os.environ.get("KORA_HOME", ".")).resolve()
    secret = secret or secret_from_env()
    if audit_to is None:
        path = os.environ.get("KORA_GATEWAY_AUDIT")
        audit_to = open(path, "a", buffering=1) if path else sys.stdout
    gateway.REGISTRY.clear()
    gateway.load_gateways(home / "gateways")
    # approvals this service has carried out (a replayed or repeated ticket is refused), and, in the same database,
    # the systems docked in the dashboard with their secrets
    if applied_store is None:
        applied_store = _applied_store(home)
    from . import systems as systems_mod
    from .store import Store
    systems = systems_mod.Systems(applied_store).install() if isinstance(applied_store, Store) else None
    if systems is None:
        from . import connectors
        connectors.SECRETS, gateway.SYSTEMS = None, None
    cached = {"version": None, "catalog": {}}

    def catalog_now() -> dict:
        """What can be called right now: the gateways from files and the systems docked in the dashboard."""
        if systems is not None:
            systems.maybe_refresh()
        v = systems.version if systems is not None else 0
        if cached["version"] != v:
            cached["catalog"], cached["version"] = gateway.local_catalog(), v
        return cached["catalog"]
    app = FastAPI(title="KORA gateway service", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None)

    def check(token: str, kind: str, need: dict | None = None) -> dict:
        try:
            c = verify(token, secret, kind)
        except TicketError as e:
            _audit(audit_to, kind="gateway.ticket_refused", reason=str(e))
            raise HTTPException(401, str(e))
        for k, t in (need or {}).items():   # signed by the core, but still checked: a bad claim is a 400, not a crash
            if not isinstance(c.get(k), t):
                _audit(audit_to, kind="gateway.ticket_refused", reason=f"claim {k} missing or malformed")
                raise HTTPException(400, f"ticket claim {k} is missing or malformed")
        return c

    @app.get("/v1/health")
    def health():
        return {"ok": True, "version": VERSION, "commands": len(catalog_now())}

    @app.get("/v1/catalog")
    def get_catalog(x_kora_ticket: str = Header(...)):
        check(x_kora_ticket, "catalog")
        return catalog_now()

    @app.get("/v1/gateways")
    def get_gateways(x_kora_ticket: str = Header(...)):
        check(x_kora_ticket, "catalog")
        catalog_now()
        return gateway.local_gateways()      # kind, host, whether credentials are set; never their values

    @app.post("/v1/manage")
    def manage(body: ManageIn):
        c = check(body.ticket, "manage", {"op": str})
        rec = {"op": c.get("op"), "by": c.get("by"), "system": c.get("name"), "secret": c.get("secret")}
        for sent, claim in ((body.text, "text_sha256"), (body.value, "value_sha256")):
            want = c.get(claim)                 # what travels next to the ticket must be what the core signed for
            if (sent is None) != (want is None) or (sent is not None and not hmac.compare_digest(str(want), gateway.assertion_hash(sent))):
                _audit(audit_to, kind="gateway.denied", reason=f"{claim} does not belong to the ticket", **rec)
                raise HTTPException(403, "the content does not belong to this ticket")
        if c["op"] in ("save", "remove", "secret.set", "secret.drop") and systems is not None:
            # a ticket that changes something is used once: sent again within its minute it would put an old
            # secret or an old description back
            if not isinstance(c.get("jti"), str) or not applied_store.once("manage:" + c["jti"]):
                _audit(audit_to, kind="gateway.denied", reason="ticket already used", **rec)
                raise HTTPException(409, {"message": "this ticket was already used", "problems": []})
        try:
            out = systems_mod.run(systems, c["op"], by=c.get("by"), name=c.get("name"), text=body.text, value=body.value,
                                  secret=c.get("secret"), expect=c.get("expect") if isinstance(c.get("expect"), int) else None)
        except systems_mod.SystemsError as e:
            if c["op"] not in ("check", "get", "info"):
                _audit(audit_to, kind="gateway.system.refused", reason=str(e), **rec)
            raise HTTPException(e.status, {"message": str(e), "problems": e.problems})
        if c["op"] in ("save", "remove", "secret.set", "secret.drop", "test"):
            _audit(audit_to, kind="gateway.system." + c["op"], **{**rec, "system": rec["system"] or out.get("name")},
                   version=out.get("version"), ok=out.get("ok"))
        return out

    def draft_of(c: dict) -> tuple[str, float | None]:
        """Fingerprint and creation time of the draft a ticket names. A core before 1.9.5 sends the number only."""
        d, created = c.get("draft"), c.get("created")
        return (d if isinstance(d, str) and d else f"number:{c.get('approval')}",
                float(created) if isinstance(created, (int, float)) and not isinstance(created, bool) else None)

    def matching_assertion(c: dict, assertion: str | None, rec: dict) -> str | None:
        """A sign-in token is accepted only together with a ticket that names its hash, so nobody can attach
        another person's token to a valid ticket."""
        want = c.get("assertion_sha256")
        if assertion is None:
            return None
        if not want or not hmac.compare_digest(want, gateway.assertion_hash(assertion)):
            _audit(audit_to, kind="gateway.denied", reason="sign-in does not belong to the ticket", **rec)
            raise HTTPException(403, "the sign-in token does not belong to this ticket")
        return assertion

    @app.post("/v1/call")
    def call(body: CallIn):
        c = check(body.ticket, "job", {"commands": list, "levels": list})
        rec = {"job": c.get("job"), "user": c.get("user"), "skill": c.get("skill"), "command": body.command}
        spec = catalog_now().get(body.command)
        if spec is None:
            _audit(audit_to, kind="gateway.denied", reason="unknown command", **rec)
            raise HTTPException(404, f"unknown command {body.command}")
        if body.command not in c.get("commands", []):
            _audit(audit_to, kind="gateway.denied", reason="not in skill", **rec)
            raise HTTPException(403, f"skill {c.get('skill')} may not call {body.command}")
        if spec["level"] not in c.get("levels", []):
            _audit(audit_to, kind="gateway.denied", reason=f"level {spec['level']}", **rec)
            raise HTTPException(403, f"skill {c.get('skill')} may not use {spec['level']} command {body.command}")
        if not (isinstance(c.get("job"), int) and isinstance(c.get("user"), str) and isinstance(c.get("skill"), str)
                and isinstance(c.get("roles", []), list) and isinstance(c.get("scope", {}), dict)):
            _audit(audit_to, kind="gateway.ticket_refused", reason="claims malformed", **rec)
            raise HTTPException(400, "ticket claims job, user, skill, roles or scope are missing or malformed")
        args = {k: v for k, v in body.args.items() if k in set(spec["accepts"])}
        assertion = matching_assertion(c, body.assertion, rec)
        try:
            result = gateway.run_local(c, body.command, args, assertion=assertion)
        except KeyError as e:          # e.g. secret not configured
            _audit(audit_to, kind="gateway.error", error=str(e), **rec)
            raise HTTPException(500, str(e))
        except Exception as e:
            _audit(audit_to, kind="gateway.error", error=str(e), **rec)
            raise HTTPException(502, f"{body.command} failed: {e}")
        _audit(audit_to, kind="gateway.call", level=spec["level"], args=args, scope=c.get("scope"), **rec)
        return {"result": result}

    @app.post("/v1/apply")
    def apply(body: ApplyIn):
        c = check(body.ticket, "apply", {"approval": int, "command": str})
        rec = {"approval": c.get("approval"), "by": c.get("by"), "command": c.get("command")}
        if not isinstance(c.get("payload") or {}, dict):
            _audit(audit_to, kind="gateway.ticket_refused", reason="claim payload malformed", **rec)
            raise HTTPException(400, "ticket claim payload is malformed")
        spec = catalog_now().get(c.get("command"))
        if spec is None or spec["level"] != "draft":   # checked before the id is used up: a refusal leaves it free
            _audit(audit_to, kind="gateway.denied", reason="not a draft command", **rec)
            raise HTTPException(403, "only draft commands can be applied")
        draft, created = draft_of(c)
        state = applied_store.begin_apply(draft, c.get("approval"), created)
        if state == "done":
            _audit(audit_to, kind="gateway.denied", reason="approval already applied", **rec)
            raise HTTPException(409, "this approval was already applied", headers={"X-KORA-Apply": "applied"})
        if state == "running":                # e.g. a slow target system and an approver who tries again
            _audit(audit_to, kind="gateway.denied", reason="approval is being carried out", **rec)
            raise HTTPException(409, "this approval is being carried out right now", headers={"X-KORA-Apply": "running"})
        if state == "unknown":                # this service stopped while carrying it out: only a person can tell
            applied_store.end_apply(draft, False)
            _audit(audit_to, kind="gateway.denied", reason="an earlier carry-out was interrupted", **rec)
            raise HTTPException(409, "an earlier carry-out of this approval was interrupted",
                                headers={"X-KORA-Apply": "interrupted"})
        try:
            assertion = matching_assertion(c, body.assertion, rec)
            result = gateway.apply_local(c["command"], c.get("payload") or {}, assertion=assertion)
        except Exception as e:
            applied_store.end_apply(draft, False)             # nothing happened: a later approval may try again
            _audit(audit_to, kind="gateway.error", error=str(e), **rec)
            raise HTTPException(502, f"apply failed: {e}")
        applied_store.end_apply(draft, True)
        _audit(audit_to, kind="gateway.applied", **rec)
        return {"result": result}

    @app.post("/v1/applied")
    def applied(body: ApplyIn):
        """What this service knows about a draft: carried out, being carried out, interrupted or nothing. The core
        asks before it records a rejection, so that a draft whose answer got lost is not filed as rejected."""
        c = check(body.ticket, "applied", {"approval": int})
        draft, created = draft_of(c)
        return {"state": applied_store.apply_state(draft, c.get("approval"), created)}

    return app


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    uvicorn.run(create_gateway_app(), host=os.environ.get("KORA_GATEWAY_HOST", "127.0.0.1"),
                port=int(os.environ.get("KORA_GATEWAY_PORT", "8710")))
