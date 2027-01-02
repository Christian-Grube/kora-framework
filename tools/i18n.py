#!/usr/bin/env python3
"""Languages of the dashboard: the texts to translate, and what a language file still misses.

  python tools/i18n.py extract            write kora/monitor/lang/template.json from the texts in the dashboard's files
  python tools/i18n.py check [CODE ...]   say what each language file misses and what it holds that is no longer used
  python tools/i18n.py new CODE "Name"    start a language: lang/CODE.json with every text still empty

A language file maps an English text to its translation. {1}, {2} stand for what KORA puts in (a name, a number);
keep them in the translation, in any order. A text that is missing or empty stays English.
"""
from __future__ import annotations
import json, re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "kora" / "monitor"
LANG = UI / "lang"
MARK = "\x00"
ATTRS = ("placeholder", "title", "aria-label")
REGEX_BEFORE = set("(,=:[!&|?{};\n")


def _skip_string(s: str, i: int) -> int:
    q = s[i]
    i += 1
    while i < len(s) and s[i] != q:
        i += 2 if s[i] == "\\" else 1
    return i + 1


def _template(s: str, i: int, out: list) -> int:
    """s[i] is the opening backtick. Appends the literal (expressions as MARK) and those inside expressions."""
    i += 1
    text = []
    while i < len(s) and s[i] != "`":
        if s[i] == "\\":
            text.append(s[i:i + 2])
            i += 2
        elif s.startswith("${", i):
            j = _code(s, i + 2, out, stop="}")
            text.append(MARK)
            i = j + 1
        else:
            text.append(s[i])
            i += 1
    out.append(("template", "".join(text)))
    return i + 1


def _code(s: str, i: int, out: list, stop: str | None = None) -> int:
    """Walk code from i; returns the index of the closing brace of a ${...} (stop), or the end."""
    depth, last = 0, "\n"
    while i < len(s):
        c = s[i]
        if c == "`":
            i = _template(s, i, out)
            last = "`"
            continue
        if c in "'\"":
            j = _skip_string(s, i)
            out.append(("string", s[i + 1:j - 1]))
            i, last = j, c
            continue
        if s.startswith("//", i):
            i = s.find("\n", i) if s.find("\n", i) >= 0 else len(s)
            continue
        if s.startswith("/*", i):
            i = s.find("*/", i) + 2
            continue
        if c == "/" and last in REGEX_BEFORE:        # a regular expression, which may hold quotes
            i += 1
            inside = False
            while i < len(s) and (s[i] != "/" or inside):
                if s[i] == "\\":
                    i += 1
                elif s[i] == "[":
                    inside = True
                elif s[i] == "]":
                    inside = False
                i += 1
            i += 1
            last = "/"
            continue
        if stop and c == "{":
            depth += 1
        elif stop and c == "}":
            if depth == 0:
                return i
            depth -= 1
        if not c.isspace() or c == "\n":
            last = c
        i += 1
    return i


def _unescape(t: str) -> str:
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), t)


def _key(fragment: str) -> str | None:
    """A piece of text as the browser shows it, expressions numbered. None if it is nothing a person reads."""
    t = " ".join(_unescape(fragment).split())
    for ent, ch in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&#39;", "'"), ("&nbsp;", " ")):
        t = t.replace(ent, ch)
    if not re.search(r"[A-Za-z]{2}", t.replace(MARK, "")):
        return None
    n = 0

    def number(_):
        nonlocal n
        n += 1
        return "{%d}" % n
    return re.sub(MARK, number, t)


def _classes() -> set[str]:
    return set(re.findall(r"\.([A-Za-z][\w-]*)", (UI / "kora.css").read_text()))


def _prose(lit: str, classes: set[str]) -> bool:
    """A text in lower case that a person reads ("no tokens used"), and not a list of classes, a selector or a path."""
    words = lit.replace(MARK, " \x00 ").split()
    said = [w.strip(",.:;!?") for w in words if w != MARK]
    if len(words) < 2 or not said or re.search(r"(^|\s)[.#/\[]|[=<>{}\[\]_]|\w\(|/v1/", lit):
        return False
    if all(w in classes or not re.search(r"[A-Za-z]{2}", w) for w in said):
        return False
    # a word may be the name of a file or a setting ("kora.yaml", "budget.prices") as long as others are plain words
    plain = [w for w in said if re.fullmatch(r"[A-Za-z\u00b7\u2013'\u2019-]+", w)]
    dotted = [w for w in said if w not in plain and re.fullmatch(r"[a-z]+\.[a-z]+", w)]
    return len(plain) >= (2 if dotted else 0) and all(w in plain or w in dotted or w == "" for w in said)


