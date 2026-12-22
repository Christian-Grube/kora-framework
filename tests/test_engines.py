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
    r = eng.make(cfg(engine))
    e = r.engine_for("haiku")
    assert isinstance(e.client, FakeClient) and e.client.kw == expect_kw
    assert r.complete("sys", [{"role": "user", "content": "hi"}], "haiku").text == "ok"
    assert e.client.messages.calls[-1]["model"] == expect_model


def test_missing_platform_settings_are_named(monkeypatch):
    from kora import engine as eng
    monkeypatch.delenv("AWS_REGION", raising=False); monkeypatch.delenv("KORA_AWS_REGION", raising=False)
    with pytest.raises(RuntimeError, match="KORA_AWS_REGION or AWS_REGION"):
        eng.make(cfg("bedrock"))
    with pytest.raises(ValueError, match="unknown engine"):
        eng.make(cfg("watson"))


def test_bedrock_keeps_explicit_ids():
    from kora.engine import platform_model
    assert platform_model("bedrock", "global.anthropic.claude-fable-5-2") == "global.anthropic.claude-fable-5-2"
    assert platform_model("vertex", "claude-opus-5-5") == "claude-opus-5-5"
