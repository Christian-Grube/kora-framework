"""SQLite store: conversations, turns, jobs, approvals, audit. The single source of truth."""
from __future__ import annotations
import json, sqlite3, threading, time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations(id INTEGER PRIMARY KEY, user TEXT, roles TEXT, scope TEXT, created REAL);
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, conversation INTEGER, role TEXT, text TEXT, created REAL);
CREATE TABLE IF NOT EXISTS turns(id INTEGER PRIMARY KEY, conversation INTEGER, question TEXT, status TEXT,
    answer TEXT, tokens INTEGER DEFAULT 0, created REAL, finished REAL);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY, conversation INTEGER, turn INTEGER, skill TEXT, task TEXT,
    source TEXT, user TEXT, roles TEXT, scope TEXT, status TEXT, model TEXT, profile TEXT, result TEXT, error TEXT,
    tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, created REAL, started REAL, finished REAL);
CREATE TABLE IF NOT EXISTS approvals(id INTEGER PRIMARY KEY, job INTEGER, user TEXT, gateway TEXT, command TEXT,
    summary TEXT, payload TEXT, status TEXT, decided_by TEXT, result TEXT, created REAL, decided REAL);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY, ts REAL, user TEXT, job INTEGER, skill TEXT, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS schedule_state(entry INTEGER PRIMARY KEY, paused INTEGER DEFAULT 0, paused_by TEXT,
    last_run REAL, last_job INTEGER);
