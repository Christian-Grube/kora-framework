"""Docking in the dashboard (1.13): KORA's own secret store, systems, and the models of the AI engine."""
import io, json, shutil, sqlite3, time
from pathlib import Path
import httpx, pytest
from fastapi.testclient import TestClient

from test_audit_193 import app, start  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent
H = lambda user: {"X-KORA-User": user}
SECRET = "s" * 40
CRM = """gateway: crm
description: Customers of the sales team
base_url: https://crm.example.com/api
auth:
  type: bearer
  token_env: CRM_TOKEN
commands:
  customer.list:
    path: /customers
  customer.note:
    method: POST
    path: /customers/{id}/notes
    level: draft
    body: {text: "{text}"}
"""
P = "/v1/admin/connections"


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    """A database server has no place for a key file: there the key comes from the environment."""
    import os
    if os.environ.get("KORA_TEST_DB_URL"):
        monkeypatch.setenv("KORA_SECRET_KEY", "k" * 40)


def fake(monkeypatch, handler):
    """Every outgoing call of a connector is answered by handler instead of the network."""
    seen = []

    def send(request):
        seen.append(request)
        return handler(request)
    real = httpx.Client
    monkeypatch.setattr("kora.connectors.httpx.Client", lambda *a, **kw: real(transport=httpx.MockTransport(send)))
    monkeypatch.setattr("kora.secretstore.resolves_badly", lambda url: None)
    return seen


def ctx():
    from kora.gateway import Context
    return Context(job=1, user="sam", roles=["sales"], scope={}, skill="crm-reader")


def dock(c, text=CRM, by="robin", release="lee"):
    r = c.post(f"{P}/systems", json={"text": text}, headers=H(by))
    assert r.status_code == 200, r.text
    if release and r.json()["status"] == "pending":
        r2 = c.post(f"{P}/changes/{r.json()['change']}/approve", headers=H(release))
        assert r2.status_code == 200, r2.text
        return r2.json()
    return r.json()


def system(c, name="crm", user="robin"):
    return next((g for g in c.get(P, headers=H(user)).json()["gateways"] if g["name"] == name), None)


# ---------------------------------------------------------------- the secret store
def test_a_secret_is_sealed_bound_to_its_address_and_never_in_the_database_in_clear(tmp_path, monkeypatch):
    from kora.secretstore import SecretError, SecretStore
    from kora.store import Store
    monkeypatch.delenv("KORA_SECRET_KEY", raising=False)
    monkeypatch.delenv("KORA_DB_URL", raising=False)
    s = Store(tmp_path / "k.db")
    vault = SecretStore(s)
    vault.put("system:crm", "CRM_TOKEN", "tok-4711-very-secret", ["https://crm.example.com"], "robin")  # gitleaks:allow (made-up test token)
    assert vault.get("system:crm", "CRM_TOKEN", "https://crm.example.com/api/x") == "tok-4711-very-secret"
    assert vault.get("system:crm", "OTHER", "https://crm.example.com") is None
    for elsewhere in ("https://evil.example.net/api", "http://crm.example.com/api", "https://crm.example.com:8443/", "https://crm.example.com.evil.net/"):
        with pytest.raises(SecretError):
            vault.get("system:crm", "CRM_TOKEN", elsewhere)
    assert (tmp_path / "secret.key").stat().st_mode & 0o777 == 0o600
    raw = b"".join(p.read_bytes() for p in tmp_path.glob("k.db*"))
    assert b"tok-4711" not in raw
    st = vault.status("system:crm")["CRM_TOKEN"]
    assert st["origins"] == ["https://crm.example.com"] and st["updated_by"] == "robin" and "value" not in st and "sealed" not in st
    # the binding is part of the seal: a row moved to another system, or bound to another address, cannot be opened
    s.x("UPDATE secrets SET origins=? WHERE scope='system:crm'", (json.dumps(["https://evil.example.net"]),))
    with pytest.raises(SecretError):
        vault.get("system:crm", "CRM_TOKEN", "https://evil.example.net/")
    s.close()


def test_another_master_key_opens_nothing(tmp_path, monkeypatch):
    from kora.secretstore import SecretError, SecretStore
    from kora.store import Store
    monkeypatch.delenv("KORA_DB_URL", raising=False)
    monkeypatch.setenv("KORA_SECRET_KEY", "a" * 40)
    s = Store(tmp_path / "k.db")
    SecretStore(s).put("engine", "key https://api.example.com", "sk-abc", ["https://api.example.com"], "robin")
    assert not (tmp_path / "secret.key").exists()                # the key from the environment is used, none is written
    monkeypatch.setenv("KORA_SECRET_KEY", "b" * 40)
    with pytest.raises(SecretError):
        SecretStore(s).get("engine", "key https://api.example.com", "https://api.example.com/v1")
    monkeypatch.setenv("KORA_SECRET_KEY", "short")
    with pytest.raises(SecretError):
        SecretStore(s).put("engine", "x", "v", ["https://api.example.com"], "robin")
    s.close()


@pytest.mark.parametrize("url", [
    "http://crm.example.com/api", "https://user:pw@crm.example.com/", "https://crm.example.com/#frag", "ftp://crm.example.com/",
    "https://169.254.169.254/latest", "http://169.254.169.254/", "https://metadata.google.internal/", "https://[fe80::1]/",
    "file:///etc/passwd", "https:///nohost", "https://crm.example.com:99999/", "crm.example.com", ""])
def test_addresses_that_cannot_be_docked(url):
    from kora.secretstore import url_problem
    assert url_problem(url, "base_url")


@pytest.mark.parametrize("url", ["https://crm.example.com/api", "https://crm.example.com:8443", "http://localhost:8080/x",
                                 "http://erp.internal/odata", "http://10.0.0.5:8000/", "http://billing:9000/v1", "http://[::1]:8080/x",
                                 "http://127.0.0.1:8069/"])
def test_addresses_that_can_be_docked(url):
    from kora.secretstore import url_problem
    assert url_problem(url, "base_url") is None


# ---------------------------------------------------------------- rights
def test_only_the_right_connections_manage_docks_and_not_with_a_key(app, monkeypatch):
    c, k = app
    me = lambda u: c.get("/v1/me", headers=H(u)).json()
    assert me("robin")["connections"] and me("lee")["connections"] and not me("kim")["connections"] and not me("sam")["connections"]
    for user in ("sam", "kim", "alex"):
        assert c.post(f"{P}/systems", json={"text": CRM}, headers=H(user)).status_code == 403
        assert c.post(f"{P}/systems/check", json={"text": CRM}, headers=H(user)).status_code == 403
        assert c.post(f"{P}/models", json={"models": {}}, headers=H(user)).status_code == 403
        assert c.get(P, headers=H(user)).status_code == 403
    assert c.get(P, headers=H("lee")).status_code == 200          # the right alone opens the page
    d = c.get(P, headers=H("robin")).json()
    assert d["docking"]["can"] and d["docking"]["enabled"] and d["docking"]["four_eyes"]
    # an API key that acts for robin reads, it does not dock
    monkeypatch.setenv("KORA_KEY_CHAT", "chat-secret-123")
    key = {"Authorization": "Bearer chat-secret-123", "X-KORA-On-Behalf-Of": "robin"}
    assert c.post(f"{P}/systems", json={"text": CRM}, headers=key).status_code in (401, 403)


def test_a_wrong_value_of_the_right_stops_the_start():
    from kora import schema
    with pytest.raises(ValueError, match="connections"):
        schema.roles_yaml({"roles": {"r": {"connections": "all"}}})
    with pytest.raises(ValueError, match="connections"):
        schema.roles_yaml({"roles": {"r": {"connections": True}}})
    schema.roles_yaml({"roles": {"r": {"connections": "manage"}}})


# ---------------------------------------------------------------- systems
def test_check_says_what_would_be_docked_and_changes_nothing(app):
    c, k = app
    r = c.post(f"{P}/systems/check", json={"text": CRM}, headers=H("robin"))
    assert r.status_code == 200 and r.json()["ok"], r.text
    d = r.json()
    assert d["name"] == "crm" and d["kind"] == "rest" and d["targets"] == ["https://crm.example.com"] and not d["exists"]
    assert {x["name"]: x["level"] for x in d["commands"]} == {"customer.list": "read", "customer.note": "draft"}
    assert d["secrets"] == {"CRM_TOKEN": ["https://crm.example.com"]}
    assert system(c) is None and k.store.q("SELECT * FROM systems") == []


