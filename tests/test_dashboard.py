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
    assert sorted(p.name for p in UI.iterdir()) == ["i18n.js", "index.html", "kora.css", "kora.js", "lang"]


def test_text_from_the_server_is_escaped_where_it_is_put_into_the_page():
    """A field that can carry text somebody typed reaches markup only through esc() or a helper that escapes."""
    js = (UI / "kora.js").read_text()
    typed = re.compile(r"\.(question|summary|warning|note|reason|description|not_for|content|user|proposed_by|decided_by|paused_by|"
                       r"pause_note|activity|name|skill|command|gateway|model|task|result|error|answer|detail|msg|company|engine|"
                       r"action|cron|kind|source|roles?|label|title)\b")
    helper = re.compile(r"\b(esc|ui|term|num|ago|day|hm|level|status|icon|note|bar|spark|diff)\(")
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


# ---- 1.11: the live view, the platform of every model, the roles of the demo users
def test_the_live_view_needs_the_monitor_right_like_the_monitor():
    js = (UI / "kora.js").read_text()
    assert "{id: 'live', label: 'Live', icon: 'live', show: can.monitor}" in js
    assert "V.live = {" in js and "tick(s)" in js.split("V.live = {")[1].split("V.approvals = {")[0]     # fed by the status, like the monitor


def test_the_demo_users_come_with_their_roles(app):
    c, _ = app
    people = {p["user"]: p["roles"] for p in c.get("/api/dev-users").json()}
    assert people["pat"] == ["sales", "sales-lead"] and people["alex"] == ["staff"] and "kora-admin" in people["robin"]


def test_every_skill_says_on_which_platform_its_model_runs(app):
    c, _ = app
    rows = {s["name"]: s for s in c.get("/v1/library/skills", headers=H("kim")).json()}
    keeper = rows["stock-keeper"]
    assert (keeper["model"], keeper["platform"], keeper["model_id"], keeper["quality"]) == ("haiku", "Claude API", "claude-haiku-5-5", "light")
    own = c.get("/v1/library/skills", headers=H("alex")).json()            # without a library right: the own skills, with the platform
    assert own and all(s["platform"] == "Claude API" for s in own)
    models = c.get("/v1/admin/connections", headers=H("robin")).json()["models"]
    assert all("platform" in m and "model_id" in m for m in models)


def test_the_platform_is_named_without_address_and_without_key_name():
    from kora import engine
    from kora.config import Config
    cfg = Config(home=Path("."), engine="offline", engine_file="anthropic", models={
        "fast": "claude-haiku-5-5",
        "house": {"engine": "openai", "id": "house-model", "base_url": "https://llm.intranet.example/v1", "api_key_env": "HOUSE_KEY", "quality": "standard"},
        "azure": {"engine": "openai", "id": "deployment-1", "base_url": "https://acme.openai.azure.com", "api_version": "2024-10-21", "quality": "strong"},
        "gpt": {"engine": "openai", "id": "gpt-4.1", "quality": "strong"},
        "cloud": {"engine": "bedrock", "id": "claude-sonnet-5-5"}})
    assert engine.where(cfg, "fast") == {"platform": "Claude API", "model_id": "claude-haiku-5-5", "quality": "light"}   # what kora.yaml says, also offline
    assert engine.where(cfg, "house") == {"platform": "OpenAI-compatible endpoint", "model_id": "house-model", "quality": "standard"}
    assert engine.where(cfg, "azure")["platform"] == "Azure OpenAI" and engine.where(cfg, "gpt")["platform"] == "OpenAI API"
    assert engine.where(cfg, "cloud") == {"platform": "Amazon Bedrock", "model_id": "claude-sonnet-5-5", "quality": "strong"}
    assert "intranet" not in str(engine.where(cfg, "house")) and "HOUSE_KEY" not in str(engine.where(cfg, "house"))
    assert engine.where(cfg, None)["platform"] is None


# ---- 1.12: users, and the sign-in to KORA itself
def test_the_users_page_needs_admin_and_the_sign_in_keeps_nothing_in_the_browser():
    js = (UI / "kora.js").read_text()
    assert "{id: 'users', label: 'Users', icon: 'users', show: can.admin}" in js and "V.users = {" in js
    assert "if (S.csrf && method !== 'GET') h['X-KORA-CSRF'] = S.csrf;" in js          # the token of the session, on every change
    stored = re.findall(r"(?:localStorage|sessionStorage)\.setItem\('([^']+)'", js)
    # no password, token or code is kept; kora-update-seen is the version number of a notice that was closed
    assert sorted(stored) == ["kora-theme", "kora-update-seen", "kora-user"]
    assert "document.cookie" not in js                                                 # the session cookie is not readable anyway
    forms = set(re.findall(r'<form id="(f-[a-z0-9]+)"', js))
    handled = set(re.findall(r"onSubmit\('#(f-[a-z0-9]+)'", js))
    assert forms and forms == handled                 # every form is sent by script: the policy forbids a real form submit
    for kind in ("current-password", "new-password", "one-time-code", "username"):     # password managers find the fields
        assert f'autocomplete="{kind}"' in js


def test_users_page_in_dev_mode_lists_people_and_roles_read_only(app):
    c, _ = app
    r = c.get("/v1/admin/users", headers=H("robin")).json()
    assert r["source"] == "file" and r["manage"] is False and r["mapping"]["TR-KORA-Admins"] == ["kora-admin"]
    robin = next(u for u in r["users"] if u["user"] == "robin")
    assert robin["admin"] is True and "kora-admin" in robin["roles"]
    card = next(x for x in r["roles"] if x["role"] == "finance-west")
    assert card["needs"] == ["region"] and card["skills"] == 1
    assert c.get("/v1/admin/users", headers=H("lee")).status_code == 403 and c.get("/v1/admin/users").status_code == 401


def test_a_button_is_locked_while_its_action_runs():
    """1.39.1: a second click must not send the same proposal twice."""
    js = (UI / "kora.js").read_text(encoding="utf-8")
    assert "if (fn) once(el, fn);" in js
    body = js.split("function once(el, fn) {", 1)[1].split("\n}", 1)[0]
    assert body.index("if (el.dataset.busy) return;") < body.index("fn(el)")
    assert "p.then(free, free)" in body                      # a failed action frees the button too
    assert ".btn[data-busy]" in (UI / "kora.css").read_text(encoding="utf-8")
