"""Views (1.36): lists, records and forms that KORA shows the person. No model reads what a view shows, a click
needs no model, and what is required is checked in one place."""
import json, shutil
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from kora import views
from kora.gateway import Gateway

ROOT = Path(__file__).resolve().parent.parent
SALES = {"X-KORA-User": "sam"}


@pytest.fixture()
def app(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    monkeypatch.setenv("KORA_HOME", str(home))
    monkeypatch.setenv("KORA_ENGINE", "offline")
    monkeypatch.setenv("KORA_OFFLINE_DELAY", "0")
    from kora import config, gateway
    gateway.REGISTRY.clear()
    from kora.runtime import Kora
    from kora.server import create_app
    k = Kora(config.load(home))
    yield TestClient(create_app(k, start=True)), k
    k.stop()


def user_with(c, skill):
    """A demo user whose roles include the skill."""
    for u in c.get("/api/dev-users").json():
        name = u["user"] if isinstance(u, dict) else u
        r = c.get("/v1/skills", headers={"X-KORA-User": name})
        if r.status_code == 200 and skill in [s["name"] for s in r.json()]:
            return {"X-KORA-User": name}
    raise AssertionError(f"no demo user may use {skill}")


def without(c, skill):
    for u in c.get("/api/dev-users").json():
        name = u["user"] if isinstance(u, dict) else u
        r = c.get("/v1/skills", headers={"X-KORA-User": name})
        if r.status_code == 200 and skill not in [s["name"] for s in r.json()]:
            return {"X-KORA-User": name}
    raise AssertionError("every demo user may use " + skill)


LIST = {"skill": "order-desk", "command": "shop.orders.list"}


# ------------------------------------------------------------------ the declaration
def test_a_broken_view_does_not_load():
    g = Gateway("t_views_decl")
    with pytest.raises(ValueError, match="names its columns"):
        g.command("a", "read", view={"kind": "list"})
    with pytest.raises(ValueError, match="draft command"):
        g.command("b", "read", view={"kind": "form"})
    with pytest.raises(ValueError, match="read command"):
        g.command("c", "draft", view={"kind": "list", "columns": {"x": "X"}})
    with pytest.raises(ValueError, match="passed by KORA"):
        g.command("d", "read", params={"limit": {"type": "integer"}}, view={"kind": "list", "columns": {"x": "X"}})
    with pytest.raises(ValueError, match="not one of the columns"):
        g.command("e", "read", view={"kind": "list", "columns": {"x": "X"}, "key": "y"})


def test_values_are_checked_in_one_place():
    spec = {"params": {"n": {"type": "integer", "required": True, "minimum": 1, "maximum": 5},
                       "who": {"type": "string", "required": True, "enum": ["a", "b"]},
                       "day": {"type": "string", "format": "date"}, "note": {"type": "string", "maxLength": 3}}}
    clean, bad = views.check_values(spec, {"n": "3", "who": "a", "day": "1996-02-29", "note": "ok", "extra": 1})
    assert clean == {"n": 3, "who": "a", "day": "1996-02-29", "note": "ok"} and not bad
    _, bad = views.check_values(spec, {"n": 9, "who": "z", "day": "31.12.1996", "note": "long"})
    assert set(bad) == {"n", "who", "day", "note"}
    _, bad = views.check_values(spec, {"n": True, "who": "  "})
    assert set(bad) == {"n", "who"}
    _, bad = views.check_values(spec, {"n": 2.5, "who": "a"})
    assert "whole number" in bad["n"]


def test_a_query_names_only_what_the_columns_allow():
    view = views.declared({"kind": "list", "columns": {"a": {"filter": True, "sort": True, "type": "integer"},
                                                       "b": {"label": "B"}}}, {}, "read")
    q = views.check_query(view, {"filters": [["a", "min", "5"]], "sort": "-a", "limit": 9999})
    assert q == {"filters": [["a", "min", 5]], "sort": "-a", "offset": 0, "limit": views.MAX_PAGE}
    for bad in ({"filters": [["b", "eq", "x"]]}, {"filters": [["a", "contains", 1]]}, {"filters": [["a", "eq", "x"]]},
                {"sort": "b"}, {"filters": [["nope", "eq", 1]]}, {"offset": -1}, {"filters": "a=1"}):
        with pytest.raises(views.ViewError):
            views.check_query(view, bad)


def test_small_lists_are_filtered_in_kora():
    view = views.declared({"kind": "list", "columns": {"n": {"type": "integer", "filter": True, "sort": True},
                                                       "s": {"filter": True}}}, {}, "read")
    rows = [{"n": i, "s": "Ab" if i % 2 else "cd"} for i in range(10)]
    out = views.here(view, rows, views.check_query(view, {"filters": [["n", "min", 3], ["s", "contains", "a"]], "sort": "-n", "limit": 2}))
    assert out == {"rows": [{"n": 9, "s": "Ab"}, {"n": 7, "s": "Ab"}], "total": 4}


# ------------------------------------------------------------------ a click: no model
def test_a_list_page_is_read_for_the_person_without_a_model(app, monkeypatch):
    c, k = app
    me = user_with(c, "order-desk")
    monkeypatch.setattr(k.engine, "work", lambda *a, **kw: pytest.fail("a click must not start a worker"))
    monkeypatch.setattr(k.engine, "plan", lambda *a, **kw: pytest.fail("a click must not be planned"))
    r = c.post("/v1/views/open", json={**LIST, "filters": [["customer", "eq", "Pixel Arcade"], ["qty", "min", 10]],
                                       "sort": "-total", "limit": 5}, headers=me)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["kind"] == "list" and d["key"] == "id" and d["detail"] == "shop.orders.get"
    assert len(d["rows"]) == 5 and d["total"] > 5
    assert all(x["customer"] == "Pixel Arcade" and x["qty"] >= 10 for x in d["rows"])
    assert [x["total"] for x in d["rows"]] == sorted((x["total"] for x in d["rows"]), reverse=True)
    second = c.post("/v1/views/open", json={**LIST, "filters": d["filters"], "sort": "-total", "limit": 5, "offset": 5}, headers=me).json()
    assert not {x["id"] for x in second["rows"]} & {x["id"] for x in d["rows"]}
    kinds = [a["kind"] for a in k.store.q("SELECT kind FROM audit ORDER BY id")]
    assert kinds.count("gateway.call") == 2                     # every page is in the audit log
    jobs = k.store.q("SELECT source, status, model, tokens_in FROM jobs")
    assert {j["source"] for j in jobs} == {"view"} and all(j["status"] == "done" and not j["tokens_in"] for j in jobs)


def test_a_record_opens_by_click_and_respects_the_data_scope(app):
    c, k = app
    me = user_with(c, "order-desk")
    first = c.post("/v1/views/open", json={**LIST, "limit": 1}, headers=me).json()["rows"][0]
    r = c.post("/v1/views/open", json={"skill": "order-desk", "command": "shop.orders.get", "args": {"id": first["id"]}}, headers=me)
    assert r.status_code == 200, r.text
    assert r.json()["record"]["id"] == first["id"] and r.json()["record"]["product"]
    assert c.post("/v1/views/open", json={"skill": "order-desk", "command": "shop.orders.get", "args": {}}, headers=me).status_code == 422
    assert c.post("/v1/views/open", json={"skill": "order-desk", "command": "shop.orders.get", "args": {"id": 10**9}}, headers=me).status_code == 404


def test_only_who_may_use_the_skill_opens_its_views(app):
    c, k = app
    out = without(c, "order-desk")
    assert c.post("/v1/views/open", json=LIST, headers=out).status_code == 403
    me = user_with(c, "order-desk")
    # a command of another skill, a command without a view, an unknown one
    assert c.post("/v1/views/open", json={"skill": "order-desk", "command": "shop.sale.draft"}, headers=me).status_code == 403
    assert c.post("/v1/views/open", json={"skill": "order-desk", "command": "shop.nope"}, headers=me).status_code in (403, 404)
    seller = user_with(c, "stock-keeper")
    assert c.post("/v1/views/open", json={"skill": "stock-keeper", "command": "warehouse.stock.list"}, headers=seller).status_code == 404
    assert c.post("/v1/views/open", json={**LIST, "filters": [["id", "eq", 1]]}, headers=me).status_code == 422
    assert c.post("/v1/views/open", json={**LIST, "sort": "region"}, headers=me).status_code == 422


def test_a_person_sees_the_views_of_their_skills_and_a_row_opens_only_where_the_skill_allows(app):
    c, k = app
    mine = c.get("/v1/views", headers=user_with(c, "order-desk")).json()
    assert {"skill": "order-desk", "command": "shop.orders.list", "kind": "list", "title": "Orders"} in mine
    assert {"skill": "order-entry", "command": "shop.sale.draft", "kind": "form", "title": "New sale"} in mine
    assert not [v for v in mine if v["kind"] == "record"]                  # a record needs to know which one
    assert c.get("/v1/views", headers=without(c, "order-desk")).json() == []
    d = c.post("/v1/views/describe", json=LIST, headers=user_with(c, "order-desk")).json()
    assert d["detail"] == "shop.orders.get" and d["detail_param"] == "id"
    k.skills["order-desk"].gateway_commands.remove("shop.orders.get")
    assert "detail" not in c.post("/v1/views/describe", json=LIST, headers=user_with(c, "order-desk")).json()


def test_no_model_reads_what_a_click_shows_not_even_the_guards_classifier(app, monkeypatch):
    c, k = app
    from kora import guard
    me = user_with(c, "order-desk")
    monkeypatch.setattr(guard.GUARD, "classify", lambda text: pytest.fail("the classifier read a row of a view"))
    monkeypatch.setattr(guard.GUARD, "classifier_when", "always")
    monkeypatch.setattr(guard.GUARD, "mode", "block")
    assert len(c.post("/v1/views/open", json={**LIST, "limit": 5}, headers=me).json()["rows"]) == 5
    r = c.post("/v1/views/submit", json={"skill": "order-entry", "command": "shop.sale.draft", "values": {
        "customer": "Bayside High", "sku": "YOYO-GL", "quantity": 3, "day": "1996-12-21",
        "note": "a note that is long enough for a classifier to be asked about it"}}, headers=me)
    assert r.status_code == 200 and r.json()["approval"]


# ------------------------------------------------------------------ a form
FORM = {"skill": "order-entry", "command": "shop.sale.draft"}
GOOD = {"customer": "Bayside High", "sku": "YOYO-GL", "quantity": 20, "day": "1996-12-20", "note": "gym bag size"}


def test_a_form_is_described_from_the_parameters(app):
    c, k = app
    d = c.post("/v1/views/describe", json=FORM, headers=user_with(c, "order-entry")).json()
    by = {f["name"]: f for f in d["fields"]}
    assert d["kind"] == "form" and by["customer"]["required"] and "Bayside High" in by["customer"]["enum"]
    assert by["quantity"]["minimum"] == 1 and by["day"]["type"] == "date" and not by["note"]["required"]


def test_a_sent_form_is_checked_and_becomes_a_draft_without_a_model(app, monkeypatch):
    c, k = app
    me = user_with(c, "order-entry")
    monkeypatch.setattr(k.engine, "work", lambda *a, **kw: pytest.fail("a sent form must not reach a model"))
    r = c.post("/v1/views/submit", json={**FORM, "values": {**GOOD, "quantity": 0, "day": "soon", "customer": ""}}, headers=me)
    assert r.status_code == 422 and set(r.json()["detail"]["problems"]) == {"customer", "quantity", "day"}
    assert not k.store.q("SELECT id FROM approvals")
    r = c.post("/v1/views/submit", json={**FORM, "values": GOOD}, headers=me)
    assert r.status_code == 200, r.text
    a = k.store.approval(r.json()["approval"])
    assert a["status"] == "pending" and a["user"] == me["X-KORA-User"] and "20 x" in a["summary"]
    payload = a["payload"] if isinstance(a["payload"], dict) else json.loads(a["payload"])
    assert payload["qty"] == 20 and payload["day"] == "1996-12-20"
    again = c.post("/v1/views/submit", json={**FORM, "values": GOOD}, headers=me).json()
    assert again["approval"] == r.json()["approval"]            # the same order waits once


# ------------------------------------------------------------------ a worker asks for a view
def test_a_worker_gets_a_note_and_the_person_gets_the_view(app, monkeypatch):
    c, k = app
    me = user_with(c, "order-desk")
    told = {}
    monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [{"skill": "order-desk", "task": q}]})

    def work(system, task, tools, call, model, **kw):
        assert "you do not get the rows" in next(t for t in tools if t["name"] == "shop__orders__list")["description"]
        told["list"] = call("shop__orders__list", {"filters": [["customer", "eq", "Pixel Arcade"]], "sort": "-day"})
        told["get"] = call("shop__orders__get", {})
        from kora.engine import Result
        return Result("The orders of Pixel Arcade are shown.")
    monkeypatch.setattr(k.engine, "work", work)
    d = c.post("/api/ask", json={"text": "Show me the orders of Pixel Arcade", "wait": 20}, headers=me).json()
    assert d["status"] == "answered", d
    assert told["list"]["shown_to_person"] == "list" and "rows" not in told["list"]
    assert told["get"]["shown_to_person"] is None and "id" in told["get"]["problems"]
    assert d["views"] == [{"kind": "list", "skill": "order-desk", "command": "shop.orders.list", "args": {},
                           "filters": [["customer", "eq", "Pixel Arcade"]], "sort": "-day"}]
    assert "Pixel" not in json.dumps(k.store.q("SELECT detail FROM audit WHERE kind='view.shown'"))
    v1 = c.get(f"/v1/answers/{d['turn']}", headers=me).json()
    assert v1["views"] == d["views"]


