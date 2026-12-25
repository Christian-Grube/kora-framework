"""The guide on the website is written from one file, in two languages, with screenshots of the demo."""
import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
spec = importlib.util.spec_from_file_location("guide_site", ROOT / "tools" / "guide_site.py")
guide_site = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guide_site)
DATA = guide_site.load()


def test_the_pages_on_the_website_are_the_ones_the_source_gives():
    """After a change in tools/inhalt/guide.yaml run: python tools/guide_site.py build"""
    for lang, folder in guide_site.LANGS.items():
        wanted = guide_site.pages_of(lang, DATA)
        have = {p.name: p.read_text(encoding="utf-8") for p in (DOCS / folder / "guide").glob("*.html")}
        assert set(have) == set(wanted)
        for name, content in wanted.items():
            assert have[name] == content, f"{folder}guide/{name}"


def test_every_function_is_described_in_both_languages_with_a_screenshot():
    assert len(DATA["pages"]) >= 10 and len({p["slug"] for p in DATA["pages"]}) == len(DATA["pages"])
    for page in DATA["pages"]:
        for lang in guide_site.LANGS:
            t = page[lang]
            assert t["title"] and t["short"] and t["lead"] and len(t["sections"]) >= 2, (page["slug"], lang)
            if page.get("group") == "standards":                # a specification has no page in the dashboard
                continue
            assert t["alt"] and (DOCS / "assets" / "guide" / f"{page['slug']}-{lang}.webp").stat().st_size > 5000
        assert [s.keys() for s in page["en"]["sections"]] == [s.keys() for s in page["de"]["sections"]], page["slug"]


def test_links_of_the_guide_lead_somewhere():
    readme = (ROOT / "README.md").read_text(encoding="utf-8").lower()
    anchors = {re.sub(r"[^a-z0-9 \-]", "", h).replace(" ", "-") for h in re.findall(r"^#+ (.+)$", readme, flags=re.M)}
    for page in DATA["pages"]:
        if page["ref"].startswith("#"):
            assert page["ref"].lstrip("#") in anchors, page["ref"]
        else:
            assert (ROOT / page["ref"].removeprefix("/blob/main/")).is_file(), page["ref"]
    for lang, folder in guide_site.LANGS.items():
        base = DOCS / folder / "guide"
        for file in base.glob("*.html"):
            for url in re.findall(r'(?:href|src)="([^"]+)"', file.read_text(encoding="utf-8")):
                if re.match(r"(/|#|[a-z]+:)", url):
                    continue
                target = (base / url.split("#")[0].split("?")[0]).resolve()
                assert (target / "index.html" if target.is_dir() else target).exists(), f"{file.name}: {url}"
        for name in ("index.html", "getting-started.html", "concept.html"):          # the site leads to the guide
            assert 'href="guide/"' in (DOCS / folder / name).read_text(encoding="utf-8"), name


def test_the_sitemap_lists_the_guide():
    sitemap = (DOCS / "sitemap.xml").read_text()
    for folder in guide_site.LANGS.values():
        assert f"<loc>{guide_site.SITE}/{folder}guide/</loc>" in sitemap
        for page in DATA["pages"]:
            assert f"<loc>{guide_site.SITE}/{folder}guide/{page['slug']}.html</loc>" in sitemap
