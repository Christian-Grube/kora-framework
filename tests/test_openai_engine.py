"""OpenAI-compatible engine (1.9): chat completions with tool calling, Azure OpenAI, an AI gateway with OAuth,
mixed vendors per skill, and the rule that the orchestrator runs only on a strong model. No network calls."""
import json
from pathlib import Path

import pytest

from kora import engine as eng
from kora.config import Config


def cfg(models, orchestrator="planner", engine="anthropic"):
    return Config(home=Path("."), engine=engine, models=models, orchestrator_model=orchestrator)


class FakeServer:
    """Answers like a chat completions endpoint; script is a list of assistant messages."""

    def __init__(self, script):
        self.script, self.calls = list(script), []

    def __call__(self, url, headers, body):
        self.calls.append({"url": url, "headers": headers, "body": json.loads(json.dumps(body))})
        msg = self.script.pop(0)
        return {"choices": [{"message": msg, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2}}


TOOLS = [{"name": "shop__stock", "description": "stock of an item", "input_schema": {"type": "object", "properties": {"item": {"type": "string"}}}}]


def test_tool_loop_and_tokens(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k-test")
    srv = FakeServer([
        {"content": None, "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "shop__stock", "arguments": '{"item": "lava lamp"}'}}]},
        {"content": "12 lava lamps in stock"}])
    e = eng.OpenAIEngine(cfg({"gpt": {"engine": "openai", "id": "gpt-x"}}), "gpt", {"engine": "openai", "id": "gpt-x"}, post=srv)
    seen = []
    r = e.work("you are a stock keeper", "how many lava lamps?", TOOLS, lambda n, a: seen.append((n, a)) or {"stock": 12}, "gpt")
    assert r.text == "12 lava lamps in stock" and (r.tokens_in, r.tokens_out) == (20, 4)
    assert seen == [("shop__stock", {"item": "lava lamp"})]
    first, second = srv.calls
    assert first["url"] == "https://api.openai.com/v1/chat/completions"
    assert first["headers"]["Authorization"] == "Bearer k-test" and first["body"]["model"] == "gpt-x"
    assert first["body"]["messages"][0] == {"role": "system", "content": "you are a stock keeper"}
    assert first["body"]["tools"][0]["function"]["name"] == "shop__stock"
    assert first["body"]["tools"][0]["function"]["parameters"]["properties"]["item"]["type"] == "string"
    tool_msg = second["body"]["messages"][-1]
    assert tool_msg == {"role": "tool", "tool_call_id": "c1", "content": '{"stock": 12}'}


def test_refused_tool_is_shown_to_the_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    srv = FakeServer([{"tool_calls": [{"id": "c1", "function": {"name": "shop__stock", "arguments": "{}"}}]}, {"content": "I may not do that"}])
    e = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai"}, post=srv)
    def deny(n, a): raise PermissionError("not allowed for this skill")
    assert e.work("s", "t", TOOLS, deny, "gpt").text == "I may not do that"
    assert srv.calls[1]["body"]["messages"][-1]["content"] == "ERROR: not allowed for this skill"


def test_azure_openai_url_and_key(monkeypatch):
    monkeypatch.setenv("AZURE_OPENAI_API_KEY", "az")
    spec = {"engine": "openai", "id": "planner-deployment", "base_url": "https://res.openai.azure.com", "api_version": "2024-10-21"}
    srv = FakeServer([{"content": "ok"}])
    e = eng.OpenAIEngine(cfg({}), "gpt", spec, post=srv)
    assert e.complete("s", [{"role": "user", "content": "hi"}], "gpt").text == "ok"
    c = srv.calls[0]
    assert c["url"] == "https://res.openai.azure.com/openai/deployments/planner-deployment/chat/completions?api-version=2024-10-21"
    assert c["headers"]["api-key"] == "az" and "Authorization" not in c["headers"] and "model" not in c["body"]


def test_ai_gateway_with_oauth_and_headers(monkeypatch):
    monkeypatch.setenv("HUB_ID", "client-1"); monkeypatch.setenv("HUB_SECRET", "s3")
    spec = {"engine": "openai", "url": "https://gw.example/v2/inference/deployments/d1/chat/completions", "api_version": "2024-02-01",
            "send_model": False, "headers": {"AI-Resource-Group": "default"},
            "oauth": {"token_url": "https://auth.example/oauth/token", "client_id_env": "HUB_ID", "client_secret_env": "HUB_SECRET"}}
    asked = []
    class Resp:
        def __init__(self, d): self.d = d
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, *a): return json.dumps(self.d).encode()
    def fake_urlopen(req, timeout=0):
        asked.append(req.full_url); return Resp({"access_token": "tok", "expires_in": 3600})
    monkeypatch.setattr(eng.urllib.request, "urlopen", fake_urlopen)
    srv = FakeServer([{"content": "a"}, {"content": "b"}])
    e = eng.OpenAIEngine(cfg({}), "hub", spec, post=srv)
    e.complete("s", [{"role": "user", "content": "1"}], "hub"); e.complete("s", [{"role": "user", "content": "2"}], "hub")
    assert asked == ["https://auth.example/oauth/token"], "the token is fetched once and reused"
    c = srv.calls[0]
    assert c["url"] == "https://gw.example/v2/inference/deployments/d1/chat/completions?api-version=2024-02-01"
    assert c["headers"]["Authorization"] == "Bearer tok" and c["headers"]["AI-Resource-Group"] == "default"
    assert "model" not in c["body"]


def test_missing_key_and_errors_name_no_content(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="needs OPENAI_API_KEY"):
        eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai"})
    eng.OpenAIEngine(cfg({}), "local", {"engine": "openai", "base_url": "http://localhost:11434/v1", "no_key": True}, post=FakeServer([]))
    monkeypatch.setenv("OPENAI_API_KEY", "k-openai")
    with pytest.raises(RuntimeError, match="name the key with api_key_env"):
        eng.OpenAIEngine(cfg({}), "other", {"engine": "openai", "base_url": "https://llm.example/v1"})
    monkeypatch.setenv("OTHER_KEY", "k-other")
    srv = FakeServer([{"content": "ok"}])
    eng.OpenAIEngine(cfg({}), "other", {"engine": "openai", "base_url": "https://llm.example/v1", "api_key_env": "OTHER_KEY"}, post=srv).complete("s", [{"role": "user", "content": "x"}], "other")
    assert srv.calls[0]["headers"]["Authorization"] == "Bearer k-other"
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    e = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai"})
    def boom(req, timeout=0):
        raise eng.urllib.error.HTTPError(req.full_url, 429, "secret question text", {}, None)
    monkeypatch.setattr(eng.urllib.request, "urlopen", boom)
    with pytest.raises(eng.EngineError) as x:
        e.complete("s", [{"role": "user", "content": "secret question text"}], "gpt")
    assert str(x.value) == "model gpt: HTTP 429"


def test_only_http_endpoints(monkeypatch):
    monkeypatch.setenv("K", "k")
    for spec in ({"base_url": "file:///etc"}, {"url": "ftp://x/y"}, {"oauth": {"token_url": "file:///t", "client_id_env": "K", "client_secret_env": "K"}}):
        with pytest.raises(RuntimeError, match="must start with https:// or http://"):
            eng.OpenAIEngine(cfg({}), "m", {"engine": "openai", "api_key_env": "K", **spec})


def test_orchestrator_runs_only_on_a_strong_model(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    # any vendor can plan once it is rated strong
    r = eng.make(cfg({"planner": {"engine": "openai", "id": "gpt-x", "quality": "strong"}}))
    assert isinstance(r.engine_for("planner"), eng.OpenAIEngine)
    with pytest.raises(RuntimeError, match="rated not at all"):
        eng.make(cfg({"planner": {"engine": "openai", "id": "gpt-x"}}))
    with pytest.raises(RuntimeError, match="rated light"):
        eng.make(cfg({"planner": {"engine": "openai", "id": "gpt-x-mini", "quality": "light"}}))
    with pytest.raises(ValueError, match="quality 'great'"):
        eng.make(cfg({"planner": {"engine": "openai", "quality": "great"}}))
    # known Claude models are rated without configuration; an alias of a light model cannot plan
    c = cfg({"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5"}, orchestrator="sonnet")
    assert eng.quality_of(c, "sonnet") == "strong" and eng.quality_of(c, "haiku") == "light"
    with pytest.raises(RuntimeError, match="rated light"):
        eng.check_orchestrator(cfg({"haiku": "claude-haiku-5-5"}, orchestrator="haiku"))
    # the offline engine has no model and plans by keywords
    assert isinstance(eng.make(cfg({}, orchestrator="haiku", engine="offline")), eng.OfflineEngine)


def test_vendors_mixed_per_skill(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    models = {"planner": {"engine": "openai", "id": "gpt-x", "quality": "strong"},
              "local": {"engine": "openai", "id": "small", "base_url": "http://localhost:11434/v1", "no_key": True, "quality": "light"},
              "haiku": "claude-haiku-5-5"}
    r = eng.Router(cfg(models))
    a, b = FakeServer([{"content": "plan"}]), FakeServer([{"content": "done"}])
    r._engines["planner"] = eng.OpenAIEngine(r.cfg, "planner", models["planner"], post=a)
    r._engines["local"] = eng.OpenAIEngine(r.cfg, "local", models["local"], post=b)
    assert r.complete("s", [{"role": "user", "content": "q"}], "planner").text == "plan"
    assert r.work("s", "t", [], lambda n, x: None, "local").text == "done"
    assert b.calls[0]["url"] == "http://localhost:11434/v1/chat/completions" and "Authorization" not in b.calls[0]["headers"]
    assert r.cfg.model_id("haiku") == "claude-haiku-5-5" and r.cfg.model_id("planner") == "gpt-x"
    with pytest.raises(ValueError, match="unknown engine 'watson'"):
        eng.Router(cfg({"x": {"engine": "watson"}})).engine_for("x")


def test_config_reads_model_entries(tmp_path):
    from kora import config
    (tmp_path / "kora.yaml").write_text(
        "engine: openai\norchestrator_model: planner\nmodels:\n  planner: {id: gpt-x, quality: strong}\n  fast: {id: gpt-x-mini, quality: light}\n")
    c = config.load(tmp_path)
    assert c.model_spec("planner") == {"id": "gpt-x", "quality": "strong"} and c.model_id("fast") == "gpt-x-mini"
    assert eng.quality_of(c, "planner") == "strong"
