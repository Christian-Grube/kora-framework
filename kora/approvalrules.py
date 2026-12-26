"""Approval rules (1.28): the operator decides that some drafts need no person.

A draft waits for a person. Where many similar drafts come in, people stop reading them and approve whatever
comes (approval fatigue). A rule in kora.yaml lets the harmless ones through, so that people look at the rest:

    approvals:
      rules:
        - name: short replies to customers we know
          command: mailbox.reply.draft
          when:
            recipient: {domain: [pixelarcade.example, bayside.example]}
            body: {max_length: 1200}
          max_per_day: 20

KORA checks a rule against the content of the draft as the gateway built it, outside the model; the model
cannot see or change the rule. A rule never approves a draft from a job that read manipulated content, a draft
that carries a warning, or more drafts than max_per_day in 24 hours. Every decision of a rule is audited like
a person's, as decided by "rule:<name>"."""
from __future__ import annotations
import re
import threading
import time
from dataclasses import dataclass, field

RULE_KEYS = {"name", "command", "when", "max_per_day", "skills"}
CONDITIONS = {"max", "min", "max_length", "in", "domain", "matches"}
MAX_RULES = 50
DAY = 86400
ADDRESS = re.compile(r"[A-Za-z0-9._%+'-]{1,64}@([A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63})+)")
COMMAND = re.compile(r"[a-z0-9_-]+\.[A-Za-z0-9_.-]+")
DECIDER = "rule:"


@dataclass
class Rule:
    name: str
    command: str
    when: dict
    max_per_day: int = 20
    skills: list = field(default_factory=list)

    @property
    def decider(self) -> str:
        return DECIDER + self.name

    def fits(self, payload) -> str | None:
        """None if the payload meets every condition, else why not (no content in the reason)."""
        if not isinstance(payload, dict):
            return "the draft has no fields"
        for path, cond in self.when.items():
            ok, value = _get(payload, path)
            if not ok:
                return f"{path} is missing"
            why = _check(value, cond)
            if why:
                return f"{path} {why}"
        return None


def _get(payload: dict, path: str):
    v = payload
    for part in path.split("."):
        if isinstance(v, dict) and part in v:
            v = v[part]
        elif isinstance(v, list) and part.isdigit() and int(part) < len(v):
            v = v[int(part)]
        else:
            return False, None
    return True, v


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check(v, cond: dict) -> str | None:
    if "max" in cond and not (_number(v) and v <= cond["max"]):
        return "is above the limit or not a number"
    if "min" in cond and not (_number(v) and v >= cond["min"]):
        return "is below the limit or not a number"
    if "max_length" in cond and not (isinstance(v, (str, list)) and len(v) <= cond["max_length"]):
        return "is too long"
    if "in" in cond and not (isinstance(v, (str, int, float)) and not isinstance(v, bool) and v in cond["in"]):
        return "is not one of the allowed values"
    if "domain" in cond:
        # exactly one address, nothing around it: "a@evil.example, b@ours.example" and "b@ours.example.evil" do not fit
        m = ADDRESS.fullmatch(v.strip()) if isinstance(v, str) else None
        if not m or m.group(1).lower() not in cond["domain"]:
            return "is not one address of an allowed domain"
    if "matches" in cond and not (isinstance(v, str) and re.fullmatch(cond["matches"], v)):
        return "does not match"
    return None


