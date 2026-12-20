import re, sys
from pathlib import Path
sys.path.insert(0, "tools"); import figures
def r(s, a, b):
    assert s.count(a) == 1, (a[:90], s.count(a)); return s.replace(a, b)

ROLES = {
"en": '''<h3>9.2 Roles: from directory group to skill</h3>
<p>Skills are not assigned to people one by one, and directory groups are not written into skills. KORA uses three layers, so that a new skill or a new employee changes exactly one place:</p>
<ol>
  <li><b>Directory group</b>, maintained in the company's identity system (Microsoft Entra ID, SAP Cloud Identity Services, or requested and approved through an access governance tool such as SAP GRC). Example: <code>ENTRA-Finance-Controlling</code>.</li>
  <li><b>KORA role</b>, a bundle of skills maintained in KORA. Example: <code>finance-basic</code> contains the skills revenue, open items and cost centres.</li>
  <li><b>Mapping</b> from directory groups to KORA roles.</li>
</ol>
<pre class="code">roles:
  finance-basic:
    skills: [revenue, open-items, cost-centres]
    scope:  { region: from-directory }     # used by gateways with technical users
  finance-posting:
    skills: [posting-proposal]             # drafts only, approval gate decides
  sales:
    skills: [customer-mail, quotes, stock]

mapping:
  ENTRA-Finance-Controlling:  [finance-basic]
  ENTRA-Finance-Accounting:   [finance-basic, finance-posting]
  ENTRA-Sales:                [sales]</pre>
<ul>
  <li>A new skill is added to a role; everyone with that role can use it. Nothing changes in the identity system.</li>
  <li>A new employee joins a directory group, as for any other application. Nothing changes in KORA.</li>
  <li>Access governance stays where it is: roles are requested, approved and checked for segregation of duties in the existing tool. KORA publishes its roles and the skills they contain.</li>
  <li>The file is versioned in the knowledge base; every change needs approval. "Who may do what" is answered by one file.</li>
</ul>
''',
"de": '''<h3>9.2 Rollen: von der Verzeichnisgruppe zum Skill</h3>
<p>Skills werden nicht einzeln an Personen vergeben, und Verzeichnisgruppen stehen nicht in den Skills. KORA nutzt drei Ebenen, damit ein neuer Skill oder ein neuer Mitarbeiter genau eine Stelle ändert:</p>
<ol>
  <li><b>Verzeichnisgruppe</b>, gepflegt im Identity-System des Unternehmens (Microsoft Entra ID, SAP Cloud Identity Services oder beantragt und genehmigt über ein Werkzeug für Zugriffssteuerung wie SAP GRC). Beispiel: <code>ENTRA-Finanz-Controlling</code>.</li>
  <li><b>KORA-Rolle</b>, ein Bündel von Skills, gepflegt in KORA. Beispiel: <code>finanz-basis</code> enthält die Skills Umsatz, offene Posten und Kostenstellen.</li>
  <li><b>Mapping</b> von Verzeichnisgruppen auf KORA-Rollen.</li>
</ol>
<pre class="code">rollen:
  finanz-basis:
    skills: [umsatz, offene-posten, kostenstellen]
    scope:  { region: aus-verzeichnis }    # für Gateways mit technischem User
  finanz-buchen:
    skills: [buchungsvorschlag]            # nur Entwürfe, Approval Gate entscheidet
  vertrieb:
    skills: [kundenmails, angebote, lager]

mapping:
  ENTRA-Finanz-Controlling:  [finanz-basis]
  ENTRA-Finanz-Buchhaltung:  [finanz-basis, finanz-buchen]
  ENTRA-Vertrieb:            [vertrieb]</pre>
<ul>
  <li>Ein neuer Skill kommt in eine Rolle, und alle mit dieser Rolle können ihn nutzen. Im Identity-System ändert sich nichts.</li>
  <li>Ein neuer Mitarbeiter kommt in eine Verzeichnisgruppe, wie bei jeder anderen Anwendung. In KORA ändert sich nichts.</li>
  <li>Die Zugriffssteuerung bleibt, wo sie ist: Rollen werden im vorhandenen Werkzeug beantragt, genehmigt und auf Funktionstrennung geprüft. KORA veröffentlicht seine Rollen mit den enthaltenen Skills.</li>
  <li>Die Datei liegt versioniert in der Knowledge Base, und jede Änderung braucht eine Freigabe. Die Frage „wer darf was“ beantwortet eine einzige Datei.</li>
</ul>
'''}