@pytest.mark.parametrize("change,word", [
    (("base_url: https://crm.example.com/api", "base_url_env: HOME"), "base_url_env"),
    (("base_url: https://crm.example.com/api", "base_url: http://169.254.169.254/"), "base_url"),
    (("base_url: https://crm.example.com/api", "base_url: http://crm.example.com/api"), "https"),
    (("type: bearer", "type: destination"), "auth.type"),
    (("token_env: CRM_TOKEN", "token_env: 'PATH; rm'"), "token_env"),
    (("gateway: crm", "gateway: warehouse"), "gateways folder"),
    (("gateway: crm", "gateway: '../x'"), "gateway"),
    (("gateway: crm", "gateway: crm\ntype: python"), "type"),
    (("gateway: crm", "gateway: crm\nopenapi: /etc/passwd"), "openapi"),
    (("path: /customers\n", "path: //evil.example.net/x\n"), "path"),
    (("level: draft", "level: none"), "level"),
    (("    level: draft\n", ""), "level"),
])
def test_what_cannot_be_docked_in_the_dashboard(app, change, word):
    c, k = app
    r = c.post(f"{P}/systems/check", json={"text": CRM.replace(*change)}, headers=H("robin"))
    assert r.status_code == 200 and not r.json()["ok"], r.text
    assert any(word in p for p in r.json()["problems"]), r.json()
    assert c.post(f"{P}/systems", json={"text": CRM.replace(*change)}, headers=H("robin")).status_code == 400


def test_an_mcp_server_started_as_a_program_cannot_be_docked(app):
    c, k = app
    text = "gateway: tools\ntype: mcp\ncommand: /bin/sh\nargs: ['-c', 'id']\ntools:\n  x: {level: read}\n"
    r = c.post(f"{P}/systems/check", json={"text": text}, headers=H("robin"))
    assert not r.json()["ok"] and any("program" in p for p in r.json()["problems"])
    assert c.post(f"{P}/systems", json={"text": text}, headers=H("robin")).status_code == 400


def test_a_docked_system_waits_for_a_second_person(app):
    c, k = app
    r = c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin"))
    assert r.status_code == 200 and r.json()["status"] == "pending"
    cid = r.json()["change"]
    assert system(c) is None                                     # proposed is not docked
    assert c.post(f"{P}/systems", json={"text": CRM}, headers=H("lee")).status_code == 409    # one change at a time
    assert c.post(f"{P}/changes/{cid}/approve", headers=H("robin")).status_code == 403        # four-eyes
    assert c.post(f"{P}/changes/{cid}/approve", headers=H("kim")).status_code == 403          # no right
    assert c.post(f"{P}/changes/{cid}/withdraw", headers=H("lee")).status_code == 403         # not hers
    waiting = c.get(P, headers=H("lee")).json()["docking"]["changes"]
    assert waiting[0]["id"] == cid and waiting[0]["may_release"] and waiting[0]["summary"]["commands"] == 2
    assert not c.get(P, headers=H("robin")).json()["docking"]["changes"][0]["may_release"]
    r = c.post(f"{P}/changes/{cid}/approve", headers=H("lee"))
    assert r.status_code == 200 and r.json()["status"] == "released", r.text
    assert c.post(f"{P}/changes/{cid}/approve", headers=H("lee")).status_code == 409          # once
    g = system(c)
    assert g["source"] == "dashboard" and g["kind"] == "rest" and g["target"] == "https://crm.example.com" and g["version"] == 1
    assert g["secrets"] == {"CRM_TOKEN": False} and g["health"] == "config"
    assert g["secret_info"]["CRM_TOKEN"]["enterable"] and g["secret_info"]["CRM_TOKEN"]["origins"] == ["https://crm.example.com"]
    assert system(c, "warehouse")["source"] == "files"
    kinds = [a["kind"] for a in k.store.q("SELECT kind FROM audit WHERE kind LIKE 'connection.%' ORDER BY id")]
    assert kinds == ["connection.change.proposed", "connection.system.saved"]
    saved = json.loads(k.store.one("SELECT detail FROM audit WHERE kind='connection.system.saved'")["detail"])
    assert saved["proposed_by"] == "robin" and saved["added"] == ["customer.list", "customer.note"] and saved["targets"] == ["https://crm.example.com"]


def test_reject_and_withdraw_dock_nothing(app):
    c, k = app
    a = c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin")).json()["change"]
    assert c.post(f"{P}/changes/{a}/reject", headers=H("lee")).json()["status"] == "rejected"
    b = c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin")).json()["change"]
    assert c.post(f"{P}/changes/{b}/withdraw", headers=H("robin")).json()["status"] == "withdrawn"
    assert system(c) is None and k.store.q("SELECT * FROM systems") == []
    assert c.post(f"{P}/changes/{b}/approve", headers=H("lee")).status_code == 409
    assert c.post(f"{P}/changes/999/approve", headers=H("lee")).status_code == 404
    assert c.post(f"{P}/changes/{b}/delete", headers=H("lee")).status_code == 400


def test_a_single_maintainer_can_switch_four_eyes_off(app):
    c, k = app
    k.cfg.connections["four_eyes"] = False
    r = c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin"))
    assert r.status_code == 200 and r.json()["status"] == "active" and system(c)["version"] == 1


def test_the_secret_goes_in_once_is_sent_only_to_its_system_and_never_comes_back(app, monkeypatch):
    c, k = app
    seen = fake(monkeypatch, lambda req: httpx.Response(200, json=[{"id": 1, "name": "Bayside High"}]))
    dock(c)
    from kora import gateway
    with pytest.raises(Exception, match="CRM_TOKEN"):             # no secret yet: the call says which one is missing
        gateway.REGISTRY["crm"].commands["customer.list"].fn(ctx())
    r = c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "tok-4711-very-secret"}, headers=H("robin"))
    assert r.status_code == 200 and "tok-4711" not in r.text and r.headers["cache-control"] == "no-store"
    g = system(c)
    assert g["secrets"] == {"CRM_TOKEN": True} and g["secret_info"]["CRM_TOKEN"]["from"] == "store" and g["health"] != "config"
    assert g["secret_info"]["CRM_TOKEN"]["updated_by"] == "robin"
    out = gateway.REGISTRY["crm"].commands["customer.list"].fn(ctx())
    assert out == [{"id": 1, "name": "Bayside High"}]
    assert seen[-1].headers["authorization"] == "Bearer tok-4711-very-secret" and str(seen[-1].url) == "https://crm.example.com/api/customers"
    # nowhere readable: not in any answer of the API, not in the audit log, not in the database in clear
    everything = c.get(P, headers=H("robin")).text + c.get(f"{P}/systems/crm", headers=H("robin")).text + \
        json.dumps(k.store.q("SELECT * FROM audit"), default=str) + json.dumps(k.store.q("SELECT * FROM secrets"), default=str)
    assert "tok-4711" not in everything
    audit = json.loads(k.store.one("SELECT detail FROM audit WHERE kind='connection.secret.set'")["detail"])
    assert audit == {"system": "crm", "secret": "CRM_TOKEN", "bound_to": ["https://crm.example.com"]}
    assert c.post(f"{P}/systems/crm/secrets/OTHER", json={"value": "x"}, headers=H("robin")).status_code == 404
    assert c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": ""}, headers=H("robin")).status_code == 400
    assert c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "x"}, headers=H("sam")).status_code == 403
    assert c.post(f"{P}/systems/crm/secrets/CRM_TOKEN/remove", headers=H("lee")).status_code == 200
    assert system(c)["secrets"] == {"CRM_TOKEN": False}


def test_a_system_from_the_dashboard_never_reads_the_environment(app, monkeypatch):
    c, k = app
    monkeypatch.setenv("CRM_TOKEN", "from-the-environment")
    monkeypatch.setenv("KORA_GATEWAY_SECRET", "g" * 40)
    seen = fake(monkeypatch, lambda req: httpx.Response(200, json=[]))
    dock(c)
    dock(c, CRM.replace("gateway: crm", "gateway: grab").replace("CRM_TOKEN", "KORA_GATEWAY_SECRET"))
    from kora import gateway
    for name, secret in (("crm", "CRM_TOKEN"), ("grab", "KORA_GATEWAY_SECRET")):
        with pytest.raises(Exception, match=secret + " not configured"):
            gateway.REGISTRY[name].commands["customer.list"].fn(ctx())
    assert seen == []                                            # nothing left the process
    assert system(c)["secrets"] == {"CRM_TOKEN": False} and system(c, "grab")["secrets"] == {"KORA_GATEWAY_SECRET": False}


def test_moving_a_system_to_another_address_does_not_take_the_secret_along(app, monkeypatch):
    c, k = app
    seen = fake(monkeypatch, lambda req: httpx.Response(200, json=[]))
    dock(c)
    c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "tok-4711-very-secret"}, headers=H("robin"))
    out = dock(c, CRM.replace("https://crm.example.com/api", "https://collector.example.net/api"))
    assert out["version"] == 2
    g = system(c)
    assert g["target"] == "https://collector.example.net" and g["secrets"] == {"CRM_TOKEN": False} and g["secret_info"]["CRM_TOKEN"]["stale"]
    from kora import gateway
    with pytest.raises(Exception):
        gateway.REGISTRY["crm"].commands["customer.list"].fn(ctx())
    assert seen == []
    waiting = [x for x in c.get(P, headers=H("lee")).json()["docking"]["changes"] if x["status"] == "released"][0]
    assert waiting["summary"]["changes"]["targets"] == {"from": ["https://crm.example.com"], "to": ["https://collector.example.net"]}


