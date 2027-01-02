"""Report pages (1.42): a skill shows its result as a page with figures, tables and bars instead of a long text.

A skill with `report: true` gives its worker one more tool, kora_report. The worker sends what the page holds, as
data: a title and up to twelve parts (figures, a table, bars, a text). KORA checks and trims it here and notes it at
the request; the person's screen draws it under the answer and can save it as one HTML file.

Four rules:

  * The worker sends values, never markup. The page is drawn by the dashboard from this data, with every value as
    plain text: no link is made clickable, no picture is loaded, nothing of the model's runs as code.
  * Links and mail addresses that stand in no result of the job come out, as in an answer (answercheck).
  * The report lies where the answer lies: in privacy mode in memory, for as long as the answer is kept. KORA keeps
    no archive of reports. The file the person saves is theirs.
  * A run nobody looks at (a schedule) shows no report; the worker is told so and answers in text.

    ---
    name: weekly-report
    report: true
    ---
"""
from __future__ import annotations
import datetime, json

TOOL = "kora_report"
KIND = "report"
PARTS = ("figures", "table", "bars", "text")
TONES = ("good", "warn", "bad")
MAX_PARTS, MAX_FIGURES, MAX_COLUMNS, MAX_ROWS, MAX_BARS = 12, 8, 10, 300, 24
MAX_BYTES = 120_000
SHOWN = "shown_to_person"


class ReportError(Exception):
    pass


def tool_spec() -> dict:
    text = {"type": "string"}
    return {"name": TOOL,
            "description": ("[report] Show the person your result as a page with figures, tables and bars. Use it when the "
                            "result is a report, an overview or a list with more than a few values, or when the person asks "
                            "for a report. Send data, not markup: every value is shown as plain text. Take the values from "
                            "what the commands returned. Call it once, when you have everything; then answer in one or two "
                            "sentences and do not repeat the figures."),
            "input_schema": {"type": "object", "required": ["title", "parts"], "properties": {
                "title": {"type": "string", "description": "What the report is about, up to 120 characters."},
                "subtitle": {"type": "string", "description": "Optional: the period or the selection, e.g. 'Week 1, 2027'."},
                "parts": {"type": "array", "maxItems": MAX_PARTS, "description": "The parts of the page, from top to bottom.",
                          "items": {"type": "object", "required": ["type"], "properties": {
                              "type": {"type": "string", "enum": list(PARTS),
                                       "description": "figures: up to 8 key values side by side. table: columns and rows. "
                                                      "bars: values to compare, one bar each. text: a short paragraph."},
                              "title": text,
                              "items": {"type": "array", "description": "figures: {label, value, note, tone}; tone is good, warn "
                                                                        "or bad and optional. bars: {label, value}, value a number.",
                                        "items": {"type": "object", "properties": {
                                            "label": text, "value": {"type": ["string", "number"]}, "note": text,
                                            "tone": {"type": "string", "enum": list(TONES)}}}},
                              "unit": {"type": "string", "description": "bars: the unit behind each value, e.g. EUR or pcs."},
                              "columns": {"type": "array", "items": text, "description": "table: the column headings."},
                              "rows": {"type": "array", "items": {"type": "array", "items": {"type": ["string", "number", "null"]}},
                                       "description": f"table: one list of cells per row, in the order of the columns; up to {MAX_ROWS}."},
                              "text": {"type": "string", "description": "text: the paragraph, up to 3000 characters."}}}}}}}


def _s(v, n: int) -> str:
    if v is None or isinstance(v, (dict, list)):
        return ""
    if isinstance(v, bool):
        return "yes" if v else "no"
    if isinstance(v, float) and v == int(v) and abs(v) < 1e15:
        v = int(v)
    return " ".join(str(v).split())[:n] if not isinstance(v, str) else v.strip()[:n]


def _number(v) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if v == v and abs(v) < 1e15 else None
    try:
        return float(str(v).strip().replace(" ", "").replace(",", "."))
    except ValueError:
        return None


