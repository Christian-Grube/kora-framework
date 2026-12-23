"""Languages of the dashboard (1.15): fixed files that ship with KORA, put into the page as plain text."""
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_audit_193 import app  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "kora" / "monitor"
LANG = UI / "lang"
spec = importlib.util.spec_from_file_location("i18n_tool", ROOT / "tools" / "i18n.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)
PH = re.compile(r"\{\d+\}")


def languages() -> dict:
    return json.loads((LANG / "index.json").read_text())


def test_the_list_of_texts_is_the_one_the_dashboard_holds():
    """After a change of a text in kora/monitor run: python tools/i18n.py extract"""
    assert json.loads((LANG / "template.json").read_text()) == tool.template()


def test_the_extraction_finds_texts_and_leaves_code_alone():
    found = tool.texts("""
        const a = 'No open proposals', b = 'no tokens used', c = 'btn ghost', d = '#view [data-tab]', e = 'application/json';
        x.innerHTML = `<h2 class="card big">Waiting for ${esc(n)}</h2><small title="Remove it">${num(k)} of ${num(m)} busy</small>`;
        const f = `/v1/skills/${name}`, g = `last ${ago(t)}`, h = one ? `1 skill` : `${n} skills`;
        // 'A comment is no text'
    """)
    assert {"No open proposals", "no tokens used", "Waiting for {1}", "Remove it", "{1} of {2} busy", "last {1}", "1 skill", "{1} skills"} <= found
    assert not found & {"btn ghost", "#view [data-tab]", "application/json", "card big", "A comment is no text"}
    assert not [k for k in found if "/v1/" in k or "<" in k]


def test_every_language_file_fits_the_dashboard():
    want = tool.template()
    names = languages()
    assert "en" not in names and sorted(p.stem for p in LANG.glob("*.json")) == sorted([*names, "index", "template"])
    for code, name in names.items():
        assert re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?", code) and isinstance(name, str) and name.strip()
        have = json.loads((LANG / f"{code}.json").read_text())
        assert set(have) == set(want), (code, sorted(set(have) ^ set(want))[:5])
        for key, value in have.items():
            assert isinstance(value, str), key
            if value:
                assert sorted(PH.findall(key)) == sorted(PH.findall(value)), (code, key)      # the same placeholders
                assert "<" not in value or "<" in key, (code, key)                             # a translation brings no markup
        done = sum(1 for v in have.values() if v)
        assert done >= len(want) * 0.9, f"{code}: only {done} of {len(want)} texts are translated"


def test_the_check_of_the_tool_refuses_other_placeholders(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tool, "LANG", tmp_path)
    (tmp_path / "index.json").write_text("{}")
    assert tool.main(["new", "x1", "Wrong"]) == 2 and tool.main(["new", "fr", "Français"]) == 0
    assert json.loads((tmp_path / "index.json").read_text()) == {"fr": "Français"}
    have = json.loads((tmp_path / "fr.json").read_text())
    assert set(have) == set(tool.template()) and not any(have.values())
    assert tool.main(["check", "fr"]) == 0                                       # nothing translated is allowed: it stays English
    key = next(k for k in have if "{1}" in k and "{2}" in k)
    have[key] = "seulement {1}"
    (tmp_path / "fr.json").write_text(json.dumps(have))
    assert tool.main(["check", "fr"]) == 1 and "placeholders differ" in capsys.readouterr().out


def test_the_server_hands_out_the_language_files_and_nothing_else(app):
    c, _ = app
    js = c.get("/assets/i18n.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript") and js.headers["x-content-type-options"] == "nosniff"
    assert c.get("/assets/lang/index.json").json() == languages()
    de = c.get("/assets/lang/de.json")
    assert de.status_code == 200 and de.headers["content-type"].startswith("application/json") and de.json()["Approvals"]
    for name in ("template.json", "fr.json", "%2e%2e%2fkora.js", "..%2f..%2fserver.py", "de.json.bak", "de", "index.json/x"):
        assert c.get(f"/assets/lang/{name}").status_code == 404, name
    assert '<script src="/assets/i18n.js"></script>' in c.get("/").text


def test_the_language_script_only_puts_plain_text_into_the_page():
    whole = (UI / "i18n.js").read_text()
    # follow() stands behind the two ways the dashboard writes markup. It hands the dashboard's own markup on unchanged
    # and then looks at the result; nothing from a language file goes through it
    start = whole.index("  function follow() {"); end = whole.index("\n  }\n", start)
    follow, js = whole[start:end], whole[:start] + whole[end:]
    assert "inner.set.call(this, html)" in follow and "outer.set.call(this, html)" in follow and "adjacent.call(this, where, html)" in follow
    assert "translate(" not in follow and "plain(" not in follow
    for word in ("innerHTML", "insertAdjacent", "document.write", "eval(", "new Function", "createContextualFragment", "srcdoc"):
        assert word not in js, word
    assert js.count("outerHTML") == 1 and "HAS.test(n.outerHTML)" in js                      # read once, to see a fence; never written
    assert re.findall(r"(?:https?:)?//[a-z0-9.-]+\.[a-z]{2,}", js, re.I) == []                # nothing is loaded from elsewhere
    assert js.count("fetch(") == 1 and "fetch(here + 'lang/' + encodeURIComponent(name) + '.json'" in js
    assert "const ATTRS = ['placeholder', 'title', 'aria-label'];" in js                    # never an address or a handler
    assert "XMLHttpRequest" not in js and "sendBeacon" not in js and "WebSocket" not in js and "cookie" not in js
    keep = re.search(r"const KEEP = '([^']+)'", js).group(1).split(",")
    assert {"script", "style", "textarea", "pre", "code", ".answer", "select#user", "[data-keep]"} <= set(keep)   # what people and systems wrote stays


def test_the_package_ships_the_language_files():
    assert '"monitor/lang/*.json"' in (ROOT / "pyproject.toml").read_text()


NODE = shutil.which("node")
STUB = """
const store = {};
globalThis.window = globalThis;
globalThis.localStorage = {getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = v; }};
globalThis.navigator = {languages: ['en']};
globalThis.document = {documentElement: {getAttribute: () => 'de', classList: {add() {}, remove() {}}, lang: ''},
  currentScript: {src: 'http://x/assets/i18n.js'}, addEventListener() {}, getElementById: () => null, body: null};
globalThis.MutationObserver = class { observe() {} };
globalThis.KORA_LANG_DATA = {index: {de: 'Deutsch'}, catalogs: {de: JSON.parse(require('fs').readFileSync(process.argv[3], 'utf8'))}};
require(process.argv[2]);
KORA_I18N.ready.then(() => {
  const S = String.fromCharCode(0xE000), E = String.fromCharCode(0xE001), d = t => S + t + E;
  const cases = JSON.parse(process.argv[4]);
  console.log(JSON.stringify(cases.map(c => KORA_I18N.t(c.replace(/<<(.*?)>>/g, (_, t) => d(t))))));
});
"""


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_what_people_and_systems_wrote_is_never_translated(tmp_path):
    """Text the dashboard fenced as data comes back as it was, also where it reads like a text of the dashboard; the
    text around it is translated, and no fence is left."""
    data = ["Margin of a product at list price", "Remove customer 4711?", "Reject", "Change delivery address", "active",
            "Refund of 500 USD to customer 4711, last 3 by Alex", "never", "Open", "set the price"]
    cases = [f"<<{d}>>" for d in data] + ["Open", "Key for <<Open>>", "decided by <<never>>, <<Reject>>", "Remove <<Change it>>?",
                                         "Draft #7", "pending", "<<pending>>", "Reject"]
    (tmp_path / "run.js").write_text(STUB)
    r = subprocess.run([NODE, str(tmp_path / "run.js"), str(UI / "i18n.js"), str(UI / "lang" / "de.json"), json.dumps(cases)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out[:len(data)] == data
    assert out[len(data):] == ["Öffnen", "Schlüssel für Open", "entschieden von never, Reject", "Change it entfernen?",
                               "Entwurf #7", "wartet", "pending", "Ablehnen"], out[len(data):]
    assert not re.search("[\ue000-\uf8ff]", r.stdout)


def test_the_dashboard_fences_data_and_waits_for_the_language():
    js = (UI / "kora.js").read_text()
    assert "const esc = t => fence(ui(t));" in js and "window.KORA_MARK === true" in js
    assert "await window.KORA_I18N.ready" in js                     # no page is written before the language is known
    lang = (UI / "i18n.js").read_text()
    assert "window.KORA_MARK = true" in lang and "follow();" in lang
    # texts in a question or a message that carry a name take it through data()
    for line in js.splitlines():
        if ("toast(`" in line or "ask2(`" in line) and "${" in line:
            for e in re.findall(r"\$\{([^{}]+)\}", line):
                assert e.startswith(("data(", "num(")) or re.fullmatch(r"id|label|r\.data\.(job|version)", e) or "?" in e, (line.strip()[:90], e)
