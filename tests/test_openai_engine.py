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
    monkeypatch.setattr(eng._OPENER, "open", fake_urlopen)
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
    monkeypatch.setattr(eng._OPENER, "open", boom)
    e.retries = 0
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


class _Resp:
    def __init__(self, raw): self.raw = raw
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self, *a): return self.raw


def test_no_redirect_carries_a_key_elsewhere(monkeypatch):
    """N9-01: a 301/302/303 from the endpoint must not take the key to the redirect target."""
    import http.server, threading
    hits = []
    class H(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            hits.append((self.path, self.headers.get("Authorization")))
            self.send_response(302); self.send_header("Location", "/elsewhere"); self.send_header("Content-Length", "0"); self.end_headers()
        def log_message(self, *a): pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True); t.start()
    try:
        monkeypatch.setenv("K", "k-secret")
        e = eng.OpenAIEngine(cfg({}), "m", {"engine": "openai", "base_url": f"http://127.0.0.1:{srv.server_port}/v1", "api_key_env": "K", "retries": 0})
        with pytest.raises(eng.EngineError, match="HTTP 302"):
            e.complete("s", [{"role": "user", "content": "x"}], "m")
        assert [h[0] for h in hits] == ["/v1/chat/completions"]
    finally:
        srv.shutdown()


def test_bad_answers_name_the_model(monkeypatch):
    """N9-05: timeouts, non-JSON and odd shapes give an EngineError naming the model, nothing from the answer."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    e = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai", "retries": 0})
    for raw in (b"<html>ZQSECRET</html>", b"[1,2]", b'{"choices": []}', b'{"choices": [{"message": "ZQSECRET"}]}'):
        monkeypatch.setattr(eng._OPENER, "open", lambda req, timeout=0, raw=raw: _Resp(raw))
        with pytest.raises(eng.EngineError) as x:
            e.complete("s", [{"role": "user", "content": "x"}], "gpt")
        assert str(x.value).startswith("model gpt:") and "ZQSECRET" not in str(x.value)
    def slow(req, timeout=0): raise TimeoutError("timed out")
    monkeypatch.setattr(eng._OPENER, "open", slow)
    with pytest.raises(eng.EngineError, match="model gpt: no answer in time"):
        e.complete("s", [{"role": "user", "content": "x"}], "gpt")
    e2 = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai"}, post=lambda u, h, b: {"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": "x"}})
    assert e2.complete("s", [{"role": "user", "content": "x"}], "gpt").tokens_in == 0
    e3 = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai"}, post=lambda u, h, b: {"choices": [{"message": {"tool_calls": "junk"}}]})
    with pytest.raises(eng.EngineError, match="malformed tool calls"):
        e3.work("s", "t", TOOLS, lambda n, a: None, "gpt")


def test_retry_on_429_then_success(monkeypatch):
    """N9-07: 429 and 5xx are retried, honouring Retry-After."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    calls, slept = [], []
    def flaky(req, timeout=0):
        calls.append(1)
        if len(calls) < 3:
            raise eng.urllib.error.HTTPError(req.full_url, 429 if len(calls) == 1 else 503, "busy", {"Retry-After": "1"}, None)
        return _Resp(b'{"choices": [{"message": {"content": "ok"}}]}')
    monkeypatch.setattr(eng._OPENER, "open", flaky)
    monkeypatch.setattr(eng.time, "sleep", slept.append)
    e = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai"})
    assert e.complete("s", [{"role": "user", "content": "x"}], "gpt").text == "ok" and len(calls) == 3 and slept == [1.0, 1.0]


