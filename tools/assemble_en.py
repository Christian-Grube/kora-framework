import re, sys
from pathlib import Path
sys.path.insert(0, "tools"); import figures
D = Path("docs"); I = Path("tools/inhalt")
def r(s, a, b, n=1):
    assert s.count(a) == n, (a[:80], s.count(a)); return s.replace(a, b)
arch = figures.architektur("en"); ba = figures.vorher_nachher("en")
fig_ba = f'<figure class="figure">{ba}<figcaption>Figure 1. From one agent per use case to skills on a shared platform.</figcaption></figure>'
fig_arch = f'<figure class="figure">{arch}<figcaption>Figure 2. Architecture: one brain, many hands. The orchestrator plans, the pool works, the gate decides what leaves.</figcaption></figure>'

# concept
s = (D/"concept.html").read_text()
a = s.index("<h2>2. The problem</h2>"); b = s.index("<h2>3. Design principles</h2>")
s = s[:a] + "<h2>2. The problem</h2>\n" + (I/"problem-en.html").read_text().replace("FIGURE_BEFORE_AFTER", fig_ba) + "\n" + s[b:]
a = s.index('<figure class="figure"><svg viewBox="0 0 1000 380"'); b = s.index("</figure>", a) + 9
s = s[:a] + fig_arch + s[b:]
s = r(s, "<h2>10. Glossary</h2>", "<h2>11. Glossary</h2>")
s = r(s, "<h2>9. Roadmap</h2>", (I/"access-en.html").read_text().replace("<h2>9. Identity", '<h2 id="access">9. Identity') + "\n<h2>10. Roadmap</h2>")
s = r(s, "<li>Roadmap</li><li>Glossary</li>", "<li>Identity, access and integration</li><li>Roadmap</li><li>Glossary</li>")
(D/"concept.html").write_text(s)

# index
s = (D/"index.html").read_text()
a = s.index('<section id="problem">'); b = s.index("</div></section>", a)
s = s[:b] + f'  <figure class="figure" style="margin-top:40px">{ba}<figcaption>Every new use case becomes a new agent, with copied knowledge, its own keys and a fixed model. KORA turns them into skills on one platform.</figcaption></figure>\n' + s[b:]
# demo: move right after problem, larger
a = s.index('<section id="demo">'); b = s.index("</div></section>", a) + len("</div></section>")
demo = s[a:b]; s = s[:a] + s[b:]
demo = demo.replace('height:720px', 'height:800px').replace('<div class="wrap">', '<div class="wrap wide">', 1)
demo = demo.replace('<p class="lead">', '<p class="lead"><b>Watch it ask three things at once: stock, August sales and a customer quote. Four workers run in parallel, each with its own model and rights.</b> ', 1)
a = s.index('<section id="how">'); s = s[:a] + demo + "\n\n" + s[a:]
a = s.index('<section id="knowledge">'); s = s[:a] + (I/"index-access-en.html").read_text() + "\n" + s[a:]
s = r(s, '<a href="#how">How it works</a><a href="#demo">Live demo</a>', '<a href="#demo">Live demo</a><a href="#how">How it works</a><a href="#access">Access</a>')
s = r(s, '<a href="feasibility-check.html">Feasibility check</a>', '<a href="feasibility-check.html">Feasibility check</a><a href="getting-started.html">Get started</a>')
(D/"index.html").write_text(s)

# getting started page from concept shell
c = (D/"concept.html").read_text()
head = c[:c.index("<main")]; foot = c[c.index("</main>")+7:]
head = head.replace("<title>The KORA concept · KORA Framework</title>", "<title>Get started · KORA Framework</title>")
head = re.sub(r'<meta name="description" content="[^"]*">', '<meta name="description" content="How to install KORA, connect your systems, write skills, set permissions and single sign-on, and run a first pilot in your company.">', head)
head = head.replace("https://kora-framework.dev/concept.html", "https://kora-framework.dev/getting-started.html").replace("https://kora-framework.dev/de/concept.html", "https://kora-framework.dev/de/getting-started.html").replace('href="de/concept.html" class="lang"', 'href="de/getting-started.html" class="lang"')
(D/"getting-started.html").write_text(head + (I/"getting-started-en.html").read_text() + foot)
for f in ("concept.html", "feasibility-check.html", "getting-started.html"):
    s = (D/f).read_text()
    if 'href="getting-started.html">Get started' not in s:
        s = r(s, '<a href="kora-concept.pdf">PDF</a>', '<a href="getting-started.html">Get started</a><a href="kora-concept.pdf">PDF</a>')
    (D/f).write_text(s)

css = (D/"assets/style.css").read_text()
if ".ablauf" not in css:
    css = css.replace(".print-only{display:none}", """.print-only{display:none}
.wrap.wide{max-width:1360px}
.ablauf{display:grid;gap:10px;margin-top:28px}
.schritt{display:grid;grid-template-columns:150px 1fr 1.3fr;gap:16px;align-items:center;border:1px solid var(--line);border-radius:14px;padding:14px 18px;background:var(--panel)}
.schritt .wer{font:600 14px var(--display)}.schritt .was{font-family:var(--mono);font-size:13px;color:var(--cyan)}
.schritt .erg{font-size:14px}.schritt .ja{color:#4ade80}.schritt .nein{color:#f87171}
@media (max-width:760px){.schritt{grid-template-columns:1fr}}
.hinweis{border:1px solid rgba(255,181,71,.4);background:rgba(255,181,71,.07);border-radius:12px;padding:14px 18px;margin:20px 0;font-size:15px}""")
    (D/"assets/style.css").write_text(css)
print("ok")
