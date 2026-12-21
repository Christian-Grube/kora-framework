import pytest
"""Principal propagation (1.7): gateways that sign in as the person who asked, not as a technical user.

Two ways: exchange the person's token at the identity provider (jwt-bearer for Entra on-behalf-of and SAP
XSUAA / Identity Authentication, RFC 8693 token exchange), or the SAP BTP destination service with the
connectivity service and the Cloud Connector. The person's token is kept encrypted per request and only
until the answer is written."""
import io, json, shutil, time
from pathlib import Path
import httpx, pytest
import yaml
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
SECRET = "s" * 40
KEY = "k" * 40


def connector(tmp_path, spec: dict, handler):
    from kora import gateway
    from kora.connectors import load_connector
    gateway.REGISTRY.clear()
    p = tmp_path / f"{spec['gateway']}.yaml"
    p.write_text(yaml.safe_dump(spec))
    gw = load_connector(p, httpx.Client(transport=httpx.MockTransport(handler)))
    return gw.connector


def as_person(token, fn):
    from kora import gateway
    t = gateway.ASSERTION.set(token)
    try:
        return fn()
    finally:
        gateway.ASSERTION.reset(t)


ERP = {"gateway": "erp", "base_url": "https://erp.example", "commands": {
    "orders.open": {"level": "read", "method": "GET", "path": "/orders", "params": {}}}}


# ------------------------------------------------------------------ on behalf of: token exchange
def test_on_behalf_of_exchanges_the_persons_token_and_caches_it(tmp_path, monkeypatch):
    monkeypatch.setenv("ERP_ID", "kora-app")
    monkeypatch.setenv("ERP_SECRET", "app-secret")
    calls = []

    def handler(req):
        calls.append(req)
        if req.url.path == "/token":
            form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
            assert form["grant_type"] == "urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer"
            assert form["assertion"] == "person-jwt" and form["requested_token_use"] == "on_behalf_of"
            assert form["scope"] == "api%3A%2F%2Ferp%2F.default"
            return httpx.Response(200, json={"access_token": "erp-token-for-sam", "expires_in": 3600})
        assert req.headers["Authorization"] == "Bearer erp-token-for-sam"
        return httpx.Response(200, json={"items": [1]})
    spec = {**ERP, "auth": {"type": "on_behalf_of", "grant": "jwt-bearer", "token_url": "https://idp.example/token",
                            "client_id_env": "ERP_ID", "client_secret_env": "ERP_SECRET", "scope": "api://erp/.default",
                            "params": {"requested_token_use": "on_behalf_of"}}}
    conn = connector(tmp_path, spec, handler)
    req = {"method": "GET", "path": "/orders"}
    assert as_person("person-jwt", lambda: conn.request(req, "sam")) == {"items": [1]}
    as_person("person-jwt", lambda: conn.request(req, "sam"))
    assert sum(c.url.path == "/token" for c in calls) == 1           # exchanged once, then cached


def test_token_exchange_grant_rfc8693(tmp_path, monkeypatch):
    monkeypatch.setenv("ERP_ID", "kora-app")
    monkeypatch.setenv("ERP_SECRET", "app-secret")

    def handler(req):
        if req.url.path == "/token":
            body = req.content.decode()
            assert "grant-type%3Atoken-exchange" in body and "subject_token=person-jwt" in body and "audience=erp" in body
            return httpx.Response(200, json={"access_token": "x", "expires_in": 60})
        return httpx.Response(200, json={})
    spec = {**ERP, "auth": {"type": "on_behalf_of", "grant": "token-exchange", "token_url": "https://idp.example/token",
                            "client_id_env": "ERP_ID", "client_secret_env": "ERP_SECRET", "audience": "erp"}}
    conn = connector(tmp_path, spec, handler)
    as_person("person-jwt", lambda: conn.request({"method": "GET", "path": "/orders"}, "sam"))


def test_without_a_persons_sign_in_the_gateway_refuses(tmp_path, monkeypatch):
    from kora.connectors import NoSignIn
    monkeypatch.setenv("ERP_ID", "a"); monkeypatch.setenv("ERP_SECRET", "b")
    spec = {**ERP, "auth": {"type": "on_behalf_of", "token_url": "https://idp.example/token",
                            "client_id_env": "ERP_ID", "client_secret_env": "ERP_SECRET"}}
    conn = connector(tmp_path, spec, lambda r: httpx.Response(500))
    with pytest.raises(NoSignIn, match="no sign-in of a person"):
        conn.request({"method": "GET", "path": "/orders"}, "kora-scheduler")


# ------------------------------------------------------------------ SAP BTP destination service
VCAP = {"destination": [{"credentials": {"clientid": "dest-id", "clientsecret": "dest-secret",
                                          "url": "https://sub.authentication.example", "uri": "https://destination.example"}}],
        "connectivity": [{"credentials": {"clientid": "conn-id", "clientsecret": "conn-secret",
                                           "token_service_url": "https://sub.authentication.example",
                                           "onpremise_proxy_host": "connectivityproxy.internal", "onpremise_proxy_http_port": "20003"}}]}


