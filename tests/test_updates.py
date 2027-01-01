"""Is there a newer KORA (1.17): one small file from one address, nothing sent, nothing installed."""
import json
import urllib.error
from pathlib import Path

import pytest

import kora
from kora import schema, updates
from test_audit_193 import app  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
H = lambda u: {"X-KORA-User": u}  # noqa: E731


def newer(by=1):
    a, b, c = updates.number(kora.__version__)
    return f"{a}.{b + by}.0"


def test_kora_asks_nobody_unless_told_to(app, monkeypatch):
    c, k = app
    asked = []
    monkeypatch.setattr(k.updates, "fetch", lambda url: asked.append(url) or {"latest": newer(), "released": None, "notes": None, "security": False})
    assert k.updates.auto is False and k.updates.due() is False
    s = c.get("/v1/admin/updates", headers=H("robin")).json()
    assert s["current"] == kora.__version__ and s["latest"] is None and s["newer"] is False and s["checked"] is None and s["automatic"] is False
    assert "update" not in c.get("/api/status", headers=H("robin")).json() or c.get("/api/status", headers=H("robin")).json()["update"] is None
    assert asked == []
    s = c.post("/v1/admin/updates/check", headers=H("robin")).json()
    assert asked == [updates.URL] and s["newer"] is True and s["latest"] == newer() and s["checked"]
    st = c.get("/api/status", headers=H("robin")).json()
    assert st["update"] == {"current": kora.__version__, "latest": newer(), "security": False, "notes": None}
    assert "update" not in c.get("/api/status", headers=H("lee")).json()        # monitor, no admin
    assert "update" not in c.get("/api/status", headers=H("alex")).json()
    assert any(a["kind"] == "update.check" for a in c.get("/v1/admin/audit?limit=20", headers=H("robin")).json())


def test_only_administrators_check(app):
    c, _ = app
    for who in ("alex", "lee", "kim"):
        assert c.get("/v1/admin/updates", headers=H(who)).status_code == 403
        assert c.post("/v1/admin/updates/check", headers=H(who)).status_code == 403


def test_the_same_or_an_older_version_is_no_news(app, monkeypatch):
    c, k = app
    for latest in (kora.__version__, "0.9.0"):
        monkeypatch.setattr(k.updates, "fetch", lambda url, v=latest: {"latest": v, "released": "2026-01-01", "notes": updates.NOTES[0], "security": True})
        s = c.post("/v1/admin/updates/check", headers=H("robin")).json()
        assert s["newer"] is False and s["security"] is False and s["notes"] is None and s["released"] is None
        assert "update" not in c.get("/api/status", headers=H("robin")).json() or c.get("/api/status", headers=H("robin")).json()["update"] is None
    assert updates.number("1.10.0") > updates.number("1.9.9")                   # numbers, not text


def test_a_failure_is_a_short_word_and_keeps_what_was_known(app, monkeypatch):
    c, k = app
    monkeypatch.setattr(k.updates, "fetch", lambda url: {"latest": newer(), "released": None, "notes": None, "security": False})
    c.post("/v1/admin/updates/check", headers=H("robin"))

    def down(url):
        raise urllib.error.URLError("<script>secret host name</script>")
    monkeypatch.setattr(k.updates, "fetch", down)
    s = c.post("/v1/admin/updates/check", headers=H("robin")).json()
    assert s["error"] == "the address was not reachable" and s["latest"] == newer() and "secret" not in json.dumps(s)

    def nonsense(url):
        return updates.read(b"<html>login</html>")
    monkeypatch.setattr(k.updates, "fetch", nonsense)
    assert c.post("/v1/admin/updates/check", headers=H("robin")).json()["error"] == "the answer is not the version file"


def test_the_version_file_is_read_as_data():
    ok = updates.read(json.dumps({"version": "2.0.1", "released": "2027-01-05", "notes": updates.NOTES[1] + "#status-and-roadmap", "security": True, "x": "y"}).encode())
    assert ok == {"latest": "2.0.1", "released": "2027-01-05", "notes": updates.NOTES[1] + "#status-and-roadmap", "security": True}
    odd = updates.read(json.dumps({"version": "2.0.1", "released": "<b>soon</b>", "notes": "https://evil.example/x", "security": "yes"}).encode())
    assert odd == {"latest": "2.0.1", "released": None, "notes": None, "security": False}
    assert updates.read(json.dumps({"version": "2.0.1", "notes": "javascript:alert(1)"}).encode())["notes"] is None
    assert updates.read(json.dumps({"version": "2.0.1", "notes": updates.NOTES[0] + '"><script>'}).encode())["notes"] is None
    for bad in (b"[]", b'{"version": "2.0"}', b'{"version": "2.0.1<script>"}', b'{"version": 2}', b"\xff\xfe", b'{"version": "99999.0.0"}'):
        with pytest.raises(ValueError):
            updates.read(bad)


