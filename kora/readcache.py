"""Read cache (1.25): results of read commands, in this process's memory, for a few seconds.

Two jobs of one request, or two people a minute apart, often ask a system the same thing ("stock of item 6003").
Each call costs the system load and the worker a wait. A read command changes nothing, so its result can be
handed out again for a short time, if three things hold:

- **The same person, the same rights.** The key is the command, its arguments and the person with roles and
  scope. A result is never handed to someone else, because gateways answer within the scope of the person (and,
  with principal propagation, as that person).
- **Never stale after a change.** A command of level act, or an approved draft, on a gateway empties the cache
  of that gateway in this process: after a booking nobody sees the old figures.
- **Never kept.** Memory only, a ceiling on entries, gone on restart. Nothing is written to the database or a
  log, so the rule that KORA keeps no content holds: a cached result lives as long as the work that needs it.

The guard checks a cached result again on every hit, like a fresh one: a finding still marks the job.

Off unless kora.yaml says which commands may be cached and for how long:

    cache:
      reads:
        shop.stock: 60          # seconds
        erp.*: 30               # every read command of the gateway erp
      max_entries: 2000

With several instances each one has its own cache: fewer hits, nothing to coordinate.
"""
from __future__ import annotations
import copy, hashlib, json, threading, time
from collections import OrderedDict

MAX_SECONDS = 600                     # a cache is for the work going on now, not a copy of the system


class ReadCache:
    def __init__(self, reads: dict | None = None, max_entries: int = 2000):
        self.rules = {str(k): int(v) for k, v in (reads or {}).items() if int(v) > 0}
        self.max_entries = max(1, int(max_entries))
        self._items: OrderedDict[str, tuple[float, str, object]] = OrderedDict()   # key -> (expires, command, result)
        self._lock = threading.Lock()
        self.hits = self.misses = 0

    @classmethod
    def from_config(cls, cfg: dict | None) -> "ReadCache | None":
        cfg = cfg or {}
        c = cls(cfg.get("reads") or {}, cfg.get("max_entries") or 2000)
        return c if c.rules else None

    def seconds(self, full: str) -> int:
        """How long the result of this command may be handed out again: the command itself, else its gateway
        (`erp.*`), else every read command (`*`). 0: not cached."""
        gw = full.partition(".")[0]
        for k in (full, f"{gw}.*", "*"):
            if k in self.rules:
                return min(self.rules[k], MAX_SECONDS)
        return 0

    @staticmethod
    def key(full: str, args: dict, claims: dict) -> str:
        who = [claims.get("user"), sorted(claims.get("roles") or []), claims.get("scope") or {}]
        raw = json.dumps([full, args or {}, who], sort_keys=True, default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def get(self, key: str) -> tuple[bool, object]:
        now = time.time()
        with self._lock:
            hit = self._items.get(key)
            if hit and hit[0] > now:
                self._items.move_to_end(key)
                self.hits += 1
                return True, copy.deepcopy(hit[2])
            if hit:
                del self._items[key]
            self.misses += 1
            return False, None

    def put(self, key: str, full: str, result: object, seconds: int) -> None:
        if seconds <= 0:
            return
        with self._lock:
            self._items[key] = (time.time() + seconds, full, copy.deepcopy(result))
            self._items.move_to_end(key)
            while len(self._items) > self.max_entries:
                self._items.popitem(last=False)

    def clear(self, gateway: str | None = None) -> int:
        """Forget the results of one gateway (after something changed there), or all of them."""
        with self._lock:
            if gateway is None:
                n = len(self._items); self._items.clear(); return n
            drop = [k for k, (_, full, _) in self._items.items() if full.partition(".")[0] == gateway]
            for k in drop:
                del self._items[k]
            return len(drop)

    def view(self) -> dict:
        with self._lock:
            now = time.time()
            live = sum(1 for e, _, _ in self._items.values() if e > now)
        total = self.hits + self.misses
        return {"rules": dict(self.rules), "entries": live, "max_entries": self.max_entries, "hits": self.hits,
                "misses": self.misses, "hit_share": round(self.hits / total, 3) if total else None}