def _part(p) -> dict | None:
    if not isinstance(p, dict) or p.get("type") not in PARTS:
        return None
    kind, out = p["type"], {"type": p["type"]}
    if _s(p.get("title"), 120):
        out["title"] = _s(p.get("title"), 120)
    items = [i for i in (p.get("items") if isinstance(p.get("items"), list) else []) if isinstance(i, dict)]
    if kind == "figures":
        figs = []
        for i in items[:MAX_FIGURES]:
            label, value = _s(i.get("label"), 60), _s(i.get("value"), 40)
            if label and value:
                figs.append({"label": label, "value": value, **({"note": _s(i.get("note"), 80)} if _s(i.get("note"), 80) else {}),
                             **({"tone": i["tone"]} if i.get("tone") in TONES else {})})
        return {**out, "items": figs} if figs else None
    if kind == "bars":
        bars = []
        for i in items[:MAX_BARS]:
            label, value = _s(i.get("label"), 60), _number(i.get("value"))
            if label and value is not None:
                bars.append({"label": label, "value": int(value) if value == int(value) else round(value, 4)})
        if not bars:
            return None
        return {**out, "items": bars, **({"unit": _s(p.get("unit"), 12)} if _s(p.get("unit"), 12) else {})}
    if kind == "table":
        cols = [_s(c, 60) for c in (p.get("columns") if isinstance(p.get("columns"), list) else [])][:MAX_COLUMNS]
        rows = []
        for r in (p.get("rows") if isinstance(p.get("rows"), list) else [])[:MAX_ROWS]:
            if isinstance(r, dict):                       # a model that sends objects: taken by column name
                r = [r.get(c) for c in cols]
            if isinstance(r, list) and cols:
                cells = [_s(c, 200) for c in r[:len(cols)]]
                rows.append(cells + [""] * (len(cols) - len(cells)))
        if not cols or not rows:
            return None
        more = max(0, len(p["rows"]) - MAX_ROWS)
        return {**out, "columns": cols, "rows": rows, **({"more": more} if more else {})}
    body = str(p.get("text") or "").strip()[:3000]
    return {**out, "text": body} if body else None


def clean(args, skill_name: str, fix=None) -> dict:
    """What the worker sent as the block that is kept and drawn. fix(text) -> text takes out what an answer may not
    carry (links and addresses in no result). Raises ReportError where nothing can be shown."""
    if not isinstance(args, dict):
        raise ReportError("send title and parts")
    title = _s(args.get("title"), 120)
    if not title:
        raise ReportError("the report needs a title")
    raw = args.get("parts") if isinstance(args.get("parts"), list) else []
    parts = [x for x in (_part(p) for p in raw[:MAX_PARTS]) if x]
    if not parts:
        raise ReportError("the report needs at least one part with content: figures (items with label and value), table "
                          "(columns and rows), bars (items with label and a number as value) or text")
    block = {"kind": KIND, "skill": skill_name, "title": title, "parts": parts,
             "made": datetime.datetime.now().astimezone().isoformat(timespec="minutes"),
             **({"subtitle": _s(args.get("subtitle"), 160)} if _s(args.get("subtitle"), 160) else {})}
    if fix:
        block = _walk(block, fix)
        block["kind"], block["skill"] = KIND, skill_name
    if len(json.dumps(block, ensure_ascii=False).encode()) > MAX_BYTES:
        raise ReportError(f"the report is too large (over {MAX_BYTES // 1000} KB). Shorten the tables: show the rows that "
                          "matter and say how many there are in all")
    return block


def _walk(v, fix):
    if isinstance(v, str):
        return fix(v)
    if isinstance(v, list):
        return [_walk(x, fix) for x in v]
    if isinstance(v, dict):
        return {k: (x if k in ("type", "tone", "made") else _walk(x, fix)) for k, x in v.items()}
    return v


def show(store, job: dict, skill, args, fix=None) -> dict:
    """The worker's call. Returns what the worker is told; the report itself goes to the person, with the answer."""
    from . import views
    block = clean(args, skill.name, fix)
    if not job.get("turn"):
        return {SHOWN: None, "note": "Nobody is looking at this run, so no report was shown. Put the result into your answer as text."}
    views.add_block(store, job["turn"], block)
    store.audit(user=job["user"], job=job["id"], skill=skill.name, kind="report.shown", parts=len(block["parts"]),
                kinds=",".join(sorted({p["type"] for p in block["parts"]})))
    return {SHOWN: KIND, "note": "KORA shows the report to the person under your answer. Do not repeat its content: say in one "
                                 "or two sentences what the report shows and what stands out."}