def parse(raw, where: str = "kora.yaml: approvals.rules") -> list[Rule]:
    """Rules from kora.yaml. Raises ValueError with a clear message."""
    if raw in (None, []):
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{where} must be a list of rules")
    if len(raw) > MAX_RULES:
        raise ValueError(f"{where}: at most {MAX_RULES} rules")
    out, names = [], set()
    for i, r in enumerate(raw):
        at = f"{where}[{i}]"
        if not isinstance(r, dict):
            raise ValueError(f"{at} must be a mapping with name, command and when")
        unknown = set(r) - RULE_KEYS
        if unknown:
            raise ValueError(f"{at}: unknown key(s) {', '.join(sorted(unknown))}; allowed: {', '.join(sorted(RULE_KEYS))}")
        name = r.get("name")
        if not isinstance(name, str) or not name.strip() or len(name) > 60:
            raise ValueError(f"{at}: name must be a text of at most 60 characters")
        if name in names:
            raise ValueError(f"{at}: the name {name!r} is used twice")
        names.add(name)
        cmd = r.get("command")
        if not isinstance(cmd, str) or not COMMAND.fullmatch(cmd):
            raise ValueError(f"{at}: command must name a gateway command, such as mailbox.reply.draft")
        when = r.get("when")
        if not isinstance(when, dict) or not when:
            raise ValueError(f"{at}: when must name at least one field of the draft and its condition; "
                             "a command that needs no person at all is a command of level act")
        clean = {}
        for path, cond in when.items():
            if not isinstance(path, str) or not re.fullmatch(r"[A-Za-z0-9_]+(\.[A-Za-z0-9_]+)*", path):
                raise ValueError(f"{at}: {path!r} is not a field name (fields of the draft, nested with dots)")
            if not isinstance(cond, dict) or not cond or set(cond) - CONDITIONS:
                raise ValueError(f"{at}: the condition of {path} must use {', '.join(sorted(CONDITIONS))}")
            c = dict(cond)
            for k in ("max", "min"):
                if k in c and not _number(c[k]):
                    raise ValueError(f"{at}: {path}.{k} must be a number")
            if "max_length" in c and not (isinstance(c["max_length"], int) and not isinstance(c["max_length"], bool) and c["max_length"] >= 0):
                raise ValueError(f"{at}: {path}.max_length must be a whole number")
            if "in" in c and not (isinstance(c["in"], list) and c["in"]):
                raise ValueError(f"{at}: {path}.in must be a list of allowed values")
            if "domain" in c:
                d = c["domain"]
                if not (isinstance(d, list) and d and all(isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", x) for x in d)):
                    raise ValueError(f"{at}: {path}.domain must be a list of domains, such as [example.com]")
                c["domain"] = [x.lower() for x in d]
            if "matches" in c:
                if not isinstance(c["matches"], str) or len(c["matches"]) > 200:
                    raise ValueError(f"{at}: {path}.matches must be a regular expression of at most 200 characters")
                try:
                    re.compile(c["matches"])
                except re.error as e:
                    raise ValueError(f"{at}: {path}.matches is not a regular expression: {e}") from None
            clean[path] = c
        per_day = r.get("max_per_day", 20)
        if not isinstance(per_day, int) or isinstance(per_day, bool) or not 1 <= per_day <= 10000:
            raise ValueError(f"{at}: max_per_day must be a whole number from 1 to 10000")
        skills = r.get("skills") or []
        if not isinstance(skills, list) or not all(isinstance(s, str) for s in skills):
            raise ValueError(f"{at}: skills must be a list of skill names")
        out.append(Rule(name.strip(), cmd, clean, per_day, list(skills)))
    return out


class Rules:
    """The rules of this installation. One lock per process keeps max_per_day; with several instances a rule
    can let one draft more through per instance at the same moment."""

    def __init__(self, rules: list[Rule] | None = None):
        self.rules = list(rules or [])
        self._lock = threading.Lock()

    @classmethod
    def from_config(cls, approvals: dict | None) -> "Rules":
        return cls(parse((approvals or {}).get("rules")))

    def for_command(self, full: str) -> list[Rule]:
        return [r for r in self.rules if r.command == full]

    def pick(self, store, approval: dict, job: dict, skill: str) -> tuple[Rule | None, str | None]:
        """The rule that approves this draft, or (None, why none did). (None, None): no rule for its command."""
        full = f"{approval['gateway']}.{approval['command']}"
        mine = [r for r in self.for_command(full) if not r.skills or skill in r.skills]
        if not mine:
            return None, None
        if job.get("flags"):
            return None, "the job read content that looks manipulated"
        if approval.get("warning"):
            return None, "the draft carries a warning"
        why = None
        for r in mine:
            why = r.fits(approval.get("payload"))
            if why is None:
                n = (store.one("SELECT count(*) n FROM approvals WHERE decided_by=? AND decided>?",
                               (r.decider, time.time() - DAY)) or {}).get("n") or 0
                if n >= r.max_per_day:
                    why = f"rule {r.name!r} approved {n} drafts in 24 hours, its limit"
                    continue
                return r, None
        return None, why

    def lock(self):
        return self._lock

    def view(self) -> list[dict]:
        return [{"name": r.name, "command": r.command, "fields": sorted(r.when), "max_per_day": r.max_per_day,
                 "skills": r.skills} for r in self.rules]
