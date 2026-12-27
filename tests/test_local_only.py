"""1.35: a skill whose data stays on local models. `local_only: true` in its front matter, and a model marked
`local: true` in kora.yaml (an own endpoint such as Ollama or vLLM). Its data then reaches no other model: not a
worker that builds on it, not a part it hands over or gets back, not the orchestrator's summary, not the guard's
classifier, not a later question's planner, and not an agent over MCP or A2A."""
import json, re, shutil, time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from kora import engine as engine_mod
from kora.runtime import DELEGATE_TOOL, LOCAL_HIDDEN

ROOT = Path(__file__).resolve().parent.parent
QWEN = "  qwen: { engine: openai, id: qwen4-35b, base_url: http://localhost:11434/v1, no_key: true, quality: standard, local: true }\n"


def home_with(tmp_path, monkeypatch, local_skill="stock-keeper", model="qwen"):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*", "__pycache__"))
    y = home / "kora.yaml"
    y.write_text(y.read_text().replace("  opus: claude-opus-5-5\n", "  opus: claude-opus-5-5\n" + QWEN, 1))
    if local_skill:
        p = home / "skills" / local_skill / "SKILL.md"
        text = re.sub(r"\nmodel: \S+", f"\nmodel: {model}", p.read_text(), count=1)
        p.write_text(text.replace("\nmodel:", "\nlocal_only: true\nmodel:", 1))
    for k, v in {"KORA_HOME": str(home), "KORA_ENGINE": "offline", "KORA_OFFLINE_DELAY": "0"}.items():
        monkeypatch.setenv(k, v)
    return home


def start(home, monkeypatch, cloud=True):
    """cloud: the models count as they would with a real engine (offline counts every model as local)."""
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    if cloud:
        monkeypatch.setattr(k, "_local", lambda alias: engine_mod.is_local(k.cfg, alias))
    return TestClient(create_app(k, start=True)), k


def ask(c, user, text, wait=20, context=None):
    body = {"text": text, "wait": wait, **({"context": context} if context else {})}
    r = c.post("/api/ask", json=body, headers={"X-KORA-User": user})
    assert r.status_code == 200, r.text
    return r.json()


def skill_of(system):
    return re.search(r'running the skill "([^"]+)"', system).group(1)


# ------------------------------------------------------------------ configuration
def test_local_model_and_skill_are_read(tmp_path, monkeypatch):
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        assert k.skills["stock-keeper"].local_only and not k.skills["sales-report"].local_only
        assert engine_mod.is_local(k.cfg, "qwen")
        assert not engine_mod.is_local(k.cfg, "sonnet") and not engine_mod.is_local(k.cfg, "gpt-mini")
        assert not engine_mod.is_local(k.cfg, "claude-opus-5-5") and not engine_mod.is_local(k.cfg, None)
    finally:
        k.stop()


def test_a_local_skill_on_a_cloud_model_stops_the_start(tmp_path, monkeypatch):
    home = home_with(tmp_path, monkeypatch, model="haiku")
    from kora import config
    from kora.runtime import Kora
    with pytest.raises(RuntimeError, match="stock-keeper: local_only, but its model 'haiku' is not marked local"):
        Kora(config.load(home))


@pytest.mark.parametrize("entry, why", [
    ("{ id: claude-haiku-5-5, local: true }", "fits only a model behind an own endpoint"),
    ("{ engine: bedrock, id: x, local: true }", "fits only a model behind an own endpoint"),
    ("{ engine: openai, id: x, quality: light, local: true }", "needs the address of the own endpoint"),
    ("{ engine: openai, id: x, base_url: https://api.openai.com/v1, quality: light, local: true }", "is a cloud service"),
    ("{ engine: openai, id: x, base_url: https://r.openai.azure.com, api_version: '1', quality: light, local: true }", "is a cloud service"),
    ("{ engine: openai, id: x, base_url: http://localhost:11434/v1, no_key: true, quality: light, local: yes-please }", "true or false"),
])
def test_only_an_own_endpoint_can_be_local(tmp_path, monkeypatch, entry, why):
    home = home_with(tmp_path, monkeypatch, local_skill=None)
    y = home / "kora.yaml"
    y.write_text(y.read_text().replace("  opus: claude-opus-5-5\n", f"  opus: claude-opus-5-5\n  odd: {entry}\n", 1))
    from kora import config
    with pytest.raises(ValueError, match=why):
        config.load(home)


