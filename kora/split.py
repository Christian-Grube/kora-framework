"""1.34: take one company of a group out of an installation, into an installation of its own.

    kora split --company north --name north --out /srv/kora-north [--with-history]

Several companies can share one installation: a role names the company in its scope (`scope: {company: south}`,
or `from-directory`), and a skill that only some of them may use lists them (`companies: [north]`). When a
company is sold or becomes a company of its own, this writes a project directory that it can run alone:

* kora.yaml, roles.yaml, skills, gateways and knowledge, without what belongs to another company only: roles
  fixed to another company, skills bound to others, the gateways and knowledge files only those skills used,
  scheduled tasks of skills that are not carried over;
* with --with-history a SQLite file (data/kora.db) with the conversations, jobs, drafts and audit entries of
  people of that company, its people in KORA's own sign-in (auth.mode local), and the skill library of the skills
  carried over. `kora db copy` moves it into PostgreSQL or HANA afterwards.

Never copied: secrets (they are sealed with the old installation's key: enter them again in the new one), sign-in
sessions, tokens and authenticator apps (people sign in and set them up again), systems docked in the dashboard,
token figures and the memory of scheduled runs. SPLIT.md in the target lists what was carried over, what was left
out and what to do next. The source installation is only read; take the company out of it afterwards by hand.
"""
from __future__ import annotations
import json, shutil
from pathlib import Path

import yaml

from . import store as st, skills as skills_mod

SKIP_TABLES = ("secrets", "local_sessions", "local_tokens", "local_devices", "local_state", "systems", "settings",
               "changes", "usage", "schedule_memory", "kora_leases", "kora_locks", "gateway_applied", "gateway_drafts",
               "turn_assertions", "skill_git")


def _company_of(scope) -> str | None:
    try:
        s = json.loads(scope) if isinstance(scope, str) else (scope or {})
    except ValueError:
        return None
    return s.get("company") if isinstance(s, dict) else None


def plan(cfg, company: str) -> dict:
    """What goes into the new installation. Reads only."""
    skills = skills_mod.load_all(cfg.skills_dir)
    keep = {n for n, s in skills.items() if not s.companies or company in s.companies}
    roles, dropped_roles = {}, []
    for name, spec in (cfg.roles or {}).items():
        spec = dict(spec or {})
        fixed = (spec.get("scope") or {}).get("company")
        if fixed not in (None, "from-directory", company):
            dropped_roles.append(name)
            continue
        if "skills" in spec:
            spec["skills"] = [s for s in spec.get("skills") or [] if s in keep]
        roles[name] = spec
    gateways = {c.split(".", 1)[0] for n in keep for c in skills[n].gateway_commands}
    knowledge = {k for n in keep for k in skills[n].knowledge}
    schedule = [(i, e) for i, e in enumerate(cfg.schedule or []) if e.get("skill") in keep]
    return {"company": company, "skills": sorted(keep), "left_skills": sorted(set(skills) - keep),
            "roles": roles, "left_roles": dropped_roles, "gateways": sorted(gateways), "knowledge": sorted(knowledge),
            "schedule": schedule, "left_schedule": len(cfg.schedule or []) - len(schedule), "skill_objs": skills}


