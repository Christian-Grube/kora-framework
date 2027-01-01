"""1.21: the skill bench. One skill on several models against the same cases: fixed rules, a judge, cost, and a
recommendation. Nothing in a bench takes effect and no text is kept."""
import json
from pathlib import Path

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
    k.cfg.models = {**k.cfg.models, **{m: f"claude-{m}" for m in ("good", "cheap", "mute", "fine")}}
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


# ---------------------------------------------------------------- 1.22: from the dashboard
def wait(c, name, t=8.0):
    import time
    end = time.time() + t
    while time.time() < end:
        v = c.get(f"/v1/library/skills/{name}/bench", headers=H("kim")).json()
        if not v["run"]["running"] and (v["run"]["total"] or v["run"]["error"]):
            return v
        time.sleep(0.05)
    raise AssertionError("the comparison did not end")


CASES_YAML = """threshold: 80
rubric: [answers the mail, facts are right]
cases:
  - name: stock question
    task: Answer the unanswered customer mails.
    returns:
      mailbox.inbox.unanswered: [{id: 41, sender: kelly@bayside.example, subject: Windbreakers, body: "Do you have 30 windbreakers?"}]
      warehouse.stock.get: [{sku: WB-90, stock: 12}]
    expect: {calls: [mailbox.reply.draft], contains: ["12"]}
"""


def test_cases_are_written_in_the_dashboard_and_come_before_the_file(app, bench):
    c, k = app
    v = c.get("/v1/library/skills/customer-mail/bench", headers=H("kim")).json()
    assert v["cases"]["source"] == "file" and v["cases"]["cases"] == 2 and v["last"] is None and not v["run"]["running"]
    assert c.post("/v1/library/skills/customer-mail/cases", json={"content": CASES_YAML}, headers=H("jo")).status_code == 403
    bad = c.post("/v1/library/skills/customer-mail/cases", json={"content": "cases: [{task: t, expect: {calls: [x.y]}}]"}, headers=H("kim"))
    assert bad.status_code == 400 and "not a command of customer-mail" in bad.json()["detail"]
    ok = c.post("/v1/library/skills/customer-mail/cases", json={"content": CASES_YAML}, headers=H("kim")).json()
    assert ok == {"source": "library", "content": CASES_YAML, "cases": 1, "problem": None, "open": []}
    assert sb.load_cases(k, k.skills["customer-mail"])["threshold"] == 80
    one = c.get("/v1/library/skills/customer-mail", headers=H("kim")).json()["bench_run"]
    assert one["cases"] == 1 and one["cases_source"] == "library" and one["running"] is False
    a = k.store.q("SELECT detail FROM audit WHERE kind='skill.cases'")
    assert len(a) == 1 and "Windbreakers" not in a[0]["detail"]
    back = c.post("/v1/library/skills/customer-mail/cases", json={"content": None}, headers=H("kim")).json()
    assert back["source"] == "file" and back["cases"] == 2
    assert c.get("/v1/library/skills/nope/bench", headers=H("kim")).status_code == 404


