"""Privacy mode (1.8, the default): KORA does not keep what people ask and what it answers.

The database holds ids, status, skill, model, times and who asked; the text lives in the memory of the
instance that took the request and is dropped with the answer. The caller keeps the conversation and sends
what matters along. Drafts are the one thing kept with content, until they are decided or expire; a chain
that waits too long for one carries its remaining steps in the draft (way B) and runs them once approved."""
import shutil, sqlite3, time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
SECRET_Q = "Show stock of item ZEBRA-4711 for customer Quirinus"


@pytest.fixture()
def app(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    assert k.store.private
    yield TestClient(create_app(k, start=True)), k, home
    k.stop()


def wait_turn(k, tid, seconds=20):
    end = time.time() + seconds
    while time.time() < end:
        t = k.store.turn(tid)
        if t["status"] in ("answered", "failed"):
            return t
        time.sleep(0.05)
    raise AssertionError("turn did not finish")


def db_text(k) -> str:
    """Everything in the SQLite file, as one string."""
    con = sqlite3.connect(k.store.target)
    out = []
    for (t,) in con.execute("SELECT name FROM sqlite_master WHERE type='table'"):
        for row in con.execute(f"SELECT * FROM {t}"):   # nosec B608 - table names from sqlite_master
            out.append(" ".join(str(v) for v in row))
    con.close()
    return "\n".join(out)


def test_question_answer_and_results_never_reach_the_database(app):
    c, k, _ = app
    r = c.post("/api/ask", json={"text": SECRET_Q, "wait": 20}, headers={"X-KORA-User": "robin"}).json()
    assert r["status"] == "answered" and r["answer"]
    k.store.x("PRAGMA wal_checkpoint(FULL)") if k.store.kind == "sqlite" else None
    text = db_text(k)
    assert "ZEBRA-4711" not in text and "Quirinus" not in text
    assert r["answer"][:40] not in text
    assert not k.store.q("SELECT id FROM messages")
    ask = k.store.q("SELECT detail FROM audit WHERE kind='ask'")[0]["detail"]
    assert "text" not in ask and "Quirinus" not in ask


def test_answer_is_held_in_memory_and_expires(app, monkeypatch):
    c, k, _ = app
    tid = c.post("/api/ask", json={"text": "stock please", "wait": 20}, headers={"X-KORA-User": "robin"}).json()["turn"]
    assert c.get(f"/api/turns/{tid}", headers={"X-KORA-User": "robin"}).json()["answer"]
    assert not k.store.vault.get("turns", tid).get("question")          # question gone with the answer
    assert all(not k.store.vault.has("jobs", j["id"]) for j in k.store.q("SELECT id FROM jobs WHERE turn=?", (tid,)))
    k.store.vault.expire("turns", tid, 0)
    assert "no longer kept" in c.get(f"/api/turns/{tid}", headers={"X-KORA-User": "robin"}).json()["answer"]


def test_caller_sends_the_context_and_kora_forgets_it(app, monkeypatch):
    c, k, _ = app
    seen = {}
    real = k._plan

    def spy(tid):
        seen["ctx"] = k.store.turn(tid).get("context")
        return real(tid)
    monkeypatch.setattr(k, "_plan", spy)
    ctx = [{"role": "user", "text": "We talked about Quirinus"}, {"role": "kora", "text": "Yes"}]
    r = c.post("/api/ask", json={"text": "and his stock?", "wait": 20, "context": ctx}, headers={"X-KORA-User": "robin"})
    assert r.status_code == 200 and seen["ctx"] == ctx
    assert "Quirinus" not in db_text(k)
    assert c.post("/api/ask", json={"text": "x", "context": "nope"}, headers={"X-KORA-User": "robin"}).status_code == 422
    assert c.post("/api/ask", json={"text": "x", "context": [{"role": "user", "text": "y"}] * 21},
                  headers={"X-KORA-User": "robin"}).status_code == 422


def test_monitor_and_audit_show_no_text(app):
    c, k, _ = app
    c.post("/api/ask", json={"text": SECRET_Q, "wait": 20}, headers={"X-KORA-User": "robin"})
    s = c.get("/api/status", headers={"X-KORA-User": "robin"}).json()
    assert s["private"] and "Quirinus" not in str(s)
    assert "Quirinus" not in str(c.get("/api/audit", headers={"X-KORA-User": "robin"}).json())


def test_scrub_keeps_who_and_what_not_the_values():
    from kora.store import scrub
    d = scrub({"command": "erp.orders.list", "args": {"customer": "Quirinus"}, "text": "secret", "turn": 3,
               "error": "HTTPError: 500 for Quirinus"})
    assert d == {"command": "erp.orders.list", "arg_names": ["customer"], "turn": 3, "error": "HTTPError"}


def test_turns_of_a_stopped_instance_fail_instead_of_hanging(app):
    _, k, _ = app
    from kora.access import Identity
    ident = Identity(user="robin", roles=["finance-basic"], scope={})
    cid = k.store.new_conversation(ident)
    tid = k.store.x("INSERT INTO turns(conversation,status,created,home) VALUES(?,?,?,?)", (cid, "running", time.time(), "gone-1"))
    k.store.x("INSERT INTO jobs(conversation,turn,skill,status,created,home) VALUES(?,?,?,?,?,?)",
              (cid, tid, "stock-keeper", "waiting", time.time(), "gone-1"))
    k.store.reap()
    assert k.store.turn(tid)["status"] == "failed"
    assert k.store.one("SELECT status FROM jobs WHERE turn=?", (tid,))["status"] == "failed"


def test_other_instances_do_not_take_turns_or_jobs_they_cannot_read(app):
    _, k, _ = app
    from kora.access import Identity
    ident = Identity(user="robin", roles=["finance-basic"], scope={})
    cid = k.store.new_conversation(ident)
    tid = k.store.x("INSERT INTO turns(conversation,status,created,home) VALUES(?,?,?,?)", (cid, "planning", time.time(), "other"))
    assert k.store.claim_turn(k.instance) is None and k.store.claim_turn(k.instance, tid) is None
    k.store.x("INSERT INTO jobs(conversation,turn,skill,status,created,model,home) VALUES(?,?,?,?,?,?,?)",
              (cid, tid, "stock-keeper", "waiting", time.time(), "haiku", "other"))
    assert k.store.claim_next(None, {}, k.instance) is None


def test_approvals_expire_and_lose_their_content(app, monkeypatch):
    _, k, _ = app
    monkeypatch.setenv("KORA_APPROVAL_TTL", "0")
    aid = k.store.add_approval(job=1, user="sam", gateway="erp", command="quote.draft", summary="Quote for Quirinus",
                               payload={"customer": "Quirinus"})
    time.sleep(0.01)
    k.store.expire_approvals()                        # the scheduler's sweep may have been quicker
    a = k.store.approval(aid)
    assert a["status"] == "expired" and a["payload"] == {} and "Quirinus" not in str(a)


def test_purge_removes_old_metadata(app, monkeypatch):
    _, k, _ = app
    monkeypatch.setenv("KORA_KEEP_DAYS", "1")
    k.store.audit(user="robin", job=None, skill=None, kind="ask")
    k.store.x("UPDATE audit SET ts=?", (time.time() - 3 * 86400,))
    k.store.purge()                                   # the scheduler's sweep may have been quicker
    assert not k.store.q("SELECT id FROM audit WHERE ts<?", (time.time() - 2 * 86400,))


def test_chain_waiting_too_long_continues_after_approval_as_follow_up(app, monkeypatch):
    """Way B: the draft carries the remaining steps; approving it starts a new run whose answer is sent out."""
    c, k, _ = app
    sent = []
    from kora import gateway
    monkeypatch.setattr(gateway, "notify", lambda event, data: sent.append((event, data)))
    monkeypatch.setenv("KORA_APPROVAL_WAIT", "0")
    monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [
        {"id": "s", "skill": "stock-keeper", "task": "S: stock first"},
        {"id": "q", "skill": "quote-writer", "task": "Q: quote", "after": ["s"]},
        {"id": "m", "skill": "margin-check", "task": "M: margins after the quote", "after": ["q", "s"]}]})
    tid = c.post("/api/ask", json={"text": "stock, quote, margins", "wait": 0}, headers={"X-KORA-User": "sam"}).json()["turn"]
    end = time.time() + 20
    while time.time() < end and not k.store.q("SELECT id FROM approvals WHERE status='pending'"):
        time.sleep(0.05)
    aid = k.store.q("SELECT id FROM approvals WHERE status='pending'")[0]["id"]
    k.sweep_own()                                     # the chain gives up waiting
    t = wait_turn(k, tid)
    assert f"#{aid}" in t["answer"] and "runs on its own once it is approved" in t["answer"].replace("run on their own", "runs on its own") \
        or "approval" in t["answer"]
    fu = k.store.approval(aid)["follow_up"]
    assert [s["step"] for s in fu["steps"]] == ["m"] and fu["draft_step"] == "q" and "s" in fu["steps"][0]["earlier"]
    r = c.post(f"/v1/approvals/{aid}/approve", headers={"X-KORA-User": "robin"})
    assert r.status_code == 200, r.text
    end = time.time() + 20
    while time.time() < end and not any(e == "follow_up.answered" for e, _ in sent):
        time.sleep(0.05)
    ev = [d for e, d in sent if e == "follow_up.answered"]
    assert ev and ev[0]["approval"] == aid and ev[0]["user"] == "sam" and ev[0]["answer"]
    m = k.store.one("SELECT status FROM jobs WHERE turn=? AND skill='margin-check'", (ev[0]["turn"],))
    assert m["status"] == "done"
    a = k.store.approval(aid)
    assert a["follow_up"] is None and a["payload"] == {} and a["status"] == "applied"


