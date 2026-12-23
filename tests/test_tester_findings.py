"""Findings of the independent container test of 1.7.0 (F-01 ... F-24), one test or more each."""
import io, json, shutil, sys, time
from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient
from test_kora import app, ask  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent
SECRET = "s" * 40
R = {"X-KORA-User": "robin"}


def wait_job(k, jid, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        j = k.store.job(jid)
        if j["status"] not in ("waiting", "running"):
            return j
        time.sleep(0.05)
    raise AssertionError(f"job {jid} did not finish")


# F-01 -- a scheduled run that finds the same work again does not draft it a second time
def test_scheduled_run_does_not_duplicate_a_waiting_draft(app):
    c, k = app
    first = k.run_entry(1)
    wait_job(k, first)
    before = k.store.q("SELECT id, payload FROM approvals WHERE status='pending'")
    assert before, "the demo inbox has unanswered mails"
    second = k.run_entry(1)
    wait_job(k, second)
    after = k.store.q("SELECT id FROM approvals WHERE status='pending'")
    assert len(after) == len(before)
    # since 1.18.1 the mailbox does not even wake the second run: the mails were read once and their drafts wait
    drafted = [r for r in k.store.q("SELECT detail FROM audit WHERE kind='gateway.call'") if "mailbox.reply.draft" in (r["detail"] or "")]
    assert len(drafted) == len(before)


def test_a_decided_draft_can_be_drafted_again(app):
    c, k = app
    ask(c, "sam", "make a quote for Bayside High")
    aid = k.store.q("SELECT id FROM approvals WHERE status='pending'")[0]["id"]
    assert c.post(f"/api/approvals/{aid}/reject", headers=R).status_code == 200
    ask(c, "sam", "make a quote for Bayside High")
    assert len(k.store.q("SELECT id FROM approvals WHERE status='pending'")) == 1


# F-02, F-15, F-16 -- gateway service
@pytest.fixture()
def gw_home(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.delenv("KORA_GATEWAY_DB", raising=False)
    return home


def _gw(home):
    from kora.gateway_server import create_gateway_app
    return TestClient(create_gateway_app(home, SECRET.encode(), audit_to=io.StringIO()))


def _apply_ticket(aid, command="shop.quote.draft"):
    from kora.ticket import sign
    return sign({"kind": "apply", "approval": aid, "command": command, "by": "robin",
                 "payload": {"kind": "quote", "recipient": "Test", "subject": "s", "body": "b"}}, SECRET.encode(), 60)


def test_applied_approvals_survive_a_gateway_restart(gw_home):
    t = _apply_ticket(4711)
    assert _gw(gw_home).post("/v1/apply", json={"ticket": t}).status_code == 200
    assert (gw_home / "data" / "gateway-applied.db").exists()
    assert _gw(gw_home).post("/v1/apply", json={"ticket": t}).status_code == 409     # a new process, same answer


def test_refused_apply_does_not_use_up_the_approval(gw_home):
    gw = _gw(gw_home)
    bad = _apply_ticket(90001, "warehouse.stock.list")
    assert gw.post("/v1/apply", json={"ticket": bad}).status_code == 403
    assert gw.post("/v1/apply", json={"ticket": bad}).status_code == 403
    assert gw.post("/v1/apply", json={"ticket": _apply_ticket(90001)}).status_code == 200


def test_signed_but_malformed_tickets_are_refused_cleanly(gw_home):
    import base64, hashlib, hmac
    gw = _gw(gw_home)

    def signed(raw: bytes) -> str:
        body = base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
        sig = base64.urlsafe_b64encode(hmac.new(SECRET.encode(), body.encode(), hashlib.sha256).digest()).rstrip(b"=").decode()
        return f"{body}.{sig}"
    exp = int(time.time()) + 60
    for raw in (b"not json", b"[1,2]", json.dumps({"kind": "job", "exp": "soon"}).encode()):
        assert gw.post("/v1/call", json={"ticket": signed(raw), "command": "warehouse.stock.list"}).status_code == 401
    no_job = signed(json.dumps({"kind": "job", "exp": exp, "commands": ["warehouse.stock.list"], "levels": ["read"]}).encode())
    assert gw.post("/v1/call", json={"ticket": no_job, "command": "warehouse.stock.list"}).status_code == 400
    no_id = signed(json.dumps({"kind": "apply", "exp": exp, "command": "shop.quote.draft"}).encode())
    assert gw.post("/v1/apply", json={"ticket": no_id}).status_code == 400


# F-03, F-12, F-19 -- input limits and types
def test_question_size_and_body_limits(app):
    c, _ = app
    r = c.post("/v1/ask", json={"question": "x" * 20_001, "timeout_seconds": 0}, headers=R)
    assert r.status_code == 413
    assert c.post("/api/ask", json={"text": "x" * 20_001}, headers=R).status_code == 413
    big = json.dumps({"question": "x" * 300_000}).encode()
    r = c.post("/v1/ask", content=big, headers={**R, "Content-Type": "application/json"})
    assert r.status_code == 413
    assert c.post("/v1/ask", json={"question": "   "}, headers=R).status_code == 400


def test_malformed_inputs_get_4xx(app):
    c, _ = app
    for body in ({"text": 123}, {"text": ["a"]}, {"text": "hi", "wait": "abc"}, {"text": "hi", "conversation": 2**70},
                 {"text": "hi", "conversation": "7"}):
        r = c.post("/api/ask", json=body, headers=R)
        assert 400 <= r.status_code < 500, (body, r.status_code)
    assert c.post("/api/ask", json=["a"], headers=R).status_code in (400, 422)
    assert c.post("/v1/ask", json={"question": "hi", "conversation_id": 2**70}, headers=R).status_code == 422
    huge = 2**64
    for path in (f"/api/turns/{huge}", f"/v1/answers/{huge}", f"/v1/admin/jobs/{huge}", f"/v1/approvals/{huge}"):
        assert c.get(path, headers=R).status_code == 404, path
    assert c.post(f"/v1/approvals/{huge}/approve", headers=R).status_code == 404
    rpc = lambda params: c.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": "message/send", "params": params},
                                headers=R).json()
    assert rpc("str")["error"]["code"] == -32602
    assert rpc({"message": {"parts": "notalist"}})["error"]["code"] == -32602
    assert rpc({"message": "x"})["error"]["code"] == -32602
    r = c.post("/a2a", json={"jsonrpc": "2.0", "id": 1, "method": "tasks/get", "params": {"id": str(huge)}}, headers=R).json()
    assert r["error"]["code"] == -32001


# F-14 -- the audit limit cannot be lifted with a negative number
def test_audit_limit_is_clamped(app):
    c, _ = app
    ask(c, "robin", "stock")
    assert len(c.get("/api/audit?limit=-1", headers=R).json()) == 1


# F-20 -- someone else's turn or conversation looks like one that does not exist
def test_foreign_turns_and_conversations_look_missing(app):
    c, _ = app
    d = ask(c, "robin", "stock")
    alex = {"X-KORA-User": "alex"}
    assert c.get(f"/v1/answers/{d['turn']}", headers=alex).status_code == 404
    assert c.get("/v1/answers/999999", headers=alex).status_code == 404
    assert c.post("/v1/ask", json={"question": "more", "conversation_id": d["conversation"]}, headers=alex).status_code == 404
    assert c.post("/v1/ask", json={"question": "more", "conversation_id": 999999}, headers=alex).status_code == 404


# F-06, F-07 -- a decision that cannot be carried out leaves the draft pending with a clear status
def test_approve_without_sign_in_is_409_and_stays_pending(app, monkeypatch):
    c, k = app
    from kora import gateway
    from kora.connectors import NoSignIn
    ask(c, "sam", "make a quote for Bayside High")
    aid = k.store.q("SELECT id FROM approvals WHERE status='pending'")[0]["id"]

    def no_sign_in(*a, **kw):
        raise NoSignIn("erp signs in as the person, but there is no sign-in of a person for this call")
    monkeypatch.setattr(gateway.BACKEND, "apply", no_sign_in)
    r = c.post(f"/v1/approvals/{aid}/approve", headers=R)
    assert r.status_code == 409 and "approver" in r.json()["detail"] and "job" not in r.json()["detail"]
    assert k.store.approval(aid)["status"] == "pending"


def test_approve_while_gateway_is_down_is_503_and_stays_pending(app, monkeypatch):
    c, k = app
    from kora import gateway
    ask(c, "sam", "make a quote for Bayside High")
    aid = k.store.q("SELECT id FROM approvals WHERE status='pending'")[0]["id"]

    def refuse(request):
        raise httpx.ConnectError("connection refused")
    remote = gateway.RemoteBackend("http://gateway:8710", SECRET.encode(),
                                   client=httpx.Client(base_url="http://gateway:8710", transport=httpx.MockTransport(refuse)))
    monkeypatch.setattr(gateway, "BACKEND", remote)
    r = c.post(f"/v1/approvals/{aid}/approve", headers=R)
    assert r.status_code == 503 and "still pending" in r.json()["detail"]
    assert k.store.approval(aid)["status"] == "pending"
    assert c.post(f"/api/approvals/{aid}/approve", headers=R).status_code == 503


# F-17 -- a missing directory attribute is an error, not the filter value "from-directory"
def test_missing_directory_attribute_is_refused(app):
    _, k = app
    from kora.access import AccessDenied
    with pytest.raises(AccessDenied, match="region"):
        k.access.identity("y", ["TR-Finance-West"], {})
    assert k.access.identity("y", ["TR-Finance-West"], {"region": "west"}).scope == {"region": "west"}


# F-05 -- in auth mode oidc an on-behalf-of key can only name people listed under users:
def test_on_behalf_of_uses_users_not_dev_users_in_oidc(app):
    _, k = app
    from kora.access import Access, AccessDenied
    cfg = k.cfg
    cfg.auth = {"mode": "oidc"}
    a = Access(cfg)
    with pytest.raises(AccessDenied, match="users:"):
        a._identity_for_key({"name": "chat", "on_behalf_of": True}, "robin")
    cfg.users = {"pat": {"groups": ["TR-Sales"]}}
    assert a._identity_for_key({"name": "chat", "on_behalf_of": True}, "pat").roles == ["sales"]
    cfg.auth = {"mode": "dev"}
    assert "manager" in Access(cfg)._identity_for_key({"name": "chat", "on_behalf_of": True}, "robin").roles


# F-13 -- bench finds the demo through KORA_HOME when it is not next to the package
def test_bench_finds_the_demo(tmp_path, monkeypatch):
    from kora import bench
    assert (bench.demo_home() / "kora.yaml").exists()
    monkeypatch.setattr(bench, "__file__", str(tmp_path / "site" / "kora" / "bench.py"))
    monkeypatch.setenv("KORA_HOME", str(ROOT / "demo"))
    assert bench.demo_home() == ROOT / "demo"
    monkeypatch.setenv("KORA_HOME", str(tmp_path))
    with pytest.raises(SystemExit, match="demo company"):
        bench.demo_home()


# F-24 -- MCP: a refusal is a tool error
def test_mcp_refusal_is_marked_as_error(monkeypatch):
    from kora import mcp_server

    def handler(request):
        return httpx.Response(403, json={"detail": "only roles that approve drafts may decide"})
    monkeypatch.setattr(mcp_server, "_client", lambda: httpx.Client(base_url="http://kora", transport=httpx.MockTransport(handler)))
    line = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                       "params": {"name": "decide", "arguments": {"id": 1, "decision": "approve"}}}) + "\n"
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO(line))
    monkeypatch.setattr(sys, "stdout", out)
    mcp_server.main()
    res = json.loads(out.getvalue())["result"]
    assert res["isError"] is True and "403" in res["content"][0]["text"]
