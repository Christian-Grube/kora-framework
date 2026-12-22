"""Generates the architecture and before/after SVG figures (EN and DE) for the website."""
L = {
 "en": dict(aria="KORA architecture: human, orchestrator, scheduler, approval gate, job queue, worker pool, knowledge base and the gateway service in front of the systems", human=("Human","chat, MCP, API"), orch=("Orchestrator","plans, delegates, gathers"), sched=("Scheduler","no AI, time-based"),
   gate=("Approval gate","waits for a human"), queue=("Job queue","skill, identity, status, priority"), pool=("Worker pool","elastic, 0 to N","read · draft · act"),
   w1=("Worker","stock · light model · read"), w2=("Worker","reply · strong model · draft"), w3=("Free slot","starts on the next job"),
   kb=("Knowledge base","rules, notes, skills · versioned"), gw=("Gateway service → systems","own container, the only one with keys · ERP, mail, shop, books"),
   e=dict(jobs="jobs", sched="schedule", start="starts workers", drafts="drafts", appr="approval", read="workers load skills", data="only through gateways"),
   before="Without KORA: one agent per use case", after="With KORA: skills instead of agents",
   agent="Agent", own=["own prompt and rules","own keys","fixed model"],
   b_foot=["knowledge copied 6×","rights nobody can audit","idle or overloaded"],
   a_orch="Orchestrator", a_skills="Skills: model + rights per task", a_kb="One knowledge base", a_pool="Elastic worker pool", a_gate="Approval gate",
   a_foot=["one rule, changed once","rights enforced per skill","capacity follows demand"],
   skills=["mail","stock","sales","books","quote","spam"]),
 "de": dict(aria="KORA-Architektur: Mensch, Orchestrator, Scheduler, Approval Gate, Job Queue, Worker-Pool, Knowledge Base und der Gateway-Dienst vor den Systemen", human=("Mensch","Chat, MCP, API"), orch=("Orchestrator","plant, verteilt, sammelt"), sched=("Scheduler","ohne KI, zeitgesteuert"),
   gate=("Approval Gate","wartet auf einen Menschen"), queue=("Job Queue","Skill, Identität, Status, Priorität"), pool=("Worker-Pool","elastisch, 0 bis N","read · draft · act"),
   w1=("Worker","Lager · leichtes Modell · read"), w2=("Worker","Antwort · starkes Modell · draft"), w3=("Freier Platz","startet beim nächsten Job"),
   kb=("Knowledge Base","Regeln, Notizen, Skills · versioniert"), gw=("Gateway-Dienst → Systeme","eigener Container, als einziger mit Schlüsseln · ERP, Mail, Shop, Buchhaltung"),
   e=dict(jobs="Jobs", sched="Zeitplan", start="startet Worker", drafts="Entwürfe", appr="Freigabe", read="Worker laden Skills", data="nur über Gateways"),
   before="Ohne KORA: ein Agent pro Anwendungsfall", after="Mit KORA: Skills statt Agenten",
   agent="Agent", own=["Prompt und Regeln","eigene Schlüssel","festes Modell"],
   b_foot=["Wissen 6-fach kopiert","Rechte nicht mehr prüfbar","Leerlauf oder Stau"],
   a_orch="Orchestrator", a_skills="Skills: Modell und Rechte je Aufgabe", a_kb="Eine Knowledge Base", a_pool="Elastischer Worker-Pool", a_gate="Approval Gate",
   a_foot=["eine Regel, einmal geändert","Rechte je Skill erzwungen","Kapazität folgt dem Bedarf"],
   skills=["Mail","Lager","Umsatz","Bücher","Angebot","Spam"]),
}
FONT = "font-family:'Space Grotesk',Inter,Arial,sans-serif"
DEFS = '''<defs><marker id="pf{k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#7d89b8"/></marker>
<marker id="pa{k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="#ffb547"/></marker></defs>'''

def box(x,y,w,h,t,s,art="n"):
    stroke = {"n":"rgba(255,255,255,.22)","core":"#8b5cf6","gate":"#ffb547","slot":"rgba(255,255,255,.25)","cyan":"#38e8ff"}[art]
    fill = {"gate":"rgba(255,181,71,.08)","core":"rgba(139,92,246,.12)","cyan":"rgba(56,232,255,.08)"}.get(art,"#121a33")
    dash = ' stroke-dasharray="6 5"' if art=="slot" else ""
    tc = "#8b93b8" if art=="slot" else "#ffffff"
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" fill="{fill}" stroke="{stroke}" stroke-width="1.6"{dash}/>'
            f'<text x="{x+w/2}" y="{y+h/2-3 if s else y+h/2+6}" text-anchor="middle" style="{FONT};font-size:16px;font-weight:600" fill="{tc}">{t}</text>'
            + (f'<text x="{x+w/2}" y="{y+h/2+16}" text-anchor="middle" style="font-family:Inter,Arial,sans-serif;font-size:11.5px" fill="#9aa3c7">{s}</text>' if s else ""))

