"""The guide on the website: one page per function of the dashboard, in English and German.

    python tools/guide_site.py build     # writes docs/guide/ and docs/de/guide/ from tools/inhalt/guide.yaml
    python tools/guide_site.py shots     # takes the screenshots from the demo on the website (needs Chrome and Pillow)

The screenshots come from docs/demo.html, the recorded run of the example company, so they show what the demo shows
and nothing of a real installation. Take them again after `python tools/demo_site.py build`.
"""
import argparse
import html
import os
import re
import shutil
import subprocess  # nosec B404 - runs the local browser for the screenshots, with a fixed list of arguments
import sys
import tempfile
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import seo_site  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SOURCE = ROOT / "tools" / "inhalt" / "guide.yaml"
SITE = "https://kora-framework.dev"
REPO = "https://github.com/Christian-Grube/kora-framework"
LANGS = {"en": "", "de": "de/"}                      # language -> folder below docs/
ASSETS = {"en": "../assets/", "de": "../../assets/"}   # from a page of the guide to docs/assets/


def load() -> dict:
    return yaml.safe_load(SOURCE.read_text(encoding="utf-8"))


def text(s: str) -> str:
    """Escaped text with the two marks the source uses: **bold** and `code`."""
    s = html.escape(s, quote=False)
    s = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", s)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", s)


def shell(lang: str) -> tuple[str, str]:
    """Head with navigation, and foot, of a page of the site, with paths that work one folder deeper."""
    page = (DOCS / LANGS[lang] / "getting-started.html").read_text(encoding="utf-8")
    head, foot = page[:page.index("<main")], page[page.index("</main>") + len("</main>"):]

    def deeper(m):
        url = m.group(2)
        return m.group(0) if re.match(r"(/|#|[a-z]+:)", url) else f'{m.group(1)}="../{url}"'
    head = re.sub(r'\b(href|src)="([^"]*)"', deeper, head)
    return head, foot


def head_for(lang: str, base: str, name: str, title: str, description: str, guide: str) -> str:
    """The head of a page of the guide. guide: the word for the guide in this language, for the path of crumbs."""
    head = base
    description = seo_site.clip(description)
    head = re.sub(r"<title>.*?</title>", f"<title>{html.escape(title)} · KORA Framework</title>", head, count=1, flags=re.S)
    head = re.sub(r'<meta name="description" content="[^"]*">', f'<meta name="description" content="{html.escape(description)}">', head, count=1)
    head = re.sub(r'<link rel="canonical" href="[^"]*">', f'<link rel="canonical" href="{SITE}/{LANGS[lang]}guide/{name}">', head, count=1)
    for code, where in (("en", f"{SITE}/guide/{name}"), ("de", f"{SITE}/de/guide/{name}"), ("x-default", f"{SITE}/guide/{name}")):
        head = re.sub(rf'<link rel="alternate" hreflang="{code}" href="[^"]*">', f'<link rel="alternate" hreflang="{code}" href="{where}">', head, count=1)
    other = "../de/guide/" if lang == "en" else "../../guide/"       # the language switch leads to the same page
    head = re.sub(r'<a href="[^"]*" class="lang">(DE|EN)</a>', lambda m: f'<a href="{other}{name}" class="lang">{m.group(1)}</a>', head, count=1)
    path = "guide/" + (name or "index.html")
    here = seo_site.urls(path)[lang]
    crumbs = [seo_site.home(lang), (guide, seo_site.urls("guide/index.html")[lang])] + ([(title, here)] if name else [])
    full = html.unescape(re.search(r"<title>(.*?)</title>", head, flags=re.S).group(1))
    return seo_site.put(head, seo_site.block(lang, path, full, description, "article", crumbs))


def section(sec: dict) -> str:
    out = [f"<h2>{text(sec['h'])}</h2>"]
    out += [f"<p>{text(p)}</p>" for p in sec.get("p") or []]
    if sec.get("list"):
        out.append("<ul>" + "".join(f"<li>{text(x)}</li>" for x in sec["list"]) + "</ul>")
    if sec.get("code"):
        out.append(f'<pre class="code">{html.escape(sec["code"].rstrip(), quote=False)}</pre>')
    return "\n".join(out)


def demo_link(page: dict) -> str:
    shot = page["shot"]
    more = f"&{shot['query']}" if shot.get("query") else ""              # e.g. a list that opens at once
    return f"../demo.html?user={shot['user']}{more}#/{shot['route']}"