def test_local_only_must_be_true_or_false(tmp_path, monkeypatch):
    from kora import skills
    with pytest.raises(ValueError, match="local_only must be true or false"):
        skills.parse_text("---\nname: x\ndescription: d\nlocal_only: maybe\n---\nDo it.", "skill x")


def test_a_model_set_in_the_dashboard_is_never_local(tmp_path, monkeypatch):
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        k.cfg.managed_models = {"qwen"}
        assert not engine_mod.is_local(k.cfg, "qwen")
    finally:
        k.cfg.managed_models = set()
        k.stop()


# ------------------------------------------------------------------ the ways data could travel
def test_the_summary_is_joined_without_a_cloud_model(tmp_path, monkeypatch):
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [
            {"id": "a", "skill": "stock-keeper", "task": "stock"}, {"id": "b", "skill": "sales-report", "task": "sales"}]})
        monkeypatch.setattr(k.engine, "work", lambda system, task, tools, call, model, max_steps=12:
                            engine_mod.Result(f"result of {skill_of(system)}"))
        called = []
        monkeypatch.setattr(k.engine, "complete", lambda *a, **kw: called.append(a) or engine_mod.Result("summary"), raising=False)
        monkeypatch.setattr(k.engine, "summarize", lambda *a, **kw: called.append(a) or engine_mod.Result("summary"))
        d = ask(c, "robin", "stock and sales")
        assert d["status"] == "answered", d
        assert not called                                 # no model saw the results
        assert "stock-keeper:\nresult of stock-keeper" in d["answer"] and "sales-report:\nresult of sales-report" in d["answer"]
        assert d["local_only"] is True
        assert k.store.q("SELECT id FROM audit WHERE kind='local.joined'")
        msg = k.store.q("SELECT role FROM messages ORDER BY id DESC LIMIT 1")
        assert not msg or msg[0]["role"] == "kora_local"   # privacy mode keeps no messages at all
    finally:
        k.stop()


def test_a_turn_without_local_data_is_summarized_as_before(tmp_path, monkeypatch):
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [
            {"id": "a", "skill": "margin-check", "task": "margins"}, {"id": "b", "skill": "sales-report", "task": "sales"}]})
        monkeypatch.setattr(k.engine, "work", lambda system, task, tools, call, model, max_steps=12: engine_mod.Result("r"))
        d = ask(c, "robin", "margins and sales")
        assert d["status"] == "answered" and d["local_only"] is False
        assert not k.store.q("SELECT id FROM audit WHERE kind='local.joined'")
    finally:
        k.stop()


def test_a_step_on_a_cloud_model_never_builds_on_local_data(tmp_path, monkeypatch):
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [
            {"id": "a", "skill": "stock-keeper", "task": "stock"},
            {"id": "c", "skill": "margin-check", "task": "margins of what runs low", "after": ["a"]}]})
        seen = {}
        monkeypatch.setattr(k.engine, "work", lambda system, task, tools, call, model, max_steps=12:
                            seen.setdefault(skill_of(system), task) and engine_mod.Result("stock: Pager 3 left"))
        d = ask(c, "robin", "margins of what runs low")
        assert d["status"] == "answered", d
        assert "margin-check" not in seen                 # its model never ran
        j = k.store.q("SELECT status FROM jobs WHERE skill='margin-check'")[0]
        assert j["status"] == "failed", j                 # privacy mode: the error text went with the answer
        assert "builds on data of a local skill" in d["answer"]
        assert k.store.q("SELECT id FROM audit WHERE kind='local.refused'")
    finally:
        k.stop()