WALK = {
"en": '''<h3>9.3 Walkthrough: from the chat window to the data</h3>
<p>An employee opens the company's internal chat assistant and types "Get my finance figures". How does KORA know who is asking, where do the data come from, and how is everything linked?</p>
FIG
<ol>
  <li><b>Chat window.</b> The employee is signed in with Entra ID, as for mail or Teams.</li>
  <li><b>Token for KORA.</b> KORA is registered in Entra ID as an application. The chat assistant exchanges the person's token for one issued to KORA (On-Behalf-Of flow). It contains, among other claims:
<pre class="code">{
  "aud": "api://kora",               // valid for KORA only
  "oid": "7f3a…",                    // the person's fixed Entra id
  "upn": "jane.doe@example.com",
  "groups": ["ENTRA-Finance-Controlling"],
  "exp": 1766250000                  // expires in one hour
}</pre>
  The chat assistant calls KORA through MCP or the API with this token: <code>Authorization: Bearer eyJ0eXAi…</code></li>
  <li><b>Admission.</b> KORA verifies the signature with Microsoft's public keys, then issuer, audience and expiry. A forged or altered token is rejected here. The groups are mapped to KORA roles (section 9.2).</li>
  <li><b>Conversation.</b> KORA opens conversation 88 and writes the identity onto it: <code>user: jane.doe, roles: finance-basic</code>.</li>
  <li><b>Job.</b> The orchestrator plans job 413 for the skill <i>revenue</i>. The job inherits identity and roles from conversation 88; the orchestrator cannot change them. The skill is in one of the person's roles, so the job is admitted.</li>
  <li><b>Gateway.</b> The worker only says "revenue for job 413". The gateway reads the identity from job 413 in the queue and calls SAP through the destination on behalf of the person (section 9.6).</li>
  <li><b>SAP</b> checks the person's own roles and returns what they may see. The result belongs to job 413, job 413 belongs to conversation 88, and the orchestrator's answer returns as the response to the original call, into the same chat window. A colleague's conversation never sees it.</li>
</ol>
<p><b>Prerequisite:</b> step 2. The chat front end must be able to obtain a token on behalf of the user for an external API and send it along. If it calls external tools only with its own technical account, the token says "chat assistant", not the person, and KORA cannot tell who is asking. For personal or confidential data that is not acceptable. This is capability C9 in the <a href="feasibility-check.html">feasibility check</a>.</p>
''',
"de": '''<h3>9.3 Ablauf: vom Chatfenster zu den Daten</h3>
<p>Ein Mitarbeiter öffnet den internen Chat-Assistenten des Unternehmens und schreibt „Hole meine Finanzdaten“. Woher weiß KORA, wer fragt, woher kommen die Daten, und wie hängt alles zusammen?</p>
FIG
<ol>
  <li><b>Chatfenster.</b> Der Mitarbeiter ist mit Entra ID angemeldet, wie bei Mail oder Teams.</li>
  <li><b>Token für KORA.</b> KORA ist in Entra ID als Anwendung registriert. Der Chat-Assistent tauscht das Token der Person gegen eines, das für KORA ausgestellt ist (On-Behalf-Of). Darin steht unter anderem:
<pre class="code">{
  "aud": "api://kora",               // gilt nur für KORA
  "oid": "7f3a…",                    // feste Entra-ID der Person
  "upn": "m.muster@beispiel.de",
  "groups": ["ENTRA-Finanz-Controlling"],
  "exp": 1766250000                  // läuft in einer Stunde ab
}</pre>
  Der Chat-Assistent ruft KORA über MCP oder die API mit diesem Token auf: <code>Authorization: Bearer eyJ0eXAi…</code></li>
  <li><b>Zulassung.</b> KORA prüft die Signatur mit den öffentlichen Schlüsseln von Microsoft, dazu Aussteller, Empfänger und Ablauf. Ein gefälschtes oder verändertes Token wird hier abgewiesen. Die Gruppen werden auf KORA-Rollen abgebildet (Abschnitt 9.2).</li>
  <li><b>Gespräch.</b> KORA legt Gespräch 88 an und schreibt die Identität darauf: <code>user: m.muster, rollen: finanz-basis</code>.</li>
  <li><b>Job.</b> Der Orchestrator plant Job 413 für den Skill <i>umsatz</i>. Der Job erbt Identität und Rollen von Gespräch 88, und der Orchestrator kann sie nicht ändern. Der Skill gehört zu einer Rolle der Person, also wird der Job zugelassen.</li>
  <li><b>Gateway.</b> Der Worker sagt nur „Umsatz für Job 413“. Das Gateway liest die Identität aus Job 413 in der Queue und ruft SAP über die Destination im Namen der Person auf (Abschnitt 9.6).</li>
  <li><b>SAP</b> prüft die eigenen Rollen der Person und liefert, was sie sehen darf. Das Ergebnis gehört zu Job 413, Job 413 gehört zu Gespräch 88, und die Antwort des Orchestrators geht als Antwort auf den ursprünglichen Aufruf zurück ins selbe Chatfenster. Das Gespräch eines Kollegen sieht davon nichts.</li>
</ol>
<p><b>Voraussetzung:</b> Schritt 2. Der Chat muss für eine externe API ein Token im Namen des Users holen und mitschicken können. Ruft er externe Werkzeuge nur mit seinem eigenen technischen Konto auf, steht im Token „Chat-Assistent“ und nicht die Person, und KORA weiß nicht, wer fragt. Für personenbezogene oder vertrauliche Daten ist das nicht vertretbar. Das ist Fähigkeit C9 im <a href="feasibility-check.html">Umsetzbarkeits-Check</a>.</p>
'''}

