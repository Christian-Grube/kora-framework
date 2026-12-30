"""Views (1.36): lists, records and forms that KORA shows the person, built from the description of a gateway command.

A gateway command can carry a view. It says how the command's result is shown, not what a model should do with it:

  list    the command returns rows page by page; the person sees a table, filters and sorts it and opens a row
  record  the command returns one object; the person sees its fields
  form    a draft command; the person sees its parameters as a form, with what the worker understood filled in

Three rules hold for all of them:

  * The rows of a list and the fields of a record go from the gateway to the person. The worker that asked for the
    view gets a note that it is shown, never the content: no model reads what a view shows.
  * What is required and what a filter may name comes from the command's description. KORA checks it here, in one
    place, whether the values came from a model, a form or a click.
  * A click needs no model. KORA opens a job without a worker for it, so the same checks run as for a worker's call:
    the person's roles, the skill's commands and profile, the data scope, the audit record, the approval of a draft.

A list command accepts the query KORA passes on and returns one page:

    @shop.command("orders.list", "read", "Orders", view={"kind": "list", "key": "id", "detail": "orders.get",
                  "columns": {"id": {"label": "Order", "type": "integer", "sort": True},
                              "customer": {"label": "Customer", "filter": True, "sort": True}}})
    def orders_list(ctx, filters=None, sort=None, offset=0, limit=25):
        ...
        return {"rows": [...], "total": 2310}

filters is a list of [column, op, value] with op one of eq, contains, min, max; sort is a column name, with a leading
minus for descending. Filtering, sorting and paging happen in the system the gateway talks to, not in KORA.
"""
from __future__ import annotations
import datetime, json, re, threading, time
from typing import Any

KINDS = ("list", "record", "form")
TYPES = ("string", "integer", "number", "boolean", "date")
OPS = {"string": ("eq", "contains"), "integer": ("eq", "min", "max"), "number": ("eq", "min", "max"),
       "boolean": ("eq",), "date": ("eq", "min", "max")}
QUERY = ("filters", "sort", "offset", "limit")           # what a list command gets from KORA besides its own parameters
MAX_PAGE = 200
MAX_FILTERS = 12
SHOWN = "shown_to_person"
_lock = threading.Lock()


class ViewError(Exception):
    """Something about a view cannot be done as asked. status is the HTTP status; problems names fields."""

    def __init__(self, message: str, status: int = 422, problems: dict | None = None):
        super().__init__(message)
        self.status, self.problems = status, problems or {}


# ------------------------------------------------------------------ the declaration
def declared(view, params: dict | None, level: str, name: str = "") -> dict | None:
    """Check a view as a gateway declares it and return it in one shape. Raises ValueError with what is wrong:
    a gateway with a broken view does not load, so nobody meets it at a click."""
    if view is None or view is False:
        return None
    if view is True:
        view = {"kind": "form" if level == "draft" else "record"}
    if not isinstance(view, dict):
        raise ValueError(f"{name}: view must be a mapping")
    kind = view.get("kind")
    if kind not in KINDS:
        raise ValueError(f"{name}: view kind must be one of {', '.join(KINDS)}")
    out: dict = {"kind": kind}
    if isinstance(view.get("title"), str) and view["title"].strip():
        out["title"] = view["title"].strip()[:120]
    if kind == "form":
        if level != "draft":
            raise ValueError(f"{name}: a form belongs to a draft command; the person's entries wait for approval")
        return out
    if level != "read":
        raise ValueError(f"{name}: a {kind} belongs to a read command")
    if kind == "record":
        out["fields"] = _columns(view.get("fields") or {}, name, plain=True)
        return out
    if not view.get("columns"):
        raise ValueError(f"{name}: a list names its columns")
    cols = _columns(view["columns"], name)
    out["columns"] = cols
    key = view.get("key")
    if key is not None:
        if key not in cols:
            raise ValueError(f"{name}: key {key!r} is not one of the columns")
        out["key"] = key
    detail = view.get("detail")
    if detail is not None:
        if not isinstance(detail, str) or not detail or "key" not in out:
            raise ValueError(f"{name}: detail names a command of the same gateway and needs key")
        out["detail"] = detail
    page = view.get("page", 25)
    if isinstance(page, bool) or not isinstance(page, int) or not 1 <= page <= MAX_PAGE:
        raise ValueError(f"{name}: page must be a number from 1 to {MAX_PAGE}")
    out["page"] = page
    for q in QUERY:
        if q in (params or {}):
            raise ValueError(f"{name}: {q} is passed by KORA and cannot be a parameter of a list command")
    return out