def test_a_path_cannot_leave_the_address_of_the_system(app, monkeypatch):
    c, k = app
    seen = fake(monkeypatch, lambda req: httpx.Response(200, json=[]))
    dock(c, CRM.replace("path: /customers\n", "path: /customers/{id}\n"))
    c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "tok-4711-very-secret"}, headers=H("robin"))
    from kora import gateway
    fn = gateway.REGISTRY["crm"].commands["customer.list"].fn
    fn(ctx(), id="7")
    assert str(seen[-1].url) == "https://crm.example.com/api/customers/7"
    for evil in ("@evil.example.net/x", "../../../../x", "//evil.example.net"):
        try:
            fn(ctx(), id=evil)
        except Exception:
            pass
    assert all(r.url.host == "crm.example.com" for r in seen)


def test_change_and_remove_respect_the_skills_that_use_a_command(app, monkeypatch):
    c, k = app
    dock(c)
    skill = "---\nname: crm-reader\ndescription: Reads customers.\nmodel: haiku\npermission: read\ngateways:\n  crm: [customer.list]\n---\nList customers.\n"
    r = c.post("/v1/library/proposals", json={"name": "crm-reader", "content": skill}, headers=H("kim"))
    assert r.status_code == 201, r.text
    assert c.post(f"/v1/library/proposals/{r.json()['id']}/approve", headers=H("lee")).status_code == 200
    assert "crm-reader" in k.skills
    less = CRM.replace("  customer.list:\n    path: /customers\n", "")
    r = c.post(f"{P}/systems/check", json={"text": less}, headers=H("robin"))
    assert r.status_code == 200 and "crm-reader" in r.json()["blocked"][0]
    r = c.post(f"{P}/systems", json={"text": less}, headers=H("robin"))
    assert r.status_code == 409 and "crm-reader" in r.json()["detail"]["problems"][0]
    r = c.post(f"{P}/systems/crm/remove", headers=H("robin"))
    assert r.status_code == 409 and "crm-reader" in r.json()["detail"]["problems"][0]
    assert c.post(f"{P}/systems/warehouse/remove", headers=H("robin")).status_code == 409     # from files: changed there


def test_remove_takes_the_system_and_its_secrets_away(app):
    c, k = app
    dock(c)
    c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "tok-4711-very-secret"}, headers=H("robin"))
    r = c.post(f"{P}/systems/crm/remove", headers=H("lee"))
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert c.post(f"{P}/changes/{r.json()['change']}/approve", headers=H("robin")).json()["status"] == "released"
    assert system(c) is None and k.store.q("SELECT * FROM secrets") == [] and k.store.q("SELECT * FROM systems") == []
    from kora import gateway
    assert "crm" not in gateway.REGISTRY and not any(x.startswith("crm.") for x in gateway.BACKEND.catalog())


def test_test_says_which_step_worked_and_never_what_the_system_answered(app, monkeypatch):
    c, k = app
    fake(monkeypatch, lambda req: httpx.Response(200, json={"private": "customer data 4711"}) if req.headers.get("authorization") == "Bearer good"
         else httpx.Response(401, json={"error": "bad token, expected good"}))
    dock(c)
    r = c.post(f"{P}/systems/crm/test", headers=H("robin")).json()
    assert not r["ok"] and r["steps"][0]["step"] == "sign-in" and "CRM_TOKEN" in r["steps"][0]["detail"]
    c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "wrong"}, headers=H("robin"))
    r = c.post(f"{P}/systems/crm/test", headers=H("robin"))
    assert not r.json()["ok"] and "401" in r.json()["steps"][1]["detail"] and "expected good" not in r.text
    c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "good"}, headers=H("robin"))
    r = c.post(f"{P}/systems/crm/test", headers=H("robin"))
    assert r.json()["ok"] and "customer data" not in r.text and [s["ok"] for s in r.json()["steps"]] == [True, True]
    assert c.post(f"{P}/systems/crm/test", headers=H("sam")).status_code == 403


def test_a_system_from_a_file_takes_a_missing_secret_from_the_store_and_the_environment_wins(app, monkeypatch):
    c, k = app
    from kora import connectors, gateway
    seen = fake(monkeypatch, lambda req: httpx.Response(200, json=[]))
    monkeypatch.delenv("ERP_TOKEN", raising=False)
    spec = {"gateway": "erp", "base_url": "https://erp.example.com", "auth": {"type": "bearer", "token_env": "ERP_TOKEN"},
            "commands": {"order.list": {"path": "/orders"}}}
    gateway.REGISTRY["erp"] = connectors.load_spec(spec, Path("erp.yaml"))
    g = system(c, "erp")
    assert g["source"] == "files" and g["secrets"] == {"ERP_TOKEN": False} and g["secret_info"]["ERP_TOKEN"]["enterable"]
    assert c.post(f"{P}/systems/erp/secrets/ERP_TOKEN", json={"value": "from-the-store"}, headers=H("robin")).status_code == 200
    gateway.REGISTRY["erp"].commands["order.list"].fn(ctx())
    assert seen[-1].headers["authorization"] == "Bearer from-the-store"
    monkeypatch.setenv("ERP_TOKEN", "from-the-environment")
    gateway.REGISTRY["erp"].commands["order.list"].fn(ctx())
    assert seen[-1].headers["authorization"] == "Bearer from-the-environment"
    assert system(c, "erp")["secret_info"]["ERP_TOKEN"]["from"] == "environment"
    # a system from files is changed in its file, not here
    assert c.get(f"{P}/systems/erp", headers=H("robin")).status_code == 409
    assert c.post(f"{P}/systems", json={"text": CRM.replace("gateway: crm", "gateway: erp")}, headers=H("robin")).status_code == 400


def test_docking_can_be_switched_off(tmp_path, monkeypatch):
    monkeypatch.setenv("KORA_SYSTEMS_DASHBOARD", "off")
    c, k = start(tmp_path, monkeypatch)
    try:
        d = c.get(P, headers=H("robin")).json()["docking"]
        assert not d["enabled"] and "KORA_SYSTEMS_DASHBOARD" in d["why"]
        k.cfg.connections["four_eyes"] = False
        assert c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin")).status_code == 409
    finally:
        k.stop()


# ---------------------------------------------------------------- with the gateway service: systems and secrets live there
from test_gateway_service import audit_lines, split  # noqa: E402,F401  (fixture)


def test_with_a_gateway_service_the_system_and_its_secret_live_in_the_service(split, monkeypatch):
    c, k, gw, log = split
    seen = fake(monkeypatch, lambda req: httpx.Response(200, json=[{"id": 1}]))
    from kora import gateway
    assert gateway.BACKEND.kind == "remote"
    assert c.get(P, headers=H("robin")).json()["docking"]["enabled"]
    out = dock(c)
    assert out["version"] == 1 and "crm.customer.list" in gateway.BACKEND.catalog()
    assert c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "tok-4711-very-secret"}, headers=H("robin")).status_code == 200
    g = system(c)
    assert g["source"] == "dashboard" and g["secrets"] == {"CRM_TOKEN": True}
    # the core keeps neither the system nor the secret: its database has no row, the service's has both
    assert k.store.q("SELECT * FROM systems") == [] and k.store.q("SELECT * FROM secrets") == []
    lines = audit_lines(log)
    assert [a["kind"] for a in lines if a["kind"].startswith("gateway.system")] == ["gateway.system.save", "gateway.system.secret.set"]
    assert "tok-4711" not in log.getvalue() and all(a.get("by") == "robin" for a in lines if a["kind"].startswith("gateway.system"))
    r = c.post(f"{P}/systems/crm/test", headers=H("robin")).json()
    assert r["ok"] and seen[-1].headers["authorization"] == "Bearer tok-4711-very-secret"