C9 = {
"en": '''<h3>C9 · User identity from the front end (required for personal or confidential data)</h3>
<p><b>Question:</b> When the chat front end calls KORA, does it send a token that identifies the person, issued for KORA's own application registration (for example via the On-Behalf-Of flow in Entra ID)? Or does it call external tools only with its own technical account?</p>
<p><b>Why it matters:</b> KORA decides admission and data scope from this token, and gateways pass it on to SAP and other systems. Without it, KORA only knows that "the chat assistant" is asking.</p>
<p><b>If not available:</b> limit the pilot to skills without personal or confidential data, or put KORA behind its own small chat page with single sign-on until the front end supports user tokens.</p>

''',
"de": '''<h3>C9 · Identität des Users aus dem Frontend (erforderlich bei personenbezogenen oder vertraulichen Daten)</h3>
<p><b>Frage:</b> Schickt der Chat beim Aufruf von KORA ein Token mit, das die Person ausweist und für die eigene App-Registrierung von KORA ausgestellt ist (zum Beispiel über den On-Behalf-Of-Ablauf in Entra ID)? Oder ruft er externe Werkzeuge nur mit seinem eigenen technischen Konto auf?</p>
<p><b>Warum es wichtig ist:</b> KORA entscheidet anhand dieses Tokens über Zulassung und Datenumfang, und die Gateways reichen es an SAP und andere Systeme weiter. Ohne Token weiß KORA nur, dass „der Chat-Assistent“ fragt.</p>
<p><b>Falls nicht vorhanden:</b> Den Pilot auf Skills ohne personenbezogene oder vertrauliche Daten beschränken, oder KORA hinter eine eigene kleine Chatseite mit SSO stellen, bis das Frontend User-Tokens unterstützt.</p>

'''}

def renumber(s):
    a = s.index('<h2 id="access">'); b = s.index("<h2>", a+10)
    part = s[a:b]; n = [0]
    def f(m): n[0] += 1; return f"<h3{m.group(1)}>9.{n[0]} "
    part = re.sub(r"<h3((?: id=\"[a-z]+\")?)>9\.\d+ ", f, part)
    return s[:a] + part + s[b:]

