"""HTTP API and monitor. Front ends (chat, MCP, CLI, any system that can call REST) talk to KORA only here.

Two layers:
  /v1/...   stable REST API for systems that can only call an API (chat assistants, low-code tools,
            workflow engines, ticket systems). Clean OpenAPI at /openapi.json, API key or bearer token.
  /api/...  internal API used by the monitor, the CLI and the MCP server.
"""
from __future__ import annotations
import logging, os, time
from pathlib import Path
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Security
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import APIKeyHeader, HTTPBearer
from pydantic import BaseModel, Field
from fastapi.responses import FileResponse

from . import config, gateway
from .access import AccessDenied, Identity
from .runtime import Kora
from . import __version__ as VERSION

MONITOR = Path(__file__).parent / "monitor" / "index.html"


# Models of the /v1 REST API (module level, so the OpenAPI schema can resolve them)
class AskIn(BaseModel):
    question: str = Field(..., description="The request in plain language. Several questions in one text are fine.",
                          examples=["Show me the stock and the sales figures for August 1996."])
    conversation_id: int | None = Field(None, description="Continue an earlier conversation for follow-up questions.")
    timeout_seconds: int = Field(120, ge=0, le=300, description="How long to wait for the answer. 0 returns at once.")


class JobOut(BaseModel):
    skill: str
    status: str = Field(..., description="waiting, running, done, empty, rejected or failed")
    error: str | None = None


class AskOut(BaseModel):
    answer: str | None = Field(None, description="The answer, once status is answered.")
    status: str = Field(..., description="planning, working, answered or failed. If not answered, poll GET /v1/answers/{turn_id}.")
    conversation_id: int
    turn_id: int
    jobs: list[JobOut]
    pending_approvals: list[str] = Field(default_factory=list, description="Drafts from this request that wait for a human.")


class SkillOut(BaseModel):
    name: str
    description: str
    permission: str


def create_app(kora: Kora | None = None, start: bool = True) -> FastAPI:
    kora = kora or Kora(config.load())
    public = os.environ.get("KORA_PUBLIC_URL")
    app = FastAPI(
        title="KORA", version=VERSION,
        description=("Ask KORA, the orchestrator of a company's AI workers. A question is split into jobs that run "
                     "in parallel under the caller's roles; the answer comes back as one text. Drafts with outside "
                     "effect (quotes, mails, orders) wait for human approval. Authenticate with the header "
                     "X-API-Key or with a bearer token."),
        servers=[{"url": public}] if public else None)
    origins = [o.strip() for o in os.environ.get("KORA_CORS_ORIGINS", "").split(",") if o.strip()]
    if origins:
        app.add_middleware(CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST"],
                           allow_headers=["Authorization", "X-API-Key", "X-KORA-On-Behalf-Of", "Content-Type"])
    app.state.kora = kora
    if start:
        kora.start()

    api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, description="API key from kora.yaml api_keys")
    bearer = HTTPBearer(auto_error=False, description="OIDC token, or the API key as bearer")

    def ident(authorization: str | None = Header(None, include_in_schema=False),
              x_kora_user: str | None = Header(None, include_in_schema=False),
              x_api_key: str | None = Security(api_key_header),
              _bearer=Security(bearer),
              x_kora_on_behalf_of: str | None = Header(None, description="Only for trusted API keys: the person the request is for")) -> Identity:
        try:
            return kora.access.authenticate(authorization, x_kora_user, x_api_key, x_kora_on_behalf_of)
        except AccessDenied as e:
            raise HTTPException(401 if "unknown API key" in str(e) or "missing" in str(e) or "dev mode" in str(e) or "invalid token" in str(e) else 403, str(e))

    @app.get("/", include_in_schema=False)
    def monitor():
        return FileResponse(MONITOR)

    # ------------------------------------------------------------------ /v1: REST for API-only systems



    def v1_view(tid: int, me: Identity) -> AskOut:
        t = turn_view(tid, me)
        pend = kora.store.q("SELECT a.summary FROM approvals a JOIN jobs j ON j.id=a.job WHERE j.turn=? AND a.status='pending'", (tid,))
        return AskOut(answer=t["answer"], status=t["status"], conversation_id=t["conversation"], turn_id=tid,
                      jobs=[JobOut(skill=j["skill"], status=j["status"], error=j["error"]) for j in t["jobs"]],
                      pending_approvals=[p["summary"] for p in pend])

    @app.post("/v1/ask", response_model=AskOut, operation_id="askKora", tags=["v1"],
              summary="Ask KORA a question or give it a task",
              description="KORA checks the caller's roles, splits the request into jobs, runs them in parallel and "
                          "returns one answer. Refused parts are named in the answer.")
    def v1_ask(body: AskIn, me: Identity = Depends(ident)):
        try:
            ref = kora.ask(me, body.question.strip(), body.conversation_id)
        except AccessDenied as e:
            raise HTTPException(403, str(e))
        end = time.time() + body.timeout_seconds
        while body.timeout_seconds and time.time() < end:
            if kora.store.turn(ref["turn"])["status"] in ("answered", "failed"):
                break
            time.sleep(0.4)
        return v1_view(ref["turn"], me)

    @app.get("/v1/answers/{turn_id}", response_model=AskOut, operation_id="getAnswer", tags=["v1"],
             summary="Fetch the answer of an earlier request")
    def v1_answer(turn_id: int, me: Identity = Depends(ident)):
        return v1_view(turn_id, me)


    @app.get("/v1/skills", response_model=list[SkillOut], operation_id="listMySkills", tags=["v1"],
             summary="What the caller may ask KORA to do")
    def v1_skills(me: Identity = Depends(ident)):
        allowed = kora.access.skills_for_roles(me.roles)
        return [SkillOut(name=s.name, description=s.description, permission=s.permission)
                for n, s in sorted(kora.skills.items()) if n in allowed]

    @app.get("/v1/health", operation_id="health", tags=["v1"], summary="Liveness check, no authentication")
    def v1_health():
        return {"ok": True, "version": VERSION}

    # ------------------------------------------------------------------ /api: monitor, CLI, MCP
    @app.get("/api/whoami", tags=["internal"])
    def whoami(me: Identity = Depends(ident)):
        return {"user": me.user, "groups": me.groups, "roles": me.roles, "scope": me.scope, "approver": me.approver,
                "skills": sorted(kora.access.skills_for_roles(me.roles))}

    @app.post("/api/ask", tags=["internal"])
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

    @app.get("/api/turns/{tid}", tags=["internal"])
    def turn(tid: int, me: Identity = Depends(ident)):
        return turn_view(tid, me)

    @app.get("/api/status", tags=["internal"])
    def status():
        return kora.status()

    @app.get("/api/approvals", tags=["internal"])
    def approvals(me: Identity = Depends(ident)):
        rows = kora.store.q("SELECT * FROM approvals WHERE status='pending' ORDER BY id")
        return [r for r in rows if me.approver or r["user"] == me.user]

    @app.post("/api/approvals/{aid}/{decision}", tags=["internal"])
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

    @app.get("/api/audit", tags=["internal"])
    def audit(limit: int = 100, me: Identity = Depends(ident)):
        if not me.approver:
            raise HTTPException(403, "audit log is for approvers")
        return kora.store.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(limit, 1000),))

    @app.get("/api/dev-users", tags=["internal"])
    def dev_users():
        return list(kora.cfg.dev_users) if kora.access.mode == "dev" else []

    return app


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    uvicorn.run(create_app(), host=os.environ.get("KORA_HOST", "0.0.0.0"), port=int(os.environ.get("KORA_PORT", "8080")))
