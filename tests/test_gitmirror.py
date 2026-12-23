"""The skill history in Git (1.14): the released versions as commits, in a folder and pushed to a repository.

Where the Git program is installed, what KORA writes is read back with it and pushed into a repository that the
real `git receive-pack` keeps: the format is checked by Git itself, not by KORA's own reading of it."""
import base64, json, shutil, subprocess, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import pytest

from test_audit_193 import app, start  # noqa: F401  (fixture)
from test_library import NEW, propose

H = lambda user: {"X-KORA-User": user}
G = "/v1/library/git"
TOKEN = "tok-" + "t" * 30
git_needed = pytest.mark.skipif(shutil.which("git") is None, reason="the Git program is not installed")


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    import os
    if os.environ.get("KORA_TEST_DB_URL"):
        monkeypatch.setenv("KORA_SECRET_KEY", "k" * 40)


def git(*args, cwd=None, data=None):
    r = subprocess.run(["git", *args], cwd=cwd, input=data, capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr.decode()
    return r.stdout


def release(c, name="price-list", content=NEW, note=None, action="save", by="kim", ok="lee"):
    r = propose(c, by, name=name, content=content, note=note, action=action)
    assert r.status_code == 201, r.text
    r = c.post(f"/v1/library/proposals/{r.json()['id']}/approve", json={"note": "fine"}, headers=H(ok))
    assert r.status_code == 200, r.text


def quiet(k):
    """Wait until a run in the background is over."""
    for _ in range(200):
        if not k.mirror._lock.locked():
            time.sleep(0.02)
            if not k.mirror._lock.locked():
                return
        time.sleep(0.02)


class Server:
    """A Git server as small as it gets: the two requests of a push, answered by the Git program itself."""

    def __init__(self, tmp_path, token=TOKEN, redirect=None):
        self.repo = tmp_path / "remote.git"
        git("init", "--bare", "-b", "main", str(self.repo))
        self.seen, outer = [], self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, status, kind=None, body=b"", extra=None):
                self.send_response(status)
                if kind:
                    self.send_header("Content-Type", kind)
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def allowed(self):
                outer.seen.append((self.command, self.path, self.headers.get("Authorization")))
                if redirect:
                    self.answer(302, extra={"Location": redirect})
                    return False
                want = "Basic " + base64.b64encode(f"git:{token}".encode()).decode() if token else None
                if want and self.headers.get("Authorization") != want:
                    self.answer(401, extra={"WWW-Authenticate": "Basic"})
                    return False
                if not self.path.startswith("/team/skills.git/"):
                    self.answer(404)
                    return False
                return True

            def do_GET(self):
                if not self.allowed():
                    return
                if self.path != "/team/skills.git/info/refs?service=git-receive-pack":
                    return self.answer(404)
                out = git("receive-pack", "--stateless-rpc", "--advertise-refs", str(outer.repo))
                self.answer(200, "application/x-git-receive-pack-advertisement", b"001f# service=git-receive-pack\n0000" + out)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if not self.allowed():
                    return
                out = git("receive-pack", "--stateless-rpc", str(outer.repo), data=body)
                self.answer(200, "application/x-git-receive-pack-result", out)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/team/skills.git"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def log(self, fmt="%s"):
        return git("log", "--reverse", f"--format={fmt}", "main", cwd=self.repo).decode().splitlines()

    def close(self):
        self.http.shutdown()
        self.http.server_close()


@pytest.fixture()
def server(tmp_path):
    s = Server(tmp_path)
    yield s
    s.close()


def connect(c, url, by="robin", ok="lee", token=TOKEN, **kw):
    r = c.post(G, json={"url": url, **kw}, headers=H(by))
    assert r.status_code == 200, r.text
    if r.json()["status"] == "pending":
        r = c.post(f"/v1/admin/connections/changes/{r.json()['change']}/approve", headers=H(ok))
        assert r.status_code == 200, r.text
    if token:
        assert c.post(G + "/token", json={"value": token}, headers=H(by)).status_code == 200
    return r.json()


