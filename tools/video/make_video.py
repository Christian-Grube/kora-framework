"""Build a narrated explainer video (MP4, 1920x1080) from a YAML script.

    python tools/video/make_video.py tools/video/kora-intro-de.yml --shots DIR --out DIR

Pipeline, one step per function:
  1. slides   each slide is an HTML page in the website's style, rendered to PNG with headless Chromium
  2. voice    each slide's text is spoken by ElevenLabs (cached by text hash, so edits re-record only
              the changed slides)
  3. clips    still image + voice, padded, with short fades
  4. video    clips concatenated, background music mixed in far below the voice, loudness normalised
  5. extras   thumbnail and a YouTube description with chapters taken from the real slide timings

Voice: set ELEVENLABS_API_KEY, or KORA_TTS_CMD to a command that reads one JSON job
({"voice", "lang", "text"}) on stdin and writes MP3 to stdout (for keys that stay on another machine).
Music: --music FILE (optional).
"""
from __future__ import annotations

import argparse, hashlib, html, json, os, shutil, subprocess, sys, tempfile, urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
W, H = 1920, 1080
PAD_BEFORE, PAD_AFTER, FADE = 0.45, 0.9, 0.35
# Where a recorded screen clip goes on a slide (side layout, 16:10, inside the frame border)
VX, VY, VW, VH = 790, 227, 1034, 646