def test_a_comparison_started_in_the_dashboard_runs_in_the_background(app, bench):
    c, k = app
    c.post("/v1/library/skills/customer-mail/cases", json={"content": CASES_YAML}, headers=H("kim"))
    assert c.post("/v1/library/skills/customer-mail/bench", json={"models": ["good", "fine"]}, headers=H("jo")).status_code == 403
    r = c.post("/v1/library/skills/customer-mail/bench", json={"models": ["good", "fine", "cheap"]}, headers=H("kim"))
    assert r.status_code == 202
    v = wait(c, "customer-mail")
    assert v["run"] | {"started": 0} == {"running": False, "done": 3, "total": 3, "by": "kim", "started": 0, "error": None,
                                         "answers": True, "rated": False}
    assert v["last"]["recommended"] == "fine" and [m["model"] for m in v["last"]["models"]] == ["good", "fine", "cheap"]
    assert "runs" not in v["last"] and "have 12 left" not in json.dumps(v)
    # the answers: blind, only the two runs that passed, and only for people who may edit skills
    assert c.get("/v1/library/skills/customer-mail/bench/answers", headers=H("jo")).status_code == 403
    shown = c.get("/v1/library/skills/customer-mail/bench/answers", headers=H("kim")).json()
    assert [x["label"] for x in shown] == ["A", "B"] and all("model" not in x for x in shown)
    assert shown[0]["task"].startswith("Answer the unanswered") and shown[0]["calls"][0]["command"] == "mailbox.reply.draft"
    out = c.post("/v1/library/skills/customer-mail/bench/ratings", headers=H("kim"),
                 json={"ratings": [{"case": "stock question", "label": "A", "rating": 5}, {"case": "stock question", "label": "B", "rating": 2}]}).json()
    assert out["calibration"]["pairs"] == 1 and out["calibration"]["share"] == 0.5        # the judge saw no difference
    assert {x["model"] for x in out["reveal"]} == {"good", "fine"} and sorted(out["human"].values()) == [2, 5]
    kept = sb.last(k, "customer-mail")
    assert kept["calibration"]["share"] == 0.5 and sorted(kept["human"].values()) == [2, 5]
    assert c.post("/v1/library/skills/customer-mail/bench/ratings", json={"ratings": [{"case": "x", "label": "A", "rating": 9}]},
                  headers=H("kim")).status_code == 400
    k.bench._full["customer-mail"]["at"] -= 4000           # an hour later the answers are gone
    gone = c.get("/v1/library/skills/customer-mail/bench/answers", headers=H("kim"))
    assert gone.status_code == 400 and "kept for an hour" in gone.json()["detail"]
    assert "customer-mail" not in k.bench._full


def test_a_second_comparison_waits_for_the_first_and_a_wrong_start_says_why(app, bench, monkeypatch):
    c, k = app
    k.bench._mark("customer-mail", running=True, done=1, total=6, by="lee", started=1.0)
    r = c.post("/v1/library/skills/customer-mail/bench", json={}, headers=H("kim"))
    assert r.status_code == 409 and "running already" in r.json()["detail"]
    assert c.get("/v1/library/skills/customer-mail", headers=H("kim")).json()["bench_run"]["running"] is True
    monkeypatch.setattr(sb.Runs, "STALE", 0)               # its instance stopped: not running for ever
    assert c.get("/v1/library/skills/customer-mail/bench", headers=H("kim")).json()["run"]["running"] is False
    r = c.post("/v1/library/skills/quote-writer/bench", json={}, headers=H("kim"))
    assert r.status_code == 400 and "no test cases for quote-writer yet" in r.json()["detail"]


def test_the_model_of_a_comparison_becomes_a_proposal(app, bench):
    c, k = app
    sb.run(k, "customer-mail", models=["sonnet", "good"], cases=CASES, by="kim")
    assert c.post("/v1/library/skills/customer-mail/bench/adopt", json={"model": "opus"}, headers=H("kim")).status_code == 400
    assert c.post("/v1/library/skills/customer-mail/bench/adopt", json={"model": "sonnet"}, headers=H("kim")).status_code == 409
    r = c.post("/v1/library/skills/customer-mail/bench/adopt", json={"model": "good"}, headers=H("kim"))
    assert r.status_code == 201, r.text
    p = r.json()
    assert "model: good" in p["content"] and "model: sonnet" not in p["content"] and p["status"] == "proposed"
    assert p["note"].startswith("Model sonnet -> good, from the comparison of ") and "quality 90 of 100" in p["note"]
    assert k.skills["customer-mail"].model == "sonnet"      # nothing changes until someone releases it


def test_cost_per_run_is_given_for_a_quiet_day(bench):
    k = bench
    work = k.engine.work
    k.engine.work = lambda *a, **kw: engine.Result("Drafted. 12", 1000, 100, 3, cache_read=800, cache_write=0, cache_first=600) if work(*a, **kw) else None
    r = sb.run(k, "customer-mail", models=["good"], cases=CASES, judge=False)
    m = r["models"][0]
    assert m["cost_bench"] == pytest.approx((200 * 10 + 800 * 1 + 100 * 50) / 1e6)
    # the 600 tokens the first request read were left by the run before: on a quiet day they cost the normal price
    # (this model reports no cache writes, so its platform charges none)
    assert m["cost"] == pytest.approx((800 * 10 + 200 * 1 + 100 * 50) / 1e6)
    s = engine._Sum(); s.add(10, 5, read=70, write=0); s.add(10, 5, read=90, write=20)
    assert s.result("x").cache_first == 70 and s.result("x").cache_read == 160


