"""1.30: systems that see only KORA's technical user. Every command a role with a data scope reaches must filter
by that scope, and scope tests show it does, against the real systems."""
import json, shutil, sys
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from kora import scopecheck
from kora.gateway import Gateway

ROOT = Path(__file__).resolve().parent.parent
ERP = """gateway: erp
description: Orders
base_url: https://erp.example.com/api
auth: {type: %s}
commands:
  orders.open:
    level: read
    description: Open orders
    path: /orders
    query: {%s}
"""
ORDERS_SKILL = """---
name: open-orders
description: Open orders of the region.
model: haiku
permission: read
gateways:
  erp: [orders.open]
---
List the open orders.
"""


@pytest.fixture()
def project(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    return home


def start(home):
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    return TestClient(create_app(k, start=True)), k


def erp(home, auth="none", query='status: open'):
    (home / "gateways" / "erp.yaml").write_text(ERP % (auth, query))
    d = home / "skills" / "open-orders"
    d.mkdir()
    (d / "SKILL.md").write_text(ORDERS_SKILL)
    roles = home / "roles.yaml"
    roles.write_text(roles.read_text().replace("    skills: [sales-report]\n    scope: { region: from-directory }",
                                               "    skills: [sales-report, open-orders]\n    scope: { region: from-directory }"))


# ------------------------------------------------------------------ who the system sees, what it filters by
@pytest.mark.parametrize("auth, who", [
    ({"type": "oauth2"}, "technical"), ({"type": "basic"}, "technical"), ({}, "technical"),
    ({"type": "on_behalf_of"}, "person"), ({"type": "btp_destination"}, "person"),
    ({"type": "btp_destination", "principal_propagation": False}, "technical"),
])
def test_who_a_yaml_system_sees(auth, who):
    g = type("G", (), {"spec": {"auth": auth}})()
    assert scopecheck.identity(g) == who


def test_python_gateways_say_it_themselves():
    from kora import gateway
    g = Gateway("tmp-scope-a", "x")
    p = Gateway("tmp-scope-b", "x", scope=["region", "plant"], identity="person")
    try:
        assert scopecheck.identity(g) == "technical" and scopecheck.filters(g, "any") is None
        assert scopecheck.identity(p) == "person" and scopecheck.filters(p, "any") == {"region", "plant"}
        with pytest.raises(ValueError):
            Gateway("tmp-scope-c", identity="robot")
    finally:
        for n in ("tmp-scope-a", "tmp-scope-b", "tmp-scope-c"):
            gateway.REGISTRY.pop(n, None)


def test_scope_keys_are_read_from_the_command():
    g = type("G", (), {"spec": {"commands": {"a": {"path": "/x/{scope.plant}", "query": {"r": "{scope.region}"}},
                                             "b": {"path": "/y"}},
                                "tools": {}}})()
    assert scopecheck.filters(g, "a") == {"plant", "region"} and scopecheck.filters(g, "b") == set()
    m = type("G", (), {"spec": {"tools": {"search": {"level": "read", "fixed": {"space": "{scope.space}"}}}}})()
    assert scopecheck.filters(m, "search") == {"space"}


# ------------------------------------------------------------------ requirements
def test_the_demo_meets_them(project):
    c, k = start(project)
    try:
        assert k.scope_warnings == []
    finally:
        k.stop()


def test_a_yaml_command_without_the_scope_is_named(project):
    erp(project)
    c, k = start(project)
    try:
        assert len(k.scope_warnings) == 1
        w = k.scope_warnings[0]
        assert "erp.orders.open" in w and "scope.region" in w and "finance-west" in w and "open-orders" in w
    finally:
        k.stop()


def test_a_yaml_command_with_the_scope_is_fine(project):
    erp(project, query='status: open, region: "{scope.region}"')
    c, k = start(project)
    try:
        assert k.scope_warnings == []
    finally:
        k.stop()


def test_a_system_that_sees_the_person_needs_no_filter(project):
    erp(project, auth="on_behalf_of, grant: jwt-bearer, token_url: https://login.example.com/t, client_id_env: X, client_secret_env: Y")
    c, k = start(project)
    try:
        assert k.scope_warnings == []
    finally:
        k.stop()


def test_a_python_gateway_without_declaration_is_named(project):
    g = project / "gateways" / "totally_rad.py"
    g.write_text(g.read_text().replace('shop = Gateway("shop", "Orders and quotes", scope=["region"])', 'shop = Gateway("shop", "Orders and quotes")'))
    c, k = start(project)
    try:
        assert len(k.scope_warnings) == 1 and "does not say which scope keys" in k.scope_warnings[0]
        conn = c.get("/v1/admin/connections", headers={"X-KORA-User": "robin"}).json()
        shop = next(x for x in conn["gateways"] if x["name"] == "shop")
        assert shop["identity"] == "technical" and shop["scope_missing"]
        assert next(x for x in shop["commands"] if x["name"] == "shop.sales.by_month")["scope"] is None
    finally:
        k.stop()


def test_strict_refuses_to_start(project):
    erp(project)
    y = project / "kora.yaml"
    y.write_text(y.read_text() + "\nscope_check: strict\n")
    with pytest.raises(RuntimeError, match="scope_check: strict"):
        start(project)


def test_scope_check_setting():
    from kora import schema
    with pytest.raises(ValueError, match="scope_check"):
        schema.kora_yaml({"company": "x", "scope_check": "loud"})


def test_the_connections_view_shows_it(project):
    c, k = start(project)
    try:
        conn = c.get("/v1/admin/connections", headers={"X-KORA-User": "robin"}).json()
        shop = next(x for x in conn["gateways"] if x["name"] == "shop")
        cmd = next(x for x in shop["commands"] if x["name"] == "shop.sales.by_month")
        assert shop["identity"] == "technical" and cmd["scope"] == ["region"] and cmd["scope_tests"] == 1
        assert shop["scope_missing"] == []
    finally:
        k.stop()


# ------------------------------------------------------------------ scope tests
def test_the_demo_scope_test_passes(project):
    c, k = start(project)
    try:
        r = scopecheck.run_tests(k)
        assert r["ok"] and r["tests"][0]["ok"] and r["untested"] == []
    finally:
        k.stop()


LEAKY = '''
from kora.gateway import Gateway
leaky = Gateway("leaky", "Says it filters, does not", scope=["region"])

@leaky.command("figures", "read", "Figures of the region.")
def figures(ctx):
    return [{"region": "west", "revenue": 10}, {"region": "east", "revenue": 99}]

@leaky.command("note.draft", "draft", "A draft.")
def note_draft(ctx):
    return {"summary": "x", "payload": {}}
'''


def test_a_gateway_that_ignores_the_scope_fails_its_test(project):
    (project / "gateways" / "leaky.py").write_text(LEAKY)
    (project / "scope_tests.yaml").write_text("""
- name: west only
  command: leaky.figures
  as: {roles: [finance-west], scope: {region: west}}
  never: ['"region": "east"']
- name: drafts are not tested
  command: leaky.note.draft
  as: {roles: [finance-west], scope: {region: west}}
  never: [x]
""")
    c, k = start(project)
    try:
        r = scopecheck.run_tests(k)
        assert not r["ok"]
        assert not r["tests"][0]["ok"] and '"region": "east"' in r["tests"][0]["found"]
        assert "read commands only" in r["tests"][1]["found"]
        assert "shop.sales.by_month" in r["untested"]          # its test went with the old file
    finally:
        k.stop()


def test_eval_scope_ends_with_an_error_on_a_leak(project, monkeypatch, capsys):
    (project / "gateways" / "leaky.py").write_text(LEAKY)
    (project / "scope_tests.yaml").write_text("""
- command: leaky.figures
  as: {roles: [finance-west], scope: {region: west}}
  never: ['"region": "east"']
""")
    from kora import cli
    monkeypatch.setattr(sys, "argv", ["kora", "eval", "scope"])
    with pytest.raises(SystemExit) as e:
        cli.main()
    assert e.value.code == 1 and "FAIL" in capsys.readouterr().out


@pytest.mark.parametrize("text, message", [
    ("- {command: shop.sales.by_month, never: [x]}", "as needs roles and a scope"),
    ("- {command: shop.sales.by_month, as: {roles: [a], scope: {region: west}}}", "never must list"),
    ("- {command: shop, as: {roles: [a], scope: {region: west}}, never: [x]}", "gateway command"),
    ("- {command: shop.sales.by_month, as: {roles: [a], scope: {region: west}}, never: [x], extra: 1}", "a test has"),
    ("{not: a list}", "must be a list"),
])
def test_wrong_scope_tests_are_refused(project, text, message):
    (project / "scope_tests.yaml").write_text(text)
    with pytest.raises(RuntimeError, match=message):
        start(project)


def test_kora_check_names_it(project, monkeypatch, capsys):
    erp(project)
    from kora import cli
    monkeypatch.setattr(sys, "argv", ["kora", "check"])
    try:
        cli.main()
    except SystemExit:
        pass
    assert "WARN data scope: erp.orders.open" in capsys.readouterr().out
