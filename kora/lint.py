"""Checks a skill set before it goes live: which skills overlap so much that the orchestrator may pick
the wrong one, and whether a test set of example questions is routed as expected.

Overlap is measured without a model: the words of description, keywords and the gateway commands
of two skills are compared (cosine similarity over word counts, common words removed). Two skills that
describe the same work, or a skill whose commands are a subset of another's with the same level, are shown
by `kora check` so a human can merge them or sharpen the descriptions (for example with not_for).
"""
from __future__ import annotations
import math, re
from collections import Counter
from dataclasses import dataclass

STOP = set("""a an and or the of to for in on at by with from as is are be it its this that these those your you our we
not no all any each per into than then them they their do does done can may must will would should only also more most
der die das und oder ein eine einer eines für von mit zu im in am auf aus bei ist sind nicht kein keine den dem des""".split())


def _words(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-zäöüß0-9]+", text.lower()):
        if w in STOP or len(w) < 3:
            continue
        for suf in ("ing", "ies", "es", "s", "ed"):          # a crude stemmer is enough for a warning
            if w.endswith(suf) and len(w) - len(suf) >= 4:
                w = w[: -len(suf)] + ("y" if suf == "ies" else "")
                break
        out.append(w)
    return out


def _vector(skill) -> Counter:
    c = Counter(_words(skill.description))
    c.update(_words(" ".join(skill.keywords)))
    for cmd in skill.gateway_commands:
        c.update(_words(cmd.replace(".", " ")))
    return c


def _cos(a: Counter, b: Counter) -> float:
    dot = sum(a[k] * b[k] for k in a.keys() & b.keys())
    na, nb = math.sqrt(sum(v * v for v in a.values())), math.sqrt(sum(v * v for v in b.values()))
    return dot / (na * nb) if na and nb else 0.0


@dataclass
class Overlap:
    a: str
    b: str
    score: float
    shared: list[str]
    reason: str

    def text(self) -> str:
        return f"{self.a} <-> {self.b}: {self.reason} (similarity {self.score:.2f}; shared: {', '.join(self.shared[:6])})"


def overlaps(skills: dict, threshold: float = 0.45) -> list[Overlap]:
    names = sorted(skills)
    vec = {n: _vector(skills[n]) for n in names}
    out = []
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            sa, sb = skills[a], skills[b]
            score = _cos(vec[a], vec[b])
            shared = sorted(vec[a].keys() & vec[b].keys(), key=lambda w: -(vec[a][w] + vec[b][w]))
            ca, cb = set(sa.gateway_commands), set(sb.gateway_commands)
            if ca and ca == cb:
                out.append(Overlap(a, b, score, shared, "same gateway commands"))
            elif score >= threshold:
                out.append(Overlap(a, b, score, shared, "descriptions very similar"))
    return sorted(out, key=lambda o: -o.score)


def ambiguous_plan(jobs: list[dict], pairs: list[Overlap]) -> list[tuple[str, str]]:
    """Two jobs in one plan for skills known to overlap, with the same task: probably one question routed twice."""
    flagged = {frozenset((o.a, o.b)) for o in pairs}
    hits = []
    for i, x in enumerate(jobs):
        for y in jobs[i + 1:]:
            if frozenset((x.get("skill"), y.get("skill"))) in flagged and (x.get("task") or "").strip() == (y.get("task") or "").strip():
                hits.append((x["skill"], y["skill"]))
    return hits


def routing_eval(kora, cases: list[dict]) -> dict:
    """Run example questions through the orchestrator's planning (no workers, no gateway calls) and compare
    the chosen skills with the expected ones. cases: [{question, expect: [skill, ...]}]"""
    from . import access as access_mod, engine as engine_mod
    from .runtime import ROUTER, _json
    ident = access_mod.Identity(user="routing-eval", roles=list(kora.cfg.roles), scope={})
    catalog = kora._catalog(ident)
    rows, ok = [], 0
    router = kora.cfg.router if kora.cfg.router and not isinstance(kora.engine, engine_mod.OfflineEngine) else None
    picked = right = wrong = answered = 0
    for c in cases:
        if isinstance(kora.engine, engine_mod.OfflineEngine):
            plan = kora.engine.plan(c["question"], catalog)
        else:
            system = ROUTER.format(company=kora.cfg.company, max_jobs=12, catalog=kora.catalog_text(catalog), knowledge=kora.knowledge_index())
            plan = _json(kora.engine.complete(system, [{"role": "user", "content": c["question"]}], kora.cfg.orchestrator_model).text)
        got = sorted({j.get("skill") for j in plan.get("jobs") or [] if j.get("skill")})
        want = sorted(c.get("expect") or [])
        hit = got == want
        ok += hit
        row = {"question": c["question"], "expect": want, "got": got, "ok": hit}
        if router:                              # 1.26: would the router have sent it straight to one worker?
            d = _json(kora.engine.complete(kora.route_prompt(catalog), [{"role": "user", "content": c["question"]}], router, 400).text)
            pick = d.get("skill") if isinstance(d, dict) and isinstance(d.get("skill"), str) else None
            itself = isinstance(d, dict) and not pick and ((isinstance(d.get("answer"), str) and d["answer"].strip())
                                                          or d.get("general") in ("light", "strong"))
            row["router"] = pick or ("(answers itself)" if itself else None)
            if itself:                          # 1.33: right only where no skill is needed; else the person gets no data
                answered += 1
                right += not want
                wrong += bool(want)
            elif pick:
                picked += 1
                if want == [pick]:
                    right += 1
                else:
                    wrong += 1                  # half an answer: the number that decides whether the router is on
        rows.append(row)
    out = {"cases": len(cases), "correct": ok, "accuracy": round(ok / len(cases), 3) if cases else None, "rows": rows}
    if router:
        out["router"] = {"model": router, "picked": picked, "answered": answered, "right": right, "wrong": wrong,
                         "left_to_planner": len(cases) - picked - answered,
                         "one_skill_cases": sum(1 for c in cases if len(c.get("expect") or []) == 1)}
    return out