def test_models_of_two_vendors_are_compared_in_one_bench(app, monkeypatch):
    """A Claude model and an OpenAI-compatible one, each through its own engine; the endpoint is simulated."""
    _, k = app
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")

    class Endpoint:
        def __init__(self):
            self.n = 0

        def __call__(self, url, headers, body):
            self.n += 1
            if self.n % 2:              # first request of a run: ask for the stock; the platform read 400 of 500 from its cache
                msg = {"content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "warehouse__stock__get", "arguments": '{"product": "windbreaker"}'}}]}
                return {"choices": [{"message": msg, "finish_reason": "tool_calls"}],
                        "usage": {"prompt_tokens": 500, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 400}}}
            return {"choices": [{"message": {"content": "We have 12 windbreakers."}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 600, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 500}}}

    class Claude:
        def work(self, system, task, tools, call_tool, model, max_steps=12):
            call_tool("warehouse__stock__get", {"product": "windbreaker"})
            return engine.Result("12 windbreakers are left.", 1100, 30, 2, cache_read=900, cache_write=100, cache_first=400)

    spec = {"engine": "openai", "id": "gpt-x", "quality": "standard"}
    k.cfg.models = {**k.cfg.models, "gpt": spec}
    k.engine = engine.Router(k.cfg, {"gpt": engine.OpenAIEngine(k.cfg, "gpt", spec, post=Endpoint()), "haiku": Claude()})
    k.cfg.budget = {"currency": "USD", "prices": {"gpt": {"in": 2, "out": 8}, "haiku": {"in": 1, "out": 5}}}
    cases = {"cases": [{"task": "How many windbreakers are left?", "returns": {"warehouse.stock.get": [{"sku": "WB-90", "stock": 12}]},
                        "expect": {"calls": ["warehouse.stock.get"], "contains": ["12"]}}]}
    r = sb.run(k, "stock-keeper", models=["gpt", "haiku"], cases=cases, judge=False)
    m = {x["model"]: x for x in r["models"]}
    assert m["gpt"]["passed"] == m["haiku"]["passed"] == 1 and m["gpt"]["platform"] != m["haiku"]["platform"]
    assert m["gpt"]["tokens"] == 1130 and m["gpt"]["requests"] == 2
    # gpt: 1100 in, 900 of it from the cache at a tenth, 30 out. Its platform charges no cache writing, so on a
    # quiet day the 400 its first request read cost the normal input price
    assert m["gpt"]["cost_bench"] == pytest.approx((200 * 2 + 900 * 0.2 + 30 * 8) / 1e6)
    assert m["gpt"]["cost"] == pytest.approx((600 * 2 + 500 * 0.2 + 30 * 8) / 1e6)
    # haiku writes its cache: the 400 count as written, at five quarters of the input price
    assert m["haiku"]["cost_bench"] == pytest.approx((100 * 1 + 900 * 0.1 + 100 * 1.25 + 30 * 5) / 1e6)
    assert m["haiku"]["cost"] == pytest.approx((100 * 1 + 500 * 0.1 + 500 * 1.25 + 30 * 5) / 1e6)
    assert r["recommended"] == "haiku"


# ---------------------------------------------------------------------------------------------- audit of 1.22.1
READS = """cases:
  - name: figures
    task: What was the revenue in March 1996?
"""


def test_a_comparison_in_the_dashboard_runs_as_the_person_who_starts_it(app, bench):
    """kim edits skills but has no business role: through a bench she reads nothing from a system, in nobody's name."""
    c, k = app
    assert c.post("/v1/library/skills/sales-report/cases", json={"content": READS}, headers=H("kim")).status_code == 200
    r = c.post("/v1/library/skills/sales-report/bench", json={"models": ["good"]}, headers=H("kim"))
    assert r.status_code == 400 and "reads nothing from the systems" in r.json()["detail"] and "returns:" in r.json()["detail"]
    as_jo = READS + "    as: jo\n"
    c.post("/v1/library/skills/sales-report/cases", json={"content": as_jo}, headers=H("kim"))
    r = c.post("/v1/library/skills/sales-report/bench", json={"models": ["good"]}, headers=H("kim"))
    assert r.status_code == 400 and "as: jo is for the command line" in r.json()["detail"]
    assert c.get("/v1/library/skills/sales-report/bench", headers=H("kim")).json()["reads"] == "fixed"
    assert c.get("/v1/library/skills/customer-mail/bench", headers=H("robin")).json()["cases"]["content"] is None   # view only
    assert k.store.one("SELECT count(*) n FROM audit WHERE kind='skill.bench'")["n"] == 0