def write(cfg, company: str, out: Path, with_history: bool = False, source=None, name: str | None = None) -> dict:
    out = Path(out)
    if out.exists() and any(out.iterdir()):
        raise RuntimeError(f"{out} is not empty")
    p = plan(cfg, company)
    out.mkdir(parents=True, exist_ok=True)
    home = cfg.home
    raw = yaml.safe_load((home / "kora.yaml").read_text()) or {}
    raw["installation"] = name or company           # its own name; the old one stays with the old installation
    raw["schedule"] = [e for _, e in p["schedule"]]
    if not raw["schedule"]:
        raw.pop("schedule")
    si = raw.get("scheduler_identity") or {}
    if (si.get("scope") or {}).get("company") not in (None, company):
        raise RuntimeError(f"scheduler_identity works for {si['scope']['company']}, not for {company}: set it first")
    head = f"# Taken out of the installation at {home} for the company {company} by kora split. See SPLIT.md.\n"
    (out / "kora.yaml").write_text(head + yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    rraw = yaml.safe_load((home / "roles.yaml").read_text()) if (home / "roles.yaml").exists() else {}
    rraw = rraw or {}
    rraw["roles"] = p["roles"]
    if isinstance(rraw.get("mapping"), dict):
        rraw["mapping"] = {g: [r for r in rs if r in p["roles"]] for g, rs in rraw["mapping"].items()}
        rraw["mapping"] = {g: rs for g, rs in rraw["mapping"].items() if rs}
    (out / "roles.yaml").write_text(head + yaml.safe_dump(rraw, sort_keys=False, allow_unicode=True))
    for n in p["skills"]:
        src = p["skill_objs"][n].path
        if src is not None:
            shutil.copytree(src.parent, out / "skills" / src.parent.name, ignore=shutil.ignore_patterns("__pycache__"))
    (out / "skills").mkdir(exist_ok=True)
    (out / "knowledge").mkdir(exist_ok=True)
    for k in p["knowledge"]:
        if (cfg.knowledge_dir / k).is_file():
            shutil.copy2(cfg.knowledge_dir / k, out / "knowledge" / k)
    gw_out, code, left_gw = out / "gateways", [], []
    gw_out.mkdir(exist_ok=True)
    if cfg.gateways_dir.exists():
        for f in sorted(cfg.gateways_dir.iterdir()):
            if f.suffix in (".yaml", ".yml") and not f.name.startswith("_"):
                name = (yaml.safe_load(f.read_text()) or {}).get("gateway")
                if name in p["gateways"]:
                    shutil.copy2(f, gw_out / f.name)
                else:
                    left_gw.append(f.name)
            elif f.suffix == ".py" and not f.name.startswith("_"):
                shutil.copy2(f, gw_out / f.name)      # code cannot be split by gateway: review it
                code.append(f.name)
    for extra in ("routing.yaml", "scope_tests.yaml"):
        if (home / extra).exists():
            shutil.copy2(home / extra, out / extra)
    counts = {}
    if with_history:
        (out / "data").mkdir(exist_ok=True)
        counts = history(source or st.Store(cfg.database), st.Store(out / "data" / "kora.db"), company, p)
    report = {**{k: v for k, v in p.items() if k not in ("skill_objs", "schedule")},
              "schedule": len(p["schedule"]), "left_gateways": left_gw, "gateway_code": code, "rows": counts}
    (out / "SPLIT.md").write_text(_report(report, home))
    return report


def history(src, dst, company: str, p: dict) -> dict:
    """Copy the rows of one company into an empty store. Ids are kept."""
    for table in st.TABLES:
        if table not in SKIP_TABLES and dst.one(f"SELECT count(*) n FROM {table}")["n"]:   # nosec B608: names from store.TABLES
            raise RuntimeError(f"target table {table} is not empty")
    conv = {r["id"] for r in src.q("SELECT id, scope FROM conversations") if _company_of(r["scope"]) == company}
    jobs = {r["id"] for r in src.q("SELECT id, scope, conversation FROM jobs")
            if _company_of(r["scope"]) == company or r["conversation"] in conv}
    appr = {r["id"] for r in src.q("SELECT id, job FROM approvals") if r["job"] in jobs}
    people = {r["user"] for r in src.q("SELECT id, user FROM conversations") if r["id"] in conv}
    users = []
    for r in src.q("SELECT name, attrs FROM local_users"):
        try:
            attrs = json.loads(r["attrs"] or "{}")
        except ValueError:
            attrs = {}
        if attrs.get("company") == company:
            users.append(r["name"])
    people |= set(users)
    keep = set(p["skills"])
    index = {old: new for new, (old, _) in enumerate(p["schedule"])}
    pick = {
        "conversations": lambda r: r["id"] in conv,
        "messages": lambda r: r["conversation"] in conv,
        "turns": lambda r: r["conversation"] in conv,
        "jobs": lambda r: r["id"] in jobs,
        "approvals": lambda r: r["id"] in appr,
        "approval_seen": lambda r: r["approval"] in appr,
        "audit": lambda r: r["job"] in jobs if r["job"] is not None else r["user"] in people,
        "schedule_state": lambda r: r["entry"] in index,
        "skill_versions": lambda r: r["name"] in keep,
        "skill_seen": lambda r: r["name"] in keep,
        "skill_state": lambda r: r["name"] in keep,
        "local_users": lambda r: r["name"] in users,
    }
    counts = {}
    for table, cols in st.TABLES.items():
        if table in SKIP_TABLES or table not in pick:
            continue
        names = [n for n, _ in cols]
        rows = [dict(r) for r in src.q(f"SELECT {','.join(names)} FROM {table} ORDER BY {names[0]}") if pick[table](r)]   # nosec B608: names from store.TABLES
        for r in rows:
            if table == "schedule_state":
                r["entry"] = index[r["entry"]]
            if table == "local_users":          # sealed with the old key; the person sets the app up again
                r.update(totp=None, totp_new=None, totp_on=0, totp_last=None, recovery=None, rc_used=0)
        ins = dst.d.sql(f"INSERT INTO {table}({','.join(names)}) VALUES({','.join('?' * len(names))})")   # nosec B608: names from store.TABLES
        with dst.tx():
            with dst._conn(True) as c:
                for r in rows:
                    dst.b.execute(c, ins, tuple(r[n] for n in names))
        counts[table] = len(rows)
    return counts


def _report(r: dict, home: Path) -> str:
    def items(xs):
        return ", ".join(xs) if xs else "none"
    lines = [f"# {r['company']}: taken out of {home}", "",
             "Written by `kora split`. The source installation was only read.", "",
             "## Carried over", "",
             f"- Skills: {items(r['skills'])}",
             f"- Roles: {items(list(r['roles']))}",
             f"- Gateways: {items(r['gateways'])}" + (f" (gateway code copied whole, review it: {items(r['gateway_code'])})" if r["gateway_code"] else ""),
             f"- Knowledge files: {items(r['knowledge'])}",
             f"- Scheduled tasks: {r['schedule']}"]
    if r["rows"]:
        lines.append("- History: " + ", ".join(f"{t} {n}" for t, n in r["rows"].items()))
    lines += ["", "## Left out", "",
              f"- Skills of other companies: {items(r['left_skills'])}",
              f"- Roles fixed to another company: {items(r['left_roles'])}",
              f"- Gateway files no skill here uses: {items(r['left_gateways'])}",
              f"- Scheduled tasks of skills left out: {r['left_schedule']}",
              "- Never copied: secrets, sign-in sessions, tokens, authenticator apps, systems docked in the dashboard, "
              "token figures, the memory of scheduled runs.", "",
              "## Next", "",
              "1. Give the new installation its own KORA_SECRET_KEY, database and address (`.env`).",
              "2. Enter the system secrets again (dashboard Connections, or the gateway's environment).",
              "3. Point the sign-in at the company's own directory, or keep `auth.mode: local`: people sign in with "
              "their password and set up their authenticator app again.",
              "4. `kora check`, `kora eval scope`, then start it. `kora db copy` moves data/kora.db into PostgreSQL or HANA.",
              "5. Take the company out of the old installation: its roles, its skills, its people.", ""]
    return "\n".join(lines)
