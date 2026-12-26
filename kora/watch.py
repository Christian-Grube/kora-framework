"""The watch (1.19): fixed rules over numbers KORA keeps anyway. No model looks at anything and no text is read:
the rules count jobs, drafts, tokens and audit kinds. They find work that runs twice, work that was left lying,
and money that goes where nobody looked. The watch reports; it stops nothing and changes nothing."""
import calendar
import json
import threading
import time

DAY = 86400
NOT_SKILLS = ("plan", "earlier", "(unknown)")

TEXT = {
    "repeat": "The scheduled skill {skill} ran {runs} times in 24 hours and used {tokens} tokens without anything new coming of it.",
    "duplicates": "{n} drafts for {command} about the same thing wait for approval.",
    "stuck": "{n} jobs have been waiting or running for more than 30 minutes, the oldest for {minutes} minutes.",
    "expiring": "{n} drafts expire within 24 hours without a decision, the first in {hours} hours.",
    "planner": "In 7 days the planner left out a part of a request {left_out} times and cut a plan {cut} times.",
    "cost_jump": "One run of {skill} takes {now} tokens, {factor} times the {before} of the week before.",
    "budget_reached": "The budget of this month is used up: {spent} of {month} {currency}.",
    "budget_held": "The budget of this month is used up: {spent} of {month} {currency}. Scheduled runs are held.",
    "budget_stopped": "The budget of this month is used up: {spent} of {month} {currency}. New requests and scheduled runs are held.",
    "model_down": "Model {skill} is not reachable since {minutes} min ({why}). {waiting} job(s) wait for it.",
    "budget_forecast": "At this pace the month ends at about {forecast} {currency}, above the budget of {month}.",
    "cache": "{skill} asks the model {requests} times per run, but only {share} % of what it sends is read from the prompt cache.",
    "failures": "{failed} of {runs} runs of {skill} failed in 24 hours.",
    "rubber_stamp": "In 7 days {quick} of {of} approved drafts were approved within {seconds} seconds of being opened. People may be approving without reading.",
    "rubber_stamp_person": "{skill} approved {quick} of {of} drafts within {seconds} seconds of opening them in 7 days.",
    "rejected": "{rejected} of {of} drafts of {skill} were rejected in 7 days. The skill needs work.",
    "skill_unused": "No worker ran the skill {skill} for {days} days ({roles}). Pause or remove it, so it keeps no rights nobody needs.",
    "skill_without_owner": "The skill {skill} names no owner. Nobody answers for it when its system changes.",
    "rule_candidate": "{decisions} drafts of {command} were decided by people in 7 days and none was rejected. A rule could take the plain cases.",
}


def _finding(rule: str, level: str, subject: str = "", **numbers) -> dict:
    return {"rule": rule, "level": level, "subject": subject, "key": f"{rule}:{subject}", **numbers,
            "text": TEXT[rule].format(skill=subject, command=subject, **numbers)}