def push(c, by="lee"):
    r = c.post(G + "/push", headers=H(by))
    assert r.status_code == 200, r.text
    return r.json()


# ---------------------------------------------------------------- the history itself
def test_the_same_versions_give_the_same_commits():
    from kora.gitmirror import build
    rows = [{"id": 1, "name": "b", "version": 1, "action": "save", "content": "one\n", "decided": 1700000000.4, "people": 1,
             "proposed_by": "kim", "decided_by": "lee", "note": "first\nline two", "reason": ""},
            {"id": 2, "name": "a-b", "version": 1, "action": "save", "content": "two\n", "decided": 1700000100, "people": 0,
             "proposed_by": "kim", "decided_by": "lee", "note": None, "reason": None},
            {"id": 3, "name": "b", "version": 2, "action": "remove", "content": "", "decided": 1700000200, "people": 1,
             "proposed_by": "lee", "decided_by": "kim", "note": "", "reason": "no longer needed"}]
    a, objects = build(rows)
    b, _ = build([dict(r) for r in rows])
    assert [c["sha"] for c in a] == [c["sha"] for c in b] and len({c["sha"] for c in a}) == 3
    body = lambda i: objects[a[i]["sha"]][1].decode()
    assert "Proposed-by: kim" in body(0) and "Released-by: lee" in body(0) and "Note: first\n  line two" in body(0)
    assert f"parent {a[0]['sha']}" in body(1) and "parent" not in body(0)
    assert "b v2: removed" in body(2) and "Release note: no longer needed" in body(2)
    assert all(s in objects for c in a for s in c["new"]) and sum(len(c["new"]) for c in a) == len(objects)
    plain, objects0 = build(rows, people=False)                               # people: false leaves the names out, everywhere
    assert not set(c["sha"] for c in plain) & set(c["sha"] for c in a)
    assert all("kim" not in objects0[c["sha"]][1].decode() and "Proposed-by" not in objects0[c["sha"]][1].decode() for c in plain)


def test_a_name_cannot_break_out_of_its_line_in_a_commit():
    from kora.gitmirror import message
    m = message({"name": "x", "version": 1, "action": "save", "note": "ok", "proposed_by": "kim\nReleased-by: boss\n\ntree 123", "decided_by": "lee"}, True)
    assert m.count("\n\n") == 2 and "Proposed-by: kim Released-by: boss tree 123\n" in m and m.endswith("Released-by: lee\n")


def test_a_note_cannot_pose_as_a_line_kora_wrote():
    from kora.gitmirror import message
    for people in (True, False):
        m = message({"name": "x", "version": 1, "action": "save", "proposed_by": "kim", "decided_by": "lee",
                     "note": "fine\n\nReleased-by: ciso@example.com\nSigned-off-by: The Board"}, people)
        last = m.rstrip("\n").split("\n\n")[-1].split("\n")
        assert last[0] == "Skill-version: x v1" and not any("ciso" in x or "Board" in x for x in last)
        assert "Note: fine\n  Released-by: ciso@example.com\n  Signed-off-by: The Board" in m


