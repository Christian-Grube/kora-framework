"""Several instances on one database; the SQL dialects; migration of older SQLite files.

The tests marked "both" run on a shared SQLite file and, if KORA_TEST_DB_URL is set, on PostgreSQL.
HANA is covered by dialect tests with a fake driver only."""
import json, os, shutil, sqlite3, threading, time
from pathlib import Path
import pytest

from kora import store as store_mod
from kora.store import HanaBackend, HanaDialect, PostgresDialect, Store

ROOT = Path(__file__).resolve().parent.parent
PG = os.environ.get("KORA_TEST_DB_URL")
TARGETS = ["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(not PG, reason="KORA_TEST_DB_URL not set"))]


@pytest.fixture(params=TARGETS)
def target(request, tmp_path):
    return str(tmp_path / "shared.db") if request.param == "sqlite" else PG


class Ident:
    def __init__(self, user="alex", roles=("staff",), scope=None):
        self.user, self.roles, self.scope = user, list(roles), scope or {}


def waiting_jobs(s: Store, n: int, model: str, turn=None) -> list[int]:
    return [s.add_job(conversation=None, turn=turn, skill="stock-keeper", task="t", source="prompt", ident=Ident(),
                      model=model, profile="read") for _ in range(n)]


# ------------------------------------------------------------------------------ claims across instances
def test_each_job_is_claimed_once_by_racing_instances(target):
    a, b = Store(target), Store(target)
    ids = waiting_jobs(a, 40, "haiku")
    got, lock = [], threading.Lock()

    def drain(s, name):
        while True:
            j = s.claim_next(None, {}, name)
            if not j:
                return
            with lock:
                got.append(j["id"])

    ts = [threading.Thread(target=drain, args=(s, n)) for s, n in ((a, "A"), (b, "B"), (a, "A2"), (b, "B2"))]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert sorted(got) == sorted(ids)                      # every job once, none twice
    a.close(); b.close()


def test_model_ceiling_holds_across_instances(target):
    a, b = Store(target), Store(target)
    waiting_jobs(a, 3, "opus")
    results = []
    ts = [threading.Thread(target=lambda s=s: results.append(s.claim_next(None, {"opus": 1}, "X"))) for s in (a, b, a, b)]
    [t.start() for t in ts]; [t.join() for t in ts]
    claimed = [r for r in results if r]
    assert len(claimed) == 1                              # two instances, but only one opus job at a time
    a.set_job(claimed[0]["id"], status="done", finished=time.time())
    assert b.claim_next(None, {"opus": 1}, "B")["model"] == "opus"
    a.close(); b.close()


def test_gather_is_claimed_once(target):
    a, b = Store(target), Store(target)
    cid = a.new_conversation(Ident())
    tid = a.new_turn(cid, "q")
    a.set_turn(tid, status="running")
    jid = waiting_jobs(a, 1, "haiku", turn=tid)[0]
    assert not a.claim_gather(tid)                        # a job still waits
    a.set_job(jid, status="done")
    wins = []
    ts = [threading.Thread(target=lambda s=s: wins.append(s.claim_gather(tid))) for s in (a, b) * 4]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert wins.count(True) == 1
    a.close(); b.close()


def test_turn_is_planned_by_one_instance(target):
    a, b = Store(target), Store(target)
    tid = a.new_turn(a.new_conversation(Ident()), "q")
    wins = []
    ts = [threading.Thread(target=lambda s=s, n=n: wins.append(s.claim_turn(n, tid))) for n, s in enumerate((a, b) * 4)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert [w for w in wins if w] == [tid]
    assert b.claim_turn("other") is None                  # nothing left to plan
    a.close(); b.close()


def test_scheduler_lease_has_one_holder(target):
    a, b = Store(target), Store(target)
    assert a.lease("scheduler", "A", ttl=0.5)
    assert not b.lease("scheduler", "B", ttl=0.5)
    assert a.lease("scheduler", "A", ttl=0.5)             # renewal
    time.sleep(0.6)
    assert b.lease("scheduler", "B", ttl=5)               # A stopped renewing: B takes over
    assert not a.lease("scheduler", "A", ttl=5)
    a.close(); b.close()


def test_jobs_of_a_stopped_instance_are_failed(target):
    s = Store(target)
    cid = s.new_conversation(Ident())
    tid = s.new_turn(cid, "q"); s.set_turn(tid, status="running")
    dead, alive = waiting_jobs(s, 2, "haiku", turn=tid)
    s.set_job(dead, status="running", worker="gone")
    s.set_job(alive, status="running", worker="here")
    s.lease("instance:here", "here", ttl=30)
    stuck = s.new_turn(cid, "q2"); s.claim_turn("gone", stuck)
    assert s.reap() == [tid]
    assert s.job(dead)["status"] == "failed" and s.job(alive)["status"] == "running"
    assert s.turn(stuck)["status"] == "failed"
    s.close()


def test_gateway_applied_is_shared(target):
    a, b = Store(target), Store(target)
    assert a.begin_apply("d7", 7) == "new"
    assert b.begin_apply("d7", 7) == "running"            # a second try while the first is still at it
    b.end_apply("d7", False)                              # apply failed: may be tried again
    assert b.begin_apply("d7", 7) == "new"
    b.end_apply("d7", True)
    assert a.begin_apply("d7", 7) == "done"               # a replay against the other gateway instance
    assert a.begin_apply("other-draft-with-number-7", 7) == "new"   # the number alone says nothing
    a.close(); b.close()


def test_schedule_upsert(target):
    s = Store(target)
    s.set_schedule(1, paused=1, paused_by="robin")
    s.set_schedule(1, last_run=5.0, last_job=3)
    s.set_schedule(1, paused=0, paused_by=None)
    st = s.schedule_state()[1]
    assert (st["paused"], st["paused_by"], st["last_run"], st["last_job"]) == (0, None, 5.0, 3)
    s.close()


# ------------------------------------------------------------------------------ two KORA instances end to end
@pytest.fixture()
def two(tmp_path, monkeypatch, target):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    for k, v in {"KORA_HOME": str(home), "KORA_ENGINE": "offline", "KORA_OFFLINE_DELAY": "0.05",
                 "KORA_DB_URL": target}.items():
        monkeypatch.setenv(k, v)
    from kora import config, gateway
    from kora.runtime import Kora
    gateway.REGISTRY.clear()
    ks = [Kora(config.load(home)) for _ in range(2)]
    for k in ks:
        k.start()
    yield ks
    for k in ks:
        k.stop()


def test_two_instances_share_the_work(two):
    from kora.access import Identity
    a, b = two
    robin = Identity(user="robin", roles=["finance-basic", "manager"], scope={})
    turns = [(a if i % 2 else b).ask(robin, "Show me the stock and the sales figures")["turn"] for i in range(10)]
    deadline = time.time() + 60
    while time.time() < deadline and any(a.store.turn(t)["status"] not in ("answered", "failed") for t in turns):
        time.sleep(0.1)
    assert [a.store.turn(t)["status"] for t in turns] == ["answered"] * 10
    jobs = a.store.q("SELECT id, worker, status FROM jobs WHERE turn IS NOT NULL")
    assert jobs and all(j["status"] in ("done", "empty") for j in jobs)
    assert {j["worker"] for j in jobs} <= {a.instance, b.instance}
    done = a.store.q("SELECT job, count(*) n FROM audit WHERE kind='job.done' GROUP BY job")
    assert all(r["n"] == 1 for r in done)                 # no job ran twice
    answers = a.store.q("SELECT conversation, count(*) n FROM messages WHERE role='kora' GROUP BY conversation")
    assert all(r["n"] == 1 for r in answers)              # each turn gathered once
    planners = {a.store.turn(t)["planner"] for t in turns}
    assert planners <= {a.instance, b.instance}


def test_planners_are_bounded(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    shutil.copytree(ROOT / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    for k, v in {"KORA_HOME": str(home), "KORA_ENGINE": "offline", "KORA_OFFLINE_DELAY": "0", "KORA_MAX_PLANNERS": "2"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("KORA_DB_URL", raising=False)
    from kora import config, gateway
    from kora.access import Identity
    from kora.runtime import Kora
    gateway.REGISTRY.clear()
    k = Kora(config.load(home))
    now, peak, lock, release = [0], [0], threading.Lock(), threading.Event()

    def slow_plan(tid):
        with lock:
            now[0] += 1; peak[0] = max(peak[0], now[0])
        release.wait(5)
        with lock:
            now[0] -= 1
        k.store.set_turn(tid, status="answered", answer="ok", finished=time.time())

    k._plan = slow_plan
    k.start()
    try:
        robin = Identity(user="robin", roles=["management"], scope={})
        turns = [k.ask(robin, f"q{i}")["turn"] for i in range(6)]
        # a turn another instance accepted but did not get to: this instance's planners take it
        foreign = k.store.new_turn(k.store.new_conversation(robin), "from elsewhere")
        time.sleep(0.5)
        assert peak[0] == 2                              # never more than max_planners at once
        assert k.store.one("SELECT count(*) n FROM turns WHERE status='planning'")["n"] == 7
        release.set()
        deadline = time.time() + 10
        while time.time() < deadline and k.store.one("SELECT count(*) n FROM turns WHERE status='planning'")["n"]:
            time.sleep(0.05)
        assert all(k.store.turn(t)["status"] == "answered" for t in turns + [foreign])
        assert peak[0] == 2
    finally:
        release.set()
        k.stop()


# ------------------------------------------------------------------------------ migration
OLD_SCHEMA = """
CREATE TABLE conversations(id INTEGER PRIMARY KEY, user TEXT, roles TEXT, scope TEXT, created REAL);
CREATE TABLE messages(id INTEGER PRIMARY KEY, conversation INTEGER, role TEXT, text TEXT, created REAL);
CREATE TABLE turns(id INTEGER PRIMARY KEY, conversation INTEGER, question TEXT, status TEXT,
    answer TEXT, tokens INTEGER DEFAULT 0, created REAL, finished REAL);
CREATE TABLE jobs(id INTEGER PRIMARY KEY, conversation INTEGER, turn INTEGER, skill TEXT, task TEXT,
    source TEXT, user TEXT, roles TEXT, scope TEXT, status TEXT, model TEXT, profile TEXT, result TEXT, error TEXT,
    tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0, created REAL, started REAL, finished REAL);
CREATE TABLE approvals(id INTEGER PRIMARY KEY, job INTEGER, user TEXT, gateway TEXT, command TEXT,
    summary TEXT, payload TEXT, status TEXT, decided_by TEXT, result TEXT, created REAL, decided REAL);
CREATE TABLE audit(id INTEGER PRIMARY KEY, ts REAL, user TEXT, job INTEGER, skill TEXT, kind TEXT, detail TEXT);
INSERT INTO conversations VALUES(1,'alex','["staff"]','{}',1.0);
INSERT INTO turns(id,conversation,question,status,created) VALUES(1,1,'old question','answered',1.0);
INSERT INTO jobs(id,conversation,turn,skill,status,user,roles,scope,created) VALUES(5,1,1,'stock-keeper','done','alex','[]','{}',1.0);
"""


def old_file(path):
    db = sqlite3.connect(path)
    db.executescript(OLD_SCHEMA)
    db.close()


def test_old_sqlite_file_is_upgraded(tmp_path):
    p = tmp_path / "old.db"
    old_file(p)
    s = Store(p)
    assert s.job(5)["flags"] == [] and s.job(5)["worker"] is None
    assert s.turn(1)["question"] == "old question"
    assert s.claim_next(None, {}, "A") is None
    s.add_approval(job=5, user="alex", gateway="g", command="c", summary="s", payload={}, warning="w")
    assert s.one("SELECT warning FROM approvals")["warning"] == "w"
    s.close()


@pytest.mark.parametrize("dest", TARGETS)
def test_copy_sqlite_into_another_store(tmp_path, dest):
    src_path = tmp_path / "old.db"
    old_file(src_path)
    src = Store(src_path)
    dst = Store(tmp_path / "new.db" if dest == "sqlite" else PG)
    counts = store_mod.copy(src, dst)
    assert counts["jobs"] == 1 and counts["turns"] == 1
    assert dst.job(5)["skill"] == "stock-keeper"
    assert waiting_jobs(dst, 1, "haiku")[0] == 6          # ids continue after the copied ones
    with pytest.raises(RuntimeError):
        store_mod.copy(src, dst)                          # the target must be empty
    src.close(); dst.close()


# ------------------------------------------------------------------------------ dialects
def test_postgres_dialect():
    d = PostgresDialect()
    assert d.sql("SELECT id FROM conversations WHERE user=? AND role='user'") == \
        "SELECT id FROM conversations WHERE \"user\"=%s AND role='user'"
    assert d.sql("SELECT a.user FROM approvals a WHERE kind LIKE 'x%' AND id=?") == \
        "SELECT a.\"user\" FROM approvals a WHERE kind LIKE 'x%%' AND id=%s"
    assert d.sql("UPDATE jobs SET decided_by=? WHERE id=?") == "UPDATE jobs SET decided_by=%s WHERE id=%s"
    assert d.returning_id("INSERT INTO jobs(x) VALUES(%s)") == "INSERT INTO jobs(x) VALUES(%s) RETURNING id"
    assert '"user" TEXT' in d.ddl("audit", store_mod.TABLES["audit"])


def test_hana_dialect():
    d = HanaDialect()
    assert d.sql("SELECT substr(coalesce(result,''),1,240) AS text, user FROM jobs WHERE user=? AND x='user'") == \
        "SELECT SUBSTRING(coalesce(result,''),1,240) AS text, \"USER\" FROM jobs WHERE \"USER\"=? AND x='user'"
    ddl = d.ddl("jobs", store_mod.TABLES["jobs"])
    assert ddl.startswith("CREATE COLUMN TABLE jobs(id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY")
    assert '"USER" NVARCHAR(256)' in ddl and "task NCLOB" in ddl and "status NVARCHAR(256)" in ddl
    assert d.add_column("jobs", "worker", "short") == "ALTER TABLE jobs ADD (worker NVARCHAR(256))"


class FakeLob:
    def __init__(self, s): self.s = s
    def read(self): return self.s


class FakeHana:
    """Enough of hdbcli to check what the store sends and how it reads rows."""
    class IntegrityError(Exception):
        pass

    def __init__(self):
        self.sql, self.tables, self.autocommit = [], set(), []

    def __call__(self, **params):
        self.params = params
        return self

    def setautocommit(self, on): self.autocommit.append(on)
    def commit(self): self.sql.append("COMMIT")
    def rollback(self): self.sql.append("ROLLBACK")
    def close(self): pass

    def cursor(self):
        fake = self

        class Cur:
            description, rowcount, rows = None, 1, []

            def execute(self, sql, args=()):
                fake.sql.append((sql, tuple(args)))
                if "TABLE_COLUMNS" in sql:
                    self.description, self.rows = [("COLUMN_NAME",)], []
                elif "FROM INDEXES" in sql or "CURRENT_IDENTITY_VALUE" in sql:
                    self.description, self.rows = [("X",)], [(41,)]
                elif sql.startswith("SELECT * FROM jobs"):
                    self.description = [("ID",), ("USER",), ("TASK",), ("ROLES",), ("SCOPE",), ("FLAGS",)]
                    self.rows = [(41, "alex", FakeLob("long task"), "[]", "{}", None)]
                elif sql.startswith("SELECT"):
                    self.description, self.rows = [("NAME",)], []

            def fetchall(self): return self.rows
            def fetchone(self): return self.rows[0]
        return Cur()


@pytest.mark.keep_content
def test_hana_backend_with_fake_driver():
    fake = FakeHana()
    s = Store("hana://ignored", backend=HanaBackend({"address": "h"}, connect=fake))
    creates = [q for q, _ in [x for x in fake.sql if isinstance(x, tuple)] if q.startswith("CREATE COLUMN TABLE")]
    assert len(creates) == len(store_mod.TABLES)
    assert not any(q.startswith("CREATE INDEX") for q, _ in [x for x in fake.sql if isinstance(x, tuple)])  # exist
    assert ("INSERT INTO kora_locks(name) VALUES(?)", ("claim",)) in fake.sql
    jid = s.add_job(conversation=None, turn=None, skill="k", task="t", source="prompt", ident=Ident(), model="m", profile="p")
    assert jid == 41                                       # read with CURRENT_IDENTITY_VALUE()
    j = s.job(41)
    assert j["user"] == "alex" and j["task"] == "long task"   # lower-case keys, LOB read
    ins = [q for q, _ in [x for x in fake.sql if isinstance(x, tuple)] if q.startswith("INSERT INTO jobs")][0]
    assert '"USER"' in ins and "RETURNING" not in ins
    fake.sql.clear()
    s.claim_next(None, {}, "A")
    flat = [x if isinstance(x, str) else x[0] for x in fake.sql]
    assert flat[0] == "SELECT name FROM kora_locks WHERE name=? FOR UPDATE" and flat[-1] == "COMMIT"


def test_hana_url_and_vcap(monkeypatch):
    p = store_mod.hana_params("hana://KORA_RT:p%40ss@abc.hana.prod-eu10.hanacloud.ondemand.com:443/?schema=KORA")
    assert p == {"address": "abc.hana.prod-eu10.hanacloud.ondemand.com", "port": 443, "user": "KORA_RT",
                 "password": "p@ss", "encrypt": True, "sslValidateCertificate": True, "currentSchema": "KORA"}
    monkeypatch.setenv("VCAP_SERVICES", json.dumps({
        "hana": [{"tags": ["hana"], "credentials": {"host": "h", "port": "443", "user": "u", "password": "x", "schema": "S"}}],
        "postgresql-db": [{"tags": ["postgresql"], "credentials": {"username": "u", "password": "x", "hostname": "pg",
                                                                  "port": 5432, "dbname": "d"}}]}))
    assert store_mod._vcap("hana")["currentSchema"] == "S"
    assert store_mod._vcap("postgresql") == "postgresql://u:x@pg:5432/d?sslmode=require"
    assert store_mod.describe("postgresql://u:secret@pg:5432/d") == "postgresql://pg:5432/d"
