"""1.21: the skill bench. One skill on several models against the same cases: fixed rules, a judge, cost, and a
recommendation. Nothing in a bench takes effect and no text is kept."""
import json

import pytest

from kora import engine, skillbench as sb
from test_audit_193 import app, start  # noqa: F401  (fixture)

H = lambda u: {"X-KORA-User": u}  # noqa: E731
MAIL = {"id": 41, "sender": "kelly@bayside.example", "subject": "Windbreakers", "body": "Do you have 30 windbreakers?"}
CASES = {"threshold": 80, "rubric": ["answers the mail", "facts are right"], "cases": [
    {"name": "stock question", "task": "Answer the unanswered customer mails.",
     "returns": {"mailbox.inbox.unanswered": [MAIL], "warehouse.stock.get": [{"sku": "WB-90", "stock": 12}]},
     "expect": {"calls": ["mailbox.reply.draft"], "contains": ["12"]}}]}


class Models:
    """Three models: `good` drafts the right reply, `cheap` drafts a wrong number, `mute` drafts nothing.
    The judge gives `good` 9 and anything else 5 on every criterion."""

    def __init__(self):
        self.graded = []

    def work(self, system, task, tools, call_tool, model, max_steps=12):
        mails = call_tool("mailbox__inbox__unanswered", {})
        stock = call_tool("warehouse__stock__get", {"product": "windbreaker"})[0]["stock"]
        if model != "mute":
            call_tool("mailbox__reply__draft", {"mail_id": mails[0]["id"], "text": f"We have {stock if model != 'cheap' else 99} left."})
        n = {"good": 1000, "cheap": 100, "mute": 100, "fine": 400}[model]
        return engine.Result("Drafted a reply.", n, n // 10, 3, cache_read=n // 2)

    def complete(self, system, messages, model, max_tokens=2000):
        self.graded.append((model, system, messages[0]["content"]))
        pts = 9 if "have 12 left" in messages[0]["content"] else 5
        return engine.Result(json.dumps({"scores": [{"criterion": 1, "points": pts, "why": "w"}, {"criterion": 2, "points": pts, "why": "w"}]}), 200, 20)

    def engine_for(self, alias):
        return self


@pytest.fixture
def bench(app, monkeypatch):
    _, k = app
    k.engine = Models()
    k.cfg.budget = {"currency": "USD", "prices": {"good": {"in": 10, "out": 50}, "cheap": {"in": 1, "out": 5},
                                                 "mute": {"in": 1, "out": 5}, "fine": {"in": 4, "out": 20}, "sonnet": {"in": 3, "out": 15}}}
    monkeypatch.setattr(sb, "usable_models", lambda kora, wanted, skill: (list(wanted or [skill.model]), {}))
    return k


def test_fixed_rules_come_first_and_the_cheapest_good_model_is_recommended(bench):
    k = bench
    approvals, jobs = k.store.one("SELECT count(*) n FROM approvals")["n"], k.store.one("SELECT count(*) n FROM jobs")["n"]
    r = sb.run(k, "customer-mail", models=["good", "cheap", "mute"], cases=CASES, by="robin")
    m = {x["model"]: x for x in r["models"]}
    assert m["good"]["quality"] == 90 and m["good"]["enough"] and m["good"]["hard_errors"] == 0
    assert m["cheap"]["quality"] == 0 and m["cheap"]["hard_errors"] == 1 and not m["cheap"]["enough"]   # wrong number
    assert m["mute"]["hard_errors"] == 1
    assert r["recommended"] == "good" and r["by"] == "cost"
    failed = {x["model"]: x["failed"] for x in r["runs"]}
    assert failed["cheap"] == ["does not say '12'"] and failed["mute"][0] == "did not call mailbox.reply.draft"
    assert len(k.engine.graded) == 1                       # a run that broke a rule is not graded: no money for it
    # nothing took effect, nothing was queued
    assert k.store.one("SELECT count(*) n FROM approvals")["n"] == approvals
    assert k.store.one("SELECT count(*) n FROM jobs")["n"] == jobs
    # cost: 1000 in (500 of it from the cache at a tenth), 100 out, at 10 / 50 per million
    assert m["good"]["cost"] == pytest.approx((500 * 10 + 500 * 1 + 100 * 50) / 1e6)
    assert m["good"]["cache_share"] == 0.5 and m["good"]["requests"] == 3
    assert r["judging"]["runs"] == 1 and r["judging"]["tokens"] == 220
    assert sb.table(r).count("\n") == 4 and "recommended" in sb.table(r)


def test_the_cheaper_of_two_good_models_wins_and_the_judge_does_not_see_the_model(bench):
    k = bench
    r = sb.run(k, "customer-mail", models=["good", "fine"], cases=CASES)
    assert [x["enough"] for x in r["models"]] == [True, True]
    assert r["recommended"] == "fine"
    for _, system, content in k.engine.graded:
        assert "good" not in content and "fine" not in content
        assert "1. answers the mail" in system and "<task>" in content and "<knowledge>" in content and "have 12 left" in content
    r = sb.run(k, "customer-mail", models=["good", "fine"], cases=CASES, threshold=95)
    assert r["recommended"] is None                         # nobody reaches 95


def test_without_a_judge_quality_is_the_share_of_cases_that_pass(bench):
    r = sb.run(bench, "customer-mail", models=["good", "cheap"], cases=CASES, judge=False)
    m = {x["model"]: x for x in r["models"]}
    assert (m["good"]["quality"], m["cheap"]["quality"]) == (100, 0) and r["judge"] is None
    assert not bench.engine.graded and r["recommended"] == "good"


def test_only_numbers_are_kept_and_the_library_shows_them(app, bench):
    c, k = app
    r = sb.run(k, "customer-mail", models=["good", "cheap"], cases=CASES, by="robin")
    kept = k.store.one("SELECT content FROM settings WHERE name='bench:customer-mail'")["content"]
    assert "have 12 left" not in kept and "Windbreakers" not in kept and "unanswered customer mails" not in kept
    assert sb.last(k, "customer-mail")["recommended"] == "good"
    seen = c.get("/v1/library/skills/customer-mail", headers=H("kim")).json()["bench"]
    assert seen["recommended"] == "good" and seen["cases"] == 1 and "runs" not in seen and seen["stale"] is False
    k.skills["customer-mail"].instruction += " Be brief."
    assert c.get("/v1/library/skills/customer-mail", headers=H("kim")).json()["bench"]["stale"] is True
    a = [x for x in k.store.q("SELECT kind, detail FROM audit WHERE kind='skill.bench'")]
    assert len(a) == 1 and "have 12 left" not in a[0]["detail"]
    usage = {(x["kind"], x["model"]): x for x in k.store.q("SELECT * FROM usage")}
    assert usage[("bench", "good")]["tokens_in"] == 1000 and ("worker", "good") not in usage
    assert r["runs"][0]["answer"] == "Drafted a reply."   # the full result goes to the caller only


def test_a_bench_calls_no_draft_or_act_command_of_a_system(bench, monkeypatch):
    k, called = bench, []
    real = sb.gateway.BACKEND.call
    monkeypatch.setattr(sb.gateway.BACKEND, "call", lambda claims, full, *a, **kw: (called.append(full), real(claims, full, *a, **kw))[1])
    cases = {"cases": [{"task": "Answer the mails.", "returns": {"mailbox.inbox.unanswered": [MAIL]}}]}
    r = sb.run(k, "customer-mail", models=["good"], cases=cases, judge=False)
    assert called == ["warehouse.stock.get"]                # read and not fixed: asked; fixed and draft: not
    calls = r["runs"][0]["calls"]
    assert [x["command"] for x in calls] == ["mailbox.inbox.unanswered", "warehouse.stock.get", "mailbox.reply.draft"]
    assert "waiting for human approval" in calls[2]["result"]


def test_a_command_outside_the_skill_is_refused_in_a_bench_too(bench):
    k = bench
    k.engine.work = lambda system, task, tools, call_tool, model, max_steps=12: engine.Result(str(call_tool("purchasing__po__draft", {})))
    r = sb.run(k, "customer-mail", models=["good"], cases={"cases": [{"task": "t"}]}, judge=False)
    assert "may not call purchasing.po.draft" in r["runs"][0]["error"] and r["models"][0]["hard_errors"] == 1


def test_cases_are_checked_before_anything_runs(bench):
    k, mail = bench, bench.skills["customer-mail"]
    for bad, say in (({}, "needs a list"), ({"cases": [{"name": "x"}]}, "needs `task:`"),
                     ({"cases": [{"task": "t", "expects": {}}]}, "unknown key 'expects'"),
                     ({"cases": [{"task": "t", "expect": {"call": ["x"]}}]}, "expect takes"),
                     ({"cases": [{"task": "t"}], "threshold": 200}, "threshold"),
                     ({"cases": [{"name": "a", "task": "t"}, {"name": "a", "task": "u"}]}, "used twice")):
        with pytest.raises(sb.BenchError, match=say):
            sb.read_cases(bad)
    with pytest.raises(sb.BenchError, match="no skill nope"):
        sb.run(k, "nope", cases=CASES)
    assert sb.load_cases(k, mail)["cases"][0]["name"] == "stock question"      # the demo ships cases
    f = mail.path.parent / "typo.yaml"
    f.write_text("cases: [{task: t, expect: {calls: [mailbox.reply.send]}}]")
    with pytest.raises(sb.BenchError, match="not a command of customer-mail"):
        sb.load_cases(k, mail, str(f))


def test_a_used_up_budget_in_mode_stop_refuses_the_bench(bench):
    k = bench
    k.cfg.budget = {**k.cfg.budget, "month": 1, "at_limit": "stop"}
    k.store.count_usage("worker", "good", "customer-mail", 1_000_000, 0)
    with pytest.raises(sb.BenchError, match="budget of this month is used up"):
        sb.run(k, "customer-mail", models=["good"], cases=CASES)


def test_calibration_counts_pairs_the_human_rated_differently(bench):
    r = sb.run(bench, "customer-mail", models=["good", "fine"], cases=CASES)
    shown = sb.blind(r, seed=1)
    assert sorted(x["label"] for x in shown) == ["A", "B"] and {x["model"] for x in shown} == {"good", "fine"}
    q = {x["model"]: x["quality"] for x in r["runs"]}
    assert q["good"] == q["fine"] == 90                     # the judge sees no difference
    assert sb.calibrate(r, {("stock question", "good"): 5, ("stock question", "fine"): 2}) == {"pairs": 1, "agree": 0.5, "share": 0.5, "rated": 2}
    r["runs"][1]["quality"] = 50
    worse = r["runs"][1]["model"]
    other = "good" if worse == "fine" else "fine"
    assert sb.calibrate(r, {("stock question", other): 5, ("stock question", worse): 2})["share"] == 1.0
    assert sb.calibrate(r, {("stock question", other): 1, ("stock question", worse): 4})["share"] == 0.0
    assert sb.calibrate(r, {("stock question", other): 3, ("stock question", worse): 3})["share"] is None


def test_the_command_line_runs_the_demo_cases_offline(app, monkeypatch, capsys):
    from kora import cli, config
    _, k = app
    monkeypatch.setenv("KORA_ENGINE", "offline"); monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    monkeypatch.setenv("KORA_HOME", str(k.cfg.home))
    cli.main(["eval", "skill", "stock-keeper"])
    out = capsys.readouterr().out
    assert "2 case(s), fixed rules only" in out and "recommended: haiku" in out
    with pytest.raises(SystemExit, match="no skill nope"):
        cli.main(["eval", "skill", "nope"])