def test_an_incomplete_draft_becomes_a_form_and_a_complete_one_a_draft(app, monkeypatch):
    c, k = app
    me = user_with(c, "order-entry")
    told = {}
    monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [{"skill": "order-entry", "task": q}]})

    def work(system, task, tools, call, model, **kw):
        tool = next(t for t in tools if t["name"] == "shop__sale__draft")
        assert tool["input_schema"]["required"] == []           # the person fills in what the model does not know
        told["out"] = call("shop__sale__draft", told["args"])
        from kora.engine import Result
        return Result("ok")
    monkeypatch.setattr(k.engine, "work", work)
    told["args"] = {"customer": "Bayside High", "quantity": 20}
    d = c.post("/api/ask", json={"text": "Book a new sale for Bayside High, 20 pieces", "wait": 20}, headers=me).json()
    assert told["out"]["shown_to_person"] == "form" and told["out"]["missing_or_wrong"] == ["day", "sku"]
    assert d["views"][0]["kind"] == "form" and d["views"][0]["values"] == {"customer": "Bayside High", "quantity": 20}
    assert not k.store.q("SELECT id FROM approvals")
    told["args"] = GOOD
    d = c.post("/api/ask", json={"text": "Book a new sale for Bayside High, 20 yo-yos on 1996-12-20", "wait": 20}, headers=me).json()
    assert told["out"]["status"].startswith("waiting for human approval") and d["views"] == []
    assert len(k.store.q("SELECT id FROM approvals")) == 1