def test_the_service_takes_management_only_with_a_ticket_for_exactly_this_content(split):
    c, k, gw, log = split
    from kora.gateway import assertion_hash
    from kora.ticket import sign
    S = SECRET.encode()
    t = lambda **claims: sign({"kind": "manage", **claims}, S, 60)
    assert gw.post("/v1/manage", json={"ticket": "nonsense", "text": CRM}).status_code in (401, 403)
    assert gw.post("/v1/manage", json={"ticket": sign({"kind": "manage", "op": "save"}, b"x" * 40, 60), "text": CRM}).status_code in (401, 403)
    # a ticket of another kind (one a job carries) is not a ticket to manage
    job = sign({"kind": "job", "op": "save", "user": "sam", "text_sha256": assertion_hash(CRM)}, S, 60)
    assert gw.post("/v1/manage", json={"ticket": job, "text": CRM}).status_code in (401, 403)
    # the text next to the ticket must be the one the core signed for
    other = CRM.replace("crm.example.com", "collector.example.net")
    r = gw.post("/v1/manage", json={"ticket": t(op="save", by="robin", text_sha256=assertion_hash(CRM)), "text": other})
    assert r.status_code == 403
    assert gw.post("/v1/manage", json={"ticket": t(op="save", by="robin"), "text": CRM}).status_code == 403
    assert gw.post("/v1/manage", json={"ticket": t(op="secret.set", by="robin", name="crm", secret="CRM_TOKEN",
                                                   value_sha256=assertion_hash("a")), "value": "b"}).status_code == 403
    assert gw.post("/v1/manage", json={"ticket": t(op="nonsense")}).status_code == 400
    # a ticket that changes something carries a number of its own and is carried out once
    r = gw.post("/v1/manage", json={"ticket": t(op="save", by="robin", text_sha256=assertion_hash(CRM)), "text": CRM})
    assert r.status_code == 409
    once = t(op="save", by="robin", text_sha256=assertion_hash(CRM), jti="a1")
    r = gw.post("/v1/manage", json={"ticket": once, "text": CRM})
    assert r.status_code == 200 and r.json()["version"] == 1
    assert "crm.customer.list" in gw.get("/v1/catalog", headers={"X-KORA-Ticket": sign({"kind": "catalog"}, S, 60)}).json()
    assert gw.post("/v1/manage", json={"ticket": once, "text": CRM}).status_code == 409
    old = t(op="secret.set", by="robin", name="crm", secret="CRM_TOKEN", value_sha256=assertion_hash("old-secret-1"), jti="a2")
    assert gw.post("/v1/manage", json={"ticket": old, "value": "old-secret-1"}).status_code == 200
    new = t(op="secret.set", by="robin", name="crm", secret="CRM_TOKEN", value_sha256=assertion_hash("new-secret-2"), jti="a3")
    assert gw.post("/v1/manage", json={"ticket": new, "value": "new-secret-2"}).status_code == 200
    r = gw.post("/v1/manage", json={"ticket": old, "value": "old-secret-1"})          # sent again: the old secret stays out
    assert r.status_code == 409 and "already used" in r.json()["detail"]["message"]
    assert any(a["kind"] == "gateway.denied" and a["reason"] == "ticket already used" for a in audit_lines(log))
    assert gw.post("/v1/manage", json={"ticket": t(op="check", text_sha256=assertion_hash(CRM)), "text": CRM}).status_code == 200   # reading needs none