def test_the_request_sends_nothing_about_the_installation(monkeypatch):
    seen = {}

    class Answer:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return json.dumps({"version": "9.9.9"}).encode()

    class Opener:
        def open(self, req, timeout=None):
            seen.update(url=req.full_url, method=req.get_method(), body=req.data, headers=dict(req.header_items()))
            return Answer()
    monkeypatch.setattr(updates.urllib.request, "build_opener", lambda *handlers: seen.update(handlers=handlers) or Opener())
    assert updates.fetch(updates.URL)["latest"] == "9.9.9"
    assert seen["method"] == "GET" and seen["body"] is None and seen["url"] == updates.URL and "?" not in seen["url"]
    assert seen["headers"] == {"User-agent": "kora-update-check", "Accept": "application/json"}
    assert kora.__version__ not in json.dumps(seen["headers"]) and seen["handlers"] == (updates._NoRedirect,)   # no redirect followed


def test_an_answer_that_is_too_long_is_refused(monkeypatch):
    class Answer:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n): return b" " * n

    class Opener:
        def open(self, req, timeout=None): return Answer()
    monkeypatch.setattr(updates.urllib.request, "build_opener", lambda *h: Opener())
    with pytest.raises(ValueError, match="too long"):
        updates.fetch(updates.URL)


def test_the_daily_check_is_a_setting(app, monkeypatch):
    c, k = app
    up = updates.Updates(k.store, {"check": True, "url": "https://mirror.example.com/kora/version.json"})
    asked = []
    up.fetch = lambda url: asked.append(url) or {"latest": newer(), "released": None, "notes": None, "security": False}
    assert up.due() is True
    up.check()
    assert asked == ["https://mirror.example.com/kora/version.json"] and up.due() is False        # once a day
    assert up.state()["automatic"] is True and up.state()["source"] == "mirror.example.com"
    base = {"company": "X"}
    assert schema.kora_yaml({**base, "updates": {"check": True}})["updates"] == {"check": True}
    for bad, word in (({"check": "yes"}, "true or false"), ({"url": "http://kora-framework.dev/version.json"}, "https"),
                      ({"url": "https://user:pw@x.example/v.json"}, "https"), ({"url": "https://x.example/v.json?id=7"}, "https"), ({"every": 1}, "unknown key")):
        with pytest.raises(ValueError, match=word):
            schema.kora_yaml({**base, "updates": bad})


def test_the_website_names_the_version_that_ships():
    d = json.loads((ROOT / "docs" / "version.json").read_text())
    assert d["version"] == kora.__version__ and set(d) == {"version", "released", "notes", "security"}
    assert updates.read((ROOT / "docs" / "version.json").read_bytes())["latest"] == kora.__version__
    assert updates.read((ROOT / "docs" / "version.json").read_bytes())["notes"] == d["notes"]


def test_the_page_system_says_what_runs_and_what_it_uses(app):
    """1.38: version, database, memory and disk as numbers and names; only for administrators."""
    c, k = app
    assert c.get("/v1/admin/system", headers=H("lee")).status_code == 403
    s = c.get("/v1/admin/system", headers=H("robin")).json()
    assert s["version"] == kora.__version__ and s["update"]["current"] == kora.__version__
    assert s["database"]["kind"] == "sqlite" and s["database"]["rows"]["audit"] >= 0 and "/" not in (s["database"]["where"] or "")
    assert s["uptime"] >= 0 and s["cpu"]["cores"] >= 1 and s["counts"]["skills"] == len(k.skills)
    assert set(s["memory"]) == {"now", "peak", "limit"} and set(s["disk"]) == {"total", "free"}
    text = json.dumps(s)
    assert str(k.cfg.home) not in text                                         # no path of the server


def test_the_system_page_says_how_much_room_the_installation_takes(app):
    """1.40: sizes and file counts of the project folder and the program; no name and no content."""
    from kora import sysinfo
    _, k = app
    s = sysinfo.view(k)["sizes"]
    assert s["project"]["size"] > 0 and s["program"]["size"] > 0 and s["program"]["files"] > 10
    assert all(set(v) == {"size", "files", "more"} for v in s.values())
    assert sysinfo._tree(k.cfg.home, most=1)["more"] is True
