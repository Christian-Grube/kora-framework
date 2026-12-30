"""What search engines and link previews read from the website: one place for titles, descriptions and tags.

    python tools/seo_site.py apply      # writes the tags into the pages, and docs/sitemap.xml
    python tools/seo_site.py images     # draws the preview card and the icons (needs Chrome and Pillow)
    python tools/seo_site.py check      # says what a page lacks; the tests run the same check
    python tools/seo_site.py urls       # the addresses of the sitemap, one per line (for IndexNow or a console)

Each page carries the tags between two marks, so `apply` can be run again and again. The guide and the demo are
written by their own tools (guide_site.py, demo_site.py); both take their tags from here.
"""
import argparse
import html
import json
import re
import shutil
import subprocess  # nosec B404 - runs the local browser for the pictures, with a fixed list of arguments
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SITE = "https://kora-framework.dev"
REPO = "https://github.com/Christian-Grube/kora-framework"
NAME = "KORA Framework"
AUTHOR = "Christian Grube"
START, END = "<!-- seo -->", "<!-- /seo -->"
LOCALE = {"en": "en_US", "de": "de_DE"}
TITLE_MAX, ABOUT_MIN, ABOUT_MAX = 65, 50, 160

# The pages written by hand. `path` is the English file; the German one lies under de/ with the same name.
PAGES = [
    {"path": "index.html", "kind": "home",
     "title": {"en": "KORA Framework · The open framework for governed AI agents",
               "de": "KORA Framework · Offenes Framework für kontrollierte KI-Agenten"},
     "about": {"en": "KORA Framework runs AI agents like a well-run company: one orchestrator, many workers, skills with their own "
                     "model and rights, human approval. Open source.",
               "de": "KORA Framework führt KI-Agenten wie ein gut geführtes Unternehmen: ein Orchestrator, viele Worker, Skills mit "
                     "eigenen Rechten, Freigabe durch Menschen."}},
    {"path": "concept.html", "kind": "article", "crumb": {"en": "Concept", "de": "Konzept"},
     "title": {"en": "KORA Framework concept: orchestrating AI agents in a company",
               "de": "KORA Framework · Konzept: KI-Agenten im Unternehmen orchestrieren"},
     "about": {"en": "The concept in full: orchestrator, job queue, elastic worker pool, skills with model and permissions, shared "
                     "knowledge, approval gate, scaling and deployment.",
               "de": "Das Konzept im Ganzen: Orchestrator, Job-Warteschlange, elastischer Worker-Pool, Skills mit Modell und Rechten, "
                     "gemeinsames Wissen, Freigabe, Skalierung."}},
    {"path": "getting-started.html", "kind": "article", "crumb": {"en": "Get started", "de": "Loslegen"},
     "title": {"en": "Get started with KORA Framework: install, connect, add skills",
               "de": "KORA Framework einrichten: installieren, anbinden, Skills bauen"},
     "about": {"en": "How to install KORA Framework, connect your systems, write skills, set permissions and single sign-on, and run a first "
                     "pilot in your company.",
               "de": "So installieren Sie KORA Framework, binden Ihre Systeme an, schreiben Skills, regeln Rechte und Single Sign-on und starten "
                     "einen ersten Piloten."}},
    {"path": "feasibility-check.html", "kind": "article", "crumb": {"en": "Feasibility check", "de": "Machbarkeitscheck"},
     "title": {"en": "Feasibility check: can your company run KORA Framework?",
               "de": "Machbarkeitscheck: KI-Agenten mit KORA Framework im Unternehmen"},
     "about": {"en": "A step-by-step feasibility check for a person or an AI assistant: what KORA needs, how to verify each point, "
                     "fallbacks, and a ready-to-use prompt.",
               "de": "Ein Machbarkeitscheck in Schritten, für Menschen oder einen KI-Assistenten: was KORA braucht, wie Sie jeden "
                     "Punkt prüfen, Ausweichlösungen, fertiger Prompt."}},
    {"path": "faq.html", "kind": "faq", "crumb": {"en": "FAQ", "de": "FAQ"},
     "title": {"en": "KORA Framework FAQ: models, data, security, cost and status",
               "de": "KORA Framework FAQ: Modelle, Daten, Sicherheit, Kosten, Stand"},
     "about": {"en": "Short answers about KORA Framework: what it is, which models it runs on, what it stores, how it handles "
                     "manipulated text, what it costs and what is open.",
               "de": "Kurze Antworten zu KORA Framework: was es ist, mit welchen Modellen es läuft, was es speichert, wie es mit "
                     "manipulierten Texten umgeht, was es kostet."}},
]
LEGAL = ["impressum.html", "privacy.html", "de/impressum.html", "de/datenschutz.html", "404.html"]     # not for the index: icons only
ICONS = ('<link rel="icon" href="/favicon.ico" sizes="48x48">\n<link rel="icon" href="/favicon.svg" type="image/svg+xml">\n'
         '<link rel="apple-touch-icon" href="/apple-touch-icon.png">\n<link rel="manifest" href="/site.webmanifest">\n'
         '<meta name="theme-color" content="#0b1020">')
