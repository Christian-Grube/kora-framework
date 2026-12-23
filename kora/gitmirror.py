"""Skill history in Git (1.14): every released version of a library skill as one commit.

The skill library keeps its versions in the database, and that stays the place where a skill is proposed and
released. This module writes the same history as a Git repository, so it can be read, compared and kept with the
tools a company already has. Every building block is either the company's or KORA's own:

  folder   KORA keeps a bare repository in a folder of its own (kora.yaml `skill_library: {git: {folder: ...}}`,
           or once with `kora skills-git FOLDER`). No Git server and no Git program is needed; `git clone FOLDER`
           reads it.
  remote   KORA pushes the history to a repository of the company over https (smart HTTP, as GitHub, GitLab,
           Gitea, Bitbucket and Azure DevOps speak it). The address is set in kora.yaml or in the dashboard, the
           token comes from the environment or from KORA's secret store.

It is a mirror and goes one way. The history is computed from the database: the same versions give the same
commits on every instance, so nothing has to be kept in step and nothing is lost when a push fails; the next
one sends what is missing. KORA only ever adds commits to the branch. A branch that holds anything else is left
alone and the mirror says so; it never forces a push. A release never waits for the mirror.

One commit holds `skills/<name>/SKILL.md` of every library skill in force after that release, so a checkout can be
used as a skills folder. The message names the skill, the version and, unless `people: false`, who proposed and
who released it. Skills that come from files are not in it; they are files already.

Written without the Git program and without a library: a commit, a tree and a file are small, exactly defined
records, and a push is one request. SHA-1 is what names objects in Git; it is used as a name here, not for security.
"""
from __future__ import annotations
import base64, hashlib, json, logging, os, re, struct, threading, time, zlib
from pathlib import Path
from urllib.parse import unquote, urlsplit

from . import __version__
from .secretstore import SecretError, origin, pinned_client, url_problem

log = logging.getLogger("kora.gitmirror")
AUTHOR = "KORA <kora@localhost>"
ZERO = "0" * 40
SHA = re.compile(r"[0-9a-f]{40}")
BRANCH = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*(?:[./][A-Za-z0-9_-]+)*")
USER = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@+-]{0,99}")
DECIDED = "('active','replaced','removed')"
MAX_ADVERT = 4_000_000          # bytes of branch list read from a server
RETRY = 300.0                   # seconds between attempts while the remote cannot be reached
SETTING, STATE, CHANGE = "skills_git", "skills_git_state", "skills-git"
MARKER = "kora-skill-history"   # in a folder KORA made itself
MAX_PUSH = 8_000_000            # bytes of skill text in one push; a longer history goes in several
DEADLINE = 90.0                 # seconds one request to a Git server may take in all
TOKEN_ENV = "KORA_SKILLS_GIT_TOKEN"   # nosec B105 - the name of a variable


class MirrorError(Exception):
    def __init__(self, message: str, status: int = 400, problems: list[str] | None = None):
        super().__init__(message)
        self.status, self.problems = status, problems or []


