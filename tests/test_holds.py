"""1.20: work that is held back instead of failing or running for nothing. A pre-check that names its work by keys,
a budget that stops new work, a model that is not reachable."""
import importlib
import time

import pytest
import yaml

from kora import engine, gateway, health, schema, watch
from test_audit_193 import ask, app, start  # noqa: F401  (fixture)

H = lambda u: {"X-KORA-User": u}  # noqa: E731


def settle(k, jid, states=("waiting", "running"), t=8.0):
    end = time.time() + t
    while time.time() < end and k.store.job(jid)["status"] in states:
        time.sleep(0.05)
    return k.store.job(jid)


def draft(k, key, command="reply.draft", gw="mailbox"):
    return k.store.add_approval(job=1, user="x", gateway=gw, command=command, summary="s", payload={}, key=key)


# ---------------------------------------------------------------- pre-check with keys
def test_a_pre_check_may_return_a_number_or_the_keys_of_its_work(app):
    _, k = app
    mail = k.skills["customer-mail"]
    assert k._open_work(mail, 0) == (False, []) and k._open_work(mail, 3) == (True, [])
    assert k._open_work(mail, []) == (False, []) and k._open_work(mail, ["reply to mail 1"]) == (True, [])
    draft(k, "reply to mail 1")
    assert k._open_work(mail, ["reply to mail 1"]) == (False, ["reply to mail 1"])
    assert k._open_work(mail, {"keys": ["reply to mail 1", "reply to mail 2"]}) == (True, ["reply to mail 1"])
    assert k._open_work(mail, {"kora_guard": "note", "data": ["reply to mail 1"]}) == (False, ["reply to mail 1"])
    assert k._open_work(mail, ["reply to mail 1", {"withheld": True}]) == (True, ["reply to mail 1"])   # unreadable: work
    draft(k, "reply to mail 9", command="po.draft", gw="purchasing")       # a draft of a command the skill does not have
    assert k._open_work(mail, ["reply to mail 9"]) == (True, [])


def test_work_whose_draft_waits_for_a_human_does_not_wake_the_model(app):
    _, k = app
    keys = gateway.REGISTRY["mailbox"].commands["inbox.open"].fn(None)
    assert len(keys) >= 2
    for key in keys:
        draft(k, key)
    db = importlib.import_module(gateway.REGISTRY["mailbox"].commands["inbox.open"].fn.__module__)
    with db.db() as conn:                                           # a day later the mailbox offers its mails again
        conn.execute("UPDATE mails SET offered=NULL, drafted=NULL")
    j = settle(k, k.enqueue_scheduled("customer-mail"))
    assert j["status"] == "empty" and j["tokens_in"] == 0
    assert not k.store.q("SELECT id FROM audit WHERE kind='gateway.draft_exists'")
    k.store.x("UPDATE approvals SET status='rejected' WHERE draft_key=?", (keys[0],))   # decided: that mail is work again
    with db.db() as conn:
        conn.execute("UPDATE mails SET offered=NULL, drafted=NULL")
    assert settle(k, k.enqueue_scheduled("customer-mail"))["status"] == "done"


# ---------------------------------------------------------------- budget
def spend(k, at_limit):
    k.cfg.budget = {"currency": "EUR", "month": 2, "prices": {"sonnet": {"in": 3, "out": 15}},
                    **({"at_limit": at_limit} if at_limit else {})}
    k.store.count_usage("worker", "sonnet", "sales-report", 1_000_000, 0, 1)        # 3 EUR
    k.budget._at = 0


def test_a_budget_that_only_warns_holds_nothing(app):
    c, k = app
    spend(k, None)
    assert k.budget.state() is None and ask(c, "alex", "how many lamps are in stock?").status_code == 200
    assert k.enqueue_scheduled("reorder-check")
    assert "budget_reached" in {f["rule"] for f in watch.findings(k)}


def test_hold_scheduled_stops_the_schedule_and_lets_people_ask(app):
    c, k = app
    spend(k, "hold_scheduled")
    assert k.enqueue_scheduled("reorder-check") is None and k.enqueue_scheduled("reorder-check") is None
    assert len(k.store.q("SELECT id FROM audit WHERE kind='budget.held'")) == 1         # said once, not every ten minutes
    assert ask(c, "alex", "how many lamps are in stock?").status_code == 200
    r = c.post("/v1/admin/schedule/1/run", headers=H("robin"))
    assert r.status_code == 402 and "budget" in r.json()["detail"]
    s = c.get("/api/status", headers=H("robin")).json()
    assert s["holds"]["budget"] == {"mode": "hold_scheduled", "spent": 3.0, "month": 2, "currency": "EUR"}
    assert "budget_held" in {f["rule"] for f in watch.findings(k)}