def test_arguments_must_be_an_object(monkeypatch):
    """N9-06: null or a list must not run the tool with defaults."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    srv = FakeServer([{"tool_calls": [{"id": "a", "function": {"name": "shop__stock", "arguments": "null"}},
                                      {"id": "b", "function": {"name": "shop__stock", "arguments": "[1,2]"}}]}, {"content": "done"}])
    e = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai"}, post=srv)
    ran = []
    assert e.work("s", "t", TOOLS, lambda n, a: ran.append(a), "gpt").text == "done"
    assert ran == [] and all(m["content"] == "ERROR: arguments must be a JSON object" for m in srv.calls[1]["body"]["messages"][-2:])


def test_token_renewal_and_token_param(monkeypatch):
    """N9-08: a short-lived token is reused within its life; N9-12: reasoning models get max_completion_tokens."""
    monkeypatch.setenv("I", "i"); monkeypatch.setenv("S", "s")
    fetched = []
    def tok(req, timeout=0):
        fetched.append(1); return _Resp(json.dumps({"access_token": "t", "expires_in": 30}).encode())
    monkeypatch.setattr(eng._OPENER, "open", tok)
    srv = FakeServer([{"content": "a"}, {"content": "b"}])
    e = eng.OpenAIEngine(cfg({}), "hub", {"engine": "openai", "base_url": "https://gw.example/v1", "token_param": "max_completion_tokens",
                                          "oauth": {"token_url": "https://auth.example/t", "client_id_env": "I", "client_secret_env": "S"}}, post=srv)
    e.complete("s", [{"role": "user", "content": "1"}], "hub"); e.complete("s", [{"role": "user", "content": "2"}], "hub")
    assert len(fetched) == 1
    assert "max_completion_tokens" in srv.calls[0]["body"] and "max_tokens" not in srv.calls[0]["body"]
    with pytest.raises(RuntimeError, match="token_param"):
        eng.OpenAIEngine(cfg({}), "x", {"engine": "openai", "no_key": True, "base_url": "http://l/v1", "token_param": "tokens"})


def test_quality_comes_from_the_model_id():
    """N9-04: an alias named sonnet that points to a Haiku model is not a strong planner."""
    c = cfg({"sonnet": "claude-haiku-5-5"}, orchestrator="sonnet")
    assert eng.quality_of(c, "sonnet") == "light"
    with pytest.raises(RuntimeError, match="rated light"):
        eng.check_orchestrator(c)


def test_every_model_in_use_is_checked_at_start(monkeypatch):
    """N9-02: a skill on a model that cannot be used stops the start with a list of what is wrong."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.delenv("MISSING_KEY", raising=False)
    c = cfg({"planner": {"engine": "openai", "id": "gpt-x", "quality": "strong"},
             "broken": {"engine": "openai", "base_url": "https://llm.example/v1", "api_key_env": "MISSING_KEY"},
             "odd": {"engine": "watson"}})
    r = eng.make(c)
    with pytest.raises(RuntimeError) as x:
        eng.check_models(c, r, {"planner": {"orchestrator"}, "broken": {"skill a"}, "odd": {"skill b", "guard classifier"}})
    msg = str(x.value)
    assert "broken (used by skill a)" in msg and "MISSING_KEY" in msg and "odd (used by guard classifier, skill b)" in msg
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False); monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    import anthropic
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: object())
    c2 = cfg({"planner": {"engine": "openai", "id": "gpt-x", "quality": "strong"}, "haiku": "claude-haiku-5-5"})
    w = eng.check_models(c2, eng.make(c2), {"planner": {"orchestrator"}, "haiku": {"skill c"}})
    assert len(w) == 1 and "haiku (used by skill c)" in w[0] and "ANTHROPIC_API_KEY" in w[0]


def test_cli_shows_start_refusal_without_traceback(monkeypatch, tmp_path, capsys):
    """N9-09"""
    from kora import cli
    (tmp_path / "kora.yaml").write_text("engine: openai\norchestrator_model: planner\nmodels:\n  planner: {id: gpt-x-mini, quality: light}\n")
    monkeypatch.setenv("KORA_HOME", str(tmp_path)); monkeypatch.setenv("OPENAI_API_KEY", "k")
    with pytest.raises(SystemExit) as x:
        cli.main(["check"])
    assert str(x.value).startswith("kora check: orchestrator_model 'planner' is rated light")


def test_typo_in_a_skill_model_is_not_taken_for_claude(monkeypatch):
    """NEW-B: an alias that is neither in models: nor a Claude ID stops the start."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    c = cfg({"planner": {"engine": "openai", "id": "gpt-x", "quality": "strong"}})
    with pytest.raises(RuntimeError, match="gpt-5-turbo \\(used by skill quotes\\): not defined in models:"):
        eng.check_models(c, eng.make(c), {"planner": {"orchestrator"}, "gpt-5-turbo": {"skill quotes"}})


@pytest.mark.parametrize("entry,match", [
    ({"engine": "openai", "oauth": "yes"}, "oauth must be a mapping"),
    ({"engine": "openai", "headers": ["a"]}, "headers must be a mapping"),
    ({"engine": "openai", "retries": "x"}, "retries must be a number"),
    ({"engine": "openai", "timeout": "abc"}, "timeout must be a number"),
    (42, "must be a model id or a mapping"),
])
def test_malformed_entries_name_the_model(monkeypatch, entry, match):
    """NEW-A: one clear line naming the model, no traceback."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    c = cfg({"planner": {"engine": "openai", "id": "gpt-x", "quality": "strong"}, "bad": entry})
    with pytest.raises(RuntimeError, match="bad.*" + match):
        eng.check_models(c, eng.make(c), {"planner": {"orchestrator"}, "bad": {"skill x"}})


def test_retries_stay_within_one_timeout(monkeypatch):
    """A timeout is not retried, and waits never push a call past its timeout (gateway tickets last only so long)."""
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    calls = []
    def slow(req, timeout=0):
        calls.append(timeout); raise TimeoutError()
    monkeypatch.setattr(eng._OPENER, "open", slow)
    e = eng.OpenAIEngine(cfg({}), "gpt", {"engine": "openai", "timeout": 5})
    with pytest.raises(eng.EngineError, match="no answer in time"):
        e.complete("s", [{"role": "user", "content": "x"}], "gpt")
    assert len(calls) == 1 and calls[0] <= 5
    def busy(req, timeout=0):
        raise eng.urllib.error.HTTPError(req.full_url, 503, "busy", {"Retry-After": "30"}, None)
    monkeypatch.setattr(eng._OPENER, "open", busy)
    slept = []; monkeypatch.setattr(eng.time, "sleep", slept.append)
    with pytest.raises(eng.EngineError, match="HTTP 503"):
        e.complete("s", [{"role": "user", "content": "x"}], "gpt")
    assert slept == []
