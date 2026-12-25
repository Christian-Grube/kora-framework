"""Two states in which KORA holds work back instead of failing job after job (1.20).

A model that is not reachable: the first call that fails for a reason of the platform (no connection, no answer,
rate limit, a server error, refused credentials) marks the model. Its scheduled jobs wait, questions get a clear
answer at once, and one job at a time tries again after a pause. The first call that works clears the mark.

A budget that is used up: with budget.at_limit set, scheduled runs (hold_scheduled) or all new work (stop) are
held until the month ends or the budget is raised.

Both states are kept in the database, so every instance sees them, and both are shown in the dashboard."""
from __future__ import annotations

import json
import logging
import re
import threading
import time

from .engine import EngineError

log = logging.getLogger("kora.health")
PAUSES = (60, 120, 300)             # seconds until the next try; the third pause repeats
AT_LIMIT = ("warn", "hold_scheduled", "stop")


class BudgetReached(Exception):
    """New work was refused because the monthly budget is used up (budget.at_limit)."""


def outage(e: BaseException) -> str | None:
    """Why a model call failed, if the reason lies with the platform and not with the request. None otherwise."""
    name, code = type(e).__name__, getattr(e, "status_code", None)
    text = str(e) if isinstance(e, EngineError) else ""
    if name == "APITimeoutError" or "no answer" in text:
        return "no answer in time"
    if name == "APIConnectionError" or "not reachable" in text:
        return "not reachable"
    m = re.search(r"HTTP (\d{3})", text)
    if m:
        code = int(m.group(1))
    if "credentials" in text or "key is not set" in text or code in (401, 403):
        return "credentials missing or refused"
    if code == 429:
        return "rate limit (HTTP 429)"
    if isinstance(code, int) and code >= 500:
        return f"platform error (HTTP {code})"
    return None


class Models:
    """Which models are marked as not reachable, since when, and when the next try is due."""

    def __init__(self, kora):
        self.kora = kora
        self._lock = threading.Lock()
        self._state: dict[str, dict] = {}
        self._at = 0.0

    def _load(self) -> dict[str, dict]:
        if time.time() - self._at > 5:          # other instances write the same row
            r = self.kora.store.one("SELECT content FROM settings WHERE name='models_down'")
            try:
                state = json.loads(r["content"]) if r else {}
            except (ValueError, TypeError):
                state = {}
            self._state = state if isinstance(state, dict) else {}
            self._at = time.time()
        return self._state

    def _save(self) -> None:
        store, text = self.kora.store, json.dumps(self._state, sort_keys=True)
        if not store.changed("UPDATE settings SET content=?, version=coalesce(version,0)+1, updated=?, updated_by='health' "
                             "WHERE name='models_down'", (text, time.time())):
            try:
                store.x("INSERT INTO settings(name,content,version,updated,updated_by) VALUES('models_down',?,1,?,'health')",
                        (text, time.time()))
            except store.b.integrity_errors:    # another instance wrote the row first; the next call reads it
                pass
        self._at = time.time()

    def down(self) -> dict[str, dict]:
        with self._lock:
            return {m: dict(s) for m, s in self._load().items()}

    def held(self) -> set[str]:
        """Models no job may start on right now: marked, and the next try is not due."""
        now = time.time()
        return {m for m, s in self.down().items() if now < s.get("next", 0)}

    def failed(self, alias: str, why: str) -> None:
        from . import gateway
        with self._lock:
            self._at = 0.0
            s, now = self._load().get(alias), time.time()
            first = s is None
            step = 0 if first else min(int(s.get("step", 0)) + 1, len(PAUSES) - 1)
            self._state[alias] = {"since": now if first else s.get("since", now), "why": why, "step": step,
                                  "next": now + PAUSES[step]}
            self._save()
        if first:
            log.warning("model %s is marked as not reachable: %s", alias, why)
            self.kora.store.audit(user=None, job=None, skill=None, kind="model.down", model=alias, why=why)
            gateway.notify("model.down", {"model": alias, "why": why})

    def ok(self, alias: str) -> None:
        if alias not in self._state:            # the usual case costs nothing
            return
        from . import gateway
        with self._lock:
            self._at = 0.0
            s = self._load().pop(alias, None)
            if s is None:
                return
            self._save()
        minutes = round((time.time() - s.get("since", time.time())) / 60, 1)
        log.warning("model %s answers again after %s min", alias, minutes)
        self.kora.store.audit(user=None, job=None, skill=None, kind="model.up", model=alias, minutes=minutes)
        gateway.notify("model.up", {"model": alias, "minutes": minutes})

    def view(self) -> list[dict]:
        """For the dashboard: each marked model with the number of jobs that wait for it."""
        down = self.down()
        if not down:
            return []
        waiting = {r["model"]: r["n"] for r in
                   self.kora.store.q("SELECT model, count(*) n FROM jobs WHERE status='waiting' GROUP BY model")}
        return [{"model": m, "since": s.get("since"), "why": s.get("why"), "next": s.get("next"),
                 "waiting": waiting.get(m, 0)} for m, s in sorted(down.items())]


class Budget:
    """Is the monthly budget used up, and what does kora.yaml say to do then."""

    def __init__(self, kora):
        self.kora = kora
        self._at, self._last = 0.0, None
        self._told: dict[str, float] = {}

    def state(self, fresh: bool = False) -> dict | None:
        """None while work may start. Otherwise {mode, spent, month, currency}."""
        b = self.kora.cfg.budget or {}
        mode = b.get("at_limit") or "warn"
        if mode == "warn" or not b.get("month") or not b.get("prices"):
            return None
        if fresh or time.time() - self._at > 30:
            try:
                spent = self.kora.usage(1)["budget"]["spent"]
            except Exception as e:              # a counting mistake must not stop the company
                log.warning("budget: the spending could not be read: %s", type(e).__name__)
                spent = 0
            self._last = ({"mode": mode, "spent": round(spent, 2), "month": b["month"],
                           "currency": (b.get("currency") or "USD").upper()} if spent >= b["month"] else None)
            self._at = time.time()
        return self._last

    def text(self, s: dict) -> str:
        return (f"The AI budget of this month is used up ({s['spent']} of {s['month']} {s['currency']}). "
                "New requests are accepted again next month, or once an administrator raises the budget.")

    def note(self, kind: str, who: str | None, skill: str | None) -> None:
        """One audit entry per person or skill and hour, not one per refused request."""
        key, now = f"{kind}:{who}:{skill}", time.time()
        if now - self._told.get(key, 0) >= 3600:
            self._told[key] = now
            self.kora.store.audit(user=who, job=None, skill=skill, kind=kind)
