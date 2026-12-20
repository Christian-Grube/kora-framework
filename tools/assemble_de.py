import re, sys
from pathlib import Path
sys.path.insert(0, "tools"); import figures
D = Path("docs/de"); I = Path("tools/inhalt")
def r(s, a, b, n=1):
    assert s.count(a) == n, (a[:80], s.count(a)); return s.replace(a, b)
arch = figures.architektur("de"); ba = figures.vorher_nachher("de")
fig_ba = f'<figure class="figure">{ba}<figcaption>Abbildung 1. Vom Agenten pro Anwendungsfall zu Skills auf einer gemeinsamen Plattform.</figcaption></figure>'
fig_arch = f'<figure class="figure">{arch}<figcaption>Abbildung 2. Architektur: ein Kopf, viele Hände. Der Orchestrator plant, der Pool arbeitet, das Approval Gate entscheidet, was hinausgeht.</figcaption></figure>'

s = (D/"concept.html").read_text()
a = s.index("<h2>2. Das Problem</h2>"); b = s.index("<h2>3. Gestaltungsprinzipien</h2>")
s = s[:a] + "<h2>2. Das Problem</h2>\n" + (I/"problem-de.html").read_text().replace("FIGURE_BEFORE_AFTER", fig_ba) + "\n" + s[b:]
a = s.index('<figure class="figure"><svg viewBox="0 0 1000 380"'); b = s.index("</figure>", a) + 9
s = s[:a] + fig_arch + s[b:]
s = r(s, "<h2>10. Glossar</h2>", "<h2>11. Glossar</h2>")
s = r(s, "<h2>9. Roadmap</h2>", (I/"access-de.html").read_text().replace("<h2>9. Identität", '<h2 id="access">9. Identität') + "\n<h2>10. Roadmap</h2>")
s = r(s, "<li>Roadmap</li><li>Glossar</li>", "<li>Identität, Zugriff und Anbindung</li><li>Roadmap</li><li>Glossar</li>")
(D/"concept.html").write_text(s)

s = (D/"index.html").read_text()
a = s.index('<section id="problem">'); b = s.index("</div></section>", a)
s = s[:b] + f'  <figure class="figure" style="margin-top:40px">{ba}<figcaption>Jeder neue Anwendungsfall wird zu einem neuen Agenten, mit kopiertem Wissen, eigenen Schlüsseln und festem Modell. KORA macht daraus Skills auf einer Plattform.</figcaption></figure>\n' + s[b:]
a = s.index('<section id="demo">'); b = s.index("</div></section>", a) + len("</div></section>")
demo = s[a:b]; s = s[:a] + s[b:]
demo = demo.replace('height:720px', 'height:800px').replace('<div class="wrap">', '<div class="wrap wide">', 1)
demo = demo.replace('<p class="lead">', '<p class="lead"><b>Sehen Sie zu, wie KORA drei Dinge auf einmal erledigt: Lagerbestand, Umsatz im August und ein Kundenangebot. Vier Worker laufen parallel, jeder mit eigenem Modell und eigenen Rechten.</b> ', 1)
a = s.index('<section id="problem">'); b = s.index("</div></section>", a) + len("</div></section>")
s = s[:b] + "\n\n" + (I/"index-insight-de.html").read_text() + "\n" + demo + s[b:]
a = s.index('<section id="knowledge">'); s = s[:a] + (I/"index-access-de.html").read_text() + "\n" + s[a:]
s = r(s, '<a href="#how">So funktioniert es</a><a href="#demo">Live-Demo</a>', '<a href="#demo">Live-Demo</a><a href="#how">So funktioniert es</a><a href="#access">Zugriff</a>')
s = s.replace('<a href="feasibility-check.html">Machbarkeitscheck</a>', '<a href="feasibility-check.html">Machbarkeitscheck</a><a href="getting-started.html">Loslegen</a>', 1)
(D/"index.html").write_text(s)

c = (D/"concept.html").read_text()
head = c[:c.index("<main")]; foot = c[c.index("</main>")+7:]
head = re.sub(r"<title>[^<]*</title>", "<title>Loslegen · KORA Framework</title>", head)
head = re.sub(r'<meta name="description" content="[^"]*">', '<meta name="description" content="So installieren Sie KORA, binden Ihre Systeme an, schreiben Skills, regeln Rechte und Single Sign-on und starten einen ersten Pilot in Ihrem Unternehmen.">', head)
head = head.replace("https://kora-framework.dev/de/concept.html", "https://kora-framework.dev/de/getting-started.html").replace("https://kora-framework.dev/concept.html", "https://kora-framework.dev/getting-started.html").replace('href="../concept.html" class="lang"', 'href="../getting-started.html" class="lang"')
(D/"getting-started.html").write_text(head + (I/"getting-started-de.html").read_text() + foot)
for f in ("concept.html", "feasibility-check.html", "getting-started.html"):
    s = (D/f).read_text()
    if 'href="getting-started.html">Loslegen' not in s:
        s = r(s, '<a href="kora-konzept.pdf">PDF</a>', '<a href="getting-started.html">Loslegen</a><a href="kora-konzept.pdf">PDF</a>')
    (D/f).write_text(s)
print("ok")
