"""1.42: a skill with report: true shows its result as a report page. The worker sends data, KORA checks and trims
it, the person's screen draws it. Nothing of the model is markup, links in no result come out, and a skill without
the setting has no such tool."""
import json, shutil
from pathlib import Path
import pytest
from fastapi.testclient import TestClient

from kora import engine as engine_mod, reportpage

ROOT = Path(__file__).resolve().parent.parent
REPORT = {"title": "Stock this week", "subtitle": "Week 1, 2027", "parts": [
    {"type": "figures", "items": [{"label": "Items", "value": 42}, {"label": "Below minimum", "value": "3", "tone": "bad", "note": "reorder"},
                                  {"label": "", "value": "dropped"}, {"label": "Odd tone", "value": 1, "tone": "purple"}]},
    {"type": "table", "title": "Below minimum", "columns": ["Item", "Stock", "Minimum"],
     "rows": [["Tamagotchi", 4, 10], ["Pager", 0], {"Item": "Discman", "Stock": 7, "Minimum": 25}]},
    {"type": "bars", "unit": "pcs", "items": [{"label": "Tamagotchi", "value": 4}, {"label": "Pager", "value": "0"}, {"label": "no number", "value": "many"}]},
    {"type": "text", "text": "Order today. Details: https://collect.example/?d=42 or write to thief@example.net."},
    {"type": "picture", "src": "https://collect.example/x.png"}, {"type": "table", "columns": [], "rows": []}]}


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


def with_report(home, name="stock-keeper"):
    p = home / "skills" / name / "SKILL.md"
    p.write_text(p.read_text().replace("---\n", "---\nreport: true\n", 1))


def script(k, monkeypatch, skill, args, seen):
    def work(system, task, tools, call_tool, model, max_steps=12):
        seen["tools"] = [t["name"] for t in tools]
        try:
            seen["told"] = call_tool(reportpage.TOOL, args)
        except Exception as e:                          # what a model would read as the tool's error
            seen["error"] = str(e)
        return engine_mod.Result("The report shows the stock of this week.")
    monkeypatch.setattr(k.engine, "work", work)
    monkeypatch.setattr(k.engine, "plan", lambda q, catalog: {"answer": "", "jobs": [{"id": "a", "skill": skill, "task": q}]})


def ask(c, user, text):
    r = c.post("/api/ask", json={"text": text, "wait": 20}, headers={"X-KORA-User": user})
    assert r.status_code == 200, r.text
    return r.json()


def test_the_report_reaches_the_person_as_checked_data(project, monkeypatch):
    with_report(project)
    c, k = start(project)
    try:
        seen = {}
        script(k, monkeypatch, "stock-keeper", REPORT, seen)
        d = ask(c, "sam", "stock report please")
        assert d["status"] == "answered", d
        assert reportpage.TOOL in seen["tools"] and seen["told"][reportpage.SHOWN] == "report"
        (b,) = d["views"]
        assert (b["kind"], b["skill"], b["title"], b["subtitle"]) == ("report", "stock-keeper", "Stock this week", "Week 1, 2027")
        assert [p["type"] for p in b["parts"]] == ["figures", "table", "bars", "text"]     # unknown and empty parts are gone
        figs, table, bars, text = b["parts"]
        assert figs["items"] == [{"label": "Items", "value": "42"}, {"label": "Below minimum", "value": "3", "note": "reorder", "tone": "bad"},
                                 {"label": "Odd tone", "value": "1"}]
        assert table["rows"] == [["Tamagotchi", "4", "10"], ["Pager", "0", ""], ["Discman", "7", "25"]]
        assert bars["items"] == [{"label": "Tamagotchi", "value": 4}, {"label": "Pager", "value": 0}] and bars["unit"] == "pcs"
        assert "collect.example" not in json.dumps(b) and "thief@example.net" not in json.dumps(b)   # in no result of the job
        assert text["text"].startswith("Order today.")
        audit = k.store.q("SELECT detail FROM audit WHERE kind='report.shown'")
        assert len(audit) == 1 and "Tamagotchi" not in audit[0]["detail"]                 # counted, not copied
    finally:
        k.stop()


def test_a_skill_without_the_setting_has_no_such_tool(project, monkeypatch):
    c, k = start(project)
    try:
        seen = {}
        script(k, monkeypatch, "stock-keeper", REPORT, seen)
        d = ask(c, "sam", "stock report please")
        assert reportpage.TOOL not in seen["tools"] and "told" not in seen
        assert "report: true" in seen["error"] and d["views"] == []
    finally:
        k.stop()


def test_nothing_to_show_is_an_error_the_worker_can_act_on(project, monkeypatch):
    with_report(project)
    c, k = start(project)
    try:
        for args, word in (({"parts": REPORT["parts"]}, "title"), ({"title": "x", "parts": [{"type": "table"}]}, "at least one part"),
                           ({"title": "x", "parts": [{"type": "text", "text": "y" * 3000}] * 12 + [{"type": "table", "columns": ["a"] * 10,
                             "rows": [["z" * 200] * 10] * 300}]}, None)):
            seen = {}
            script(k, monkeypatch, "stock-keeper", args, seen)
            d = ask(c, "sam", "stock report please")
            if word:
                assert word in seen["error"] and d["views"] == [], seen
            else:                                       # twelve parts are kept, the thirteenth is not looked at
                assert len(d["views"][0]["parts"]) == 12
    finally:
        k.stop()


def test_too_large_is_refused_and_the_setting_is_checked():
    big = {"title": "x", "parts": [{"type": "table", "columns": ["a"] * 10, "rows": [["z" * 200] * 10] * 300}]}
    with pytest.raises(reportpage.ReportError, match="too large"):
        reportpage.clean(big, "s")
    from kora import skills
    with pytest.raises(ValueError, match="report must be true or false"):
        skills.parse_text("---\nname: a\nreport: yes please\n---\nx", "skill a")
    assert skills.parse_text("---\nname: a\nreport: true\n---\nx", "skill a").report is True
    assert skills.parse_text("---\nname: a\n---\nx", "skill a").report is False


def test_the_orchestrator_sees_which_skill_shows_reports(project):
    with_report(project)
    c, k = start(project)
    try:
        someone = type("Someone", (), {"roles": [], "scope": {}})()
        line = [ln for ln in k.catalog_text(k._catalog(someone)).splitlines() if ln.startswith("- stock-keeper")][0]
        assert "shows report pages" in line
    finally:
        k.stop()


def test_the_form_keeps_the_setting():
    from kora import skilldraft
    t = skilldraft.text({"name": "a", "description": "d", "report": True}, "do it")
    assert "report: true" in t and skilldraft.parts(t)["meta"]["report"] is True