def linie(d, k, amber=False, beide=False):
    m = f"pa{k}" if amber else f"pf{k}"
    c = "#ffb547" if amber else "#7d89b8"
    st = f' marker-start="url(#{m})"' if beide else ""
    return f'<path d="{d}" fill="none" stroke="{c}" stroke-width="2"{st} marker-end="url(#{m})"/>'

def label(x,y,t,anchor="start"):
    return f'<text x="{x}" y="{y}" text-anchor="{anchor}" style="font-family:\'JetBrains Mono\',monospace;font-size:11px" fill="#b4bbd8">{t}</text>'

def architektur(sp):
    t = L[sp]; e = t["e"]; k = "a"+sp
    o = [f'<svg viewBox="-12 -12 1024 444" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{t["aria"]}">', DEFS.format(k=k)]
    o.append('<rect x="0" y="216" width="1000" height="96" rx="16" fill="rgba(56,232,255,.04)" stroke="rgba(56,232,255,.35)" stroke-width="1.4"/>')
    o.append(f'<text x="20" y="258" style="{FONT};font-size:16px;font-weight:600" fill="#ffffff">{t["pool"][0]}</text><text x="20" y="278" style="font-family:Inter,Arial,sans-serif;font-size:11.5px" fill="#9aa3c7">{t["pool"][1]}</text><text x="20" y="296" style="font-family:\'JetBrains Mono\',monospace;font-size:11px" fill="#b4bbd8">{t["pool"][2]}</text>')
    o += [box(0,0,192,66,*t["human"]), box(336,0,327,66,*t["orch"],art="core"), box(806,0,192,66,*t["sched"]),
          box(0,114,192,60,*t["gate"],art="gate"), box(336,114,327,60,*t["queue"]),
          box(232,234,236,60,*t["w1"],art="cyan"), box(492,234,236,60,*t["w2"],art="cyan"), box(752,234,236,60,*t["w3"],art="slot"),
          box(0,354,456,60,*t["kb"],art="core"), box(543,354,456,60,*t["gw"])]
    o += [linie("M194 33H334",k,beide=True), linie("M499 66V112",k), linie("M902 66V144H665",k), linie("M499 174V214",k),
          linie("M96 216V176",k,amber=True), linie("M96 114V68",k,amber=True), linie("M228 354V314",k), linie("M770 314V352",k,beide=True)]
    o += [label(509,94,e["jobs"]), label(912,104,e["sched"]), label(509,200,e["start"]), label(106,200,e["drafts"]),
          label(106,94,e["appr"]), label(240,338,e["read"]), label(780,338,e["data"])]
    o.append('</svg>'); return "".join(o)