# ------------------------------------------------------------------ 1. slides
CSS = """
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&family=JetBrains+Mono:wght@400;600&family=Space+Grotesk:wght@500;700&display=swap');
*{box-sizing:border-box;margin:0;padding:0}
html,body{width:1920px;height:1080px;overflow:hidden}
body{background:#0b1020;color:#e6e9f5;font-family:Inter,system-ui,sans-serif;position:relative}
body:before{content:"";position:absolute;inset:0;background:
 radial-gradient(1100px 620px at 88% -8%,rgba(139,92,246,.22),transparent 60%),
 radial-gradient(900px 600px at -8% 40%,rgba(56,232,255,.12),transparent 60%)}
.c{position:absolute;width:34px;height:34px;border-color:rgba(230,233,245,.55);border-style:solid}
.tl{top:40px;left:40px;border-width:2px 0 0 2px}.tr{top:40px;right:40px;border-width:2px 2px 0 0}
.bl{bottom:40px;left:40px;border-width:0 0 2px 2px}.br{bottom:40px;right:40px;border-width:0 2px 2px 0}
.brand{position:absolute;top:58px;left:96px;font:700 26px 'Space Grotesk';letter-spacing:.04em}
.brand i{color:#38e8ff;font-style:normal}
.tag{position:absolute;top:64px;right:96px;font:600 15px 'JetBrains Mono';letter-spacing:.22em;color:#9aa3c2;text-transform:uppercase}
.foot{position:absolute;bottom:62px;left:96px;right:96px;display:flex;justify-content:space-between;align-items:center;
 font:500 17px 'JetBrains Mono';letter-spacing:.06em;color:#9aa3c2}
.foot .line{flex:1;height:1px;margin:0 28px;background:linear-gradient(90deg,transparent,rgba(56,232,255,.45),transparent)}
.eyebrow{font:600 20px 'JetBrains Mono';letter-spacing:.3em;color:#ffb547;text-transform:uppercase;display:flex;align-items:baseline;gap:18px}
.eyebrow b{font:700 64px 'Space Grotesk';letter-spacing:0;color:#ffb547}
h1{font:700 66px/1.08 'Space Grotesk';letter-spacing:-.01em;margin:26px 0 28px}
.lead{font:400 30px/1.5 Inter;color:#b8c0dd}
.side{position:absolute;top:190px;left:96px;width:640px}
.vis{position:absolute;top:170px;left:790px;right:96px;bottom:150px;display:flex;align-items:center;justify-content:center}
.wide .side{width:1700px;top:150px}.wide h1{font-size:58px;margin:18px 0 16px}.wide .lead{font-size:27px;max-width:1500px}
.wide .vis{top:385px;left:96px;right:96px;bottom:140px}
.frame{max-width:100%;max-height:100%;border-radius:22px;border:1px solid rgba(255,255,255,.12);
 box-shadow:0 30px 80px rgba(0,0,0,.55),0 0 60px rgba(56,232,255,.08);background:#0e1528}
img.frame{display:block;object-fit:contain}
.svgbox{padding:26px 30px;background:rgba(255,255,255,.035)}
.quote{padding:70px 80px;background:linear-gradient(135deg,rgba(56,232,255,.08),rgba(139,92,246,.12))}
.quote p{font:700 64px/1.18 'Space Grotesk'}.quote p:before{content:"“";color:#38e8ff}.quote p:after{content:"”";color:#38e8ff}
.quote small{display:block;margin-top:36px;font:500 22px 'JetBrains Mono';color:#9aa3c2;letter-spacing:.03em}
.term{width:100%;padding:0;overflow:hidden}.term .bar{height:46px;background:#141c33;display:flex;gap:10px;align-items:center;padding:0 20px}
.term .bar i{width:14px;height:14px;border-radius:50%;background:#f87171}.term .bar i+i{background:#ffb547}.term .bar i+i+i{background:#4ade80}
.term pre{padding:40px 44px;font:500 27px/1.9 'JetBrains Mono';color:#e6e9f5;white-space:pre-wrap}
.term .p{color:#38e8ff}.term .cm{color:#6b7697}
.roles{width:100%;padding:34px 38px;display:flex;flex-direction:column;gap:22px}
.role{display:grid;grid-template-columns:150px 1fr 1fr 1.25fr;gap:16px;align-items:center;font:500 22px Inter;
 padding:20px 22px;border-radius:16px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08)}
.role b{font:700 26px 'Space Grotesk'}.role span{font:500 18px 'JetBrains Mono';color:#9aa3c2}
.role .ok{color:#4ade80}.role .no{color:#f87171}.role .mid{color:#ffb547}
.rhead{display:grid;grid-template-columns:150px 1fr 1fr 1.25fr;gap:16px;padding:0 22px;font:600 15px 'JetBrains Mono';letter-spacing:.18em;color:#6b7697;text-transform:uppercase}
.cover h1{font-size:96px;line-height:1.04;max-width:1000px;background:linear-gradient(90deg,#e6e9f5 30%,#38e8ff 60%,#8b5cf6 85%);
 -webkit-background-clip:text;color:transparent}
.cover .side{top:250px;width:1000px}.cover .lead{font-size:34px;max-width:900px}
.cover .hero{position:absolute;right:96px;top:230px;width:700px;border-radius:28px}
.kicker{font:600 20px 'JetBrains Mono';letter-spacing:.3em;color:#38e8ff;text-transform:uppercase}
.cta .name{display:block;font:700 44px 'Space Grotesk';color:#e6e9f5;margin-bottom:14px}
.cta .lead{font:500 27px/1.9 'JetBrains Mono';color:#e6e9f5}
.connect{width:100%;padding:34px 38px}.connect .row{display:flex;align-items:stretch;gap:14px}
.cc{flex:1;border-radius:16px;padding:18px 18px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);font:500 19px Inter;display:flex;flex-direction:column;gap:7px}
.cc h4{font:700 22px 'Space Grotesk';margin-bottom:6px}.cc.idp h4{color:#ffb547}.cc.kora{border-color:rgba(56,232,255,.55);background:rgba(56,232,255,.07);justify-content:center}
.cc.kora h4{color:#38e8ff}.cc.sys h4{color:#4ade80}.cc div{color:#c9cfe6}
.arr{align-self:center;font:700 34px 'Space Grotesk';color:#6b7697}
.connect ul{margin-top:26px;list-style:none;display:grid;grid-template-columns:1fr 1fr;gap:12px 26px}
.connect li{font:500 20px/1.4 Inter;color:#e6e9f5;padding-left:28px;position:relative}
.connect li:before{content:"✓";position:absolute;left:0;color:#4ade80;font-weight:700}
.chain{width:100%;padding:40px 44px;display:grid;grid-template-columns:1fr 90px 1fr;grid-template-rows:auto auto;gap:22px 0;align-items:center}
.st{border-radius:18px;padding:22px 24px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.12);display:flex;flex-direction:column;gap:10px}
.st .hd{display:flex;align-items:center;gap:14px}.st .id{font:700 30px 'Space Grotesk';color:#38e8ff;width:44px;height:44px;border-radius:12px;
 border:1px solid rgba(56,232,255,.5);display:flex;align-items:center;justify-content:center}
.st b{font:600 26px 'JetBrains Mono';color:#e6e9f5}.st p{font:500 23px/1.4 Inter;color:#c9cfe6}
.st .tags{display:flex;gap:10px}.st .tags span{font:600 15px 'JetBrains Mono';letter-spacing:.08em;padding:4px 10px;border-radius:8px;
 background:rgba(139,92,246,.18);color:#c4b5fd}.st .tags span+span{background:rgba(74,222,128,.14);color:#86efac}
.st.last{grid-column:3;grid-row:1/3;border-color:rgba(255,181,71,.55);background:rgba(255,181,71,.06)}.st.last .id{color:#ffb547;border-color:rgba(255,181,71,.6)}
.join{grid-column:2;grid-row:1/3;align-self:stretch;position:relative}
.join:before{content:"";position:absolute;left:0;right:46px;top:25%;bottom:25%;border:2px solid #6b7697;border-left:0;border-radius:0 18px 18px 0}
.join:after{content:"→";position:absolute;right:4px;top:50%;transform:translateY(-54%);font:700 40px 'Space Grotesk';color:#ffb547}
.chain .note{grid-column:1/4;margin-top:16px;font:500 20px 'JetBrains Mono';color:#9aa3c2;text-align:center}
.points{width:100%;padding:34px 38px;display:grid;grid-template-columns:1fr 1fr 1fr;gap:20px}
.pt{border-radius:16px;padding:22px 22px;background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.1);display:flex;flex-direction:column;gap:10px}
.pt h4{font:700 25px/1.2 'Space Grotesk';color:#e6e9f5;display:flex;gap:12px;align-items:baseline}.pt h4 i{font-style:normal;color:#38e8ff;font:600 18px 'JetBrains Mono'}
.pt p{font:500 19px/1.45 Inter;color:#b8c0dd}
.models{width:100%;padding:34px 38px;display:flex;flex-direction:column;gap:16px}
.mrow{display:grid;grid-template-columns:1.15fr 1fr 1.1fr .8fr;gap:14px;align-items:center;padding:18px 22px;border-radius:16px;
 background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.08);font:500 21px Inter;color:#c9cfe6}
.mrow b{font:600 22px 'JetBrains Mono';color:#e6e9f5}.mrow code{font:500 20px 'JetBrains Mono';color:#38e8ff}
.mrow small{display:block;font:500 15px 'JetBrains Mono';color:#ffb547;margin-top:4px}
.mrow.lead{border-color:rgba(255,181,71,.55);background:rgba(255,181,71,.06)}
.q{justify-self:start;font:600 16px 'JetBrains Mono';letter-spacing:.08em;padding:5px 12px;border-radius:8px}
.q.strong{background:rgba(74,222,128,.15);color:#86efac}.q.light{background:rgba(139,92,246,.18);color:#c4b5fd}.q.standard{background:rgba(56,232,255,.14);color:#67e8f9}
.mhead{display:grid;grid-template-columns:1.15fr 1fr 1.1fr .8fr;gap:14px;padding:0 22px;font:600 15px 'JetBrains Mono';letter-spacing:.18em;color:#6b7697;text-transform:uppercase}
.models .note{margin-top:8px;font:500 19px 'JetBrains Mono';color:#f87171;text-align:center}
.disc{position:absolute;bottom:108px;left:96px;font:400 17px Inter;color:#6b7697}
"""