def test_the_answers_belong_to_the_person_who_started_the_comparison(app, bench):
    c, k = app
    c.post("/v1/library/skills/customer-mail/cases", json={"content": CASES_YAML}, headers=H("kim"))
    assert c.post("/v1/library/skills/customer-mail/bench", json={"models": ["good", "fine"]}, headers=H("kim")).status_code == 202
    wait(c, "customer-mail")
    assert c.get("/v1/library/skills/customer-mail/bench", headers=H("lee")).json()["run"]["answers"] is False
    other = c.get("/v1/library/skills/customer-mail/bench/answers", headers=H("lee"))
    assert other.status_code == 400 and "only kim" in other.json()["detail"]
    one = [{"case": "stock question", "label": "A", "rating": 4}]
    r = c.post("/v1/library/skills/customer-mail/bench/ratings", json={"ratings": one}, headers=H("kim"))
    assert r.status_code == 400 and "Rate every answer" in r.json()["detail"] and "reveal" not in r.text
    half = [{"case": "stock question", "label": "A", "rating": 4.5}, {"case": "stock question", "label": "B", "rating": True}]
    assert c.post("/v1/library/skills/customer-mail/bench/ratings", json={"ratings": half}, headers=H("kim")).status_code == 400
    assert sb.last(k, "customer-mail").get("human") is None
    row = k.store.one("SELECT detail FROM audit WHERE kind='skill.bench' ORDER BY id DESC LIMIT 1")
    assert '"run_as": "kim"' in row["detail"] and '"reads": "fixed"' in row["detail"]


def test_cases_have_limits_and_take_no_yaml_aliases(app, bench):
    c, k = app
    bomb = "cases:\n  - task: x\n    returns:\n      warehouse.stock.get: [&a [1, 2], *a, *a]\n"
    r = c.post("/v1/library/skills/customer-mail/cases", json={"content": bomb}, headers=H("kim"))
    assert r.status_code == 400 and "aliases" in r.json()["detail"]
    many = "cases:\n" + "".join(f"  - task: t{i}\n" for i in range(sb.MAX_N + 1))
    r = c.post("/v1/library/skills/customer-mail/cases", json={"content": many}, headers=H("kim"))
    assert r.status_code == 400 and "at most 50" in r.json()["detail"]
    r = c.post("/v1/library/skills/customer-mail/cases", json={"content": "cases: [\n  - task: x\n   bad"}, headers=H("kim"))
    assert r.status_code == 400 and "line " in r.json()["detail"]
    assert c.post("/v1/library/skills/customer-mail/cases", json={}, headers=H("kim")).status_code == 422       # null is said, not implied


def test_a_model_name_is_a_name(app, monkeypatch):
    c, k = app
    for bad in ["a\\1b", "claude-x\nprecheck: mailbox.inbox.unanswered", "claude-haiku; rm -rf", "x" * 81]:
        assert c.post("/v1/library/skills/customer-mail/bench", json={"models": [bad]}, headers=H("kim")).status_code == 422
        assert c.post("/v1/library/skills/customer-mail/bench/adopt", json={"model": bad}, headers=H("kim")).status_code == 422
    r = c.post("/v1/library/skills/customer-mail/bench", json={"models": ["gpt-99"]}, headers=H("kim"))
    assert r.status_code == 400 and "not defined in models" in r.json()["detail"]


def test_a_model_the_judge_did_not_grade_on_every_case_is_not_recommended(bench):
    k = bench
    rows = [{"model": "good", "failed": [], "quality": 100.0 if i == 0 else None, "judge_error": None if i == 0 else "x", "tokens_in": 10,
             "tokens_out": 10, "requests": 1, "cache_read": 0, "cache_write": 0, "cache_first": 0, "seconds": 1.0, "cost": 0.01}
            for i in range(10)]
    m = sb.totals(k, rows, ["good"], 85, True)
    assert m["models"][0]["ungraded"] == 9 and m["models"][0]["enough"] is False and m["recommended"] is None


