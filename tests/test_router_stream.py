"""1.26: a request reaches its workers sooner. The plan is read while the orchestrator writes it, and a job that
waits for nothing starts at once. A router (a fast model, off by default) sends a question that one skill answers
straight to that skill's worker, and leaves everything else to the planner."""
import json, shutil, threading, time
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from kora import engine as engine_mod
from kora.planstream import JobFeed
from kora.runtime import _job_keys, _plan_order

ROOT = Path(__file__).resolve().parent.parent

PLAN = {"answer": "", "not_planned": "", "jobs": [
    {"id": "s", "skill": "stock-keeper", "task": "Stock of all {items} with \"quotes\" and [brackets]"},
    {"id": "v", "skill": "sales-report", "task": "Sales of 1996-08"},
    {"id": "m", "skill": "margin-check", "task": "Margins of the products found", "after": ["s"]}]}


# ------------------------------------------------------------------ reading the plan as it arrives
def test_jobs_are_read_as_soon_as_they_are_complete():
    text = "```json\n" + json.dumps({"answer": 'Say "jobs": [ {"skill": "fake"} ] here', **{k: v for k, v in PLAN.items() if k != "answer"}}, indent=1) + "\n```"
    feed, got, when = JobFeed(), [], []
    for i, ch in enumerate(text):
        for j in feed.push(ch):
            got.append(j); when.append(i)
    assert got == PLAN["jobs"]                  # the text in "answer" is no job, the braces in a task are text
    first_end = text.index('"Stock of all')
    assert when[0] < text.index('"sales-report"')   # the first job is out before the second is written
    assert feed.push(' {"skill": "after the end"}') == []


def test_a_broken_plan_gives_what_was_complete():
    feed = JobFeed()
    assert feed.push('{"jobs": [{"skill": "a", "task": "x"}, {"skill": "b", "task": ') == [{"skill": "a", "task": "x"}]
    assert feed.jobs == [{"skill": "a", "task": "x"}]


def test_streamed_names_are_the_names_of_the_finished_plan():
    jobs = [{"id": "a"}, {"id": "a"}, {"skill": "x"}, {"id": "a very long free text"}, "nonsense", {"id": "b", "after": ["a"]}]
    keys, _ = _job_keys(jobs)
    order, _ = _plan_order(jobs)
    assert {k for k in keys if k} == {k for k, _ in order}
    for n in range(1, len(jobs) + 1):           # read while written: a prefix names its jobs the same way
        assert _job_keys(jobs[:n])[0] == keys[:n]


# ------------------------------------------------------------------ end to end with a stand-in model
class Model:
    """A stand-in for a model behind KORA's engine interface: plans in pieces, routes, and lets the offline
    engine do the workers' part."""
    def __init__(self, cfg, plan=PLAN, route=None, fail_after=None, piece_delay=0.01):
        self.offline = engine_mod.OfflineEngine(cfg)
        self.plan, self.route, self.fail_after, self.delay = plan, route, fail_after, piece_delay
        self.calls = []
        self.plan_done = None

    def _plan_text(self):
        return json.dumps(self.plan, indent=1)

    def complete(self, system, messages, model, max_tokens=2000):
        if "Pick the one skill" in system:
            self.calls.append("router")
            if isinstance(self.route, Exception):
                raise self.route
            return engine_mod.Result(json.dumps(self.route if self.route is not None else {"skill": None}), 10, 5)
        if "Several workers answered" in system:
            self.calls.append("answer")
            return engine_mod.Result("joined answer", 10, 5)
        self.calls.append("plan")
        self.plan_done = time.time()
        return engine_mod.Result(self._plan_text(), 10, 5)

    def complete_stream(self, system, messages, model, on_text, max_tokens=2000):
        self.calls.append("plan-stream")
        text = self._plan_text()
        for i in range(0, len(text), 8):
            if self.fail_after is not None and i >= self.fail_after:
                raise engine_mod.EngineError("connection lost")
            on_text(text[i:i + 8])
            time.sleep(self.delay)
        self.plan_done = time.time()
        return engine_mod.Result(text, 10, 5)

    def work(self, system, task, tools, call_tool, model, max_steps=12):
        return self.offline.work(system, task, tools, call_tool, model, max_steps)


