"""1.19: the platform's prompt cache. The start of a prompt that repeats is marked; what was read from the cache and
written to it is counted and priced."""
import pytest

from kora import engine, schema
from test_audit_193 import QUOTE, ask, app, start  # noqa: F401  (fixture)

H = lambda u: {"X-KORA-User": u}  # noqa: E731


class Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Fake:
    """Stands in for the SDK client: records what it was sent, answers with one tool call, then with text."""
    def __init__(self):
        self.sent, self.messages = [], self

    def create(self, **kw):
        import copy
        self.sent.append(copy.deepcopy({k: v for k, v in kw.items() if k != "messages"}) | {"messages": copy.deepcopy(
            [m if isinstance(m["content"], (str, list)) and not any(isinstance(b, Block) for b in m["content"]) else {"role": m["role"]} for m in kw["messages"]])})
        first = len(self.sent) < 3
        usage = Block(input_tokens=100, output_tokens=20, cache_read_input_tokens=0 if len(self.sent) == 1 else 900,
                      cache_creation_input_tokens=900 if len(self.sent) == 1 else 50)
        content = [Block(type="tool_use", id=f"t{len(self.sent)}", name="x", input={})] if first else [Block(type="text", text="done")]
        return Block(usage=usage, stop_reason="tool_use" if first else "end_turn", content=content)


def make(ttl="5m"):
    cfg = type("C", (), {"prompt_cache": ttl, "engine": "anthropic", "model_id": lambda self, a: a})()
    fake = Fake()
    return engine.AnthropicEngine(cfg, client=fake), fake


def test_the_part_that_repeats_is_marked_and_the_marker_moves_with_the_steps():
    e, fake = make()
    r = e.work("SYSTEM", "task", [{"name": "x"}], lambda n, a: "ok", "sonnet")
    assert all(s["system"] == [{"type": "text", "text": "SYSTEM", "cache_control": {"type": "ephemeral"}}] for s in fake.sent)
    marks = [[b for m in s["messages"] if isinstance(m.get("content"), list) for b in m["content"] if b.get("cache_control")] for s in fake.sent]
    assert [len(m) for m in marks] == [0, 1, 1]                    # one marker in the conversation, on the newest tool result
    assert marks[2][0]["tool_use_id"] == "t2"
    assert (r.requests, r.cache_write, r.cache_read) == (3, 1000, 1800)
    assert r.tokens_in == 300 + 1000 + 1800 and r.tokens_out == 60     # input is everything the model read


def test_one_hour_and_off():
    e, fake = make("1h")
    e.complete("SYSTEM", [{"role": "user", "content": "q"}], "opus")
    assert fake.sent[0]["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}
    e, fake = make("off")
    e.work("SYSTEM", "task", [], lambda n, a: "ok", "sonnet")
    assert fake.sent[0]["system"] == "SYSTEM" and "cache_control" not in str(fake.sent)


def test_the_system_prompt_of_a_skill_is_the_same_for_every_person(app):
    c, k = app
    seen = []
    work = k.engine.work
    k.engine.work = lambda system, task, *a, **kw: (seen.append((system, task)), work(system, task, *a, **kw))[1]
    ask(c, "alex", "how many lamps are in stock?")
    ask(c, "robin", "how many lamps are in stock?")
    (s1, t1), (s2, t2) = seen
    assert s1 == s2 and "alex" not in s1 and t1.startswith("Person: alex\n") and t2.startswith("Person: robin\n")


def test_cache_tokens_are_counted_and_priced(app):
    c, k = app
    k.store.count_usage("worker", "sonnet", "quote-writer", 10_000, 1_000, 4, cache_read=6_000, cache_write=2_000)
    u = c.get("/v1/admin/usage", headers=H("robin")).json()
    s = u["skills"][0]
    p = k.cfg.budget["prices"]["sonnet"]
    assert (s["cache_read"], s["cache_write"], s["tokens_in"]) == (6_000, 2_000, 10_000) and u["prompt_cache"] == "5m"
    want = (2_000 * p["in"] + 6_000 * p["in"] * 0.1 + 2_000 * p["in"] * 1.25 + 1_000 * p["out"]) / 1e6
    assert s["cost"] == round(want, 4) and want < (10_000 * p["in"] + 1_000 * p["out"]) / 1e6
    k.cfg.budget["prices"]["sonnet"] = {**p, "cache_read": 0, "cache_write": p["in"]}        # the price list decides
    s = c.get("/v1/admin/usage", headers=H("robin")).json()["skills"][0]
    assert s["cost"] == round((4_000 * p["in"] + 1_000 * p["out"]) / 1e6, 4)


def test_openai_style_usage_reports_what_was_read_from_the_cache():
    used = engine._Sum()
    e = object.__new__(engine.OpenAIEngine)
    e._count(used, {"usage": {"prompt_tokens": 1000, "completion_tokens": 50, "prompt_tokens_details": {"cached_tokens": 800}}})
    e._count(used, {"usage": {"prompt_tokens": 400, "completion_tokens": 10}})
    r = used.result("x")
    assert (r.tokens_in, r.tokens_out, r.cache_read, r.cache_write, r.requests) == (1400, 60, 800, 0, 2)


def test_kora_yaml_takes_off_5m_and_1h():
    for bad in ("2h", 5, "on"):
        with pytest.raises(ValueError, match="prompt_cache"):
            schema.kora_yaml({"prompt_cache": bad})