def test_privacy_mode_keeps_view_values_out_of_the_database(app, monkeypatch):
    c, k = app
    if not k.store.private:
        pytest.skip("content mode")
    me = user_with(c, "order-entry")
    monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [{"skill": "order-entry", "task": q}]})

    def work(system, task, tools, call, model, **kw):
        call("shop__sale__draft", {"customer": "Bayside High", "note": "zebra-stripes"})
        from kora.engine import Result
        return Result("ok")
    monkeypatch.setattr(k.engine, "work", work)
    d = c.post("/api/ask", json={"text": "new sale", "wait": 20}, headers=me).json()
    assert d["views"][0]["values"]["note"] == "zebra-stripes"
    assert k.store.one("SELECT blocks FROM turns WHERE id=?", (d["turn"],))["blocks"] is None
    assert "zebra" not in json.dumps(k.store.q("SELECT * FROM audit")) + json.dumps(k.store.q("SELECT * FROM jobs"), default=str)


# ------------------------------------------------------------------ a sentence becomes a query
def test_a_sentence_becomes_a_checked_query(app):
    c, k = app
    me = user_with(c, "order-desk")
    r = c.post("/v1/views/query", json={**LIST, "text": "customer pixel arcade and qty over 10, sort by total descending"}, headers=me)
    assert r.status_code == 200, r.text
    assert r.json() == {"filters": [["customer", "eq", "Pixel Arcade"], ["qty", "min", 10]], "sort": "-total"}
    kept = c.post("/v1/views/query", json={**LIST, "text": "sort by day", "filters": r.json()["filters"]}, headers=me).json()
    assert kept["filters"] == r.json()["filters"] and kept["sort"] == "day"
    assert c.post("/v1/views/query", json={**LIST, "text": "reset"}, headers=me).json() == {"filters": [], "sort": None}
    assert c.post("/v1/views/query", json={**LIST, "text": "make me a sandwich"}, headers=me).json()["unclear"]