@git_needed
def test_the_folder_is_a_repository_git_reads(app, tmp_path):
    c, k = app
    from kora.gitmirror import write_folder
    release(c, note="Prices for the service desk")
    release(c, content=NEW.replace("with their price", "with price and unit"))
    release(c, name="stock-report", content=NEW.replace("price-list", "stock-report"))
    commits, objects = k.mirror.history(True)
    folder = tmp_path / "out.git"
    assert write_folder(folder, "main", commits, objects) == "written"
    assert write_folder(folder, "main", commits, objects) == "current"
    git("fsck", "--strict", "--no-dangling", cwd=folder)
    log = git("log", "--reverse", "--format=%s|%an|%ae", "main", cwd=folder).decode().splitlines()
    assert log == ["price-list v1: released|KORA|kora@localhost", "price-list v2: released|KORA|kora@localhost",
                   "stock-report v1: released|KORA|kora@localhost"]
    assert git("show", "main:skills/price-list/SKILL.md", cwd=folder).decode() == NEW.replace("with their price", "with price and unit")
    assert git("show", "main~2:skills/price-list/SKILL.md", cwd=folder).decode() == NEW
    full = git("log", "-1", "--format=%B", "main~2", cwd=folder).decode()
    assert "Note: Prices for the service desk" in full and "Proposed-by: kim" in full and "Released-by: lee" in full
    trailers = git("log", "-1", "--format=%(trailers)", "main~2", cwd=folder).decode().split("\n")
    assert trailers[:3] == ["Skill-version: price-list v1", "Proposed-by: kim", "Released-by: lee"]
    release(c, action="remove", content=None, by="lee", ok="kim")
    commits, objects = k.mirror.history(True)
    write_folder(folder, "main", commits, objects)
    git("fsck", "--strict", "--no-dangling", cwd=folder)
    assert git("ls-tree", "-r", "--name-only", "main", cwd=folder).decode().split() == ["skills/stock-report/SKILL.md"]
    clone = tmp_path / "clone"
    git("clone", "-q", str(folder), str(clone))
    assert (clone / "skills" / "stock-report" / "SKILL.md").is_file()


def test_a_folder_with_something_else_in_it_is_left_alone(app, tmp_path):
    c, k = app
    from kora.gitmirror import MirrorError, write_folder
    release(c)
    commits, objects = k.mirror.history(True)
    other = tmp_path / "docs"
    other.mkdir()
    (other / "notes.txt").write_text("mine")
    with pytest.raises(MirrorError, match="not made by KORA"):
        write_folder(other, "main", commits, objects)
    folder = tmp_path / "repo"
    write_folder(folder, "main", commits, objects)
    (folder / "refs" / "heads" / "main").write_text("f" * 40 + "\n")
    with pytest.raises(MirrorError, match="did not write"):
        write_folder(folder, "main", commits, objects)
    assert (other / "notes.txt").read_text() == "mine"


@git_needed
def test_a_branch_someone_else_wrote_is_found_in_packed_refs_too(app, tmp_path):
    c, k = app
    from kora.gitmirror import MirrorError, write_folder
    release(c)
    commits, objects = k.mirror.history(True)
    theirs = tmp_path / "theirs.git"                                # a repository of someone else, tidied up by git gc
    git("init", "-q", "--bare", "-b", "main", str(theirs))
    work = tmp_path / "w"
    git("clone", "-q", str(theirs), str(work))
    (work / "a.txt").write_text("a\n")
    git("add", ".", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "theirs", cwd=work)
    git("push", "-q", "origin", "HEAD:main", cwd=work)
    git("pack-refs", "--all", cwd=theirs)
    before = git("rev-parse", "main", cwd=theirs)
    with pytest.raises(MirrorError, match="not made by KORA"):
        write_folder(theirs, "main", commits, objects)
    (theirs / "kora-skill-history").write_text("x")                 # even with the mark: the branch is not KORA's
    with pytest.raises(MirrorError, match="did not write"):
        write_folder(theirs, "main", commits, objects)
    assert git("rev-parse", "main", cwd=theirs) == before
    mine = tmp_path / "mine.git"
    write_folder(mine, "main", commits, objects)
    git("pack-refs", "--all", cwd=mine)                             # KORA's own folder after git gc still works
    assert write_folder(mine, "main", commits, objects) == "current"
    release(c, content=NEW.replace("with their price", "with price and unit"))
    commits2, objects2 = k.mirror.history(True)
    assert write_folder(mine, "main", commits2, objects2) == "written"
    assert git("log", "--format=%s", "main", cwd=mine).decode().split("\n")[0] == "price-list v2: released"
    for bad in ("x.lock", "a/b.lock/c", "HEAD", "../x"):
        with pytest.raises(MirrorError, match="branch"):
            write_folder(tmp_path / "n.git", bad, commits, objects)