CREATE INDEX IF NOT EXISTS jobs_status ON jobs(status);
"""


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._lock = threading.RLock()
        self._local = threading.local()
        self._db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.executescript(SCHEMA)
        cols = {r[1] for r in self._db.execute("PRAGMA table_info(approvals)")}
        if "note" not in cols:                       # added in 1.2: reason for a rejection, comment on an approval
            self._db.execute("ALTER TABLE approvals ADD COLUMN note TEXT")
        if "warning" not in cols:                    # added in 1.3: the guard found manipulated text in this job
            self._db.execute("ALTER TABLE approvals ADD COLUMN warning TEXT")
        if "flags" not in {r[1] for r in self._db.execute("PRAGMA table_info(jobs)")}:
            self._db.execute("ALTER TABLE jobs ADD COLUMN flags TEXT")

    # Writes go through one connection under one lock. Reads outside a write use a connection per thread:
    # in WAL mode SQLite serves them in parallel, so many people polling their answers do not queue behind
    # each other or behind the workers (found with `kora bench`, 1.4).
    @contextmanager
    def _write(self):
        with self._lock:
            self._local.writing = getattr(self._local, "writing", 0) + 1
            try:
                yield self._db
            finally:
                self._local.writing -= 1

    def _reader(self) -> sqlite3.Connection:
        if self.path == ":memory:" or getattr(self._local, "writing", 0):
            return None
        c = getattr(self._local, "reader", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=5000")
            self._local.reader = c
        return c

    def q(self, sql: str, args=()) -> list[dict]:
        r = self._reader()
        if r is not None:
            return [dict(x) for x in r.execute(sql, args).fetchall()]
        with self._write() as db:
            return [dict(x) for x in db.execute(sql, args).fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args=()) -> int:
        with self._write() as db:
            return db.execute(sql, args).lastrowid

    def changed(self, sql: str, args=()) -> int:
        """Run a write and return the number of changed rows (for compare-and-set updates)."""
        with self._write() as db:
            return db.execute(sql, args).rowcount

    # conversations and messages
    def new_conversation(self, ident) -> int:
        return self.x("INSERT INTO conversations(user,roles,scope,created) VALUES(?,?,?,?)",
                      (ident.user, json.dumps(ident.roles), json.dumps(ident.scope), time.time()))

    def conversation(self, cid: int) -> dict | None:
        c = self.one("SELECT * FROM conversations WHERE id=?", (cid,))
        if c:
            c["roles"] = json.loads(c["roles"]); c["scope"] = json.loads(c["scope"])
        return c

    def add_message(self, cid: int, role: str, text: str):
        self.x("INSERT INTO messages(conversation,role,text,created) VALUES(?,?,?,?)", (cid, role, text, time.time()))

    def history(self, cid: int, n: int = 10) -> list[dict]:
        return list(reversed(self.q("SELECT role,text FROM messages WHERE conversation=? ORDER BY id DESC LIMIT ?", (cid, n))))

    # turns
    def new_turn(self, cid: int, question: str) -> int:
        return self.x("INSERT INTO turns(conversation,question,status,created) VALUES(?,?,?,?)", (cid, question, "planning", time.time()))

    def turn(self, tid: int) -> dict | None:
        return self.one("SELECT * FROM turns WHERE id=?", (tid,))

    def set_turn(self, tid: int, **kw):
        cols = ",".join(f"{k}=?" for k in kw)
        self.x(f"UPDATE turns SET {cols} WHERE id=?", (*kw.values(), tid))

    # jobs
    def add_job(self, *, conversation, turn, skill, task, source, ident, model, profile, status="waiting") -> int:
        return self.x("""INSERT INTO jobs(conversation,turn,skill,task,source,user,roles,scope,status,model,profile,created)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (conversation, turn, skill, task, source, ident.user, json.dumps(ident.roles),
                       json.dumps(ident.scope), status, model, profile, time.time()))

    def job(self, jid: int) -> dict | None:
        j = self.one("SELECT * FROM jobs WHERE id=?", (jid,))
        if j:
            j["roles"] = json.loads(j["roles"] or "[]"); j["scope"] = json.loads(j["scope"] or "{}")
            j["flags"] = json.loads(j.get("flags") or "[]")
        return j

    def taint(self, jid: int, finding: dict):
        """Mark a job: it has read content the guard considers manipulated."""
        with self._write():
            j = self.one("SELECT flags FROM jobs WHERE id=?", (jid,))
            flags = json.loads((j or {}).get("flags") or "[]")
            flags.append(finding)
            self._db.execute("UPDATE jobs SET flags=? WHERE id=?", (json.dumps(flags[-10:]), jid))

    def set_job(self, jid: int, **kw):
        cols = ",".join(f"{k}=?" for k in kw)
        self.x(f"UPDATE jobs SET {cols} WHERE id=?", (*kw.values(), jid))

    def claim_next(self, busy_models: dict, max_per_model: dict) -> dict | None:
        """Atomically take the next waiting job, prompt jobs before scheduled ones, respecting per-model ceilings."""
        with self._write():
            for j in self.q("SELECT id, model FROM jobs WHERE status='waiting' ORDER BY (source!='prompt'), id"):
                lim = max_per_model.get(j["model"])
                if lim is not None and busy_models.get(j["model"], 0) >= lim:
                    continue
                self._db.execute("UPDATE jobs SET status='running', started=? WHERE id=? AND status='waiting'", (time.time(), j["id"]))
                return self.job(j["id"])
        return None

    def turn_jobs(self, tid: int) -> list[dict]:
        return self.q("SELECT * FROM jobs WHERE turn=? ORDER BY id", (tid,))

    # approvals
    def add_approval(self, *, job, user, gateway, command, summary, payload, warning=None) -> int:
        return self.x("""INSERT INTO approvals(job,user,gateway,command,summary,payload,status,created,warning)
                         VALUES(?,?,?,?,?,?,?,?,?)""",
                      (job, user, gateway, command, summary, json.dumps(payload), "pending", time.time(), warning))

    def approval(self, aid: int) -> dict | None:
        a = self.one("SELECT * FROM approvals WHERE id=?", (aid,))
        if a:
            a["payload"] = json.loads(a["payload"] or "{}")
        return a

    # audit
    def audit(self, *, user, job, skill, kind, **detail):
        self.x("INSERT INTO audit(ts,user,job,skill,kind,detail) VALUES(?,?,?,?,?,?)",
               (time.time(), user, job, skill, kind, json.dumps(detail, default=str)))
