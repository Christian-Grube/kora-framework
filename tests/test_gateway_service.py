"""Gateway service (1.2): signed job tickets, the separate service, and declarative REST connectors."""
import base64, io, json, shutil, time
from pathlib import Path
import httpx, pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
SECRET = "s" * 40


# ---------------------------------------------------------------- tickets
def test_ticket_roundtrip_and_tampering():
    from kora.ticket import sign, verify, TicketError
    t = sign({"kind": "job", "user": "sam"}, SECRET.encode(), 60)
    assert verify(t, SECRET.encode(), "job")["user"] == "sam"
    body, sig = t.split(".")
    forged = base64.urlsafe_b64encode(json.dumps({"kind": "job", "user": "robin", "exp": time.time() + 60}).encode()).rstrip(b"=").decode()
    for bad in (f"{forged}.{sig}", t + "x", "nonsense"):
        with pytest.raises(TicketError):
            verify(bad, SECRET.encode(), "job")
    with pytest.raises(TicketError, match="signature"):
        verify(t, b"x" * 40, "job")
    with pytest.raises(TicketError, match="not 'apply'"):
        verify(t, SECRET.encode(), "apply")
    with pytest.raises(TicketError, match="expired"):
        verify(sign({"kind": "job"}, SECRET.encode(), -1), SECRET.encode(), "job")


def test_secret_must_be_long(monkeypatch):
    from kora.ticket import secret_from_env, TicketError
    monkeypatch.setenv("KORA_GATEWAY_SECRET", "short")
    with pytest.raises(TicketError):
        secret_from_env()


# ---------------------------------------------------------------- core + separate gateway service
@pytest.fixture()
def split(tmp_path, monkeypatch):
    """KORA core in remote mode, gateway service as its own app. They talk only over HTTP with tickets."""
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    for k, v in {"KORA_HOME": str(home), "KORA_ENGINE": "offline", "KORA_OFFLINE_DELAY": "0",
                 "KORA_GATEWAY_SECRET": SECRET, "KORA_GATEWAY_URL": "http://gateway:8710", "KORA_KEY_CHAT": "chat-secret-123"}.items():
        monkeypatch.setenv(k, v)
    from kora import config, gateway
    from kora.gateway_server import create_gateway_app
    log = io.StringIO()
    gw_client = TestClient(create_gateway_app(home, SECRET.encode(), audit_to=log))
    orig = gateway.RemoteBackend
    monkeypatch.setattr(gateway, "RemoteBackend", lambda url, secret, ttl=660: orig(url, secret, client=gw_client, ttl=ttl))
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    c = TestClient(create_app(k, start=True))
    yield c, k, gw_client, log
    k.stop()
    gateway.use(gateway.LocalBackend())


def audit_lines(log):
    return [json.loads(l) for l in log.getvalue().splitlines()]


def test_remote_mode_answers_and_audits_on_both_sides(split):
    c, k, _, log = split
    from kora import gateway
    assert gateway.BACKEND.kind == "remote"
    r = c.post("/api/ask", json={"text": "stock and sales figures", "wait": 20}, headers={"X-KORA-User": "robin"}).json()
    assert r["status"] == "answered" and all(j["status"] == "done" for j in r["jobs"])
    calls = [a for a in audit_lines(log) if a["kind"] == "gateway.call"]
    assert calls and {a["user"] for a in calls} == {"robin"}
    core = k.store.q("SELECT detail FROM audit WHERE kind='gateway.call'")
    assert core and all(json.loads(x["detail"])["backend"] == "remote" for x in core)


def test_remote_draft_is_applied_by_the_service_after_approval(split):
    c, k, _, log = split
    c.post("/api/ask", json={"text": "make a quote for Bayside High", "wait": 20}, headers={"X-KORA-User": "sam"})
    a = c.get("/v1/approvals", headers={"X-KORA-User": "robin"}).json()[0]
    r = c.post(f"/v1/approvals/{a['id']}/approve", headers={"X-KORA-User": "robin"})
    assert r.status_code == 200 and r.json()["result"]["to"] == "Bayside High"
    applied = [x for x in audit_lines(log) if x["kind"] == "gateway.applied"]
    assert applied == [{**applied[0], "approval": a["id"], "by": "robin"}]


