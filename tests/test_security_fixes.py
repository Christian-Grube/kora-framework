"""Fixes of the review of December 2026: dev mode on the network, double apply, path injection, open status."""
import threading
import pytest
from fastapi.testclient import TestClient
from test_kora import app, ask  # noqa: F401  (fixture)


# 1 -- dev mode trusts a header: only on loopback, or when explicitly allowed
def test_dev_mode_refused_on_the_network():
    from kora.server import dev_mode_refused
    assert dev_mode_refused("dev", "0.0.0.0", None)
    assert dev_mode_refused("dev", "10.1.2.3", "0")
    assert dev_mode_refused("dev", "127.0.0.1", None) is None
    assert dev_mode_refused("dev", "0.0.0.0", "1") is None
    assert dev_mode_refused("oidc", "0.0.0.0", None) is None


# 2 -- one draft is applied once, also when two approvers click at the same time
def test_draft_is_applied_only_once_under_concurrency(app):
    c, k = app
    from kora import gateway
    ask(c, "sam", "make a quote for Bayside High")
    aid = k.store.q("SELECT id FROM approvals WHERE status='pending'")[0]["id"]
    calls, real = [], gateway.BACKEND.apply
    gate = threading.Barrier(2)
    def slow_apply(*a, **kw):
        calls.append(a)
        return real(*a, **kw)
    gateway.BACKEND.apply = slow_apply
    results = []
    def approve(who):
        gate.wait()
        try:
            results.append(gateway.decide(k.store, aid, who, "approve")["status"])
        except gateway.GatewayError as e:
            results.append("refused")
    try:
        ts = [threading.Thread(target=approve, args=(u,)) for u in ("robin", "robin")]
        [t.start() for t in ts]; [t.join() for t in ts]
    finally:
        gateway.BACKEND.apply = real
    assert len(calls) == 1 and sorted(results) == ["applied", "refused"]
    assert c.post(f"/api/approvals/{aid}/approve", headers={"X-KORA-User": "robin"}).status_code == 409


def test_failed_apply_leaves_the_draft_pending(app):
    c, k = app
    from kora import gateway
    ask(c, "sam", "make a quote for Bayside High")
    aid = k.store.q("SELECT id FROM approvals WHERE status='pending'")[0]["id"]
    real = gateway.BACKEND.apply
    gateway.BACKEND.apply = lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ERP down"))
    try:
        with pytest.raises(gateway.ApplyFailed, match="ERP down.*still pending"):
            gateway.decide(k.store, aid, "robin", "approve")
    finally:
        gateway.BACKEND.apply = real
    assert k.store.approval(aid)["status"] == "pending"
    assert gateway.decide(k.store, aid, "robin", "approve")["status"] == "applied"


# 3 -- a value from the model stays inside its path segment
def test_path_values_are_encoded_and_dot_segments_refused():
    from kora.connectors import render_path, _MISSING
    v = {"customer": "../../admin/users#", "id": "A 1/2?x"}
    assert render_path("/customers/{id}/orders", v) == "/customers/A%201%2F2%3Fx/orders"
    assert render_path("/customers/{customer}/orders", v) == "/customers/..%2F..%2Fadmin%2Fusers%23/orders"
    for bad in ("..", ".", ""):
        with pytest.raises(ValueError):
            render_path("/customers/{c}/orders", {"c": bad})
    with pytest.raises(ValueError):
        render_path("/x/{c}", {"c": {"a": 1}})
    assert render_path("/x/{nope}", v) is _MISSING


# 4 -- /api/status needs an identity; staff see only their own items
def test_status_needs_identity_and_filters_for_staff(app):
    c, k = app
    assert c.get("/api/status").status_code == 401
    ask(c, "sam", "make a quote for Bayside High")
    ask(c, "robin", "Show me the stock")
    full = c.get("/api/status", headers={"X-KORA-User": "robin"}).json()
    assert {r["user"] for r in full["recent"]} >= {"sam", "robin"}
    own = c.get("/api/status", headers={"X-KORA-User": "alex"}).json()
    assert own["recent"] == [] and own["turns"] == [] and own["approvals"] == []


def test_guard_source_has_no_raw_hidden_characters():
    # the guard looks for invisible characters, but its own source spells them as escapes
    from pathlib import Path
    src = Path(__file__).resolve().parents[1].joinpath("kora", "guard.py").read_text(encoding="utf-8")
    hidden = [*range(0x200b, 0x2010), *range(0x202a, 0x202f), *range(0x2060, 0x2070), 0xfeff]
    assert not [c for c in src if ord(c) in hidden or ord(c) >= 0xe0000]
    from kora import guard
    assert guard._HIDDEN.search("a\u202eb") and guard._HIDDEN.search("x\U000e0041")


def test_gateway_service_defaults_to_loopback(monkeypatch):
    from kora import gateway_server
    import uvicorn
    seen = {}
    monkeypatch.delenv("KORA_GATEWAY_HOST", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port: seen.update(host=host, port=port))
    monkeypatch.setattr(gateway_server, "create_gateway_app", lambda *a, **k: None)
    gateway_server.main()
    assert seen["host"] == "127.0.0.1"
