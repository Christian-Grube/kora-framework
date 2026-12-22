"""The dashboard (1.10): its own files, a strict content security policy, and nothing inline."""
import re
from pathlib import Path

from test_audit_193 import QUOTE, app, ask  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "kora" / "monitor"
H = lambda user: {"X-KORA-User": user}


def test_the_dashboard_is_served_with_a_policy_that_allows_nothing_inline(app):
    c, _ = app
    for path in ("/", "/connections"):
        r = c.get(path)
        csp = r.headers["content-security-policy"]
        assert r.status_code == 200 and "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert "default-src 'none'" in csp and "script-src 'self'" in csp and "style-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp and r.headers["cache-control"] == "no-store"
    assert c.get("/").text == c.get("/connections").text            # one dashboard; the old address opens the same page
    js, css = c.get("/assets/kora.js"), c.get("/assets/kora.css")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")
    assert css.status_code == 200 and css.headers["content-type"].startswith("text/css")
    assert js.headers["x-content-type-options"] == "nosniff"
    for name in ("index.html", "../server.py", "kora.js.map", "%2e%2e/server.py"):
        assert c.get(f"/assets/{name}").status_code == 404, name


def test_the_dashboard_files_hold_nothing_the_policy_would_refuse():
    page, js, css = (UI / "index.html").read_text(), (UI / "kora.js").read_text(), (UI / "kora.css").read_text()
    assert re.findall(r"<script(?![^>]*\bsrc=)", page) == [] and "<style" not in page      # no inline script or style element
    for text, name in ((page, "index.html"), (js, "kora.js")):
        assert re.findall(r"\son[a-z]+\s*=\s*[\"'`$]", text) == [], name                    # no inline event handlers
        assert re.findall(r"\sstyle\s*=", text) == [], name                                 # no inline styles
    assert "eval(" not in js and "new Function" not in js and "document.write" not in js
    outside = re.compile(r"(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}", re.I)                     # nothing is loaded from elsewhere
    assert outside.findall(js) == [] and outside.findall(css) == []
    assert [u for u in outside.findall(page) if "www.w3.org" not in u] == []
    assert sorted(p.name for p in UI.iterdir()) == ["index.html", "kora.css", "kora.js"]


def test_text_from_the_server_is_escaped_where_it_is_put_into_the_page():
    """A field that can carry text somebody typed reaches markup only through esc() or a helper that escapes."""
    js = (UI / "kora.js").read_text()
    typed = re.compile(r"\.(question|summary|warning|note|reason|description|not_for|content|user|proposed_by|decided_by|paused_by|"
                       r"pause_note|activity|name|skill|command|gateway|model|task|result|error|answer|detail|msg|company|engine|"
                       r"action|cron|kind|source|roles?|label|title)\b")
    helper = re.compile(r"\b(esc|num|ago|day|hm|level|status|icon|note|bar|spark|diff)\(")
    choice = re.compile(r"\s*[^?]+\?\s*('[^']*'|`[^`]*`)\s*:\s*('[^']*'|`[^`]*`)\s*")     # condition ? 'fixed' : 'fixed'
    odd = []
    for n, line in enumerate(js.splitlines(), 1):
        if "textContent" in line or "toast(" in line or "ask2(" in line or line.lstrip().startswith(("if (", "return d.")):
            continue                                                  # set as text, never parsed as markup
        for m in re.finditer(r"\$\{([^{}]+)\}", line):
            e = m.group(1)
            if typed.search(e) and not helper.search(e) and not choice.fullmatch(e) and not e.startswith(("n.", "st.kind")):
                odd.append((n, e))                                    # n.* is the fixed navigation of the page itself
    assert odd == [], odd
    assert "innerHTML = why(" not in js and "innerHTML = r.data" not in js


def test_status_marks_drafts_the_person_may_not_read(app):
    c, k = app
    ask(c, "sam", QUOTE)
    lee = c.get("/api/status", headers=H("lee")).json()["approvals"]
    assert lee and all(a["hidden"] and a["summary"] == "(shown to approvers)" and a["user"] == "" for a in lee)
    robin = c.get("/api/status", headers=H("robin")).json()["approvals"]
    assert robin and not any(a.get("hidden") for a in robin)
