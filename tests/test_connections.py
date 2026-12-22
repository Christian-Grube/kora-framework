"""The connections view: what comes in, which systems KORA reaches, how they did, and who may do what."""
import json

import pytest

from kora import gateway
from kora.access import Identity
from test_kora import app, ask  # noqa: F401  (fixture)
from test_gateway_service import split  # noqa: F401  (fixture)

R, A = {"X-KORA-User": "robin"}, {"X-KORA-User": "alex"}


def running_job(k, skill, user="robin", roles=("finance", "manager", "kora-admin")):
    return k.store.add_job(conversation=None, turn=None, skill=skill, task="x", source="prompt",
                           ident=Identity(user, roles=list(roles)), model="sonnet",
                           profile=k.skills[skill].permission, status="running")


def test_connections_are_for_admins_only(app):
    c, _ = app
    assert c.get("/v1/admin/connections", headers=A).status_code == 403
    assert c.get("/v1/admin/connections", headers=R).status_code == 200
    assert c.get("/connections").status_code == 200          # the page itself holds no data


def test_connections_count_calls_drafts_refusals_and_errors(app, monkeypatch):
    c, k = app
    ask(c, "robin", "Show me the stock and the sales figures for August 1996")
    gateway.invoke(k.store, k.skills, running_job(k, "quote-writer"), "shop.quote.draft", {"customer": "Bayside High"})
    with pytest.raises(gateway.GatewayError):
        gateway.invoke(k.store, k.skills, running_job(k, "stock-keeper", "alex", ("staff",)), "shop.sales.by_month", {})

    def broken(ctx, **a):
        raise ConnectionError("timed out calling https://books.example.com/api?token=s3cr3t")
    monkeypatch.setattr(gateway.REGISTRY["books"].commands["margin"], "fn", broken)
    with pytest.raises(ConnectionError):
        gateway.invoke(k.store, k.skills, running_job(k, "margin-check"), "books.margin", {})

    d = c.get("/v1/admin/connections", headers=R).json()
    g = {x["name"]: x for x in d["gateways"]}
    assert {"warehouse", "shop", "books", "mailbox", "purchasing"} <= set(g)
    assert g["shop"]["drafts"] == 1 and g["shop"]["pending"] == 1 and g["shop"]["denied"] == 1
    assert g["warehouse"]["calls"] >= 1 and g["warehouse"]["health"] == "ok"
    assert g["books"]["errors"] == 1 and g["books"]["health"] == "error"
    assert "s3cr3t" not in json.dumps(d)                     # URL queries never reach the view
    assert g["books"]["last_error"]["text"].startswith("ConnectionError")
    assert sum(g["warehouse"]["hours"]) == g["warehouse"]["calls"]
    assert d["today"]["pending"] == 1 and d["today"]["errors"] == 1
    assert d["inbound"][0]["kind"] == "people" and d["inbound"][0]["requests"] >= 1
    assert d["instances"]["live"] and d["backend"] == "local"
    # rights: quote-writer may draft in shop; every command names the skills that list it
    qd = next(x for x in g["shop"]["commands"] if x["name"] == "shop.quote.draft")
    assert qd["level"] == "draft" and {"skill": "quote-writer", "allowed": True} in qd["skills"]
    # the audit keeps the failure too
    assert k.store.q("SELECT count(*) n FROM audit WHERE kind='gateway.error'")[0]["n"] == 1


def test_profile_blocks_show_in_the_matrix(app):
    c, k = app
    k.skills["sales-report"].gateway_commands.append("shop.quote.draft")      # a read skill naming a draft command
    d = c.get("/v1/admin/connections", headers=R).json()
    shop = next(x for x in d["gateways"] if x["name"] == "shop")
    qd = next(x for x in shop["commands"] if x["name"] == "shop.quote.draft")
    assert {"skill": "sales-report", "allowed": False} in qd["skills"]


def test_yaml_gateway_shows_host_and_credential_names_never_values(app, monkeypatch, tmp_path):
    c, k = app
    spec = tmp_path / "erp.yaml"
    spec.write_text("gateway: erp\nbase_url: https://erp.example.com/sap/opu/odata?sap-client=100&token=abc\n"
                    "auth: { type: oauth2, token_url: https://login.example.com/t, client_id_env: ERP_ID, client_secret_env: ERP_SECRET }\n"
                    "commands:\n  orders.open: { level: read, method: GET, path: /orders }\n")
    try:
        from kora.connectors import load_connector
        monkeypatch.setenv("ERP_ID", "client-id-value")
        monkeypatch.delenv("ERP_SECRET", raising=False)
        load_connector(spec)
        d = c.get("/v1/admin/connections", headers=R).json()
    finally:
        gateway.REGISTRY.pop("erp", None)
    erp = next(x for x in d["gateways"] if x["name"] == "erp")
    assert erp["kind"] == "rest" and erp["target"] == "https://erp.example.com"
    assert erp["secrets"] == {"ERP_ID": True, "ERP_SECRET": False} and erp["health"] == "config"
    d["docking"]["templates"] = []                 # fixed examples for the editor, one of them an OData service
    text = json.dumps(d)
    assert "client-id-value" not in text and "token=abc" not in text and "odata" not in text


def test_secret_names_cover_nested_env_and_stdio_env():
    assert gateway._secret_names({"url_env": "U", "auth": {"token_env": "T"}, "env": ["A", "B"], "x": [{"key_env": "K"}]}) == {"U", "T", "A", "B", "K"}
    assert gateway._host("https://h.example.com:8443/p?q=1") == "https://h.example.com:8443"
    assert gateway._host(None) is None


def test_remote_mode_reads_gateways_from_the_service(split):
    c, k, gw_client, _ = split
    assert gw_client.get("/v1/gateways").status_code == 422                  # no ticket
    assert gw_client.get("/v1/gateways", headers={"X-KORA-Ticket": "forged"}).status_code in (401, 403)
    d = c.get("/v1/admin/connections", headers=R).json()
    assert d["backend"] == "remote" and d["backend_error"] is None
    assert {x["name"] for x in d["gateways"]} >= {"warehouse", "shop"}
    assert all(x["kind"] == "python" for x in d["gateways"])


def test_skill_library_shows_rights_roles_schedule_and_use(app):
    c, k = app
    ask(c, "alex", "stock please")
    d = c.get("/v1/admin/connections", headers=R).json()
    s = {x["name"]: x for x in d["skills"]}
    assert set(s) == set(k.skills)
    q = s["quote-writer"]
    assert q["permission"] == "draft" and "sales" in q["roles"]
    assert {"command": "shop.quote.draft", "level": "draft", "allowed": True} in q["rights"]
    assert s["customer-mail"]["schedule"] == ["*/10 * * * *"] and s["customer-mail"]["precheck"] == "mailbox.inbox.count"
    assert "TR-Staff" in s["stock-keeper"]["groups"]
    assert s["stock-keeper"]["jobs"] >= 1
