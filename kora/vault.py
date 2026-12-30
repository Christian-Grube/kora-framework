"""Content in memory only (1.8, privacy mode).

KORA must not keep what people ask and what it answers. In privacy mode (the default) the database holds only
what KORA needs to coordinate work: ids, status, skill, model, times, token counts, who asked. The text itself
(the question, the context the caller sent along, the tasks for the workers, their results, errors and the
answer) lives here, in the memory of the instance that took the request, and is dropped:

* the question, context, tasks and results as soon as the answer is written,
* the answer once the caller fetched it or KORA_ANSWER_TTL seconds later (default 900),
* everything of a request once its instance stops: nothing is written to disk, so nothing survives a restart.

The memory of a conversation lives with the caller (the chat front end, the agent, the AI system that asks
KORA), which sends the earlier messages it wants KORA to consider along with each request.

Drafts that wait for a human are the one thing in the database besides metadata: the approval holds the
command and its arguments, a short summary and the guard warning, never the question, the chain or the answer.
"""
from __future__ import annotations

import os
import threading
import time

TEXT_FIELDS = {"turns": ("question", "answer", "context", "blocks"), "jobs": ("task", "result", "error")}


def private_mode() -> bool:
    """True unless KORA_KEEP_CONTENT asks for the behaviour before 1.8 (content kept in the database)."""
    return os.environ.get("KORA_KEEP_CONTENT", "").strip().lower() not in ("1", "true", "yes", "on")


def seconds(name: str, default: float) -> float:
    try:
        return max(float(os.environ.get(name) or default), 0.0)
    except ValueError:
        return default


def answer_ttl() -> float:
    return seconds("KORA_ANSWER_TTL", 900)


class Vault:
    """A small thread-safe map (kind, id) -> {field: value} with an optional expiry per entry."""

    def __init__(self):
        self._d: dict[tuple[str, int], dict] = {}
        self._exp: dict[tuple[str, int], float] = {}
        self._lock = threading.Lock()

    def put(self, kind: str, key: int, **fields):
        with self._lock:
            self._d.setdefault((kind, key), {}).update(fields)

    def get(self, kind: str, key: int) -> dict:
        with self._lock:
            exp = self._exp.get((kind, key))
            if exp is not None and exp <= time.time():
                self._d.pop((kind, key), None); self._exp.pop((kind, key), None)
                return {}
            return dict(self._d.get((kind, key), {}))

    def has(self, kind: str, key: int) -> bool:
        return bool(self.get(kind, key))

    def drop(self, kind: str, key: int, *fields: str):
        """Drop some fields of an entry, or the whole entry."""
        with self._lock:
            if not fields:
                self._d.pop((kind, key), None); self._exp.pop((kind, key), None)
                return
            e = self._d.get((kind, key))
            if e is not None:
                for f in fields:
                    e.pop(f, None)

    def expire(self, kind: str, key: int, seconds: float):
        with self._lock:
            if (kind, key) in self._d:
                self._exp[(kind, key)] = time.time() + seconds

    def sweep(self) -> int:
        """Drop expired entries. Returns how many."""
        now = time.time()
        with self._lock:
            old = [k for k, t in self._exp.items() if t <= now]
            for k in old:
                self._d.pop(k, None); self._exp.pop(k, None)
            return len(old)

    def size(self) -> int:
        with self._lock:
            return len(self._d)

    def clear(self):
        with self._lock:
            self._d.clear(); self._exp.clear()
