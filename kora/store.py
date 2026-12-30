"""The store: conversations, turns, jobs, approvals, audit, leases. The single source of truth.

Three backends, chosen by the database setting (KORA_DB_URL, KORA_DB or `database` in kora.yaml):

    data/kora.db                              SQLite file (default; one instance)
    postgresql://user:pw@host:5432/kora       PostgreSQL (several instances)
    hana://user:pw@host:443/?schema=KORA      SAP HANA Cloud (several instances)
    vcap:postgresql | vcap:hana               credentials of a service bound on Cloud Foundry

KORA writes its SQL once, in a small common dialect: `?` placeholders, the column name `user`, no upserts,
no database-specific functions except substr and coalesce. Each backend translates it (placeholders,
quoting of reserved words, type names) and turns rows into plain dicts with lower-case keys.

Several KORA instances can share one PostgreSQL or HANA database. Everything that must happen once is
decided in the database, never in process memory: claiming a job (a lock row serialises claims, so the
per-model ceilings hold across instances), claiming a turn for planning, claiming the gathering of a
turn, the scheduler lease and the gateway's set of applied approvals.

Privacy mode (1.8, the default): what people ask and what KORA answers is never written here. The text
fields of turns and jobs (question, context, task, result, error, answer) live in the memory of the
instance that took the request (see vault.py); the rows hold only metadata. Such a turn is planned,
worked on and gathered by that instance only (column `home`). KORA_KEEP_CONTENT=1 restores the behaviour
before 1.8.
"""
from __future__ import annotations
import json, os, queue, re, sqlite3, threading, time
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import vault as vault_mod

# column kinds: id (auto increment primary key), key (text primary key), ikey (integer primary key),
# int, int0 (default 0), real, short (compared and indexed), long (free text, JSON)
TABLES: dict[str, list[tuple[str, str]]] = {
    "conversations": [("id", "id"), ("user", "short"), ("roles", "long"), ("scope", "long"), ("created", "real")],
    "messages": [("id", "id"), ("conversation", "int"), ("role", "short"), ("text", "long"), ("created", "real")],
    "turns": [("id", "id"), ("conversation", "int"), ("question", "long"), ("status", "short"), ("answer", "long"),
              ("tokens", "int0"), ("created", "real"), ("finished", "real"),
              ("planner", "short"), ("planned", "real"),                       # 1.5: which instance plans the turn
              ("home", "short"), ("context", "long"),                          # 1.8: instance holding its text; caller's context
              ("roles", "long"), ("scope", "long"),                            # 1.9.5: roles and scope of the sign-in that asked
              ("plan_seconds", "real"), ("gather_seconds", "real"),           # 1.25: model time of planning and of the answer
              ("language", "short"),                                           # 1.33: the language the person wrote in
              ("blocks", "long")],                                             # 1.36: views shown with the answer (views.py)
    # 1.16: tokens per day, model and skill. Numbers only: no person, no text. Kept longer than the jobs they count.
    "usage": [("id", "id"), ("day", "short"), ("kind", "short"), ("model", "short"), ("skill", "short"),
              ("calls", "int0"), ("tokens_in", "int0"), ("tokens_out", "int0"), ("requests", "int"),
              ("cache_read", "int"), ("cache_write", "int")],             # 1.19: of tokens_in, read from and written to the prompt cache
    "jobs": [("id", "id"), ("conversation", "int"), ("turn", "int"), ("skill", "short"), ("task", "long"),
             ("source", "short"), ("user", "short"), ("roles", "long"), ("scope", "long"), ("status", "short"),
             ("model", "short"), ("profile", "short"), ("result", "long"), ("error", "long"),
             ("tokens_in", "int0"), ("tokens_out", "int0"), ("created", "real"), ("started", "real"),
             ("finished", "real"), ("flags", "long"),                         # 1.3: guard findings
             ("worker", "short"),                                             # 1.5: which instance runs the job
             ("plan_step", "short"), ("waits_for", "long"),
             ("home", "short"),                                                # 1.8: instance holding its content
             ("tool_seconds", "real"),                                         # 1.25: wall time in gateway calls
             ("parent", "int")],                                               # 1.27: the job that delegated this one                           # 1.6: chains (step name, job ids it waits for)
    "approvals": [("id", "id"), ("job", "int"), ("user", "short"), ("gateway", "short"), ("command", "short"),
                  ("summary", "long"), ("payload", "long"), ("status", "short"), ("decided_by", "short"),
                  ("result", "long"), ("created", "real"), ("decided", "real"),
                  ("note", "long"), ("warning", "long"),                      # 1.2 and 1.3
                  ("expires", "real"), ("follow_up", "long"),
                  ("draft_key", "short")],                                    # 1.18: what the draft is about, named by the gateway                # 1.8: validity; steps to run after approval
    # 1.28: who opened which draft when. Needed for approving similar drafts together after a sample, and for the
    # time between opening and deciding. No content.
    "approval_seen": [("id", "id"), ("approval", "int"), ("user", "short"), ("at", "real")],
    "audit": [("id", "id"), ("ts", "real"), ("user", "short"), ("job", "int"), ("skill", "short"), ("kind", "short"),
              ("detail", "long")],
    "schedule_state": [("entry", "ikey"), ("paused", "int0"), ("paused_by", "short"), ("last_run", "real"),
                       ("last_job", "int")],
    # 1.10: skill library. A version is the full SKILL.md text; status proposed, active, replaced, rejected,
    # withdrawn or removed. skill_state holds what is paused.
    "skill_versions": [("id", "id"), ("name", "short"), ("version", "int"), ("action", "short"), ("content", "long"),
                       ("status", "short"), ("proposed_by", "short"), ("proposed", "real"), ("decided_by", "short"),
                       ("decided", "real"), ("note", "long"), ("reason", "long")],
    "skill_seen": [("name", "key"), ("first", "real")],
    # 1.32: per scheduled task the read calls of its last run (fixed arguments only) and a hash of their results
    "schedule_memory": [("key", "key"), ("calls", "long"), ("fingerprint", "short"), ("skill_sig", "short"), ("at", "real"), ("job", "int")],     # 1.31: the day KORA first saw a skill
    "skill_state": [("name", "key"), ("paused", "int0"), ("paused_by", "short"), ("at", "real"), ("note", "long")],
    "kora_leases": [("name", "key"), ("holder", "short"), ("expires", "real")],   # scheduler leader, live instances
    "kora_locks": [("name", "key")],                                             # rows locked to serialise claims
    "gateway_applied": [("approval", "ikey"), ("at", "real")],                   # before 1.9.5: applied approvals by number
    "gateway_drafts": [("draft", "key"), ("approval", "int"), ("at", "real"),    # 1.9.5: drafts a gateway carries out, by
                       ("done", "real")],                                         # fingerprint; done is empty while it runs
    "turn_assertions": [("turn", "ikey"), ("sealed", "long"), ("expires", "real")],  # 1.7: sign-in for principal propagation
    # 1.12: people who sign in to KORA itself (auth.mode: local), see accounts.py. pw is an scrypt hash, totp is
    # encrypted, sessions and tokens are kept as SHA-256 of a random value.
    "local_users": [("name", "key"), ("display", "short"), ("pw", "short"), ("roles", "long"), ("attrs", "long"),
                    ("active", "int0"), ("must_change", "int0"), ("temp_until", "real"), ("totp", "long"),
                    ("totp_new", "long"), ("totp_on", "int0"), ("totp_last", "int"), ("recovery", "long"),
                    ("rc_used", "int0"), ("failed", "int0"), ("locked_until", "real"), ("created", "real"),
                    ("created_by", "short"), ("last_login", "real"), ("pw_changed", "real")],
    "local_sessions": [("id", "key"), ("user", "short"), ("csrf", "short"), ("created", "real"), ("seen", "real"),
                       ("expires", "real"), ("mfa", "int0")],
    "local_tokens": [("id", "id"), ("user", "short"), ("name", "short"), ("hash", "short"), ("created", "real"),
                     ("last_used", "real"), ("expires", "real")],
    "local_state": [("name", "key"), ("mark", "short"), ("expires", "real")],        # the one-time setup code, as a hash
    "local_devices": [("id", "key"), ("user", "short"), ("created", "real"), ("failed", "int0")],   # browsers that signed in before
    # 1.13: KORA's own secret store, systems docked in the dashboard, settings changed there, changes waiting for release
    "secrets": [("id", "key"), ("scope", "short"), ("name", "short"), ("sealed", "long"), ("origins", "long"),
                ("created", "real"), ("updated", "real"), ("updated_by", "short")],
    "systems": [("name", "key"), ("content", "long"), ("version", "int"), ("created", "real"), ("created_by", "short"),
                ("updated", "real"), ("updated_by", "short")],
    "settings": [("name", "key"), ("content", "long"), ("version", "int"), ("updated", "real"), ("updated_by", "short")],
    "changes": [("id", "id"), ("kind", "short"), ("name", "short"), ("action", "short"), ("content", "long"),
                ("summary", "long"), ("status", "short"), ("proposed_by", "short"), ("proposed", "real"),
                ("decided_by", "short"), ("decided", "real")],
    # 1.14: the place of every released skill version in the Git history (gitmirror.py), and the commit it became
    "skill_git": [("version", "ikey"), ("seq", "int"), ("sha", "short"), ("sha0", "short")],   # sha0: written without names
}
INDEXES = [("jobs_status", "jobs", "status"), ("jobs_turn", "jobs", "turn"), ("turns_status", "turns", "status"),
           ("messages_conversation", "messages", "conversation"), ("approvals_status", "approvals", "status"), ("approval_seen_approval", "approval_seen", "approval"),
           ("local_tokens_hash", "local_tokens", "hash"), ("local_sessions_user", "local_sessions", "user")]