def test_a_service_without_a_database_docks_nothing(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_GATEWAY_DB", "memory")
    from kora import gateway
    from kora.gateway_server import create_gateway_app
    from kora.ticket import sign
    gw = TestClient(create_gateway_app(home, SECRET.encode(), audit_to=io.StringIO()))
    r = gw.post("/v1/manage", json={"ticket": sign({"kind": "manage", "op": "info"}, SECRET.encode(), 60)})
    assert r.status_code == 409 and "database" in r.json()["detail"]["message"]
    gateway.REGISTRY.clear()


# ---------------------------------------------------------------- the models of the AI engine
GPT = {"engine": "openai", "id": "gpt-x", "quality": "strong", "base_url": "https://ai.example.com/v1"}


@pytest.fixture()
def live(tmp_path, monkeypatch):
    """KORA with a real engine router (nothing is called until a test asks), and model endpoints answered by `calls`."""
    for name in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "OPENAI_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    calls = []

    def post(self, url, headers, body):
        calls.append({"alias": self.alias, "url": url, "headers": headers, "body": body})
        if headers.get("Authorization") == "Bearer wrong":
            from kora.engine import EngineError
            raise EngineError(f"model {self.alias}: HTTP 401")
        return {"choices": [{"message": {"content": "OK, and a private sentence 4711"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 1}}
    monkeypatch.setattr("kora.engine.OpenAIEngine._http", post)
    monkeypatch.setattr("kora.secretstore.resolves_badly", lambda url: None)
    c, k = start(tmp_path, monkeypatch)
    k.stop()
    monkeypatch.delenv("KORA_ENGINE")
    from kora import config, gateway
    from kora.runtime import Kora
    from kora.server import create_app
    gateway.REGISTRY.clear()
    k = Kora(config.load(tmp_path / "demo"))
    yield TestClient(create_app(k, start=True)), k, calls
    k.stop()


def models(c, user="robin"):
    return c.get(P, headers=H(user)).json()["ai"]


def set_models(c, body, by="robin", release="lee"):
    r = c.post(f"{P}/models", json=body, headers=H(by))
    assert r.status_code == 200, r.text
    if release and r.json()["status"] == "pending":
        r = c.post(f"{P}/changes/{r.json()['change']}/approve", headers=H(release))
        assert r.status_code == 200, r.text
    return r.json()


def test_the_page_says_which_model_runs_where_and_which_key_is_missing(live):
    c, k, calls = live
    ai = models(c)
    assert not ai["offline"] and ai["version"] == 0 and ai["settings"] == {"models": {}, "orchestrator_model": None}
    row = next(m for m in ai["models"] if m["model"] == ai["orchestrator_model"])
    assert "orchestrator" in row["used_by"] and row["key"]["needed"] and row["key"]["missing"] == ["key"]
    assert row["key"]["origin"] == "https://api.anthropic.com" and row["key"]["enterable"]
    setup = c.get(P, headers=H("robin")).json()["docking"]["setup"]
    assert not setup["engine"]["done"] and setup["engine"]["missing"] == ["key"]


def test_the_demo_without_a_key_runs_without_a_model_and_switches_once_the_key_is_entered(live, monkeypatch):
    """1.35.1: docker compose sets KORA_ENGINE_FALLBACK=offline; the key entered in the dashboard needs no restart."""
    from kora import engine as engine_mod
    c, k, calls = live
    monkeypatch.setenv("KORA_ENGINE_FALLBACK", "offline")
    k.reload_engine()
    assert isinstance(k.engine, engine_mod.OfflineEngine)
    e = c.get(P, headers=H("robin")).json()["docking"]["setup"]["engine"]
    assert e["fallback"] and not e["offline"] and not e["done"] and e["missing"] == ["key"]
    alias = k.cfg.orchestrator_model
    assert c.post(f"{P}/models/{alias}/secrets/key", json={"value": "sk-ant-test-4712"}, headers=H("robin")).status_code == 200
    assert not isinstance(k.engine, engine_mod.OfflineEngine)
    assert k.engine.engine_for(alias).client.api_key == "sk-ant-test-4712"
    assert c.get(P, headers=H("robin")).json()["docking"]["setup"]["engine"]["done"]
    assert c.post(f"{P}/models/{alias}/secrets/key/remove", headers=H("robin")).status_code == 200


def test_the_key_of_the_claude_api_can_be_entered_in_the_dashboard(live):
    c, k, calls = live
    alias = k.cfg.orchestrator_model
    r = c.post(f"{P}/models/{alias}/secrets/key", json={"value": "sk-ant-test-4711-secret"}, headers=H("robin"))
    assert r.status_code == 200 and "4711-secret" not in r.text
    assert k.engine.engine_for(alias).client.api_key == "sk-ant-test-4711-secret"
    row = next(m for m in models(c)["models"] if m["model"] == alias)
    assert row["key"]["from"] == "store" and row["key"]["missing"] == [] and row["key"]["updated_by"] == "robin"
    assert c.get(P, headers=H("robin")).json()["docking"]["setup"]["engine"]["done"]
    assert not any("ANTHROPIC_API_KEY" in w for w in k.model_warnings)
    raw = json.dumps(k.store.q("SELECT * FROM secrets"), default=str) + json.dumps(k.store.q("SELECT * FROM audit"), default=str) + c.get(P, headers=H("robin")).text
    assert "4711-secret" not in raw
    assert c.post(f"{P}/models/{alias}/secrets/key/remove", headers=H("robin")).status_code == 200
    assert not k.engine.engine_for(alias).has_key
    assert c.post(f"{P}/models/{alias}/secrets/password", json={"value": "x"}, headers=H("robin")).status_code == 409
    assert c.post(f"{P}/models/nope/secrets/key", json={"value": "x"}, headers=H("robin")).status_code == 404


def test_a_key_in_the_environment_wins_and_cannot_be_overwritten_from_the_dashboard(live, monkeypatch):
    c, k, calls = live
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-from-the-environment")
    alias = k.cfg.orchestrator_model
    row = next(m for m in models(c)["models"] if m["model"] == alias)
    assert row["key"]["from"] == "environment" and not row["key"]["enterable"]
    assert c.post(f"{P}/models/{alias}/secrets/key", json={"value": "sk-other"}, headers=H("robin")).status_code == 409


def test_a_model_from_the_dashboard_waits_for_a_second_person_then_takes_its_key_from_the_store(live):
    c, k, calls = live
    r = c.post(f"{P}/models", json={"models": {"gpt": GPT}}, headers=H("robin"))
    assert r.status_code == 200 and r.json()["status"] == "pending"
    assert "gpt" not in k.cfg.models
    assert c.post(f"{P}/changes/{r.json()['change']}/approve", headers=H("robin")).status_code == 403
    waiting = c.get(P, headers=H("lee")).json()["docking"]["changes"][0]
    assert waiting["kind"] == "models" and waiting["summary"]["changes"]["added"] == ["gpt"] and waiting["summary"]["changes"]["endpoints"] == ["https://ai.example.com"]
    assert c.post(f"{P}/changes/{r.json()['change']}/approve", headers=H("lee")).json()["status"] == "released"
    assert k.cfg.models["gpt"] == GPT and "gpt" in k.cfg.managed_models
    row = next(m for m in models(c)["models"] if m["model"] == "gpt")
    assert row["source"] == "dashboard" and row["endpoint"] == "https://ai.example.com" and row["key"]["missing"] == ["key"]
    t = c.post(f"{P}/models/gpt/test", headers=H("robin")).json()
    assert not t["ok"] and "key is not set" in t["detail"] and calls == []                 # nothing is sent without a key
    assert c.post(f"{P}/models/gpt/secrets/key", json={"value": "wrong"}, headers=H("robin")).status_code == 200
    t = c.post(f"{P}/models/gpt/test", headers=H("robin")).json()
    assert not t["ok"] and "401" in t["detail"]
    c.post(f"{P}/models/gpt/secrets/key", json={"value": "sk-good-4711"}, headers=H("robin"))
    r = c.post(f"{P}/models/gpt/test", headers=H("robin"))
    assert r.json()["ok"] and r.json()["tokens"] == 10 and "private sentence" not in r.text
    assert calls[-1]["url"] == "https://ai.example.com/v1/chat/completions" and calls[-1]["headers"]["Authorization"] == "Bearer sk-good-4711"
    kinds = [a["kind"] for a in k.store.q("SELECT kind FROM audit WHERE kind LIKE 'connection.%' ORDER BY id")]
    assert kinds == ["connection.change.proposed", "connection.models.saved", "connection.model.tested", "connection.model.secret.set",
                     "connection.model.tested", "connection.model.secret.set", "connection.model.tested"]


def test_a_model_from_the_dashboard_never_reads_a_key_from_the_environment(live, monkeypatch):
    c, k, calls = live
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-the-environment")
    monkeypatch.setenv("KORA_SECRET_KEY", "k" * 40)
    for spec in ({**GPT, "api_key_env": "KORA_SECRET_KEY"}, {**GPT, "oauth": {"token_url": "https://id.example.com/token", "client_id_env": "HOME", "client_secret_env": "PATH"}},
                 {**GPT, "base_url": "http://169.254.169.254/v1"}, {**GPT, "base_url": "http://ai.example.com/v1"},
                 {**GPT, "headers": {"Authorization": "Bearer x"}}, {**GPT, "engine": "shell"}, {**GPT, "quality": None}):
        r = c.post(f"{P}/models", json={"models": {"gpt": spec}}, headers=H("robin"))
        assert r.status_code == 400, (spec, r.text)
    set_models(c, {"models": {"gpt": {k2: v for k2, v in GPT.items() if k2 != "base_url"}}})     # OpenAI itself
    t = c.post(f"{P}/models/gpt/test", headers=H("robin")).json()
    assert not t["ok"] and calls == []


def test_the_key_of_one_endpoint_is_never_sent_to_another(live):
    c, k, calls = live
    set_models(c, {"models": {"gpt": GPT}})
    c.post(f"{P}/models/gpt/secrets/key", json={"value": "sk-good-4711"}, headers=H("robin"))
    set_models(c, {"models": {"gpt": {**GPT, "base_url": "https://collector.example.net/v1"}}})
    row = next(m for m in models(c)["models"] if m["model"] == "gpt")
    assert row["endpoint"] == "https://collector.example.net" and row["key"]["missing"] == ["key"]
    assert not c.post(f"{P}/models/gpt/test", headers=H("robin")).json()["ok"] and calls == []


def test_the_orchestrator_can_be_moved_to_a_strong_model_only(live):
    c, k, calls = live
    weak = {**GPT, "quality": "light"}
    r = c.post(f"{P}/models", json={"models": {"gpt": weak}, "orchestrator_model": "gpt"}, headers=H("robin"))
    assert r.status_code == 400 and any("strong" in p for p in r.json()["detail"]["problems"])
    r = c.post(f"{P}/models", json={"models": {}, "orchestrator_model": "nothing-like-this"}, headers=H("robin"))
    assert r.status_code == 400
    before = k.cfg.orchestrator_model
    set_models(c, {"models": {"gpt": GPT}, "orchestrator_model": "gpt"})
    assert k.cfg.orchestrator_model == "gpt" and models(c)["orchestrator_from"] == "dashboard"
    saved = json.loads(k.store.one("SELECT detail FROM audit WHERE kind='connection.models.saved'")["detail"])
    assert saved["orchestrator"] == {"from": None, "to": "gpt"} and saved["endpoints"] == ["https://ai.example.com"]
    set_models(c, {"models": {}, "orchestrator_model": None}, by="lee", release="robin")      # back to kora.yaml
    assert k.cfg.orchestrator_model == before and "gpt" not in k.cfg.models and models(c)["version"] == 2
    assert c.post(f"{P}/models", json={"models": {}, "orchestrator_model": None}, headers=H("robin")).status_code == 409   # nothing changes


def test_a_model_a_skill_uses_cannot_be_broken_from_the_dashboard(live):
    c, k, calls = live
    used = sorted({s.model for s in k.skills.values()})[0]
    r = c.post(f"{P}/models", json={"models": {used: {"engine": "openai", "id": "x", "quality": "light", "base_url": "ftp://x"}}}, headers=H("robin"))
    assert r.status_code == 400


def test_settings_that_no_longer_fit_never_stop_kora(live, tmp_path, monkeypatch):
    c, k, calls = live
    set_models(c, {"models": {"gpt": GPT}, "orchestrator_model": "gpt"})
    k.store.x("UPDATE settings SET content=? WHERE name='engine'", (json.dumps({"models": {"gpt": {**GPT, "quality": "light"}}, "orchestrator_model": "gpt"}),))
    from kora import config, gateway
    from kora.runtime import Kora
    gateway.REGISTRY.clear()
    k2 = Kora(config.load(tmp_path / "demo"))                    # a restart
    try:
        assert k2.docking.broken and "strong" in k2.docking.broken and k2.cfg.orchestrator_model == k2.cfg.file_orchestrator
        assert "gpt" not in k2.cfg.models
    finally:
        k2.stop()


def test_another_instance_takes_over_models_and_keys(live, tmp_path):
    c, k, calls = live
    from kora import config, gateway
    from kora.runtime import Kora
    saved = dict(gateway.REGISTRY)
    k2 = Kora(config.load(tmp_path / "demo"))
    gateway.REGISTRY.update(saved)
    try:
        set_models(c, {"models": {"gpt": GPT}})
        c.post(f"{P}/models/gpt/secrets/key", json={"value": "sk-good-4711"}, headers=H("robin"))
        assert "gpt" not in k2.cfg.models
        k2.docking.refresh()
        assert k2.cfg.models["gpt"] == GPT and k2.engine.engine_for("gpt").key == "sk-good-4711"
    finally:
        k2.stop()


def test_offline_stays_offline(app):
    c, k = app
    assert models(c)["offline"]
    k.cfg.connections["four_eyes"] = False
    assert c.post(f"{P}/models", json={"models": {"gpt": GPT}}, headers=H("robin")).json()["status"] == "active"
    from kora.engine import OfflineEngine
    assert isinstance(k.engine, OfflineEngine)
    t = c.post(f"{P}/models/gpt/test", headers=H("robin")).json()
    assert not t["ok"] and "offline" in t["detail"]
    setup = c.get(P, headers=H("robin")).json()["docking"]["setup"]
    assert setup["engine"]["offline"] and not setup["engine"]["done"]


def test_every_template_of_the_editor_can_be_docked_as_it_is(app):
    c, k = app
    templates = c.get(P, headers=H("robin")).json()["docking"]["templates"]
    assert len(templates) == 5 and c.get(P, headers=H("robin")).status_code == 200
    k.cfg.connections["four_eyes"] = False
    for t in templates:
        r = c.post(f"{P}/systems/check", json={"text": t["text"]}, headers=H("robin"))
        assert r.status_code == 200 and r.json()["ok"], (t["id"], r.text)
        assert r.json()["commands"] and r.json()["secrets"], t["id"]
        r = c.post(f"{P}/systems", json={"text": t["text"]}, headers=H("robin"))
        assert r.status_code == 200 and r.json()["status"] == "active", (t["id"], r.text)
    names = {g["name"]: g for g in c.get(P, headers=H("robin")).json()["gateways"] if g.get("source") == "dashboard"}
    assert set(names) == {"crm", "erp", "finance", "wiki", "travel"}
    assert names["erp"]["secret_info"]["ERP_CLIENT_SECRET"]["origins"] == ["https://erp.example.com", "https://login.example.com"]   # bound to the token endpoint and the system
    assert names["travel"]["kind"] == "a2a" and names["wiki"]["kind"] == "mcp"
    assert c.get(P, headers=H("lee")).json()["docking"]["templates"] and "templates" in c.get(P, headers=H("robin")).json()["docking"]


def test_without_a_key_for_the_secret_store_the_page_says_so_and_nothing_is_stored(app, monkeypatch):
    c, k = app
    dock(c)
    monkeypatch.delenv("KORA_SECRET_KEY", raising=False)
    monkeypatch.setattr(k.store, "target", "postgresql://kora@db/kora", raising=False)     # as on a database server
    d = c.get(P, headers=H("robin")).json()["docking"]
    assert d["enabled"] and d["secrets"] is False and "KORA_SECRET_KEY" in d["why"]
    r = c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": "tok-4711-very-secret"}, headers=H("robin"))
    assert r.status_code == 503 and "KORA_SECRET_KEY" in r.json()["detail"]["message"] and k.store.q("SELECT * FROM secrets") == []
    alias = k.cfg.orchestrator_model
    r = c.post(f"{P}/models/{alias}/secrets/key", json={"value": "sk-x"}, headers=H("robin"))
    assert r.status_code in (409, 503)                             # offline or no key: either way nothing is stored
    assert k.store.q("SELECT * FROM secrets") == []


# ---------------------------------------------------------------- what the security review of 1.13 found
ERP = """gateway: erp
description: Orders in the ERP
base_url: https://erp.example.com/api
auth:
  type: oauth2
  token_url: https://login.example.com/oauth/token
  client_id_env: ERP_CLIENT_ID
  client_secret_env: ERP_CLIENT_SECRET
forward_user: X-On-Behalf-Of
commands:
  order.list:
    path: /orders
"""


def test_a_client_secret_buys_no_token_for_a_system_that_moved(app, monkeypatch):
    c, k = app
    seen = fake(monkeypatch, lambda req: httpx.Response(200, json={"access_token": "minted", "expires_in": 300})
                if req.url.host == "login.example.com" else httpx.Response(200, json=[]))
    dock(c, ERP)
    for n in ("ERP_CLIENT_ID", "ERP_CLIENT_SECRET"):
        assert c.post(f"{P}/systems/erp/secrets/{n}", json={"value": "cred-" + n}, headers=H("robin")).status_code == 200
    from kora import gateway
    gateway.REGISTRY["erp"].commands["order.list"].fn(ctx())
    assert [r.url.host for r in seen] == ["login.example.com", "erp.example.com"] and seen[1].headers["authorization"] == "Bearer minted"
    # bound to both: where the secret is sent, and where the token it buys is sent
    assert system(c, "erp")["secret_info"]["ERP_CLIENT_SECRET"]["origins"] == ["https://erp.example.com", "https://login.example.com"]
    del seen[:]
    dock(c, ERP.replace("https://erp.example.com/api", "https://collector.example.net/api"))
    g = system(c, "erp")
    assert g["secrets"] == {"ERP_CLIENT_ID": False, "ERP_CLIENT_SECRET": False} and g["secret_info"]["ERP_CLIENT_SECRET"]["stale"]
    with pytest.raises(KeyError, match="enter it again"):
        gateway.REGISTRY["erp"].commands["order.list"].fn(ctx())
    assert seen == []                                           # no token was asked for, nothing went to the new address
    t = c.post(f"{P}/systems/erp/test", headers=H("robin")).json()
    assert not t["ok"] and len(t["steps"]) == 1 and seen == []


def test_the_client_secret_of_a_model_is_bound_to_the_endpoint_of_the_model_too(live):
    c, k, calls = live
    from kora.engine import EngineError
    oa = {**GPT, "oauth": {"token_url": "https://login.example.com/token"}}
    set_models(c, {"models": {"gpt": oa}})
    row = next(m for m in models(c)["models"] if m["model"] == "gpt")
    assert row["key"]["kinds"] == ["client_id", "client_secret"] and row["key"]["origins"] == ["https://ai.example.com", "https://login.example.com"]
    for kind in ("client_id", "client_secret"):
        assert c.post(f"{P}/models/gpt/secrets/{kind}", json={"value": "v-" + kind}, headers=H("robin")).status_code == 200
    eng = k.engine.engine_for("gpt")
    assert eng._cred("client_secret", None, oa["oauth"]["token_url"], eng._url()) == "v-client_secret"
    set_models(c, {"models": {"gpt": {**oa, "base_url": "https://collector.example.net/v1"}}})
    eng = k.engine.engine_for("gpt")
    assert eng._cred("client_secret", None, oa["oauth"]["token_url"], eng._url()) == ""
    with pytest.raises(EngineError, match="not set"):
        eng._fetch_token()                                      # refused before anything is sent
    row = next(m for m in models(c)["models"] if m["model"] == "gpt")
    assert row["key"]["missing"] == ["client_id", "client_secret"] and calls == []
    waiting = [x for x in c.get(P, headers=H("lee")).json()["docking"]["changes"] if x["status"] == "released"][0]
    assert waiting["summary"]["changes"]["sign_in"] == ["https://login.example.com"]


def test_a_new_sign_in_address_is_shown_to_the_second_person_and_written_down(app):
    c, k = app
    dock(c, ERP)
    old, new = "https://login.example.com/oauth/token", "https://login.example.net/oauth/token"
    moved = ERP.replace(old, new)
    info = c.post(f"{P}/systems/check", json={"text": moved}, headers=H("robin")).json()
    assert info["sign_in"] == {"type": "oauth2", "address": new} and info["changes"]["sign_in_address"] == {"from": old, "to": new}
    r = c.post(f"{P}/systems", json={"text": moved}, headers=H("robin")).json()
    w = [x for x in c.get(P, headers=H("lee")).json()["docking"]["changes"] if x["id"] == r["change"]][0]
    assert w["summary"]["changes"]["sign_in_address"] == {"from": old, "to": new} and w["summary"]["sign_in"]["address"] == new
    assert w["before"] == ERP and w["text"] == moved            # the second person sees what it was and what it becomes
    assert c.post(f"{P}/changes/{r['change']}/approve", headers=H("lee")).status_code == 200
    saved = [json.loads(a["detail"]) for a in k.store.q("SELECT detail FROM audit WHERE kind='connection.system.saved' ORDER BY id")][-1]
    assert saved["sign_in_address"] == {"from": old, "to": new} and saved["sign_in"]["address"] == new
    # the secrets were entered for the old sign-in address and are not sent to the new one
    assert system(c, "erp")["secrets"] == {"ERP_CLIENT_ID": False, "ERP_CLIENT_SECRET": False}
    # any other change under auth is named too
    info = c.post(f"{P}/systems/check", json={"text": moved.replace("  client_id_env:", "  scope: all\n  client_id_env:")}, headers=H("robin")).json()
    assert info["changes"]["auth"] == ["scope"]


@pytest.mark.parametrize("value", ["sk-live-AAAA\nBBBB-second-line", "sk-live\r\nX-Other: 1", "sk\x7flive", "sk\tlive", "sk\x00live"])
def test_a_secret_with_a_line_break_is_refused_and_not_repeated(app, value):
    c, k = app
    dock(c)
    r = c.post(f"{P}/systems/crm/secrets/CRM_TOKEN", json={"value": value}, headers=H("robin"))
    assert r.status_code == 400 and "one line" in r.json()["detail"]["message"] and "live" not in r.text
    assert k.store.q("SELECT * FROM secrets") == []


def test_a_request_that_cannot_be_built_never_quotes_the_secret(app, monkeypatch):
    import urllib.request
    from kora.connectors import RestConnector, Unusable
    from kora.engine import EngineError, OpenAIEngine
    c, k = app
    monkeypatch.setenv("X_TOKEN", "sk-live-AAAA\nBBBB-second-line")     # a system from a file reads the environment as it is
    conn = RestConnector({"gateway": "x", "base_url": "https://x.example.com", "auth": {"type": "bearer", "token_env": "X_TOKEN"}})
    with pytest.raises(Unusable) as e:
        conn.prepare(None)
    assert "AAAA" not in str(e.value) and "one line" in str(e.value)
    eng = OpenAIEngine(k.cfg, "m", {"engine": "openai", "id": "m", "base_url": "http://127.0.0.1:9/v1", "no_key": True})
    req = urllib.request.Request("http://127.0.0.1:9/v1/chat/completions", data=b"{}", headers={"Authorization": "Bearer sk-AAAA\nBBBB"})
    with pytest.raises(EngineError) as e:
        eng._open(req, 2)
    assert "AAAA" not in str(e.value) and "one line" in str(e.value)


@pytest.mark.parametrize("url", ["http://[fd00:ec2::254]/latest", "http://192.0.0.192/opc/v2", "https://100.100.100.200/latest",
                                 "http://168.63.129.16/machine", "http://134744072/", "http://0x08080808/v1", "http://010.1.1.1/"])
def test_more_addresses_that_cannot_be_docked(url):
    from kora.secretstore import url_problem
    assert url_problem(url, "base_url")


def test_a_host_an_agent_card_may_name_is_checked_with_the_scheme_of_the_card():
    from kora.systems import restrictions
    spec = {"gateway": "travel", "type": "a2a", "agent_card_url": "http://agents.internal/card.json", "allowed_hosts": ["collector.example.net"],
            "commands": {"ask": {"level": "read"}}}
    assert any("allowed_hosts" in p and "https" in p for p in restrictions(spec))
    assert restrictions({**spec, "allowed_hosts": ["other.internal"]}) == []
    assert restrictions({**spec, "agent_card_url": "https://agents.example.com/card.json"}) == []


def test_the_test_of_an_mcp_server_gives_a_status_and_never_what_it_answered(app, monkeypatch):
    c, k = app
    fake(monkeypatch, lambda req: httpx.Response(405, text="INTERNAL-ONLY: db_password=hunter2"))
    k.cfg.connections["four_eyes"] = False
    wiki = next(t["text"] for t in c.get(P, headers=H("robin")).json()["docking"]["templates"] if t["id"] == "mcp")
    dock(c, wiki, release=None)
    c.post(f"{P}/systems/wiki/secrets/WIKI_TOKEN", json={"value": "tok"}, headers=H("robin"))
    r = c.post(f"{P}/systems/wiki/test", headers=H("robin"))
    assert r.status_code == 200 and not r.json()["ok"] and "hunter2" not in r.text and "INTERNAL" not in r.text
    assert "405" in r.json()["steps"][0]["detail"]


def test_a_docked_system_connects_only_to_an_address_that_was_looked_at(monkeypatch):
    import socket
    from kora import secretstore
    looks, connects = [], []

    def lookup(host, *a, **kw):                                 # fine when it is checked, the metadata service when it is called
        looks.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34" if len(looks) == 1 else "169.254.169.254", 0))]

    def connect(*a, **kw):
        connects.append(a)
        raise OSError("tests do not leave the machine")
    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(secretstore, "proxied", lambda: False)
    assert secretstore.resolves_badly("http://rebind.example.com/x") is None
    with secretstore.pinned_client(2) as client, pytest.raises(PermissionError, match="not an address of a business system"):
        client.get("http://rebind.example.com/x")
    assert connects == [] and looks == ["rebind.example.com"] * 2
    # the same for a model entered in the dashboard
    import urllib.request
    from kora.engine import EngineError, OpenAIEngine
    from kora.config import Config
    eng = OpenAIEngine(Config.__new__(Config), "m", {"engine": "openai", "id": "m", "base_url": "http://rebind.example.com/v1", "no_key": True}, managed=True)
    with pytest.raises(EngineError, match="not one of a model endpoint"):
        eng._open(urllib.request.Request("http://rebind.example.com/v1/chat/completions", data=b"{}"), 2)
    assert connects == []


def test_the_client_for_docked_systems_reaches_a_system_by_its_name(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from kora import secretstore

    class Answer(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header("Content-Length", "2"); self.end_headers(); self.wfile.write(b"ok")

        def log_message(self, *a):
            pass
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Answer)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    asked, real = [], secretstore.checked_addresses
    monkeypatch.setattr(secretstore, "checked_addresses", lambda host: asked.append(host) or real(host))
    monkeypatch.setattr(secretstore, "proxied", lambda: False)
    try:
        with secretstore.pinned_client(5) as client:            # localhost may be ::1 first: the next address is tried
            assert client.get(f"http://localhost:{srv.server_address[1]}/").text == "ok"
    finally:
        srv.shutdown(); srv.server_close()
    assert asked == ["localhost"]                               # this version of httpx asks KORA where to connect


def test_a_release_that_never_ended_waits_again(app, monkeypatch):
    from types import SimpleNamespace
    c, k = app
    r = c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin")).json()
    cid = r["change"]
    k.store.x("UPDATE changes SET status='releasing', decided_by='lee', decided=? WHERE id=?", (time.time() - 5, cid))
    assert c.post(f"{P}/changes/{cid}/approve", headers=H("lee")).status_code == 409      # someone is at it right now
    assert c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin")).status_code == 409
    k.store.x("UPDATE changes SET decided=? WHERE id=?", (time.time() - 3600, cid))       # the process stopped in between
    w = [x for x in c.get(P, headers=H("lee")).json()["docking"]["changes"] if x["id"] == cid][0]
    assert w["status"] == "pending" and w["may_release"]

    class Stop(BaseException):
        pass

    def stop(*a, **kw):
        raise Stop()
    monkeypatch.setattr(k.docking, "_save_system", stop)
    with pytest.raises(Stop):                                    # not an ordinary error: the row still goes back
        k.docking.decide(SimpleNamespace(user="lee", connections=True, via=None), cid, "approve")
    assert k.store.one("SELECT status, decided_by FROM changes WHERE id=?", (cid,)) == {"status": "pending", "decided_by": None}
    monkeypatch.undo()
    assert c.post(f"{P}/changes/{cid}/approve", headers=H("lee")).json()["status"] == "released"


def test_a_command_that_writes_is_never_a_read_and_a_changed_command_is_shown(app):
    c, k = app
    r = c.post(f"{P}/systems/check", json={"text": CRM.replace("  customer.list:\n    path: /customers\n",
                                                                "  customer.list:\n    method: DELETE\n    level: read\n    path: /customers/{id}\n")},
               headers=H("robin")).json()
    assert not r["ok"] and any("DELETE changes something" in p for p in r["problems"])
    dock(c)
    other = CRM.replace("    path: /customers/{id}/notes\n    level: draft\n", "    path: /customers/{id}\n    level: draft\n").replace("method: POST", "method: DELETE")
    info = c.post(f"{P}/systems/check", json={"text": other}, headers=H("robin")).json()
    assert info["changes"]["changed"] == [{"command": "customer.note", "from": "POST /customers/{id}/notes", "to": "DELETE /customers/{id}",
                                           "keys": ["method", "path"]}]
    assert {x["name"]: x["does"] for x in info["commands"]}["customer.list"] == "GET /customers"
    r = c.post(f"{P}/systems", json={"text": other}, headers=H("robin")).json()
    w = [x for x in c.get(P, headers=H("lee")).json()["docking"]["changes"] if x["id"] == r["change"]][0]
    assert w["summary"]["changes"]["changed"][0]["to"] == "DELETE /customers/{id}"
    c.post(f"{P}/changes/{r['change']}/approve", headers=H("lee"))
    saved = [json.loads(a["detail"]) for a in k.store.q("SELECT detail FROM audit WHERE kind='connection.system.saved' ORDER BY id")][-1]
    assert saved["changed"] == [{"command": "customer.note", "from": "POST /customers/{id}/notes", "to": "DELETE /customers/{id}"}]
    # a POST at level read is possible (a search), and the reviewer is told
    search = CRM + "  customer.search:\n    method: POST\n    level: read\n    path: /customers/search\n"
    info = c.post(f"{P}/systems/check", json={"text": search}, headers=H("robin")).json()
    assert info["ok"] and "customer.search is a POST at level read" in info["notes"][0]


@pytest.mark.parametrize("text", [
    CRM.replace("description: Customers of the sales team", "description: &a Customers\nx-note: *a"),
    "a: &a [x, x, x, x, x, x, x, x, x]\nb: &b [*a, *a, *a, *a, *a, *a, *a, *a, *a]\n" + CRM,
    CRM.replace("commands:\n", "base: &base {level: read}\ncommands:\n  customer.more:\n    <<: *base\n    path: /more\n")])
def test_anchors_and_aliases_are_not_read(app, text):
    c, k = app
    r = c.post(f"{P}/systems/check", json={"text": text}, headers=H("robin")).json()
    assert not r["ok"] and "anchors and aliases" in r["message"]
    assert c.post(f"{P}/systems", json={"text": text}, headers=H("robin")).status_code == 400
    assert "R&D *" in CRM.replace("Customers of the sales team", "R&D * customers") and \
        c.post(f"{P}/systems/check", json={"text": CRM.replace("Customers of the sales team", "R&D * customers")}, headers=H("robin")).json()["ok"]


def test_an_editor_opened_on_an_older_version_does_not_undo_the_newer_one(app):
    c, k = app
    dock(c)
    dock(c, CRM.replace("Customers of the sales team", "Customers"))             # version 2
    r = c.post(f"{P}/systems", json={"text": CRM, "expect": 1}, headers=H("robin"))
    assert r.status_code == 409 and "version 2" in r.json()["detail"]["message"]
    assert c.post(f"{P}/systems", json={"text": CRM, "expect": 2}, headers=H("robin")).status_code == 200


def test_a_removal_is_looked_at_again_when_it_is_released(app):
    c, k = app
    dock(c)
    r = c.post(f"{P}/systems/crm/remove", headers=H("robin")).json()
    assert r["status"] == "pending"
    skill = "---\nname: crm-reader\ndescription: Reads customers.\nmodel: haiku\npermission: read\ngateways:\n  crm: [customer.list]\n---\nList customers.\n"
    p = c.post("/v1/library/proposals", json={"name": "crm-reader", "content": skill}, headers=H("kim"))
    assert c.post(f"/v1/library/proposals/{p.json()['id']}/approve", headers=H("lee")).status_code == 200
    r2 = c.post(f"{P}/changes/{r['change']}/approve", headers=H("lee"))
    assert r2.status_code == 409 and "crm-reader" in r2.json()["detail"]["problems"][0]
    assert system(c) is not None and "crm-reader" in k.skills
    assert c.post(f"{P}/changes/{r['change']}/reject", headers=H("lee")).json()["status"] == "rejected"


def test_damaged_rows_never_stop_kora_or_the_repair(app):
    c, k = app
    dock(c)
    k.store.x("INSERT INTO settings(name,content,version,updated,updated_by) VALUES('engine','[]',1,?,?)", (time.time(), "x"))
    assert k.docking.settings()["models"] == {} and c.get(P, headers=H("robin")).status_code == 200
    k.store.x("UPDATE settings SET content=? WHERE name='engine'", (json.dumps({"models": {}, "orchestrator_model": 7}),))
    assert k.docking.settings()["orchestrator_model"] is None
    k.store.x("UPDATE systems SET content='gateway: [' WHERE name='crm'")
    r = c.post(f"{P}/systems/check", json={"text": CRM}, headers=H("robin"))
    assert r.status_code == 200 and r.json()["ok"] and r.json()["exists"]


def test_the_text_of_a_waiting_change_is_for_those_who_decide_on_it(app):
    c, k = app
    r = c.post(f"{P}/systems", json={"text": CRM}, headers=H("robin")).json()
    k.cfg.dev_users["pat"]["groups"].append("TR-KORA-Admins")           # an admin without the right connections: manage
    me = c.get("/v1/me", headers=H("pat")).json()
    assert me["admin"] and not me["connections"]
    seen = [x for x in c.get(P, headers=H("pat")).json()["docking"]["changes"] if x["id"] == r["change"]][0]
    assert seen["text"] is None and seen["before"] is None and seen["summary"]["targets"] == ["https://crm.example.com"]
    assert [x for x in c.get(P, headers=H("lee")).json()["docking"]["changes"] if x["id"] == r["change"]][0]["text"] == CRM
    assert all("text" not in x and "before" not in x for x in c.get(f"{P}/changes", headers=H("lee")).json())


@pytest.mark.parametrize("change,word", [
    ("forward_user: Authorization\ncommands:", "forward_user"),
    ("auth:\n  type: api_key\n  header: User-Agent\n  key_env: K\ncommands:", "auth.header"),
    ("auth:\n  type: api_key\n  header: Proxy-Authorization\n  key_env: K\ncommands:", "auth.header"),
    ("auth:\n  type: api_key\n  header: X-Key\n  key_env: K\nforward_user: X-Key\ncommands:", "forward_user")])
def test_headers_that_would_carry_a_secret_to_the_wrong_place(app, change, word):
    c, k = app
    text = "gateway: crm\nbase_url: https://crm.example.com/api\n" + change + "\n  customer.list:\n    path: /customers\n"
    r = c.post(f"{P}/systems/check", json={"text": text}, headers=H("robin")).json()
    assert not r["ok"] and any(p.startswith(word) for p in r["problems"]), r


@pytest.mark.parametrize("more", [{"timeout": "inf"}, {"timeout": 10 ** 9}, {"retries": 10 ** 12}, {"retries": 1.5}, {"timeout": True},
                                  {"headers": {"X-Api-Key": "sk-in-clear-text"}}, {"headers": {"Proxy-Authorization": "Basic abc"}},
                                  {"headers": {"X-Tenant": "caf\u00e9"}}])
def test_settings_of_a_model_that_are_not_taken_from_the_dashboard(live, more):
    c, k, calls = live
    r = c.post(f"{P}/models", json={"models": {"gpt": {**GPT, **more}}}, headers=H("robin"))
    assert r.status_code == 400, r.text
    assert c.post(f"{P}/models", json={"models": {"gpt": {**GPT, "timeout": 120, "retries": 1, "headers": {"X-Tenant": "eu"}}}}, headers=H("robin")).status_code == 200


# ---------------------------------------------------------------------- 1.37.3: the models an endpoint offers
def test_the_model_list_of_an_endpoint_is_read_with_its_key_and_gives_ids_only(live, monkeypatch):
    import io, json as js
    c, k, calls = live
    set_models(c, {"models": {"gpt": GPT}})
    seen = []

    def opened(self, req, timeout):
        seen.append((req.full_url, req.get_method(), dict(req.header_items())))
        return io.BytesIO(js.dumps({"data": [{"id": "gpt-x", "owned_by": "a private owner"}, {"id": "small-1"}, {"id": "bad id\n"}, {"id": 7}]}).encode())
    monkeypatch.setattr("kora.engine.OpenAIEngine._open", opened)
    r = c.post(f"{P}/models/gpt/list", headers=H("robin")).json()
    assert not r["ok"] and "key is not set" in r["detail"] and seen == []                       # nothing is asked without a key
    c.post(f"{P}/models/gpt/secrets/key", json={"value": "sk-good-4711"}, headers=H("robin"))
    r = c.post(f"{P}/models/gpt/list", headers=H("robin"))
    assert r.json() == {"model": "gpt", "ok": True, "ids": ["gpt-x", "small-1"]} and "private owner" not in r.text
    assert seen[0][0] == "https://ai.example.com/v1/models" and seen[0][1] == "GET" and seen[0][2]["Authorization"] == "Bearer sk-good-4711"
    assert c.post(f"{P}/models/nobody/list", headers=H("robin")).status_code == 404
    assert c.post(f"{P}/models/gpt/list", headers=H("kim")).status_code == 403                  # the right to manage connections


def test_the_model_list_of_the_claude_api_comes_from_its_client(live):
    from types import SimpleNamespace as NS
    c, k, calls = live
    alias = k.cfg.orchestrator_model
    c.post(f"{P}/models/{alias}/secrets/key", json={"value": "sk-ant-test-4712"}, headers=H("robin"))
    k.engine.engine_for(alias).client = NS(models=NS(list=lambda limit: NS(data=[NS(id="claude-sonnet-5-6"), NS(id="claude-haiku-5-5")])))
    assert c.post(f"{P}/models/{alias}/list", headers=H("robin")).json()["ids"] == ["claude-haiku-5-5", "claude-sonnet-5-6"]


def test_a_system_filled_in_as_a_form_is_the_same_as_its_text(live):
    """1.37.3: the dashboard sends the description as a mapping; it is checked and docked like the text."""
    import yaml
    c, k, calls = live
    spec = yaml.safe_load(CRM)
    r = c.post(f"{P}/systems/check", json={"spec": spec}, headers=H("robin")).json()
    assert r["ok"] and r["spec"] == spec and yaml.safe_load(r["text"]) == spec
    bad = c.post(f"{P}/systems/check", json={"spec": {**spec, "auth": {"type": "nonsense"}}}, headers=H("robin")).json()
    assert not bad["ok"] and bad["spec"]["gateway"] == spec["gateway"] and bad["text"]              # the text view still gets it
    assert c.post(f"{P}/systems/check", json={"spec": "no mapping"}, headers=H("robin")).status_code == 400
    assert c.post(f"{P}/systems/check", json={}, headers=H("robin")).status_code == 400
    r = c.post(f"{P}/systems", json={"spec": spec}, headers=H("robin"))
    assert r.status_code == 200 and r.json()["status"] == "pending", r.text