def one(lang: str, data: dict, i: int, base: str, foot: str) -> str:
    pages, lab = data["pages"], data["labels"][lang]
    page, t = pages[i], pages[i][lang]
    name = page["slug"] + ".html"
    body = [f'<main class="doc guide">',
            f'<div class="eyebrow"><a href="./">{text(lab["guide"])}</a></div>',
            f"<h1>{text(t['title'])}</h1>",
            f'<p class="lead">{text(t["lead"])}</p>']
    if page.get("shot"):
        body.append(f'<figure class="shot"><a href="{demo_link(page)}"><img src="{ASSETS[lang]}guide/{page["slug"]}-{lang}.webp" '
                    f'alt="{html.escape(t["alt"])}"></a>'
                    f'<figcaption><a href="{demo_link(page)}">{text(lab["demo"])} →</a></figcaption></figure>')
    if t.get("note"):
        body.append(f'<p class="note">{text(t["note"])}</p>')
    body += [section(s) for s in t["sections"]]
    body.append(f'<p class="more">{text(lab["more"])}: <a href="{REPO}{page["ref"]}">README</a></p>' if page["ref"].startswith("#") else
                f'<p class="more"><a href="{REPO}{page["ref"]}">{text(lab["spec"])} →</a></p>')
    prev, nxt = (pages[i - 1] if i else None), (pages[i + 1] if i + 1 < len(pages) else None)
    body.append('<div class="pager">'
                + (f'<a href="{prev["slug"]}.html"><small>← {text(lab["prev"])}</small>{text(prev[lang]["title"])}</a>' if prev else "<span></span>")
                + f'<a href="./"><small>{text(lab["guide"])}</small>{text(lab["home"])}</a>'
                + (f'<a href="{nxt["slug"]}.html"><small>{text(lab["next"])} →</small>{text(nxt[lang]["title"])}</a>' if nxt else "<span></span>")
                + "</div>")
    body.append("</main>")
    return head_for(lang, base, name, t["title"], t["lead"], lab["guide"]) + "\n".join(body) + foot


def index(lang: str, data: dict, base: str, foot: str) -> str:
    lab = data["labels"][lang]
    def card(p):
        img = f'<img src="{ASSETS[lang]}guide/{p["slug"]}-{lang}.webp" alt="" loading="lazy">' if p.get("shot") else ""
        return f'<a class="guide-card" href="{p["slug"]}.html">{img}<b>{text(p[lang]["title"])}</b><span>{text(p[lang]["short"])}</span></a>'
    cards = "".join(card(p) for p in data["pages"] if p.get("group") != "standards")
    open_ = "".join(card(p) for p in data["pages"] if p.get("group") == "standards")
    body = (f'<main class="doc guide">\n<div class="eyebrow">{text(lab["guide"])}</div>\n<h1>{text(lab["intro_title"])}</h1>\n'
            f'<p class="lead">{text(lab["intro"])}</p>\n<div class="guide-grid">{cards}</div>\n<p class="note">{text(lab["intro_note"])}</p>\n'
            f'<h2>{text(lab["standards"])}</h2>\n<p>{text(lab["standards_intro"])}</p>\n<div class="guide-grid">{open_}</div>\n</main>')
    return head_for(lang, base, "", lab["intro_title"], lab["intro"], lab["guide"]) + body + foot


def pages_of(lang: str, data: dict) -> dict[str, str]:
    base, foot = shell(lang)
    out = {"index.html": index(lang, data, base, foot)}
    for i, page in enumerate(data["pages"]):
        out[page["slug"] + ".html"] = one(lang, data, i, base, foot)
    return out


def build() -> None:
    data = load()
    for lang, folder in LANGS.items():
        target = DOCS / folder / "guide"
        target.mkdir(parents=True, exist_ok=True)
        wanted = pages_of(lang, data)
        for old in target.glob("*.html"):
            if old.name not in wanted:
                old.unlink()
        for name, content in wanted.items():
            (target / name).write_text(content, encoding="utf-8")
    print(f"built {len(data['pages']) + 1} pages in docs/guide/ and docs/de/guide/")


def chrome() -> str:
    asked = os.environ.get("CHROME")
    found = asked or next((shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome", "chrome") if shutil.which(n)), None)
    if not found:
        cache = sorted(Path.home().glob(".cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell"))
        found = str(cache[-1]) if cache else None
    if not found:
        sys.exit("No Chrome found. Set CHROME to the path of a Chrome or Chromium binary.")
    return found


def shots() -> None:
    from PIL import Image                                # only this command needs Pillow
    data, browser = load(), chrome()
    out = DOCS / "assets" / "guide"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        for page in [p for p in data["pages"] if p.get("shot")]:
            shot = page["shot"]
            w, h = shot["size"]
            for lang, folder in LANGS.items():
                url = (DOCS / folder / "demo.html").as_uri() + f"?user={shot['user']}&theme=dark&shot=1&at={shot.get('at', 0)}" + (f"&{shot['query']}" if shot.get("query") else "") + f"#/{shot['route']}"
                png = Path(tmp) / f"{page['slug']}-{lang}.png"
                subprocess.run([browser, "--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=1", f"--window-size={w},{h}",  # nosec B603
                                "--virtual-time-budget=5000", f"--screenshot={png}", url], check=True, capture_output=True, timeout=120)
                im = Image.open(png).convert("RGB")
                if shot.get("crop"):
                    im = im.crop(tuple(shot["crop"]))
                im.save(out / f"{page['slug']}-{lang}.webp", "WEBP", quality=84, method=6)
    print(f"took {2 * len([p for p in data['pages'] if p.get('shot')])} screenshots into docs/assets/guide/")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("what", choices=["build", "shots"])
    {"build": build, "shots": shots}[ap.parse_args().what]()