def test_a_comparison_in_which_no_run_worked_keeps_the_last_result(app, bench, monkeypatch):
    c, k = app
    c.post("/v1/library/skills/customer-mail/cases", json={"content": CASES_YAML}, headers=H("kim"))
    c.post("/v1/library/skills/customer-mail/bench", json={"models": ["good", "fine"]}, headers=H("kim"))
    before = wait(c, "customer-mail")["last"]["at"]

    def broken(*a, **kw):
        raise RuntimeError("404 model not found")
    monkeypatch.setattr(k.engine, "work", broken)
    c.post("/v1/library/skills/customer-mail/bench", json={"models": ["good"]}, headers=H("kim"))
    v = wait(c, "customer-mail")
    assert "no run worked" in v["run"]["error"] and v["last"]["at"] == before


def test_the_result_is_stale_when_the_cases_change_and_adopt_refuses_it(app, bench):
    c, k = app
    c.post("/v1/library/skills/customer-mail/cases", json={"content": CASES_YAML}, headers=H("kim"))
    c.post("/v1/library/skills/customer-mail/bench", json={"models": ["good", "fine", "cheap"]}, headers=H("kim"))
    wait(c, "customer-mail")
    r = c.post("/v1/library/skills/customer-mail/bench/adopt", json={"model": "cheap"}, headers=H("kim"))
    assert r.status_code in (400, 409) and "did not reach the bar" in json.dumps(r.json())
    c.post("/v1/library/skills/customer-mail/cases", json={"content": CASES_YAML.replace("80", "70")}, headers=H("kim"))
    assert c.get("/v1/library/skills/customer-mail", headers=H("kim")).json()["bench"]["stale"] is True
    r = c.post("/v1/library/skills/customer-mail/bench/adopt", json={"model": "fine"}, headers=H("kim"))
    assert r.status_code in (400, 409) and "run it again" in json.dumps(r.json())


def test_the_result_names_the_case_and_the_rule_a_model_broke(bench):
    """1.39.1: which case failed on which model, and why. The reason is a rule of the test case, never an answer."""
    r = sb.run(bench, "customer-mail", models=["good", "cheap"], cases=CASES, judge=False)
    m = {x["model"]: x for x in r["models"]}
    assert m["good"]["failures"] == [] and len(m["cheap"]["failures"]) == m["cheap"]["hard_errors"] > 0
    f = m["cheap"]["failures"][0]
    assert f["case"] in {c["name"] for c in CASES["cases"]} and f["why"] and all(
        w.startswith(("did not call ", "called ", "does not say ", "says ", "the run stopped: ", "stopped after")) for w in f["why"])
    kept = sb.summary(r)
    assert kept["models"][1]["failures"] and "runs" not in kept and "tasks" not in kept


def test_a_placeholder_must_be_filled_in_before_a_comparison_runs(bench):
    cases = {"cases": [{"name": "open one", "task": "What do we know about <<name of an existing customer>>?"}]}
    with pytest.raises(sb.BenchError, match="placeholders.*open one"):
        sb.run(bench, "customer-mail", models=["good"], cases=cases, judge=False)
    assert not sb.PLACEHOLDER.search("Is 3 << 4 and 5 >> 2?")


def test_the_page_names_the_cases_that_wait_for_a_real_entry(bench):
    """1.41.2: the dashboard says before the start which cases hold a placeholder, and blocks the start."""
    skill = bench.skills["customer-mail"]
    text = "cases:\n- name: open one\n  task: What do we know about <<name of an existing customer>>?\n- name: done\n  task: What do we know about Acme?\n"
    assert sb.save_cases(bench, skill, text, "kim")["open"] == ["open one"]
    assert sb.save_cases(bench, skill, text.replace("<<name of an existing customer>>", "Acme"), "kim")["open"] == []
    js = (Path(__file__).resolve().parent.parent / "kora" / "monitor" / "kora.js").read_text()
    assert "run.cases == null || open.length ? 'disabled'" in js and "Fill in the test cases first." in js
