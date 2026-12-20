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
    assert r.status_code == 403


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