def texts(source: str, html: bool = False) -> set[str]:
    found: list = []
    if html:
        found.append(("template", source))
    else:
        _code(source, 0, found)
    keys: set[str] = set()
    classes = _classes()
    for kind, lit in found:
        if kind == "string":
            if "<" in lit or MARK in lit:
                kind = "template"
            elif (_prose(lit, classes) or lit in WORDS) and lit not in SKIP:
                k = _key(lit)
                if k:
                    keys.add(k)
                continue
            elif re.match(r"[A-Z][a-z]", lit) and not re.fullmatch(r"[A-Za-z]+[A-Z][A-Za-z]*", lit) and not re.search(r"[=<>{}\[\]]|^\w+\(|^[A-Z]+_", lit) \
                    and lit not in SKIP:
                k = _key(lit)
                if k:
                    keys.add(k)
                continue
            else:
                continue
        if "<" not in lit and kind == "template" and not re.match(r"\s*[A-Z\u201c]", lit.replace(MARK, "")):
            if not re.search(r"[a-z0-9\x00] [a-z]", lit) and not _prose(lit, classes):   # a path, a class list, a selector
                continue
        if re.match(r"\s*(/v1/|/api/|#/|\.|#[a-z])", lit) or re.fullmatch(r"[\w\s.#\[\]=\-:,>*()\x00'\"]*", lit) and "<" not in lit and not re.search(r"[A-Za-z0-9\x00] [a-z]", lit) \
                and not _prose(lit, classes) and not re.fullmatch(r"[A-Z][a-z]+ #\x00", lit):      # "Draft #7" is a text
            continue
        for attr in ATTRS:
            for m in re.finditer(attr + r'="([^"]*)"', lit):
                k = _key(m.group(1))
                if k:
                    keys.add(k)
        body = re.sub(r"<(script|style|svg|pre)\b.*?</\1>", " ", lit, flags=re.S)
        for frag in re.split(r"<[^<>]*>", body):
            k = _key(frag)
            if k and k not in SKIP and not re.fullmatch(r"[a-z_.\-/#\d{} ]{1,3}|\{\d+\}", k) and not re.match(r"[a-z]+ [a-z-]+=\"", k):
                keys.add(k)
    return keys


WORDS = {"never", "ready", "nowhere", "is", "contains", "yes", "no", "or"}        # single words in lower case that are texts; all others are taken for values
# states and levels the server reports. The dashboard shows them through term(), so they are texts although they are
# in no file of the dashboard
TERMS = {"pending", "applied", "rejected", "expired", "done", "failed", "running", "waiting", "blocked", "planning", "answered",
         "empty", "released", "removed", "removal", "replaced", "withdrawn", "active", "paused", "strong", "standard", "light",
         "view", "manage", "edit"}
# 1.41.3: fixed texts the server sends for the check and the test of a system. The dashboard shows them unfenced, so
# they are looked up like its own texts. {1}, {2} stand for a status, a number or a name.
SERVER = {"sign-in", "reach the system", "folders", "list the tools", "read the agent card", "no sign-in needed",
          "credentials complete ({1})", "the system answered (status {1})", "the system answered with status {1}",
          "the system refused the credentials (status {1})", "it did not work ({1})",
          "the mail server accepted user name and password", "{1} folders, drafts go to {2}",
          "the system cannot be docked like this", "base_url is missing", "base_url: the address is missing",
          "gateway: the name has up to 40 characters: lower case letters, digits, and single - or _ between them"}
SKIP = {"KORA", "POST", "GET", "Content-Type", "X-KORA-User", "Authorization", "Bearer", "Basic", "use strict"}


def template() -> dict[str, str]:
    keys = texts((UI / "kora.js").read_text()) | texts((UI / "index.html").read_text(), html=True) | TERMS | SERVER
    return {k: "" for k in sorted(keys, key=lambda k: (k.lower(), k))}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("extract", "check", "new"):
        print(__doc__)
        return 2
    want = template()
    if argv[0] == "extract":
        LANG.mkdir(exist_ok=True)
        (LANG / "template.json").write_text(json.dumps(want, ensure_ascii=False, indent=1) + "\n")
        print(f"{len(want)} texts in {LANG / 'template.json'}")
        return 0
    if argv[0] == "new":
        code, name = argv[1], argv[2]
        if not re.fullmatch(r"[a-z]{2,3}(-[A-Za-z0-9]{2,8})?", code):
            print("the code of a language is like de, fr or pt-BR")
            return 2
        index = json.loads((LANG / "index.json").read_text())
        index[code] = name
        (LANG / "index.json").write_text(json.dumps(dict(sorted(index.items())), ensure_ascii=False, indent=1) + "\n")
        path = LANG / f"{code}.json"
        if not path.exists():
            path.write_text(json.dumps(want, ensure_ascii=False, indent=1) + "\n")
        print(f"translate the texts in {path}; an empty one stays English")
        return 0
    index = json.loads((LANG / "index.json").read_text())
    bad = 0
    for code in [a for a in argv[1:] if not a.startswith("-")] or [c for c in index if c != "en"]:
        have = json.loads((LANG / f"{code}.json").read_text())
        missing = [k for k in want if not have.get(k)]
        old = [k for k in have if k not in want]
        broken = [k for k, v in have.items() if v and sorted(re.findall(r"\{\d+\}", k)) != sorted(re.findall(r"\{\d+\}", v))]
        print(f"{code}: {len(want) - len(missing)} of {len(want)} texts translated, {len(old)} no longer used, {len(broken)} with other placeholders")
        for k in broken:
            print("  placeholders differ:", k)
        for k, v in have.items():                       # shown as text, so harmless, but never what a translator meant
            if isinstance(v, str) and re.search(r"<[a-zA-Z/!]|&[a-z]+;|&#\d+;", v) and not re.search(r"<[a-zA-Z/!]|&[a-z]+;", k):
                print("  looks like markup, is shown as written:", k)
        if "-v" in argv or broken:
            for k in missing:
                print("  missing:", k)
            for k in old:
                print("  unused: ", k)
        bad += len(broken)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