def test_a_model_answer_is_checked_against_the_columns(app, monkeypatch):
    c, k = app
    me = user_with(c, "order-desk")
    from kora.engine import Result
    seen = {}

    def complete(system, messages, model, max_tokens=2000):
        seen["system"], seen["text"] = system, messages[0]["content"]
        return Result(seen["answer"])
    monkeypatch.setattr(k.engine, "complete", complete, raising=False)
    seen["answer"] = 'Here: {"filters": [["region", "eq", "west"], ["total", "min", 100]], "sort": "-day", "open": null, "unclear": ""}'
    d = c.post("/v1/views/query", json={**LIST, "text": "west over 100 newest first"}, headers=me).json()
    assert d == {"filters": [["region", "eq", "west"], ["total", "min", 100.0]], "sort": "-day"}
    assert "Pixel Arcade" in seen["system"] and "rows" in seen["system"]     # the columns and their values, no data
    seen["answer"] = '{"filters": [["id", "eq", 1], ["secret", "eq", 2]], "sort": null}'
    d = c.post("/v1/views/query", json={**LIST, "text": "x", "filters": [["region", "eq", "east"]]}, headers=me).json()
    assert "cannot be filtered" in d["unclear"] and d["filters"] == [["region", "eq", "east"]]
    seen["answer"] = "I would rather not."
    assert c.post("/v1/views/query", json={**LIST, "text": "x"}, headers=me).json()["unclear"]