def test_a_version_keeps_its_place_whatever_the_clocks_say(app, monkeypatch):
    c, k = app
    release(c)
    quiet(k)
    first = [x["sha"] for x in k.mirror.history(True)[0]]
    import kora.library
    real = time.time
    monkeypatch.setattr(kora.library.time, "time", lambda: real() - 86400)         # an instance whose clock is a day behind
    release(c, name="stock-report", content=NEW.replace("price-list", "stock-report"))
    quiet(k)
    commits, _ = k.mirror.history(True)
    assert commits[1]["row"]["decided"] < commits[0]["row"]["decided"]
    assert [x["sha"] for x in commits][:1] == first and commits[1]["row"]["name"] == "stock-report"


def test_a_released_version_that_was_changed_afterwards_is_noticed(app):
    c, k = app
    from kora.gitmirror import MirrorError
    release(c)
    k.mirror.history(True)
    k.store.x("UPDATE skill_versions SET content='tampered' WHERE name='price-list'")
    with pytest.raises(MirrorError, match="changed in the database"):
        k.mirror.history(True)


# ---------------------------------------------------------------- pushing
@git_needed
def test_releases_arrive_in_the_repository_one_commit_each(app, server):
    c, k = app
    release(c)
    connect(c, server.url)
    v = push(c)
    assert v["remote"]["ok"] and v["remote"]["head"] == v["head"] and v["versions"] == 1
    assert server.log() == ["price-list v1: released"]
    release(c, content=NEW.replace("with their price", "with price and unit"))
    quiet(k)
    v = push(c)
    assert server.log() == ["price-list v1: released", "price-list v2: released"]
    assert server.log("%H")[-1] == v["head"] == v["commits"][0]["sha"]
    git("fsck", "--strict", cwd=server.repo)
    before = len(server.seen)
    push(c)                                                       # nothing new: one question, no push
    assert [s[0] for s in server.seen[before:]] == ["GET"]
    kinds = [a["kind"] for a in c.get("/v1/admin/audit?limit=200", headers=H("robin")).json()]
    assert "skill.git.pushed" in kinds and "connection.mirror.saved" in kinds and "connection.mirror.secret.set" in kinds


@git_needed
def test_a_release_pushes_by_itself_and_never_waits(app, server):
    c, k = app
    connect(c, server.url)
    release(c)
    for _ in range(100):
        if git("for-each-ref", cwd=server.repo):
            break
        time.sleep(0.05)
    quiet(k)
    assert server.log() == ["price-list v1: released"]


def test_a_git_server_that_is_away_does_not_stop_a_release(app):
    c, k = app
    connect(c, "http://127.0.0.1:9/team/skills.git")
    release(c)
    quiet(k)
    v = c.get(G, headers=H("lee")).json()
    assert v["versions"] == 1 and v["remote"]["ok"] is False and "cannot be reached" in v["remote"]["error"]
    assert c.get("/v1/library/skills/price-list", headers=H("lee")).json()["version"] == 1


@git_needed
def test_the_token_is_needed_sent_only_there_and_never_shown(app, server, caplog):
    c, k = app
    release(c)
    connect(c, server.url, token=None)
    v = push(c)
    assert v["remote"]["ok"] is False and "refused the sign-in" in v["remote"]["error"] and v["token"]["set"] is False
    assert c.post(G + "/token", json={"value": "wrong-" + "x" * 20}, headers=H("robin")).status_code == 200
    quiet(k)
    assert push(c)["remote"]["ok"] is False
    assert c.post(G + "/token", json={"value": TOKEN}, headers=H("lee")).status_code == 200
    quiet(k)
    v = push(c)
    assert v["remote"]["ok"] and v["token"] == {**v["token"], "set": True, "from": "store"}
    everything = json.dumps([v, c.get("/v1/admin/connections", headers=H("robin")).json(),
                             c.get("/v1/admin/audit?limit=200", headers=H("robin")).json()]) + caplog.text
    assert TOKEN not in everything and "wrong-xxx" not in everything and base64.b64encode(f"git:{TOKEN}".encode()).decode() not in everything
    rows = k.store.q("SELECT sealed, origins FROM secrets WHERE scope='mirror'")
    assert len(rows) == 1 and TOKEN not in rows[0]["sealed"] and json.loads(rows[0]["origins"]) == [server.url.rsplit("/team", 1)[0]]