LOCKS = ("claim", "accounts", "connections", "skills_git")
APPLY_STALE = 900          # seconds after which a carry-out that never ended counts as interrupted
PRIO = "CASE WHEN source='prompt' THEN 0 ELSE 1 END"   # prompt jobs before scheduled ones


def _split_literals(sql: str) -> list[tuple[bool, str]]:
    """Split SQL into (is_literal, text) parts so translations never touch quoted strings."""
    return [(i % 2 == 1, p) for i, p in enumerate(re.split(r"('(?:[^']|'')*')", sql))]


class Dialect:
    name = "sqlite"
    reserved: dict[str, str] = {}
    types = {"id": "INTEGER PRIMARY KEY", "key": "TEXT PRIMARY KEY", "ikey": "INTEGER PRIMARY KEY", "int": "INTEGER",
             "int0": "INTEGER DEFAULT 0", "real": "REAL", "short": "TEXT", "long": "TEXT"}
    lock_sql: str | None = None                       # SQLite: BEGIN IMMEDIATE already serialises writers

    def col(self, name: str) -> str:
        return self.reserved.get(name, name)

    def sql(self, sql: str) -> str:
        if not self.reserved:
            return sql
        out = []
        for lit, part in _split_literals(sql):
            if not lit:
                for word, quoted in self.reserved.items():
                    part = re.sub(rf'(?<![\w"]){word}(?![\w"(])', quoted, part)
            out.append(part)
        return "".join(out)

    def returning_id(self, sql: str) -> str:
        return sql

    def ddl(self, table: str, cols: list[tuple[str, str]]) -> str:
        body = ", ".join(f"{self.col(n)} {self.types[k]}" for n, k in cols)
        return f"CREATE TABLE IF NOT EXISTS {table}({body})"

    def add_column(self, table: str, name: str, kind: str) -> str:
        return f"ALTER TABLE {table} ADD COLUMN {self.col(name)} {self.types[kind].replace(' PRIMARY KEY', '')}"

    def index(self, name: str, table: str, col: str) -> str:
        return f"CREATE INDEX IF NOT EXISTS {name} ON {table}({self.col(col)})"


class PostgresDialect(Dialect):
    name = "postgresql"
    reserved = {"user": '"user"'}
    types = {"id": "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", "key": "TEXT PRIMARY KEY",
             "ikey": "BIGINT PRIMARY KEY", "int": "BIGINT", "int0": "BIGINT DEFAULT 0", "real": "DOUBLE PRECISION",
             "short": "TEXT", "long": "TEXT"}
    lock_sql = "SELECT name FROM kora_locks WHERE name=? FOR UPDATE"

    def sql(self, sql: str) -> str:
        out = []
        for lit, part in _split_literals(super().sql(sql)):
            part = part.replace("%", "%%")             # psycopg reads % as a placeholder everywhere
            out.append(part if lit else part.replace("?", "%s"))
        return "".join(out)

    def returning_id(self, sql: str) -> str:
        return sql.rstrip().rstrip(";") + " RETURNING id"

    def add_column(self, table, name, kind):
        return f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {self.col(name)} {self.types[kind]}"


class HanaDialect(Dialect):
    """SAP HANA: unquoted names are upper case, so rows come back with upper-case keys (the backend lowers them).
    USER is a function name in HANA and is quoted; NCLOB holds free text, NVARCHAR anything compared or indexed."""
    name = "hana"
    reserved = {"user": '"USER"'}
    types = {"id": "BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", "key": "NVARCHAR(256) PRIMARY KEY",
             "ikey": "BIGINT PRIMARY KEY", "int": "BIGINT", "int0": "BIGINT DEFAULT 0", "real": "DOUBLE",
             "short": "NVARCHAR(256)", "long": "NCLOB"}
    lock_sql = "SELECT name FROM kora_locks WHERE name=? FOR UPDATE"

    def sql(self, sql: str) -> str:
        out = []
        for lit, part in _split_literals(super().sql(sql)):
            out.append(part if lit else re.sub(r"\bsubstr\(", "SUBSTRING(", part, flags=re.I))
        return "".join(out)

    def ddl(self, table, cols):                       # HANA has no CREATE TABLE IF NOT EXISTS: the backend checks first
        body = ", ".join(f"{self.col(n)} {self.types[k]}" for n, k in cols)
        return f"CREATE COLUMN TABLE {table}({body})"

    def add_column(self, table, name, kind):
        return f"ALTER TABLE {table} ADD ({self.col(name)} {self.types[kind]})"

    def index(self, name, table, col):
        return f"CREATE INDEX {name} ON {table}({self.col(col)})"


