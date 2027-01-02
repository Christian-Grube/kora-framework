"""What the schedule costs in a month (1.43).

A scheduled skill costs money only when its pre-check finds something to do: an empty run calls no model. So the
number of runs in the plan says little about the cost. This view puts together what KORA has counted in the last
30 days:

- how many runs the cron expression asks for in the next 30 days
- how many of the runs so far found work (a run that ended as "empty" did not)
- what a run with work took, at the prices of budget.prices

and answers the question people really have: what would it save to run it less often? Fewer runs do not mean less
work. The same mails arrive, they only wait longer and share a run. So the part of a run that is there every time
(instructions, tools, knowledge) gets less, and the part that grows with the work stays. The smallest run with work
seen so far stands for the first part.

An estimate from the past, not a promise. With little to go on it says so (early), and an entry that runs several
times a day gets no number before its first full day. Numbers only: no person, no text.
"""
from __future__ import annotations
import time

DAYS = 30                    # the month of the forecast, and how far back it looks
EARLY_DAYS, EARLY_RUNS = 7, 5           # with less than this it is a first estimate
OFTEN = 120                  # from this many runs a month (four a day) on, "less often" is a question worth an answer
OPEN = ("waiting", "running", "blocked")


def token_cost(p: dict, tin: int, tout: int, read: int = 0, write: int = 0) -> float:
    """tin counts everything the model read. What came from the cache costs less, what was written to it a little
    more: the prices of the list, or a tenth and five quarters of the input price where the list names none (the
    usual rates; providers differ, so name them where it matters)."""
    fresh = max(tin - read - write, 0)
    return (fresh * p["in"] + read * p.get("cache_read", p["in"] * 0.1) + write * p.get("cache_write", p["in"] * 1.25)
            + tout * p["out"]) / 1_000_000


def _runs(kora, expr: str, now: float) -> tuple[int, float]:
    """Runs of a cron expression in the next 30 days, and the shortest time between two of them. Counted once: an
    entry for every minute has 43200."""
    key = (expr, kora.cfg.timezone)
    have = kora._month_runs.get(key)
    if have is None:
        it, n, end, gap, last = kora.cron(expr), 0, now + DAYS * 86400, DAYS * 86400.0, None
        while (t := it.get_next(float)) <= end:
            n, gap, last = n + 1, min(gap, t - last) if last else gap, t
        have = kora._month_runs[key] = (n, gap)
    return have


def _as_planned(past: list[tuple], gap: float) -> list[tuple]:
    """The runs so far as they would have been at today's interval. Somebody who changed an entry from every hour to
    every two hours must not be told that the cost has halved: runs closer together than the plan are put together,
    and only what each of them took besides the part that is there every time is added up."""
    fixed = min((t for _, t in past if t), default=0)
    out: list[tuple] = []
    for at, took in past:
        if out and at - out[-1][0] < gap * 0.9:
            have = out[-1][1]
            out[-1] = (out[-1][0], have + took - (fixed if have and took else 0))
        else:
            out.append((at, took))
    return out


def _rates(kora, since: float) -> dict[str, float | None]:
    """Cost of one token per skill, over everything its runs took. None: a model without a price."""
    prices = (kora.cfg.budget or {}).get("prices") or {}
    got: dict[str, list] = {}
    for r in kora.store.usage_rows(time.strftime("%Y-%m-%d", time.gmtime(since))):
        if r["kind"] != "worker":
            continue
        tokens = (r["tokens_in"] or 0) + (r["tokens_out"] or 0)
        p = prices.get(kora.cfg.model_aka.get(r["model"], r["model"]))
        e = got.setdefault(r["skill"], [0.0, 0, False])
        e[1] += tokens
        if p:
            e[0] += token_cost(p, r["tokens_in"] or 0, r["tokens_out"] or 0, r["cache_read"] or 0, r["cache_write"] or 0)
        elif tokens:
            e[2] = True
    return {s: None if gap or not tokens else cost / tokens for s, (cost, tokens, gap) in got.items()}


def build(kora) -> list[dict | None]:
    """One forecast per schedule entry, in the order of kora.yaml. None: no run has ended yet."""
    now = time.time()
    since = now - DAYS * 86400
    seen: dict[str, list] = {}
    for j in kora.store.q("SELECT skill, status, created, tokens_in, tokens_out FROM jobs WHERE source='schedule' AND created>=? "
                          "ORDER BY created, id", (since,)):
        took = (j["tokens_in"] or 0) + (j["tokens_out"] or 0)
        if j["status"] not in OPEN and (took or j["status"] in ("empty", "done")):   # a run that failed before the model says nothing
            seen.setdefault(j["skill"], []).append((j["created"], took))
    rates = _rates(kora, since)
    budget = kora.cfg.budget or {}
    currency = (budget.get("currency") or "USD").upper() if budget.get("prices") else None
    names = [e["skill"] for e in kora.cfg.schedule]
    out: list[dict | None] = []
    for e in kora.cfg.schedule:
        (runs, gap), raw = _runs(kora, e["cron"], now), seen.get(e["skill"])
        if not raw:
            out.append(None)
            continue
        alone = names.count(e["skill"]) == 1                      # two entries of one skill share their history
        past = _as_planned(raw, gap) if alone else raw
        took = [t for _, t in past if t]                         # runs that called a model
        working, mean = runs * len(took) / len(past), sum(took) / len(took) if took else 0.0
        rate = rates.get(e["skill"]) if took else 0.0
        days = (now - past[0][0]) / 86400
        f = {"runs": runs, "working": round(working, 1), "days": round(days, 1), "seen": len(raw), "seen_working": sum(1 for _, t in raw if t),
             "tokens": round(working * mean), "per_run": None if rate is None else round(rate * mean, 5),
             "month": None if rate is None else round(rate * mean * working, 4),
             "early": days < EARLY_DAYS or len(took) < EARLY_RUNS, "currency": currency, "less_often": []}
        if days < 1 and runs > DAYS:         # a few hours of a working day say nothing about the night: no number yet
            out.append({**f, "month": None, "tokens": None, "working": None, "early": True})
            continue
        if rate and runs >= OFTEN and len(took) >= EARLY_RUNS and alone:
            fixed = min(t for _, t in raw if t) / mean
            for k in (2, 4):
                # the last runs, k at a time: would a run in place of these k have found work?
                whole = past[len(past) % k:]
                groups = [whole[i:i + k] for i in range(0, len(whole), k)]
                if not groups:
                    continue
                w = min(working, runs / k * sum(any(t for _, t in g) for g in groups) / len(groups))
                f["less_often"].append({"factor": k, "working": round(w, 1),
                                        "month": round(rate * mean * (fixed * w + (1 - fixed) * working), 4)})
        out.append(f)
    return out