def findings(kora, now: float | None = None) -> list[dict]:
    now = now or time.time()
    q, out = kora.store.q, []
    marks = lambda rows: ",".join("?" * len(rows))  # noqa: E731

    # ---- twice: a scheduled skill that keeps running although nothing new comes of it
    runs: dict[str, list] = {}
    for j in q("SELECT id, skill, tokens_in, tokens_out FROM jobs WHERE source='schedule' AND created>? AND status IN ('done','failed')",
               (now - DAY,)):
        if (j["tokens_in"] or 0) + (j["tokens_out"] or 0) > 0:
            runs.setdefault(j["skill"], []).append(j)
    for skill, js in runs.items():
        if len(js) < 3:
            continue
        ids = tuple(j["id"] for j in js)
        made = {r["job"] for r in q(f"SELECT job FROM approvals WHERE job IN ({marks(ids)})", ids)}
        again = q(f"SELECT count(*) n FROM audit WHERE kind='gateway.draft_exists' AND job IN ({marks(ids)})", ids)[0]["n"]
        s = kora.skills.get(skill)
        drafts = bool(s) and s.permission in ("draft", "act")
        if again >= 2 or (drafts and not made):
            out.append(_finding("repeat", "warn", skill, runs=len(js), duplicates=again,
                                tokens=sum((j["tokens_in"] or 0) + (j["tokens_out"] or 0) for j in js)))

    # ---- twice: several waiting drafts about the same thing
    same: dict[tuple, list] = {}
    for a in q("SELECT id, gateway, command, draft_key, summary FROM approvals WHERE status='pending' ORDER BY id"):
        same.setdefault((a["gateway"], a["command"], a.get("draft_key") or a["summary"]), []).append(a["id"])
    by_command: dict[str, list] = {}
    for (gw, cmd, _), ids in same.items():
        if len(ids) > 1:
            by_command.setdefault(f"{gw}.{cmd}", []).extend(ids)
    for command, ids in by_command.items():
        out.append(_finding("duplicates", "warn", command, n=len(ids), drafts=ids[:10]))

    # ---- left lying: jobs that do not move, drafts that run out
    old = q("SELECT min(created) first, count(*) n FROM jobs WHERE status IN ('waiting','running') AND created<?", (now - 1800,))[0]
    if old["n"]:
        out.append(_finding("stuck", "warn", n=old["n"], minutes=int((now - old["first"]) // 60)))
    late = q("SELECT min(expires) first, count(*) n FROM approvals WHERE status='pending' AND expires IS NOT NULL AND expires<?", (now + DAY,))[0]
    if late["n"]:
        out.append(_finding("expiring", "info", n=late["n"], hours=max(int((late["first"] - now) // 3600), 0)))
    plans = {r["kind"]: r["n"] for r in q("SELECT kind, count(*) n FROM audit WHERE ts>? AND kind IN ('plan.left_out','plan.cut') GROUP BY kind",
                                           (now - 7 * DAY,))}
    if sum(plans.values()) >= 3:
        out.append(_finding("planner", "info", left_out=plans.get("plan.left_out", 0), cut=plans.get("plan.cut", 0)))
    fails: dict[str, list] = {}
    for r in q("SELECT skill, status, count(*) n FROM jobs WHERE created>? AND status IN ('done','failed') GROUP BY skill, status", (now - DAY,)):
        if r["skill"] not in NOT_SKILLS:
            f = fails.setdefault(r["skill"], [0, 0])
            f[0] += r["n"] if r["status"] == "failed" else 0
            f[1] += r["n"]
    for skill, (failed, n) in fails.items():
        if n >= 5 and failed / n >= 0.4:
            out.append(_finding("failures", "warn", skill, failed=failed, runs=n))

    # ---- a model that is not reachable: its jobs wait
    for m in kora.health.view():
        out.append(_finding("model_down", "warn", m["model"], why=m["why"], waiting=m["waiting"],
                            minutes=max(int((now - (m["since"] or now)) / 60), 0)))

    # ---- money: a skill that got dearer, a cache that is not read, a budget that will not last
    day = lambda t: time.strftime("%Y-%m-%d", time.gmtime(t))  # noqa: E731
    week, before = {}, {}
    for r in kora.store.usage_rows(day(now - 13 * DAY)):
        if r["kind"] != "worker" or not r["skill"]:
            continue
        e = (week if r["day"] >= day(now - 6 * DAY) else before).setdefault(r["skill"], {"runs": 0, "requests": 0, "tin": 0, "tout": 0, "read": 0})
        e["runs"] += r["calls"] or 0; e["requests"] += r.get("requests") or r["calls"] or 0
        e["tin"] += r["tokens_in"] or 0; e["tout"] += r["tokens_out"] or 0; e["read"] += r.get("cache_read") or 0
    for skill, w in week.items():
        b = before.get(skill)
        if b and w["runs"] >= 5 and b["runs"] >= 5:
            was, is_ = (b["tin"] + b["tout"]) / b["runs"], (w["tin"] + w["tout"]) / w["runs"]
            if was > 0 and is_ / was >= 1.5:
                out.append(_finding("cost_jump", "warn", skill, before=round(was), now=round(is_), factor=round(is_ / was, 1)))
        if (getattr(kora.cfg, "prompt_cache", "off") != "off" and w["runs"] >= 10 and w["requests"] / w["runs"] >= 2
                and w["tin"] >= 20_000 and w["read"] / w["tin"] < 0.15):
            out.append(_finding("cache", "info", skill, requests=round(w["requests"] / w["runs"], 1), share=round(w["read"] / w["tin"] * 100)))
    budget = kora.cfg.budget or {}
    if budget.get("month") and budget.get("prices"):
        spent = kora.usage(1)["budget"]["spent"]
        t = time.gmtime(now)
        forecast = spent / t.tm_mday * calendar.monthrange(t.tm_year, t.tm_mon)[1]
        cur = (budget.get("currency") or "USD").upper()
        if spent >= budget["month"]:
            rule = {"hold_scheduled": "budget_held", "stop": "budget_stopped"}.get(budget.get("at_limit"), "budget_reached")
            out.append(_finding(rule, "warn", spent=round(spent, 2), month=budget["month"], currency=cur))
        elif t.tm_mday >= 3 and forecast > budget["month"]:
            out.append(_finding("budget_forecast", "warn", forecast=round(forecast, 2), month=budget["month"], currency=cur))

    # ---- approvals (1.28): drafts approved without reading, skills whose drafts are rejected, rules worth setting up
    from . import approvalstats
    for rule, subject, numbers in approvalstats.findings(kora, now):
        out.append(_finding(rule, "info" if rule == "rule_candidate" else "warn", subject, **numbers))

    # ---- skills over time (1.31): nobody ran it for long, nobody answers for it
    from . import skilllife
    for rule, subject, numbers in skilllife.findings(kora, now):
        out.append(_finding(rule, "info", subject, **numbers))
    return sorted(out, key=lambda f: (f["level"] != "warn", f["rule"], f["subject"]))


class Watch:
    """Remembers which findings were already reported, so the webhook and the audit name each of them once."""
    def __init__(self, kora):
        self.kora = kora
        self._at, self._last = 0.0, []
        self._lock = threading.Lock()

    def findings(self, fresh: bool = False) -> list[dict]:
        if fresh or time.time() - self._at > 30:        # the status asks every few seconds
            self._last, self._at = findings(self.kora), time.time()
        return self._last

    def sweep(self) -> list[dict]:
        """Hourly, by the scheduler's leader: what is new since the last sweep goes to the audit and the webhook."""
        from . import gateway
        with self._lock:
            return self._sweep(gateway)

    def _sweep(self, gateway) -> list[dict]:
        store = self.kora.store
        r = store.one("SELECT content FROM settings WHERE name='watch'")
        try:
            seen = set(json.loads(r["content"])) if r else set()
        except (ValueError, TypeError):
            seen = set()
        now = self.findings(fresh=True)
        new = [f for f in now if f["key"] not in seen]
        for f in new:
            numbers = {k: v for k, v in f.items() if k not in ("text", "key", "drafts")}
            store.audit(user=None, job=None, skill=f["subject"] if f["subject"] in self.kora.skills else None, kind="watch.finding",
                        **{k: v for k, v in numbers.items() if k != "subject"})
            gateway.notify("watch.finding", {**numbers, "text": f["text"]})
        keys = json.dumps(sorted(f["key"] for f in now))
        if not store.changed("UPDATE settings SET content=?, version=coalesce(version,0)+1, updated=?, updated_by='watch' WHERE name='watch'",
                             (keys, time.time())):
            store.x("INSERT INTO settings(name,content,version,updated,updated_by) VALUES('watch',?,1,?,'watch')", (keys, time.time()))
        return new