def test_keep_content_restores_the_old_behaviour(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_KEEP_CONTENT", "1")
    from kora.store import Store
    s = Store(tmp_path / "k.db")
    assert not s.private


# ------------------------------------------------------------------ 1.8.1: findings of the second container test
def test_audit_keeps_error_kind_and_that_there_was_a_note_only():
    from kora.store import scrub
    assert scrub({"error": "no product matching 'ZZGW2'"})["error"] == "error"
    assert scrub({"error": "GatewayError: 500 for ZZ"})["error"] == "GatewayError"
    assert scrub({"note": "customer Quirinus is a fraud"}) == {"note": True}


def test_expired_draft_stops_the_chain_instead_of_letting_it_go_on(app):
    _, k, _ = app
    from kora.access import Identity
    ident = Identity(user="sam", roles=["sales"], scope={})
    cid = k.store.new_conversation(ident)
    tid = k.store.new_turn(cid, "q")
    k.store.set_turn(tid, status="running")
    a = k.store.add_job(conversation=cid, turn=tid, skill="quote-writer", task="a", source="prompt", ident=ident,
                        model="sonnet", profile="draft", status="done", step="a")
    # the draft exists (and has expired) before the step that waits for it, so the background sweep, should it run in
    # between, decides the same way as the call below
    aid = k.store.add_approval(job=a, user="sam", gateway="erp", command="quote.draft", summary="s", payload={})
    k.store.x("UPDATE approvals SET status='expired' WHERE id=?", (aid,))
    b = k.store.add_job(conversation=cid, turn=tid, skill="stock-keeper", task="b", source="prompt", ident=ident,
                        model="haiku", profile="read", status="blocked", step="b", waits_for=[a])
    k.store.release_blocked(tid)
    j = k.store.job(b)
    assert j["status"] == "failed" and "expired" in j["error"]


def test_step_names_from_the_model_are_not_stored_as_free_text():
    from kora.runtime import _plan_order
    order, _ = _plan_order([{"id": "fetch orders of Quirinus", "skill": "x"}, {"id": "b", "after": ["fetch orders of Quirinus"]}])
    keys = [k for k, _ in order]
    assert keys == ["1", "b"] and dict(order)["b"]["after"] == ["1"]
    order, _ = _plan_order([{"id": "b", "after": ["nonexistent step about Quirinus"]}])
    assert dict(order)["b"]["after"] == ["?"]


def test_same_draft_is_found_across_people_so_nothing_is_done_twice(app):
    _, k, _ = app
    aid = k.store.add_approval(job=1, user="sam", gateway="erp", command="quote.draft", summary="s", payload={"x": 1})
    assert k.store.open_draft_like("erp", "quote.draft", {"x": 1}) == aid
    assert k.store.open_draft_like("erp", "quote.draft", {"x": 1}, "sam") == aid


def test_follow_up_is_not_shown_to_approvers(app, monkeypatch):
    c, k, _ = app
    aid = k.store.add_approval(job=1, user="sam", gateway="erp", command="quote.draft", summary="s", payload={})
    k.store.set_follow_up(aid, {"draft_step": "q", "steps": [{"task": "secret task of Quirinus"}]})
    r = c.get("/api/approvals", headers={"X-KORA-User": "robin"}).json()
    assert r and "Quirinus" not in str(r)


def test_chunked_body_over_the_limit_is_refused(app, monkeypatch):
    c, _, _ = app
    from kora import server
    big = b'{"text": "' + b"x" * (server.MAX_BODY + 10) + b'"}'

    def gen():
        for i in range(0, len(big), 65536):
            yield big[i:i + 65536]
    r = c.post("/api/ask", content=gen(), headers={"X-KORA-User": "robin", "Content-Type": "application/json"})
    assert r.status_code == 413
    ok = c.post("/api/ask", content=iter([b'{"text": "stock", "wait": 10}']),
                headers={"X-KORA-User": "robin", "Content-Type": "application/json"})
    assert ok.status_code == 200, ok.text


def test_scheduled_job_of_a_stopped_instance_is_taken_by_another(app):
    _, k, _ = app
    from kora.access import Identity
    ident = Identity(user="scheduler", roles=[], scope={})
    jid = k.store.add_job(conversation=None, turn=None, skill="reorder-check", task="t", source="schedule", ident=ident,
                          model="haiku", profile="read")
    assert k.store.one("SELECT home FROM jobs WHERE id=?", (jid,))["home"] is None
    k.store.x("UPDATE jobs SET home='gone-2', status='waiting' WHERE id=?", (jid,))
    k.store.reap()
    assert k.store.one("SELECT home FROM jobs WHERE id=?", (jid,))["home"] is None


def test_purge_keeps_the_newest_approval_so_ids_are_not_reused(app, monkeypatch):
    _, k, _ = app
    monkeypatch.setenv("KORA_KEEP_DAYS", "1")
    ids = [k.store.add_approval(job=1, user="sam", gateway="erp", command="c", summary="s", payload={}) for _ in range(2)]
    k.store.x("UPDATE approvals SET status='applied', decided=?", (time.time() - 3 * 86400,))
    k.store.purge()
    left = [r["id"] for r in k.store.q("SELECT id FROM approvals")]
    assert left == [ids[-1]]
    assert k.store.add_approval(job=1, user="sam", gateway="erp", command="c", summary="s", payload={}) > ids[-1]


def test_admin_job_view_shows_no_request_text(app):
    c, k, _ = app
    tid = c.post("/api/ask", json={"text": SECRET_Q, "wait": 20}, headers={"X-KORA-User": "robin"}).json()["turn"]
    jid = k.store.q("SELECT id FROM jobs WHERE turn=?", (tid,))[0]["id"]
    r = c.get(f"/v1/admin/jobs/{jid}", headers={"X-KORA-User": "robin"})
    assert r.status_code in (200, 403) and "Quirinus" not in r.text


def test_expired_drafts_can_be_listed(app):
    c, _, _ = app
    assert c.get("/v1/approvals", params={"status": "expired"}, headers={"X-KORA-User": "robin"}).status_code == 200
