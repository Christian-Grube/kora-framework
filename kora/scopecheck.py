"""Data scope with technical users (1.30).

A system that sees the person who asked (principal propagation) checks that person's rights itself. A system
that sees only KORA's technical user trusts KORA to narrow every call to the person's data scope, and that
narrowing is a line of configuration: "{scope.region}" in a query, a `fixed:` value of an MCP tool, a filter in
a Python gateway. A line that is missing is a leak nobody sees. This module makes it visible:

- `identity(gw)`: does the system see the person, or KORA's technical user?
- `requirements(cfg, skills)`: every command a role with a data scope can reach through a technical user must
  filter by each of the role's scope keys. YAML gateways are read: the key must appear as {scope.key} in the
  command. A Python gateway says which keys its code filters by (Gateway(..., scope=["region"])); KORA cannot
  read its code, so the scope tests below are what shows it works.
- Scope tests (scope_tests.yaml next to roles.yaml): a read command, run as a person with a scope, and texts
  that must never be in its answer. `kora eval scope` runs them against the real systems, read-only, and ends
  with exit code 1 when a test fails or a requirement is not met; `scope_check: strict` in kora.yaml refuses
  to start with an unmet requirement.
"""
from __future__ import annotations
import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

TEST_KEYS = {"name", "command", "args", "as", "never", "expect"}
AS_KEYS = {"user", "roles", "scope"}


def identity(gw) -> str:
    """person: the system sees who asked and checks the rights itself. technical: it sees KORA."""
    spec = getattr(gw, "spec", None)
    if isinstance(spec, dict):
        a = spec.get("auth") or {}
        if a.get("type") == "on_behalf_of":
            return "person"
        if a.get("type") == "btp_destination" and a.get("principal_propagation", True) is not False:
            return "person"
        return "technical"
    return getattr(gw, "identity", "technical") or "technical"


def filters(gw, command: str) -> set | None:
    """The scope keys a command narrows its calls by. None: a Python gateway that declares nothing."""
    spec = getattr(gw, "spec", None)
    if isinstance(spec, dict):
        part = (spec.get("commands") or spec.get("tools") or {}).get(command) or {}
        if not isinstance(part, dict):
            return set()
        text = json.dumps({k: part.get(k) for k in ("path", "query", "body", "fixed", "headers")}, default=str)
        keys, i = set(), 0
        while True:
            i = text.find("{scope.", i)
            if i < 0:
                return keys
            j = text.find("}", i)
            keys.add(text[i + 7:j])
            i = j
    declared = getattr(gw, "scope_keys", None)
    return None if declared is None else set(declared)


@dataclass
class Finding:
    gateway: str
    command: str
    skill: str
    role: str
    keys: list
    undeclared: bool = False

    def text(self) -> str:
        if self.undeclared:
            return (f"{self.gateway}.{self.command} signs in as a technical user and its gateway does not say which "
                    f"scope keys it filters by; role {self.role} reaches it through skill {self.skill} with the scope "
                    f"{', '.join(self.keys)}. Declare Gateway(..., scope=[...]) and add a scope test")
        return (f"{self.gateway}.{self.command} signs in as a technical user and does not filter by "
                f"{', '.join('scope.' + k for k in self.keys)}, which role {self.role} sets for skill {self.skill}: "
                "that role would see every value")


def requirements(cfg, skills: dict, registry: dict | None = None) -> list[Finding]:
    from . import gateway as gw_mod
    reg = gw_mod.REGISTRY if registry is None else registry
    out, seen = [], set()
    for role, spec in (cfg.roles or {}).items():
        keys = sorted(((spec or {}).get("scope") or {}).keys())
        if not keys:
            continue
        for sname in (spec or {}).get("skills") or []:
            s = skills.get(sname)
            for full in (s.gateway_commands if s else []):
                gname, _, cname = full.partition(".")
                gw = reg.get(gname)
                if gw is None or cname not in gw.commands or identity(gw) == "person":
                    continue
                have = filters(gw, cname)
                missing = keys if have is None else [k for k in keys if k not in have]
                if missing and (full, role) not in seen:
                    seen.add((full, role))
                    out.append(Finding(gname, cname, sname, role, missing, undeclared=have is None))
    return out


# ------------------------------------------------------------------ scope tests
@dataclass
class Test:
    name: str
    command: str
    args: dict
    user: str
    roles: list
    scope: dict
    never: list
    expect: list = field(default_factory=list)