def test_stop_refuses_new_questions_too(app):
    c, k = app
    spend(k, "stop")
    r = ask(c, "alex", "how many lamps are in stock?")
    assert r.status_code == 402 and "3.0 of 2 EUR" in r.json()["detail"]
    assert k.enqueue_scheduled("reorder-check") is None
    assert not k.store.q("SELECT id FROM turns") and k.store.q("SELECT id FROM audit WHERE kind='budget.refused'")
    assert c.get("/api/status", headers=H("alex")).json()["holds"]["budget"]["mode"] == "stop"   # the person sees why
    assert "budget_stopped" in {f["rule"] for f in watch.findings(k)}
    k.cfg.budget["month"] = 50                                      # raised: work starts again
    k.budget._at = 0
    assert ask(c, "alex", "how many lamps are in stock?").status_code == 200


def test_at_limit_is_checked_in_kora_yaml():
    base = "company: X\nbudget:\n  month: 50\n  prices:\n    sonnet: {in: 3, out: 15}\n  at_limit: "
    assert schema.kora_yaml(yaml.safe_load(base + "stop"))["budget"]["at_limit"] == "stop"
    with pytest.raises(ValueError, match="at_limit"):
        schema.kora_yaml(yaml.safe_load(base + "sometimes"))
    with pytest.raises(ValueError, match="needs budget.month"):
        schema.kora_yaml({"company": "X", "budget": {"at_limit": "stop"}})


# ---------------------------------------------------------------- a model that is not reachable
def test_which_errors_are_the_platform_and_which_are_the_request():
    E = engine.EngineError
    assert health.outage(E("model opus: endpoint not reachable")) == "not reachable"
    assert health.outage(E("model opus: no answer in time")) == "no answer in time"
    assert health.outage(E("model opus: HTTP 429")) == "rate limit (HTTP 429)"
    assert health.outage(E("model opus: HTTP 503")) == "platform error (HTTP 503)"
    assert health.outage(E("model opus: the platform refused the credentials (HTTP 401)")) == "credentials missing or refused"
    assert health.outage(E("model opus: HTTP 400")) is None and health.outage(E("model opus: answer is not JSON")) is None
    assert health.outage(ValueError("not reachable")) is None       # only what the engine itself reports
    sdk = type("APIConnectionError", (Exception,), {})
    busy = type("InternalServerError", (Exception,), {"status_code": 529})
    assert health.outage(sdk()) == "not reachable" and health.outage(busy()) == "platform error (HTTP 529)"


class Down(engine.OfflineEngine):
    """An engine whose platform is gone until told otherwise."""
    def __init__(self, cfg):
        super().__init__(cfg)
        self.delay, self.up, self.planner_up, self.calls = 0, False, False, 0

    def work(self, *a, **kw):
        self.calls += 1
        if not self.up:
            raise engine.EngineError("model haiku: endpoint not reachable")
        return super().work(*a, **kw)

    def plan(self, *a, **kw):
        self.calls += 1
        if not self.planner_up:
            raise engine.EngineError("model sonnet: HTTP 503")
        return super().plan(*a, **kw)


def test_a_scheduled_job_waits_while_its_model_is_down_and_runs_when_it_is_back(app):
    c, k = app
    k.engine = Down(k.cfg)
    k.engine.planner_up = True
    jid = k.enqueue_scheduled("reorder-check")
    end = time.time() + 8
    while time.time() < end and not k.health.down():
        time.sleep(0.05)
    model = k.skills["reorder-check"].model
    assert k.health.down()[model]["why"] == "not reachable" and k.health.held() == {model}
    time.sleep(0.3)
    assert k.store.job(jid)["status"] == "waiting" and k.engine.calls == 1          # held: not tried again and again
    s = c.get("/api/status", headers=H("robin")).json()["holds"]["models"]
    assert (s[0]["model"], s[0]["why"], s[0]["waiting"]) == (model, "not reachable", 1)
    f = {x["rule"]: x for x in watch.findings(k)}["model_down"]
    assert f["subject"] == model and "not reachable" in f["text"]
    assert k.store.q("SELECT id FROM audit WHERE kind='model.down'")

    r = ask(c, "alex", "how many lamps are in stock?", t=8).json()                   # a person asks for the same model
    assert any(j["status"] == "failed" and "not reachable" in (j["error"] or "") for j in r["jobs"]), r
    assert k.engine.calls == 2                                                      # planned, then answered without a worker call

    k.engine.up = True
    with k.health._lock:                                                            # the pause is over
        k.health._state[model]["next"] = 0
        k.health._save()
    assert settle(k, jid)["status"] in ("done", "empty")
    assert k.health.down() == {} and k.store.q("SELECT id FROM audit WHERE kind='model.up'")
    assert c.get("/api/status", headers=H("robin")).json()["holds"]["models"] == []


def test_a_planner_that_is_down_answers_at_once(app):
    c, k = app
    k.engine = Down(k.cfg)
    orch = k.cfg.orchestrator_model
    first = ask(c, "alex", "how many lamps are in stock?").json()
    assert first["status"] == "failed" and "not reachable right now (platform error (HTTP 503))" in first["answer"]
    assert orch in k.health.held()
    again = ask(c, "alex", "how many lamps are in stock?").json()
    assert again["status"] == "failed" and "not reachable" in again["answer"] and k.engine.calls == 1
    assert k.health.down()[orch]["step"] == 0                       # a refused question is not a second failure
