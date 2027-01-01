"""Skill library: skills that are kept in the database beside the ones from files.

A skill from a file (skills/<name>/SKILL.md) is part of the installation and changes with a deployment. The
library lets people with the right role change a skill, or write a new one, while KORA runs:

  propose   someone with `skill_library: edit` hands in the full SKILL.md text of a new or changed skill
  release   another person with that right approves it (four-eyes; kora.yaml skill_library.four_eyes: false for a
            single maintainer). Only then workers use it. Every instance picks it up within ten seconds.
            Before that the text is scored and the skill is run against its test cases (skillreview.py): a
            proposal that stands out needs a note or skill_library: owner, one that fails a case is refused
  pause     someone with `skill_library: manage` stops a skill from starting jobs, and resumes it later
  remove    a library version is taken back; the skill from the file, if there is one, applies again

What a skill may do is still bounded from outside the library: a new skill is usable by nobody until a role in
roles.yaml names it, its commands must exist in a gateway, and the level of each command is set by the gateway.
Every step is in the audit log with the person, the skill and the version; the text itself stays in this table.
"""
from __future__ import annotations
import json, logging, re, time

from . import engine as engine_mod, gateway, lint, schema, skilllife, skillreview, skills as skills_mod
from .access import AccessDenied, Identity

log = logging.getLogger("kora.library")
NAME = re.compile(r"[a-z][a-z0-9]*(-[a-z0-9]+)*")
MAX_TEXT = 40_000
OPEN = "proposed"


class LibraryError(Exception):
    """A request the library refuses; .problems lists what is wrong with a skill text."""

    def __init__(self, message: str, problems: list[str] | None = None, status: int = 409):
        super().__init__(message)
        self.problems, self.status = problems or [], status