def corners():
    return '<div class="c tl"></div><div class="c tr"></div><div class="c bl"></div><div class="c br"></div>'


def visual_html(v: dict, lang: str, work: Path, n: int) -> tuple[str, bool]:
    t = v["type"]
    if t == "image":
        return f'<img class="frame svgbox" src="{v["src"]}">', True
    if t == "shot":
        src = Path(v["src"])
        if v.get("crop"):
            x, y, w, h = map(int, v["crop"].split())
            out = work / f"crop-{n}.png"
            subprocess.run(["magick", str(src), "-crop", f"{w}x{h}+{x}+{y}", "+repage", str(out)], check=True)
            src = out
        return f'<img class="frame" src="{src.as_uri()}">', bool(v.get("wide"))
    if t == "video":   # placeholder frame; the recorded clip is laid over it in clip()
        return f'<div class="frame" style="width:{VW}px;height:{VH}px;flex:none"></div>', False
    if t == "quote":
        return f'<div class="frame quote"><p>{html.escape(v["text"])}</p><small>{html.escape(v["by"])}</small></div>', False
    if t == "terminal":
        lines = "\n".join(f'<span class="cm">{html.escape(l)}</span>' if l.startswith("#")
                          else f'<span class="p">$</span> {html.escape(l)}' for l in v["lines"])
        return f'<div class="frame term"><div class="bar"><i></i><i></i><i></i></div><pre>{lines}</pre></div>', False
    if t == "roles":
        de = lang == "de"
        head = ["Person", "Gruppe" if de else "Group", "KORA-Rolle" if de else "KORA role", "Umsatzzahlen" if de else "Sales figures"]
        rows = [("alex", "TR-Staff", "staff", ("no", "abgelehnt, kein Worker startet" if de else "refused, no worker starts")),
                ("jo", "TR-Finance-West", "finance-west", ("mid", "nur Region West" if de else "region west only")),
                ("robin", "TR-Finance, TR-Managers", "finance-basic, manager", ("ok", "alle Regionen, darf freigeben" if de else "all regions, may approve"))]
        body = "".join(f'<div class="role"><b>{p}</b><span>{g}</span><span>{r}</span><div class="{c}">{t}</div></div>'
                       for p, g, r, (c, t) in rows)
        return f'<div class="frame roles"><div class="rhead">{"".join(f"<div>{h}</div>" for h in head)}</div>{body}</div>', False
    if t == "connect":
        de = lang == "de"
        idp = ["Entra ID", "SAP Cloud Identity", "Okta", "Keycloak"]
        systems = ["SAP S/4HANA", "Salesforce", "ServiceNow", "Microsoft 365", "Datenbanken" if de else "Databases",
                   "Eigene APIs" if de else "Your own APIs"]
        rules = (["Gateway kennt die Person hinter jedem Job", "SSO: das Zielsystem prüft selbst (Principal Propagation)",
                  "Technischer Zugang: Gateway filtert nach Rolle", "Kein Worker sieht ein Passwort, alles im Audit-Protokoll"] if de else
                 ["The gateway knows the person behind every job", "SSO: the target system checks itself (principal propagation)",
                  "Technical account: the gateway filters by role", "No worker sees a password, everything is audited"])
        col = lambda title, items, cls: (f'<div class="cc {cls}"><h4>{title}</h4>' + "".join(f"<div>{html.escape(i)}</div>" for i in items) + "</div>")
        return ('<div class="frame connect"><div class="row">'
                + col("Identity Management", idp, "idp") + '<div class="arr">→</div>'
                + col("KORA", ["Rollen · Skills" if de else "Roles · skills", "Gateways"], "kora") + '<div class="arr">→</div>'
                + col("Drittsysteme" if de else "Third-party systems", systems, "sys")
                + '</div><ul>' + "".join(f"<li>{html.escape(r)}</li>" for r in rules) + '</ul></div>'), False
    if t == "chain":
        def box(st, cls=""):
            return (f'<div class="st {cls}"><div class="hd"><span class="id">{st["id"]}</span><b>{html.escape(st["skill"])}</b></div>'
                    f'<p>{html.escape(st["text"])}</p><div class="tags"><span>{st["model"]}</span><span>{st["rights"]}</span></div></div>')
        *first, last = v["steps"]
        return ('<div class="frame chain">' + "".join(box(st) for st in first) + '<div class="join"></div>' + box(last, "last")
                + f'<div class="note">{html.escape(v["note"])}</div></div>'), False
    if t == "points":
        cards = "".join(f'<div class="pt"><h4><i>{n:02d}</i>{html.escape(x["h"])}</h4><p>{html.escape(x["d"])}</p></div>'
                        for n, x in enumerate(v["items"], 1))
        return f'<div class="frame points">{cards}</div>', True
    if t == "models":
        def row(r):
            task, model, prov, q, *extra = r
            sub = f"<small>★ {html.escape(extra[0])}</small>" if extra else ""
            return (f'<div class="mrow{" lead" if extra else ""}"><div><b>{html.escape(task)}</b>{sub}</div><code>{html.escape(model)}</code>'
                    f'<span>{html.escape(prov)}</span><span class="q {q}">{q}</span></div>')
        head = "".join(f"<div>{html.escape(h)}</div>" for h in v["head"])
        return (f'<div class="frame models"><div class="mhead">{head}</div>' + "".join(row(r) for r in v["rows"])
                + f'<div class="note">{html.escape(v["note"])}</div></div>'), False
    raise ValueError(t)


