"""Speed (1.25): how long requests take, and where the time goes.

A request runs through phases one after the other: it waits for a planner, the orchestrator plans, the workers
run (side by side, chained steps one after the other), and with more than one job the orchestrator writes the
answer. Making KORA faster starts with knowing which phase is long. This view reads the times KORA writes
anyway, per request and per job, and gives the median and the 90th percentile of each phase:

- wait for planner: from the question to the moment a planner takes it (many questions at once)
- planning: the orchestrator's model call
- workers: from the end of planning to the start of the answer, chained steps included
- answer: the orchestrator's model call that joins several results (0 when one job answered)
- per job: waiting for a free worker, time in the model, time in gateway calls

Numbers only: no person, no question, no answer. Only requests people asked, not scheduled runs.
"""
from __future__ import annotations
import time


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    v = sorted(values)
    i = min(len(v) - 1, max(0, int(round(q * (len(v) - 1)))))
    return round(v[i], 2)


def _stat(values: list[float]) -> dict:
    values = [max(0.0, x) for x in values if x is not None]
    return {"n": len(values), "median": _pct(values, 0.5), "p90": _pct(values, 0.9)}


def build(kora, days: int = 7) -> dict:
    days = max(1, min(int(days), 400))
    since = time.time() - days * 86400
    q = kora.store.q
    turns = q("SELECT id, created, planned, plan_seconds, gather_seconds, finished FROM turns "
              "WHERE created>=? AND status='answered' AND finished IS NOT NULL", (since,))
    jobs = q("SELECT turn, skill, created, started, finished, tool_seconds, waits_for, status, parent FROM jobs "
             "WHERE created>=? AND source='prompt' AND started IS NOT NULL AND finished IS NOT NULL", (since,))
    ph = {k: [] for k in ("wait_for_planner", "planning", "workers", "answer", "total")}
    for t in turns:
        total = t["finished"] - t["created"]
        queue = (t["planned"] - t["created"]) if t["planned"] else 0.0
        plan, gather = t["plan_seconds"] or 0.0, t["gather_seconds"] or 0.0
        ph["total"].append(total)
        ph["wait_for_planner"].append(queue)
        if t["plan_seconds"] is not None:            # before 1.25 the planning time was not written
            ph["planning"].append(plan)
            ph["answer"].append(gather)
            ph["workers"].append(total - queue - plan - gather)
    jw = {k: [] for k in ("wait_for_worker", "model", "tools", "run")}
    per_skill: dict[str, dict[str, list]] = {}
    for j in jobs:
        run = j["finished"] - j["started"]
        tools = j["tool_seconds"] or 0.0
        if not j["waits_for"] and not j["parent"]:   # a chained step waits for its earlier steps, a delegated one for nothing
            jw["wait_for_worker"].append(j["started"] - j["created"])
        jw["run"].append(run)
        if j["tool_seconds"] is not None:
            jw["tools"].append(tools)
            jw["model"].append(run - tools)
        s = per_skill.setdefault(j["skill"], {"run": [], "tools": []})
        s["run"].append(run)
        if j["tool_seconds"] is not None:
            s["tools"].append(tools)
    phases = {k: _stat(v) for k, v in ph.items()}
    longest = max((k for k in ("wait_for_planner", "planning", "workers", "answer")), default=None,
                  key=lambda k: phases[k]["median"] or 0)
    return {"days": days, "requests": len(turns), "phases": phases, "jobs": {k: _stat(v) for k, v in jw.items()},
            "skills": sorted(({"skill": k, "runs": len(v["run"]), "run": _stat(v["run"]), "tools": _stat(v["tools"])}
                              for k, v in per_skill.items()), key=lambda x: -(x["run"]["median"] or 0)),
            "longest_phase": longest if turns and (phases[longest]["median"] or 0) > 0 else None}


def _s(x) -> str:
    return "–" if x is None else f"{x:.1f} s"


def table(r: dict) -> str:
    names = {"wait_for_planner": "wait for planner", "planning": "planning", "workers": "workers",
             "answer": "answer", "total": "total"}
    out = [f"KORA speed: {r['requests']} answered requests in {r['days']} days", "",
           f"{'phase':<20}{'median':>10}{'p90':>10}{'n':>7}", "-" * 47]
    for k, label in names.items():
        p = r["phases"][k]
        out.append(f"{label:<20}{_s(p['median']):>10}{_s(p['p90']):>10}{p['n']:>7}")
    out += ["", f"{'per job':<20}{'median':>10}{'p90':>10}{'n':>7}", "-" * 47]
    for k, label in (("wait_for_worker", "wait for worker"), ("model", "in the model"), ("tools", "in gateway calls"), ("run", "run")):
        p = r["jobs"][k]
        out.append(f"{label:<20}{_s(p['median']):>10}{_s(p['p90']):>10}{p['n']:>7}")
    if r["skills"]:
        out += ["", f"{'skill':<24}{'runs':>6}{'median':>10}{'p90':>10}{'tools':>10}", "-" * 60]
        for s in r["skills"]:
            out.append(f"{str(s['skill'])[:23]:<24}{s['runs']:>6}{_s(s['run']['median']):>10}{_s(s['run']['p90']):>10}{_s(s['tools']['median']):>10}")
    if r["longest_phase"]:
        out += ["", f"longest phase (median): {names[r['longest_phase']]}"]
    out += ["", "Numbers only: no person, no question, no answer. Requests people asked; scheduled runs are not counted."]
    return "\n".join(out)