# ---------------------------------------------------------------------- objects
def _sha(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def _put(objects: dict, kind: str, body: bytes, new: list | None = None) -> str:
    sha = _sha(f"{kind} {len(body)}".encode() + b"\0" + body)
    if sha not in objects:
        objects[sha] = (kind, body)
        if new is not None:
            new.append(sha)
    return sha


def _tree(objects: dict, entries: list[tuple[str, str, str]], new: list | None = None) -> str:
    """entries: (mode, name, sha). Git sorts a folder as if its name ended with a slash."""
    rows = sorted(entries, key=lambda e: (e[1] + "/" if e[0] == "40000" else e[1]).encode())
    return _put(objects, "tree", b"".join(f"{m} {n}".encode() + b"\0" + bytes.fromhex(s) for m, n, s in rows), new)


def _line(text) -> str:
    """One line of a commit message: no line break, no control character."""
    return " ".join("".join(c if ord(c) >= 32 and ord(c) != 127 else " " for c in str(text or "")).split())


def message(row: dict, people: bool) -> str:
    out = [f"{row['name']} v{row['version']}: {'removed' if row['action'] == 'remove' else 'released'}"]
    for label, part in (("Note", row.get("note")), ("Release note", row.get("reason"))):
        lines = [_line(x) for x in str(part or "").splitlines()]
        lines = [x for x in lines if x]
        if lines:                                   # marked and indented: what a person typed never reads as a line of KORA's
            out += ["", f"{label}: {lines[0]}", *("  " + x for x in lines[1:])]
    out += ["", f"Skill-version: {row['name']} v{row['version']}"]   # the last paragraph is always written by KORA
    if people:
        out += [f"Proposed-by: {_line(row.get('proposed_by')) or '-'}", f"Released-by: {_line(row.get('decided_by')) or '-'}"]
    return "\n".join(out) + "\n"


def build(rows: list[dict], people: bool = True) -> tuple[list[dict], dict]:
    """The history of these versions, in this order: (commits, objects). A commit is {sha, row, new, size}; `new`
    are the objects it adds to the ones before it. The same rows give the same commits, byte for byte."""
    objects: dict[str, tuple[str, bytes]] = {}
    skills: dict[str, str] = {}                     # name -> tree of its folder
    commits, parent = [], None
    for row in rows:
        new: list[str] = []
        if row["action"] == "remove":
            skills.pop(row["name"], None)
        else:
            blob = _put(objects, "blob", (row["content"] or "").replace("\0", "").encode(), new)
            skills[row["name"]] = _tree(objects, [("100644", "SKILL.md", blob)], new)
        root = _tree(objects, [("40000", "skills", _tree(objects, [("40000", n, s) for n, s in skills.items()], new))] if skills else [], new)
        at = f"{int(row['decided'] or 0)} +0000"
        body = f"tree {root}\n" + (f"parent {parent}\n" if parent else "") + f"author {AUTHOR} {at}\ncommitter {AUTHOR} {at}\n\n" \
            + message(row, people)
        parent = _put(objects, "commit", body.encode(), new)
        commits.append({"sha": parent, "row": row, "new": new, "size": sum(len(objects[s][1]) for s in new)})
    return commits, objects


def pack(objects: dict, shas: list[str]) -> bytes:
    """A pack file with these objects, each one whole (no deltas): what a push carries."""
    kinds = {"commit": 1, "tree": 2, "blob": 3}
    out = [b"PACK", struct.pack(">II", 2, len(shas))]
    for sha in shas:
        kind, body = objects[sha]
        n, first = len(body), (kinds[kind] << 4) | (len(body) & 15)
        n >>= 4
        head = bytearray()
        while n:
            head.append(first | 0x80)
            first, n = n & 0x7F, n >> 7
        head.append(first)
        out += [bytes(head), zlib.compress(body)]
    data = b"".join(out)
    return data + hashlib.sha1(data, usedforsecurity=False).digest()


def _pkt(text: str) -> bytes:
    data = text.encode()
    return f"{len(data) + 4:04x}".encode() + data


def _pkts(data: bytes) -> list[bytes | None]:
    """The lines of a Git answer; None is the mark between two parts."""
    out, i = [], 0
    while i + 4 <= len(data):
        try:
            n = int(data[i:i + 4], 16)
        except ValueError:
            raise MirrorError("the answer is not what a Git server sends") from None
        if n < 4:
            out.append(None)
            i += 4
            continue
        if i + n > len(data):
            raise MirrorError("the answer of the Git server is cut off")
        out.append(data[i + 4:i + n])
        i += n
    return out


# ---------------------------------------------------------------------- a folder
def _branch_in(folder: Path, branch: str) -> str | None:
    """What the branch points to in this repository, as a file of its own or in packed-refs (after git gc)."""
    ref = folder / "refs" / "heads" / branch
    if ref.is_symlink():
        raise MirrorError(f"the branch {branch} in {folder} is a link; KORA does not write through it")
    if ref.is_file():
        text = ref.read_text().strip()
        if not SHA.fullmatch(text):
            raise MirrorError(f"the branch {branch} in {folder} does not name a commit; it is left as it is")
        return text
    packed = folder / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(errors="replace").splitlines():
            sha, _, name = line.partition(" ")
            if name.strip() == f"refs/heads/{branch}" and SHA.fullmatch(sha):
                return sha
    return None


def write_folder(folder: Path, branch: str, commits: list[dict], objects: dict) -> str:
    """Keep a bare repository in `folder` at this history. Says what it did. KORA writes only into a folder that is
    empty or that it made itself (the file kora-skill-history says so), and never moves a branch it did not write."""
    folder = Path(folder)
    problem = branch_problem(branch)
    if problem:
        raise MirrorError(problem)
    ref = folder / "refs" / "heads" / branch
    head = commits[-1]["sha"] if commits else None
    at = {c["sha"]: i for i, c in enumerate(commits)}
    if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
        raise MirrorError(f"{folder} is not a folder of its own")
    if folder.exists() and any(folder.iterdir()) and not (folder / MARKER).is_file():
        raise MirrorError(f"{folder} is not empty and was not made by KORA; name a folder of its own")
    have = _branch_in(folder, branch) if folder.exists() else None
    if have and have not in at:
        raise MirrorError(f"the branch {branch} in {folder} holds commits KORA did not write (or a history written with other "
                          f"settings); it is left as it is. Name another folder or branch")
    if head is None or have == head or (have and at[have] > at[head]):   # never backwards: another instance was faster
        return "current"
    for d in (folder / "objects", ref.parent):
        d.mkdir(parents=True, exist_ok=True)
    if not (folder / MARKER).exists():
        (folder / MARKER).write_text("Written by KORA: the released versions of the skill library. A copy; do not push here.\n")
        (folder / "HEAD").write_text(f"ref: refs/heads/{branch}\n")
        (folder / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tfilemode = true\n\tbare = true\n")
        (folder / "description").write_text("Skills released in KORA's skill library. Written by KORA; a mirror, do not push here.\n")
    mine = f".{os.getpid()}.{os.urandom(4).hex()}.tmp"   # two writers at once never share a file
    for sha, (kind, body) in objects.items():
        path = folder / "objects" / sha[:2] / sha[2:]
        if not path.exists():
            path.parent.mkdir(exist_ok=True)
            tmp = path.with_name(path.name + mine)
            tmp.write_bytes(zlib.compress(f"{kind} {len(body)}".encode() + b"\0" + body))
            os.replace(tmp, path)
    if _branch_in(folder, branch) != have:          # another instance moved the branch meanwhile: the next run sees it
        return "current"
    tmp = ref.with_name(ref.name + mine)
    tmp.write_text(head + "\n")
    os.replace(tmp, ref)                            # the branch moves last: a reader never sees half a history
    return "written"


# ---------------------------------------------------------------------- a remote repository
def _short(text, n: int = 200) -> str:
    return _line(text)[:n]


def branch_problem(branch) -> str | None:
    if not isinstance(branch, str) or not BRANCH.fullmatch(branch) or len(branch) > 100 or branch == "HEAD" \
            or any(part.endswith(".lock") for part in branch.split("/")):
        return "the branch is a name of letters, digits, - _ . and /, e.g. main"
    return None


def address_problems(url, branch, user, inside: bool = True) -> list[str]:
    """What is wrong with a repository address. inside=False is for an address from kora.yaml: there plain http to
    any host is the operator's business, a password inside the address still is not."""
    out = []
    p = url_problem(url, "the address of the repository")
    if p and (inside or "https://" not in p or "plain http" not in p):
        out.append(p)
    elif isinstance(url, str):
        u = urlsplit(url)
        if u.query:
            out.append("the address of the repository must not have a ? part")
        if any(part in (".", "..") for part in unquote(u.path).replace("\\", "/").split("/")):
            out.append("the address of the repository must not have . or .. as a part of its path")
        if len(u.path.strip("/")) < 1:
            out.append("the address must name the repository, e.g. https://git.example.com/team/kora-skills.git")
    if branch_problem(branch):
        out.append(branch_problem(branch))
    if not isinstance(user, str) or not USER.fullmatch(user):
        out.append("the user name for the token is one word, e.g. git")
    return out


class Remote:
    """One repository over smart HTTP. Calls go to the address that was checked; redirects are not followed."""

    def __init__(self, url: str, user: str, token: str | None, timeout: float = 30.0):
        self.url, self.timeout = url.rstrip("/"), timeout
        self.headers = {"User-Agent": f"git/kora-{__version__}", "Pragma": "no-cache", "Accept-Encoding": "identity"}
        if token:
            self.headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()

    def _call(self, method: str, path: str, headers: dict, body: bytes | None, want: str) -> bytes:
        import httpx
        end = time.monotonic() + DEADLINE
        try:
            with pinned_client(self.timeout) as client:
                with client.stream(method, self.url + path, headers={**self.headers, **headers}, content=body,
                                   follow_redirects=False) as r:
                    kind = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
                    if 300 <= r.status_code < 400:
                        raise MirrorError("the Git server sends this address on to " +
                                          (origin(r.headers.get("location")) or "another place") + "; enter the address it uses itself")
                    if r.status_code in (401, 403):
                        raise MirrorError(f"the Git server refused the sign-in (HTTP {r.status_code}); the token is missing, "
                                          f"wrong or may not write to this repository")
                    if r.status_code == 404:
                        raise MirrorError("the Git server knows no repository at this address (or the token may not see it)")
                    if r.status_code != 200 or kind != want:
                        raise MirrorError(f"this address does not answer like a Git server that takes pushes over HTTP (HTTP {r.status_code})")
                    if (r.headers.get("content-encoding") or "identity").strip().lower() != "identity":
                        raise MirrorError("the Git server answered compressed although it was asked not to")
                    data = b""
                    for chunk in r.iter_raw():
                        data += chunk
                        if time.monotonic() > end:   # a server that sends a byte now and then does not hold KORA up
                            raise MirrorError("the Git server took too long to answer")
                        if len(data) > MAX_ADVERT:
                            raise MirrorError("the Git server answered with more than KORA reads; use a repository of its own for the skills")
                    return data
        except MirrorError:
            raise
        except PermissionError as e:
            raise MirrorError(str(e)) from None
        except (httpx.HTTPError, OSError) as e:      # no address, no token: the kind of failure is enough
            raise MirrorError(f"the Git server cannot be reached ({type(e).__name__})") from None

    def branches(self) -> dict[str, str]:
        data = self._call("GET", "/info/refs?service=git-receive-pack", {}, None, "application/x-git-receive-pack-advertisement")
        lines = [x for x in _pkts(data) if x is not None]
        if not lines or not lines[0].startswith(b"# service=git-receive-pack"):
            raise MirrorError("this address does not answer like a Git server that takes pushes over HTTP")
        refs, caps = {}, ""
        for raw in lines[1:]:
            text, _, c = raw.partition(b"\0")
            caps = caps or c.decode("utf-8", "replace")
            sha, _, name = text.decode("utf-8", "replace").strip().partition(" ")
            if SHA.fullmatch(sha) and name and name != "capabilities^{}":
                refs[name] = sha
        if "object-format=sha256" in caps.split():
            raise MirrorError("this repository names its objects with SHA-256; KORA writes the usual SHA-1 format")
        if "report-status" not in caps.split():
            raise MirrorError("this Git server does not say whether a push arrived; KORA does not push to it")
        return refs

    def push(self, branch: str, old: str, new: str, data: bytes) -> None:
        body = _pkt(f"{old} {new} refs/heads/{branch}\0 report-status agent=kora/{__version__}\n") + b"0000" + data
        answer = self._call("POST", "/git-receive-pack", {"Content-Type": "application/x-git-receive-pack-request",
                                                          "Accept": "application/x-git-receive-pack-result"},
                            body, "application/x-git-receive-pack-result")
        lines = [x.decode("utf-8", "replace").strip() for x in _pkts(answer) if x is not None]
        if not lines or lines[0] != "unpack ok":
            raise MirrorError("the Git server did not take the commits: " + (_short(lines[0]) if lines else "no answer"))
        for x in lines[1:]:
            if x.startswith("ng "):
                raise MirrorError("the Git server refused to move the branch: " + _short(x[3:]))
        if f"ok refs/heads/{branch}" not in lines:
            raise MirrorError("the Git server did not confirm the branch")


# ---------------------------------------------------------------------- the mirror
class Mirror:
    def __init__(self, kora):
        self.kora, self.store, self.cfg = kora, kora.store, kora.cfg
        self._lock = threading.Lock()
        self._again = False
        self._tried = 0.0

    # ------------------------------------------------------------------ where it goes
    def _file(self) -> dict:
        g = (self.cfg.skill_library or {}).get("git")
        return g if isinstance(g, dict) else {}

    def _row(self) -> dict:
        r = self.store.one("SELECT content, version, updated, updated_by FROM settings WHERE name=?", (SETTING,))
        try:
            d = json.loads(r["content"] or "{}") if r else {}
        except ValueError:
            d = {}
        d = d if isinstance(d, dict) else {}        # a damaged row is the same as none
        return {"url": d.get("url") if isinstance(d.get("url"), str) else None,
                "branch": d.get("branch") if isinstance(d.get("branch"), str) else "main",
                "user": d.get("user") if isinstance(d.get("user"), str) else "git", "people": d.get("people") is not False,
                "version": (r or {}).get("version") or 0, "updated": (r or {}).get("updated"), "updated_by": (r or {}).get("updated_by")}

    def target(self) -> dict:
        """Where the history goes. kora.yaml wins: what the file sets is not changed in the dashboard."""
        f = self._file()
        folder = f.get("folder")
        if folder:
            folder = Path(folder) if Path(folder).is_absolute() else self.cfg.home / folder
        if f.get("url"):
            return {"source": "file", "url": f["url"], "branch": f.get("branch") or "main", "user": f.get("user") or "git",
                    "people": f.get("people") is not False, "folder": folder, "version": 0}
        d = self._row()
        if f.get("branch"):
            d["branch"] = f["branch"]
        if f.get("people") is not None:
            d["people"] = f["people"] is not False
        return {"source": "dashboard" if d["url"] else None, **d, "folder": folder}

    def enabled(self) -> bool:
        return os.environ.get("KORA_SKILLS_GIT", "").strip().lower() not in ("off", "0", "false", "no")

    def _token(self, t: dict) -> tuple[str | None, str | None]:
        """(token, where it comes from). The environment for an address from the file, the secret store otherwise."""
        if not t.get("url"):
            return None, None
        if t["source"] == "file":
            v = os.environ.get(TOKEN_ENV)
            return (v, "environment") if v else (None, None)
        v = self.kora.docking.secrets.get("mirror", self._token_name(t["url"]), t["url"])
        return (v, "store") if v else (None, None)

    @staticmethod
    def _token_name(url: str) -> str:
        """A token is kept by the whole address of the repository: moved to another repository on the same server,
        it is a token that was never entered."""
        return "token " + url.rstrip("/")

    def token_state(self, t: dict) -> dict:
        if not t.get("url"):
            return {"set": False, "from": None}
        if t["source"] == "file":
            return {"set": bool(os.environ.get(TOKEN_ENV)), "from": "environment" if os.environ.get(TOKEN_ENV) else None, "name": TOKEN_ENV}
        have = self.kora.docking.secrets.status("mirror")
        mine = have.get(self._token_name(t["url"]))
        return {"set": bool(mine), "from": "store" if mine else None, "updated": (mine or {}).get("updated"),
                "updated_by": (mine or {}).get("updated_by"), "stale": bool(have) and not mine}

    # ------------------------------------------------------------------ the history
    def _rows(self) -> list[dict]:
        """Every released version in the order it got into the history. A version gets its place once and keeps it:
        clocks of two instances may differ, the order of commits that were pushed must not change afterwards."""
        with self.store.tx():
            if self.store.d.lock_sql:
                self.store.q(self.store.d.lock_sql, ("skills_git",))
            new = self.store.q(f"SELECT id FROM skill_versions WHERE status IN {DECIDED} AND id NOT IN (SELECT version FROM skill_git) "
                               "ORDER BY decided, id")  # nosec B608 - a constant
            n = (self.store.one("SELECT max(seq) n FROM skill_git") or {}).get("n") or 0
            for i, r in enumerate(new, 1):
                self.store.x("INSERT INTO skill_git(version, seq) VALUES(?,?)", (r["id"], n + i))
        return self.store.q("SELECT v.id, v.name, v.version, v.action, v.content, v.proposed_by, v.decided_by, v.decided, v.note, "
                            "v.reason, g.seq, g.sha, g.sha0 FROM skill_git g JOIN skill_versions v ON v.id = g.version ORDER BY g.seq")

    def history(self, people: bool) -> tuple[list[dict], dict]:
        """The commits of every released version. With and without the names of people these are two histories;
        each is remembered, so a released version that was changed in the database afterwards is noticed."""
        rows = self._rows()
        col = "sha" if people else "sha0"
        commits, objects = build(rows, people)
        for c in commits:
            was = c["row"].get(col)
            if was and was != c["sha"]:
                raise MirrorError(f"the commit of {c['row']['name']} v{c['row']['version']} cannot be written again as it was "
                                  f"({was[:8]}); a released version was changed in the database", 409)
            if not was:
                self.store.x(f"UPDATE skill_git SET {col}=? WHERE version=?", (c["sha"], c["row"]["id"]))  # nosec B608 - one of two names
        return commits, objects

    # ------------------------------------------------------------------ writing it out
    def _push(self, t: dict, commits: list[dict], objects: dict) -> dict:
        token, _ = self._token(t)
        remote = Remote(t["url"], t["user"], token)
        head, at = commits[-1]["sha"], {c["sha"]: i for i, c in enumerate(commits)}
        have = remote.branches().get("refs/heads/" + t["branch"])
        if have == head:
            return {"head": head, "sent": 0}
        if have and have not in at:
            raise MirrorError(f"the branch {t['branch']} holds commits KORA did not write, or a history written with other "
                              f"settings; it is left as it is. Give the skills a branch or a repository of their own", 409)
        missing = commits[at[have] + 1:] if have else commits
        sent, part, size = 0, [], 0
        for i, c in enumerate(missing):              # a long history goes in several pushes, each a step forward
            part.append(c)
            size += c["size"]
            if size >= MAX_PUSH or i == len(missing) - 1:
                shas = list(dict.fromkeys(s for x in part for s in x["new"]))
                remote.push(t["branch"], have or ZERO, c["sha"], pack(objects, shas))
                have, sent, part, size = c["sha"], sent + len(part), [], 0
        return {"head": head, "sent": sent}

    def sync(self, by: str | None = None, wait: float | None = None) -> dict:
        """Bring the folder and the remote repository to the history of the database. Never raises: what did not
        work is in the state, and the next run tries again."""
        if not self.enabled():
            return self.state()
        t = self.target()
        if not t["url"] and not t["folder"]:
            return self.state()
        if not self._lock.acquire(timeout=-1 if wait is None else wait):
            raise MirrorError("the history is being written right now; look again in a moment", 409)
        try:
            self._tried = time.time()
            old = self.state()
            new = {"at": time.time(), "commits": 0, "head": None, "folder": None, "remote": None, "error": None}
            try:
                commits, objects = self.history(t["people"])
                new["commits"], new["head"] = len(commits), commits[-1]["sha"] if commits else None
            except Exception as e:
                log.warning("skill history: %s", e)
                new["error"] = str(e) if isinstance(e, MirrorError) else type(e).__name__
                commits = objects = None
            if commits is not None and t["folder"]:
                try:
                    write_folder(t["folder"], t["branch"], commits, objects)
                    new["folder"] = {"ok": True, "head": new["head"]}
                except Exception as e:
                    log.warning("skill history, folder: %s", e)
                    new["folder"] = {"ok": False, "error": str(e) if isinstance(e, MirrorError) else type(e).__name__}
            if commits is not None and t["url"]:
                if not commits:
                    new["remote"] = {"ok": True, "head": None, "to": origin(t["url"])}
                else:
                    try:
                        r = self._push(t, commits, objects)
                        new["remote"] = {"ok": True, "head": r["head"], "to": origin(t["url"]), "at": time.time()}
                        if r["sent"]:
                            self.store.audit(user=by, job=None, skill=None, kind="skill.git.pushed", commits=r["sent"],
                                             head=r["head"][:12], to=origin(t["url"]), branch=t["branch"])
                    except Exception as e:
                        text = str(e) if isinstance(e, (MirrorError, SecretError)) else type(e).__name__
                        log.warning("skill history, push: %s", text)
                        new["remote"] = {"ok": False, "error": text, "to": origin(t["url"]), "head": ((old.get("remote") or {}).get("head")),
                                         "at": (old.get("remote") or {}).get("at")}
            new["people"] = t["people"]
            self.store.upsert("settings", "name", STATE, content=json.dumps(new), version=1, updated=new["at"], updated_by=by)
            return new
        finally:
            self._lock.release()

    def state(self) -> dict:
        r = self.store.one("SELECT content FROM settings WHERE name=?", (STATE,))
        try:
            d = json.loads(r["content"]) if r else {}
        except ValueError:
            d = {}
        return d if isinstance(d, dict) else {}

    def kick(self, by: str | None = None) -> None:
        """Write the history out in the background. A release does not wait for a Git server."""
        t = self.target() if self.enabled() else {"url": None, "folder": None}
        if not t["url"] and not t["folder"]:
            return
        if self._lock.locked():
            self._again = True                      # one is running: it runs once more when it is done
            return

        def run():
            self.sync(by)
            while self._again:
                self._again = False
                self.sync(by)
        threading.Thread(target=run, name="kora-skill-history", daemon=True).start()

    def tick(self) -> None:
        """From the housekeeping of every instance: a version released elsewhere, or a push that failed, is caught up."""
        if not self.enabled() or self._lock.locked():
            return
        t = self.target()
        if not t["url"] and not t["folder"]:
            return
        s, now = self.state(), time.time()
        n = (self.store.one(f"SELECT count(*) n FROM skill_versions WHERE status IN {DECIDED}") or {}).get("n") or 0  # nosec B608
        failed = bool(s.get("error")) or any((s.get(k) or {}).get("ok") is False for k in ("folder", "remote"))
        local = bool(t["folder"]) and (s.get("folder") or {}).get("head") != s.get("head")
        behind = n != (s.get("commits") or 0) or s.get("people", t["people"]) != t["people"] or (bool(t["url"]) and (s.get("remote") or {}).get("to") != origin(t["url"])) or \
            (bool(t["folder"]) and not Path(t["folder"]).exists() and n > 0) or local
        last = max(s.get("at") or 0, self._tried)
        if failed:                                   # whatever failed is tried again every few minutes, not more often
            if now - last > RETRY:
                self.kick()
        elif behind and now - last > 20:
            self.kick()

    # ------------------------------------------------------------------ the view
    def _where(self, folder: Path) -> str:
        try:
            return str(Path(folder).resolve().relative_to(self.cfg.home))   # inside the project folder: as the file says it
        except ValueError:
            return str(folder)

    def view(self, me) -> dict:
        t, s = self.target(), self.state()
        can = bool(me.connections and me.via is None)
        col = "g.sha" if t["people"] else "g.sha0"
        rows = self.store.q(f"SELECT v.id, v.name, v.version, v.action, v.proposed_by, v.decided_by, v.decided, v.note, {col} sha "
                            f"FROM skill_versions v LEFT JOIN skill_git g ON g.version = v.id WHERE v.status IN {DECIDED} "
                            "ORDER BY CASE WHEN g.seq IS NULL THEN 1 ELSE 0 END DESC, g.seq DESC, v.decided DESC, v.id DESC LIMIT 100")  # nosec B608
        n = (self.store.one(f"SELECT count(*) n FROM skill_versions WHERE status IN {DECIDED}") or {}).get("n") or 0  # nosec B608
        waiting = self.store.one("SELECT id, proposed_by, proposed FROM changes WHERE kind='mirror' AND status IN ('pending','releasing')")
        remote = s.get("remote") if t["url"] and (s.get("remote") or {}).get("to") == origin(t["url"]) else None
        return {"enabled": self.enabled(), "source": t["source"], "url": t["url"], "branch": t["branch"], "user": t["user"],
                "people": t["people"], "folder": self._where(t["folder"]) if t["folder"] and (can or me.admin) else bool(t["folder"]),
                "version": t.get("version") or 0, "token": self.token_state(t), "can": can and self.enabled(),
                "may_push": bool(can or self.kora.access.library(me, "manage")), "four_eyes": self.kora.docking.four_eyes(),
                "waiting": waiting, "versions": n, "head": s.get("head"), "checked": s.get("at"), "error": s.get("error"),
                "folder_state": s.get("folder") if t["folder"] else None, "remote": remote,
                "commits": rows}

    # ------------------------------------------------------------------ set in the dashboard
    def _dock(self):
        from .docking import DockingError
        return self.kora.docking, DockingError

    def propose(self, me, body) -> dict:
        dock, Err = self._dock()
        if not self.enabled():
            raise Err("the Git history is switched off here (KORA_SKILLS_GIT=off)", status=409)
        if self._file().get("url"):
            raise Err("the repository is set in kora.yaml and is changed there", status=409)
        if not isinstance(body, dict):
            raise Err("the settings must be a mapping")
        old = self._row()
        if body.get("url") in (None, ""):
            if not old["url"]:
                raise Err("nothing changes", status=409)
            new, action = {}, "remove"
        else:
            new = {"url": body.get("url"), "branch": body.get("branch") or "main", "user": body.get("user") or "git",
                   "people": body.get("people") is not False}
            problems = address_problems(new["url"], new["branch"], new["user"])
            if problems:
                raise Err("the repository cannot be used like this", problems)
            new["url"], action = new["url"].rstrip("/"), "save"
            if all(new[k] == old[k] for k in new):
                raise Err("nothing changes", status=409)
        show = lambda d: {"address": d.get("url"), "branch": d.get("branch"), "user": d.get("user"), "people": d.get("people")} if d.get("url") else None
        summary = {"from": show(old), "to": show(new), "version": old["version"],
                   "notes": (["The whole history is pushed to the new place, with the notes people wrote and the text of skills that were removed since."]
                             if new and new.get("url") != old["url"] else []) +
                            (["The token has to be entered again: it is kept for the address it was entered for."]
                             if new and old["url"] and new["url"] != old["url"] else []) +
                            (["Naming people or leaving them out writes every commit anew. The branch must be new or empty; KORA does not overwrite the old one."]
                             if new and old["url"] and new["people"] != old["people"] else [])}
        content = json.dumps(new, sort_keys=True)
        if dock.four_eyes():
            return dock._propose(me, "mirror", CHANGE, action, content, summary)
        return {"status": "active", **self.save(me.user, content, old["version"], None)}

    def before(self) -> str | None:
        old = self._row()
        return json.dumps({k: old[k] for k in ("url", "branch", "user", "people")}, sort_keys=True) if old["url"] else None

    def save(self, by: str, content: str, expect: int | None, released_by: str | None) -> dict:
        dock, Err = self._dock()
        new = json.loads(content)
        if new:
            problems = address_problems(new.get("url"), new.get("branch"), new.get("user"))
            if problems:
                raise Err("the repository cannot be used like this", problems)
        now = time.time()
        with self.store.tx():
            dock._serial()
            have = (self.store.one("SELECT version FROM settings WHERE name=?", (SETTING,)) or {}).get("version") or 0
            if expect is not None and expect != have:
                raise Err("the repository was changed in the meantime; look at it again", status=409)
            if have:
                self.store.x("UPDATE settings SET content=?, version=?, updated=?, updated_by=? WHERE name=?", (content, have + 1, now, by, SETTING))
            else:
                self.store.x("INSERT INTO settings(name,content,version,updated,updated_by) VALUES(?,?,?,?,?)", (SETTING, content, 1, now, by))
        if not new:
            dock.secrets.drop("mirror")             # no repository, no token
        dock.audit(released_by or by, "connection.mirror.saved" if new else "connection.mirror.removed", version=have + 1,
                   address=new.get("url"), branch=new.get("branch"), people=new.get("people"), proposed_by=by if released_by else None)
        self.kick(released_by or by)
        return {"version": have + 1}

    def set_token(self, me, value) -> dict:
        dock, Err = self._dock()
        t = self.target()
        if t["source"] != "dashboard":
            raise Err(f"the token of a repository from kora.yaml comes from the environment ({TOKEN_ENV})" if t["source"] == "file"
                      else "set the repository first", status=409)
        try:
            name = self._token_name(t["url"])
            dock.secrets.put("mirror", name, value, [origin(t["url"])], me.user)
            for other in dock.secrets.status("mirror"):
                if other != name:                   # one repository, one token
                    dock.secrets.drop("mirror", other)
        except SecretError as e:
            raise Err(str(e), status=e.status) from None
        dock.audit(me.user, "connection.mirror.secret.set", bound_to=[origin(t["url"])])
        self.kick(me.user)
        return {"origin": origin(t["url"])}

    def drop_token(self, me) -> dict:
        dock, Err = self._dock()
        if not dock.secrets.drop("mirror"):
            raise Err("there is no token in the secret store", status=404)
        dock.audit(me.user, "connection.mirror.secret.removed")
        return {}