def slide_html(s: dict, i: int, total: int, script: dict, work: Path) -> str:
    lang = script["lang"]
    kind = s.get("kind", "step")
    vis, wide = ("", False)
    if s.get("visual"):
        vis, wide = visual_html(s["visual"], lang, work, i)
    steps = total - 2
    if kind == "cover":
        body = (f'<div class="side"><div class="kicker">Knowledge-Orchestrated Runtime for Agents</div>'
                f'<h1>{html.escape(s["title"])}</h1><div class="lead">{html.escape(s["lead"])}</div></div>'
                f'<img class="hero frame" src="{(DOCS / "assets/hero.webp").as_uri()}">'
                f'<div class="disc">{html.escape(script["disclosure"])}</div>')
        tag = "Open Source · Apache 2.0"
        right = "kora-framework.dev"
    elif kind == "cta":
        parts = [html.escape(x.strip()) for x in s["lead"].split("·")]
        lines = f'<span class="name">{parts[0]}</span>' + "<br>".join(parts[1:])
        body = (f'<div class="side"><div class="kicker">kora-framework.dev</div><h1>{html.escape(s["title"])}</h1>'
                f'<div class="lead">{lines}</div></div><div class="vis">{vis}</div>'
                f'<div class="disc">{html.escape(script["disclosure"])}</div>')
        tag = "Open Source · Apache 2.0"
        right = "kora-framework.dev"
    else:
        body = (f'<div class="side"><div class="eyebrow">{script["step_label"]} <b>{i:02d}</b> {script["of_label"]} {steps:02d}</div>'
                f'<h1>{html.escape(s["title"])}</h1><div class="lead">{html.escape(s["lead"])}</div></div>'
                f'<div class="vis">{vis}</div>')
        tag = "KORA Framework"
        right = f'{script["step_label"]} {i} / {steps}'
    cls = kind + (" wide" if wide else "")
    return (f'<!DOCTYPE html><html lang="{lang}"><head><meta charset="utf-8"><style>{CSS}</style></head>'
            f'<body class="{cls}">{corners()}<div class="brand">KORA<i>.</i></div><div class="tag">{tag}</div>{body}'
            f'<div class="foot"><span>{html.escape(script["footer"])}</span><span class="line"></span><span>{right}</span></div></body></html>')