def btp_handler(dest_answer, seen):
    def handler(req):
        seen.append(req)
        if req.url.path == "/oauth/token":
            cid = dict(x.split("=", 1) for x in req.content.decode().split("&"))["client_id"]
            return httpx.Response(200, json={"access_token": f"{cid}-token", "expires_in": 3600})
        if req.url.host == "destination.example":
            assert req.headers["Authorization"] == "Bearer dest-id-token"
            return httpx.Response(200, json=dest_answer)
        return httpx.Response(200, json={"d": {"results": [{"id": 1}]}})
    return handler


def test_btp_on_premise_with_principal_propagation_through_the_cloud_connector(tmp_path, monkeypatch):
    monkeypatch.setenv("VCAP_SERVICES", json.dumps(VCAP))
    seen = []
    dest = {"destinationConfiguration": {"Name": "ERP_ONPREM", "URL": "http://erp.virtual:443", "ProxyType": "OnPremise",
                                         "Authentication": "PrincipalPropagation", "sap-client": "100",
                                         "CloudConnectorLocationId": "LOC1"}}
    spec = {**ERP, "base_url": None, "auth": {"type": "btp_destination", "destination": "ERP_ONPREM",
                                              "service": "vcap", "connectivity": "vcap"}}
    conn = connector(tmp_path, spec, btp_handler(dest, seen))
    p = as_person("person-jwt", lambda: conn.prepare("sam"))
    assert p["base"] == "http://erp.virtual:443" and p["proxy"] == "http://connectivityproxy.internal:20003"
    assert p["headers"]["SAP-Connectivity-Authentication"] == "Bearer person-jwt"
    assert p["headers"]["Proxy-Authorization"] == "Bearer conn-id-token"
    assert p["headers"]["SAP-Connectivity-SCC-Location_ID"] == "LOC1" and p["query"] == {"sap-client": "100"}
    lookup = next(r for r in seen if r.url.host == "destination.example")
    assert lookup.headers["X-user-token"] == "person-jwt" and lookup.url.path.endswith("/destinations/ERP_ONPREM")
    out = as_person("person-jwt", lambda: conn.request({"method": "GET", "path": "/sap/opu/odata/x"}, "sam"))
    assert out == {"d": {"results": [{"id": 1}]}}
    call = seen[-1]
    assert str(call.url).startswith("http://erp.virtual:443/sap/opu/odata/x") and call.url.params["sap-client"] == "100"


def test_btp_internet_destination_uses_the_tokens_of_the_destination_service(tmp_path, monkeypatch):
    """E.g. an integration flow in SAP Integration Suite or a cloud API: the destination returns the header."""
    monkeypatch.setenv("VCAP_SERVICES", json.dumps(VCAP))
    seen = []
    dest = {"destinationConfiguration": {"URL": "https://cpi.example/http/quotes", "ProxyType": "Internet",
                                         "Authentication": "OAuth2ClientCredentials"},
            "authTokens": [{"type": "Bearer", "value": "t", "http_header": {"key": "Authorization", "value": "Bearer flow-token"}}]}
    spec = {**ERP, "base_url": None, "auth": {"type": "btp_destination", "destination": "CPI_QUOTES", "service": "vcap",
                                              "principal_propagation": False}}
    conn = connector(tmp_path, spec, btp_handler(dest, seen))
    p = conn.prepare("kora-scheduler")                       # no person needed for a technical destination
    assert p["headers"]["Authorization"] == "Bearer flow-token" and p["proxy"] is None
    assert "X-user-token" not in next(r for r in seen if r.url.host == "destination.example").headers


def test_btp_destination_errors_are_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("VCAP_SERVICES", json.dumps(VCAP))
    dest = {"destinationConfiguration": {"URL": "https://x.example"}, "authTokens": [{"error": "user has no access"}]}
    spec = {**ERP, "base_url": None, "auth": {"type": "btp_destination", "destination": "D", "service": "vcap"}}
    conn = connector(tmp_path, spec, btp_handler(dest, []))
    with pytest.raises(RuntimeError, match="user has no access"):
        as_person("person-jwt", lambda: conn.prepare("sam"))


def test_secret_names_of_btp_gateways_show_in_connections(tmp_path):
    from kora.gateway import _secret_names
    spec = {"auth": {"type": "btp_destination", "service_env": "DEST_CREDENTIALS", "connectivity_env": "CONN_CREDENTIALS"}}
    assert _secret_names(spec) == {"DEST_CREDENTIALS", "CONN_CREDENTIALS"}


