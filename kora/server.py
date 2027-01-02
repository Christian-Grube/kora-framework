"""HTTP API and monitor. Front ends (chat, MCP, CLI, any system that can call REST) talk to KORA only here.

Two layers:
  /v1/...   stable REST API for systems that can only call an API (chat assistants, low-code tools,
            workflow engines, ticket systems). Clean OpenAPI at /openapi.json, API key or bearer token.
  /api/...  internal API used by the monitor, the CLI and the MCP server.
"""
from __future__ import annotations
import asyncio, hmac, json, logging, math, os, time
from pathlib import Path
from urllib.parse import urlparse
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request, Response, Security, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import APIKeyHeader, HTTPBearer
from pydantic import BaseModel, Field
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool

from . import config, gateway
from . import watch as watch_mod
from typing import Annotated

from . import skillbench
from . import views as views_mod
from .access import AccessDenied, Identity
from .health import BudgetReached
from .runtime import Kora
from .store import scrub
from . import __version__ as VERSION

MONITOR = Path(__file__).parent / "monitor" / "index.html"
MAX_TEXT = 20_000                    # characters per question, as for A2A messages
VIEWS_PER_MINUTE = int(os.environ.get("KORA_VIEWS_PER_MINUTE", "240"))   # clicks in lists and forms, per person
MAX_ID = 2**63 - 1                   # ids beyond this do not exist in any supported database
MAX_BODY = int(os.environ.get("KORA_MAX_BODY", str(1024 * 1024)))  # bytes per request body (question plus context)
ASSETS = {"kora.css": "text/css; charset=utf-8", "kora.js": "text/javascript; charset=utf-8",
          "i18n.js": "text/javascript; charset=utf-8"}   # the dashboard's own files


class ChunkedLimit:
    """ASGI middleware: a request body sent without Content-Length (chunked) is cut off with 413 once it grows
    beyond MAX_BODY, before the application has read it all."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or any(k == b"content-length" for k, _ in scope.get("headers", [])):
            return await self.app(scope, receive, send)
        chunks, size, more = [], 0, True
        while more:
            msg = await receive()
            if msg["type"] != "http.request":
                return
            chunks.append(msg.get("body", b"")); size += len(chunks[-1]); more = msg.get("more_body", False)
            if size > MAX_BODY:
                body = json.dumps({"detail": f"request body larger than {MAX_BODY} bytes"}).encode()
                await send({"type": "http.response.start", "status": 413,
                            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return
        data, sent = b"".join(chunks), False

        async def replay():
            nonlocal sent
            if sent:
                return await receive()
            sent = True
            return {"type": "http.request", "body": data, "more_body": False}
        await self.app(scope, replay, send)


# Models of the /v1 REST API (module level, so the OpenAPI schema can resolve them)
class AskIn(BaseModel):
    question: str = Field(..., description=f"The request in plain language. Several questions in one text are fine. "
                                           f"Up to {MAX_TEXT} characters.",
                          examples=["Show me the stock and the sales figures for August 1996."])
    conversation_id: int | None = Field(None, ge=1, le=MAX_ID, description="Groups requests that belong together and checks that the conversation is yours. It carries no memory: KORA keeps no content, so send the earlier messages that matter in context.")
    timeout_seconds: int = Field(120, ge=0, le=300, description="How long to wait for the answer. 0 returns at once.")
    context: list[dict] | None = Field(None, description="Earlier messages to consider, oldest first: "
                                       "[{\"role\": \"user\"|\"kora\", \"text\": \"...\"}], at most 20. KORA does not "
                                       "keep conversations (privacy mode): the caller keeps them and sends what matters.")


MAX_CONTEXT = 20


def clean_context(raw) -> list[dict] | None:
    """The caller's context, checked: a list of at most 20 messages with role user or kora and text."""
    if raw in (None, []):
        return None
    if not isinstance(raw, list) or len(raw) > MAX_CONTEXT:
        raise HTTPException(422, f"context must be a list of at most {MAX_CONTEXT} messages")
    out = []
    for m in raw:
        if not isinstance(m, dict) or not isinstance(m.get("text"), str) or m.get("role") not in ("user", "kora", "assistant", "kora_local"):
            raise HTTPException(422, "each context message needs role (user, kora or kora_local) and text")
        if len(m["text"]) > MAX_TEXT:
            raise HTTPException(413, f"a context message is longer than {MAX_TEXT} characters")
        # 1.35: kora_local marks an answer that came with local_only: true; it reaches no cloud model
        out.append({"role": m["role"] if m["role"] in ("user", "kora_local") else "kora", "text": m["text"]})
    return out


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
    local_only: bool = Field(False, description="The answer draws on data of a skill that keeps its data on local models. "
                             "Do not hand it to a cloud model; send it back as context with role kora_local.")
    views: list[dict] = Field(default_factory=list, description="Lists, records and forms KORA shows with the answer (1.36). "
                              "Each names skill, command and kind; open it with POST /v1/views/open or send a form with "
                              "POST /v1/views/submit. A view carries no rows: its content is read when it is opened. "
                              "A report page (1.42, kind report) carries its content: title, subtitle and parts (figures, "
                              "table, bars, text) as data to draw.")


class ViewIn(BaseModel):
    skill: str = Field(..., max_length=200)
    command: str = Field(..., max_length=200, description="Gateway command with a view, e.g. shop.orders.list")
    args: dict = Field(default_factory=dict, description="The command's own parameters, e.g. the id of a record.")
    filters: list = Field(default_factory=list, description="Lists: entries [column, op, value]; op is eq, contains, min or max.")
    sort: str | None = Field(None, max_length=80, description="Lists: a column, with a leading minus for descending.")
    offset: int = Field(0, ge=0, le=10_000_000)
    limit: int | None = Field(None, ge=1, le=200)
    values: dict = Field(default_factory=dict, description="Forms: the values the person entered.")
    text: str | None = Field(None, max_length=500, description="Lists: a sentence to turn into filters and sorting.")


class SkillOut(BaseModel):
    name: str
    description: str
    permission: str


class ApprovalOut(BaseModel):
    id: int
    status: str = Field(..., description="pending, applied or rejected")
    summary: str = Field(..., description="What would happen, in one line, e.g. 'Quote Q-1996-0042 to Bayside High, 2,988.00 $'.")
    action: str = Field(..., description="Gateway command that runs on approval, e.g. quote.draft")
    requested_by: str = Field(..., description="Person (or technical identity) whose request produced the draft")
    job: int | None = None
    created: float = Field(..., description="Unix time")
    decided_by: str | None = None
    decided: float | None = None
    note: str | None = Field(None, description="Comment on the approval or reason for the rejection")
    warning: str | None = Field(None, description="Set when the guard found manipulated text in the data this draft was based on. Show it to the approver.")
    details: dict | None = Field(None, description="The full draft as the gateway will apply it")
    result: dict | list | str | None = Field(None, description="What the system returned when the draft was applied")


class SkillTextIn(BaseModel):
    name: str = Field(..., max_length=40, description="Name of the skill: lower case letters, digits and hyphens.")
    content: str | None = Field(None, max_length=40_000, description="The full SKILL.md text: YAML front matter between two --- lines, then the instruction.")
    note: str | None = Field(None, max_length=2000, description="Why: what the second person should know before releasing it.")
    action: str = Field("save", description="save (new or changed skill) or remove (take the library version back)")


class CasesIn(BaseModel):
    content: str | None = Field(..., max_length=40_000, description="The test cases as YAML; null takes back the cases written "
                                                                    "in the dashboard, and a cases.yaml file applies again.")


class BenchIn(BaseModel):
    models: list[Annotated[str, Field(pattern=skillbench.MODEL_NAME)]] | None = Field(
        None, max_length=12, description="Model aliases to compare; default: every model that is reachable.")
    judge: str | None = Field(None, pattern=skillbench.MODEL_NAME, description="The model that grades the runs; default: the orchestrator's model.")
    no_judge: bool = Field(False, description="Fixed rules only: no model grades the runs.")


class RatingsIn(BaseModel):
    ratings: list[dict] = Field(..., max_length=500, description="[{case, label, rating}] with rating 1 to 5, for the answers "
                                                                 "of getBenchAnswers.")


class ModelIn(BaseModel):
    model: str = Field(..., pattern=skillbench.MODEL_NAME, description="A model of the last comparison.")


class DecisionIn(BaseModel):
    note: str | None = Field(None, max_length=2000, description="Optional comment; for a rejection, the reason.")


class BatchIn(BaseModel):
    ids: list[int] = Field(..., min_length=2, max_length=200, description="Drafts of one command, to decide together.")
    decision: str = Field(..., description="approve or reject")
    note: str | None = Field(None, max_length=2000, description="Optional comment; for a rejection, the reason.")


class ScheduleOut(BaseModel):
    entry: int = Field(..., description="Number of the entry in kora.yaml, from 1")
    skill: str
    cron: str
    task: str
    paused: bool
    paused_by: str | None = None
    next_run: float | None = Field(None, description="Unix time of the next run; empty while paused")
    last_run: float | None = None
    last_job: int | None = None
    last_status: str | None = Field(None, description="Status of the last job: done, empty (pre-check found nothing), failed ...")
    forecast: dict | None = Field(None, description="What the entry is likely to take in 30 days, from its runs of the last 30 days: "
                                  "runs, working (runs that find work), per_run and month (in currency, empty without prices), tokens, early "
                                  "(a first estimate) and less_often (the same for half and a quarter of the runs). Empty before the first run.")


log = logging.getLogger("kora.server")


class _NoMessages(logging.Filter):
    """Privacy mode: an unexpected error is logged with its kind and the code path, without its message. The
    message of an exception can quote what somebody asked."""

    def filter(self, record: logging.LogRecord) -> bool:
        from .vault import private_mode
        if record.exc_info and record.exc_info[0] is not None and private_mode():
            import traceback
            kind, _, tb = record.exc_info
            record.msg = f"{record.getMessage()}\n{''.join(traceback.format_tb(tb))}{kind.__name__} (message not logged: privacy mode)"
            record.args, record.exc_info, record.exc_text = None, None, None
        return True