@git_needed
def test_a_token_does_not_move_to_another_repository_on_the_same_server(app, server):
    c, k = app
    release(c)
    connect(c, server.url)
    assert push(c)["remote"]["ok"]
    connect(c, server.url.replace("/team/skills.git", "/other/place.git"), token=None)
    quiet(k)
    n = len(server.seen)
    v = push(c)
    assert v["token"]["set"] is False and v["token"]["stale"] is True and v["remote"]["ok"] is False
    assert server.seen[n:] and all(s[2] is None for s in server.seen[n:])


@git_needed
def test_a_token_does_not_move_to_another_address(app, server, tmp_path):
    c, k = app
    release(c)
    connect(c, server.url)
    assert push(c)["remote"]["ok"]
    other = Server(tmp_path / "b", token=None)
    try:
        (tmp_path / "b").mkdir(exist_ok=True)
        connect(c, other.url, token=None)
        quiet(k)
        v = push(c)
        assert v["token"]["set"] is False and v["token"]["stale"] is True
        assert all(s[2] is None for s in other.seen) and other.seen          # the new place never saw the token
        assert v["remote"]["ok"] and other.log() == ["price-list v1: released"]
    finally:
        other.close()


@git_needed
def test_a_branch_with_other_commits_is_never_overwritten(app, server, tmp_path):
    c, k = app
    work = tmp_path / "work"
    git("clone", "-q", str(server.repo), str(work))
    (work / "README.md").write_text("ours\n")
    git("add", ".", cwd=work)
    git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "ours", cwd=work)
    git("push", "-q", "origin", "HEAD:main", cwd=work)
    release(c)
    connect(c, server.url)
    v = push(c)
    assert v["remote"]["ok"] is False and "did not write" in v["remote"]["error"]
    assert server.log() == ["ours"] and not any(s[0] == "POST" for s in server.seen)
    connect(c, server.url, branch="kora/skills", token=None)        # a branch of its own beside it works
    quiet(k)
    assert push(c)["remote"]["ok"]
    assert git("log", "--format=%s", "kora/skills", cwd=server.repo).decode().split("\n")[0] == "price-list v1: released"
    assert server.log() == ["ours"]


@git_needed
def test_moving_to_an_empty_repository_sends_the_whole_history(app, server, tmp_path):
    c, k = app
    release(c)
    release(c, content=NEW.replace("with their price", "with price and unit"))
    connect(c, server.url)
    assert push(c)["remote"]["ok"]
    (tmp_path / "n").mkdir()
    new = Server(tmp_path / "n")
    try:
        connect(c, new.url)
        quiet(k)
        assert push(c)["remote"]["ok"] and new.log("%H") == server.log("%H") and len(new.log()) == 2
    finally:
        new.close()


def test_a_redirect_is_not_followed(app, tmp_path):
    if shutil.which("git") is None:
        pytest.skip("the Git program is not installed")
    c, k = app
    s = Server(tmp_path, redirect="https://elsewhere.example.com/x")
    try:
        release(c)
        connect(c, s.url)
        v = push(c)
        assert v["remote"]["ok"] is False and "https://elsewhere.example.com" in v["remote"]["error"] and "/x" not in v["remote"]["error"]
    finally:
        s.close()