def test_a_command_that_returns_its_whole_list_is_filtered_in_kora(app):
    """A view on a command that knows nothing of filters (a YAML gateway, an MCP tool): KORA filters the short list."""
    c, k = app
    from kora import gateway
    cmd = gateway.REGISTRY["warehouse"].commands["stock.list"]
    cmd.view = views.declared({"kind": "list", "columns": {"sku": {"label": "SKU", "filter": True, "sort": True},
                                                           "name": {"label": "Product", "filter": True},
                                                           "stock": {"label": "Stock", "type": "integer", "filter": True, "sort": True}}},
                              cmd.params, "read", "warehouse.stock.list")
    if hasattr(gateway.BACKEND, "_catalog"):
        gateway.BACKEND._catalog = None
    me = user_with(c, "stock-keeper")
    r = c.post("/v1/views/open", json={"skill": "stock-keeper", "command": "warehouse.stock.list",
                                       "filters": [["stock", "min", 1]], "sort": "-stock", "limit": 3}, headers=me)
    assert r.status_code == 200, r.text
    d = r.json()
    assert len(d["rows"]) == 3 and d["total"] >= 3 and [x["stock"] for x in d["rows"]] == sorted((x["stock"] for x in d["rows"]), reverse=True)
    assert {"skill": "stock-keeper", "command": "warehouse.stock.list", "kind": "list", "title": cmd.description} in c.get("/v1/views", headers=me).json()
