"""Report: the figures of an installation for a period, to publish or to compare.

`kora report --days 30` reads what KORA counts anyway and prints it as one table: runs, tokens and cost per
skill, how many scheduled runs the pre-check ended without a model, what became of the drafts, what was
refused. It holds numbers and the names you gave your skills, models and commands, and nothing else: no person,
no question, no answer, no argument of a call. `--anonymous` replaces those names too.

Jobs, approvals and audit entries are kept for KORA_KEEP_DAYS (90 in privacy mode), the usage numbers for 400
days: a period longer than that counts what is left.
"""
from __future__ import annotations
import statistics, time


def _share(part: float, whole: float) -> float | None:
    return round(part / whole, 3) if whole else None


def build(kora, days: int = 30, anonymous: bool = False) -> dict:
    days = max(1, min(int(days), 400))
    since = time.time() - days * 86400
    q, usage = kora.store.q, kora.usage(days)
    names: dict[str, dict[str, str]] = {"skill": {}, "model": {}, "command": {}}

    def alias(kind: str, value):
        if not anonymous or value is None:
            return value
        return names[kind].setdefault(value, f"{kind}-{len(names[kind]) + 1}")
    for s in usage["skills"]:                       # numbered by tokens, so the order tells nothing more than the table
        alias("skill", s["skill"]), alias("model", s["model"])

    jobs: dict[str, dict] = {}
    for r in q("SELECT skill, source, status, count(*) n FROM jobs WHERE created>? GROUP BY skill, source, status", (since,)):
        if r["skill"] in ("plan", "earlier", "(unknown)"):
            continue
        j = jobs.setdefault(r["skill"], {"runs": 0, "scheduled": 0, "ended_by_precheck": 0, "failed": 0, "refused": 0})
        n = r["n"]
        if r["status"] == "rejected":
            j["refused"] += n
            continue
        j["runs"] += n
        j["scheduled"] += n if r["source"] == "schedule" else 0
        j["ended_by_precheck"] += n if r["status"] == "empty" else 0
        j["failed"] += n if r["status"] == "failed" else 0

    skills = []
    for s in usage["skills"]:
        j = jobs.pop(s["skill"], None) or {"runs": 0, "scheduled": 0, "ended_by_precheck": 0, "failed": 0, "refused": 0}
        skills.append({"skill": alias("skill", s["skill"]), "model": alias("model", s["model"]), **j,
                       "model_runs": s["calls"], "tokens": s["tokens"], "tokens_per_run": s["per_run"]["tokens"],
                       "cache_share": _share(s["cache_read"], s["tokens_in"]),
                       "cost": s["cost"] if usage["priced"] and not s["unpriced"] else None, "cost_per_run": s["per_run"]["cost"]})
    for name, j in sorted(jobs.items()):            # skills that ran without a model call: every run ended by the pre-check
        skills.append({"skill": alias("skill", name), "model": None, **j, "model_runs": 0, "tokens": 0, "tokens_per_run": 0,
                       "cache_share": None, "cost": 0.0 if usage["priced"] else None, "cost_per_run": None})

    drafts: dict[str, dict] = {}
    waits = []
    for r in q("SELECT gateway, command, status, created, decided FROM approvals WHERE created>?", (since,)):
        d = drafts.setdefault(f"{r['gateway']}.{r['command']}", {"drafts": 0, "approved": 0, "rejected": 0, "expired": 0, "waiting": 0, "failed": 0})
        d["drafts"] += 1
        key = {"applied": "approved", "rejected": "rejected", "expired": "expired", "pending": "waiting", "applying": "waiting"}.get(r["status"], "failed")
        d[key] += 1
        if r["decided"] and r["status"] in ("applied", "rejected"):
            waits.append((r["decided"] - r["created"]) / 60)
    all_drafts = {k: sum(d[k] for d in drafts.values()) for k in ("drafts", "approved", "rejected", "expired", "waiting", "failed")}

    kinds = {r["kind"]: r["n"] for r in q("SELECT kind, count(*) n FROM audit WHERE ts>? GROUP BY kind", (since,))}
    runs = sum(s["runs"] for s in skills)
    scheduled = sum(s["scheduled"] for s in skills)
    empty = sum(s["ended_by_precheck"] for s in skills)
    total = usage["total"]
    return {
        "report": "kora-report", "version": 1, "days": days, "since": usage["since"], "anonymous": anonymous,
        "currency": usage["currency"],
        "totals": {"requests": kinds.get("ask", 0), "runs": runs, "scheduled_runs": scheduled, "ended_by_precheck": empty,
                   "precheck_share": _share(empty, scheduled), "failed_runs": sum(s["failed"] for s in skills),
                   "tokens": total["tokens"], "cache_share": _share(total["cache_read"], total["tokens_in"]),
                   "cost": total["cost"] if usage["priced"] else None, "unpriced_tokens": total["unpriced"],
                   "cost_per_run": round(total["cost"] / runs, 5) if usage["priced"] and runs else None},
        "by_task": [{"task": k["kind"], "calls": k["calls"], "tokens": k["tokens"], "cost": k["cost"] if usage["priced"] else None,
                     "share_of_tokens": _share(k["tokens"], total["tokens"])} for k in usage["kinds"]],
        "by_model": [{"model": alias("model", m["model"]), "quality": m.get("quality"), "calls": m["calls"], "tokens": m["tokens"],
                      "cost": m["cost"] if usage["priced"] else None} for m in usage["models"]],
        "skills": skills,
        "drafts": {**all_drafts, "approved_share": _share(all_drafts["approved"], all_drafts["approved"] + all_drafts["rejected"]),
                   "minutes_to_decision_median": round(statistics.median(waits), 1) if waits else None,
                   "by_command": [{"command": alias("command", c), **d} for c, d in sorted(drafts.items())]},
        "stopped": {"requests_refused_by_role": kinds.get("admission.denied", 0), "calls_refused_by_gateway": kinds.get("gateway.denied", 0),
                    "guard_warnings": kinds.get("guard.suspect", 0), "guard_blocks": kinds.get("guard.blocked", 0)},
    }


