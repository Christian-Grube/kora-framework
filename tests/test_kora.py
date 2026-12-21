"""End-to-end tests with the offline engine: admission, scope, gateway checks, approvals, pre-check, audit."""
import shutil, time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture()
def app(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    monkeypatch.setenv("KORA_KEY_CHAT", "chat-secret-123")
    monkeypatch.setenv("KORA_KEY_REPORTING", "report-secret-456")
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    a = create_app(k, start=True)
    yield TestClient(a), k
    k.stop()


def ask(client, user, text):
    r = client.post("/api/ask", json={"text": text, "wait": 20}, headers={"X-KORA-User": user})
    assert r.status_code == 200, r.text
    return r.json()


def test_unknown_user_is_rejected(app):
    c, _ = app
    assert c.post("/api/ask", json={"text": "hi"}, headers={"X-KORA-User": "mallory"}).status_code == 401


def test_admission_refuses_finance_for_staff(app):
    c, k = app
    d = ask(c, "alex", "sales figures for August")
    assert d["status"] == "answered"
    assert [j["status"] for j in d["jobs"]] == ["rejected"]
    assert "Not permitted" in d["answer"]
    assert k.store.one("SELECT count(*) n FROM audit WHERE kind='admission.denied'")["n"] == 1


def test_parallel_jobs_and_one_answer(app):
    c, _ = app
    d = ask(c, "robin", "Show me the stock and the sales figures")
    assert sorted(j["skill"] for j in d["jobs"]) == ["sales-report", "stock-keeper"]
    assert all(j["status"] == "done" for j in d["jobs"])
    assert "sales-report" in d["answer"] and "stock-keeper" in d["answer"]


def test_region_scope_limits_figures(app):
    c, _ = app
    west = ask(c, "jo", "sales figures")["answer"]
    everything = ask(c, "robin", "sales figures")["answer"]
    assert "west" in west and "all" in everything and west != everything


def test_gateway_refuses_command_outside_skill(app):
    _, k = app
    from kora import gateway
    from kora.access import Identity
    jid = k.store.add_job(conversation=None, turn=None, skill="stock-keeper", task="x", source="prompt",
                          ident=Identity("alex", roles=["staff"]), model="haiku", profile="read", status="running")
    with pytest.raises(gateway.GatewayError):
        gateway.invoke(k.store, k.skills, jid, "shop.sales.by_month", {})


def test_draft_needs_approval_and_approver(app):
    c, k = app
    ask(c, "sam", "make a quote for Bayside High")
    pend = c.get("/api/approvals", headers={"X-KORA-User": "robin"}).json()
    assert len(pend) == 1 and pend[0]["command"] == "quote.draft"
    assert c.post(f"/api/approvals/{pend[0]['id']}/approve", headers={"X-KORA-User": "sam"}).status_code == 403
    r = c.post(f"/api/approvals/{pend[0]['id']}/approve", headers={"X-KORA-User": "robin"})
    assert r.status_code == 200 and r.json()["applied"]["to"] == "Bayside High"


def test_precheck_zero_tokens_when_nothing_to_do(app):
    _, k = app
    from kora import gateway
    mb = gateway.REGISTRY["mailbox"]
    import importlib
    db = importlib.import_module(mb.commands["inbox.count"].fn.__module__)
    with db.db() as conn:
        conn.execute("UPDATE mails SET answered=1")
    jid = k.enqueue_scheduled("customer-mail")
    for _ in range(50):
        if k.store.job(jid)["status"] not in ("waiting", "running"):
            break
        time.sleep(0.1)
    j = k.store.job(jid)
    assert j["status"] == "empty" and j["tokens_in"] == 0


def test_conversation_belongs_to_its_user(app):
    c, _ = app
    d = ask(c, "robin", "stock")
    r = c.get(f"/api/turns/{d['turn']}", headers={"X-KORA-User": "alex"})
    assert r.status_code == 404                     # 1.8: the same answer as for a turn that does not exist


# ---------------------------------------------------------------- REST for API-only systems
def v1(client, key, question, on_behalf=None, bearer=False):
    h = {"Authorization": f"Bearer {key}"} if bearer else {"X-API-Key": key}
    if on_behalf:
        h["X-KORA-On-Behalf-Of"] = on_behalf
    return client.post("/v1/ask", json={"question": question, "timeout_seconds": 20}, headers=h)


def test_v1_fixed_identity_key(app):
    c, k = app
    r = v1(c, "report-secret-456", "sales figures for August")
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "answered" and d["jobs"][0]["status"] == "done"
    assert k.store.one("SELECT detail FROM audit WHERE kind='ask' ORDER BY id DESC")["detail"].count("reporting-tool") >= 1


def test_v1_key_as_bearer(app):
    c, _ = app
    assert v1(c, "report-secret-456", "sales figures", bearer=True).status_code == 200


def test_v1_on_behalf_of_applies_that_persons_roles(app):
    c, _ = app
    alex = v1(c, "chat-secret-123", "sales figures for August", on_behalf="alex").json()
    jo = v1(c, "chat-secret-123", "sales figures for August", on_behalf="jo").json()
    assert alex["jobs"][0]["status"] == "rejected" and "Not permitted" in alex["answer"]
    assert jo["jobs"][0]["status"] == "done" and "west" in jo["answer"]


def test_v1_untrusted_key_may_not_name_users(app):
    c, _ = app
    assert v1(c, "report-secret-456", "stock", on_behalf="robin").status_code == 403


def test_v1_unknown_key_and_unknown_user(app):
    c, _ = app
    assert v1(c, "wrong", "stock").status_code == 401
    assert v1(c, "chat-secret-123", "stock", on_behalf="mallory").status_code == 403


def test_v1_pending_approvals_and_skills(app):
    c, _ = app
    d = v1(c, "chat-secret-123", "make a quote for Bayside High", on_behalf="sam").json()
    assert d["pending_approvals"] and "Bayside High" in d["pending_approvals"][0]
    skills = c.get("/v1/skills", headers={"X-API-Key": "chat-secret-123", "X-KORA-On-Behalf-Of": "alex"}).json()
    assert {s["name"] for s in skills} == {"stock-keeper", "customer-mail"}


def test_openapi_describes_v1(app):
    c, _ = app
    spec = c.get("/openapi.json").json()
    ops = {op["operationId"] for p in spec["paths"].values() for op in p.values()}
    assert {"askKora", "getAnswer", "listMySkills", "health"} <= ops
    assert "X-API-Key" in str(spec["components"]["securitySchemes"])


# ---------------------------------------------------------------- 1.2: approval gate for other apps
R, S, A = ({"X-KORA-User": u} for u in ("robin", "sam", "alex"))


def quote(c):
    ask(c, "sam", "make a quote for Bayside High")
    return c.get("/v1/approvals", headers=S).json()[-1]


def test_v1_approvals_visible_to_requester_and_approver_only(app):
    c, _ = app
    a = quote(c)
    assert a["status"] == "pending" and a["action"].endswith("quote.draft") and a["requested_by"] == "sam"
    assert a["details"], "the full draft must be visible before deciding"
    assert any(x["id"] == a["id"] for x in c.get("/v1/approvals", headers=R).json())
    assert c.get("/v1/approvals", headers=A).json() == []
    assert c.get(f"/v1/approvals/{a['id']}", headers=A).status_code == 404


def test_v1_approve_applies_once_and_records_note(app):
    c, k = app
    a = quote(c)
    assert c.post(f"/v1/approvals/{a['id']}/approve", headers=S).status_code == 403
    r = c.post(f"/v1/approvals/{a['id']}/approve", json={"note": "ok, price checked"}, headers=R)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == "applied" and d["decided_by"] == "robin" and d["note"] == "ok, price checked"
    assert d["result"]["to"] == "Bayside High"
    assert c.post(f"/v1/approvals/{a['id']}/approve", headers=R).status_code == 409
    assert c.post(f"/v1/approvals/{a['id']}/reject", headers=R).status_code == 409
    assert k.store.one("SELECT count(*) n FROM audit WHERE kind='approval.applied'")["n"] == 1


@pytest.mark.keep_content
def test_v1_reject_changes_nothing_and_keeps_reason(app):
    c, k = app
    a = quote(c)
    r = c.post(f"/v1/approvals/{a['id']}/reject", json={"note": "price too low"}, headers=R)
    assert r.status_code == 200 and r.json()["status"] == "rejected" and r.json()["result"] is None
    assert k.store.approval(a["id"])["note"] == "price too low"
    rej = c.get("/v1/approvals", params={"status": "rejected"}, headers=S).json()
    assert [x["id"] for x in rej] == [a["id"]]
    assert c.get("/v1/approvals", params={"status": "nonsense"}, headers=R).status_code == 400


def test_four_eyes_principle(app):
    c, k = app
    a = quote(c)
    k.store.x("UPDATE approvals SET user='robin' WHERE id=?", (a["id"],))
    r = c.post(f"/v1/approvals/{a['id']}/approve", headers=R)
    assert r.status_code == 409 and "four-eyes" in r.json()["detail"]
    k.cfg.approvals["self_approval"] = True
    assert c.post(f"/v1/approvals/{a['id']}/approve", headers=R).status_code == 200


def test_chat_app_decides_on_behalf_of_the_person(app):
    c, k = app
    a = quote(c)
    as_alex = {"X-API-Key": "chat-secret-123", "X-KORA-On-Behalf-Of": "alex"}
    as_robin = {"X-API-Key": "chat-secret-123", "X-KORA-On-Behalf-Of": "robin"}
    assert c.post(f"/v1/approvals/{a['id']}/approve", headers=as_alex).status_code == 404
    r = c.post(f"/v1/approvals/{a['id']}/approve", headers=as_robin)
    assert r.status_code == 200 and r.json()["decided_by"] == "robin"
    import json as _j
    d = _j.loads(k.store.one("SELECT detail FROM audit WHERE kind='approval.applied'")["detail"])
    assert d["via"] == "chat-assistant"


def test_reporting_key_is_no_approver(app):
    c, _ = app
    a = quote(c)
    r = c.post(f"/v1/approvals/{a['id']}/approve", headers={"X-API-Key": "report-secret-456"})
    assert r.status_code == 404      # fixed identity: neither requester nor approver, draft is invisible


def test_webhook_is_signed(app, monkeypatch):
    import hashlib, hmac, json as _j, threading
    from kora import gateway
    got, done = [], threading.Event()
    def fake_post(url, body, headers):
        got.append((url, body, headers))
        if len(got) == 2:
            done.set()
    monkeypatch.setattr(gateway, "_post", fake_post)
    monkeypatch.setenv("KORA_WEBHOOK_URL", "https://app.example/kora")
    monkeypatch.setenv("KORA_WEBHOOK_SECRET", "hook-secret")
    c, _ = app
    a = quote(c)
    c.post(f"/v1/approvals/{a['id']}/reject", json={"note": "no"}, headers=R)
    assert done.wait(5)
    events = [h["X-KORA-Event"] for _, _, h in got]
    assert events == ["approval.created", "approval.decided"]
    for url, body, h in got:
        assert url == "https://app.example/kora"
        assert h["X-KORA-Signature"] == "sha256=" + hmac.new(b"hook-secret", body, hashlib.sha256).hexdigest()
    assert _j.loads(got[1][1])["data"]["status"] == "rejected"


def test_internal_api_still_decides(app):
    c, _ = app
    a = quote(c)
    assert c.post(f"/api/approvals/{a['id']}/maybe", headers=R).status_code == 400
    assert c.post(f"/api/approvals/{a['id']}/reject", headers=R).json() == {"rejected": a["id"]}


# ---------------------------------------------------------------- 1.2: admin tools
def test_admin_needs_admin_role(app):
    c, _ = app
    for path in ("/v1/admin/schedule", "/v1/admin/status", "/v1/admin/audit"):
        assert c.get(path, headers=S).status_code == 403
        assert c.get(path, headers={"X-API-Key": "report-secret-456"}).status_code == 403
    me = c.get("/v1/me", headers=R).json()
    assert me["admin"] is True and me["approver"] is True


def test_schedule_list_pause_resume_run(app):
    c, k = app
    sch = c.get("/v1/admin/schedule", headers=R).json()
    assert [e["skill"] for e in sch] == ["customer-mail", "reorder-check"]
    assert all(e["next_run"] and not e["paused"] for e in sch)
    p = c.post("/v1/admin/schedule/1/pause", headers=R).json()
    assert p["paused"] and p["paused_by"] == "robin" and p["next_run"] is None
    r = c.post("/v1/admin/schedule/1/run", headers=R).json()
    assert r["job"], "run now works while paused"
    for _ in range(100):
        if k.store.job(r["job"])["status"] not in ("waiting", "running"):
            break
        time.sleep(0.05)
    e = c.get("/v1/admin/schedule", headers=R).json()[0]
    assert e["last_job"] == r["job"] and e["last_status"] in ("done", "empty") and e["last_run"]
    assert not c.post("/v1/admin/schedule/1/resume", headers=R).json()["paused"]
    assert c.post("/v1/admin/schedule/9/pause", headers=R).status_code == 404
    kinds = [x["kind"] for x in c.get("/v1/admin/audit", params={"kind": "schedule."}, headers=R).json()]
    assert kinds == ["schedule.resumed", "schedule.run_now", "schedule.paused"]


def test_paused_entry_is_skipped_by_the_scheduler(app):
    c, k = app
    c.post("/v1/admin/schedule/2/pause", headers=R)
    k._next[2] = 0                       # due now
    time.sleep(2.5)
    assert k.store.one("SELECT count(*) n FROM jobs WHERE skill='reorder-check' AND source='schedule'")["n"] == 0
    assert k._next[2] > time.time()      # moved on to the next slot instead of piling up
    c.post("/v1/admin/schedule/2/resume", headers=R)
    k._next[2] = 0
    time.sleep(2.5)
    assert k.store.one("SELECT count(*) n FROM jobs WHERE skill='reorder-check' AND source='schedule'")["n"] == 1


def test_pause_survives_restart(app, tmp_path):
    c, k = app
    c.post("/v1/admin/schedule/1/pause", headers=R)
    from kora.runtime import Kora
    k2 = Kora(k.cfg, store=None)
    assert k2.schedule_view()[0]["paused"] is True


def test_admin_status_and_job(app):
    c, _ = app
    d = ask(c, "robin", "stock")
    s = c.get("/v1/admin/status", headers=R).json()
    assert {"queue", "running", "pool", "approvals", "today"} <= set(s)
    jid = d["jobs"][0]["id"]
    assert c.get(f"/v1/admin/jobs/{jid}", headers=R).json()["skill"] == "stock-keeper"
    assert c.get("/v1/admin/jobs/99999", headers=R).status_code == 404


def test_openapi_lists_new_operations(app):
    c, _ = app
    ops = {o["operationId"] for p in c.get("/openapi.json").json()["paths"].values() for o in p.values()}
    assert {"listApprovals", "getApproval", "approveDraft", "rejectDraft", "listSchedule", "pauseSchedule",
            "resumeSchedule", "runScheduleNow", "getStatus", "getAudit", "getJob", "whoAmI"} <= ops
