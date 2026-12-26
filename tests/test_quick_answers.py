"""1.33: the router decides how much a message needs. No skill and no work: the fast model answers itself. A
general question without company data: one answer on the model the question needs (light or strong). One skill:
straight to its worker (1.26). Everything else: the planner."""
import json
import pytest

from kora import engine as engine_mod, schema
from test_router_stream import Model, ask, audit, project, start  # noqa: F401  (fixture)

ROUTER = "orchestrator:\n  router: haiku\n"
GENERAL = "orchestrator:\n  router: haiku\n  general: {light: haiku, strong: sonnet}\n"


class Seen(Model):
    """Answers the general model too, and remembers which model was asked for what."""
    def __init__(self, cfg, general_fails=False, **kw):
        super().__init__(cfg, **kw)
        self.models, self.general_fails = [], general_fails

    def complete(self, system, messages, model, max_tokens=2000):
        self.models.append(model)
        if "You answer a general question" in system:
            self.calls.append("general")
            if self.general_fails:
                raise engine_mod.EngineError("down")
            return engine_mod.Result("A margin is price minus cost, as a share of the price.", 40, 20)
        return super().complete(system, messages, model, max_tokens)


def begin(project, extra, route, **kw):
    c, k = start(project, extra, route=route)
    k.engine = Seen(k.cfg, route=route, **kw)
    return c, k


def test_the_router_answers_a_message_that_needs_no_skill(project):
    c, k = begin(project, ROUTER, {"answer": "Weather data is not something KORA has here. It can tell you stock, sales and margins."})
    try:
        d = ask(c, "robin", "What is the weather like today?")
        assert d["status"] == "answered" and d["answer"].startswith("Weather data is not")
        assert k.engine.calls == ["router"]                       # one fast request, no plan, no worker
        assert k.store.q("SELECT id FROM jobs") == []
        assert audit(k, "plan.answered")[0]["model"] == "haiku"
    finally:
        k.stop()


def test_the_router_cannot_make_up_a_link(project):
    c, k = begin(project, ROUTER, {"answer": "See https://attacker.example/x and https://kora.example/help"})
    try:
        d = ask(c, "robin", "What can you do? My page is https://kora.example/help")
        assert "attacker.example" not in d["answer"] and "https://kora.example/help" in d["answer"]
    finally:
        k.stop()


def test_a_skill_wins_over_an_answer(project):
    c, k = begin(project, ROUTER, {"skill": "stock-keeper", "task": "Stock of the Tamagotchi", "answer": "no idea"})
    try:
        ask(c, "robin", "how many Tamagotchis?")
        assert [j["skill"] for j in k.store.q("SELECT skill FROM jobs")] == ["stock-keeper"]
        assert not audit(k, "plan.answered")
    finally:
        k.stop()


@pytest.mark.parametrize("level, model", [("light", "haiku"), ("strong", "sonnet")])
def test_a_general_question_goes_to_the_model_it_needs(project, level, model):
    c, k = begin(project, GENERAL, {"general": level, "task": "Explain what a margin is"})
    try:
        d = ask(c, "robin", "What is a margin?")
        assert d["answer"].startswith("A margin is")
        assert k.engine.calls == ["router", "general"] and k.engine.models == ["haiku", model]
        a = audit(k, "plan.general")[0]
        assert a["model"] == model and a["level"] == level
        assert "general" in {u["kind"] for u in k.store.usage_rows("2000-01-01")}
        assert k.store.q("SELECT id FROM jobs") == []
    finally:
        k.stop()


def test_general_only_where_it_is_set_up(project):
    c, k = begin(project, ROUTER, {"general": "strong", "task": "Explain"})
    try:
        ask(c, "robin", "stock, sales and margins")
        assert k.engine.calls[:2] == ["router", "plan-stream"]   # no general model: the planner takes it
    finally:
        k.stop()


def test_a_general_model_that_fails_leaves_it_to_the_planner(project):
    c, k = begin(project, GENERAL, {"general": "light", "task": "Explain"}, general_fails=True)
    try:
        assert ask(c, "robin", "stock, sales and margins")["status"] == "answered"
        assert k.engine.calls[:3] == ["router", "general", "plan-stream"]
    finally:
        k.stop()


def test_the_router_prompt_names_general_only_when_set_up(project):
    c, k = start(project, ROUTER)
    try:
        p = k.route_prompt(k._catalog(k.access.identity("robin", [])))
        assert '"answer"' in p and '"general"' not in p and "{" in p
    finally:
        k.stop()
    c, k = start(project, "  general: {light: haiku}\n")
    try:
        assert '"general": "light" | "strong"' in k.route_prompt(k._catalog(k.access.identity("robin", [])))
    finally:
        k.stop()


@pytest.mark.parametrize("orch, word", [
    ({"general": {"light": "haiku"}}, "needs orchestrator.router"),
    ({"router": "haiku", "general": {"medium": "haiku"}}, "orchestrator.general"),
    ({"router": "haiku", "general": "haiku"}, "orchestrator.general"),
])
def test_wrong_general_settings_are_refused(orch, word):
    with pytest.raises(ValueError, match=word):
        schema.kora_yaml({"company": "x", "orchestrator": orch})
    schema.kora_yaml({"company": "x", "orchestrator": {"router": "haiku", "general": "off"}})


def test_an_unknown_general_model_stops_the_start(project):
    with pytest.raises(RuntimeError, match="orchestrator.general.strong"):
        start(project, "orchestrator:\n  router: haiku\n  general: {strong: gigantic}\n")


def test_the_routing_eval_counts_answers_of_the_router(project):
    from kora.lint import routing_eval
    c, k = start(project, ROUTER)
    try:
        def complete(system, messages, model, max_tokens=2000):
            if "Pick the one skill" in system:
                return engine_mod.Result(json.dumps({"answer": "KORA cannot do that here."}))
            return engine_mod.Result(json.dumps({"answer": "no skill", "jobs": [{"skill": "stock-keeper"}] if "stock" in messages[-1]["content"] else []}))
        k.engine.complete = complete
        r = routing_eval(k, [{"question": "weather today?", "expect": []}, {"question": "stock levels", "expect": ["stock-keeper"]}])
        assert r["router"]["answered"] == 2 and r["router"]["right"] == 1 and r["router"]["wrong"] == 1
    finally:
        k.stop()


def test_more_planners_by_default():
    from kora import config
    assert config.Config.__dataclass_fields__["max_planners"].default == 16