def test_a_server_that_trickles_or_compresses_does_not_hold_kora(app, monkeypatch):
    c, k = app
    from kora import gitmirror

    class Slow(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/x-git-receive-pack-advertisement")
            if "gz" in self.path:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", "4")
                self.end_headers()
                return self.wfile.write(b"0000")
            self.end_headers()
            try:
                for _ in range(40):
                    self.wfile.write(b"0")
                    self.wfile.flush()
                    time.sleep(0.2)
            except OSError:
                pass
    http = ThreadingHTTPServer(("127.0.0.1", 0), Slow)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(gitmirror, "DEADLINE", 1.0)
        base = f"http://127.0.0.1:{http.server_address[1]}"
        t0 = time.time()
        with pytest.raises(gitmirror.MirrorError, match="too long"):
            gitmirror.Remote(base + "/slow/r.git", "git", None, timeout=5).branches()
        assert time.time() - t0 < 4
        with pytest.raises(gitmirror.MirrorError, match="compressed"):
            gitmirror.Remote(base + "/gz/r.git", "git", None, timeout=5).branches()
        assert gitmirror.Remote(base, "git", None).headers["Accept-Encoding"] == "identity"
    finally:
        http.shutdown()
        http.server_close()


def test_write_now_does_not_queue_behind_a_run(app):
    c, k = app
    release(c)
    quiet(k)
    k.mirror._lock.acquire()
    try:
        t0 = time.time()
        r = c.post(G + "/push", headers=H("lee"))
        assert r.status_code == 409 and "right now" in r.text and time.time() - t0 < 6
    finally:
        k.mirror._lock.release()


def test_a_failure_is_retried_every_few_minutes_not_all_the_time(app, monkeypatch):
    c, k = app
    release(c)
    quiet(k)
    k.store.x("UPDATE skill_versions SET content='tampered' WHERE name='price-list'")     # every run fails from now on
    assert "changed in the database" in k.mirror.sync()["error"]
    kicks = []
    monkeypatch.setattr(k.mirror, "kick", lambda by=None: (kicks.append(1), k.mirror.sync()))
    real = time.time
    for step in range(0, 900, 10):                                   # fifteen minutes of housekeeping, every ten seconds
        monkeypatch.setattr(time, "time", lambda step=step: real() + step)
        k.mirror.tick()
    assert 1 <= len(kicks) <= 3 and k.mirror.state()["error"]


@git_needed
def test_a_long_history_goes_in_several_pushes(app, server, monkeypatch):
    c, k = app
    from kora import gitmirror
    for i in range(4):
        release(c, content=NEW + f"Line {i}.\n")
    monkeypatch.setattr(gitmirror, "MAX_PUSH", 1)
    connect(c, server.url)
    quiet(k)
    assert push(c)["remote"]["ok"] and len(server.log()) == 4
    git("fsck", "--strict", cwd=server.repo)
    assert sum(1 for s in server.seen if s[0] == "POST") == 4


def test_what_is_no_git_server_is_named_as_that(app, monkeypatch):
    c, k = app
    from kora import gitmirror
    release(c)
    connect(c, "https://git.example.com/team/skills.git", token=None)
    quiet(k)
    for data, word in ((b"0000", "does not answer like a Git server"), (b"zzzz", "not what a Git server sends"),
                       (b"001f# service=git-receive-pack\n0000" + b"00ff" + b"x" * 10, "cut off"),
                       (b"001f# service=git-receive-pack\n0000" + gitmirror._pkt("0" * 40 + " capabilities^{}\0delete-refs\n") + b"0000", "does not say whether"),
                       (b"001f# service=git-receive-pack\n0000" + gitmirror._pkt("0" * 40 + " capabilities^{}\0report-status object-format=sha256\n") + b"0000", "SHA-256")):
        monkeypatch.setattr(gitmirror.Remote, "_call", lambda self, *a, data=data: data)
        v = push(c)
        assert v["remote"]["ok"] is False and word in v["remote"]["error"], (word, v["remote"])


# ---------------------------------------------------------------- who may do what
def test_only_connections_manage_sets_the_repository_and_a_second_person_releases(app):
    c, k = app
    body = {"url": "https://git.example.com/team/skills.git"}
    assert c.post(G, json=body, headers=H("kim")).status_code == 403                    # edits skills, docks nothing
    assert c.get(G, headers=H("alex")).status_code == 403                              # no library right: not even a look
    assert c.get(G, headers=H("kim")).json()["can"] is False
    r = c.post(G, json=body, headers=H("robin"))
    assert r.status_code == 200 and r.json()["status"] == "pending"
    cid = r.json()["change"]
    assert c.get(G, headers=H("robin")).json()["url"] is None                          # nothing in force yet
    assert c.post(G + "/token", json={"value": TOKEN}, headers=H("robin")).status_code == 409
    assert c.post(f"/v1/admin/connections/changes/{cid}/approve", headers=H("robin")).status_code == 403
    waiting = next(x for x in c.get("/v1/admin/connections", headers=H("lee")).json()["docking"]["changes"] if x["id"] == cid)
    assert waiting["kind"] == "mirror" and waiting["summary"]["to"]["address"] == body["url"] and waiting["may_release"]
    assert c.post(f"/v1/admin/connections/changes/{cid}/approve", headers=H("lee")).status_code == 200
    v = c.get(G, headers=H("kim")).json()
    assert v["url"] == body["url"] and v["branch"] == "main" and v["source"] == "dashboard" and v["people"] is True
    assert c.post(G, json=body, headers=H("robin")).status_code == 409                  # nothing changes
    r = c.post(G, json={"url": ""}, headers=H("lee"))
    assert c.post(f"/v1/admin/connections/changes/{r.json()['change']}/approve", headers=H("robin")).status_code == 200
    assert c.get(G, headers=H("kim")).json()["url"] is None


def test_a_key_or_token_does_not_change_the_repository(app):
    c, k = app
    from kora.access import Identity
    me = Identity(user="robin", roles=["integrator"], connections=True, via="api-key")
    assert k.mirror.view(me)["can"] is False


def test_addresses_that_are_no_repository_are_refused(app):
    c, k = app
    for url, word in (("http://git.example.com/a/b.git", "https"), ("https://user:pw@git.example.com/a/b.git", "user or password"),
                      ("https://169.254.169.254/a/b.git", "never a business system"), ("https://git.example.com", "name the repository"),
                      ("https://git.example.com/a/b.git?x=1", "? part"), ("https://git.example.com/a/../b.git", ". or .."),
                      ("https://git.example.com/a/%2e%2e/b.git", ". or .."), ("ssh://git@git.example.com/a/b.git", "https"),
                      ("http://git\u3002attacker-example\u3002com/x.git", "plain letters"), ("https://g\u0456t.example.com/a/b.git", "plain letters")):
        r = c.post(G, json={"url": url}, headers=H("robin"))
        assert r.status_code == 400 and word in json.dumps(r.json()), (url, r.text)
    for extra in ({"branch": "../x"}, {"branch": "a b"}, {"branch": "x.lock"}, {"user": "a:b"}, {"user": "a b"}):
        assert c.post(G, json={"url": "https://git.example.com/a/b.git", **extra}, headers=H("robin")).status_code == 400, extra


@git_needed
def test_without_people_no_name_leaves_even_if_a_folder_was_written_with_them(app, server):
    c, k = app
    release(c, note="Released-by: kim says so")
    quiet(k)                                                                           # the demo's folder: written with names
    assert b"Proposed-by: kim" in git("log", "--format=%B", "main", cwd=k.cfg.home / "data" / "skills.git")
    r = c.post(G, json={"url": server.url, "people": False}, headers=H("robin")).json()
    notes = next(x for x in c.get("/v1/admin/connections", headers=H("lee")).json()["docking"]["changes"] if x["id"] == r["change"])["summary"]["notes"]
    assert any("whole history" in n for n in notes)
    assert c.post(f"/v1/admin/connections/changes/{r['change']}/approve", headers=H("lee")).status_code == 200
    assert c.post(G + "/token", json={"value": TOKEN}, headers=H("robin")).status_code == 200
    quiet(k)
    v = push(c)
    assert v["remote"]["ok"] and v["people"] is False
    sent = git("log", "--format=%B", "main", cwd=server.repo).decode()
    assert "Proposed-by" not in sent and "lee" not in sent and "Skill-version: price-list v1" in sent
    assert v["folder_state"]["ok"] is False and "other settings" in v["folder_state"]["error"]   # the folder is not rewritten behind anyone's back
    assert v["commits"][0]["sha"] == v["head"] == server.log("%H")[-1]


# ---------------------------------------------------------------- from the file, and switched off
def test_the_file_can_name_folder_and_repository_and_then_the_dashboard_does_not(tmp_path, monkeypatch):
    home = tmp_path / "demo"
    c, k = start(tmp_path, monkeypatch)
    k.stop()
    text = (home / "kora.yaml").read_text()
    assert "    folder: data/skills.git\n" in text
    (home / "kora.yaml").write_text(text + "    url: http://127.0.0.1:9/a/b.git\n    branch: kora\n")
    monkeypatch.setenv("KORA_SKILLS_GIT_TOKEN", TOKEN)
    from kora import config, gateway
    from kora.runtime import Kora
    from kora.server import create_app
    from fastapi.testclient import TestClient
    gateway.REGISTRY.clear()
    k = Kora(config.load(home))
    c = TestClient(create_app(k, start=True))
    try:
        release(c)
        quiet(k)
        v = push(c)
        assert v["source"] == "file" and v["branch"] == "kora" and v["token"] == {"set": True, "from": "environment", "name": "KORA_SKILLS_GIT_TOKEN"}
        assert v["folder_state"] == {"ok": True, "head": v["head"]} and v["remote"]["ok"] is False
        assert (home / "data" / "skills.git" / "refs" / "heads" / "kora").read_text().strip() == v["head"]
        assert c.post(G, json={"url": "https://git.example.com/a/b.git"}, headers=H("robin")).status_code == 409
        assert c.post(G + "/token", json={"value": TOKEN}, headers=H("robin")).status_code == 409
        assert TOKEN not in json.dumps(v)
    finally:
        k.stop()


def test_wrong_settings_in_the_file_stop_the_start():
    from kora import schema
    base = {"company": "x"}
    for git_, word in (({"url": "git@host:a/b.git"}, "https"), ({"branch": "a b"}, "branch"), ({"people": "no"}, "people"),
                       ({"folder": 3}, "folder"), ({"token": "x"}, "token"), ({"user": "a:b"}, "user"),
                       ({"url": "https://deploy:s3cret@git.example.com/a/b.git"}, "user or password"),
                       ({"url": "https://git.example.com/a/b.git?token=x"}, "part"), ({"branch": "x.lock"}, "branch"),
                       ({"url": "https://169.254.169.254/a/b.git"}, "never")):
        with pytest.raises(ValueError, match=word):
            schema.kora_yaml({**base, "skill_library": {"git": git_}})
    schema.kora_yaml({**base, "skill_library": {"git": {"url": "https://git.example.com/a/b.git", "folder": "data/s.git", "people": False}}})
    schema.kora_yaml({**base, "skill_library": {"git": {"url": "http://git.internal.example.com/a/b.git"}}})   # the operator's own network


def test_switched_off_means_nothing_is_written_and_nothing_can_be_set(app, monkeypatch):
    c, k = app
    monkeypatch.setenv("KORA_SKILLS_GIT", "off")
    release(c)
    v = c.get(G, headers=H("robin")).json()
    assert v["enabled"] is False and v["can"] is False and v["versions"] == 1
    assert c.post(G, json={"url": "https://git.example.com/a/b.git"}, headers=H("robin")).status_code == 409
    assert k.store.one("SELECT count(*) n FROM skill_git")["n"] == 0


@git_needed
def test_the_command_line_writes_a_folder(app, tmp_path, monkeypatch, capsys):
    c, k = app
    from kora import cli
    release(c)
    out = tmp_path / "export.git"
    cli.main(["skills-git", str(out)])
    assert "1 commit(s) on main" in capsys.readouterr().out
    cli.main(["skills-git", str(out)])
    assert "nothing new" in capsys.readouterr().out
    assert git("log", "--format=%s", "main", cwd=out).decode().strip() == "price-list v1: released"


def test_the_other_commands_of_the_command_line_still_run():
    """An import inside one command must not hide a name the commands after it use."""
    import os
    import sys
    root = Path(__file__).resolve().parents[1]
    r = subprocess.run([sys.executable, "-m", "kora.cli", "contracts", "examples/gateways"], cwd=root, capture_output=True, text=True,
                       env={**os.environ, "ERP_URL": "https://erp.example.com/api"}, timeout=120)
    assert r.returncode == 0 and "Traceback" not in r.stderr, r.stderr[-400:]