def load_tests(home: Path) -> list[Test]:
    p = Path(home) / "scope_tests.yaml"
    if not p.is_file():
        return []
    try:
        raw = yaml.safe_load(p.read_text()) or []
    except yaml.YAMLError:
        raise ValueError("scope_tests.yaml: not valid YAML") from None
    if not isinstance(raw, list):
        raise ValueError("scope_tests.yaml: must be a list of tests")
    out = []
    for i, t in enumerate(raw):
        at = f"scope_tests.yaml[{i}]"
        if not isinstance(t, dict) or set(t) - TEST_KEYS:
            raise ValueError(f"{at}: a test has {', '.join(sorted(TEST_KEYS))}")
        who = t.get("as") or {}
        if not isinstance(who, dict) or set(who) - AS_KEYS or not who.get("roles") or not isinstance(who.get("scope"), dict) or not who["scope"]:
            raise ValueError(f"{at}: as needs roles and a scope, e.g. {{roles: [finance-west], scope: {{region: west}}}}")
        never = t.get("never") or []
        if not isinstance(never, list) or not never or not all(isinstance(x, str) and x for x in never):
            raise ValueError(f"{at}: never must list texts that must not appear in the answer")
        expect = t.get("expect") or []
        if not isinstance(expect, list) or not all(isinstance(x, str) for x in expect):
            raise ValueError(f"{at}: expect must be a list of texts")
        if not isinstance(t.get("command"), str) or "." not in t["command"]:
            raise ValueError(f"{at}: command must name a gateway command")
        out.append(Test(str(t.get("name") or t["command"]), t["command"], dict(t.get("args") or {}),
                        str(who.get("user") or "scope-test"), list(who["roles"]), dict(who["scope"]), never, expect))
    return out


def run_tests(kora) -> dict:
    """Run the scope tests through the gateway backend, as the person each names. Read commands only."""
    from . import gateway
    tests = load_tests(kora.cfg.home)
    results = []
    for t in tests:
        r = {"name": t.name, "command": t.command}
        try:
            spec = gateway.command_spec(t.command)
        except KeyError:
            results.append({**r, "ok": False, "found": "no such command"})
            continue
        if spec["level"] != "read":
            results.append({**r, "ok": False, "found": f"a command of level {spec['level']}; scope tests run read commands only"})
            continue
        claims = {"job": 0, "user": t.user, "roles": t.roles, "scope": t.scope, "skill": "(scope test)",
                  "commands": [t.command], "levels": ["read"]}
        args = {k: v for k, v in t.args.items() if k in set(spec.get("accepts") or [])}
        try:
            answer = json.dumps(gateway.BACKEND.call(claims, t.command, args, kora.store), default=str, ensure_ascii=False)
        except Exception as e:
            results.append({**r, "ok": False, "found": f"the call failed: {type(e).__name__}"})
            continue
        leaked = [x for x in t.never if x in answer]
        absent = [x for x in t.expect if x not in answer]
        results.append({**r, "ok": not leaked and not absent,
                        "found": ("answer holds what it must not: " + ", ".join(leaked) if leaked else "")
                                 + ("; " if leaked and absent else "")
                                 + ("answer lacks: " + ", ".join(absent) if absent else "") or "nothing outside the scope"})
    from . import gateway as gw_mod
    local = gw_mod.BACKEND.kind == "local"
    reqs = requirements(kora.cfg, kora.skills) if local else []
    tested = {t.command for t in tests}
    untested = sorted({f"{f.gateway}.{f.command}" for f in reqs if f.undeclared} |
                      {c for c in scoped_commands(kora.cfg, kora.skills) if c not in tested})
    return {"tests": results, "requirements": [f.text() for f in reqs], "untested": untested,
            "checked_here": local, "ok": all(x["ok"] for x in results) and not reqs}


def scoped_commands(cfg, skills: dict) -> set:
    """Read commands that a role with a data scope reaches through a technical user."""
    from . import gateway as gw_mod
    out = set()
    for role, spec in (cfg.roles or {}).items():
        if not ((spec or {}).get("scope") or {}):
            continue
        for sname in (spec or {}).get("skills") or []:
            s = skills.get(sname)
            for full in (s.gateway_commands if s else []):
                gname, _, cname = full.partition(".")
                gw = gw_mod.REGISTRY.get(gname)
                if gw and cname in gw.commands and gw.commands[cname].level == "read" and identity(gw) == "technical":
                    out.add(full)
    return out


def view(cfg, skills: dict) -> dict:
    """Per gateway, for the connections view: who the system sees, the scope keys per command, tests."""
    from . import gateway as gw_mod
    tests = {}
    try:
        for t in load_tests(cfg.home):
            tests[t.command] = tests.get(t.command, 0) + 1
    except ValueError:
        pass
    out = {}
    for name, gw in gw_mod.REGISTRY.items():
        out[name] = {"identity": identity(gw),
                     "scope": {c: (sorted(k) if k is not None else None) for c in gw.commands for k in [filters(gw, c)]},
                     "tests": {c: n for c, n in tests.items() if c.partition(".")[0] == name}}
    return out


def table(r: dict) -> str:
    lines = []
    for t in r["tests"]:
        lines.append(f"{'ok  ' if t['ok'] else 'FAIL'}  {t['name']}  ({t['command']}): {t['found']}")
    for x in r["requirements"]:
        lines.append(f"MISSING  {x}")
    for c in r["untested"]:
        lines.append(f"untested  {c}: a role with a data scope reads it through a technical user and no scope test covers it")
    if not r["checked_here"]:
        lines.append("gateways run in the gateway service; the requirements are checked there (kora eval scope)")
    n = len(r["tests"])
    lines.append(f"\nscope: {sum(1 for t in r['tests'] if t['ok'])} of {n} tests passed, {len(r['requirements'])} requirement(s) not met")
    return "\n".join(lines)