for sp, base in (("en", Path("docs")), ("de", Path("docs/de"))):
    fig = f'<figure class="figure">{figures.ablauf(sp)}<figcaption>{"Figure 3. From the chat window to SAP and back: the identity travels with the conversation and the job, never with the worker." if sp=="en" else "Abbildung 3. Vom Chatfenster zu SAP und zurück: Die Identität reist mit Gespräch und Job, nie mit dem Worker."}</figcaption></figure>'
    c = (base/"concept.html").read_text()
    i = c.index("<h3>9.2 ")
    c = c[:i] + ROLES[sp] + "\n" + WALK[sp].replace("FIG", fig) + "\n" + c[i:]
    c = renumber(c)
    if sp == "en":
        c = r(c, 'Each skill declares who may use it, for example <code>audience: [finance, management]</code>. The queue refuses jobs whose identity is not in that audience.',
                 'The person\'s KORA roles (section 9.2) list the skills they may use. The queue refuses jobs for any other skill.')
        c = r(c, "The queue checks the skill's audience, <code>[finance, management]</code>. The employee is in neither group.",
                 "The queue checks the employee's KORA roles. <code>sales-report</code> is only in <code>finance-basic</code>, which the employee does not have.")
        c = r(c, "Each skill names the role collections it requires (<code>audience</code>). The mapping table lives in the knowledge base, under version control, and changes only with approval.",
                 "KORA maps these role collections (or the directory groups directly) to KORA roles, as described in section 9.2.")
        c = r(c, "compares the skill's <code>audience</code> with the role collections.", "checks whether the skill is in one of the person's KORA roles.")
        c = r(c, "Define which role collections may use the skill (<code>audience</code>) and, for technical users,", "Add the skill to the right KORA roles and, for technical users, define")
    else:
        c = r(c, 'Jeder Skill legt fest, wer ihn nutzen darf, zum Beispiel <code>audience: [finance, management]</code>.', 'Die KORA-Rollen der Person (Abschnitt 9.2) legen fest, welche Skills sie nutzen darf.')
        c = re.sub(r'Die Job Queue weist Jobs ab, deren Identität nicht zu dieser audience g[^.]*\.', 'Die Job Queue weist Jobs für alle anderen Skills ab.', c, count=1)
        c = r(c, "Die Job Queue prüft die audience des Skills, <code>[finance, management]</code>. Die Person gehört zu keiner der beiden Gruppen.",
                 "Die Job Queue prüft die KORA-Rollen der Person. <code>sales-report</code> steckt nur in <code>finanz-basis</code>, und diese Rolle hat die Person nicht.")
        c = r(c, "Jeder Skill nennt die Role Collections, die er verlangt (<code>audience</code>). Die Zuordnung liegt versioniert in der Knowledge Base und ändert sich nur mit Freigabe.",
                 "KORA bildet diese Role Collections (oder direkt die Verzeichnisgruppen) auf KORA-Rollen ab, wie in Abschnitt 9.2 beschrieben.")
        c = r(c, "vergleicht der Zulassungsdienst die <code>audience</code> des Skills mit den Role Collections.", "prüft der Zulassungsdienst, ob der Skill in einer KORA-Rolle der Person steckt.")
        c = r(c, "Festlegen, welche Role Collections den Skill nutzen dürfen (<code>audience</code>), und bei technischen Usern,", "Den Skill den passenden KORA-Rollen zuordnen und bei technischen Usern festlegen,")
    (base/"concept.html").write_text(c)

    f = (base/"feasibility-check.html").read_text()
    f = r(f, "<h2>Governance questions</h2>" if sp=="en" else "<h2>Fragen zur Governance</h2>", C9[sp] + ("<h2>Governance questions</h2>" if sp=="en" else "<h2>Fragen zur Governance</h2>"))
    if sp == "en":
        f = r(f, "Work through the eight capabilities", "Work through the nine capabilities"); f = r(f, "<h2>The eight capabilities</h2>", "<h2>The nine capabilities</h2>"); f = r(f, "C1 to C8", "C1 to C9")
    else:
        f = r(f, "die acht Fähigkeiten", "die neun Fähigkeiten"); f = r(f, "<h2>Die acht Fähigkeiten</h2>", "<h2>Die neun Fähigkeiten</h2>"); f = r(f, "C1 bis C8", "C1 bis C9")
    (base/"feasibility-check.html").write_text(f)

    g = (base/"getting-started.html").read_text()
    g = r(g, "audience: [finance, management]\n", "")
    if sp == "en":
        g = r(g, "The front matter decides model, rights and audience;", "The front matter decides model and rights;")
        g = r(g, "<td><code>audience</code> in the skill, groups from single sign-on</td>", "<td>KORA roles (bundles of skills) mapped to directory groups, see <a href=\"concept.html#access\">concept 9.2</a></td>")
    else:
        g = r(g, "legt Modell, Rechte und audience fest,", "legt Modell und Rechte fest,")
        g = r(g, "<td><code>audience</code> im Skill, Gruppen aus dem SSO</td>", "<td>KORA-Rollen (Bündel von Skills), abgebildet auf Verzeichnisgruppen, siehe <a href=\"concept.html#access\">Konzept 9.2</a></td>")
    (base/"getting-started.html").write_text(g)

    x = (base/"index.html").read_text()
    if sp == "en":
        x = r(x, "<h3>Admission per skill</h3><p>A skill declares its audience, like <code>finance</code>. Anyone else gets a polite no before a single number is read.</p>",
                 "<h3>Roles, not lists</h3><p>Directory groups map to KORA roles, and roles bundle skills. Without the right role, a polite no comes before a single number is read.</p>")
    else:
        x = r(x, "<h3>Zulassung je Skill</h3><p>Ein Skill legt seine audience fest, etwa <code>finance</code>. Alle anderen erhalten eine höfliche Absage, bevor auch nur eine Zahl gelesen wird.</p>",
                 "<h3>Rollen statt Listen</h3><p>Verzeichnisgruppen werden auf KORA-Rollen abgebildet, Rollen bündeln Skills. Ohne passende Rolle kommt eine höfliche Absage, bevor eine Zahl gelesen wird.</p>")
    (base/"index.html").write_text(x)
print("ok")