def test_service_refuses_forged_and_foreign_tickets(split):
    _, _, gw, log = split
    from kora.ticket import sign
    claims = {"job": 1, "user": "alex", "roles": ["staff"], "scope": {}, "skill": "stock-keeper",
              "commands": ["warehouse.stock.list"], "levels": ["read"]}
    ok = gw.post("/v1/call", json={"ticket": sign({**claims, "kind": "job"}, SECRET.encode(), 60), "command": "warehouse.stock.list"})
    assert ok.status_code == 200 and ok.json()["result"]
    forged = sign({**claims, "kind": "job"}, b"f" * 40, 60)
    assert gw.post("/v1/call", json={"ticket": forged, "command": "warehouse.stock.list"}).status_code == 401
    other = gw.post("/v1/call", json={"ticket": sign({**claims, "kind": "job"}, SECRET.encode(), 60), "command": "shop.sales.by_month"})
    assert other.status_code == 403
    assert gw.get("/v1/catalog", headers={"X-KORA-Ticket": forged}).status_code == 401
    assert any(x["kind"] == "gateway.ticket_refused" for x in audit_lines(log))


def test_service_enforces_level_on_its_own(split):
    _, _, gw, _ = split
    from kora.ticket import sign
    cat = gw.get("/v1/catalog", headers={"X-KORA-Ticket": sign({"kind": "catalog"}, SECRET.encode(), 60)}).json()
    draft = next(n for n, s in cat.items() if s["level"] == "draft")
    read = next(n for n, s in cat.items() if s["level"] == "read")
    t = sign({"kind": "job", "job": 1, "user": "x", "skill": "s", "commands": [draft], "levels": ["read"]}, SECRET.encode(), 60)
    r = gw.post("/v1/call", json={"ticket": t, "command": draft})
    assert r.status_code == 403 and "draft" in r.json()["detail"]
    t = sign({"kind": "apply", "command": read, "payload": {}, "approval": 1, "by": "x"}, SECRET.encode(), 60)
    assert gw.post("/v1/apply", json={"ticket": t}).status_code == 403
    assert gw.post("/v1/call", json={"ticket": sign({"kind": "job", "commands": ["no.such"], "levels": ["read"]}, SECRET.encode(), 60),
                                     "command": "no.such"}).status_code == 404