def test_a_cloud_worker_cannot_get_a_local_skill_s_answer(tmp_path, monkeypatch):
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        seen = {}

        def work(system, task, tools, call, model, max_steps=12):
            name = skill_of(system)
            seen.setdefault(name, []).append([t["name"] for t in tools])
            if name == "margin-check" and "part" not in task:
                try:
                    seen["out"] = call(DELEGATE_TOOL, {"jobs": [{"skill": "stock-keeper", "task": "part stock"}]})
                except Exception as e:
                    seen["out"] = str(e)
            return engine_mod.Result("done")
        monkeypatch.setattr(k.engine, "work", work)
        monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [{"id": "m", "skill": "margin-check", "task": q}]})
        ask(c, "robin", "margins")
        assert "stock-keeper" not in seen                 # the local skill never ran for it
        refused = k.store.q("SELECT detail FROM audit WHERE kind='delegate.denied'")
        assert refused and "keeps its data on local models" in refused[0]["detail"]
    finally:
        k.stop()


def test_a_local_worker_cannot_hand_its_data_to_a_cloud_skill(tmp_path, monkeypatch):
    home = home_with(tmp_path, monkeypatch, local_skill="margin-check")    # stock-keeper stays on haiku
    c, k = start(home, monkeypatch)
    try:
        seen = {}

        def work(system, task, tools, call, model, max_steps=12):
            name = skill_of(system)
            seen.setdefault(name, 0)
            seen[name] += 1
            if name == "margin-check" and "part" not in task:
                seen["out"] = call(DELEGATE_TOOL, {"jobs": [{"skill": "stock-keeper", "task": "part stock"},
                                                            {"skill": "margin-check", "task": "part margin of Pager"}]})
            return engine_mod.Result("done")
        monkeypatch.setattr(k.engine, "work", work)
        monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [{"id": "m", "skill": "margin-check", "task": q}]})
        ask(c, "robin", "margins")
        st = {r["skill"]: r for r in seen["out"]["results"]}
        assert st["stock-keeper"]["status"] == "refused" and "holds data of a local skill" in st["stock-keeper"]["error"]
        assert st["margin-check"]["status"] == "done"     # local to local is fine
        assert "stock-keeper" not in seen
    finally:
        k.stop()


def test_a_later_question_does_not_show_a_local_answer_to_a_cloud_planner(tmp_path, monkeypatch):
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        assert k._seen_text({"role": "kora_local", "text": "Pager: 3"}) == LOCAL_HIDDEN
        assert k._seen_text({"role": "kora", "text": "Pager: 3"}) == "Pager: 3"
        monkeypatch.setattr(k, "_local", lambda alias: True)                 # everything local: the planner may read it
        assert k._seen_text({"role": "kora_local", "text": "Pager: 3"}) == "Pager: 3"
        # the context of a request keeps the role
        r = c.post("/api/ask", json={"text": "and the pager?", "context": [{"role": "kora_local", "text": "Pager: 3"}]},
                   headers={"X-KORA-User": "robin"})
        assert r.status_code == 200, r.text
        r = c.post("/api/ask", json={"text": "x", "context": [{"role": "robot", "text": "y"}]}, headers={"X-KORA-User": "robin"})
        assert r.status_code == 422
    finally:
        k.stop()