@pytest.fixture()
def project(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    return home


def start(home, extra="", **model):
    if extra:
        (home / "kora.yaml").write_text((home / "kora.yaml").read_text() + "\n" + extra)
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    k.engine = Model(k.cfg, **model)
    return TestClient(create_app(k, start=True)), k


def ask(c, user, text, wait=20):
    r = c.post("/api/ask", json={"text": text, "wait": wait}, headers={"X-KORA-User": user})
    assert r.status_code == 200, r.text
    return r.json()


def audit(k, kind):
    return [json.loads(a["detail"] or "{}") | {"skill": a["skill"]} for a in k.store.q("SELECT skill, detail FROM audit WHERE kind=? ORDER BY id", (kind,))]


def test_a_job_that_waits_for_nothing_starts_while_the_plan_is_written(project):
    c, k = start(project, piece_delay=0.02)
    try:
        d = ask(c, "robin", "stock, sales and margins")
        assert d["status"] == "answered", d
        jobs = {j["plan_step"]: j for j in k.store.q("SELECT plan_step, created, status, waits_for FROM jobs ORDER BY id")}
        assert set(jobs) == {"s", "v", "m"} and all(j["status"] == "done" for j in jobs.values())
        assert jobs["s"]["created"] < k.engine.plan_done - 0.1     # queued long before the plan ended
        assert jobs["m"]["created"] >= k.engine.plan_done - 0.05   # the chained step waits for the end of the plan
        assert json.loads(jobs["m"]["waits_for"]) and k.engine.calls[:1] == ["plan-stream"]
        assert audit(k, "plan.streamed")[0]["early"] == 2
    finally:
        k.stop()


def test_without_stream_plan_the_plan_is_read_at_the_end(project):
    c, k = start(project, "orchestrator:\n  stream_plan: false\n")
    try:
        assert ask(c, "robin", "stock, sales and margins")["status"] == "answered"
        assert "plan" in k.engine.calls and "plan-stream" not in k.engine.calls and not audit(k, "plan.streamed")
    finally:
        k.stop()


def test_refused_and_unknown_jobs_take_the_usual_way(project):
    plan = {"answer": "", "jobs": [{"id": "q", "skill": "quote-writer", "task": "a quote"},     # alex may not
                                   {"id": "x", "skill": "no-such-skill", "task": "?"},
                                   {"id": "s", "skill": "stock-keeper", "task": "stock"}]}
    c, k = start(project, plan=plan)
    try:
        d = ask(c, "alex", "a quote, something and stock")
        rows = {j["plan_step"]: j["status"] for j in k.store.q("SELECT plan_step, status FROM jobs")}
        assert rows == {"q": "rejected", "x": "failed", "s": "done"}, rows
        assert audit(k, "plan.streamed")[0]["early"] == 1
        assert d["status"] == "answered"
    finally:
        k.stop()


def test_a_plan_that_breaks_off_fails_the_request_and_starts_nothing_more(project):
    c, k = start(project, fail_after=len(json.dumps(PLAN, indent=1)) - 40)
    try:
        d = ask(c, "robin", "stock, sales and margins")
        assert d["status"] == "failed", d
        assert not [j for j in k.store.q("SELECT status FROM jobs") if j["status"] == "waiting"]
        assert not k.store.q("SELECT id FROM jobs WHERE plan_step='m'")    # the chained step was never queued
    finally:
        k.stop()


def test_the_router_sends_a_one_skill_question_straight_to_its_worker(project):
    c, k = start(project, "orchestrator:\n  router: haiku\n", route={"skill": "stock-keeper", "task": "Stock of the Tamagotchi"})
    try:
        d = ask(c, "robin", "how many Tamagotchis are left?")
        assert d["status"] == "answered", d
        assert k.engine.calls == ["router"]                      # no plan, no joined answer
        assert [j["skill"] for j in k.store.q("SELECT skill FROM jobs")] == ["stock-keeper"]
        assert audit(k, "plan.routed")[0]["skill"] == "stock-keeper"
        usage = {u["kind"] for u in k.store.usage_rows("2000-01-01")}
        assert "router" in usage
    finally:
        k.stop()


@pytest.mark.parametrize("route", [{"skill": None}, {"skill": "made-up"}, "not json", RuntimeError("down")])
def test_anything_but_a_known_skill_leaves_it_to_the_planner(project, route):
    c, k = start(project, "orchestrator:\n  router: haiku\n", route=route if route != "not json" else {"oops": 1})
    try:
        assert ask(c, "robin", "stock, sales and margins")["status"] == "answered"
        assert k.engine.calls[:2] == ["router", "plan-stream"]
        assert len(k.store.q("SELECT id FROM jobs")) == 3
        assert bool(audit(k, "router.failed")) == isinstance(route, Exception)
    finally:
        k.stop()


def test_the_router_cannot_grant_a_skill(project):
    c, k = start(project, "orchestrator:\n  router: haiku\n", route={"skill": "quote-writer", "task": "a quote for Bayside High"})
    try:
        d = ask(c, "alex", "make a quote for Bayside High")
        assert [j["status"] for j in k.store.q("SELECT status FROM jobs")] == ["rejected"]
        assert "Not permitted" in (d.get("answer") or ""), d
    finally:
        k.stop()


def test_the_routing_eval_counts_what_the_router_would_have_done(project):
    from kora.lint import routing_eval
    c, k = start(project, "orchestrator:\n  router: haiku\n")
    try:
        answers = {"how many Tamagotchis": {"skill": "stock-keeper"}, "stock and sales": {"skill": "sales-report"}}

        def complete(system, messages, model, max_tokens=2000):
            q = messages[-1]["content"]
            if "Pick the one skill" in system:
                return engine_mod.Result(json.dumps(next((v for kk, v in answers.items() if kk in q), {"skill": None})))
            return engine_mod.Result(json.dumps({"jobs": [{"skill": "stock-keeper"}] + ([{"skill": "sales-report"}] if "sales" in q else [])}))
        k.engine.complete = complete
        r = routing_eval(k, [{"question": "how many Tamagotchis", "expect": ["stock-keeper"]},
                             {"question": "stock and sales", "expect": ["sales-report", "stock-keeper"]},
                             {"question": "stock levels", "expect": ["stock-keeper"]}])
        assert r["router"] == {"model": "haiku", "picked": 2, "answered": 0, "right": 1, "wrong": 1, "left_to_planner": 1, "one_skill_cases": 2}
        assert [row["router"] for row in r["rows"]] == ["stock-keeper", "sales-report", None]
    finally:
        k.stop()


# ------------------------------------------------------------------ the Claude engine streams
def test_the_claude_engine_hands_the_text_over_as_it_arrives():
    class Stream:
        def __init__(self, pieces): self.pieces = pieces
        def __enter__(self): return self
        def __exit__(self, *a): return False
        @property
        def text_stream(self): return iter(self.pieces)
        def get_final_message(self):
            class U: input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens = 7, 3, 0, 0
            class B: type, text = "text", "".join(self.pieces)
            class M: content, usage, stop_reason = [B()], U(), "end_turn"
            return M()

    class Messages:
        def stream(self, **kw):
            assert kw["model"] and kw["messages"]
            return Stream(['{"jobs": [', '{"skill": "a"}', ']}'])

    class Cfg:
        prompt_cache = "off"
    e = engine_mod.AnthropicEngine.__new__(engine_mod.AnthropicEngine)
    e.cfg, e.platform = Cfg(), "anthropic"
    e.client = type("C", (), {"messages": Messages()})()
    e.model = lambda alias: alias
    seen = []
    r = e.complete_stream("system", [{"role": "user", "content": "q"}], "opus", seen.append)
    assert seen == ['{"jobs": [', '{"skill": "a"}', ']}'] and r.text == '{"jobs": [{"skill": "a"}]}' and r.tokens_in == 7


def test_an_engine_without_streaming_hands_the_whole_text_over_at_the_end():
    class Plain:
        def complete(self, system, messages, model, max_tokens=2000):
            return engine_mod.Result("whole text")
    class Cfg:
        engine = "openai"
    router = engine_mod.Router(Cfg(), {"m": Plain()})
    seen = []
    assert router.complete_stream("s", [], "m", seen.append).text == "whole text" and seen == ["whole text"]


# ------------------------------------------------------------------ configuration
@pytest.mark.parametrize("extra, message", [
    ("orchestrator:\n  router: 5\n", "orchestrator.router"),
    ("orchestrator:\n  stream_plan: maybe\n", "stream_plan"),
    ("orchestrator:\n  routr: haiku\n", "routr"),
])
def test_wrong_settings_stop_the_start(extra, message):
    from kora import schema
    import yaml
    with pytest.raises(ValueError, match=message):
        schema.kora_yaml(yaml.safe_load("company: x\n" + extra))


def test_an_unknown_router_model_is_named(project):
    (project / "kora.yaml").write_text((project / "kora.yaml").read_text() + "\norchestrator:\n  router: haikuu\n")
    from kora import config, schema
    cfg = config.load(project)
    assert cfg.router == "haikuu" and cfg.stream_plan is True
    from kora import skills
    assert any("orchestrator.router 'haikuu'" in p for p in schema.problems(cfg, skills.load_all(cfg.skills_dir)))


def test_router_off_is_the_default(tmp_path):
    (tmp_path / "kora.yaml").write_text("company: x\nengine: offline\norchestrator:\n  router: off\n")
    from kora import config
    assert config.load(tmp_path).router == ""