def render_png(page: Path, png: Path):
    subprocess.run(["chromium", "--headless=new", "--no-sandbox", "--hide-scrollbars", f"--window-size={W},{H}",
                    "--virtual-time-budget=6000", "--allow-file-access-from-files", f"--screenshot={png}", page.as_uri()],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# ------------------------------------------------------------------ 2. voice
def tts(text: str, voice: str, lang: str, out: Path):
    job = json.dumps({"voice": voice, "lang": lang, "text": text})
    cmd = os.environ.get("KORA_TTS_CMD")
    if cmd:
        r = subprocess.run(cmd, shell=True, input=(job + "\n").encode(), capture_output=True)
        if r.returncode or len(r.stdout) < 1000:
            sys.exit(f"TTS failed: {r.stderr.decode()[:300]}")
        out.write_bytes(r.stdout)
        return
    key = os.environ.get("ELEVENLABS_API_KEY") or sys.exit("set ELEVENLABS_API_KEY or KORA_TTS_CMD")
    body = {"text": text, "model_id": "eleven_multilingual_v2", "language_code": lang,
            "voice_settings": {"stability": 0.45, "similarity_boost": 0.75, "style": 0.0, "use_speaker_boost": True}}
    req = urllib.request.Request(f"https://api.elevenlabs.io/v1/text-to-speech/{voice}?output_format=mp3_44100_192",
                                 data=json.dumps(body).encode(),
                                 headers={"xi-api-key": key, "Content-Type": "application/json", "Accept": "audio/mpeg"})
    with urllib.request.urlopen(req, timeout=180) as r:
        out.write_bytes(r.read())


def duration(f: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(f)],
                       capture_output=True, text=True, check=True)
    return float(r.stdout.strip())