def vorher_nachher(sp):
    t = L[sp]; k = "v"+sp
    o = [f'<svg viewBox="0 0 1000 400" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{t["before"]} / {t["after"]}">', DEFS.format(k=k)]
    # left
    o.append(f'<text x="0" y="18" style="{FONT};font-size:15px;font-weight:600" fill="#f87171">{t["before"]}</text>')
    for i in range(6):
        x = (i%3)*150; y = 40 + (i//3)*128
        o.append(f'<rect x="{x}" y="{y}" width="138" height="112" rx="10" fill="#121a33" stroke="rgba(248,113,113,.45)" stroke-width="1.4"/>')
        o.append(f'<text x="{x+12}" y="{y+24}" style="{FONT};font-size:13px;font-weight:600" fill="#fff">{t["agent"]} {i+1}</text>')
        for j, s in enumerate(t["own"]):
            o.append(f'<circle cx="{x+16}" cy="{y+46+j*20}" r="3" fill="{["#ffb547","#f87171","#8b93b8"][j]}"/><text x="{x+25}" y="{y+50+j*20}" style="font-family:Inter,Arial,sans-serif;font-size:10.5px" fill="#9aa3c7">{s}</text>')
    for j, s in enumerate(t["b_foot"]):
        o.append(f'<text x="0" y="{336+j*20}" style="font-family:\'JetBrains Mono\',monospace;font-size:10.5px" fill="#f87171">✕ {s}</text>')
    # arrow
    o.append(linie("M462 180H528", k))
    # right
    X = 548
    o.append(f'<text x="{X}" y="18" style="{FONT};font-size:15px;font-weight:600" fill="#4ade80">{t["after"]}</text>')
    o.append(box(X+111,40,230,50,t["a_orch"],"",art="core"))
    o.append(f'<rect x="{X}" y="110" width="448" height="62" rx="10" fill="#121a33" stroke="rgba(255,255,255,.18)"/><text x="{X+14}" y="130" style="font-family:\'JetBrains Mono\',monospace;font-size:10.5px" fill="#9aa3c7">{t["a_skills"]}</text>')
    for i, s in enumerate(t["skills"]):
        o.append(f'<rect x="{X+14+i*72}" y="140" width="64" height="22" rx="6" fill="rgba(56,232,255,.1)" stroke="rgba(56,232,255,.45)"/><text x="{X+46+i*72}" y="155" text-anchor="middle" style="font-family:\'JetBrains Mono\',monospace;font-size:10.5px" fill="#e6e9f5">{s}</text>')
    o.append(box(X,190,220,56,t["a_pool"],"",art="cyan"))
    o.append(box(X+228,190,220,56,t["a_gate"],"",art="gate"))
    o.append(box(X,262,448,46,t["a_kb"],"",art="core"))
    o.append(linie(f"M{X+226} 90V108", k))
    for j, s in enumerate(t["a_foot"]):
        o.append(f'<text x="{X}" y="{336+j*20}" style="font-family:\'JetBrains Mono\',monospace;font-size:10.5px" fill="#4ade80">✓ {s}</text>')
    o.append('</svg>'); return "".join(o)

if __name__ == "__main__":
    import pathlib
    out = pathlib.Path(__file__).resolve().parent.parent / "docs" / "assets"
    for sp in ("en","de"):
        (out/f"architecture-{sp}.svg").write_text(architektur(sp))
        (out/f"before-after-{sp}.svg").write_text(vorher_nachher(sp))
    print("ok")

A = {
 "en": [("Chat window","person signed in with Entra ID"),("Entra ID","issues a token for KORA, on behalf of the person"),
        ("KORA admission","checks the token, maps groups to KORA roles"),("Conversation 88","identity written once"),
        ("Job 413","inherits the identity"),("Gateway","takes identity from the job, uses the destination"),("SAP","checks the person's own roles")],
 "de": [("Chatfenster","Person mit Entra ID angemeldet"),("Entra ID","stellt ein Token für KORA aus, im Namen der Person"),
        ("KORA-Zulassung","prüft das Token, bildet Gruppen auf KORA-Rollen ab"),("Gespräch 88","Identität einmal festgehalten"),
        ("Job 413","erbt die Identität"),("Gateway","holt die Identität vom Job, nutzt die Destination"),("SAP","prüft die eigenen Rollen der Person")],
}
def ablauf(sp):
    k = "w"+sp; s = A[sp]
    o = [f'<svg viewBox="0 0 1000 330" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{s[0][0]} … {s[-1][0]}">', DEFS.format(k=k)]
    pos = [(0,20),(250,20),(500,20),(750,20),(750,200),(500,200),(250,200)]
    for i,((t,u),(x,y)) in enumerate(zip(s,pos)):
        art = "gate" if i==6 else ("core" if i in (2,3,4) else ("cyan" if i==5 else "n"))
        o.append(box(x,y,230,96,t,"",art=art).replace(f'y="{y+54.0}"', f'y="{y+38}"', 1))
        # subtitle wrapped
        words = u.split(); lines=[""]
        for w in words:
            if len(lines[-1])+len(w) > 30: lines.append(w)
            else: lines[-1] = (lines[-1]+" "+w).strip()
        for j,l in enumerate(lines):
            o.append(f'<text x="{x+115}" y="{y+64+j*15}" text-anchor="middle" style="font-family:Inter,Arial,sans-serif;font-size:11.5px" fill="#9aa3c7">{l}</text>')
        o.append(f'<circle cx="{x+16}" cy="{y+16}" r="11" fill="#38e8ff"/><text x="{x+16}" y="{y+20}" text-anchor="middle" style="font-family:\'JetBrains Mono\',monospace;font-size:11px;font-weight:700" fill="#0b1020">{i+1}</text>')
    o += [linie("M232 68H248",k), linie("M482 68H498",k), linie("M732 68H748",k), linie("M865 118V198",k),
          linie("M748 248H732",k), linie("M498 248H482",k)]
    o.append(linie("M250 248H115V118",k,amber=True))
    back = {"en":"answer returns to the same chat window","de":"Antwort geht zurück ins selbe Chatfenster"}[sp]
    o.append(f'<text x="0" y="320" style="font-family:\'JetBrains Mono\',monospace;font-size:11px" fill="#ffb547">{back}</text>')
    o.append('</svg>'); return "".join(o)
