"""Skills over time (1.31): who owns each one, which ones nobody uses any more, and which ones a new one overlaps.

A skill library grows. Without an owner nobody answers for a skill when its system changes; without a view of
use, skills nobody needs stay with their rights; without an overlap check, a new skill quietly competes with an
old one for the same requests. So:

- owner: in the front matter (a person or a team, e.g. `owner: team-sales`). `skill_library.owner: warn`
  (default) names skills without one in `kora check`, the log, the watch and the skill library;
  `required` refuses to start, and refuses a library proposal without one.
- unused: a skill no worker ran for `skill_library.unused_days` days (default 90; 0 switches it off) is named
  by the watch and in the skill library, with its roles: a candidate to pause or remove. A skill counts from
  the day KORA first saw it, so a new one is not called unused; a skill with a schedule counts as in use,
  since a pre-check that finds nothing is it doing its job. The days come from the usage numbers, which name
  nobody and stay 400 days.
- overlap: a library proposal is compared with every skill in force (lint.overlaps). An overlap is shown with
  the proposal, and the release needs a note that says why both are needed.
"""
from __future__ import annotations
import time

from . import lint

DAY = 86400


def settings(cfg) -> tuple[str, int]:
    lib = cfg.skill_library or {}
    days = lib.get("unused_days", 90)
    return lib.get("owner") or "warn", int(days) if days is not None else 90


def without_owner(skills: dict) -> list[str]:
    return sorted(n for n, s in skills.items() if not (s.owner or "").strip())


def note_seen(store, names) -> None:
    """Remember the day KORA first saw a skill. Called at start and when the library changes."""
    have = {r["name"] for r in store.q("SELECT name FROM skill_seen")}
    now = time.time()
    for n in sorted(set(names) - have):
        try:
            store.x("INSERT INTO skill_seen(name, first) VALUES(?,?)", (n, now))
        except Exception:                            # another instance was quicker
            pass


def view(kora, now: float | None = None) -> dict[str, dict]:
    """Per skill: owner, first seen, last day a worker ran it, days unused and whether that is too long."""
    now = now or time.time()
    _, days = settings(kora.cfg)
    first = {r["name"]: r["first"] for r in kora.store.q("SELECT name, first FROM skill_seen")}
    last = {r["skill"]: r["day"] for r in kora.store.q("SELECT skill, max(day) day FROM usage WHERE kind='worker' GROUP BY skill")}
    scheduled = {e.get("skill") for e in kora.cfg.schedule or []}
    roles_of: dict[str, list] = {}
    for role, rc in (kora.cfg.roles or {}).items():
        for n in (rc or {}).get("skills") or []:
            roles_of.setdefault(n, []).append(role)
    out = {}
    for name, s in kora.skills.items():
        day = last.get(name)
        used = time.mktime(time.strptime(day, "%Y-%m-%d")) if day else None
        since = max(x for x in (used, first.get(name, now)) if x is not None)
        idle = int((now - since) // DAY)
        out[name] = {"owner": (s.owner or "").strip() or None, "first_seen": first.get(name), "last_used": day,
                     "idle_days": idle, "scheduled": name in scheduled, "roles": sorted(roles_of.get(name, [])),
                     "unused": bool(days) and idle >= days and name not in scheduled}
    return out


def findings(kora, now: float | None = None) -> list[tuple[str, str, dict]]:
    """For the watch: skills nobody ran for too long, skills without an owner."""
    out = []
    for name, v in view(kora, now).items():
        if v["unused"]:
            out.append(("skill_unused", name, {"days": v["idle_days"], "roles": ", ".join(v["roles"]) or "no role"}))
        if not v["owner"]:
            out.append(("skill_without_owner", name, {}))
    return out


def overlaps_with(skill, skills: dict) -> list[lint.Overlap]:
    """The skills in force that a proposed one overlaps."""
    world = {**{k: v for k, v in skills.items() if k != skill.name}, skill.name: skill}
    return [o for o in lint.overlaps(world) if skill.name in (o.a, o.b)]