def _columns(raw, name: str, plain: bool = False) -> dict:
    if not isinstance(raw, dict):
        raise ValueError(f"{name}: columns must be a mapping of name to description")
    out = {}
    for col, spec in raw.items():
        spec = {"label": spec} if isinstance(spec, str) else dict(spec or {})
        if not isinstance(col, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", col):
            raise ValueError(f"{name}: {col!r} is not a column name")
        kind = spec.get("type", "string")
        if kind not in TYPES:
            raise ValueError(f"{name}: column {col} has the unknown type {kind!r}")
        c = {"label": str(spec.get("label") or col)[:80], "type": kind}
        if not plain:
            c["filter"], c["sort"] = bool(spec.get("filter")), bool(spec.get("sort"))
            enum = spec.get("enum")
            if enum is not None:
                if not isinstance(enum, list) or not enum or len(enum) > 200:
                    raise ValueError(f"{name}: enum of column {col} must be a list of up to 200 values")
                c["enum"] = list(enum)
        out[col] = c
    return out


# ------------------------------------------------------------------ what the person's screen is told
def describe(full: str, spec: dict) -> dict:
    """The view of a command as the browser needs it: labels, types and what can be filtered. No data."""
    view = spec.get("view")
    if not view:
        raise ViewError(f"{full} has no view", 404)
    out = {"kind": view["kind"], "command": full, "title": view.get("title") or spec.get("description") or full}
    if view["kind"] == "form":
        out["fields"] = fields(spec)
    elif view["kind"] == "record":
        out["fields"] = [{"name": n, **c} for n, c in view["fields"].items()]
    else:
        out["columns"] = [{"name": n, **c} for n, c in view["columns"].items()]
        out["page"] = view["page"]
        gw = full.partition(".")[0]
        if view.get("key"):
            out["key"] = view["key"]
        if view.get("detail"):
            out["detail"] = f"{gw}.{view['detail']}"
        out["params"] = fields(spec)
    return out


def fields(spec: dict) -> list[dict]:
    """The parameters of a command as form fields. The words are those of JSON Schema, which the model is told too."""
    out = []
    for name, p in (spec.get("params") or {}).items():
        p = dict(p) if isinstance(p, dict) else {"type": p}
        kind = p.get("type", "string")
        if kind == "string" and p.get("format") == "date":
            kind = "date"
        f = {"name": name, "label": str(p.get("title") or name), "type": kind if kind in TYPES else "string",
             "required": bool(p.get("required"))}
        for k in ("enum", "minimum", "maximum", "maxLength", "default", "description"):
            if k in p:
                f[k] = p[k]
        out.append(f)
    return out


# ------------------------------------------------------------------ the one place that checks values
def _value(kind: str, v):
    """A value as its type wants it, or ValueError. Text from a form and numbers from a model both pass."""
    if kind == "boolean":
        if isinstance(v, bool):
            return v
        if isinstance(v, str) and v.strip().lower() in ("true", "false", "yes", "no", "1", "0"):
            return v.strip().lower() in ("true", "yes", "1")
        raise ValueError("must be yes or no")
    if kind in ("integer", "number"):
        if isinstance(v, bool):
            raise ValueError("must be a number")
        if isinstance(v, str):
            v = v.strip().replace(",", ".")
        try:
            n = float(v)
        except (TypeError, ValueError):
            raise ValueError("must be a number") from None
        if n != n or n in (float("inf"), float("-inf")):
            raise ValueError("must be a number")
        if kind == "integer":
            if n != int(n):
                raise ValueError("must be a whole number")
            return int(n)
        return n
    if kind == "date":
        try:
            return datetime.date.fromisoformat(str(v).strip()).isoformat()
        except ValueError:
            raise ValueError("must be a date written as YYYY-MM-DD") from None
    if isinstance(v, (dict, list)):
        raise ValueError("must be text")
    return str(v)


def check_values(spec: dict, values: dict | None) -> tuple[dict, dict]:
    """Values for a command against its parameters: (the clean values, {field: what is wrong}). Unknown names are
    dropped, as the gateway drops them. An empty text counts as missing."""
    values = values if isinstance(values, dict) else {}
    clean, problems = {}, {}
    for f in fields(spec):
        name, v = f["name"], values.get(f["name"])
        if v is None or (isinstance(v, str) and not v.strip()):
            if f["required"]:
                problems[name] = "is required"
            continue
        try:
            v = _value(f["type"], v)
        except ValueError as e:
            problems[name] = str(e); continue
        if "enum" in f and v not in f["enum"]:
            problems[name] = "must be one of: " + ", ".join(str(x) for x in f["enum"][:30]); continue
        lo, hi = f.get("minimum"), f.get("maximum")
        if lo is not None and v < lo:
            problems[name] = f"must be {lo} or more"; continue
        if hi is not None and v > hi:
            problems[name] = f"must be {hi} or less"; continue
        if isinstance(v, str) and len(v) > int(f.get("maxLength") or 4000):
            problems[name] = f"must be {int(f.get('maxLength') or 4000)} characters or fewer"; continue
        clean[name] = v
    return clean, problems


def check_query(view: dict, args: dict | None) -> dict:
    """The query of a list against its columns. Returns filters, sort, offset and limit as the command gets them."""
    args = args if isinstance(args, dict) else {}
    cols = view["columns"]
    filters = args.get("filters") or []
    if not isinstance(filters, list) or len(filters) > MAX_FILTERS:
        raise ViewError(f"filters must be a list of up to {MAX_FILTERS} entries")
    out = []
    for f in filters:
        if isinstance(f, dict):
            f = [f.get("column"), f.get("op", "eq"), f.get("value")]
        if not isinstance(f, (list, tuple)) or len(f) != 3:
            raise ViewError("a filter is [column, op, value]")
        col, op, value = f
        if col not in cols or not cols[col]["filter"]:
            names = ", ".join(n for n, c in cols.items() if c["filter"]) or "none"
            raise ViewError(f"this list cannot be filtered by {col!r}; it filters by: {names}")
        kind = cols[col]["type"]
        if op not in OPS[kind]:
            raise ViewError(f"{col} cannot be filtered with {op!r}; possible: {', '.join(OPS[kind])}")
        try:
            value = _value(kind, value)
        except ValueError as e:
            raise ViewError(f"{col} {e}") from None
        if "enum" in cols[col] and op == "eq" and value not in cols[col]["enum"]:
            raise ViewError(f"{col} must be one of: " + ", ".join(str(x) for x in cols[col]["enum"][:30]))
        out.append([col, op, value])
    sort = args.get("sort")
    if sort is not None and sort != "":
        col = str(sort).lstrip("-")
        if not isinstance(sort, str) or col not in cols or not cols[col]["sort"]:
            names = ", ".join(n for n, c in cols.items() if c["sort"]) or "none"
            raise ViewError(f"this list cannot be sorted by {col!r}; it sorts by: {names}")
    else:
        sort = None
    offset, limit = args.get("offset", 0), args.get("limit", view["page"])
    for n, v in (("offset", offset), ("limit", limit)):
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > 10_000_000:
            raise ViewError(f"{n} must be a number from 0")
    return {"filters": out, "sort": sort, "offset": offset, "limit": max(1, min(limit, MAX_PAGE))}


# ------------------------------------------------------------------ a worker asks for a view
def intercept(store, job: dict, skill, full: str, spec: dict, args: dict):
    """A worker called a command that has a view. Returns what the worker is told instead of the command's result,
    or None where the call goes on as usual (a form whose values are complete becomes a draft).
    The view is noted at the request, so the person's screen can open it; the system is not called here."""
    view = spec["view"]
    own = {k: v for k, v in args.items() if k not in QUERY}
    if view["kind"] == "form":
        clean, problems = check_values(spec, own)
        if not problems:
            return None
        block = {"kind": "form", "skill": skill.name, "command": full, "values": clean,
                 "problems": {k: v for k, v in problems.items()}}
        told = {SHOWN: "form", "missing_or_wrong": sorted(problems),
                "note": "KORA shows the person a form with what you understood filled in. Nothing was drafted yet: the "
                        "person completes the form and sends it. Say that in one sentence; do not ask for the values again."}
    else:
        clean, problems = check_values(spec, own)
        if problems:                                    # e.g. a record without the id of what to show
            return {SHOWN: None, "problems": problems, "note": "Nothing was shown: name the missing values and call again."}
        query = check_query(view, args) if view["kind"] == "list" else {}
        block = {"kind": view["kind"], "skill": skill.name, "command": full, "args": clean,
                 **({"filters": query["filters"], "sort": query["sort"]} if view["kind"] == "list" else {})}
        told = {SHOWN: view["kind"],
                "note": "KORA shows this to the person directly. You do not get its content and must not describe it; "
                        "say in one sentence that it is shown and what they can do with it (filter, sort, open a row)."}
    if not job.get("turn"):
        told = {SHOWN: None, "note": "Nobody is looking at this run, so the view was not shown."}
    else:
        add_block(store, job["turn"], block)
    store.audit(user=job["user"], job=job["id"], skill=skill.name, kind="view.shown", command=full, view=view["kind"])
    return told


def add_block(store, tid: int, block: dict) -> None:
    with _lock:
        t = store.turn(tid) or {}
        have = blocks_of(t)
        if block not in have and len(have) < 8:
            store.set_turn(tid, blocks=json.dumps(have + [block], default=str))


def blocks_of(turn: dict | None) -> list[dict]:
    raw = (turn or {}).get("blocks")
    if not raw:
        return []
    try:
        out = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return []
    return out if isinstance(out, list) else []


# ------------------------------------------------------------------ a person clicks: a job without a worker
def _command(kora, ident, skill_name: str, full: str, kinds: tuple):
    from . import gateway
    skill = kora.skills.get(skill_name) if isinstance(skill_name, str) else None
    if skill is None or not isinstance(full, str):
        raise ViewError("no such skill or command", 404)
    kora.access.admit(ident, skill.name)                 # AccessDenied: the caller turns it into 403
    if full not in skill.gateway_commands:
        raise ViewError(f"the skill {skill.name} does not include {full}", 403)
    try:
        spec = gateway.command_spec(full)
    except KeyError:
        raise ViewError("no such skill or command", 404) from None
    view = spec.get("view")
    if not view or view["kind"] not in kinds:
        raise ViewError(f"{full} has no view that can be opened this way", 404)
    return skill, spec, view


def _direct(kora, ident, skill, full: str, args: dict):
    """Run one command for a person, as a job that no worker and no model takes part in."""
    from . import gateway
    store = kora.store
    jid = store.add_job(conversation=None, turn=None, skill=skill.name, task="view", source="view", ident=ident,
                        model="", profile=skill.permission, status="running")
    store.set_job(jid, started=time.time())
    try:
        out = gateway.invoke(store, kora.skills, jid, full, args)
    except Exception as e:
        store.set_job(jid, status="failed", finished=time.time(), error=type(e).__name__)
        raise
    store.set_job(jid, status="done", finished=time.time())
    if store.private:
        store.vault.drop("jobs", jid)
    return out


def _for(skill, full: str, spec: dict) -> dict:
    """describe() for one skill: a row opens only if the skill includes the detail command, and the page is told
    which parameter of that command takes the key."""
    from . import gateway
    out = {**describe(full, spec), "skill": skill.name}
    detail = out.get("detail")
    if detail:
        try:
            params = gateway.command_spec(detail).get("params") or {} if detail in skill.gateway_commands else None
        except KeyError:
            params = None
        if params is None:
            out.pop("detail")
        else:
            need = [n for n, p in params.items() if isinstance(p, dict) and p.get("required")]
            out["detail_param"] = need[0] if need else out["key"]
    return out


def describe_for(kora, ident, skill_name: str, full: str) -> dict:
    skill, spec, _ = _command(kora, ident, skill_name, full, KINDS)
    return _for(skill, full, spec)


def available(kora, ident) -> list[dict]:
    """The lists and forms a person can open without asking: those of the skills their roles include."""
    from . import gateway
    from .access import AccessDenied
    out = []
    for name in sorted(kora.skills):
        skill = kora.skills[name]
        try:
            kora.access.admit(ident, name)
        except AccessDenied:
            continue
        for full in skill.gateway_commands:
            try:
                spec = gateway.command_spec(full)
            except KeyError:
                continue
            view = spec.get("view")
            if view and view["kind"] in ("list", "form"):
                out.append({"skill": name, "command": full, "kind": view["kind"],
                            "title": view.get("title") or spec.get("description") or full})
    return out


def open_view(kora, ident, skill_name: str, full: str, args: dict | None, query: dict | None = None) -> dict:
    """A list page or a record, read for the person who asks. No model takes part."""
    skill, spec, view = _command(kora, ident, skill_name, full, ("list", "record"))
    clean, problems = check_values(spec, args)
    if problems:
        raise ViewError("; ".join(f"{k} {v}" for k, v in sorted(problems.items())), problems=problems)
    out = {**_for(skill, full, spec), "args": clean}
    if view["kind"] == "record":
        res = _direct(kora, ident, skill, full, clean)
        if isinstance(res, list):                       # a lookup that answers with a list of one
            res = res[0] if res else None
        if not isinstance(res, dict):
            raise ViewError("nothing found", 404)
        return {**out, "record": res}
    q = check_query(view, query)
    res = _direct(kora, ident, skill, full, {**clean, **q})
    if isinstance(res, list):                           # a small list whose command returns everything at once
        res = here(view, res, q)
    if not isinstance(res, dict) or not isinstance(res.get("rows"), list):
        raise ViewError(f"{full} did not return rows", 502)
    rows = [r for r in res["rows"] if isinstance(r, dict)][:q["limit"]]
    total = res.get("total")
    return {**out, **q, "rows": rows, "total": total if isinstance(total, int) and not isinstance(total, bool) else None}


def here(view: dict, rows: list, q: dict) -> dict:
    """Filter, sort and page in KORA, for a command that returns its whole list. Only right for small lists: a
    command over a large table takes the query itself and lets its system do the work."""
    rows = [r for r in rows if isinstance(r, dict)]

    def keep(r):
        for col, op, want in q["filters"]:
            have = r.get(col)
            if have is None:
                return False
            try:
                if op == "contains":
                    ok = str(want).lower() in str(have).lower()
                elif op == "eq":
                    ok = str(have).lower() == str(want).lower() if isinstance(want, str) else have == want
                else:
                    have = _value(view["columns"][col]["type"], have)
                    ok = have >= want if op == "min" else have <= want
            except (ValueError, TypeError):
                return False
            if not ok:
                return False
        return True
    rows = [r for r in rows if keep(r)]
    if q["sort"]:
        col = q["sort"].lstrip("-")
        rows.sort(key=lambda r: (r.get(col) is None, r.get(col) if not isinstance(r.get(col), str) else r.get(col).lower()),
                  reverse=q["sort"].startswith("-"))
    return {"rows": rows[q["offset"]:q["offset"] + q["limit"]], "total": len(rows)}


def submit(kora, ident, skill_name: str, full: str, values: dict | None) -> dict:
    """The person sent a form. The values are checked here and become a draft; no model reads or changes them."""
    skill, spec, _ = _command(kora, ident, skill_name, full, ("form",))
    clean, problems = check_values(spec, values)
    if problems:
        raise ViewError("the form is not complete", problems=problems)
    res = _direct(kora, ident, skill, full, clean)
    return res if isinstance(res, dict) else {"result": res}


# ------------------------------------------------------------------ a sentence becomes a query
PROMPT = """You turn one sentence of a person into a query on a list. You see the columns, never the rows.
Columns (name, type, what is possible):
{columns}
Current query: {current}
Answer with one JSON object and nothing else:
{{"filters": [["<column>", "<op>", <value>]], "sort": "<column>" or "-<column>" for descending or null, "open": <key of one row to open, or null>, "unclear": "<empty, or a short question back in the person's language>"}}
Ops: eq, contains (text), min, max (numbers and dates, written YYYY-MM-DD). Keep the current filters unless the person replaces or removes them. "all", "reset" or "no filter" means no filters. Use only what the columns allow; if the sentence asks for something else, say so in unclear."""


def translate(kora, ident, skill_name: str, full: str, text: str, current: dict | None) -> dict:
    """What a sentence like "only open ones over 1500, newest first" means for a list. A small model translates,
    KORA checks the outcome against the columns. Without a model, a few fixed patterns are understood."""
    skill, spec, view = _command(kora, ident, skill_name, full, ("list",))
    if not isinstance(text, str) or not text.strip() or len(text) > 500:
        raise ViewError("the sentence must be text of up to 500 characters")
    now = check_query(view, {k: (current or {}).get(k) for k in ("filters", "sort")})
    raw, engine = None, kora.engine
    if hasattr(engine, "complete"):
        cols = "\n".join(f"- {n}: {c['type']}" + (", filter" if c["filter"] else "") + (", sort" if c["sort"] else "")
                         + (f", one of {json.dumps(c['enum'][:40])}" if c.get("enum") else "") + f" ({c['label']})"
                         for n, c in view["columns"].items())
        model = skill.model if skill.local_only else ((kora.cfg.general or {}).get("light") or skill.model)
        r = engine.complete(PROMPT.format(columns=cols, current=json.dumps({"filters": now["filters"], "sort": now["sort"]})),
                            [{"role": "user", "content": text.strip()}], model, max_tokens=400)
        kora._count("view", model, skill.name, r)
        m = re.search(r"\{.*\}", r.text or "", re.S)
        try:
            raw = json.loads(m.group(0)) if m else None
        except ValueError:
            raw = None
    else:
        raw = by_rules(view, text, now)
    kora.store.audit(user=ident.user, job=None, skill=skill.name, kind="view.translated", command=full)
    if not isinstance(raw, dict):
        return {"unclear": "I could not turn that into a filter.", **{k: now[k] for k in ("filters", "sort")}}
    if isinstance(raw.get("unclear"), str) and raw["unclear"].strip():
        return {"unclear": raw["unclear"].strip()[:300], **{k: now[k] for k in ("filters", "sort")}}
    try:
        q = check_query(view, {"filters": raw.get("filters") or [], "sort": raw.get("sort")})
    except ViewError as e:
        return {"unclear": str(e), **{k: now[k] for k in ("filters", "sort")}}
    out: dict[str, Any] = {"filters": q["filters"], "sort": q["sort"]}
    if raw.get("open") not in (None, "") and view.get("detail"):
        out["open"] = raw["open"]
    return out


def by_rules(view: dict, text: str, now: dict) -> dict:
    """The offline stand-in for the model: "customer Pixel", "qty over 5", "sort by day descending", "reset"."""
    t, cols = text.strip().lower(), view["columns"]
    if re.search(r"\b(reset|all|no filter|alle|zurücksetzen|ohne filter)\b", t):
        return {"filters": [], "sort": None}
    filters, sort, hit = {(f[0], f[1]): f for f in now["filters"]}, now["sort"], False
    names = {n: n for n in cols} | {c["label"].lower(): n for n, c in cols.items()}
    pat = "|".join(sorted((re.escape(n) for n in names), key=len, reverse=True))
    m = re.search(rf"(?:sort(?:ed)?|order|sortier\w*)\s+(?:by|nach)?\s*({pat})\b(.*)", t)
    if m:
        desc = bool(re.search(r"desc|newest|highest|largest|absteigend|neueste|höchste", m.group(2)))
        sort, hit, t = ("-" if desc else "") + names[m.group(1)], True, t[:m.start()]
    for m in re.finditer(rf"\b({pat})\s+(over|above|from|at least|min|ab|über|under|below|up to|max|bis|unter|contains|enthält|is|=|:)?\s*\"?([^\",;]+?)\"?(?=\s+(?:and|und)\s+|[,;]|$)", t):
        col, word, value = names[m.group(1)], (m.group(2) or "").strip(), m.group(3).strip()
        kind = cols[col]["type"]
        if word in ("over", "above", "from", "at least", "min", "ab", "über"):
            op = "min"
        elif word in ("under", "below", "up to", "max", "bis", "unter"):
            op = "max"
        else:
            op = "contains" if kind == "string" and "enum" not in cols[col] else "eq"
        if "enum" in cols[col]:                          # the person writes "pixel arcade", the system "Pixel Arcade"
            value = next((e for e in cols[col]["enum"] if str(e).lower() == value or value in str(e).lower()), value)
        filters[(col, op)] = [col, op, value]; hit = True
    if not hit:
        return {"unclear": "I could not turn that into a filter. Name a column and a value, or say how to sort."}
    return {"filters": list(filters.values()), "sort": sort}
