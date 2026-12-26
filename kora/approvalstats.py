"""How drafts are decided (1.28): numbers against approval fatigue.

Per command and per skill: how many drafts came, how many a rule let through, how many people approved,
rejected or let expire. Across all approvers: how often a draft was approved within a few seconds of being
opened. Per person only where kora.yaml says so (approvals.watch.people: true): numbers about how fast someone
works are numbers about a person, and in many companies the works council decides whether they are kept.
No text of a draft is read."""
from __future__ import annotations
import statistics
import time

from .approvalrules import DECIDER

DAY = 86400
DEFAULT_WATCH = {"min_decisions": 20, "seconds": 5, "share": 0.8, "people": False}
CANDIDATE = 50              # human decisions without one rejection before KORA suggests a rule


def watch_settings(cfg) -> dict:
    return {**DEFAULT_WATCH, **(((cfg.approvals or {}).get("watch")) or {})}


def build(kora, days: int = 30, now: float | None = None) -> dict:
    now = now or time.time()
    since = now - days * DAY
    w = watch_settings(kora.cfg)
    rows = kora.store.q("SELECT a.id, a.gateway, a.command, a.status, a.decided_by, a.created, a.decided, a.user, "
                        "(SELECT skill FROM jobs WHERE jobs.id=a.job) AS skill FROM approvals a WHERE a.created>?", (since,))
    seen: dict[tuple, float] = {}
    if rows:
        for r in kora.store.q("SELECT approval, user, min(at) at FROM approval_seen WHERE at>? GROUP BY approval, user", (since,)):
            seen[(r["approval"], r["user"])] = r["at"]
    rules = {r.decider for r in getattr(getattr(kora, "rules", None), "rules", [])}

    def blank():
        return {"drafts": 0, "by_rule": 0, "approved": 0, "rejected": 0, "expired": 0, "pending": 0, "_secs": []}

    by_cmd: dict[str, dict] = {}
    by_skill: dict[str, dict] = {}
    people: dict[str, dict] = {}
    quick = total = 0
    for r in rows:
        cmd = f"{r['gateway']}.{r['command']}"
        rule = (r["decided_by"] or "").startswith(DECIDER)
        for bucket in (by_cmd.setdefault(cmd, blank()), by_skill.setdefault(r["skill"] or "(unknown)", blank())):
            bucket["drafts"] += 1
            if r["status"] in ("pending", "applying"):
                bucket["pending"] += 1
            elif r["status"] == "expired":
                bucket["expired"] += 1
            elif rule:
                bucket["by_rule"] += 1
            elif r["status"] == "applied":
                bucket["approved"] += 1
            elif r["status"] == "rejected":
                bucket["rejected"] += 1
        if rule or not r["decided_by"] or r["status"] not in ("applied", "rejected"):
            continue
        opened = seen.get((r["id"], r["decided_by"]))
        secs = max(0.0, r["decided"] - opened) if opened and r["decided"] else None
        p = people.setdefault(r["decided_by"], {"decisions": 0, "approved": 0, "quick": 0, "_secs": []})
        p["decisions"] += 1
        p["approved"] += r["status"] == "applied"
        if secs is not None:
            by_cmd[cmd]["_secs"].append(secs)
            p["_secs"].append(secs)
            if r["status"] == "applied":
                total += 1
                if secs <= w["seconds"]:
                    quick += 1
                    p["quick"] += 1

    def done(b: dict) -> dict:
        secs = b.pop("_secs")
        human = b.get("approved", 0) + b.get("rejected", 0)
        b["rejected_share"] = round(b["rejected"] / human, 3) if human else None
        b["median_seconds"] = round(statistics.median(secs), 1) if secs else None
        return b

    commands = {k: done(v) for k, v in sorted(by_cmd.items())}
    skills = {k: done(v) for k, v in sorted(by_skill.items())}
    suggestions = [{"command": k, "decisions": v["approved"] + v["rejected"]}
                   for k, v in commands.items() if v["approved"] >= CANDIDATE and not v["rejected"]
                   and not any(r.command == k for r in getattr(getattr(kora, "rules", None), "rules", []))]
    out = {"days": days, "commands": commands, "skills": skills, "rules": sorted(x[len(DECIDER):] for x in rules),
           "approvers": {"approved_after_opening": total, "within_seconds": w["seconds"], "quick": quick,
                         "quick_share": round(quick / total, 3) if total else None},
           "suggestions": suggestions, "people_shown": bool(w["people"])}
    if w["people"]:
        out["people"] = {}
        for name, p in sorted(people.items()):
            secs = p.pop("_secs")
            out["people"][name] = {**p, "approved_share": round(p["approved"] / p["decisions"], 3),
                                   "median_seconds": round(statistics.median(secs), 1) if secs else None}
    return out


def findings(kora, now: float | None = None) -> list[tuple]:
    """For the watch: (rule, subject, numbers). Over the last 7 days."""
    w = watch_settings(kora.cfg)
    s = build(kora, 7, now)
    out = []
    a = s["approvers"]
    if a["approved_after_opening"] >= w["min_decisions"] and (a["quick_share"] or 0) >= w["share"]:
        out.append(("rubber_stamp", "", {"quick": a["quick"], "of": a["approved_after_opening"], "seconds": w["seconds"]}))
    for name, p in (s.get("people") or {}).items():
        if p["approved"] >= w["min_decisions"] and p["quick"] / max(1, p["approved"]) >= w["share"]:
            out.append(("rubber_stamp_person", name, {"quick": p["quick"], "of": p["approved"], "seconds": w["seconds"]}))
    for skill, b in s["skills"].items():
        human = b["approved"] + b["rejected"]
        if human >= 10 and b["rejected"] / human >= 0.4:
            out.append(("rejected", skill, {"rejected": b["rejected"], "of": human}))
    for c in s["suggestions"]:
        out.append(("rule_candidate", c["command"], {"decisions": c["decisions"]}))
    return out


def table(s: dict) -> str:
    lines = [f"Drafts of the last {s['days']} days", "",
             f"{'command':<34}{'drafts':>7}{'by rule':>9}{'approved':>10}{'rejected':>10}{'expired':>9}{'median s':>10}"]
    for k, v in s["commands"].items():
        lines.append(f"{k[:33]:<34}{v['drafts']:>7}{v['by_rule']:>9}{v['approved']:>10}{v['rejected']:>10}{v['expired']:>9}"
                     f"{(v['median_seconds'] if v['median_seconds'] is not None else '–'):>10}")
    a = s["approvers"]
    lines += ["", f"Approved within {a['within_seconds']} s of opening: {a['quick']} of {a['approved_after_opening']}"
              + (f" ({round(a['quick_share'] * 100)} %)" if a["quick_share"] is not None else "")]
    for c in s["suggestions"]:
        lines.append(f"{c['command']}: {c['decisions']} decisions, none rejected. A rule could take the plain cases.")
    if s.get("people"):
        lines += ["", f"{'approver':<20}{'decisions':>10}{'approved':>10}{'quick':>8}{'median s':>10}"]
        for n, p in s["people"].items():
            lines.append(f"{n[:19]:<20}{p['decisions']:>10}{p['approved']:>10}{p['quick']:>8}{(p['median_seconds'] if p['median_seconds'] is not None else '–'):>10}")
    return "\n".join(lines)