def _decide_status(e: Exception) -> int:
    """HTTP status for a decision that could not be carried out. In every case the draft stays as it was."""
    if isinstance(e, gateway.GatewayUnavailable):
        return 503
    if isinstance(e, gateway.ApplyFailed):
        return 502
    if "decision must" in str(e):
        return 400
    return 409                                      # not pending, four-eyes, sign-in required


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
    if not any(isinstance(f, _NoMessages) for f in logging.getLogger("uvicorn.error").filters):
        logging.getLogger("uvicorn.error").addFilter(_NoMessages())

    @app.middleware("http")
    async def body_limit(request: Request, call_next):
        """Refuse oversized bodies before they are read: a question is text, never megabytes."""
        n = request.headers.get("content-length")
        if request.method in ("POST", "PUT", "PATCH") and n and (not n.isdigit() or int(n) > MAX_BODY):
            return JSONResponse({"detail": f"request body larger than {MAX_BODY} bytes"}, status_code=413)
        return await call_next(request)
    app.add_middleware(ChunkedLimit)               # bodies without a length are counted while they are read

    @app.middleware("http")
    async def response_headers(request: Request, call_next):
        """No sniffing, no framing, no referrer; the monitor pages load nothing from other origins."""
        r = await call_next(request)
        r.headers.setdefault("X-Content-Type-Options", "nosniff")
        r.headers.setdefault("X-Frame-Options", "DENY")
        r.headers.setdefault("Referrer-Policy", "no-referrer")
        if request.url.path in ("/", "/connections"):   # the dashboard: its own script and style files, nothing inline
            r.headers.setdefault("Content-Security-Policy",
                                 "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                                 "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            r.headers.setdefault("Cache-Control", "no-store")
        if request.url.path.startswith(("/auth/", "/v1/admin/users", "/v1/admin/connections", "/v1/admin/knowledge", "/v1/admin/roles", "/v1/setup")):     # sessions, one-time passwords: never cached
            r.headers["Cache-Control"] = "no-store"
        return r

    # ------------------------------------------------------------------ requests per person and minute
    ASKS_PER_MINUTE = int(os.environ.get("KORA_ASKS_PER_MINUTE", "60"))
    asked: dict[str, list[float]] = {}

    def count_ask(me: Identity, limit: int = 0, door: str = "ask") -> None:
        """One person (or technical identity) may not fill the queue alone. Per instance, in memory.
        KORA_ASKS_PER_MINUTE=0 switches it off."""
        limit = limit or ASKS_PER_MINUTE
        if limit <= 0:
            return
        now, key = time.time(), f"{door}:{me.user}"
        recent = [t for t in asked.get(key, []) if t > now - 60]
        if len(recent) >= limit:
            asked[key] = recent
            raise HTTPException(429, "too many requests, try again in a minute", headers={"Retry-After": "60"})
        if len(asked) > 10_000:                              # forget people who have been quiet for a minute
            for u in [u for u, ts in asked.items() if not ts or ts[-1] <= now - 60]:
                del asked[u]
        asked[key] = recent + [now]

    @app.exception_handler(OverflowError)
    async def too_big_number(request: Request, exc: OverflowError):
        return JSONResponse({"detail": "not found"}, status_code=404)   # an id no database can hold does not exist

    @app.exception_handler(RequestValidationError)
    async def not_valid(request: Request, exc: RequestValidationError):
        """Where a request is wrong and why, never what it said: the usual answer repeats the input, which is
        content (and cannot be written as JSON at all when it holds a number like 1e400)."""
        errors = [{"type": str(e.get("type", "")), "loc": [x if isinstance(x, (str, int)) else str(x) for x in e.get("loc", ())],
                   "msg": str(e.get("msg", ""))} for e in exc.errors()]
        return JSONResponse({"detail": errors}, status_code=422)

    @app.exception_handler(RecursionError)
    async def too_deep(request: Request, exc: RecursionError):
        return JSONResponse({"detail": "the request is nested too deeply"}, status_code=400)

    @app.exception_handler(Exception)
    async def unexpected(request: Request, exc: Exception):
        """The last resort. It answers outside the middleware above, so it sets the headers itself; the log gets the
        kind of error and the place, not the message, which can quote what was asked."""
        tb = exc.__traceback__
        while tb and tb.tb_next:
            tb = tb.tb_next
        where = f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}" if tb else "?"
        log.error("unexpected %s in %s %s at %s", type(exc).__name__, request.method, request.url.path, where)
        return JSONResponse({"detail": "internal error"}, status_code=500,
                            headers={"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"})
    if start:
        kora.start()

    api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False, description="API key from kora.yaml api_keys")
    bearer = HTTPBearer(auto_error=False, description="OIDC token, or the API key as bearer")

    # ------------------------------------------------------------------ sign-in to KORA itself (auth.mode: local)
    from .accounts import AccountError
    COOKIE, COOKIE_HTTP = "__Host-kora", "kora"      # the first only exists over HTTPS and cannot be set by another host
    DEVICE = "-device"                               # a second cookie: this browser signed in to the account before
    FORWARDED = ("x-forwarded-for", "x-forwarded-proto", "x-forwarded-host", "forwarded", "x-real-ip", "via")
    public_host = urlparse(public).netloc.lower() if public else ""
    warned = []

    def over_https(request: Request) -> bool:
        """Only what the server itself knows: TLS on its own socket, or X-Forwarded-Proto from a proxy named in
        KORA_TRUSTED_PROXIES. A header anybody can send says nothing."""
        return request.url.scheme == "https"

    def same_origin(request: Request) -> None:
        """Refuse what another site made the browser send. The cookie is SameSite=Strict already; this is the second lock."""
        site = request.headers.get("sec-fetch-site")
        origin = request.headers.get("origin")
        host = public_host or request.headers.get("host", "").lower()        # with KORA_PUBLIC_URL that address alone counts
        if (site and site not in ("same-origin", "none")) or (origin and urlparse(origin).netloc.lower() != host):
            raise HTTPException(403, "this request came from another site")

    def cookie(request: Request, name: str) -> str | None:
        """The cookie with exactly this name. Read from the header as it came: a name that only looks like it after
        tidying up does not count, and neither does a name that is there twice."""
        found = [v for line in request.headers.getlist("cookie") for part in line.split(";")
                 for k, _, v in [part.strip(" \t").partition("=")] if k == name]
        return found[0] if len(found) == 1 else None

    def session_of(request: Request):
        token = cookie(request, COOKIE if over_https(request) else COOKIE_HTTP)
        return kora.accounts.session(token) if token and kora.accounts is not None else None

    def signed_in(request: Request, limited: tuple = ()) -> tuple[Identity, dict]:
        """The person of the session cookie. A request that changes something must carry the token of the session
        in a header, which a page of another site can neither read nor send."""
        try:
            found = session_of(request)
        except AccessDenied as e:
            raise HTTPException(403, str(e))
        if found is None:
            raise HTTPException(401, "sign in first")
        me, s = found
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            same_origin(request)
            if not hmac.compare_digest(request.headers.get("x-kora-csrf", "").encode(), s["csrf"].encode()):
                raise HTTPException(403, "the request does not carry the token of this session; reload the page")
        if s["limited"] and s["limited"] not in limited:
            raise HTTPException(403, {"password": "change your temporary password first",   # nosec B105: a message, no password
                                      "mfa": "set up your authenticator app first"}[s["limited"]])
        request.state.session = s
        return me, s

    def ident(request: Request,
              authorization: str | None = Header(None, include_in_schema=False),
              x_kora_user: str | None = Header(None, include_in_schema=False),
              x_api_key: str | None = Security(api_key_header),
              _bearer=Security(bearer),
              x_kora_on_behalf_of: str | None = Header(None, description="Only for trusted API keys: the person the request is for")) -> Identity:
        if kora.accounts is not None and not x_api_key and not authorization:
            return signed_in(request)[0]
        try:
            return kora.access.authenticate(authorization, x_kora_user, x_api_key, x_kora_on_behalf_of)
        except AccessDenied as e:
            raise HTTPException(401 if "unknown API key" in str(e) or "missing" in str(e) or "dev mode" in str(e) or "invalid token" in str(e) else 403, str(e))

    def accounts():
        if kora.accounts is None:
            raise HTTPException(404, "this KORA does not keep its own users (auth.mode is not local)")
        return kora.accounts

    def acc(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except AccountError as e:
            raise HTTPException(e.status, {"message": str(e), "need": e.need} if e.need else str(e))
        except AccessDenied as e:
            raise HTTPException(403, str(e))

    def fields(body, *names) -> list:
        if not isinstance(body, dict):
            raise HTTPException(422, "the body must be a JSON object")
        return [body.get(n) for n in names]

    def address(request: Request) -> str:
        """Where a sign-in attempt comes from. Behind a proxy that is the proxy, unless KORA_TRUSTED_PROXIES names it."""
        return request.client.host if request.client else "?"

    def may_sign_in(request: Request) -> None:
        """A password travels over HTTPS, or stays on this machine."""
        peer = address(request)
        sent = [x.strip() for x in request.headers.get("x-forwarded-for", "").split(",") if x.strip()]
        if sent and peer not in sent and not warned:        # said once: the person at the sign-in page sees only a refusal
            warned.append(1)
            log.warning("requests reach KORA through a proxy it does not trust (%s): sign-in attempts of all people are "
                        "counted as one address, and HTTPS at the proxy is not seen. Set KORA_TRUSTED_PROXIES to the "
                        "address or network of the proxy.", peer)
        same_origin(request)
        local = request.url.hostname in ("localhost", "127.0.0.1", "::1") and not any(h in request.headers for h in FORWARDED)
        if not over_https(request) and not local and not accounts().allow_http:
            raise HTTPException(400, "signing in needs HTTPS. Behind a reverse proxy that ends TLS, name the proxy in "
                                     "KORA_TRUSTED_PROXIES and let it send X-Forwarded-Proto: https. "
                                     "For a closed network, auth.allow_http: true in kora.yaml allows plain HTTP.")

    def device_of(request: Request) -> str | None:
        return cookie(request, (COOKIE if over_https(request) else COOKIE_HTTP) + DEVICE)

    def keep(request: Request, response: Response, s: dict) -> None:
        secure = over_https(request)
        response.set_cookie(COOKIE if secure else COOKIE_HTTP, s["token"], max_age=int(accounts().session_hours * 3600),
                            httponly=True, secure=secure, samesite="strict", path="/")
        if s.get("device"):                          # opens nothing by itself, see Accounts.login
            response.set_cookie((COOKIE if secure else COOKIE_HTTP) + DEVICE, s["device"], max_age=180 * 86400,
                                httponly=True, secure=secure, samesite="strict", path="/")

    def forget(request: Request, response: Response) -> None:
        secure = over_https(request)
        response.delete_cookie(COOKIE if secure else COOKIE_HTTP, path="/", httponly=True, secure=secure, samesite="strict")

    @app.get("/auth/mode", include_in_schema=False)
    def auth_mode():
        """What the sign-in page needs before anybody is signed in. Nothing about who has an account."""
        a = kora.accounts
        return {"mode": kora.access.mode, "setup": bool(a and a.setup_open()), "password_min": a.password_min if a else None,
                "mfa": a.mfa if a else None, "assistant": kora.cfg.setup == "assistant"}

    @app.post("/auth/setup", include_in_schema=False)
    def auth_setup(request: Request, response: Response, body: dict = Body(...)):
        code, user, password = fields(body, "code", "user", "password")
        may_sign_in(request)
        acc(accounts().setup, code, user, password, address=address(request))
        s = acc(accounts().login, user, password, address=address(request), device=device_of(request))
        keep(request, response, s)
        return {"user": s["user"], "limited": s["limited"], "csrf": s["csrf"]}

    @app.post("/auth/login", include_in_schema=False)
    def auth_login(request: Request, response: Response, body: dict = Body(...)):
        user, password, code = fields(body, "user", "password", "code")
        may_sign_in(request)
        s = acc(accounts().login, user, password, code, address=address(request), device=device_of(request))
        keep(request, response, s)
        return {"user": s["user"], "limited": s["limited"], "csrf": s["csrf"]}

    @app.get("/auth/session", include_in_schema=False)
    def auth_session(request: Request):
        me, s = signed_in(request, limited=("password", "mfa"))
        return accounts().me(me.user, s)

    @app.post("/auth/logout", include_in_schema=False)
    def auth_logout(request: Request, response: Response, body: dict = Body(default={})):
        signed_in(request, limited=("password", "mfa"))
        accounts().logout(cookie(request, COOKIE if over_https(request) else COOKIE_HTTP), everywhere=fields(body, "everywhere")[0] is True)
        forget(request, response)
        return {"ok": True}

    @app.post("/auth/password", include_in_schema=False)
    def auth_password(request: Request, response: Response, body: dict = Body(...)):
        me, s = signed_in(request, limited=("password", "mfa"))
        old, new = fields(body, "old", "new")
        out = acc(accounts().change_password, me.user, old, new, s)
        keep(request, response, out)
        return {"limited": out["limited"], "csrf": out["csrf"]}

    @app.post("/auth/mfa/begin", include_in_schema=False)
    def auth_mfa_begin(request: Request, body: dict = Body(...)):
        me, _ = signed_in(request, limited=("mfa",))
        return acc(accounts().mfa_begin, me.user, fields(body, "password")[0])

    @app.post("/auth/mfa/confirm", include_in_schema=False)
    def auth_mfa_confirm(request: Request, body: dict = Body(...)):
        me, s = signed_in(request, limited=("mfa",))
        return acc(accounts().mfa_confirm, me.user, fields(body, "code")[0], s)

    @app.post("/auth/mfa/disable", include_in_schema=False)
    def auth_mfa_disable(request: Request, body: dict = Body(...)):
        me, _ = signed_in(request)
        acc(accounts().mfa_disable, me.user, fields(body, "password")[0])
        return {"ok": True}

    @app.post("/auth/tokens", include_in_schema=False)
    def auth_token_create(request: Request, body: dict = Body(...)):
        me, _ = signed_in(request)
        name, days = fields(body, "name", "days")
        return acc(accounts().token_create, me.user, name, days)

    @app.post("/auth/tokens/{token_id}/revoke", include_in_schema=False)
    def auth_token_revoke(token_id: int, request: Request):
        me, _ = signed_in(request)
        acc(accounts().token_revoke, me.user, token_id)
        return {"ok": True}

    @app.get("/", include_in_schema=False)
    def monitor():
        return FileResponse(MONITOR)

    # ------------------------------------------------------------------ /v1: REST for API-only systems



    async def wait_for_turn(tid: int, seconds: float):
        """Wait for an answer without holding a server thread: the request sleeps in the event loop and only
        the short status reads use a thread. Thousands of callers can wait at once."""
        end = time.time() + min(max(seconds, 0), 300)
        while seconds and time.time() < end:
            t = await run_in_threadpool(kora.store.turn, tid)
            if t["status"] in ("answered", "failed"):
                return
            await asyncio.sleep(0.4)

    def check_question(text) -> str:
        if not isinstance(text, str):
            raise HTTPException(422, "the question must be text")
        text = text.strip()
        if not text:
            raise HTTPException(400, "the question is empty")
        if len(text) > MAX_TEXT:
            raise HTTPException(413, f"the question is longer than {MAX_TEXT} characters")
        return text

    def ask_refused(e: AccessDenied) -> HTTPException:
        if "conversation" in str(e):                  # someone else's conversation looks like no conversation at all
            return HTTPException(404, "no such conversation")
        return HTTPException(403, str(e))

    def v1_view(tid: int, me: Identity) -> AskOut:
        t = turn_view(tid, me)
        pend = kora.store.q("SELECT a.id, a.summary FROM approvals a JOIN jobs j ON j.id=a.job WHERE j.turn=? AND a.status='pending'", (tid,))
        ids = [j["id"] for j in t["jobs"] if j.get("id")]
        if ids:                                       # a draft that already waited and was not created a second time
            seen = {p["id"] for p in pend}
            for r in kora.store.q(f"SELECT detail FROM audit WHERE kind='gateway.draft_exists' AND job IN ({','.join('?' * len(ids))})", tuple(ids)):
                a = kora.store.approval((json.loads(r["detail"] or "{}")).get("approval") or 0)
                if a and a["status"] == "pending" and a["user"] == me.user and a["id"] not in seen:
                    seen.add(a["id"]); pend.append({"id": a["id"], "summary": a["summary"]})
        return AskOut(answer=t["answer"], status=t["status"], conversation_id=t["conversation"], turn_id=tid,
                      jobs=[JobOut(skill=j["skill"], status=j["status"], error=j["error"]) for j in t["jobs"]],
                      pending_approvals=[p["summary"] for p in pend], local_only=t["local_only"], views=t["views"])

    @app.post("/v1/ask", response_model=AskOut, operation_id="askKora", tags=["v1"],
              summary="Ask KORA a question or give it a task",
              description="KORA checks the caller's roles, splits the request into jobs, runs them in parallel and "
                          "returns one answer. Refused parts are named in the answer.")
    async def v1_ask(body: AskIn, me: Identity = Depends(ident)):
        question = check_question(body.question)
        count_ask(me)
        try:
            ref = await run_in_threadpool(kora.ask, me, question, body.conversation_id, True,
                                          clean_context(body.context))
        except AccessDenied as e:
            raise ask_refused(e)
        except BudgetReached as e:
            raise HTTPException(402, str(e))
        await wait_for_turn(ref["turn"], body.timeout_seconds)
        return await run_in_threadpool(v1_view, ref["turn"], me)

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

    # ------------------------------------------------------------------ /v1 views (1.36): lists, records, forms
    def view_call(me: Identity, fn, *a):
        """Run one view call for the person. The answers name what is wrong, never what a system said in detail."""
        count_ask(me, VIEWS_PER_MINUTE, "view")
        try:
            return fn(kora, me, *a)
        except views_mod.ViewError as e:
            raise HTTPException(e.status, {"message": str(e), "problems": e.problems} if e.problems else str(e))
        except AccessDenied as e:
            raise HTTPException(403, str(e))
        except gateway.GatewayUnavailable as e:
            raise HTTPException(503, str(e))
        except gateway.GatewayError as e:
            raise HTTPException(409, str(e))
        except Exception as e:                          # the target system failed: its words stay in the audit
            log.warning("view: %s failed with %s", a[1] if len(a) > 1 else "?", type(e).__name__)
            raise HTTPException(502, "the system behind this view did not answer as expected")

    @app.get("/v1/views", operation_id="listViews", tags=["views"],
             summary="The lists and forms the caller can open directly, from the skills their roles include")
    def v1_views(me: Identity = Depends(ident)):
        return views_mod.available(kora, me)

    @app.post("/v1/views/describe", operation_id="describeView", tags=["views"],
              summary="Columns of a list, fields of a record or of a form. No data")
    def v1_view_describe(body: ViewIn, me: Identity = Depends(ident)):
        return view_call(me, views_mod.describe_for, body.skill, body.command)

    @app.post("/v1/views/open", operation_id="openView", tags=["views"],
              summary="One page of a list, or one record, read for the caller",
              description="No model takes part. KORA checks the caller's roles, the skill's commands and the query, "
                          "the gateway reads with the caller's data scope, and the call is written to the audit log.")
    def v1_view_open(body: ViewIn, me: Identity = Depends(ident)):
        q = {"filters": body.filters, "sort": body.sort, "offset": body.offset,
             **({"limit": body.limit} if body.limit else {})}
        return view_call(me, views_mod.open_view, body.skill, body.command, body.args, q)

    @app.post("/v1/views/submit", operation_id="submitForm", tags=["views"],
              summary="Send a form: the values are checked and become a draft that waits for approval",
              description="No model reads or changes the values. 422 names the fields that are missing or wrong.")
    def v1_view_submit(body: ViewIn, me: Identity = Depends(ident)):
        return view_call(me, views_mod.submit, body.skill, body.command, body.values)

    @app.post("/v1/views/query", operation_id="queryFromSentence", tags=["views"],
              summary="Turn a sentence into filters and sorting of a list",
              description="A small model sees the sentence and the columns, never the rows. KORA checks its answer "
                          "against the columns; what does not fit comes back as a question in unclear.")
    def v1_view_query(body: ViewIn, me: Identity = Depends(ident)):
        return view_call(me, views_mod.translate, body.skill, body.command, body.text or "",
                         {"filters": body.filters, "sort": body.sort})

    @app.get("/v1/health", operation_id="health", tags=["v1"], summary="Liveness check, no authentication")
    def v1_health():
        return {"ok": True, "version": VERSION, "installation": kora.cfg.installation or None}   # 1.34: which one answers

    # ------------------------------------------------------------------ /v1 approvals: the approval gate for other apps
    def approval_out(a: dict, result=None) -> ApprovalOut:
        v = gateway.approval_view(a)
        res = a.get("result")
        if isinstance(res, str):
            try:
                res = json.loads(res)
            except ValueError:
                pass
        return ApprovalOut(**v, details=a.get("payload"), result=result if result is not None else res)

    def sees(me: Identity, a: dict) -> bool:
        """Own drafts, and drafts this person may decide (approver: true, or approver: [skills] for those skills)."""
        return a.get("user") == me.user or kora.access.may_decide(me, a.get("skill"))

    def visible(a: dict | None, me: Identity) -> dict:
        if not a or not sees(me, a):
            raise HTTPException(404, "no such approval")
        return a

    def may_decide(a: dict, me: Identity) -> None:
        if not kora.access.may_decide(me, a.get("skill")):
            raise HTTPException(403, "only roles that approve drafts may decide" if not me.approver else
                                f"your roles approve drafts of {', '.join(me.approves or [])} only")

    @app.get("/v1/approvals", response_model=list[ApprovalOut], operation_id="listApprovals", tags=["approvals"],
             summary="Drafts that wait for a human decision",
             description="Approvers see the drafts they may decide (all, or those of the skills their role names), "
                         "everyone else only drafts from their own requests. "
                         "status=applied, rejected or expired lists decided or expired drafts; status=all returns "
                         "every draft (newest first, up to limit). In privacy mode decided and expired drafts keep "
                         "their metadata only.")
    def v1_approvals(status: str = "pending", limit: int = 100, me: Identity = Depends(ident)):
        if status not in ("pending", "applied", "rejected", "expired", "all"):
            raise HTTPException(400, "status must be pending, applied, rejected, expired or all")
        where, args = ("", ()) if status == "all" else ("WHERE status=?", (status,))
        rows = kora.store.q(f"SELECT id FROM approvals {where} ORDER BY id {'ASC' if status == 'pending' else 'DESC'} LIMIT ?",
                            (*args, min(max(limit, 1), 1000)))
        out = [kora.store.approval(r["id"]) for r in rows]
        return [approval_out(a) for a in out if sees(me, a)]

    @app.get("/v1/approvals/{approval_id}", response_model=ApprovalOut, operation_id="getApproval", tags=["approvals"],
             summary="One draft with all details")
    def v1_approval(approval_id: int, me: Identity = Depends(ident)):
        return approval_out(visible(kora.store.approval(approval_id), me))

    def v1_decide(approval_id: int, decision: str, body: DecisionIn | None, me: Identity) -> ApprovalOut:
        may_decide(visible(kora.store.approval(approval_id), me), me)
        try:
            d = gateway.decide(kora.store, approval_id, me.user, decision, (body.note if body else None),
                               self_approval=bool(kora.cfg.approvals.get("self_approval")), via=me.via,
                               assertion=me.assertion)
        except gateway.GatewayError as e:
            if isinstance(e, gateway.AlreadyApplied):       # recorded as applied after all: what waits behind it goes on
                kora.after_decision(approval_id, me.assertion)
            raise HTTPException(_decide_status(e), str(e))
        kora.after_decision(approval_id, me.assertion)
        return approval_out(kora.store.approval(approval_id), d["result"])

    @app.post("/v1/approvals/{approval_id}/seen", operation_id="markDraftSeen", tags=["approvals"],
              summary="Say that you opened a draft",
              description="Your application calls it when a person opens a draft. KORA keeps who opened which draft when, "
                          "no content. It is what approving several drafts together asks for (a sample must have been "
                          "opened), and the time between opening and deciding is what shows approvals without reading.")
    def v1_seen(approval_id: int, me: Identity = Depends(ident)):
        a = visible(kora.store.approval(approval_id), me)
        if kora.access.may_decide(me, a.get("skill")):
            kora.store.mark_seen(approval_id, me.user)
        return {"seen": approval_id}

    @app.post("/v1/approvals/batch", operation_id="decideDrafts", tags=["approvals"],
              summary="Approve or reject several drafts of one command together",
              description="For many similar drafts. All must wait, belong to one command, carry no warning and come from "
                          "other people's requests. Approving needs a sample: you must have opened at least "
                          "approvals.batch.sample of them (default 2), or the share approvals.batch.share (default 10 %), "
                          "whichever is more. Each draft is then decided on its own, as if one after the other.")
    def v1_batch(body: BatchIn, me: Identity = Depends(ident)):
        if body.decision not in ("approve", "reject"):
            raise HTTPException(400, "decision must be approve or reject")
        conf = {"sample": 2, "share": 0.1, "max": 50, **((kora.cfg.approvals or {}).get("batch") or {})}
        ids = list(dict.fromkeys(body.ids))
        if not 2 <= len(ids) <= conf["max"]:
            raise HTTPException(400, f"decide from 2 to {conf['max']} drafts together (approvals.batch.max)")
        rows = []
        for i in ids:
            a = visible(kora.store.approval(i), me)
            may_decide(a, me)
            if a["status"] != "pending":
                raise HTTPException(409, f"draft #{i} does not wait any more")
            if a.get("warning"):
                raise HTTPException(409, f"draft #{i} carries a warning: decide it on its own")
            if a["user"] == me.user:
                raise HTTPException(409, f"draft #{i} comes from your own request: it needs another approver")
            rows.append(a)
        if len({(a["gateway"], a["command"]) for a in rows}) > 1:
            raise HTTPException(409, "drafts of one command only: they are decided together because they are alike")
        need = min(len(ids), max(int(conf["sample"]), math.ceil(len(ids) * float(conf["share"]))))
        opened = kora.store.seen_by(me.user, ids)
        if body.decision == "approve" and len(opened) < need:
            raise HTTPException(409, f"open at least {need} of these {len(ids)} drafts before approving them together; "
                                     f"you opened {len(opened)}")
        done, failed = [], []
        for a in rows:
            try:
                gateway.decide(kora.store, a["id"], me.user, body.decision, body.note,
                               self_approval=bool(kora.cfg.approvals.get("self_approval")), via="batch",
                               assertion=me.assertion)
                done.append(a["id"])
            except gateway.GatewayError as e:
                failed.append({"id": a["id"], "error": str(e)})
                if not isinstance(e, gateway.AlreadyApplied):
                    continue
            kora.after_decision(a["id"], me.assertion)
        kora.store.audit(user=me.user, job=None, skill=None, kind="approval.batch", decision=body.decision,
                         approvals=done, failed=[f["id"] for f in failed], opened=sorted(opened), via=me.via)
        return {"decided": done, "failed": failed, "opened": len(opened), "needed": need}

    @app.post("/v1/approvals/{approval_id}/approve", response_model=ApprovalOut, operation_id="approveDraft",
              tags=["approvals"], summary="Approve a draft; the gateway applies it at once",
              description="Needs a role with approver: true, or approver: [skills] naming the draft's skill. Under the four-eyes principle nobody approves a draft "
                          "from their own request (kora.yaml approvals.self_approval).")
    def v1_approve(approval_id: int, body: DecisionIn | None = Body(None), me: Identity = Depends(ident)):
        return v1_decide(approval_id, "approve", body, me)

    @app.post("/v1/approvals/{approval_id}/reject", response_model=ApprovalOut, operation_id="rejectDraft",
              tags=["approvals"], summary="Reject a draft; nothing is changed in any system")
    def v1_reject(approval_id: int, body: DecisionIn | None = Body(None), me: Identity = Depends(ident)):
        return v1_decide(approval_id, "reject", body, me)

    # ------------------------------------------------------------------ /v1 library: the skill library
    from .library import LibraryError

    def lib(need: str):
        def check(me: Identity = Depends(ident)) -> Identity:
            if not kora.access.library(me, need):
                raise HTTPException(403, f"needs a role with skill_library: {need}")
            return me
        return check

    def library_call(fn):
        try:
            return fn()
        except LibraryError as e:
            raise HTTPException(e.status, {"message": str(e), "problems": e.problems} if e.problems else str(e))

    @app.get("/v1/library/skills", operation_id="listLibrary", tags=["library"],
             summary="Skills: your own, or all of them with a skill_library role",
             description="Everyone gets the skills their roles include (name, description, model, permission, paused). "
                         "Roles with skill_library: view, manage or edit get every skill with commands and levels, the "
                         "roles that include it, where it comes from (file or library version), usage and open proposals.")
    def v1_library(me: Identity = Depends(ident)):
        return kora.library.listing(me)

    @app.get("/v1/library/proposals", operation_id="listSkillProposals", tags=["library"],
             summary="Open proposals for new or changed skills, with what each would change")
    def v1_proposals(me: Identity = Depends(lib("view"))):
        return kora.library.proposals(me)

    # ---- 1.39: a skill and its test cases as a form, and a first draft written by a model (skilldraft.py)
    def drafted(fn):
        from . import skilldraft
        try:
            return fn(skilldraft)
        except skilldraft.DraftError as e:
            raise HTTPException(e.status, str(e))

    @app.get("/v1/library/options", operation_id="getSkillOptions", tags=["library"],
             summary="What a skill can be made of here: models, commands of the systems, knowledge texts (needs skill_library: edit)")
    def v1_skill_options(me: Identity = Depends(lib("edit"))):
        return drafted(lambda d: d.options(kora))

    @app.post("/v1/library/skill-form", operation_id="skillForm", tags=["library"],
              summary="A skill text as its fields, or fields as the skill text. Nothing is saved.")
    def v1_skill_form(body: dict, me: Identity = Depends(lib("edit"))):
        return drafted(lambda d: d.form(body))

    @app.post("/v1/library/skill-draft", operation_id="draftSkill", tags=["library"],
              summary="Let a model propose the fields of a skill from a sentence. Nothing is saved.",
              description="The model gets the sentence, and the names and descriptions of the commands and knowledge texts "
                          "of this installation. It reads nothing from a system. The result fills the form; a skill takes "
                          "effect only through a proposal.")
    def v1_skill_draft(body: dict, me: Identity = Depends(lib("edit"))):
        return drafted(lambda d: d.propose_skill(kora, me.user, (body or {}).get("wish"), (body or {}).get("lang")))

    @app.post("/v1/library/skills/{name}/cases/form", operation_id="skillCasesForm", tags=["library"],
              summary="Test cases as fields, or fields as test cases. Nothing is saved.")
    def v1_cases_form(name: str, body: dict, me: Identity = Depends(lib("edit"))):
        return bench_call(name, lambda s: drafted(lambda d: d.cases_form(kora, s, body)))

    @app.post("/v1/library/skills/{name}/cases/draft", operation_id="draftSkillCases", tags=["library"],
              summary="Let a model propose test cases for a skill from its text and its commands. Nothing is saved.")
    def v1_cases_draft(name: str, body: dict | None = None, me: Identity = Depends(lib("edit"))):
        return bench_call(name, lambda s: drafted(lambda d: d.propose_cases(kora, s, me.user, (body or {}).get("lang"))))

    @app.post("/v1/library/proposals/check", operation_id="checkSkillText", tags=["library"],
              summary="Check a skill text without proposing it: problems and what it would change")
    def v1_check(body: SkillTextIn, me: Identity = Depends(lib("edit"))):
        s, wrong = kora.library.check(body.name, body.content or "")
        return {"problems": wrong, "changes": kora.library.changes(body.name, s) if s else None}

    @app.post("/v1/library/proposals", status_code=201, operation_id="proposeSkill", tags=["library"],
              summary="Propose a new skill, a changed skill or the removal of a library version",
              description="Needs skill_library: edit. Nothing changes for workers until another person with that right "
                          "releases the proposal. A new skill is usable only by roles that name it in roles.yaml.")
    def v1_propose(body: SkillTextIn, me: Identity = Depends(lib("edit"))):
        return library_call(lambda: kora.library.propose(me, body.name, body.content, body.note, body.action))

    @app.post("/v1/library/proposals/{proposal_id}/test", operation_id="testSkillProposal", tags=["library"],
              summary="Run the proposed skill against its test cases",
              description="Fixed rules only, on the model of the skill, without effect on any system. A case the version in "
                          "force passes and the proposal fails is a regression. The release runs this itself if nobody did.")
    def v1_test_proposal(proposal_id: int, me: Identity = Depends(lib("edit"))):
        return library_call(lambda: kora.library.test(me, proposal_id))

    @app.post("/v1/library/proposals/{proposal_id}/{decision}", operation_id="decideSkillProposal", tags=["library"],
              summary="approve (release), reject or withdraw a proposal",
              description="approve and reject need skill_library: edit; under the four-eyes principle nobody releases "
                          "their own proposal (kora.yaml skill_library.four_eyes). withdraw is for the proposer. A proposal whose "
                          "review score is medium needs a note, one that is high also skill_library: owner. A proposal that "
                          "fails a test case which passes today is refused (skill_library.gate).")
    def v1_decide_proposal(proposal_id: int, decision: str, body: DecisionIn | None = Body(None), me: Identity = Depends(lib("edit"))):
        return library_call(lambda: kora.library.decide(me, proposal_id, decision, body.note if body else None))

    @app.get("/v1/library/skills/{name}", operation_id="getSkill", tags=["library"],
             summary="One skill; with a skill_library role also its text and its versions")
    def v1_library_skill(name: str, me: Identity = Depends(ident)):
        return library_call(lambda: kora.library.one(name, me))

    # ---- skill bench: which model fits a skill. Reading needs skill_library: view, everything else edit
    from . import engine as engine_mod, skillbench

    def bench_call(name: str, fn):
        skill = kora.skills.get(name)
        if skill is None:
            raise HTTPException(404, f"no skill {name}")
        try:
            return fn(skill)
        except skillbench.BenchError as e:
            raise HTTPException(409 if "running already" in str(e) else 400, str(e))

    def bench_view(name: str, skill, me: Identity) -> dict:
        usable, skipped = skillbench.usable_models(kora, None, skill)
        prices = (kora.cfg.budget or {}).get("prices") or {}
        cases = skillbench.cases_view(kora, skill)
        if not kora.access.library(me, "edit"):     # the text of the cases holds tasks and example data: for those who write them
            cases = {**cases, "content": None}
        try:
            kora.access.admit(me, name)
            reads = "systems"
        except AccessDenied:
            reads = "fixed"
        return {"run": kora.bench.state(name, me.user), "last": skillbench.last(kora, name), "cases": cases, "reads": reads,
                "models": [{"model": m, **engine_mod.where(kora.cfg, m), "priced": m in prices, "in_use": m == kora.cfg.shown(skill.model)}
                           for m in usable],
                "skipped": [{"model": m, "why": w} for m, w in skipped.items()],
                "judge": None if isinstance(kora.engine, engine_mod.OfflineEngine) else kora.cfg.shown(kora.cfg.orchestrator_model)}

    @app.get("/v1/library/skills/{name}/bench", operation_id="getSkillBench", tags=["library"],
             summary="The model comparison of a skill: its test cases, the models it can run on, a running comparison and the last result",
             description="Needs skill_library: view. Numbers only: no task and no answer; the text of the test cases comes "
                         "with skill_library: edit. reads says whether a comparison you start reads from the systems (your "
                         "roles include the skill) or only the fixed answers of the cases. See README, Skill bench.")
    def v1_bench(name: str, me: Identity = Depends(lib("view"))):
        return bench_call(name, lambda s: bench_view(name, s, me))

    @app.post("/v1/library/skills/{name}/cases", operation_id="setSkillCases", tags=["library"],
              summary="Write the test cases of a skill (needs skill_library: edit)",
              description="YAML as in a cases.yaml file. They are used by the comparison only and change nothing for workers, "
                          "so no second person releases them. content: null takes them back.")
    def v1_cases(name: str, body: CasesIn, me: Identity = Depends(lib("edit"))):
        return bench_call(name, lambda s: skillbench.save_cases(kora, s, body.content, me.user))

    @app.post("/v1/library/skills/{name}/bench", status_code=202, operation_id="startSkillBench", tags=["library"],
              summary="Run the skill on several models against its test cases (needs skill_library: edit)",
              description="Runs in the background; ask getSkillBench for the progress and the result. It calls the models, so "
                          "it costs tokens: they are counted on the Usage page under Skill bench. Nothing takes effect: draft "
                          "and act commands are recorded, never passed to a system. It runs as you: read commands reach a "
                          "system only if your roles include the skill, with your data scope; otherwise each case needs "
                          "its fixed answers (returns).")
    def v1_bench_start(name: str, body: BenchIn | None = None, me: Identity = Depends(lib("edit"))):
        b = body or BenchIn()
        return bench_call(name, lambda s: kora.bench.start(name, b.models or None, False if b.no_judge else b.judge, me))

    @app.get("/v1/library/skills/{name}/bench/answers", operation_id="getBenchAnswers", tags=["library"],
             summary="The answers of the last comparison without the model names, to rate them (needs skill_library: edit)",
             description="Kept for an hour in the memory of the instance that ran the comparison, and nowhere else. "
                         "Only for the person who started it.")
    def v1_bench_answers(name: str, me: Identity = Depends(lib("edit"))):
        return bench_call(name, lambda s: kora.bench.answers(name, me.user))

    @app.post("/v1/library/skills/{name}/bench/ratings", operation_id="rateBenchAnswers", tags=["library"],
              summary="Rate the blind answers from 1 to 5; says how often the judge agrees and which model wrote what")
    def v1_bench_rate(name: str, body: RatingsIn, me: Identity = Depends(lib("edit"))):
        return bench_call(name, lambda s: kora.bench.rate(name, body.ratings, me.user))

    @app.post("/v1/library/skills/{name}/bench/adopt", status_code=201, operation_id="adoptBenchModel", tags=["library"],
              summary="Propose the skill with a model of its last comparison (needs skill_library: edit)",
              description="A proposal like any other change to a skill: under the four-eyes principle another person releases it.")
    def v1_bench_adopt(name: str, body: ModelIn, me: Identity = Depends(lib("edit"))):
        return library_call(lambda: kora.library.adopt_model(me, name, body.model))

    @app.post("/v1/library/skills/{name}/pause", operation_id="pauseSkill", tags=["library"],
              summary="Pause a skill: it starts no jobs until it is resumed (needs skill_library: manage)")
    def v1_pause_skill(name: str, body: DecisionIn | None = Body(None), me: Identity = Depends(lib("manage"))):
        return library_call(lambda: kora.library.pause(me, name, True, body.note if body else None))

    @app.post("/v1/library/skills/{name}/resume", operation_id="resumeSkill", tags=["library"], summary="Resume a paused skill")
    def v1_resume_skill(name: str, me: Identity = Depends(lib("manage"))):
        return library_call(lambda: kora.library.pause(me, name, False))

    # ------------------------------------------------------------------ /v1 admin: running KORA
    def admin(me: Identity = Depends(ident)) -> Identity:
        if not me.admin:
            raise HTTPException(403, "needs a role with admin: true")
        return me

    def admin_signed_in(request: Request, me: Identity = Depends(admin)) -> Identity:
        """Changing accounts needs an administrator who signed in at the dashboard: an API key or a personal
        token reads the list, it does not add people or hand out roles."""
        accounts()
        if getattr(request.state, "session", None) is None:
            raise HTTPException(403, "changing accounts needs a sign-in at the dashboard, not a key or token")
        return me

    def role_cards() -> list[dict]:
        return [{"role": r, "description": (spec or {}).get("description") or "", "admin": bool((spec or {}).get("admin")),
                 "approver": bool((spec or {}).get("approver")), "monitor": bool((spec or {}).get("monitor")),
                 "skill_library": (spec or {}).get("skill_library"), "connections": (spec or {}).get("connections") == "manage",
                 "skills": len((spec or {}).get("skills") or []),
                 "needs": sorted(k for k, val in ((spec or {}).get("scope") or {}).items() if val == "from-directory")}
                for r, spec in kora.cfg.roles.items()]

    @app.get("/v1/admin/users", operation_id="listUsers", tags=["admin"],
             summary="The people who may sign in, with their roles, and where they are kept")
    def v1_users(me: Identity = Depends(admin)):
        mode, a = kora.access.mode, kora.accounts
        if a is not None:
            return {"source": "local", "manage": True, "mfa": a.mfa, "users": a.users(), "roles": role_cards()}
        listed = {**(kora.cfg.dev_users if mode == "dev" else {}), **kora.cfg.users}
        people = []
        for name, spec in listed.items():
            try:
                i = kora.access.identity(name, list((spec or {}).get("groups", [])), spec or {})
                people.append({"user": name, "roles": i.roles, "admin": i.admin, "active": True})
            except AccessDenied:
                people.append({"user": name, "roles": [], "admin": False, "active": True})
        return {"source": "file" if mode == "dev" else "identity provider", "manage": False, "users": people,
                "roles": role_cards(), "mapping": kora.cfg.mapping}

    @app.post("/v1/admin/users", operation_id="addUser", tags=["admin"],
              summary="Add a user (auth.mode local). The answer carries a temporary password once")
    def v1_user_add(body: dict = Body(...), me: Identity = Depends(admin_signed_in)):
        user, display, roles, attrs = fields(body, "user", "display", "roles", "attrs")
        return acc(accounts().create, me.user, user, display or "", roles or [], attrs)

    @app.get("/v1/admin/users/{user}", operation_id="getUser", tags=["admin"], summary="One user with the tokens they made")
    def v1_user(user: str, me: Identity = Depends(admin)):
        row = accounts()._user(user)
        if not row:
            raise HTTPException(404, "no such user")
        return accounts().view(row, tokens=True)

    @app.post("/v1/admin/users/{user}", operation_id="changeUser", tags=["admin"],
              summary="Change display name, roles, attributes, or disable and enable a user")
    def v1_user_change(user: str, body: dict = Body(...), me: Identity = Depends(admin_signed_in)):
        display, roles, attrs, active = fields(body, "display", "roles", "attrs", "active")
        if active is not None and not isinstance(active, bool):
            raise HTTPException(422, "active must be true or false")
        return acc(accounts().update, me.user, user, display=display, roles=roles, attrs=attrs, active=active)

    @app.post("/v1/admin/users/{user}/{action}", operation_id="userAction", tags=["admin"],
              summary="reset-password (a temporary password, shown once), reset-mfa, delete")
    def v1_user_action(user: str, action: str, me: Identity = Depends(admin_signed_in)):
        a = accounts()
        if action == "reset-password":
            return acc(a.reset_password, me.user, user)
        if action == "reset-mfa":
            acc(a.reset_mfa, me.user, user)
        elif action == "delete":
            acc(a.delete, me.user, user)
        else:
            raise HTTPException(404, "unknown action")
        return {"ok": True}

    @app.post("/v1/admin/users/{user}/tokens/{token_id}/revoke", operation_id="revokeUserToken", tags=["admin"],
              summary="Revoke a personal token of a user")
    def v1_user_token_revoke(user: str, token_id: int, me: Identity = Depends(admin_signed_in)):
        acc(accounts().token_revoke, user, token_id, by=me.user)
        return {"ok": True}

    @app.get("/v1/admin/schedule", response_model=list[ScheduleOut], operation_id="listSchedule", tags=["admin"],
             summary="Scheduler entries with next and last run")
    def v1_schedule(me: Identity = Depends(admin)):
        return kora.schedule_view()

    def entry(n: int, fn):
        try:
            return fn()
        except KeyError:
            raise HTTPException(404, f"no schedule entry {n}")

    @app.post("/v1/admin/schedule/{entry_id}/pause", response_model=ScheduleOut, operation_id="pauseSchedule",
              tags=["admin"], summary="Pause one scheduler entry (survives a restart)")
    def v1_pause(entry_id: int, me: Identity = Depends(admin)):
        return entry(entry_id, lambda: kora.set_paused(entry_id, True, me.user))

    @app.post("/v1/admin/schedule/{entry_id}/resume", response_model=ScheduleOut, operation_id="resumeSchedule",
              tags=["admin"], summary="Resume a paused scheduler entry")
    def v1_resume(entry_id: int, me: Identity = Depends(admin)):
        return entry(entry_id, lambda: kora.set_paused(entry_id, False, me.user))

    @app.post("/v1/admin/schedule/{entry_id}/run", operation_id="runScheduleNow", tags=["admin"],
              summary="Run one scheduler entry now, also while paused",
              description="Returns the job id, or job null if the same skill is already queued or running. "
                          "402 while budget.at_limit holds scheduled runs.")
    def v1_run(entry_id: int, me: Identity = Depends(admin)):
        try:
            return {"entry": entry_id, "job": entry(entry_id, lambda: kora.run_entry(entry_id, me.user))}
        except BudgetReached as e:
            raise HTTPException(402, str(e))

    @app.get("/v1/admin/status", operation_id="getStatus", tags=["admin"],
             summary="Queue, running workers, pool limits, pending approvals and today's numbers")
    def v1_status(me: Identity = Depends(admin)):
        s = status_for(me)                          # the same view as the monitor: load of everyone, own text only
        return {k: s[k] for k in ("company", "installation", "engine", "pool", "load", "queue", "running", "approvals", "today", "skills")}

    @app.get("/v1/admin/system", operation_id="getInstallation", tags=["admin"],
             summary="Version, database, memory, processor and disk of this installation. Numbers and names only.")
    def v1_system(me: Identity = Depends(admin)):
        from . import sysinfo
        return sysinfo.view(kora)

    @app.get("/v1/admin/updates", operation_id="getUpdate", tags=["admin"],
             summary="The running version and the newest one KORA knows of. Asks nobody.")
    def v1_updates(me: Identity = Depends(admin)):
        return kora.updates.state()

    @app.post("/v1/admin/updates/check", operation_id="checkUpdate", tags=["admin"],
              summary="Ask the address in updates.url for the newest version now. Nothing about the installation is sent.")
    def v1_updates_check(me: Identity = Depends(admin)):
        s = kora.updates.check(me.user)
        kora.store.audit(user=me.user, job=None, skill=None, kind="update.check", latest=s["latest"], error=s["error"])
        return s

    @app.get("/v1/admin/watch", operation_id="getWatch", tags=["admin"],
             summary="What the watch found: work that runs twice, work left lying, cost that jumped. Fixed rules over numbers, no model.")
    def v1_watch(me: Identity = Depends(ident)):
        if not me.monitor:
            raise HTTPException(403, "needs a role with monitor: true")
        return {"findings": kora.watch.findings(), "rules": sorted(watch_mod.TEXT)}

    @app.get("/v1/admin/usage", operation_id="getUsage", tags=["admin"],
             summary="Tokens by model, skill and day, and their cost where kora.yaml names prices. Numbers only.")
    def v1_usage(days: int = Query(30, ge=1, le=400), me: Identity = Depends(ident)):
        if not me.monitor:                          # the load of the installation: the same right as the monitor
            raise HTTPException(403, "needs a role with monitor: true")
        return kora.usage(days)

    @app.get("/v1/admin/speed", operation_id="getSpeed", tags=["admin"],
             summary="How long requests take, by phase (waiting, planning, workers, answer) and per skill. Numbers only.")
    def v1_speed(days: int = Query(7, ge=1, le=400), me: Identity = Depends(ident)):
        if not me.monitor:
            raise HTTPException(403, "needs a role with monitor: true")
        return kora.speed(days)

    @app.get("/v1/admin/approvals", operation_id="getApprovalFigures", tags=["admin"],
             summary="How drafts are decided: per command and skill, by rule and by people, and how fast after opening",
             description="Numbers only, no content. Per approver only where kora.yaml sets approvals.watch.people: true.")
    def v1_approval_figures(days: int = Query(30, ge=1, le=400), me: Identity = Depends(ident)):
        if not me.monitor:
            raise HTTPException(403, "needs a role with monitor: true")
        from . import approvalstats
        return approvalstats.build(kora, days)

    @app.get("/v1/admin/connections", operation_id="getConnections", tags=["admin"],
             summary="Everything KORA is connected to: entry points, gateways with health and numbers, rights matrix",
             description="Last 24 hours. Shows names of credentials and whether they are set, never their values; "
                         "of URLs only scheme and host.")
    def v1_connections(me: Identity = Depends(ident)):
        from .docking import TEMPLATES
        if not (me.admin or me.connections):
            raise HTTPException(403, "needs a role with admin: true or connections: manage")
        d = kora.connections()
        dock = kora.docking                         # what can be docked in the dashboard, and what waits for release
        d["docking"] = {"can": me.connections and me.via is None, "four_eyes": dock.four_eyes(), **dock.info(),
                        "changes": dock.changes(me), "setup": dock.setup(len(d.get("gateways") or [])),
                        "templates": TEMPLATES if me.connections else []}
        d["ai"] = dock.models_view()
        return d

    # ------------------------------------------------------------------ docking in the dashboard (1.13)
    from .docking import DockingError

    def docker(request: Request, me: Identity = Depends(ident)) -> Identity:
        """Who may dock systems, enter secrets and set the models: a person with `connections: manage` who is
        signed in as themselves. An API key or a personal token reads the page, it does not change it."""
        if not me.connections:
            raise HTTPException(403, "needs a role with connections: manage")
        if me.via is not None or (kora.accounts is not None and getattr(request.state, "session", None) is None):
            raise HTTPException(403, "changing connections needs a person signed in at the dashboard, not a key or token")
        return me

    def connector(me: Identity = Depends(ident)) -> Identity:
        """1.41: who may check and propose a system: a role with `connections: manage`, also through a key, a token or
        an MCP client. A proposal made this way docks nothing; a person releases it in the dashboard."""
        if not me.connections:
            raise HTTPException(403, "needs a role with connections: manage")
        return me

    def dock(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except DockingError as e:
            raise HTTPException(e.status, {"message": str(e), "problems": e.problems})

    def name_of(text: str, what: str = "name") -> str:
        if not isinstance(text, str) or not text or len(text) > 80 or any(c.isspace() or ord(c) < 32 or c in "/\\?#" for c in text):
            raise HTTPException(422, f"{what} is not a valid name")
        return text

    @app.get("/v1/admin/connections/systems/{name}", operation_id="getSystem", tags=["admin"],
             summary="The text of a system docked in the dashboard, to change it")
    def v1_system(name: str, me: Identity = Depends(docker)):
        return dock(kora.docking.system_text, name_of(name))

    @app.post("/v1/admin/connections/systems/check", operation_id="checkSystem", tags=["admin"],
              summary="Read the text of a system and say what it would dock; changes nothing")
    def v1_system_check(body: dict = Body(...), me: Identity = Depends(connector)):
        text = dock(kora.docking.system_form, body)
        try:
            return {"ok": True, **kora.docking.check_system(text)}
        except DockingError as e:
            if e.status != 400:
                raise HTTPException(e.status, {"message": str(e), "problems": e.problems})
            try:                                        # the form and the text view show the same description
                from . import systems
                spec = systems.read(text)
            except Exception:
                spec = None
            return {"ok": False, "message": str(e), "problems": e.problems, "text": text, "spec": spec if isinstance(spec, dict) else None}

    @app.post("/v1/admin/connections/systems/propose", status_code=201, operation_id="proposeSystem", tags=["admin"],
              summary="Propose a system or a change to one; a person releases it in the dashboard",
              description="For a key, a token or an MCP client (1.41). Nothing is docked: the change waits on the page "
                          "Connections until a person who is signed in there releases it. Secrets are never part of it; "
                          "they are entered in the dashboard after the release.")
    def v1_system_propose(body: dict = Body(...), me: Identity = Depends(connector)):
        expect = body.get("expect")
        return dock(lambda: kora.docking.propose_system(me, kora.docking.system_form(body),
                                                        expect if isinstance(expect, int) and not isinstance(expect, bool) else None, hold=True))

    @app.post("/v1/admin/connections/systems", operation_id="dockSystem", tags=["admin"],
              summary="Dock a system or change one; with four-eyes it waits for a second person")
    def v1_system_save(body: dict = Body(...), me: Identity = Depends(docker)):
        expect = body.get("expect")
        return dock(lambda who, b, e: kora.docking.propose_system(who, kora.docking.system_form(b), e), me, body, expect if isinstance(expect, int) and not isinstance(expect, bool) else None)

    @app.post("/v1/admin/connections/systems/{name}/{action}", operation_id="systemAction", tags=["admin"],
              summary="test: try the connection; remove: take the system away")
    def v1_system_action(name: str, action: str, me: Identity = Depends(docker)):
        if action == "test":
            return dock(kora.docking.test_system, me, name_of(name))
        if action == "remove":
            return dock(kora.docking.propose_removal, me, name_of(name))
        raise HTTPException(404, "unknown action")

    @app.post("/v1/admin/connections/systems/{name}/secrets/{secret}", operation_id="setSystemSecret", tags=["admin"],
              summary="Put a credential of a system into KORA's secret store; it can be replaced, never read")
    def v1_system_secret(name: str, secret: str, body: dict = Body(...), me: Identity = Depends(docker)):
        return dock(kora.docking.set_secret, me, name_of(name), name_of(secret, "secret"), fields(body, "value")[0])

    @app.post("/v1/admin/connections/systems/{name}/secrets/{secret}/remove", operation_id="removeSystemSecret", tags=["admin"],
              summary="Remove a credential of a system from the secret store")
    def v1_system_secret_remove(name: str, secret: str, me: Identity = Depends(docker)):
        return dock(kora.docking.drop_secret, me, name_of(name), name_of(secret, "secret"))

    @app.post("/v1/admin/connections/models", operation_id="setModels", tags=["admin"],
              summary="Set the models of the AI engine and which one plans; with four-eyes it waits for a second person")
    def v1_models(body: dict = Body(...), me: Identity = Depends(docker)):
        return dock(kora.docking.propose_models, me, body)

    @app.post("/v1/admin/connections/models/{model}/test", operation_id="testModel", tags=["admin"],
              summary="One very small request to a model: does the endpoint answer with these credentials?")
    def v1_model_test(model: str, me: Identity = Depends(docker)):
        return dock(kora.docking.test_model, me, name_of(model, "model"))

    @app.post("/v1/admin/connections/models/{model}/list", operation_id="listEndpointModels", tags=["admin"],
              summary="The model ids the endpoint of a model offers, read with its stored key. Ids only")
    def v1_model_list(model: str, me: Identity = Depends(docker)):
        return dock(kora.docking.list_models, me, name_of(model, "model"))

    @app.post("/v1/admin/connections/models/{model}/secrets/{kind}", operation_id="setModelSecret", tags=["admin"],
              summary="Put the key of a model's endpoint into KORA's secret store; it can be replaced, never read")
    def v1_model_secret(model: str, kind: str, body: dict = Body(...), me: Identity = Depends(docker)):
        return dock(kora.docking.set_model_key, me, name_of(model, "model"), name_of(kind, "kind"), fields(body, "value")[0])

    @app.post("/v1/admin/connections/models/{model}/secrets/{kind}/remove", operation_id="removeModelSecret", tags=["admin"],
              summary="Remove the key of a model's endpoint from the secret store")
    def v1_model_secret_remove(model: str, kind: str, me: Identity = Depends(docker)):
        return dock(kora.docking.drop_model_key, me, name_of(model, "model"), name_of(kind, "kind"))

    @app.get("/v1/admin/connections/changes", operation_id="listChanges", tags=["admin"],
             summary="Changes to systems and models: the ones that wait for a second person, and the last ten decided")
    def v1_changes(me: Identity = Depends(ident)):
        if not (me.admin or me.connections):
            raise HTTPException(403, "needs a role with admin: true or connections: manage")
        return [{k: v for k, v in c.items() if k not in ("text", "before")} for c in kora.docking.changes(me)]

    @app.post("/v1/admin/connections/changes/{change}/{decision}", operation_id="decideChange", tags=["admin"],
              summary="approve (release), reject or withdraw a change that waits for a second person")
    def v1_change(change: int, decision: str, me: Identity = Depends(docker)):
        if not 1 <= change <= MAX_ID:
            raise HTTPException(404, "no such change")
        return dock(kora.docking.decide, me, change, decision)

    # ------------------------------------------------------------------ the set-up assistant (1.37)
    from .setup import SetupError

    def setup_admin(request: Request, me: Identity = Depends(admin)) -> Identity:
        """Company, budget, roles and knowledge reach every skill and every person: they are set by an administrator
        signed in at the dashboard as themselves. An API key or a personal token reads, it does not set."""
        if me.via is not None or (kora.accounts is not None and getattr(request.state, "session", None) is None):
            raise HTTPException(403, "this needs an administrator signed in at the dashboard, not a key or token")
        return me

    def setup_call(fn, *a, **kw):
        try:
            return fn(*a, **kw)
        except SetupError as e:
            raise HTTPException(e.status, {"message": str(e), "problems": e.problems} if e.problems else str(e))

    @app.get("/v1/setup", operation_id="getSetup", tags=["admin"],
             summary="The set-up assistant: its steps and how far they are, and what the files already decide")
    def v1_setup(me: Identity = Depends(admin)):
        return {**kora.setup.state(me), "company": kora.setup.company(), "budget": kora.setup.budget()}

    @app.put("/v1/setup/company", operation_id="setCompany", tags=["admin"],
             summary="Name of the company and of the installation, language, time zone, and whether one person runs KORA alone",
             description="A value kora.yaml names is not changed here (409). `single: true` switches off the second "
                         "person for connections, skills and own drafts; it can be set while there is one user.")
    def v1_setup_company(body: dict = Body(...), me: Identity = Depends(setup_admin)):
        return setup_call(kora.setup.set_company, me, body)

    @app.put("/v1/setup/budget", operation_id="setBudget", tags=["admin"],
             summary="What a month may cost, the prices of the models per million tokens, and what happens at the limit",
             description="Same shape as `budget` in kora.yaml: month, currency, at_limit (warn, hold_scheduled, stop), "
                         "prices {model: {in, out}}. An empty body removes the budget.")
    def v1_setup_budget(body: dict = Body(...), me: Identity = Depends(setup_admin)):
        return setup_call(kora.setup.set_budget, me, body)

    @app.post("/v1/setup/steps/{step}", operation_id="markSetupStep", tags=["admin"],
              summary="Mark a step of the assistant done, skipped or open; the step `finish` closes the assistant")
    def v1_setup_step(step: str, body: dict = Body(default={}), me: Identity = Depends(setup_admin)):
        return setup_call(kora.setup.mark, me, step, (body or {}).get("state") or "done")

    @app.get("/v1/admin/roles", operation_id="getRoles", tags=["admin"],
             summary="The roles as they apply, where they come from, and changes that wait for a second administrator")
    def v1_roles(me: Identity = Depends(admin)):
        return kora.setup.roles(me)

    @app.put("/v1/admin/roles", operation_id="setRoles", tags=["admin"],
             summary="Set the roles (same shape as roles.yaml). With roles.yaml in the project they are changed there",
             description="Checked like roles.yaml. One role keeps admin: true, no user loses their last role, and you "
                         "do not take your own right away. By default a second administrator releases the change.")
    def v1_roles_set(body: dict = Body(...), me: Identity = Depends(setup_admin)):
        return setup_call(kora.setup.set_roles, me, body)

    @app.get("/v1/admin/knowledge", operation_id="listKnowledge", tags=["admin"],
             summary="The knowledge texts skills can load: files of the knowledge folder and texts written in the dashboard")
    def v1_knowledge(me: Identity = Depends(admin)):
        return kora.setup.knowledge(me)

    @app.get("/v1/admin/knowledge/{name}", operation_id="getKnowledge", tags=["admin"], summary="One knowledge text")
    def v1_knowledge_one(name: str, me: Identity = Depends(admin)):
        return setup_call(kora.setup.knowledge_text, name)

    @app.put("/v1/admin/knowledge/{name}", operation_id="setKnowledge", tags=["admin"],
             summary="Write a knowledge text (name like rules.md). An empty text removes it",
             description="A file of the same name in the knowledge folder applies instead and is changed there. The "
                         "audit log notes the name and the length, never the text.")
    def v1_knowledge_set(name: str, body: dict = Body(...), me: Identity = Depends(setup_admin)):
        (text,) = fields(body, "text")
        return setup_call(kora.setup.set_knowledge, me, name, text)

    @app.post("/v1/setup/changes/{change}/{decision}", operation_id="decideSetupChange", tags=["admin"],
              summary="approve (release), reject or withdraw a change to roles or knowledge that waits for a second administrator")
    def v1_setup_change(change: int, decision: str, me: Identity = Depends(setup_admin)):
        if not 1 <= change <= MAX_ID:
            raise HTTPException(404, "no such change")
        return dock(kora.docking.decide, me, change, decision, setup=True)

    @app.get("/v1/setup/skill-templates", operation_id="getSkillTemplates", tags=["admin"],
             summary="Templates for a first skill, and the commands of the docked systems they can be bound to")
    def v1_setup_templates(me: Identity = Depends(lib("edit"))):
        return kora.setup.templates()

    @app.post("/v1/setup/skills", operation_id="createSkillFromTemplate", tags=["admin"],
              summary="Make a skill from a template. It goes through the skill library like any other skill",
              description="Body: template, name, what (what the skill is about), commands, optionally model, knowledge, "
                          "owner, lang (de: the skill text in German); `preview: true` returns the SKILL.md without proposing it. Where the library asks "
                          "for a second person the skill waits there as a proposal.")
    def v1_setup_skill(request: Request, body: dict = Body(...), me: Identity = Depends(lib("edit"))):
        if (body or {}).get("preview"):
            name, text = setup_call(kora.setup.skill_text, body)
            return {"name": name, "text": text, "problems": kora.library.check(name, text)[1]}
        if me.via is not None:
            raise HTTPException(403, "a skill is proposed by a person signed in, not by a key or token")
        return library_call(lambda: setup_call(kora.setup.create_skill, me, body))

    @app.get("/v1/setup/cost/{turn}", operation_id="getRequestCost", tags=["admin"],
             summary="Tokens of one of your own requests, and what they cost where the prices are named")
    def v1_setup_cost(turn: int, me: Identity = Depends(ident)):
        if not 1 <= turn <= MAX_ID:
            raise HTTPException(404, "no such request")
        return setup_call(kora.setup.cost_of, turn, me)

    @app.get("/v1/setup/export", operation_id="exportProject", tags=["admin"],
             summary="Everything set in the dashboard as the files of a project folder (ZIP). No secret is in it",
             responses={200: {"content": {"application/zip": {}}}})
    def v1_setup_export(me: Identity = Depends(setup_admin)):
        return Response(setup_call(kora.setup.export, me), media_type="application/zip",
                        headers={"Content-Disposition": 'attachment; filename="kora-project.zip"', "Cache-Control": "no-store"})

    # ------------------------------------------------------------------ the skill history in Git (1.14)
    @app.get("/v1/library/git", operation_id="getSkillHistory", tags=["library"],
             summary="The released skill versions as a Git history: the commits, where they are written to and whether that worked",
             description="Needs skill_library: view. Shows the address of the repository and whether a token is set, never the token.")
    def v1_git(me: Identity = Depends(lib("view"))):
        return kora.mirror.view(me)

    @app.post("/v1/library/git", operation_id="setSkillRepository", tags=["library"],
             summary="Set, change or take away the repository the history is pushed to (needs connections: manage)",
             description="A change of where the skill texts are sent: by default a second person with the right releases it. "
                         "An empty url takes the repository away. A repository from kora.yaml is changed there.")
    def v1_git_set(body: dict = Body(...), me: Identity = Depends(docker)):
        return dock(kora.mirror.propose, me, body)

    @app.post("/v1/library/git/token", operation_id="setSkillRepositoryToken", tags=["library"],
             summary="Enter the token KORA pushes with. It is kept in the secret store, bound to the address, and never shown again")
    def v1_git_token(body: dict = Body(...), me: Identity = Depends(docker)):
        return dock(kora.mirror.set_token, me, fields(body, "value")[0])

    @app.post("/v1/library/git/token/remove", operation_id="removeSkillRepositoryToken", tags=["library"], summary="Remove the token")
    def v1_git_token_drop(me: Identity = Depends(docker)):
        return dock(kora.mirror.drop_token, me)

    @app.post("/v1/library/git/push", operation_id="pushSkillHistory", tags=["library"],
              summary="Write the history out now and say how it went (needs skill_library: manage or connections: manage)")
    def v1_git_push(me: Identity = Depends(ident)):
        if not (kora.access.library(me, "manage") or me.connections):
            raise HTTPException(403, "needs a role with skill_library: manage or connections: manage")
        from .gitmirror import MirrorError
        try:
            kora.mirror.sync(me.user, wait=3)
        except MirrorError as e:
            raise HTTPException(e.status, str(e))
        return kora.mirror.view(me)

    @app.get("/connections", include_in_schema=False)
    def connections_page():
        return FileResponse(MONITOR)                # one dashboard; the old address opens its connections view

    @app.get("/assets/{name}", include_in_schema=False)
    def asset(name: str):
        if name not in ASSETS:
            raise HTTPException(404, "not found")
        return FileResponse(MONITOR.parent / name, media_type=ASSETS[name], headers={"Cache-Control": "no-cache"})

    @app.get("/assets/lang/{name}", include_in_schema=False)
    def language(name: str):
        """A language file of the dashboard: fixed translations that ship with KORA, read by i18n.js."""
        files = {f.name: f for f in (MONITOR.parent / "lang").glob("*.json")}      # only what is there, never a path
        if name not in files or name == "template.json":
            raise HTTPException(404, "not found")
        return FileResponse(files[name], media_type="application/json; charset=utf-8", headers={"Cache-Control": "no-cache"})

    @app.get("/v1/admin/jobs/{job_id}", operation_id="getJob", tags=["admin"], summary="One job with result or error")
    def v1_job(job_id: int, me: Identity = Depends(admin)):
        j = kora.store.job(job_id)
        if not j:
            raise HTTPException(404, "no such job")
        own = j.get("user") == me.user
        if kora.store.private and j.get("turn") and not own:
            for f in ("task", "result", "error"):  # privacy mode: an admin sees how a request went, not what it said
                j[f] = None
        elif not own and not may_read(me, j.get("skill")):
            # running KORA is not a business role: the result of a job (a scheduled report as well) is shown to
            # admins whose roles include its skill; everyone else sees status, times, tokens and the kind of error
            j["task"] = j["result"] = None
            j["error"] = scrub({"error": j["error"]}).get("error") if j.get("error") else None
            j["withheld"] = "task and result are shown to roles that include this skill"
        return j

    def may_read(me: Identity, skill: str | None) -> bool:
        try:
            kora.access.admit(me, skill or "")
            return True
        except Exception:
            return False

    def audit_rows(rows: list[dict], me: Identity) -> list[dict]:
        """The audit says who did what and when. What other people asked, found or wrote is not shown here, also
        where KORA keeps it (KORA_KEEP_CONTENT=1): it stays in the database for a formal review."""
        for r in rows:
            d = json.loads(r["detail"] or "{}") if isinstance(r.get("detail"), str) or r.get("detail") is None else r["detail"]
            r["detail"] = d if r.get("user") == me.user else scrub(d)
        return rows

    @app.get("/v1/admin/audit", operation_id="getAudit", tags=["admin"],
             summary="Audit log, newest first: asks, gateway calls, refusals, decisions, scheduler actions")
    def v1_audit(limit: int = 100, kind: str | None = None, user: str | None = None, me: Identity = Depends(admin)):
        where, args = [], []
        if kind:
            where.append("kind LIKE ?"); args.append(kind.rstrip("*") + "%")
        if user:
            where.append("user=?"); args.append(user)
        sql = "SELECT * FROM audit" + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id DESC LIMIT ?"
        return audit_rows(kora.store.q(sql, (*args, min(max(limit, 1), 1000))), me)

    # ------------------------------------------------------------------ /api: monitor, CLI, MCP
    @app.get("/v1/me", operation_id="whoAmI", tags=["v1"], summary="Who KORA thinks the caller is")
    @app.get("/api/whoami", include_in_schema=False)
    def whoami(me: Identity = Depends(ident)):
        return {"user": me.user, "groups": me.groups, "roles": me.roles, "scope": me.scope, "approver": me.approver,
                "approves": me.approves, "admin": me.admin, "monitor": me.monitor, "skill_library": me.library,
                "connections": me.connections,
                "via": me.via, "skills": sorted(kora.access.skills_for_roles(me.roles)),
                **({"batch": {"sample": 2, "share": 0.1, "max": 50, **((kora.cfg.approvals or {}).get("batch") or {})}}
                   if me.approver else {})}

    @app.post("/api/ask", include_in_schema=False)
    async def ask(body: dict = Body(...), me: Identity = Depends(ident)):
        if not isinstance(body, dict):
            raise HTTPException(422, "the body must be a JSON object")
        if body.get("text") is None or body.get("text") == "":
            raise HTTPException(400, "text is required")
        text = check_question(body.get("text"))
        conv = body.get("conversation")
        if conv is not None and (isinstance(conv, bool) or not isinstance(conv, int) or not 1 <= conv <= MAX_ID):
            raise HTTPException(422, "conversation must be a conversation id")
        wait = body.get("wait", 0) or 0
        if isinstance(wait, bool) or not isinstance(wait, (int, float)):
            raise HTTPException(422, "wait must be a number of seconds")
        count_ask(me)
        try:
            ref = await run_in_threadpool(kora.ask, me, text, conv, True,
                                          clean_context(body.get("context")))
        except AccessDenied as e:
            raise ask_refused(e)
        except BudgetReached as e:
            raise HTTPException(402, str(e))
        await wait_for_turn(ref["turn"], float(wait))
        return await run_in_threadpool(turn_view, ref["turn"], me)

    def turn_view(tid: int, me: Identity) -> dict:
        t = kora.store.turn(tid)
        if not t:
            raise HTTPException(404, "no such turn")
        c = kora.store.conversation(t["conversation"])
        if not c or c["user"] != me.user:
            raise HTTPException(404, "no such turn")    # the same answer as for a turn that does not exist
        jobs = [{k: j[k] for k in ("id", "skill", "model", "status", "error")} for j in kora.store.turn_jobs(tid)]
        return {"conversation": t["conversation"], "turn": tid, "status": t["status"], "answer": t["answer"], "jobs": jobs,
                "local_only": t["status"] == "answered" and kora.local_turn(tid),
                "views": views_mod.blocks_of(t) if t["status"] == "answered" else []}

    @app.get("/api/turns/{tid}", include_in_schema=False)
    def turn(tid: int, me: Identity = Depends(ident)):
        return turn_view(tid, me)

    @app.get("/api/status", include_in_schema=False)
    def status(me: Identity = Depends(ident)):
        return status_for(me)

    def status_for(me: Identity) -> dict:
        """What this person may see of the status. Used by the monitor and by /v1/admin/status alike."""
        if not me.monitor:                          # (admins have monitor)
            s = kora.status(only=me.user)           # own rows, chosen before the lists are cut to the newest
            if me.approver:                         # deciding drafts shows those drafts, not the load of everyone
                s["approvals"] = [a for a in kora.pending_approvals() if sees(me, a)]
            # which skills exist, on which model, and where two of them overlap describes the installation:
            # a person without the monitor right sees the skills of the own roles, as /v1/me names them
            allowed = kora.access.skills_for_roles(me.roles)
            s["skills"] = [x for x in s["skills"] if x["name"] in allowed]
            s["overlaps"] = []
            s["guard"] = {"mode": s["guard"]["mode"], "flagged_today": s["guard"]["flagged_today"]}
            s["view"] = "own"
            s["holds"] = kora.holds()
            return s
        s = kora.status()
        s["holds"] = kora.holds()
        mine = kora.store.conversations_of(me.user)
        # The load of everyone, but only the text of one's own requests: watching or running KORA needs no view into
        # what colleagues asked. Names of people are for admins; the monitor right sees numbers and skills.
        for k, fields in (("queue", ("task",)), ("running", ("task",)), ("recent", ("text",))):
            for r in s[k]:
                if r.get("user") != me.user:
                    for f in fields:
                        r[f] = ""
                    if not me.admin:
                        r["user"] = ""
        for t in s["turns"]:
            if t["conversation"] not in mine:
                t["question"], t["answer"] = f"#{t['id']} (another person's request)", ""
        for a in s["approvals"]:                    # drafts are read by those who decide them
            if not sees(me, a):
                a["summary"], a["warning"], a["hidden"] = "(shown to approvers)", None, True
                if not me.admin:
                    a["user"] = ""
        s["view"] = "all"
        s["watch"] = len(kora.watch.findings())       # how many findings; the list is its own request
        if me.admin:                                # a newer version is news for those who run KORA
            s["update"] = kora.updates.hint()
        return s

    @app.get("/api/approvals", include_in_schema=False)
    def approvals(me: Identity = Depends(ident)):
        rows = kora.store.q("SELECT approvals.*, (SELECT skill FROM jobs WHERE jobs.id=approvals.job) AS skill "
                            "FROM approvals WHERE status='pending' ORDER BY id")
        for r in rows:                              # the follow-up is for KORA, not for the approver to read
            r.pop("follow_up", None)
        return [r for r in rows if sees(me, r)]

    @app.post("/api/approvals/{aid}/{decision}", include_in_schema=False)
    def decide(aid: int, decision: str, me: Identity = Depends(ident)):
        may_decide(visible(kora.store.approval(aid), me), me)
        try:
            d = gateway.decide(kora.store, aid, me.user, decision,
                               self_approval=bool(kora.cfg.approvals.get("self_approval")), via=me.via,
                               assertion=me.assertion)
        except gateway.GatewayError as e:
            if isinstance(e, gateway.AlreadyApplied):
                kora.after_decision(aid, me.assertion)
            raise HTTPException(_decide_status(e), str(e))
        kora.after_decision(aid, me.assertion)
        return {"applied": d["result"]} if decision == "approve" else {"rejected": aid}

    @app.get("/api/audit", include_in_schema=False)
    def audit(limit: int = 100, me: Identity = Depends(ident)):
        if not me.admin:                           # as /v1/admin/audit: the log names what everyone did
            raise HTTPException(403, "the audit log is for roles with admin: true")
        return audit_rows(kora.store.q("SELECT * FROM audit ORDER BY id DESC LIMIT ?", (min(max(limit, 1), 1000),)), me)

    @app.get("/api/dev-users", include_in_schema=False)
    def dev_users():
        if kora.access.mode != "dev":
            return []
        return [{"user": name, "roles": kora.access.identity(name, list((spec or {}).get("groups", [])), spec or {}).roles}
                for name, spec in kora.cfg.dev_users.items()]

    # ------------------------------------------------------------------ A2A: KORA for other agents
    from . import a2a
    A2A_PER_MINUTE = int(os.environ.get("KORA_A2A_PER_MINUTE", "30"))
    A2A_MAX_BODY = 64 * 1024

    @app.get("/.well-known/agent-card.json", tags=["a2a"], summary="A2A agent card, no authentication")
    def agent_card(request: Request):
        return a2a.agent_card(kora, public or str(request.base_url), VERSION)

    def rpc_error(mid, code: int, message: str):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    def a2a_task(tid: int, me: Identity) -> dict:
        t = kora.store.turn(tid)
        c = kora.store.conversation(t["conversation"]) if t else None
        if not c or c["user"] != me.user:
            raise LookupError(tid)                     # someone else's task looks like no task at all
        pend = [p["summary"] for p in kora.store.q(
            "SELECT a.summary FROM approvals a JOIN jobs j ON j.id=a.job WHERE j.turn=? AND a.status='pending'", (tid,))]
        return a2a.task_view(t, pend, kora.local_turn(tid) if t["status"] == "answered" else False)

    @app.post("/a2a", tags=["a2a"], summary="A2A JSON-RPC: message/send, tasks/get, tasks/cancel")
    async def a2a_rpc(request: Request, me: Identity = Depends(ident)):
        raw = await request.body()
        if len(raw) > A2A_MAX_BODY:
            raise HTTPException(413, "request too large")
        try:
            msg = json.loads(raw)
        except (ValueError, RecursionError):
            return rpc_error(None, -32700, "parse error")
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
            return rpc_error(msg.get("id") if isinstance(msg, dict) else None, -32600, "invalid request")
        mid, method, params = msg.get("id"), msg["method"], msg.get("params") or {}
        if not isinstance(params, dict):
            return rpc_error(mid, -32602, "params must be an object")
        from starlette.concurrency import run_in_threadpool
        if method in ("message/send", "SendMessage"):
            m = params.get("message") or {}
            if not isinstance(m, dict):
                return rpc_error(mid, -32602, "message must be an object")
            text = a2a.text_of(m.get("parts")).strip()
            if not text:
                return rpc_error(mid, -32602, "message needs a text part")
            if len(text) > a2a.MAX_TEXT:
                return rpc_error(mid, -32602, f"message longer than {a2a.MAX_TEXT} characters")
            ctx = m.get("contextId")
            conv = int(ctx) if isinstance(ctx, str) and ctx.isascii() and ctx.isdigit() else (ctx if isinstance(ctx, int) else None)
            if conv is not None and not 1 <= conv <= MAX_ID:
                return rpc_error(mid, -32001, "task not found")
            if A2A_PER_MINUTE > 0:
                count_ask(me, A2A_PER_MINUTE, "a2a")
            try:
                ref = await run_in_threadpool(kora.ask, me, text, conv)
            except BudgetReached as e:
                return rpc_error(mid, -32603, str(e))
            except AccessDenied as e:
                return rpc_error(mid, -32001 if "conversation" in str(e) else -32602,
                                 "task not found" if "conversation" in str(e) else str(e))
            await run_in_threadpool(lambda: kora.store.audit(user=me.user, job=None, skill=None, kind="a2a.message",
                                                             turn=ref["turn"], via=me.via))
            wait = min(float(os.environ.get("KORA_A2A_WAIT", "60")), 300)
            if (params.get("configuration") if isinstance(params.get("configuration"), dict) else {}).get("blocking", True):
                await wait_for_turn(ref["turn"], wait)       # sleeps in the event loop, reads in a thread
            return {"jsonrpc": "2.0", "id": mid, "result": await run_in_threadpool(a2a_task, ref["turn"], me)}
        if method in ("tasks/get", "GetTask", "tasks/cancel", "CancelTask"):
            tid = str(params.get("id", ""))
            try:                                    # "²" is a digit for str.isdigit and no number for int
                task = a2a_task(int(tid), me) if tid.isascii() and tid.isdigit() and int(tid) <= MAX_ID else None
            except LookupError:
                task = None
            if task is None:
                return rpc_error(mid, -32001, "task not found")
            if method in ("tasks/cancel", "CancelTask"):
                return rpc_error(mid, -32002, "KORA tasks cannot be canceled; pending drafts can be rejected in KORA")
            return {"jsonrpc": "2.0", "id": mid, "result": task}
        return rpc_error(mid, -32601, f"method {method} not supported")

    return app


def dev_mode_refused(mode: str, host: str, allow: str | None) -> str | None:
    """Dev mode trusts a plain header (X-KORA-User), so anybody who reaches the port can be anybody.
    It is allowed on a loopback address only, or when KORA_ALLOW_DEV_AUTH=1 says the port is not reachable
    from outside (e.g. a container whose port is published on 127.0.0.1 only)."""
    if mode != "dev" or allow == "1" or host in ("127.0.0.1", "localhost", "::1"):
        return None
    return (f"auth mode 'dev' on {host} would let anybody on the network act as any user. Use auth mode local or oidc, "
            "bind KORA_HOST=127.0.0.1, or set KORA_ALLOW_DEV_AUTH=1 only if the port is not reachable from outside.")


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    host = os.environ.get("KORA_HOST", "127.0.0.1")
    app = create_app(start=False)
    refused = dev_mode_refused(app.state.kora.access.mode, host, os.environ.get("KORA_ALLOW_DEV_AUTH"))
    if refused:
        raise SystemExit(refused)
    app.state.kora.start()
    # KORA_TRUSTED_PROXIES: addresses or networks (comma separated) of the reverse proxy in front of KORA. Only from
    # those are X-Forwarded-For and X-Forwarded-Proto believed. Without it only a proxy on this machine is trusted.
    uvicorn.run(app, host=host, port=int(os.environ.get("KORA_PORT", "8080")),
                forwarded_allow_ips=os.environ.get("KORA_TRUSTED_PROXIES") or None)
