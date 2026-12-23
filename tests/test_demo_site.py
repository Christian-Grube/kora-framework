"""The demo on the website is the dashboard itself: its files are copies, its page is the shell, its data a recording."""
import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS, UI = ROOT / "docs", ROOT / "kora" / "monitor"
spec = importlib.util.spec_from_file_location("demo_site", ROOT / "tools" / "demo_site.py")
demo_site = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo_site)


def test_the_website_carries_the_dashboard_as_it_ships():
    """After a change in kora/monitor run: python tools/demo_site.py build"""
    for name in ("kora.css", "kora.js", "i18n.js"):
        assert (DOCS / "assets" / "dashboard" / name).read_bytes() == (UI / name).read_bytes(), name
    carried = (DOCS / "assets" / "dashboard" / "lang-de.js").read_text()         # the page may not fetch, so the language is a script
    data = json.loads(carried[carried.index("{"):carried.rindex(";")].replace("<\\/", "</"))
    assert data == {"index": {"de": "Deutsch"}, "catalogs": {"de": json.loads((UI / "lang" / "de.json").read_text())}}
    assert '<html lang="de" data-lang="de">' in (DOCS / "de" / "demo.html").read_text()
    assert "i18n.js" not in (DOCS / "demo.html").read_text()                     # the English page needs no language file
    assert (DOCS / "demo.html").read_text() == demo_site.page("en")
    assert (DOCS / "de" / "demo.html").read_text() == demo_site.page("de")


def test_the_demo_page_sends_nothing_and_loads_nothing_from_elsewhere():
    for page in (DOCS / "demo.html", DOCS / "de" / "demo.html"):
        text = page.read_text()
        assert "connect-src 'none'" in text and "script-src 'self'" in text and "unsafe-inline" not in text
        assert re.findall(r"<script(?![^>]*\bsrc=)", text) == [] and "<style" not in text and " style=" not in text
        assert re.findall(r"(?:src|href)=\"(?:https?:)?//(?!kora-framework\.dev)", text) == []
    api = (DOCS / "assets" / "dashboard" / "demo-api.js").read_text()
    assert "fetch(" not in api and "XMLHttpRequest" not in api and "sendBeacon" not in api and "WebSocket" not in api
    assert "if (method !== 'GET') return answer({detail: READ_ONLY}, 403);" in api


def test_the_recording_holds_only_the_example_company():
    text = (DOCS / "assets" / "dashboard" / "demo-data.js").read_text()
    data = json.loads(text[text.index("{"):text.rindex(";")])
    assert data["people"] == demo_site.PEOPLE and set(data["frames"]) == set(data["still"]) == set(data["people"])
    assert all(len(f) == len(data["times"]) for f in data["frames"].values())
    assert all(len(f) == len(data["times"]) for lists in data["moving"].values() for f in lists.values())
    known = {"alex", "sam", "robin", "jo", "kim", "lee", "pat", "kora-scheduler", "", None,
             "git"}                                  # not a person: the user name sent with the token of the skill history
    people = set()

    def walk(x, key=None):
        if isinstance(x, dict):
            for k, v in x.items():
                walk(v, k)
        elif isinstance(x, list):
            for v in x:
                walk(v, key)
        elif key in ("user", "proposed_by", "decided_by", "paused_by"):
            people.add(x)
    walk(data)
    assert people <= known, people - known
    assert not re.search(r"/home/|/tmp/|\\\\|[A-Za-z0-9._%+-]+@(?!example\.com)[A-Za-z0-9.-]+\.[a-z]{2,}", text)   # no paths, no real mail addresses
    for state in data["states"]:
        assert state["private"] is True and state["engine"] == "offline"
    robin, lee, alex, pat = (data["still"][u]["/api/whoami"] for u in ("robin", "lee", "alex", "pat"))
    assert robin["admin"] and lee["monitor"] and not lee["admin"] and pat["approves"] == ["quote-writer"]
    assert not (alex["approver"] or alex["monitor"] or alex["admin"] or alex["skill_library"])
    assert "/v1/admin/audit?limit=200" in data["still"]["robin"] and "/v1/admin/audit?limit=200" not in data["still"]["lee"]
