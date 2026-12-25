"""What search engines and link previews read from the website comes from one tool and is complete on every page."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
spec = importlib.util.spec_from_file_location("seo_site", ROOT / "tools" / "seo_site.py")
seo_site = importlib.util.module_from_spec(spec)
spec.loader.exec_module(seo_site)


def test_every_page_for_the_index_is_complete():
    """After a change run: python tools/seo_site.py apply   (it says what is wrong with: check)"""
    assert seo_site.check() == []


def test_applying_again_changes_nothing():
    for spec_ in seo_site.PAGES:
        for lang, folder in (("en", ""), ("de", "de/")):
            page = (seo_site.DOCS / folder / spec_["path"]).read_text(encoding="utf-8")
            again = seo_site.basics(page, lang, spec_["path"], spec_["title"][lang], spec_["about"][lang])
            crumbs = None if spec_["kind"] == "home" else [seo_site.home(lang), (spec_["crumb"][lang], seo_site.urls(spec_["path"])[lang])]
            assert seo_site.put(again, seo_site.block(lang, spec_["path"], spec_["title"][lang], spec_["about"][lang], spec_["kind"], crumbs)) == page


def test_a_description_is_cut_at_a_sentence_or_a_word():
    assert seo_site.clip("One. Two.") == "One. Two."
    long = "The first sentence says enough about the page to stand alone here. " + "More words follow it. " * 10
    assert seo_site.clip(long) == "The first sentence says enough about the page to stand alone here. More words follow it. More words follow it. More words follow it. More words follow it."
    assert seo_site.clip("word " * 60).endswith("…") and len(seo_site.clip("word " * 60)) <= 160
    assert seo_site.clip("**Bold** and `code`") == "Bold and code"


def test_pages_that_stay_out_of_the_index_are_not_in_the_sitemap():
    site = (seo_site.DOCS / "sitemap.xml").read_text()
    for name in seo_site.LEGAL:
        assert f"/{name}</loc>" not in site and "noindex" in (seo_site.DOCS / name).read_text()
