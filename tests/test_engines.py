"""Engine platforms: the right SDK client and the right model ID per platform, without network calls."""
import types
import pytest


class FakeMessages:
    def __init__(self):
        self.calls = []

    def create(self, **kw):
        self.calls.append(kw)
        return types.SimpleNamespace(content=[types.SimpleNamespace(type="text", text="ok")], stop_reason="end_turn",
                                     usage=types.SimpleNamespace(input_tokens=3, output_tokens=1))


class FakeClient:
    def __init__(self, **kw):
        self.kw = kw
        self.messages = FakeMessages()


def cfg(engine):
    from kora.config import Config
    from pathlib import Path
    return Config(home=Path("."), engine=engine)


@pytest.mark.parametrize("engine,cls,env,expect_model,expect_kw", [
    ("bedrock", "AnthropicBedrockMantle", {"AWS_REGION": "eu-central-1"}, "anthropic.claude-haiku-5-5", {"aws_region": "eu-central-1"}),
    ("vertex", "AnthropicVertex", {"KORA_VERTEX_PROJECT": "p1"}, "claude-haiku-5-5", {"project_id": "p1", "region": "global"}),
    ("foundry", "AnthropicFoundry", {"ANTHROPIC_FOUNDRY_API_KEY": "k", "KORA_FOUNDRY_RESOURCE": "r"}, "claude-haiku-5-5", {"api_key": "k", "resource": "r"}),
    ("anthropic", "Anthropic", {}, "claude-haiku-5-5", {}),
])
def test_platform_client_and_model_id(monkeypatch, engine, cls, env, expect_model, expect_kw):
    import anthropic
    from kora import engine as eng
    for k in ("AWS_REGION", "KORA_AWS_REGION", "KORA_VERTEX_PROJECT", "GOOGLE_CLOUD_PROJECT", "KORA_VERTEX_REGION",
              "ANTHROPIC_FOUNDRY_API_KEY", "KORA_FOUNDRY_RESOURCE"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(anthropic, cls, FakeClient)
    e = eng.make(cfg(engine))
    assert isinstance(e.client, FakeClient) and e.client.kw == expect_kw
    assert e.complete("sys", [{"role": "user", "content": "hi"}], "haiku").text == "ok"
    assert e.client.messages.calls[0]["model"] == expect_model


def test_missing_platform_settings_are_named(monkeypatch):
    from kora import engine as eng
    monkeypatch.delenv("AWS_REGION", raising=False); monkeypatch.delenv("KORA_AWS_REGION", raising=False)
    with pytest.raises(RuntimeError, match="KORA_AWS_REGION or AWS_REGION"):
        eng.make(cfg("bedrock"))
    with pytest.raises(ValueError, match="unknown engine"):
        eng.make(cfg("watsonx"))


def test_bedrock_keeps_explicit_ids():
    from kora.engine import platform_model
    assert platform_model("bedrock", "global.anthropic.claude-fable-5-2") == "global.anthropic.claude-fable-5-2"
    assert platform_model("vertex", "claude-opus-5-5") == "claude-opus-5-5"


# ---------------------------------------------------------------- OpenAI-compatible engine
import json as _json
import httpx


def _oa_engine(monkeypatch, handler, base=None, key="sk-test"):
    from kora import engine as eng
    for k in ("KORA_OPENAI_BASE_URL", "KORA_OPENAI_API_KEY", "OPENAI_API_KEY", "KORA_OPENAI_LIMIT_FIELD"):
        monkeypatch.delenv(k, raising=False)
    if base:
        monkeypatch.setenv("KORA_OPENAI_BASE_URL", base)
    if key:
        monkeypatch.setenv("KORA_OPENAI_API_KEY", key)
    monkeypatch.setattr(eng.time, "sleep", lambda s: None)
    c = cfg("openai"); c.models = {"haiku": "gpt-test-mini"}
    e = eng.make(c)
    seen = []
    def wrap(req):
        seen.append(req)
        return handler(req, _json.loads(req.content))
    e.http = httpx.Client(transport=httpx.MockTransport(wrap), headers=e.http.headers)
    return e, seen


def _reply(content=None, tool_calls=None):
    msg = {"role": "assistant", "content": content}
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return httpx.Response(200, json={"choices": [{"message": msg}], "usage": {"prompt_tokens": 10, "completion_tokens": 2}})


def test_openai_complete_sends_system_model_and_limit(monkeypatch):
    e, seen = _oa_engine(monkeypatch, lambda req, body: _reply("NO"))
    r = e.complete("rules", [{"role": "user", "content": "hi"}], "haiku", max_tokens=5)
    body = _json.loads(seen[0].content)
    assert str(seen[0].url) == "https://api.openai.com/v1/chat/completions"
    assert seen[0].headers["authorization"] == "Bearer sk-test"
    assert body["model"] == "gpt-test-mini"
    assert body["messages"][0] == {"role": "system", "content": "rules"}
    assert body["max_completion_tokens"] >= 1024          # never so small that a reasoning model returns nothing
    assert (r.text, r.tokens_in, r.tokens_out) == ("NO", 10, 2)


def test_openai_azure_uses_api_key_header(monkeypatch):
    e, seen = _oa_engine(monkeypatch, lambda req, body: _reply("ok"), base="https://x.openai.azure.com/openai/v1")
    e.complete("s", [{"role": "user", "content": "hi"}], "haiku")
    assert seen[0].headers["api-key"] == "sk-test" and "authorization" not in seen[0].headers


def test_openai_local_server_needs_no_key_and_uses_max_tokens(monkeypatch):
    e, seen = _oa_engine(monkeypatch, lambda req, body: _reply("ok"), base="http://localhost:11434/v1", key=None)
    e.complete("s", [{"role": "user", "content": "hi"}], "haiku")
    body = _json.loads(seen[0].content)
    assert "max_tokens" in body and "authorization" not in seen[0].headers


def test_openai_needs_key_for_openai_com(monkeypatch):
    from kora import engine as eng
    for k in ("KORA_OPENAI_BASE_URL", "KORA_OPENAI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    with pytest.raises(RuntimeError, match="KORA_OPENAI_API_KEY or OPENAI_API_KEY"):
        eng.make(cfg("openai"))


def test_openai_tool_loop_goes_through_call_tool(monkeypatch):
    def handler(req, body):
        if body["messages"][-1]["role"] == "user":
            assert body["tools"][0]["function"]["name"] == "shop__stock"
            return _reply(None, [{"id": "c1", "type": "function", "function": {"name": "shop__stock", "arguments": '{"sku": "LAVA"}'}},
                                 {"id": "c2", "type": "function", "function": {"name": "shop__stock", "arguments": "not json"}}])
        tool_msgs = [m for m in body["messages"] if m["role"] == "tool"]
        assert tool_msgs[0] == {"role": "tool", "tool_call_id": "c1", "content": '{"qty": 37}'}
        assert tool_msgs[1]["content"].startswith("ERROR:")      # broken arguments reach the model as an error, no crash
        return _reply("37 lava lamps")
    e, seen = _oa_engine(monkeypatch, handler)
    calls = []
    tools = [{"name": "shop__stock", "description": "stock", "input_schema": {"type": "object", "properties": {"sku": {"type": "string"}}}}]
    r = e.work("sys", "how many lava lamps?", tools, lambda n, a: calls.append((n, a)) or {"qty": 37}, "haiku")
    assert calls == [("shop__stock", {"sku": "LAVA"})]
    assert r.text == "37 lava lamps" and r.tokens_in == 20


def test_openai_refused_tool_is_shown_to_model(monkeypatch):
    def handler(req, body):
        if body["messages"][-1]["role"] == "user":
            return _reply(None, [{"id": "c1", "type": "function", "function": {"name": "mail__send", "arguments": "{}"}}])
        return _reply(body["messages"][-1]["content"])
    e, _ = _oa_engine(monkeypatch, handler)
    def refuse(n, a):
        raise PermissionError("skill may only draft")
    assert e.work("s", "send it", [{"name": "mail__send", "input_schema": {}}], refuse, "haiku").text == "ERROR: skill may only draft"


def test_openai_retries_rate_limit_then_reports_errors(monkeypatch):
    n = {"i": 0}
    def flaky(req, body):
        n["i"] += 1
        return httpx.Response(429, json={}) if n["i"] == 1 else _reply("ok")
    e, seen = _oa_engine(monkeypatch, flaky)
    assert e.complete("s", [{"role": "user", "content": "x"}], "haiku").text == "ok" and len(seen) == 2
    e, _ = _oa_engine(monkeypatch, lambda req, body: httpx.Response(401, json={"error": "bad key"}))
    with pytest.raises(RuntimeError, match="model API 401"):
        e.complete("s", [{"role": "user", "content": "x"}], "haiku")