class Library:
    def __init__(self, kora):
        self.kora, self.store, self.cfg = kora, kora.store, kora.cfg
        self.files: dict[str, skills_mod.Skill] = dict(kora.skills)      # as loaded from the skills folder
        self.broken: dict[str, str] = {}                                  # library version that no longer fits -> why
        self._stamp = None

    # ------------------------------------------------------------------ what is in force
    def stamp(self):
        a = self.store.one("SELECT max(decided) d, count(*) n FROM skill_versions WHERE status IN ('active','replaced','removed')")
        b = self.store.one("SELECT max(at) d, count(*) n FROM skill_state")
        return (a["d"], a["n"], b["d"], b["n"])

    def refresh(self, force: bool = False) -> bool:
        """Bring this instance's skills in line with the database. True if something changed."""
        stamp = self.stamp()
        if stamp == self._stamp and not force:
            return False
        self._stamp = stamp
        now, broken = dict(self.files), {}
        for v in self.store.q("SELECT name, version, content FROM skill_versions WHERE status='active' ORDER BY id"):
            try:
                s = skills_mod.parse_text(v["content"], f"skill {v['name']} (library version {v['version']})")
                wrong = self.problems_of(s, {**now, s.name: s})
                if wrong:
                    raise ValueError("; ".join(wrong))
                s.version = v["version"]
                now[v["name"]] = s
            except Exception as e:        # e.g. a gateway command that was removed since: the file version applies
                broken[v["name"]] = str(e)
                log.warning("skill %s: library version %s is not used: %s", v["name"], v["version"], e)
        live = self.kora.skills
        for name in [n for n in live if n not in now]:
            del live[name]
        live.update(now)
        self.broken = broken
        self.kora.access.paused = {r["name"]: r["paused_by"] or "" for r in self.store.q("SELECT name, paused_by FROM skill_state WHERE paused=1")}
        self.kora.overlaps = lint.overlaps(live)
        skilllife.note_seen(self.store, live)
        self.kora.access.companies = {n: list(s.companies) for n, s in live.items() if s.companies}
        return True

    # ------------------------------------------------------------------ checks
    def problems_of(self, s: skills_mod.Skill, world: dict) -> list[str]:
        """What is wrong with this skill in this installation: commands, levels, model, knowledge files."""
        out = []
        if s.permission not in skills_mod.PROFILES:
            out.append(f"unknown permission profile {s.permission!r}; use read, draft or act")
        catalog = gateway.BACKEND.catalog()
        for c in s.gateway_commands + ([s.precheck] if s.precheck else []):
            if c not in catalog:
                out.append(f"gateway command {c!r} does not exist" + schema._near(c, catalog))
        prefix = f"skill {s.name}: "
        out += [p[len(prefix):] for p in schema.problems(self.cfg, {s.name: s} | {k: v for k, v in world.items() if k != s.name})
                if p.startswith(prefix)]
        return out

    def check(self, name: str, text: str) -> tuple[skills_mod.Skill | None, list[str]]:
        if not isinstance(name, str) or not NAME.fullmatch(name) or len(name) > 40:
            return None, ["the name of a skill is lower case letters, digits and hyphens, at most 40 characters"]
        if not isinstance(text, str) or not text.strip():
            return None, ["the skill text is empty"]
        if len(text) > MAX_TEXT:
            return None, [f"the skill text is longer than {MAX_TEXT} characters"]
        try:
            s = skills_mod.parse_text(text, f"skill {name}")
        except ValueError as e:
            return None, [str(e)]
        wrong = [] if s.name == name else [f"the front matter says name: {s.name}, the skill is {name}"]
        if not s.description.strip():
            wrong.append("description is missing: the orchestrator chooses skills by it")
        if not s.instruction.strip():
            wrong.append("the instruction below the front matter is empty")
        if not s.owner and skilllife.settings(self.cfg)[0] == "required":
            wrong.append("owner is missing: name the person or team who answers for the skill (skill_library.owner: required)")
        return s, wrong + self.problems_of(s, self.kora.skills)

    def changes(self, name: str, new: skills_mod.Skill | None) -> dict:
        """What a proposal changes about the reach of a skill: the part a second person must look at first."""
        old = self.kora.skills.get(name)
        levels = lambda s: {c: (gateway.BACKEND.catalog().get(c) or {}).get("level", "?") for c in (s.gateway_commands if s else [])}
        a, b = levels(old), levels(new)
        return {"new": old is None, "removes": new is None,
                "permission": [old.permission if old else None, new.permission if new else None],
                "model": [old.model if old else None, new.model if new else None],
                "commands_added": [{"command": c, "level": b[c]} for c in b if c not in a],
                "commands_removed": [{"command": c, "level": a[c]} for c in a if c not in b],
                "wider": bool(new and (old is None or skills_mod.RANK[new.permission] > skills_mod.RANK[old.permission]
                                       or any(c not in a for c in b)))}

    # ------------------------------------------------------------------ proposals
    def propose(self, me: Identity, name: str, text: str | None, note: str | None, action: str = "save") -> dict:
        if action not in ("save", "remove"):
            raise LibraryError("action must be save or remove", status=400)
        if self.store.one("SELECT id FROM skill_versions WHERE name=? AND status=?", (name, OPEN)):
            raise LibraryError(f"there is already an open proposal for {name}; decide or withdraw it first")
        if action == "remove":
            if not self.store.one("SELECT id FROM skill_versions WHERE name=? AND status='active'", (name,)):
                raise LibraryError(f"{name} has no library version to remove" +
                                   (" (it comes from a file; pause it instead)" if name in self.files else ""), status=404)
            self._after_removal(name)
            text = ""
        else:
            s, wrong = self.check(name, text or "")
            if wrong:
                raise LibraryError(f"the skill text of {name} has {len(wrong)} problem(s)", wrong, status=422)
        v = (self.store.one("SELECT max(version) v FROM skill_versions WHERE name=?", (name,))["v"] or 0) + 1
        pid = self.store.x("INSERT INTO skill_versions(name,version,action,content,status,proposed_by,proposed,note) VALUES(?,?,?,?,?,?,?,?)",
                           (name, v, action, text, OPEN, me.user, time.time(), (note or "")[:2000]))
        seen = {}
        if action == "save":                         # the second opinion is asked once and kept with the proposal
            op = skillreview.opinion(self.kora, name, self.kora.skills.get(name), s, self.text(name), text)
            if op is not None:
                self._keep(f"review:{pid}", op, me.user)
            r = skillreview.review(self.text(name), text, self.changes(name, s), op)
            seen = {"review": r["score"], "review_level": r["level"], "review_rules": [f["rule"] for f in r["findings"]]}
        self.store.audit(user=me.user, job=None, skill=name, kind="skill.proposed", proposal=pid, version=v, action=action, via=me.via, **seen)
        return self.proposal(pid)

    # ------------------------------------------------------------------ review and gate
    def _keep(self, key: str, value: dict | None, by: str | None) -> None:
        from . import skillbench
        skillbench._put(self.kora, key, None if value is None else json.dumps(value), by)

    def _kept(self, key: str) -> dict | None:
        from . import skillbench
        try:
            return json.loads(skillbench._get(self.kora, key) or "null")
        except ValueError:
            return None

    def review_of(self, p: dict, new: skills_mod.Skill | None) -> dict:
        return skillreview.review(self.text(p["name"]), p["content"], self.changes(p["name"], new), self._kept(f"review:{p['id']}"))

    def gate_of(self, p: dict) -> dict | None:
        """The kept run of the test cases, if it is about this text and these cases."""
        from . import skillbench
        g = self._kept(f"gate:{p['id']}")
        old = self.kora.skills.get(p["name"])
        cases = skillbench.cases_text(self.kora, old)[0] if old else skillbench._get(self.kora, f"cases:{p['name']}")
        return g if g and g.get("fingerprint") == skillreview.fingerprint(p["content"], cases) else None

    def test(self, me: Identity, pid: int) -> dict:
        """Run the proposed skill against its test cases now. The release does the same if nobody did."""
        p = self.store.one("SELECT * FROM skill_versions WHERE id=?", (pid,))
        if not p or p["status"] != OPEN or p["action"] != "save":
            raise LibraryError(f"proposal {pid} is not an open change of a skill", status=404 if not p else 409)
        new, wrong = self.check(p["name"], p["content"])
        if wrong:
            raise LibraryError(f"the proposal no longer fits this installation ({len(wrong)} problem(s))", wrong, status=422)
        g = skillreview.gate(self.kora, p["name"], new, p["content"], me)
        self._keep(f"gate:{pid}", g, me.user)
        self.store.audit(user=me.user, job=None, skill=p["name"], kind="skill.tested", proposal=pid, version=p["version"], status=g["status"],
                         cases=g["cases"], passed=g["passed"], regressions=[r["case"] for r in g["regressions"]], model=g["model"], via=me.via)
        return self.proposal(pid, me=me)

    def _may_release(self, me: Identity, p: dict, new: skills_mod.Skill, note: str | None) -> dict:
        """The score and the gate in front of a release. Returns what the audit entry says about them."""
        owner, said = self.kora.access.library(me, "owner"), bool((note or "").strip())
        over = skilllife.overlaps_with(new, self.kora.skills)
        if over and not said:                        # 1.31: two skills for the same requests need a reason
            raise LibraryError(f"{p['name']} overlaps {len(over)} skill(s) in force; sharpen the description or not_for, "
                               "or say in a note why both are needed", [o.text() for o in over], status=422)
        r = self.review_of(p, new)
        if r["level"] == "high" and not owner:
            raise LibraryError(f"this proposal scores {r['score']} of 100 in the review; a release needs skill_library: owner",
                               [f"{f['rule']}: {f['why']}" for f in r["findings"]], status=403)
        if r["level"] != "low" and not said:
            raise LibraryError(f"this proposal scores {r['score']} of 100 in the review; say in a note why it is right",
                               [f"{f['rule']}: {f['why']}" for f in r["findings"]], status=422)
        seen = {"review": r["score"], "review_level": r["level"], **({"overlaps": [o.b if o.a == p["name"] else o.a for o in over]} if over else {})}
        how = skillreview.mode(self.kora)
        if how == "off":
            return seen | {"gate": "off"}
        g = self.gate_of(p)
        if g is None:
            g = skillreview.gate(self.kora, p["name"], new, p["content"], me)
            self._keep(f"gate:{p['id']}", g, me.user)
        bad = g["status"] == "failed" or (how == "required" and g["status"] != "passed")
        if bad and not (owner and said):
            what = ([f"{x['case']}: {'; '.join(x['wrong'])}" for x in g["regressions"]] or [g.get("why") or "no test cases"])
            raise LibraryError((f"{len(g['regressions'])} test case(s) that pass today fail with this proposal" if g["status"] == "failed"
                                else "skill_library.gate is required: no release without a passed run of the test cases")
                               + "; with skill_library: owner and a note it can be released all the same", what, status=422)
        return seen | {"gate": "overridden" if bad else g["status"], "gate_cases": g["cases"], "gate_passed": g["passed"]}

    def _after_removal(self, name: str) -> None:
        """Refuse to take the last version of a skill away while a role or a schedule still names it."""
        if name in self.files:
            return                                   # the file version applies again
        rest = {k: v for k, v in self.kora.skills.items() if k != name}
        wrong = [p for p in schema.problems(self.cfg, rest) if repr(name) in p]
        if wrong:
            raise LibraryError(f"{name} is still in use; pause it, or take it out of the files first", wrong)

    def decide(self, me: Identity, pid: int, decision: str, note: str | None = None) -> dict:
        if decision not in ("approve", "reject", "withdraw"):
            raise LibraryError("decision must be approve, reject or withdraw", status=400)
        p = self.store.one("SELECT * FROM skill_versions WHERE id=?", (pid,))
        if not p or p["status"] != OPEN:
            raise LibraryError(f"proposal {pid} is not open", status=404 if not p else 409)
        mine, seen = p["proposed_by"] == me.user, {}
        if decision == "withdraw" and not mine:
            raise LibraryError("only the person who proposed it can withdraw a proposal", status=403)
        if decision == "approve" and mine and self.four_eyes:
            raise LibraryError("four-eyes principle: a skill is released by another person with skill_library: edit", status=403)
        if decision == "approve":
            if p["action"] == "remove":
                self._after_removal(p["name"])
            else:                                    # the installation may have changed since it was proposed
                new, wrong = self.check(p["name"], p["content"])
                if wrong:
                    raise LibraryError(f"the proposal no longer fits this installation ({len(wrong)} problem(s))", wrong, status=422)
                seen = self._may_release(me, p, new, note)
        status = {"approve": "removed" if p["action"] == "remove" else "active", "reject": "rejected", "withdraw": "withdrawn"}[decision]
        now = time.time()
        if not self.store.changed("UPDATE skill_versions SET status='deciding' WHERE id=? AND status=?", (pid, OPEN)):
            raise LibraryError(f"proposal {pid} is not open")           # two people at once: one of them gets here
        if decision == "approve":
            self.store.x("UPDATE skill_versions SET status='replaced' WHERE name=? AND status='active'", (p["name"],))
        self.store.x("UPDATE skill_versions SET status=?, decided_by=?, decided=?, reason=? WHERE id=?",
                     (status, me.user, now, (note or "")[:2000], pid))
        self.store.audit(user=me.user, job=None, skill=p["name"], kind=f"skill.{ {'approve': 'released', 'reject': 'rejected', 'withdraw': 'withdrawn'}[decision] }",
                         proposal=pid, version=p["version"], action=p["action"], proposed_by=p["proposed_by"], via=me.via, **seen)
        self._keep(f"review:{pid}", None, None), self._keep(f"gate:{pid}", None, None)
        if decision == "approve":
            self.refresh(force=True)
            mirror = getattr(self.kora, "mirror", None)
            if mirror is not None:                   # the Git history, in the background: a release never waits for it
                mirror.kick(me.user)
        return self.proposal(pid)

    @property
    def four_eyes(self) -> bool:
        return (self.cfg.skill_library or {}).get("four_eyes", True) is not False

    def proposal(self, pid: int, text: bool = True, me: Identity | None = None) -> dict:
        p = self.store.one("SELECT * FROM skill_versions WHERE id=?", (pid,))
        if not p:
            raise LibraryError(f"no proposal {pid}", status=404)
        out = {k: p.get(k) for k in ("id", "name", "version", "action", "status", "proposed_by", "proposed", "decided_by",
                                     "decided", "note", "reason")}
        if text:
            out["content"] = p["content"]
            if p["status"] == OPEN:
                new = None
                if p["action"] == "save":
                    try:
                        new = skills_mod.parse_text(p["content"], f"skill {p['name']}")
                    except ValueError:
                        new = None
                out["changes"] = self.changes(p["name"], new)
                out["current"] = self.text(p["name"])
                if p["action"] == "save":
                    out["overlaps"] = [o.text() for o in skilllife.overlaps_with(new, self.kora.skills)] if new else []
                    out["review"] = self.review_of(p, new)
                    out["gate"] = self.gate_of(p)
                    out["gate_mode"] = skillreview.mode(self.kora)
        if me is not None:                           # the buttons the dashboard shows; the decision is checked again
            out["can_release"] = (p["status"] == OPEN and self.kora.access.library(me, "edit")
                                  and not (self.four_eyes and p["proposed_by"] == me.user)
                                  and not ((out.get("review") or {}).get("level") == "high" and not self.kora.access.library(me, "owner")))
        return out

    def proposals(self, me: Identity | None = None) -> list[dict]:
        return [self.proposal(r["id"], me=me) for r in self.store.q("SELECT id FROM skill_versions WHERE status=? ORDER BY id", (OPEN,))]

    # ------------------------------------------------------------------ pause
    def pause(self, me: Identity, name: str, paused: bool, note: str | None = None) -> dict:
        if name not in self.kora.skills:
            raise LibraryError(f"no skill {name}", status=404)
        self.store.upsert("skill_state", "name", name, paused=1 if paused else 0, paused_by=me.user if paused else None,
                          at=time.time(), note=(note or "")[:500] if paused else None)
        self.store.audit(user=me.user, job=None, skill=name, kind="skill.paused" if paused else "skill.resumed", via=me.via)
        self.refresh(force=True)
        return self.one(name, me)

    # ------------------------------------------------------------------ views
    def text(self, name: str) -> str | None:
        v = self.store.one("SELECT content FROM skill_versions WHERE name=? AND status='active'", (name,))
        if v and name not in self.broken:
            return v["content"]
        s = self.files.get(name)
        try:
            return s.path.read_text() if s and s.path else None
        except OSError:
            return None

    def adopt_model(self, me: Identity, name: str, model: str) -> dict:
        """Propose the skill with another model, as measured by its last comparison. It is a proposal like any
        other: the four-eyes principle applies, and nothing changes for workers until it is released."""
        from . import skillbench
        s, text, b = self.kora.skills.get(name), self.text(name), skillbench.last(self.kora, name)
        if s is None or text is None:
            raise LibraryError(f"no skill {name}", status=404)
        m = next((x for x in (b or {}).get("models") or [] if x["model"] == model), None)
        if m is None:
            raise LibraryError(f"{model} is not part of the last comparison of {name}", status=400)
        if model == s.model:
            raise LibraryError(f"{name} already runs on {model}")
        if not re.match(skillbench.MODEL_NAME, model):
            raise LibraryError("a model name is letters, digits and . _ : / @ -")
        if b.get("fingerprint") != skillbench.fingerprint(self.kora, s):
            raise LibraryError(f"{name}, its knowledge or its test cases changed since the comparison; run it again first")
        if not m.get("enough") or m.get("quality") is None:
            raise LibraryError(f"{model} did not reach the bar in the last comparison of {name}")
        _, head, body = text.split("---", 2)
        head, n = re.subn(r"(?m)^model:.*$", lambda _: f"model: {model}", head, count=1)
        if not n:
            head = head.rstrip("\n") + f"\nmodel: {model}\n"
        cost = "" if m.get("cost") is None else f", {m['cost']:.4f} {b.get('currency', '')} per run"
        note = (f"Model {s.model} -> {model}, from the comparison of {time.strftime('%Y-%m-%d', time.gmtime(b['at']))}: "
                f"quality {m['quality']:.0f} of 100 over {b['cases']} test case(s), {m['passed']}/{m['runs']} passed{cost}.")
        return self.propose(me, name, f"---{head}---{body}", note)

    def _usage(self) -> dict:
        now = time.time()
        out: dict[str, dict] = {}
        for r in self.store.q("SELECT skill, status, count(*) n, max(created) last FROM jobs WHERE created>? GROUP BY skill, status", (now - 30 * 86400,)):
            u = out.setdefault(r["skill"], {"jobs_30d": 0, "failed_30d": 0, "refused_30d": 0, "last": None})
            u["jobs_30d"] += r["n"]
            if r["status"] == "failed":
                u["failed_30d"] += r["n"]
            if r["status"] == "rejected":
                u["refused_30d"] += r["n"]
            u["last"] = max(u["last"] or 0, r["last"] or 0) or None
        for r in self.store.q("SELECT skill, count(*) n FROM jobs WHERE created>? GROUP BY skill", (now - 86400,)):
            out.setdefault(r["skill"], {"jobs_30d": 0, "failed_30d": 0, "refused_30d": 0, "last": None})["jobs_24h"] = r["n"]
        return out

    def listing(self, me: Identity) -> list[dict]:
        """Everyone sees the skills their roles include; the library rights see all of them with their definition."""
        full = self.kora.access.library(me, "view")
        own = self.kora.access.skills_for_roles(me.roles)
        usage = self._usage() if full else {}
        state = {r["name"]: r for r in self.store.q("SELECT * FROM skill_state")}
        active = {r["name"]: r for r in self.store.q("SELECT name, version, decided_by, decided FROM skill_versions WHERE status='active'")}
        open_ = {r["name"]: r for r in self.store.q("SELECT id, name, action, proposed_by, proposed FROM skill_versions WHERE status=?", (OPEN,))}
        catalog = gateway.BACKEND.catalog()
        out = []
        life = skilllife.view(self.kora) if full else {}      # 1.31: owner, last use, unused
        for s in sorted(self.kora.skills.values(), key=lambda s: s.name):
            if not full and s.name not in own:
                continue
            st = state.get(s.name) or {}
            row = {"name": s.name, "description": s.description, "model": self.cfg.shown(s.model), "permission": s.permission,
                   "paused": bool(st.get("paused")), "mine": s.name in own, **engine_mod.where(self.cfg, s.model)}
            if full:
                roles = sorted(r for r, spec in self.cfg.roles.items() if s.name in ((spec or {}).get("skills") or []))
                a = active.get(s.name) if s.name not in self.broken else None
                row |= {"not_for": s.not_for, "activity": s.activity, "precheck": s.precheck, "knowledge": list(s.knowledge),
                        "commands": [{"command": c, "level": (catalog.get(c) or {}).get("level", "?")} for c in s.gateway_commands],
                        "roles": roles, "scheduled": [e["cron"] for e in self.cfg.schedule or [] if e["skill"] == s.name],
                        "source": "library" if a else "file", "version": a["version"] if a else None,
                        "released_by": a["decided_by"] if a else None, "released": a["decided"] if a else None,
                        "in_file": s.name in self.files, "broken": self.broken.get(s.name),
                        "paused_by": st.get("paused_by") if st.get("paused") else None,
                        "paused_at": st.get("at") if st.get("paused") else None, "pause_note": st.get("note") if st.get("paused") else None,
                        "proposal": open_.get(s.name), "usage": usage.get(s.name) or {"jobs_30d": 0, "failed_30d": 0, "refused_30d": 0, "last": None},
                        "life": life.get(s.name)}
            out.append(row)
        if full:                                     # proposed skills that do not exist yet
            for name, p in sorted(open_.items()):
                if name not in self.kora.skills:
                    out.append({"name": name, "description": "(proposed, not released yet)", "model": None, "permission": None,
                                "paused": False, "mine": False, "source": "proposal", "roles": [], "commands": [], "scheduled": [],
                                "proposal": p, "usage": {"jobs_30d": 0, "failed_30d": 0, "refused_30d": 0, "last": None}})
        return out

    def one(self, name: str, me: Identity) -> dict:
        row = next((r for r in self.listing(me) if r["name"] == name), None)
        if row is None:
            raise LibraryError(f"no skill {name}", status=404)
        if self.kora.access.library(me, "view"):
            row["content"] = self.text(name)
            from . import skillbench
            row["bench"] = skillbench.last(self.kora, name)       # the numbers of the last model comparison, if any
            if row["bench"] and name in self.kora.skills:
                row["bench"]["stale"] = row["bench"].get("fingerprint") != skillbench.fingerprint(self.kora, self.kora.skills[name])
            if name in self.kora.skills:
                c = skillbench.cases_view(self.kora, self.kora.skills[name])
                row["bench_run"] = {**self.kora.bench.state(name, me.user), "cases": c["cases"], "cases_source": c["source"], "cases_open": c.get("open") or [],
                                    "cases_problem": c["problem"]}
            row["versions"] = self.store.q("SELECT id, version, action, status, proposed_by, proposed, decided_by, decided, note, reason "
                                           "FROM skill_versions WHERE name=? ORDER BY id DESC LIMIT 50", (name,))
        return row