def _n(v, digits: int = 0) -> str:
    return "–" if v is None else (f"{v:,.{digits}f}" if digits else f"{v:,}")


def _pct(v) -> str:
    return "–" if v is None else f"{v * 100:.0f} %"


def table(r: dict) -> str:
    t, cur = r["totals"], r["currency"] or ""
    out = [f"KORA report: {r['days']} days since {r['since']}" + (" (names replaced)" if r["anonymous"] else ""), "",
           f"requests {_n(t['requests'])} · runs {_n(t['runs'])} · scheduled {_n(t['scheduled_runs'])}, of these ended by the pre-check "
           f"without a model: {_n(t['ended_by_precheck'])} ({_pct(t['precheck_share'])}) · failed {_n(t['failed_runs'])}",
           f"tokens {_n(t['tokens'])} · from the cache {_pct(t['cache_share'])} · cost {_n(t['cost'], 2)} {cur} · per run {_n(t['cost_per_run'], 4)} {cur}", ""]
    head = f"{'skill':<22}{'model':<12}{'runs':>7}{'pre-check':>11}{'failed':>8}{'tokens/run':>12}{'cache':>8}{'cost/run':>11}{'cost':>10}"
    out += [head, "-" * len(head)]
    for s in r["skills"]:
        out.append(f"{str(s['skill'])[:21]:<22}{str(s['model'] or '–')[:11]:<12}{_n(s['runs']):>7}{_n(s['ended_by_precheck']):>11}{_n(s['failed']):>8}"
                   f"{_n(s['tokens_per_run']):>12}{_pct(s['cache_share']):>8}{_n(s['cost_per_run'], 4):>11}{_n(s['cost'], 2):>10}")
    out += ["", "by task: " + " · ".join(f"{k['task']} {_pct(k['share_of_tokens'])}" for k in r["by_task"]) or "by task: –"]
    d = r["drafts"]
    out += ["", f"drafts {_n(d['drafts'])} · approved {_n(d['approved'])} · rejected {_n(d['rejected'])} · expired {_n(d['expired'])} · waiting {_n(d['waiting'])}"
                f" · approved of decided {_pct(d['approved_share'])} · median to decision {_n(d['minutes_to_decision_median'], 1)} min"]
    for c in d["by_command"]:
        out.append(f"  {c['command']}: {c['drafts']} drafts, {c['approved']} approved, {c['rejected']} rejected")
    s = r["stopped"]
    out += ["", f"stopped: {_n(s['requests_refused_by_role'])} requests outside the person's roles · {_n(s['calls_refused_by_gateway'])} calls refused by "
                f"a gateway · {_n(s['guard_warnings'])} guard warnings · {_n(s['guard_blocks'])} guard blocks",
            "", "Numbers only: no person, no question, no answer." + ("" if r["anonymous"] else " Names of skills, models and commands are yours: --anonymous replaces them.")]
    return "\n".join(out)