def test_core_fails_fast_when_service_is_missing(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_GATEWAY_SECRET", SECRET)
    monkeypatch.setenv("KORA_GATEWAY_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("KORA_GATEWAY_WAIT", "0")
    from kora import config, gateway
    from kora.runtime import Kora
    with pytest.raises(gateway.GatewayError, match="not reachable"):
        Kora(config.load(home))
    gateway.use(gateway.LocalBackend())


def test_core_refuses_to_start_without_secret(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.delenv("KORA_GATEWAY_SECRET", raising=False)
    monkeypatch.setenv("KORA_GATEWAY_URL", "http://127.0.0.1:9")
    from kora import config, gateway
    from kora.runtime import Kora
    from kora.ticket import TicketError
    with pytest.raises(TicketError):
        Kora(config.load(home))
    gateway.use(gateway.LocalBackend())


# ---------------------------------------------------------------- declarative REST connector
ERP = """
gateway: erp
base_url_env: ERP_URL
auth: { type: basic, user_env: ERP_USER, password_env: ERP_PASSWORD }
forward_user: X-On-Behalf-Of
forward_approver: X-Approved-By
commands:
  orders.open:
    level: read
    description: Open orders
    params: { customer: { type: string, required: true } }
    method: GET
    path: /orders
    query: { customer: "{customer}", region: "{scope.region}", status: open }
    pick: data.items
  quote.create:
    level: draft
    summary: "Quote for {customer}: {amount} EUR"
    params: { customer: { type: string, required: true }, amount: { type: number, required: true } }
    method: POST
    path: /quotes
    body: { customer: "{customer}", amount: "{amount}", requested_by: "{user}" }
"""


@pytest.fixture()
def erp(tmp_path, monkeypatch):
    seen = []
    def handler(req: httpx.Request):
        seen.append(req)
        if req.url.path == "/api/orders":
            return httpx.Response(200, json={"data": {"items": [{"id": 7, "q": dict(req.url.params)}]}})
        if req.url.path == "/api/quotes":
            return httpx.Response(201, json={"quote": "Q-1", "got": json.loads(req.content)})
        if req.url.path == "/token":
            return httpx.Response(200, json={"access_token": f"tok{len(seen)}", "expires_in": 3600})
        return httpx.Response(404)
    monkeypatch.setenv("ERP_URL", "https://erp.example/api")
    monkeypatch.setenv("ERP_USER", "svc")
    monkeypatch.setenv("ERP_PASSWORD", "pw")
    (tmp_path / "erp.yaml").write_text(ERP)
    from kora import gateway
    from kora.connectors import load_connector
    gateway.REGISTRY.clear()
    load_connector(tmp_path / "erp.yaml", httpx.Client(transport=httpx.MockTransport(handler)))
    return seen, tmp_path


def claims(user="jo", scope=None):
    return {"job": 1, "user": user, "roles": [], "scope": scope or {}, "skill": "s"}


def test_connector_read_with_scope_auth_and_forwarded_user(erp):
    seen, _ = erp
    from kora import gateway
    out = gateway.run_local(claims("jo", {"region": "west"}), "erp.orders.open", {"customer": "Bayside High"})
    assert out == [{"id": 7, "q": {"customer": "Bayside High", "region": "west", "status": "open"}}]
    req = seen[-1]
    assert str(req.url).startswith("https://erp.example/api/orders")
    assert req.headers["authorization"] == "Basic " + base64.b64encode(b"svc:pw").decode()
    assert req.headers["x-on-behalf-of"] == "jo"


def test_connector_without_scope_omits_the_filter(erp):
    from kora import gateway
    out = gateway.run_local(claims("robin"), "erp.orders.open", {"customer": "X"})
    assert "region" not in out[0]["q"]


def test_connector_required_param_and_missing_secret(erp, monkeypatch):
    from kora import gateway
    with pytest.raises(ValueError, match="customer"):
        gateway.run_local(claims(), "erp.orders.open", {})
    monkeypatch.delenv("ERP_PASSWORD")
    with pytest.raises(KeyError, match="ERP_PASSWORD"):
        gateway.run_local(claims(), "erp.orders.open", {"customer": "X"})


def test_connector_draft_posts_only_on_apply(erp):
    seen, _ = erp
    from kora import gateway
    n = len(seen)
    d = gateway.run_local(claims("sam"), "erp.quote.create", {"customer": "Bayside High", "amount": 2988})
    assert d["summary"] == "Quote for Bayside High: 2988 EUR" and len(seen) == n, "draft must not call the system"
    r = gateway.apply_local("erp.quote.create", d["payload"])
    assert r["got"] == {"customer": "Bayside High", "amount": 2988, "requested_by": "sam"}
    assert seen[-1].method == "POST" and seen[-1].headers["x-on-behalf-of"] == "sam"


def test_connector_catalog_and_tool_spec(erp):
    from kora import gateway
    gateway.use(gateway.LocalBackend())
    cat = gateway.local_catalog()
    assert cat["erp.orders.open"]["accepts"] == ["customer"] and cat["erp.quote.create"]["level"] == "draft"
    spec = gateway.tool_spec("erp.quote.create")
    assert spec["name"] == "erp__quote__create" and set(spec["input_schema"]["required"]) == {"customer", "amount"}


def test_connector_oauth2_token_is_cached(tmp_path, monkeypatch):
    calls = []
    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/token":
            assert b"grant_type=client_credentials" in req.content
            return httpx.Response(200, json={"access_token": "abc", "expires_in": 3600})
        assert req.headers["authorization"] == "Bearer abc"
        return httpx.Response(200, json={"ok": True})
    monkeypatch.setenv("CID", "id")
    monkeypatch.setenv("CSEC", "sec")
    (tmp_path / "crm.yaml").write_text("""
gateway: crm
base_url: https://crm.example
auth: { type: oauth2, token_url: https://login.example/token, client_id_env: CID, client_secret_env: CSEC, scope: api://crm/.default }
commands:
  ping: { level: read, method: GET, path: /ping }
""")
    from kora import gateway
    from kora.connectors import load_connector
    gateway.REGISTRY.clear()
    load_connector(tmp_path / "crm.yaml", httpx.Client(transport=httpx.MockTransport(handler)))
    for _ in range(3):
        assert gateway.run_local(claims(), "crm.ping", {}) == {"ok": True}
    assert calls.count("/token") == 1 and calls.count("/ping") == 3


def test_render_keeps_types_and_drops_missing():
    from kora.connectors import render, _MISSING
    v = {"n": 5, "user": "sam", "scope": {"region": "west"}}
    assert render("{n}", v) == 5
    assert render("id-{n}", v) == "id-5"
    assert render({"a": "{scope.region}", "b": "{scope.country}", "c": ["{user}", "{nope}"]}, v) == {"a": "west", "c": ["sam"]}
    assert render("{nope}", v) is _MISSING


def test_connector_apply_names_the_approver(erp):
    seen, _ = erp
    from kora import gateway
    d = gateway.run_local(claims("sam"), "erp.quote.create", {"customer": "Bayside High", "amount": 10})
    gateway.apply_local("erp.quote.create", {**d["payload"], "approved_by": "robin"})
    assert seen[-1].headers["x-on-behalf-of"] == "sam" and seen[-1].headers["x-approved-by"] == "robin"