# ------------------------------------------------------------------ 3./4. clips and video
def ff(*args):
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True)


def clip(png: Path, voice: Path, out: Path, video: dict | None = None) -> float:
    """Still slide plus voice. With a recorded screen clip, the clip plays inside the slide's frame
    (and holds its last frame if the voice runs longer)."""
    d = PAD_BEFORE + duration(voice) + PAD_AFTER
    vin, vf = [], f"[0:v]scale={W}:{H},format=yuv420p"
    if video:
        vin = ["-ss", str(video.get("start", 0)), "-i", video["src"]]
        vf = (f"[2:v]scale={VW - 2}:{VH - 2}:flags=lanczos,setsar=1,tpad=stop_mode=clone:stop_duration=600[cl];"
              f"[0:v]scale={W}:{H}[bg];[bg][cl]overlay={VX + 1}:{VY + 1}:eof_action=repeat,format=yuv420p")
    ff("-loop", "1", "-framerate", "30", "-i", str(png), "-i", str(voice), *vin,
       "-filter_complex",
       f"{vf},fade=t=in:st=0:d={FADE},fade=t=out:st={d - FADE:.3f}:d={FADE}[v];"
       f"[1:a]adelay={int(PAD_BEFORE * 1000)}|{int(PAD_BEFORE * 1000)},apad,atrim=0:{d:.3f},aformat=sample_rates=44100:channel_layouts=stereo[a]",
       "-map", "[v]", "-map", "[a]", "-t", f"{d:.3f}", "-c:v", "libx264", "-preset", "medium", "-crf", "18",
       "-r", "30", "-c:a", "aac", "-b:a", "192k", str(out))
    return d