# ------------------------------------------------------------------ keeping the token: encrypted, per turn, short
@pytest.mark.keep_content
def test_store_keeps_the_token_encrypted_and_only_with_a_key(tmp_path, monkeypatch):
    from kora.store import Store
    s = Store(tmp_path / "k.db")
    monkeypatch.delenv("KORA_ASSERTION_KEY", raising=False)
    assert s.save_assertion(1, "person-jwt", time.time() + 600) is False and s.assertion(1) is None
    monkeypatch.setenv("KORA_ASSERTION_KEY", KEY)
    assert s.save_assertion(1, "person-jwt", time.time() + 600)
    assert "person-jwt" not in json.dumps(s.q("SELECT * FROM turn_assertions"))
    assert s.assertion(1) == "person-jwt"
    s.x("UPDATE turn_assertions SET turn=2 WHERE turn=1")    # bound to its turn: moved, it no longer decrypts
    assert s.assertion(2) is None
    s.save_assertion(3, "old", time.time() + 600)
    s.x("UPDATE turn_assertions SET expires=? WHERE turn=3", (time.time() - 1,))
    assert s.assertion(3) is None and s.drop_expired_assertions() >= 1
    monkeypatch.setenv("KORA_ASSERTION_KEY", "z" * 40)
    s.save_assertion(4, "person-jwt", time.time() + 600)
    monkeypatch.setenv("KORA_ASSERTION_KEY", KEY)
    assert s.assertion(4) is None                              # another key: treated as missing


@pytest.fixture()
def core(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    for k, v in {"KORA_HOME": str(home), "KORA_ENGINE": "offline", "KORA_OFFLINE_DELAY": "0", "KORA_ASSERTION_KEY": KEY}.items():
        monkeypatch.setenv(k, v)
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    k = Kora(config.load(home))
    k.start()
    yield k
    k.stop()


def test_job_runs_with_the_persons_token_and_it_is_deleted_after_the_answer(core, monkeypatch):
    from kora import gateway
    from kora.access import Identity
    k = core
    name = k.skills["stock-keeper"].gateway_commands[0]
    _, cmd = gateway.find(name)
    seen, orig = [], cmd.fn

    def spy(ctx, **kw):
        seen.append(gateway.current_assertion())
        return orig(ctx, **kw)
    monkeypatch.setattr(cmd, "fn", spy)
    ident = k.access.identity("sam", ["TR-Sales"])
    ident.assertion = "header.payload.sig"
    ref = k.ask(ident, "how much stock is left?")
    assert k.store.one("SELECT count(*) n FROM turn_assertions")["n"] in (0, 1)
    end = time.time() + 20
    while time.time() < end and k.store.turn(ref["turn"])["status"] not in ("answered", "failed"):
        time.sleep(0.05)
    assert k.store.turn(ref["turn"])["status"] == "answered"
    assert seen and all(s == "header.payload.sig" for s in seen)
    assert k.store.one("SELECT count(*) n FROM turn_assertions")["n"] == 0
    assert "header.payload.sig" not in json.dumps(k.store.q("SELECT * FROM audit"), default=str)
    assert gateway.current_assertion() is None


def test_identity_does_not_print_the_token():
    from kora.access import Identity
    assert "secret-token" not in repr(Identity(user="sam", assertion="secret-token"))


# ------------------------------------------------------------------ gateway service: token bound to the ticket
def test_service_accepts_only_the_token_named_in_the_ticket(tmp_path, monkeypatch):
    from kora import gateway
    from kora.gateway_server import create_gateway_app
    from kora.ticket import sign
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    gw = TestClient(create_gateway_app(home, SECRET.encode(), audit_to=io.StringIO()))
    _, cmd = gateway.find("warehouse.stock.list")
    seen, orig = [], cmd.fn
    monkeypatch.setattr(cmd, "fn", lambda ctx, **kw: (seen.append(gateway.current_assertion()), orig(ctx, **kw))[1])
    claims = {"kind": "job", "job": 1, "user": "sam", "roles": ["sales"], "scope": {}, "skill": "stock-keeper",
              "commands": ["warehouse.stock.list"], "levels": ["read"]}
    good = sign({**claims, "assertion_sha256": gateway.assertion_hash("person-jwt")}, SECRET.encode(), 60)
    assert gw.post("/v1/call", json={"ticket": good, "command": "warehouse.stock.list", "assertion": "person-jwt"}).status_code == 200
    assert seen == ["person-jwt"]
    r = gw.post("/v1/call", json={"ticket": good, "command": "warehouse.stock.list", "assertion": "someone-else"})
    assert r.status_code == 403
    plain = sign(claims, SECRET.encode(), 60)
    assert gw.post("/v1/call", json={"ticket": plain, "command": "warehouse.stock.list", "assertion": "person-jwt"}).status_code == 403
    assert gw.post("/v1/call", json={"ticket": plain, "command": "warehouse.stock.list"}).status_code == 200
    gateway.use(gateway.LocalBackend())
