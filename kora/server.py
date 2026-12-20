"""HTTP API and monitor. Front ends (chat, MCP, CLI) talk to KORA only through this API."""
from __future__ import annotations
import logging, os, time
from pathlib import Path
from fastapi import Body, Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse

from . import config, gateway
from .access import AccessDenied, Identity
from .runtime import Kora

MONITOR = Path(__file__).parent / "monitor" / "index.html"


def create_app(kora: Kora | None = None, start: bool = True) -> FastAPI:
    kora = kora or Kora(config.load())
    app = FastAPI(title="KORA", version="1.0.0", description="KORA API: ask, follow turns, approve drafts, read the audit log.")
    app.state.kora = kora
    if start:
        kora.start()

    def ident(authorization: str | None = Header(None), x_kora_user: str | None = Header(None)) -> Identity:
        try:
            return kora.access.authenticate(authorization, x_kora_user)
        except AccessDenied as e:
            raise HTTPException(401, str(e))

    @app.get("/", include_in_schema=False)
    def monitor():
        return FileResponse(MONITOR)

    @app.get("/api/whoami")
    def whoami(me: Identity = Depends(ident)):
        return {"user": me.user, "groups": me.groups, "roles": me.roles, "scope": me.scope, "approver": me.approver,
                "skills": sorted(kora.access.skills_for_roles(me.roles))}

    @app.post("/api/ask")
    def ask(body: dict = Body(...), me: Identity = Depends(ident)):
        text = (body.get("text") or "").strip()
        if not text:
            raise HTTPException(400, "text is required")
        try:
            ref = kora.ask(me, text, body.get("conversation"))
        except AccessDenied as e:
            raise HTTPException(403, str(e))
        wait = float(body.get("wait", 0) or 0)
        end = time.time() + min(wait, 300)
        while wait and time.time() < end:
            t = kora.store.turn(ref["turn"])
            if t["status"] in ("answered", "failed"):
                break
            time.sleep(0.5)
        return turn_view(ref["turn"], me)

    def turn_view(tid: int, me: Identity) -> dict:
        t = kora.store.turn(tid)
        if not t:
            raise HTTPException(404, "no such turn")
        c = kora.store.conversation(t["conversation"])
        if c["user"] != me.user:
            raise HTTPException(403, "this conversation belongs to someone else")
        jobs = [{k: j[k] for k in ("id", "skill", "model", "status", "error")} for j in kora.store.turn_jobs(tid)]
        return {"conversation": t["conversation"], "turn": tid, "status": t["status"], "answer": t["answer"], "jobs": jobs}

    @app.get("/api/turns/{tid}")
    def turn(tid: int, me: Identity = Depends(ident)):
        return turn_view(tid, me)

    @app.get("/api/status")
    def status():
        return kora.status()

    @app.get("/api/approvals")
    def approvals(me: Identity = Depends(ident)):
        rows = kora.store.q("SELECT * FROM approvals WHERE status='pending' ORDER BY id")
        return [r for r in rows if me.approver or r["user"] == me.user]

    @app.post("/api/approvals/{aid}/{decision}")
    def decide(aid: int, decision: str, me: Identity = Depends(ident)):
        if not me.approver:
            raise HTTPException(403, "only roles with approver: true may decide")
        if decision == "approve":
            try:
                return {"applied": gateway.apply_approval(kora.store, aid, me.user)}
            except gateway.GatewayError as e:
                raise HTTPException(409, str(e))
        if decision == "reject":
            kora.store.x("UPDATE approvals SET status='rejected', decided_by=?, decided=? WHERE id=? AND status='pending'",
                         (me.user, time.time(), aid))
            kora.store.audit(user=me.user, job=None, skill=None, kind="approval.rejected", approval=aid)
            return {"rejected": aid}
        raise HTTPException(400, "decision must be approve or reject")

    @app.get("/api/audit")
    def audit(limit: int = 100, me: Identity = Depends(ident)):
        if not me.approver:
            raise HTTPException(403, "audit log is for approvers")
        return kora.store.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(limit, 1000),))

    @app.get("/api/dev-users")
    def dev_users():
        return list(kora.cfg.dev_users) if kora.access.mode == "dev" else []

    return app


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    uvicorn.run(create_app(), host=os.environ.get("KORA_HOST", "0.0.0.0"), port=int(os.environ.get("KORA_PORT", "8080")))