FAVICON = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#0b1020"/>'
           '<circle cx="16" cy="16" r="6" fill="#38e8ff"/><circle cx="16" cy="16" r="11" fill="none" stroke="#8b5cf6" stroke-width="2"/></svg>\n')
CARD = {"en": ("Run AI agents like a well-run company.", "KORA Framework · The open framework for governed AI agents"),
        "de": ("KI-Agenten führen wie ein gut geführtes Unternehmen.", "KORA Framework · Das offene Framework für kontrollierte KI-Agenten")}


def version() -> tuple[str, str]:
    data = json.loads((DOCS / "version.json").read_text())
    return data["version"], data["released"]


def clip(text: str, most: int = ABOUT_MAX) -> str:
    """A description that fits: whole sentences if they do, else cut at a word."""
    text = re.sub(r"[*`]", "", " ".join(text.split()))
    if len(text) <= most:
        return text
    out = ""
    for sentence in re.split(r"(?<=[.!?]) ", text):
        if len(out) + len(sentence) + 1 > most:
            break
        out = (out + " " + sentence).strip()
    if len(out) >= ABOUT_MIN:
        return out
    return text[:most - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def urls(path: str) -> dict[str, str]:
    """The address of a page in each language; `path` as under docs/, English."""
    tail = "" if path == "index.html" else path[:-len("index.html")] if path.endswith("/index.html") else path
    return {"en": f"{SITE}/{tail}", "de": f"{SITE}/de/{tail}"}


def questions(page: str) -> list[tuple[str, str]]:
    """The questions of a page of questions with their answers as plain text: every h3 and what follows it up to the next heading."""
    main = page[page.index("<main"):page.index("</main>")]
    out = []
    for m in re.finditer(r"<h3[^>]*>(.*?)</h3>(.*?)(?=<h[23][ >]|$)", main, flags=re.S):
        plain = lambda s: html.unescape(" ".join(re.sub(r"<[^>]+>", " ", s).split()))  # noqa: E731
        out.append((plain(m.group(1)), re.sub(r" ([.,;:)])", r"\1", plain(m.group(2))).replace("( ", "(")))
    return out


def block(lang: str, path: str, title: str, about: str, kind: str = "article", crumbs: list[tuple[str, str]] | None = None,
          data: bool = True, icons: bool = True) -> str:
    """The tags of one page. crumbs: (name, address) from the start page down to this page. data=False leaves out
    the structured data, for a page whose content security policy allows no inline script."""
    e = lambda s: html.escape(s, quote=True)  # noqa: E731
    here, ver = urls(path), version()
    other = "de" if lang == "en" else "en"
    image = f"{SITE}/assets/social-{lang}.jpg"
    out = [START,
           f'<meta property="og:type" content="{"website" if kind == "home" else "article"}">',
           f'<meta property="og:site_name" content="{NAME}">',
           f'<meta property="og:title" content="{e(title)}">',
           f'<meta property="og:description" content="{e(about)}">',
           f'<meta property="og:url" content="{here[lang]}">',
           f'<meta property="og:image" content="{image}">',
           '<meta property="og:image:width" content="1200">', '<meta property="og:image:height" content="630">',
           f'<meta property="og:image:alt" content="{e(CARD[lang][0])}">',
           f'<meta property="og:locale" content="{LOCALE[lang]}">', f'<meta property="og:locale:alternate" content="{LOCALE[other]}">',
           '<meta name="twitter:card" content="summary_large_image">',
           f'<meta name="twitter:title" content="{e(title)}">', f'<meta name="twitter:description" content="{e(about)}">',
           f'<meta name="twitter:image" content="{image}">',
           f'<meta name="author" content="{AUTHOR}">']
    if icons:
        out.append(ICONS)
    if data:
        person = {"@type": "Person", "name": AUTHOR, "url": SITE + "/"}
        if kind == "home":
            graph = [
                {"@type": "WebSite", "@id": SITE + "/#site", "name": NAME, "alternateName": "KORA", "url": SITE + "/", "inLanguage": ["en", "de"]},
                {"@type": "SoftwareApplication", "@id": SITE + "/#software", "name": NAME,
                 "alternateName": "Knowledge-Orchestrated Runtime for Agents", "description": about, "url": here[lang],
                 "applicationCategory": "DeveloperApplication", "operatingSystem": "Linux, macOS, Windows", "softwareVersion": ver[0],
                 "dateModified": ver[1], "license": "https://www.apache.org/licenses/LICENSE-2.0", "isAccessibleForFree": True,
                 "offers": {"@type": "Offer", "price": "0", "priceCurrency": "EUR"}, "author": person, "image": image},
                {"@type": "SoftwareSourceCode", "name": NAME, "codeRepository": REPO, "programmingLanguage": "Python",
                 "license": "https://www.apache.org/licenses/LICENSE-2.0", "author": person},
            ]
        else:
            graph = [{"@type": "TechArticle", "headline": title, "description": about, "url": here[lang], "inLanguage": lang,
                      "dateModified": ver[1], "author": person, "image": image,
                      "isPartOf": {"@id": SITE + "/#site"}, "about": {"@id": SITE + "/#software"}}]
            if kind == "faq":
                graph[0] = {"@type": "FAQPage", "name": title, "description": about, "url": here[lang], "inLanguage": lang,
                            "dateModified": ver[1], "isPartOf": {"@id": SITE + "/#site"}, "about": {"@id": SITE + "/#software"},
                            "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in questions((DOCS / ("" if lang == "en" else "de/") / path).read_text(encoding="utf-8"))]}
            if crumbs:
                graph.append({"@type": "BreadcrumbList", "itemListElement": [
                    {"@type": "ListItem", "position": i + 1, "name": name, "item": where} for i, (name, where) in enumerate(crumbs)]})
        text = json.dumps({"@context": "https://schema.org", "@graph": graph}, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
        out.append(f'<script type="application/ld+json">{text}</script>')
    out.append(END)
    return "\n".join(out)


def strip(head: str) -> str:
    """A page without the tags this tool writes, old ones by hand included."""
    head = re.sub(re.escape(START) + r".*?" + re.escape(END) + r"\n?", "", head, flags=re.S)
    head = re.sub(r'<meta (?:property="og:|name="twitter:)[^>]*>\n?', "", head)
    head = re.sub(r'<link rel="icon" href="data:[^>]*>\n?', "", head)
    return re.sub(r'<script type="application/ld\+json">.*?</script>\n?', "", head, flags=re.S)


def put(page: str, tags: str) -> str:
    cut = page.index("</head>")
    return strip(page[:cut]) + tags + "\n" + page[cut:]


def basics(page: str, lang: str, path: str, title: str, about: str) -> str:
    here = urls(path)
    page = re.sub(r"<title>.*?</title>", lambda m: f"<title>{html.escape(title, quote=False)}</title>", page, count=1, flags=re.S)
    page = re.sub(r'<meta name="description" content="[^"]*">', lambda m: f'<meta name="description" content="{html.escape(about)}">', page, count=1)
    page = re.sub(r'<link rel="canonical" href="[^"]*">', f'<link rel="canonical" href="{here[lang]}">', page, count=1)
    page = re.sub(r'<link rel="alternate" hreflang="[^"]*" href="[^"]*">\n?', "", page)
    langs = "".join(f'<link rel="alternate" hreflang="{code}" href="{where}">\n' for code, where in (("en", here["en"]), ("de", here["de"]), ("x-default", here["en"])))
    return page.replace("</head>", langs + "</head>", 1)


def home(lang: str) -> tuple[str, str]:
    return ("KORA", urls("index.html")[lang])


def apply() -> None:
    for spec in PAGES:
        for lang, folder in (("en", ""), ("de", "de/")):
            file = DOCS / folder / spec["path"]
            page = basics(file.read_text(encoding="utf-8"), lang, spec["path"], spec["title"][lang], spec["about"][lang])
            crumbs = None if spec["kind"] == "home" else [home(lang), (spec["crumb"][lang], urls(spec["path"])[lang])]
            file.write_text(put(page, block(lang, spec["path"], spec["title"][lang], spec["about"][lang], spec["kind"], crumbs)), encoding="utf-8")
    for name in LEGAL:
        file = DOCS / name
        file.write_text(put(file.read_text(encoding="utf-8"), START + "\n" + ICONS + "\n" + END), encoding="utf-8")
    (DOCS / "favicon.svg").write_text(FAVICON, encoding="utf-8")
    (DOCS / "site.webmanifest").write_text(json.dumps({
        "name": NAME, "short_name": "KORA", "start_url": "/", "display": "browser", "background_color": "#0b1020", "theme_color": "#0b1020",
        "icons": [{"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"}, {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"}],
    }, indent=1) + "\n", encoding="utf-8")
    (DOCS / "sitemap.xml").write_text(sitemap(), encoding="utf-8")
    print(f"tags in {2 * len(PAGES) + len(LEGAL)} pages, sitemap with {len(listed())} addresses")


def listed() -> list[str]:
    """Every page that belongs in the index, as its English path under docs/."""
    paths = [p["path"] for p in PAGES] + ["demo.html"]
    paths += sorted(str(p.relative_to(DOCS)) for p in (DOCS / "guide").glob("*.html"))
    return paths


def sitemap() -> str:
    day = version()[1]
    rows = ['<?xml version="1.0" encoding="UTF-8"?>',
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" xmlns:xhtml="http://www.w3.org/1999/xhtml">']
    for path in listed():
        here = urls(path)
        links = "".join(f'<xhtml:link rel="alternate" hreflang="{code}" href="{where}"/>' for code, where in (("en", here["en"]), ("de", here["de"]), ("x-default", here["en"])))
        for lang in ("en", "de"):
            rows.append(f"  <url><loc>{here[lang]}</loc><lastmod>{day}</lastmod>{links}</url>")
    for name, de in (("kora-concept.pdf", "de/kora-konzept.pdf"),):
        rows += [f"  <url><loc>{SITE}/{name}</loc><lastmod>{day}</lastmod></url>", f"  <url><loc>{SITE}/{de}</loc><lastmod>{day}</lastmod></url>"]
    rows.append(f"  <url><loc>{SITE}/llms.txt</loc><lastmod>{day}</lastmod></url>")
    return "\n".join(rows) + "\n</urlset>\n"


def check() -> list[str]:
    """What is wrong with the pages for the index; empty when nothing is."""
    wrong, titles, abouts = [], {}, {}
    for path in listed():
        for lang, folder in (("en", ""), ("de", "de/")):
            name = folder + path
            page = (DOCS / name).read_text(encoding="utf-8")
            head = page[:page.index("</head>")]
            title = re.search(r"<title>(.*?)</title>", head, flags=re.S)
            about = re.search(r'<meta name="description" content="([^"]*)">', head)
            title, about = html.unescape(title.group(1)) if title else "", html.unescape(about.group(1)) if about else ""
            here = urls(path)
            if not 10 <= len(title) <= TITLE_MAX:
                wrong.append(f"{name}: title has {len(title)} characters")
            if not ABOUT_MIN <= len(about) <= ABOUT_MAX:
                wrong.append(f"{name}: description has {len(about)} characters")
            for seen, value, what in ((titles, title, "title"), (abouts, about, "description")):
                if value in seen:
                    wrong.append(f"{name}: same {what} as {seen[value]}")
                seen[value] = name
            if f'<link rel="canonical" href="{here[lang]}">' not in head:
                wrong.append(f"{name}: canonical is not {here[lang]}")
            for code, where in (("en", here["en"]), ("de", here["de"]), ("x-default", here["en"])):
                if f'<link rel="alternate" hreflang="{code}" href="{where}">' not in head:
                    wrong.append(f"{name}: hreflang {code} is missing")
            for tag in ('property="og:title"', 'property="og:description"', 'property="og:image"', 'property="og:url"', 'name="twitter:card"', 'rel="icon"'):
                if head.count(tag) < 1 or head.count(tag) > 2:
                    wrong.append(f"{name}: {tag} appears {head.count(tag)} times")
            if "noindex" in head:
                wrong.append(f"{name}: is in the sitemap and says noindex")
            if len(re.findall(r"<h1[ >]", page)) > 1:
                wrong.append(f"{name}: more than one h1")
            for found in re.findall(r'<script type="application/ld\+json">(.*?)</script>', head, flags=re.S):
                json.loads(found.replace("<\\/", "</"))
            for img in re.findall(r"<img [^>]*>", page):
                if "alt=" not in img:
                    wrong.append(f"{name}: picture without alt")
    site = (DOCS / "sitemap.xml").read_text(encoding="utf-8")
    if site != sitemap():
        wrong.append("sitemap.xml is not the one `apply` writes")
    for file in ("favicon.svg", "favicon.ico", "apple-touch-icon.png", "icon-192.png", "icon-512.png", "site.webmanifest",
                 "assets/social-en.jpg", "assets/social-de.jpg", "robots.txt"):
        if not (DOCS / file).exists():
            wrong.append(f"{file} is missing")
    return wrong


def chrome() -> str:
    import os
    found = os.environ.get("CHROME") or next((shutil.which(n) for n in ("chromium", "chromium-browser", "google-chrome", "chrome") if shutil.which(n)), None)
    if not found:
        cache = sorted(Path.home().glob(".cache/ms-playwright/chromium_headless_shell-*/*/chrome-headless-shell"))
        found = str(cache[-1]) if cache else None
    if not found:
        sys.exit("No Chrome found. Set CHROME to the path of a Chrome or Chromium binary.")
    return found


def images() -> None:
    from PIL import Image                                # only this command needs Pillow
    browser = chrome()

    def shot(page: Path, size: tuple[int, int], png: Path) -> "Image.Image":
        subprocess.run([browser, "--no-sandbox", "--hide-scrollbars", "--force-device-scale-factor=1", f"--window-size={size[0]},{size[1]}",  # nosec B603
                        "--virtual-time-budget=4000", "--default-background-color=00000000", f"--screenshot={png}", page.as_uri()],
                       check=True, capture_output=True, timeout=120)
        return Image.open(png)

    with tempfile.TemporaryDirectory(dir=DOCS) as tmp:   # beside the assets, so the card finds fonts and picture
        tmp = Path(tmp)
        for lang, (line, sub) in CARD.items():
            (tmp / "card.html").write_text(f"""<!DOCTYPE html><html lang="{lang}"><meta charset="utf-8"><link rel="stylesheet" href="../assets/fonts.css">
<style>html,body{{margin:0;width:1200px;height:630px;background:#0b1020;overflow:hidden;font-family:Inter,sans-serif;color:#eef1ff}}
.bg{{position:absolute;right:-60px;top:0;height:630px;width:auto;opacity:.9}}
.shade{{position:absolute;inset:0;background:linear-gradient(90deg,#0b1020 0%,#0b1020 46%,rgba(11,16,32,.55) 68%,rgba(11,16,32,0) 100%)}}
.t{{position:absolute;left:72px;top:70px;width:640px}}
.logo{{font:700 34px 'Space Grotesk',Inter,sans-serif;letter-spacing:.06em}}.logo span{{color:#38e8ff}}
h1{{font:700 56px/1.08 'Space Grotesk',Inter,sans-serif;margin:52px 0 22px}}
p{{font:500 25px/1.4 Inter,sans-serif;color:#b9c1e4;margin:0}}
.u{{position:absolute;left:72px;bottom:60px;font:600 22px 'JetBrains Mono',monospace;color:#38e8ff}}</style>
<img class="bg" src="../assets/hero.webp" alt=""><div class="shade"></div>
<div class="t"><div class="logo">KORA<span>.</span></div><h1>{html.escape(line)}</h1><p>{html.escape(sub)}</p></div>
<div class="u">kora-framework.dev</div></html>""", encoding="utf-8")
            shot(tmp / "card.html", (1200, 630), tmp / "card.png").convert("RGB").save(DOCS / "assets" / f"social-{lang}.jpg", "JPEG", quality=88, optimize=True)
        (tmp / "icon.html").write_text('<!DOCTYPE html><style>html,body{margin:0;background:transparent}svg{display:block;width:512px;height:512px}</style>' + FAVICON, encoding="utf-8")
        icon = shot(tmp / "icon.html", (512, 512), tmp / "icon.png").convert("RGBA")
        icon.save(DOCS / "icon-512.png")
        icon.resize((192, 192), Image.LANCZOS).save(DOCS / "icon-192.png")
        flat = Image.new("RGBA", icon.size, "#0b1020")
        flat.alpha_composite(icon)
        flat.convert("RGB").resize((180, 180), Image.LANCZOS).save(DOCS / "apple-touch-icon.png")
        icon.save(DOCS / "favicon.ico", sizes=[(16, 16), (32, 32), (48, 48)])
    print("drew the preview cards and the icons")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("what", choices=["apply", "images", "check", "urls"])
    what = ap.parse_args().what
    if what == "check":
        found = check()
        print("\n".join(found) or "nothing to correct")
        sys.exit(1 if found else 0)
    elif what == "urls":
        print("\n".join(urls(p)[lang] for p in listed() for lang in ("en", "de")))
    else:
        {"apply": apply, "images": images}[what]()