def assemble(clips: list[Path], music: Path | None, out: Path, work: Path):
    lst = work / "clips.txt"
    lst.write_text("".join(f"file '{c}'\n" for c in clips))
    joined = work / "joined.mp4"
    ff("-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(joined))
    total = duration(joined)
    if music:
        ff("-i", str(joined), "-stream_loop", "-1", "-i", str(music), "-filter_complex",
           f"[1:a]volume=0.07,afade=t=in:st=0:d=1.5,afade=t=out:st={total - 2.5:.2f}:d=2.5,atrim=0:{total:.3f}[m];"
           f"[0:a]volume=1.4[v];[v][m]amix=inputs=2:duration=first:normalize=0,loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000[a]",
           "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out))
    else:
        ff("-i", str(joined), "-af", "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart", str(out))


# ------------------------------------------------------------------ 5. extras
def chapters(script: dict, durs: list[float]) -> str:
    t, out = 0.0, []
    for s, d in zip(script["slides"], durs):
        out.append(f"{int(t // 60)}:{int(t % 60):02d} {s['title'].rstrip('.')}")
        t += d
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("script")
    ap.add_argument("--shots", required=True, help="folder with screenshots referenced as {shots}")
    ap.add_argument("--out", required=True)
    ap.add_argument("--music")
    ap.add_argument("--slides-only", action="store_true")
    ap.add_argument("--voice-only", action="store_true", help="render slides and speak the texts, build no clips")
    a = ap.parse_args()
    raw = Path(a.script).read_text().replace("{docs}", DOCS.as_uri()).replace("{shots}", str(Path(a.shots).resolve()))
    raw = raw.replace(DOCS.as_uri() + "/assets", DOCS.as_uri() + "/assets")
    script = yaml.safe_load(raw)
    for s in script["slides"]:   # images given as file URIs keep working; shots need plain paths
        v = s.get("visual") or {}
        if v.get("type") == "shot" and v["src"].startswith("file://"):
            v["src"] = v["src"][7:]
    out = Path(a.out); (out / "slides").mkdir(parents=True, exist_ok=True); (out / "audio").mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="kora-video-"))
    try:
        total = len(script["slides"])
        pngs = []
        for i, s in enumerate(script["slides"]):
            page = work / f"slide-{i:02d}.html"
            page.write_text(slide_html(s, i, total, script, work))
            png = out / "slides" / f"slide-{i:02d}.png"
            render_png(page, png)
            pngs.append(png)
            print("slide", i, png.name, flush=True)
        if a.slides_only:
            return
        durs, clips, used = [], [], set()
        for i, (s, png) in enumerate(zip(script["slides"], pngs)):
            h = hashlib.sha256((script["voice"] + s["voice"]).encode()).hexdigest()[:16]
            mp3 = out / "audio" / f"slide-{i:02d}-{h}.mp3"
            used.add(mp3)
            if not mp3.exists():
                same = next((f for f in (out / "audio").glob(f"*-{h}.mp3") if f != mp3), None)
                if same:   # the same text moved to another slide: reuse it, nothing is spoken again
                    shutil.copy(same, mp3)
                else:
                    tts(s["voice"], script["voice"], script["lang"], mp3)
                    print("voice", i, f"{duration(mp3):.1f}s", flush=True)
            if a.voice_only:
                continue
            c = work / f"clip-{i:02d}.mp4"
            v = s.get("visual") or {}
            durs.append(clip(png, mp3, c, v if v.get("type") == "video" else None)); clips.append(c)
        for f in (out / "audio").glob("slide-*.mp3"):   # texts no slide speaks any more
            if f not in used:
                f.unlink()
        if a.voice_only:
            return
        final = out / f"kora-intro-{script['lang']}.mp4"
        assemble(clips, Path(a.music) if a.music else None, final, work)
        shutil.copy(pngs[0], out / "thumbnail.png")
        (out / "chapters.txt").write_text(chapters(script, durs) + "\n")
        print("video", final, f"{duration(final):.1f}s")
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
