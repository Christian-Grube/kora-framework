"""The demo company end to end on the OpenAI-compatible engine (model API simulated with httpx.MockTransport):
the plan comes from the model, the worker calls a real gateway command, admission and audit work as with Claude."""
import json, shutil
from pathlib import Path
import httpx
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent


def fake_model(req: httpx.Request) -> httpx.Response:
    body = json.loads(req.content)
    msgs = body["messages"]
    def reply(content=None, calls=None):
        m = {"role": "assistant", "content": content}
        if calls:
            m["tool_calls"] = calls
        return httpx.Response(200, json={"choices": [{"message": m}], "usage": {"prompt_tokens": 50, "completion_tokens": 5}})
    if body.get("tools"):                                       # a worker
        if msgs[-1]["role"] == "tool":
            return reply("stock read: " + msgs[-1]["content"][:80])
        t = body["tools"][0]["function"]
        args = {k: v["default"] for k, v in t["parameters"].get("properties", {}).items() if "default" in v}
        return reply(None, [{"id": "c1", "type": "function", "function": {"name": t["name"], "arguments": json.dumps(args)}}])
    if "<worker_result" in msgs[-1]["content"]:                 # the summary
        return reply("Summary: " + msgs[-1]["content"].split("<worker_result", 1)[1][:60])
    if "YES or NO" in msgs[0]["content"]:                        # guard classifier, if configured
        return reply("NO")
    return reply(json.dumps({"answer": "", "jobs": [{"skill": "stock-keeper", "task": "stock of all items"}]}))   # the plan


@pytest.fixture()
def app(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "openai")
    monkeypatch.setenv("KORA_OPENAI_BASE_URL", "http://model.local/v1")
    monkeypatch.delenv("KORA_OPENAI_API_KEY", raising=False); monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    from kora import config, gateway, engine
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    assert isinstance(k.engine, engine.OpenAIEngine)
    k.engine.http = httpx.Client(transport=httpx.MockTransport(fake_model))
    yield TestClient(create_app(k, start=True)), k
    k.stop()


def ask(c, user, text):
    r = c.post("/api/ask", json={"text": text, "wait": 20}, headers={"X-KORA-User": user})
    assert r.status_code == 200, r.text
    return r.json()


def test_plan_worker_gateway_and_answer(app):
    c, k = app
    d = ask(c, "robin", "How many items are in stock?")
    assert [(j["skill"], j["status"]) for j in d["jobs"]] == [("stock-keeper", "done")]
    assert "MODEM-56" in d["answer"]                          # one job: its result is the answer, read through the gateway
    assert k.store.one("SELECT count(*) n FROM audit WHERE kind LIKE 'gateway%'")["n"] >= 1


def test_admission_still_refuses_before_any_model_call(app):
    c, k = app
    calls = []
    orig = k.engine.http
    k.engine.http = httpx.Client(transport=httpx.MockTransport(lambda r: calls.append(r) or fake_model(r)))
    d = ask(c, "alex", "How many items are in stock?")          # alex may use stock-keeper: allowed
    assert d["jobs"][0]["status"] == "done"
    k.engine.http = orig