def _clean(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if hasattr(v, "read") and not isinstance(v, (str, bytes)):    # HANA LOB
        v = v.read()
    return v


# ---------------------------------------------------------------------------------------------- backends
class SQLiteBackend:
    """One write connection under one lock; reads use a connection per thread (WAL serves them in parallel,
    found with `kora bench`, 1.4). Transactions use BEGIN IMMEDIATE, which also serialises other processes."""
    dialect = Dialect()
    integrity_errors = (sqlite3.IntegrityError,)

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()
        self._local = threading.local()
        self._db = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=5000")
        self._db.execute("PRAGMA secure_delete=ON")      # deleted content is overwritten, not left in free pages

    @contextmanager
    def connection(self, write: bool):
        if write or self.path == ":memory:":
            with self._lock:
                yield self._db
            return
        c = getattr(self._local, "reader", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA busy_timeout=5000")
            self._local.reader = c
        yield c

    @contextmanager
    def tx(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def execute(self, conn, sql, args):
        return conn.execute(sql, args)

    def fetch(self, cur) -> list[dict]:
        return [dict(r) for r in cur.fetchall()]

    def lastid(self, conn, cur) -> int:
        return cur.lastrowid

    def columns(self, conn, table) -> set[str] | None:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        return cols or None

    def init_lock(self):
        return self.tx()

    def close(self):
        self._db.close()


class PostgresBackend:
    dialect = PostgresDialect()

    def __init__(self, url: str, pool_size: int = 10):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg_pool import ConnectionPool
        self.integrity_errors = (psycopg.IntegrityError,)
        psycopg.connect(url, connect_timeout=10).close()   # fail now with the real reason, not with a pool timeout
        self.pool = ConnectionPool(url, min_size=1, max_size=pool_size, open=True,
                                   kwargs={"autocommit": True, "row_factory": dict_row})

    @contextmanager
    def connection(self, write: bool):
        with self.pool.connection() as c:
            yield c

    @contextmanager
    def tx(self):
        with self.pool.connection() as c, c.transaction():
            yield c

    def execute(self, conn, sql, args):
        return conn.execute(sql, tuple(args))         # always with params: the dialect doubled every %

    def fetch(self, cur) -> list[dict]:
        return [{k: _clean(v) for k, v in r.items()} for r in cur.fetchall()] if cur.description else []

    def lastid(self, conn, cur) -> int:
        return cur.fetchone()["id"]

    def columns(self, conn, table):
        rows = conn.execute("SELECT column_name FROM information_schema.columns "
                            "WHERE table_schema=current_schema() AND table_name=%s", (table,)).fetchall()
        return {r["column_name"] for r in rows} or None

    @contextmanager
    def init_lock(self):                               # instances starting together must not create tables twice
        with self.tx() as c:
            c.execute("SELECT pg_advisory_xact_lock(4711530)")
            yield c

    def close(self):
        self.pool.close()


class HanaBackend:
    """SAP HANA Cloud through hdbcli. hdbcli connections are not thread-safe: a small pool hands one to each
    operation. Not tested against a real HANA system yet; the dialect is unit-tested with a fake driver."""
    dialect = HanaDialect()

    def __init__(self, params: dict, pool_size: int = 10, connect=None):
        if connect is None:
            from hdbcli import dbapi
            connect = dbapi.connect
            self.integrity_errors = (dbapi.IntegrityError,)
        else:
            self.integrity_errors = (getattr(connect, "IntegrityError", Exception),)
        self._params, self._connect = params, connect
        self._free: queue.LifoQueue = queue.LifoQueue()
        self._sem = threading.BoundedSemaphore(pool_size)

    @contextmanager
    def _get(self):
        with self._sem:
            try:
                c = self._free.get_nowait()
            except queue.Empty:
                c = self._connect(**self._params)
            try:
                yield c
            except BaseException:
                try:
                    c.rollback()
                except Exception:
                    c = None                           # broken connection: drop it
                raise
            finally:
                if c is not None:
                    self._free.put(c)

    @contextmanager
    def connection(self, write: bool):
        with self._get() as c:
            c.setautocommit(True)
            yield c

    @contextmanager
    def tx(self):
        with self._get() as c:
            c.setautocommit(False)
            try:
                yield c
            except BaseException:
                c.rollback()
                c.setautocommit(True)
                raise
            c.commit()
            c.setautocommit(True)

    def execute(self, conn, sql, args):
        cur = conn.cursor()
        cur.execute(sql, tuple(args)) if args else cur.execute(sql)
        return cur

    def fetch(self, cur) -> list[dict]:
        if not cur.description:
            return []
        names = [d[0].lower() for d in cur.description]
        return [{n: _clean(v) for n, v in zip(names, row)} for row in cur.fetchall()]

    def lastid(self, conn, cur) -> int:
        c = conn.cursor()
        c.execute("SELECT CURRENT_IDENTITY_VALUE() FROM DUMMY")
        return int(c.fetchone()[0])

    def columns(self, conn, table):
        c = conn.cursor()
        c.execute("SELECT COLUMN_NAME FROM TABLE_COLUMNS WHERE SCHEMA_NAME=CURRENT_SCHEMA AND TABLE_NAME=?",
                  (table.upper(),))
        return {r[0].lower() for r in c.fetchall()} or None

    @contextmanager
    def init_lock(self):
        with self.tx() as c:
            yield c

    def close(self):
        while not self._free.empty():
            self._free.get_nowait().close()


def _vcap(kind: str) -> str | dict:
    """Credentials of a bound service on Cloud Foundry (VCAP_SERVICES). Read at runtime by the app itself."""
    services = json.loads(os.environ.get("VCAP_SERVICES") or "{}")
    for label, instances in services.items():
        for s in instances:
            names = {label, *(s.get("tags") or [])}
            if kind == "postgresql" and names & {"postgresql", "postgresql-db", "postgres"}:
                c = s["credentials"]
                if c.get("uri"):
                    return c["uri"]
                return (f"postgresql://{c['username']}:{c['password']}@{c['hostname']}:{c['port']}/{c['dbname']}"
                        "?sslmode=require")
            if kind == "hana" and names & {"hana", "hanatrial"}:
                c = s["credentials"]
                p = {"address": c["host"], "port": int(c["port"]), "user": c["user"], "password": c["password"],
                     "encrypt": True, "sslValidateCertificate": True}
                if c.get("schema"):
                    p["currentSchema"] = c["schema"]
                return p
    raise RuntimeError(f"no bound {kind} service found in VCAP_SERVICES")


def hana_params(url: str) -> dict:
    u = urlparse(url)
    q = {k: v[-1] for k, v in parse_qs(u.query).items()}
    p = {"address": u.hostname, "port": u.port or 443, "user": unquote(u.username or ""),
         "password": unquote(u.password or ""), "encrypt": q.get("encrypt", "true").lower() != "false",
         "sslValidateCertificate": q.get("validate", "true").lower() != "false"}
    if q.get("schema"):
        p["currentSchema"] = q["schema"]
    return p


def backend_for(target, pool_size: int | None = None):
    pool_size = pool_size or int(os.environ.get("KORA_DB_POOL", "10"))
    t = str(target)
    if t.startswith("vcap:"):
        kind = t.split(":", 1)[1]
        cred = _vcap(kind)
        return PostgresBackend(cred, pool_size) if kind == "postgresql" else HanaBackend(cred, pool_size)
    if t.startswith(("postgresql://", "postgres://")):
        return PostgresBackend(t, pool_size)
    if t.startswith("hana://"):
        return HanaBackend(hana_params(t), pool_size)
    return SQLiteBackend(t)


def describe(target) -> str:
    """Where the store lives, without credentials (for logs and kora check)."""
    t = str(target)
    if "://" in t:
        u = urlparse(t)
        return f"{u.scheme}://{u.hostname}:{u.port or ''}{u.path}"
    return t


# ---------------------------------------------------------------------------------------------- store
class Store:
    def __init__(self, target: Path | str, backend=None):
        self.target = str(target)
        self.path = self.target                        # kept for callers of 1.4
        self.b = backend or backend_for(target)
        self.d = self.b.dialect
        self._local = threading.local()
        self.private = vault_mod.private_mode()
        self.vault = vault_mod.Vault()             # privacy mode: text of the turns and jobs this instance holds
        self.home: str | None = None               # the instance id, set by the runtime
        self._init_schema()

    # ------------------------------------------------------------------ privacy mode: text in memory only
    def _text(self, table: str, kw: dict) -> tuple[dict, dict]:
        """Split column values into (for the database, for memory). Without privacy mode all go to the database."""
        if not self.private:
            return kw, {}
        names = vault_mod.TEXT_FIELDS[table]
        return ({k: v for k, v in kw.items() if k not in names}, {k: v for k, v in kw.items() if k in names})

    def _with_text(self, table: str, row: dict | None) -> dict | None:
        if row and self.private and row.get("id") is not None:
            row.update(self.vault.get(table, row["id"]))
        return row

    def holds(self, tid: int) -> bool:
        """Whether this instance may work on a turn: always without privacy mode, else only its own turns."""
        if not self.private:
            return True
        t = self.one("SELECT home FROM turns WHERE id=?", (tid,))
        return bool(t) and t["home"] == self.home

    def checkpoint(self):
        """SQLite: write the WAL file back and truncate it, so deleted draft content does not linger in it."""
        if self.private and self.kind == "sqlite":
            try:
                self.q("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:                      # busy readers: try again at the next sweep
                pass

    def drop_text(self, tid: int, keep_answer: bool = True):
        """The turn is answered: forget its question, context, tasks and results; the answer expires later."""
        if not self.private:
            return
        for r in self.q("SELECT id FROM jobs WHERE turn=?", (tid,)):
            self.vault.drop("jobs", r["id"])
        if keep_answer:
            self.vault.drop("turns", tid, "question", "context", "assertion")
            self.vault.expire("turns", tid, vault_mod.answer_ttl())
        else:
            self.vault.drop("turns", tid)

    @property
    def kind(self) -> str:
        return self.d.name

    # ------------------------------------------------------------------ schema
    def schema_sql(self) -> list[str]:
        out = [self.d.ddl(t, cols) for t, cols in TABLES.items()]
        out += [self.d.index(*i) for i in INDEXES]
        return out

    def _init_schema(self):
        with self.b.init_lock() as c:
            for table, cols in TABLES.items():
                have = self.b.columns(c, table)
                if have is None:
                    self.b.execute(c, self.d.ddl(table, cols), ())
                    continue
                for name, kind in cols:                # older files: add what later versions brought
                    if name not in have:
                        self.b.execute(c, self.d.add_column(table, name, kind), ())
            for name, table, col in INDEXES:
                if self.d.name == "hana":
                    cur = c.cursor()
                    cur.execute("SELECT COUNT(*) FROM INDEXES WHERE SCHEMA_NAME=CURRENT_SCHEMA AND INDEX_NAME=?",
                                (name.upper(),))
                    if cur.fetchone()[0]:
                        continue
                self.b.execute(c, self.d.index(name, table, col), ())
            for name in LOCKS:
                sql = self.d.sql("SELECT name FROM kora_locks WHERE name=?")
                if not self.b.fetch(self.b.execute(c, sql, (name,))):
                    self.b.execute(c, self.d.sql("INSERT INTO kora_locks(name) VALUES(?)"), (name,))

    # ------------------------------------------------------------------ primitives
    @contextmanager
    def _conn(self, write: bool):
        t = getattr(self._local, "tx", None)
        if t is not None:
            yield t
        else:
            with self.b.connection(write) as c:
                yield c

    @contextmanager
    def tx(self):
        """One transaction. Calls to q, x and changed inside it (same thread) take part in it."""
        if getattr(self._local, "tx", None) is not None:
            yield self
            return
        with self.b.tx() as c:
            self._local.tx = c
            try:
                yield self
            finally:
                self._local.tx = None

    def q(self, sql: str, args=()) -> list[dict]:
        sql = self.d.sql(sql)
        with self._conn(False) as c:
            return self.b.fetch(self.b.execute(c, sql, args))

    def one(self, sql: str, args=()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args=()) -> int:
        """Run a write. For an INSERT into a table with an id, return the new id."""
        m = re.match(r"\s*INSERT\s+INTO\s+(\w+)", sql, re.I)
        with_id = bool(m) and any(k == "id" for _, k in TABLES.get(m.group(1), []))
        sql = self.d.sql(sql)
        if with_id:
            sql = self.d.returning_id(sql)
        with self._conn(True) as c:
            cur = self.b.execute(c, sql, args)
            return self.b.lastid(c, cur) if with_id else cur.rowcount

    def changed(self, sql: str, args=()) -> int:
        """Run a write and return the number of changed rows (for compare-and-set updates)."""
        with self._conn(True) as c:
            return self.b.execute(c, self.d.sql(sql), args).rowcount

    def upsert(self, table: str, key: str, value, **cols):
        """Update a row, or insert it if it is missing. Safe when two instances do it at once."""
        if cols:
            sets = ",".join(f"{k}=?" for k in cols)
            if self.changed(f"UPDATE {table} SET {sets} WHERE {key}=?", (*cols.values(), value)):
                return
        names = [key, *cols]
        try:
            self.x(f"INSERT INTO {table}({','.join(names)}) VALUES({','.join('?' * len(names))})", (value, *cols.values()))
        except self.b.integrity_errors:              # someone else inserted it a moment ago
            if cols:
                self.changed(f"UPDATE {table} SET {sets} WHERE {key}=?", (*cols.values(), value))

    def close(self):
        self.b.close()

    # ------------------------------------------------------------------ conversations and messages
    def new_conversation(self, ident) -> int:
        return self.x("INSERT INTO conversations(user,roles,scope,created) VALUES(?,?,?,?)",
                      (ident.user, json.dumps(ident.roles), json.dumps(ident.scope), time.time()))

    def set_conversation_identity(self, cid: int, ident) -> None:
        """A conversation that is continued takes the roles and data scope of the current sign-in: a role that
        was taken away must not live on in a conversation that began before."""
        self.x("UPDATE conversations SET roles=?, scope=? WHERE id=?", (json.dumps(ident.roles), json.dumps(ident.scope), cid))

    def conversation(self, cid: int) -> dict | None:
        c = self.one("SELECT * FROM conversations WHERE id=?", (cid,))
        if c:
            c["roles"] = json.loads(c["roles"]); c["scope"] = json.loads(c["scope"])
        return c

    def conversations_of(self, user: str) -> set[int]:
        return {r["id"] for r in self.q("SELECT id FROM conversations WHERE user=?", (user,))}

    def add_message(self, cid: int, role: str, text: str):
        if self.private:                          # the caller keeps the conversation, not KORA
            return
        self.x("INSERT INTO messages(conversation,role,text,created) VALUES(?,?,?,?)", (cid, role, text, time.time()))

    def history(self, cid: int, n: int = 10) -> list[dict]:
        if self.private:
            return []
        return list(reversed(self.q("SELECT role,text FROM messages WHERE conversation=? ORDER BY id DESC LIMIT ?", (cid, n))))

    # ------------------------------------------------------------------ turns
    def new_turn(self, cid: int, question: str, context: list | None = None, ident=None) -> int:
        """ident: the sign-in that asked. Its roles and scope stay with this turn; the conversation's are those of
        whoever asked last, and another request can change them before this turn is planned."""
        who = (json.dumps(ident.roles), json.dumps(ident.scope)) if ident is not None else (None, None)
        if not self.private:
            return self.x("INSERT INTO turns(conversation,question,status,created,roles,scope) VALUES(?,?,?,?,?,?)",
                          (cid, question, "planning", time.time(), *who))
        # only this instance has the question: it alone plans the turn (see claim_turn)
        tid = self.x("INSERT INTO turns(conversation,status,created,home,roles,scope) VALUES(?,?,?,?,?,?)",
                     (cid, "planning", time.time(), self.home, *who))
        self.vault.put("turns", tid, question=question, context=context or [])
        return tid

    def turn(self, tid: int) -> dict | None:
        t = self._with_text("turns", self.one("SELECT * FROM turns WHERE id=?", (tid,)))
        if t and self.private and t["status"] in ("answered", "failed") and t.get("answer") is None:
            t["answer"] = ("The answer is no longer kept: KORA holds answers only for a short time "
                           "(privacy mode, KORA_ANSWER_TTL) or on the instance that worked on the request.")
            t["expired"] = True
        return t

    def set_turn(self, tid: int, **kw):
        db, mem = self._text("turns", kw)
        if mem:
            self.vault.put("turns", tid, **mem)
        if db:
            cols = ",".join(f"{k}=?" for k in db)
            self.x(f"UPDATE turns SET {cols} WHERE id=?", (*db.values(), tid))

    def claim_turn(self, planner: str, tid: int | None = None) -> int | None:
        """Take a turn that waits for planning: the given one, or the oldest. Only one instance gets it."""
        mine, args = ("AND home=? ", (self.home,)) if self.private else ("", ())
        ids = [tid] if tid else [r["id"] for r in
                                  self.q(f"SELECT id FROM turns WHERE status='planning' AND planner IS NULL {mine}ORDER BY id LIMIT 5", args)]
        if self.private:
            ids = [i for i in ids if self.vault.has("turns", i)]
        for i in ids:
            if self.changed("UPDATE turns SET planner=?, planned=? WHERE id=? AND status='planning' AND planner IS NULL",
                            (planner, time.time(), i)):
                return i
        return None

    def claim_gather(self, tid: int) -> bool:
        """Move a running turn to gathering once none of its jobs waits or runs. True for exactly one caller."""
        return bool(self.changed(
            "UPDATE turns SET status='gathering' WHERE id=? AND status='running' AND NOT EXISTS "
            "(SELECT 1 FROM jobs WHERE turn=? AND status IN ('waiting','running','blocked'))", (tid, tid)))

    # ------------------------------------------------------------------ jobs
    def add_job(self, *, conversation, turn, skill, task, source, ident, model, profile, status="waiting",
                step=None, waits_for=None, parent=None) -> int:
        jid = self.x("""INSERT INTO jobs(conversation,turn,skill,task,source,user,roles,scope,status,model,profile,created,plan_step,waits_for,home,parent)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                     (conversation, turn, skill, None if self.private else task, source, ident.user, json.dumps(ident.roles),
                      json.dumps(ident.scope), status, model, profile, time.time(), step,
                      json.dumps(waits_for) if waits_for else None, self.home if self.private and turn else None, parent))
        if self.private:
            self.vault.put("jobs", jid, task=task)
        return jid

    def job(self, jid: int) -> dict | None:
        j = self._with_text("jobs", self.one("SELECT * FROM jobs WHERE id=?", (jid,)))
        if j:
            j["roles"] = json.loads(j["roles"] or "[]"); j["scope"] = json.loads(j["scope"] or "{}")
            j["flags"] = json.loads(j.get("flags") or "[]")
            j["waits_for"] = json.loads(j.get("waits_for") or "[]")
        return j

    # ------------------------------------------------------------------ chains
    def _jobs_by_id(self, ids: list[int]) -> list[dict]:
        if not ids:
            return []
        return [self._with_text("jobs", r) for r in
                self.q(f"SELECT id, plan_step, skill, status, result, error, flags FROM jobs WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id",
                       tuple(ids))]

    def earlier_results(self, job: dict) -> list[dict]:
        """Results of the jobs a chained job waits for, in plan order."""
        return self._jobs_by_id(job.get("waits_for") or [])

    def release_blocked(self, tid: int) -> tuple[int, int]:
        """Move blocked jobs of a turn on: to waiting once every job they wait for is done and no draft of those
        jobs waits for a human; to failed once one of them failed, was refused or had its draft rejected.
        Every move is a conditional update, so exactly one instance makes it. Repeats until nothing moves,
        because a failed step also stops the steps after it. Returns (released, failed)."""
        released = failed = 0
        while True:
            moved = False
            for j in self.q("SELECT id, waits_for FROM jobs WHERE turn=? AND status='blocked' ORDER BY id", (tid,)):
                ids = json.loads(j["waits_for"] or "[]")
                deps = self._jobs_by_id(ids)
                apps = self.q(f"SELECT a.status, a.job FROM approvals a WHERE a.job IN ({','.join('?' * len(ids))})",
                              tuple(ids)) if ids else []
                bad = [d for d in deps if d["status"] in ("failed", "rejected")]
                if len(deps) < len(ids):
                    reason = "an earlier step is missing from the plan"
                elif bad:
                    d = bad[0]
                    reason = f"earlier step {d['plan_step'] or d['id']} ({d['skill']}) {'was refused' if d['status'] == 'rejected' else 'failed'}"
                elif any(a["status"] == "rejected" for a in apps):
                    reason = "a draft of an earlier step was rejected"
                elif any(a["status"] == "expired" for a in apps):
                    reason = "a draft of an earlier step expired without a decision"
                else:
                    reason = None
                if reason:
                    if self.changed("UPDATE jobs SET status='failed', finished=? WHERE id=? AND status='blocked'",
                                    (time.time(), j["id"])):
                        self.set_job(j["id"], error=f"not started: {reason}")
                        failed += 1; moved = True
                    continue
                if any(d["status"] not in ("done", "empty") for d in deps):
                    continue
                if any(a["status"] in ("pending", "applying") for a in apps):
                    continue                    # the chain waits for the human; nothing holds a thread meanwhile
                inherited = [f for d in deps for f in json.loads(d["flags"] or "[]")]
                if inherited:                   # manipulated content upstream: no act command downstream either
                    self.x("UPDATE jobs SET flags=? WHERE id=? AND status='blocked'",
                           (json.dumps([{**f, "inherited": True} for f in inherited][-10:]), j["id"]))
                if self.changed("UPDATE jobs SET status='waiting' WHERE id=? AND status='blocked'", (j["id"],)):
                    released += 1; moved = True
            if not moved:
                return released, failed

    def blocked_turns(self) -> list[int]:
        mine, args = ("AND home=?", (self.home,)) if self.private else ("", ())
        return [r["turn"] for r in self.q(f"SELECT DISTINCT turn FROM jobs WHERE status='blocked' AND turn IS NOT NULL {mine}", args)]

    def stale_chains(self, older_than: float) -> list[dict]:
        """Privacy mode: blocked jobs of this instance whose earlier step has a draft that has waited for a
        decision longer than older_than seconds. The chain gives up; the draft itself stays open."""
        if not self.private:
            return []
        out = []
        for j in self.q("SELECT id, turn, waits_for FROM jobs WHERE status='blocked' AND home=?", (self.home,)):
            ids = json.loads(j["waits_for"] or "[]")
            if ids and self.one(f"SELECT id FROM approvals WHERE job IN ({','.join('?' * len(ids))}) "
                                "AND status IN ('pending','applying') AND created<?", (*ids, time.time() - older_than)):
                out.append(j)
        return out

    def taint(self, jid: int, finding: dict):
        """Mark a job: it has read content the guard considers manipulated."""
        with self.tx():
            j = self.one("SELECT flags FROM jobs WHERE id=?", (jid,))
            flags = json.loads((j or {}).get("flags") or "[]")
            if self.private:                        # the rules that matched, not the text they matched in
                finding = {k: v for k, v in finding.items() if k != "evidence"}
            flags.append(finding)
            self.x("UPDATE jobs SET flags=? WHERE id=?", (json.dumps(flags[-10:]), jid))

    def set_job(self, jid: int, **kw):
        db, mem = self._text("jobs", kw)
        if mem:
            self.vault.put("jobs", jid, **mem)
        if db:
            cols = ",".join(f"{k}=?" for k in db)
            self.x(f"UPDATE jobs SET {cols} WHERE id=?", (*db.values(), jid))

    def scheduled_pending(self, skill: str) -> bool:
        return self.one("SELECT id FROM jobs WHERE skill=? AND source='schedule' AND status IN ('waiting','running')",
                        (skill,)) is not None

    def claim_next(self, busy_models: dict | None, max_per_model: dict, worker: str = "") -> dict | None:
        """Take the next waiting job, prompt jobs before scheduled ones, respecting per-model ceilings.

        The ceilings count running jobs in the database, so they hold across instances. A lock row serialises
        claims (two instances could otherwise both see "0 opus jobs running" and both start one); a claim is
        a few milliseconds, so this is no bottleneck. busy_models is ignored and kept for callers of 1.4."""
        with self.tx():
            if self.d.lock_sql:
                self.q(self.d.lock_sql, ("claim",))
            running = {r["model"]: r["n"] for r in
                       self.q("SELECT model, count(*) n FROM jobs WHERE status='running' GROUP BY model")}
            mine, args = ("AND (home=? OR home IS NULL) ", (self.home,)) if self.private else ("", ())
            full = sorted(m for m, lim in max_per_model.items() if lim is not None and running.get(m, 0) >= lim)
            if full:                                # left out in the query: waiting jobs of a full model must not
                mine += f"AND model NOT IN ({','.join('?' * len(full))}) "     # hide the jobs behind them
                args = (*args, *full)
            for j in self.q(f"SELECT id, model FROM jobs WHERE status='waiting' {mine}ORDER BY {PRIO}, id LIMIT 200", args):
                if self.changed("UPDATE jobs SET status='running', started=?, worker=? WHERE id=? AND status='waiting'",
                                (time.time(), worker, j["id"])):
                    return self.job(j["id"])
        return None

    def turn_jobs(self, tid: int) -> list[dict]:
        return [self._with_text("jobs", r) for r in self.q("SELECT * FROM jobs WHERE turn=? ORDER BY id", (tid,))]

    # ------------------------------------------------------------------ leases: scheduler leader, live instances
    def lease(self, name: str, holder: str, ttl: float) -> bool:
        """Take or renew a lease. True while this holder has it; another holder gets it once it expired."""
        now = time.time()
        if self.changed("UPDATE kora_leases SET holder=?, expires=? WHERE name=? AND (holder=? OR expires<?)",
                        (holder, now + ttl, name, holder, now)):
            return True
        try:
            self.x("INSERT INTO kora_leases(name,holder,expires) VALUES(?,?,?)", (name, holder, now + ttl))
            return True
        except self.b.integrity_errors:
            return False

    def release(self, name: str, holder: str):
        self.changed("DELETE FROM kora_leases WHERE name=? AND holder=?", (name, holder))

    def live_instances(self) -> set[str]:
        return {r["holder"] for r in self.q("SELECT holder FROM kora_leases WHERE name LIKE 'instance:%' AND expires>=?",
                                            (time.time(),))}

    def reap(self) -> list[int]:
        """Jobs and turns of instances that stopped without finishing them: mark them failed.
        Returns the turns whose jobs were failed, so the caller can gather them."""
        live = self.live_instances()
        turns = []
        for j in self.q("SELECT id, turn, worker FROM jobs WHERE status='running'"):
            if j["worker"] and j["worker"] not in live:
                if self.changed("UPDATE jobs SET status='failed', error=?, finished=? WHERE id=? AND status='running'",
                                ("the KORA instance running this job stopped", time.time(), j["id"])) and j["turn"]:
                    turns.append(j["turn"])
        for t in self.q("SELECT id, planner FROM turns WHERE status='planning' AND planner IS NOT NULL"):
            if t["planner"] not in live:
                self.changed("UPDATE turns SET status='failed', answer=?, finished=? WHERE id=? AND status='planning'",
                             ("Planning was interrupted because a KORA instance stopped. Please ask again.", time.time(), t["id"]))
        if self.private:                            # the text of these requests went with the instance: nothing to resume
            gone = "The KORA instance holding this request stopped; its content is not kept. Please ask again."
            for t in self.q("SELECT id, home FROM turns WHERE status IN ('planning','running','gathering') AND home IS NOT NULL"):
                if t["home"] not in live and t["home"] != self.home:
                    self.changed("UPDATE jobs SET status='failed', finished=? WHERE turn=? AND status IN ('waiting','blocked','running')",
                                 (time.time(), t["id"]))
                    # a draft of this request stays valid, but the steps after it went with the instance: say so
                    self.x("UPDATE approvals SET warning=coalesce(warning || ' ', '') || ? WHERE status='pending' "
                           "AND job IN (SELECT id FROM jobs WHERE turn=?) AND (warning IS NULL OR warning NOT LIKE '%was interrupted%')",
                           ("The request this draft belongs to was interrupted by a restart: approving carries out this "
                            "action only; the steps after it will not run.", t["id"]))
                    self.changed("UPDATE turns SET status='failed', answer=?, finished=? WHERE id=? AND status IN ('planning','running','gathering')",
                                 (gone, time.time(), t["id"]))
        # scheduled jobs carry no request text: any instance may take them once their instance is gone
        for j in self.q("SELECT id, home FROM jobs WHERE status='waiting' AND turn IS NULL AND home IS NOT NULL"):
            if j["home"] not in live:
                self.changed("UPDATE jobs SET home=NULL WHERE id=? AND status='waiting'", (j["id"],))
        self.changed("DELETE FROM kora_leases WHERE name LIKE 'instance:%' AND expires<?", (time.time() - 3600,))
        return turns

    # ------------------------------------------------------------------ schedule state
    def schedule_state(self) -> dict[int, dict]:
        return {r["entry"]: r for r in self.q("SELECT * FROM schedule_state")}

    def set_schedule(self, entry: int, **cols):
        self.upsert("schedule_state", "entry", entry, **cols)

    # ------------------------------------------------------------------ gateway: approvals carried out
    # A draft is known to the gateway service by a fingerprint (number, creation time, command and content), not
    # by its number alone: numbers start again at 1 when the core gets a new database, and two cores may share
    # one gateway service. The row exists while the draft is being carried out and stays when it is done.
    def begin_apply(self, draft: str, approval: int, created: float | None = None, stale: float = APPLY_STALE) -> str:
        """new: this caller carries the draft out. done: it was carried out. running: another call is at it right
        now. unknown: a call started long ago and never ended (the service stopped in between). The first caller
        wins across all gateway instances sharing this database."""
        now = time.time()
        try:
            self.x("INSERT INTO gateway_drafts(draft,approval,at) VALUES(?,?,?)", (draft, approval, now))
        except self.b.integrity_errors:
            return self.apply_state(draft, approval, created, stale) or "running"
        if self._applied_before_195(approval, created):
            self.x("UPDATE gateway_drafts SET done=? WHERE draft=?", (now, draft))
            return "done"
        return "new"

    def apply_state(self, draft: str, approval: int, created: float | None = None, stale: float = APPLY_STALE) -> str | None:
        """What the gateway service knows about a draft, without changing anything: None, done, running or unknown."""
        r = self.one("SELECT at, done FROM gateway_drafts WHERE draft=?", (draft,))
        if not r:
            return "done" if self._applied_before_195(approval, created) else None
        if r["done"]:
            return "done"
        return "running" if time.time() - r["at"] < stale else "unknown"

    def once(self, what: str, keep: float = 900.0) -> bool:
        """True the first time `what` is seen, across all instances sharing this database. Remembered for `keep`
        seconds, which is longer than any ticket lives."""
        now = time.time()
        self.changed("DELETE FROM gateway_drafts WHERE draft LIKE 'once:%' AND at < ?", (now - keep,))
        try:
            self.x("INSERT INTO gateway_drafts(draft,approval,at) VALUES(?,?,?)", ("once:" + what, 0, now))
        except self.b.integrity_errors:
            return False
        return True

    def end_apply(self, draft: str, ok: bool):
        if ok:
            self.x("UPDATE gateway_drafts SET done=? WHERE draft=?", (time.time(), draft))
        else:                                   # nothing happened: a later approval may try again
            self.changed("DELETE FROM gateway_drafts WHERE draft=?", (draft,))

    def _applied_before_195(self, approval: int, created: float | None) -> bool:
        """The list of a gateway service before 1.9.5 knew numbers only. Such an entry stands for this draft only
        if it was made after the draft was created; an older entry belongs to another database."""
        if created is None:
            return False
        old = self.one("SELECT at FROM gateway_applied WHERE approval=?", (approval,))
        return bool(old and old["at"] >= created)

    # ------------------------------------------------------------------ sign-in tokens for principal propagation
    # Gateways that sign in as the person need the person's token when a job runs, possibly on another
    # instance and minutes later. It is kept per turn, encrypted with KORA_ASSERTION_KEY (AES-GCM), and
    # deleted when the turn is answered or the token expires. Without the key nothing is kept, and such
    # gateways refuse with a clear message.
    @staticmethod
    def _assertion_key() -> bytes | None:
        k = os.environ.get("KORA_ASSERTION_KEY", "")
        if len(k) < 32:
            return None
        import hashlib
        return hashlib.sha256(k.encode()).digest()

    def save_assertion(self, turn: int, token: str, expires: float) -> bool:
        if self.private:                           # privacy mode: in memory, like the rest of the request
            if not token or expires <= time.time():
                return False
            self.vault.put("turns", turn, assertion=(token, expires))
            return True
        key = self._assertion_key()
        if not key or not token or expires <= time.time():
            return False
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        nonce = os.urandom(12)
        sealed = nonce + AESGCM(key).encrypt(nonce, token.encode(), str(turn).encode())
        import base64
        self.upsert("turn_assertions", "turn", turn, sealed=base64.b64encode(sealed).decode(), expires=expires)
        return True

    def assertion(self, turn: int) -> str | None:
        if self.private:
            tok, exp = self.vault.get("turns", turn).get("assertion") or (None, 0)
            return tok if tok and exp > time.time() else None
        key = self._assertion_key()
        row = self.one("SELECT sealed, expires FROM turn_assertions WHERE turn=?", (turn,)) if key else None
        if not row or (row["expires"] or 0) <= time.time():
            return None
        import base64
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        raw = base64.b64decode(row["sealed"])
        try:
            return AESGCM(key).decrypt(raw[:12], raw[12:], str(turn).encode()).decode()
        except Exception:                               # key changed or row tampered with: treat as missing
            return None

    def drop_assertion(self, turn: int):
        if self.private:
            self.vault.drop("turns", turn, "assertion")
            return
        self.changed("DELETE FROM turn_assertions WHERE turn=?", (turn,))

    def drop_expired_assertions(self) -> int:
        return self.changed("DELETE FROM turn_assertions WHERE expires<?", (time.time(),))

    # ------------------------------------------------------------------ approvals
    def add_approval(self, *, job, user, gateway, command, summary, payload, warning=None, key=None) -> int:
        now = time.time()
        return self.x("""INSERT INTO approvals(job,user,gateway,command,summary,payload,status,created,warning,draft_key,expires)
                         VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                      (job, user, gateway, command, summary, json.dumps(payload), "pending", now, warning, key,
                       now + vault_mod.seconds("KORA_APPROVAL_TTL", 7 * 86400)))

    def mark_seen(self, aid: int, user: str) -> None:
        """A person opened this draft. The first time counts."""
        if not self.one("SELECT id FROM approval_seen WHERE approval=? AND user=?", (aid, user)):
            self.x("INSERT INTO approval_seen(approval, user, at) VALUES(?,?,?)", (aid, user, time.time()))

    def seen_by(self, user: str, ids) -> dict[int, float]:
        """approval id -> when this person first opened it, for those of ids they opened."""
        ids = [int(i) for i in ids]
        if not ids:
            return {}
        rows = self.q(f"SELECT approval, min(at) at FROM approval_seen WHERE user=? AND approval IN ({','.join('?' * len(ids))}) "
                      "GROUP BY approval", (user, *ids))
        return {r["approval"]: r["at"] for r in rows}

    def fail_waiting_prompts(self, models, error: str) -> list[int]:
        """Fail the waiting jobs of questions on these models (they are not reachable): a person gets the
        answer now instead of waiting. Scheduled jobs stay. Returns the turns to move on."""
        models = sorted(models)
        if not models:
            return []
        mine, args = ("AND (home=? OR home IS NULL) ", (self.home,)) if self.private else ("", ())
        turns = []
        for j in self.q(f"SELECT id, turn FROM jobs WHERE status='waiting' AND source<>'schedule' {mine}"
                        f"AND model IN ({','.join('?' * len(models))})", (*args, *models)):
            if self.changed("UPDATE jobs SET status='failed', error=?, finished=? WHERE id=? AND status='waiting'",
                            (error, time.time(), j["id"])):
                turns.append(j["turn"])
        return turns

    def open_draft_keys(self, commands) -> set[str]:
        """The keys of the drafts of these commands that still wait for a human."""
        commands = set(commands)
        return {str(r["draft_key"]) for r in
                self.q("SELECT gateway, command, draft_key FROM approvals WHERE status IN ('pending','applying') AND draft_key IS NOT NULL")
                if f"{r['gateway']}.{r['command']}" in commands}

    def waited_on(self, jid: int, turn: int | None) -> bool:
        """True if a later step of the same chain waits for this job (and so for its own draft's decision)."""
        if not turn:
            return False
        return any(jid in json.loads(r["waits_for"] or "[]")
                   for r in self.q("SELECT waits_for FROM jobs WHERE turn=? AND waits_for IS NOT NULL", (turn,)))

    def open_draft_like(self, gateway: str, command: str, payload, user: str | None = None, key: str | None = None) -> int | None:
        """An approval for the same command about the same thing that is still pending or being applied.
        A second draft (a scheduled run that finds the same work again, a repeated request) would let one
        approver carry out the same action twice. The same thing: the key the gateway gave the draft ("reply to
        mail 7"), because a model words the same reply differently each time; without a key, the same payload."""
        want = json.dumps(payload, sort_keys=True, default=str)
        for r in self.q("SELECT id, payload, user, draft_key FROM approvals WHERE gateway=? AND command=? AND status IN ('pending','applying') "
                        "ORDER BY id", (gateway, command)):
            if user is not None and r["user"] != user:
                continue                            # another person's draft: they must see their own outcome
            if key:
                if r.get("draft_key") == key:
                    return r["id"]
                continue
            try:
                if json.dumps(json.loads(r["payload"] or "{}"), sort_keys=True, default=str) == want:
                    return r["id"]
            except ValueError:
                continue
        return None

    def approval(self, aid: int) -> dict | None:
        a = self.one("SELECT * FROM approvals WHERE id=?", (aid,))
        if a:
            j = self.one("SELECT skill FROM jobs WHERE id=?", (a["job"],)) if a.get("job") else None
            a["skill"] = j["skill"] if j else None      # whose drafts an approver may decide is set per skill
            a["payload"] = json.loads(a["payload"] or "{}")
            a["follow_up"] = json.loads(a["follow_up"]) if a.get("follow_up") else None
        return a

    def set_follow_up(self, aid: int, follow_up: dict) -> bool:
        """Privacy mode, way B: the steps after a draft, for a new run once the draft is approved."""
        return bool(self.changed("UPDATE approvals SET follow_up=? WHERE id=? AND status='pending'",
                                 (json.dumps(follow_up, default=str), aid)))

    def clear_approval(self, aid: int):
        """Privacy mode: once decided or expired, an approval keeps who, what command, when and the outcome;
        its arguments, summary, result, note, warning and follow-up go."""
        if self.private:
            self.x("UPDATE approvals SET payload='{}', summary='(content removed)', result=NULL, note=NULL, warning=NULL, follow_up=NULL "
                   "WHERE id=? AND status NOT IN ('pending','applying')", (aid,))

    def clear_decided(self, older: float = 900) -> int:
        """Privacy mode: content of decided drafts that is still there after `older` seconds goes. The answer of a
        request keeps it for the moment it is written (the reason of a rejection belongs in it); this sweep is
        for requests that never got that far."""
        if not self.private:
            return 0
        return self.changed("UPDATE approvals SET payload='{}', summary='(content removed)', result=NULL, note=NULL, warning=NULL, "
                            "follow_up=NULL WHERE status IN ('applied','rejected') AND decided<? AND summary<>'(content removed)'",
                            (time.time() - older,))

    def expire_approvals(self) -> list[int]:
        """Pending drafts past their validity (KORA_APPROVAL_TTL, default 7 days) expire and lose their content."""
        out = []
        for r in self.q("SELECT id FROM approvals WHERE status='pending' AND expires IS NOT NULL AND expires<?", (time.time(),)):
            if self.changed("UPDATE approvals SET status='expired', decided=? WHERE id=? AND status='pending'", (time.time(), r["id"])):
                self.x("UPDATE approvals SET payload='{}', summary='(content removed)', result=NULL, note=NULL, warning=NULL, follow_up=NULL "
                       "WHERE id=?", (r["id"],))
                self.audit(user=None, job=None, skill=None, kind="approval.expired", approval=r["id"])
                out.append(r["id"])
        return out

    def recover_applying(self, older_than: float = 900) -> list[int]:
        """An approval that was being carried out when its instance stopped stays 'applying': nobody can decide it
        and it never expires. After 15 minutes (a carry-out takes two at most) it is pending again, with a warning,
        because KORA cannot know how far the first attempt got."""
        out = []
        from .gateway import INTERRUPTED as note
        for r in self.q("SELECT id, warning FROM approvals WHERE status='applying' AND decided<?", (time.time() - older_than,)):
            warning = f"{r['warning']} {note}" if r["warning"] and note not in r["warning"] else (r["warning"] or note)
            if self.changed("UPDATE approvals SET status='pending', decided_by=NULL, decided=NULL, warning=? "
                            "WHERE id=? AND status='applying'", (warning, r["id"])):
                self.audit(user=None, job=None, skill=None, kind="approval.interrupted", approval=r["id"])
                out.append(r["id"])
        return out

    def purge(self) -> dict[str, int]:
        """Delete metadata older than KORA_KEEP_DAYS (privacy mode default 90; without privacy mode only when set):
        decided approvals, audit entries, answered turns, their jobs, and conversations without turns."""
        # the numbers of the usage view name nobody: they stay 400 days, whatever KORA_KEEP_DAYS says
        self.changed("DELETE FROM usage WHERE day<?", (time.strftime("%Y-%m-%d", time.gmtime(time.time() - 400 * 86400)),))
        raw = os.environ.get("KORA_KEEP_DAYS", "90" if self.private else "")
        try:
            days = float(raw)
        except ValueError:
            return {}
        if days <= 0:
            return {}
        cut = time.time() - days * 86400
        return {
            # the newest approval stays: SQLite would hand out its id again, and the gateway refuses ids it applied
            "approvals": self.changed("DELETE FROM approvals WHERE status NOT IN ('pending','applying') AND coalesce(decided,created)<? "
                                      "AND id < (SELECT max(id) FROM approvals)", (cut,)),
            "audit": self.changed("DELETE FROM audit WHERE ts<?", (cut,)),
            "approval_seen": self.changed("DELETE FROM approval_seen WHERE at<?", (cut,)),
            "jobs": self.changed("DELETE FROM jobs WHERE status NOT IN ('waiting','running','blocked') AND created<? "
                                 "AND id NOT IN (SELECT job FROM approvals)", (cut,)),
            "turns": self.changed("DELETE FROM turns WHERE status IN ('answered','failed') AND created<?", (cut,)),
            "messages": self.changed("DELETE FROM messages WHERE created<?", (cut,)),
            "conversations": self.changed("DELETE FROM conversations WHERE created<? AND id NOT IN "
                                          "(SELECT conversation FROM turns WHERE conversation IS NOT NULL)", (cut,)),
        }

    # ------------------------------------------------------------------ usage (1.16)
    def count_usage(self, kind: str, model: str, skill: str = "", tokens_in: int = 0, tokens_out: int = 0,
                    requests: int = 1, cache_read: int = 0, cache_write: int = 0) -> None:
        """Add one model call to the numbers of today. kind: orchestrator, worker or guard. Two instances that
        start the same row at the same moment leave two rows; they are summed when read."""
        day = time.strftime("%Y-%m-%d", time.gmtime())
        key = (day, kind, model or "", skill or "")
        n = max(int(requests or 1), 1)
        args = (n, int(tokens_in or 0), int(tokens_out or 0), int(cache_read or 0), int(cache_write or 0), *key)
        if not self.changed("UPDATE usage SET calls=calls+1, requests=coalesce(requests, calls)+?, tokens_in=tokens_in+?, tokens_out=tokens_out+?, "
                            "cache_read=coalesce(cache_read, 0)+?, cache_write=coalesce(cache_write, 0)+? "
                            "WHERE id=(SELECT min(id) FROM usage WHERE day=? AND kind=? AND model=? AND skill=?)", args):
            self.x("INSERT INTO usage(day,kind,model,skill,calls,requests,tokens_in,tokens_out,cache_read,cache_write) "
                   "VALUES(?,?,?,?,1,?,?,?,?,?)", (*key, *args[:5]))

    def usage_rows(self, since: str) -> list[dict]:
        return self.q("SELECT day,kind,model,skill,sum(calls) calls,sum(coalesce(requests, calls)) requests,sum(tokens_in) tokens_in,sum(tokens_out) tokens_out,"
                      "sum(coalesce(cache_read, 0)) cache_read,sum(coalesce(cache_write, 0)) cache_write "
                      "FROM usage WHERE day>=? GROUP BY day,kind,model,skill ORDER BY day", (since,))

    # ------------------------------------------------------------------ audit
    def audit(self, *, user, job, skill, kind, **detail):
        if self.private:
            detail = scrub(detail)
        self.x("INSERT INTO audit(ts,user,job,skill,kind,detail) VALUES(?,?,?,?,?,?)",
               (time.time(), user, job, skill, kind, json.dumps(detail, default=str)))


CONTENT_KEYS = ("text", "question", "answer", "task", "result", "evidence", "error", "context", "note", "reason_text")
_ERROR_KIND = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*(Error|Exception|Denied|Refused|Timeout|SignIn\w*|Unavailable|Failed)$")


def scrub(detail: dict) -> dict:
    """Privacy mode: the audit says who did what when, never what was asked, found or answered.
    Arguments of gateway commands keep their names only; errors keep their kind."""
    out = {}
    for k, v in detail.items():
        if k in CONTENT_KEYS:
            if k == "error" and v:             # the kind of error (an exception class name) or just "error"
                kind = str(v).split(":", 1)[0].strip()
                out["error"] = kind if _ERROR_KIND.match(kind) else "error"
            elif k == "note" and v:
                out["note"] = True                  # that there was a note, not what it said
            continue
        if k == "args" and isinstance(v, dict):
            out["arg_names"] = sorted(v)
            continue
        out[k] = v
    return out


def copy(src: Store, dst: Store, batch: int = 500) -> dict[str, int]:
    """Copy all rows from one store into another (e.g. a SQLite file into PostgreSQL), keeping the ids.
    The target must be empty. Afterwards the id counters of the target continue after the highest id.
    Leases and lock rows belong to running instances and are not copied."""
    counts = {}
    skip = ("kora_locks", "kora_leases")
    for table, cols in TABLES.items():
        if table not in skip and dst.one(f"SELECT count(*) n FROM {table}")["n"]:
            raise RuntimeError(f"target table {table} is not empty")
    for table, cols in TABLES.items():
        if table in skip:
            continue
        names = [n for n, _ in cols]
        rows = src.q(f"SELECT {','.join(names)} FROM {table} ORDER BY {names[0]}")
        ins = f"INSERT INTO {table}({','.join(names)}) VALUES({','.join('?' * len(names))})"
        sql = dst.d.sql(ins)
        with dst.tx():
            with dst._conn(True) as c:
                for r in rows:
                    dst.b.execute(c, sql, tuple(r[n] for n in names))
        counts[table] = len(rows)
        if cols[0][1] == "id" and rows:
            nxt = max(r["id"] for r in rows) + 1
            if dst.kind == "postgresql":
                dst.q(f"SELECT setval(pg_get_serial_sequence('{table}','id'), ?, false)", (nxt,))
            elif dst.kind == "hana":
                dst.x(f"ALTER TABLE {table} ALTER (id BIGINT GENERATED BY DEFAULT AS IDENTITY (START WITH {nxt}))")
    return counts