def test_the_planner_reads_the_placeholder(tmp_path, monkeypatch):
    """With a real engine the planner gets the conversation: an answer of a local skill arrives as a placeholder."""
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        sent = []

        class Cloud:                                      # stands in for a real engine; plans one job
            def complete(self, system, msgs, model, max_tokens=2000):
                sent.append(msgs)
                return engine_mod.Result(json.dumps({"language": "en", "jobs": [{"id": "s", "skill": "sales-report", "task": "sales"}]}))
            complete_stream = lambda self, system, msgs, model, on_text, max_tokens=2000: self.complete(system, msgs, model)
            def work(self, system, task, tools, call, model, max_steps=12):
                return engine_mod.Result("sales")
            def engine_for(self, alias):
                return self
        k.engine = Cloud()
        d = ask(c, "robin", "and the sales?", context=[{"role": "user", "text": "stock?"},
                                                          {"role": "kora_local", "text": "Pager: 3 left at the back"}])
        assert d["status"] == "answered", d
        flat = json.dumps(sent)
        assert sent and "Pager: 3 left" not in flat and LOCAL_HIDDEN[:30] in flat
    finally:
        k.stop()


def test_the_guard_classifier_reads_no_local_data_unless_it_is_local():
    from kora.guard import Guard
    asked = []
    g = Guard({"mode": "warn", "classifier": {"when": "always"}}, classify=lambda t: asked.append(t) or False)
    text = "Dear team, please find the monthly figures for all warehouses attached as discussed."
    g.check(text, local=True)
    assert not asked
    g.check(text)
    assert len(asked) == 1
    g2 = Guard({"mode": "warn", "classifier": {"when": "always"}}, classify=lambda t: asked.append(t) or False)
    g2.classifier_local = True
    g2.check(text + " Again.", local=True)
    assert len(asked) == 2


# ------------------------------------------------------------------ agents and the bench
def test_agents_get_a_note_instead_of_a_local_answer(tmp_path, monkeypatch):
    from kora import a2a
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        turn = {"id": 7, "conversation": 3, "status": "answered", "answer": "Pager: 3 left", "finished": time.time()}
        t = a2a.task_view(turn, [], local=True)
        assert "Pager" not in json.dumps(t) and "stays on local models" in t["artifacts"][0]["parts"][0]["text"]
        assert a2a.task_view(turn, [])["artifacts"][0]["parts"][0]["text"] == "Pager: 3 left"
        card = c.get("/.well-known/agent-card.json").json()
        names = [s["id"] for s in card["skills"]]
        assert "stock-keeper" not in names and "sales-report" in names
    finally:
        k.stop()


def test_the_mcp_server_passes_no_local_answer(monkeypatch):
    from kora import mcp_server

    class Response:
        status_code = 200
        def __init__(self, d): self.d = d
        def json(self): return self.d

    class Client:
        def __init__(self, d): self.d = d
        def post(self, *a, **kw): return Response(self.d)
        def get(self, *a, **kw): return Response(self.d)
        def __enter__(self): return self
        def __exit__(self, *a): return False
    base = {"status": "answered", "answer": "Pager: 3 left", "conversation": 1, "turn": 2}
    monkeypatch.setattr(mcp_server, "_client", lambda: Client({**base, "local_only": True}))
    out = mcp_server.call("ask", {"text": "stock?"})
    assert "Pager" not in out and "stays on local models" in out
    monkeypatch.setattr(mcp_server, "_client", lambda: Client(base))
    assert mcp_server.call("ask", {"text": "stock?"}).startswith("Pager: 3 left")


def test_the_bench_runs_a_local_skill_on_local_models_only(tmp_path, monkeypatch):
    from kora import skillbench
    c, k = start(home_with(tmp_path, monkeypatch), monkeypatch)
    try:
        class Cloud:
            def engine_for(self, alias): return self
        k.engine = Cloud()
        cases = {"cases": [{"task": "stock of the Pager", "returns": {"warehouse.stock.list": []}}]}
        with pytest.raises(skillbench.BenchError, match="haiku is not marked local"):
            skillbench.run(k, "stock-keeper", models=["qwen", "haiku"], cases=cases, judge=False)
        with pytest.raises(skillbench.BenchError, match="the judge sonnet is not local"):
            skillbench.run(k, "stock-keeper", models=["qwen"], cases=cases, judge="sonnet")
    finally:
        k.stop()
