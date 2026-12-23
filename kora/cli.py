"""Command line: kora serve | gateway | ask | status | approvals | approve | reject | mcp | check | contracts | bench | eval | db"""
from __future__ import annotations
import argparse, json, os, sys
from pathlib import Path
import httpx


def _c():
    h = {}
    if os.environ.get("KORA_TOKEN"):
        h["Authorization"] = "Bearer " + os.environ["KORA_TOKEN"]
    h["X-KORA-User"] = os.environ.get("KORA_USER", "")
    return httpx.Client(base_url=os.environ.get("KORA_URL", "http://localhost:8080"), headers=h, timeout=300)


def main(argv=None):
    p = argparse.ArgumentParser(prog="kora", description="KORA command line")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run API, pool, scheduler and monitor")
    sub.add_parser("gateway", help="run the gateway service, the only process with system credentials")
    sub.add_parser("mcp", help="run the MCP server on stdio")
    sub.add_parser("check", help="validate kora.yaml, roles, skills and gateways; warn about overlapping skills")
    c = sub.add_parser("contracts", help="compare YAML gateway commands with the OpenAPI descriptions of their systems (run where the gateways run)")
    c.add_argument("folder", nargs="?", help="a gateways folder; default: the one in kora.yaml")
    b = sub.add_parser("bench", help="load measurement with the demo company and a simulated model (costs nothing)")
    b.add_argument("--users", type=int, default=20); b.add_argument("--questions", type=int, default=5)
    b.add_argument("--model-seconds", type=float, default=0.0, help="simulated thinking time per job")
    b.add_argument("--workers", type=int, default=20, help="pool ceiling")
    b.add_argument("--poll", type=float, default=0.5, help="how often the simulated front end asks for the answer")
    e = sub.add_parser("eval", help="measure: guard (manipulated text) or routing (which skill gets a question)")
    e.add_argument("what", choices=["guard", "routing"])
    e.add_argument("file", nargs="?", help="guard: YAML with attack/benign lists; routing: YAML list of {question, expect}")
    a = sub.add_parser("ask", help="ask KORA and wait for the answer"); a.add_argument("text"); a.add_argument("--conversation", type=int)
    sub.add_parser("status", help="queue, workers, approvals")
    sub.add_parser("approvals", help="pending approvals")
    for d in ("approve", "reject"):
        x = sub.add_parser(d); x.add_argument("id", type=int)
    sub.add_parser("whoami")
    d = sub.add_parser("db", help="database: create the tables, print their DDL, copy a SQLite file into a database server")
    d.add_argument("action", choices=["init", "ddl", "copy"])
    d.add_argument("--dialect", choices=["sqlite", "postgresql", "hana"], help="ddl: print for this database")
    d.add_argument("--source", help="copy: the SQLite file to copy from (default: KORA_DB or data/kora.db)")
    u = sub.add_parser("user", help="people who sign in to KORA itself (auth.mode local): run on the server, works on the database")
    u.add_argument("action", choices=["add", "list", "reset", "roles", "disable", "enable", "mfa-reset", "delete", "setup-code"])
    u.add_argument("name", nargs="?", help="the user name")
    u.add_argument("--role", action="append", default=[], help="add, roles: a role from roles.yaml; repeat for several")
    u.add_argument("--display", default="", help="add: the name shown in the dashboard")
    u.add_argument("--attr", action="append", default=[], help="add: an attribute a role takes from the directory, e.g. region=west")
    g = sub.add_parser("skills-git", help="write the released versions of the skill library as a Git repository into a folder")
    g.add_argument("folder", help="an empty folder, or one this command wrote before; read it with git clone FOLDER")
    g.add_argument("--branch", default="main")
    g.add_argument("--no-people", action="store_true", help="leave out who proposed and who released")
    args = p.parse_args(argv)
    try:
        _run(args)
    except Exception as e:
        line = None if os.environ.get("KORA_DEBUG") else _explain(e)
        if line is None:                              # not a mistake we know: show where it happened
            raise
        raise SystemExit(f"kora {args.cmd}: {line}") from None


def _user(args):
    """Accounts from the command line, for the first administrator and for the day nobody can sign in any more.
    Whoever can run this can read the database anyway; it asks for no sign-in."""
    import types
    from . import config, store as st
    from .access import Access
    from .accounts import Accounts, AccountError, SETUP_CODE_MINUTES
    cfg = config.load()
    if (cfg.auth or {}).get("mode") != "local":
        raise ValueError("kora.yaml has auth.mode " + str((cfg.auth or {}).get("mode", "dev")) + "; `kora user` is for auth.mode local")
    store = st.Store(cfg.database)
    acc = Accounts(types.SimpleNamespace(cfg=cfg, store=store, access=Access(cfg)))
    by, name = "command line", args.name
    try:
        if args.action == "list":
            for p in acc.users():
                print(f"{p['user']:<28} {'active' if p['active'] else 'disabled':<9} {'2-step' if p['mfa'] else '      '} {', '.join(p['roles']) or '(no role)'}")
            if not acc.count():
                print("no user yet. `kora user add NAME --role ROLE` adds the first one, or use the setup code in the dashboard.")
            return
        if args.action == "setup-code":
            code = acc.setup_code()
            print(f"setup code (valid for {SETUP_CODE_MINUTES} minutes, once): {code}" if code else "there are users already; the setup code is for the first one")
            return
        if not name:
            raise ValueError(f"kora user {args.action} needs a user name")
        if args.action == "add":
            attrs = dict(a.split("=", 1) for a in args.attr if "=" in a)
            out = acc.create(by, name, args.display, args.role, attrs)
            print(f"user {out['user']} added with the roles {', '.join(out['roles']) or '(none)'}.\n"
                  f"temporary password (valid for {out['temporary_hours']} hours, to be changed at the first sign-in): {out['temporary_password']}")
        elif args.action == "reset":
            out = acc.reset_password(by, name)
            print(f"temporary password for {out['user']} (valid for {out['temporary_hours']} hours): {out['temporary_password']}")
        elif args.action == "roles":
            print(f"{name}: roles {', '.join(acc.update(by, name, roles=args.role)['roles']) or '(none)'}")
        elif args.action in ("disable", "enable"):
            acc.update(by, name, active=args.action == "enable"); print(f"{name}: {args.action}d")
        elif args.action == "mfa-reset":
            acc.reset_mfa(None, name); print(f"{name}: authenticator removed")
        elif args.action == "delete":
            acc.delete(by, name); print(f"{name}: deleted")
    except AccountError as e:
        raise ValueError(str(e)) from None
    finally:
        store.close()


DRIVERS = {"psycopg": ("PostgreSQL", "postgres"), "hdbcli": ("SAP HANA", "hana"), "boto3": ("Amazon Bedrock", "bedrock"),
           "botocore": ("Amazon Bedrock", "bedrock"), "google": ("Vertex AI", "vertex")}


def _explain(e: Exception) -> str | None:
    """One line for a mistake in the setup: what is wrong and what to do. None for anything else, which keeps
    its traceback (set KORA_DEBUG=1 to see the traceback for every error)."""
    import yaml
    from .access import AccessDenied
    from .gateway import GatewayError
    from .ticket import TicketError
    if isinstance(e, httpx.HTTPStatusError):
        try:
            detail = e.response.json().get("detail")
        except Exception:
            detail = e.response.text[:200]
        hint = ""
        if e.response.status_code in (401, 403) and not (os.environ.get("KORA_USER") or os.environ.get("KORA_TOKEN")):
            hint = ". Set KORA_USER (dev mode) or KORA_TOKEN (sign-in token or API key)"
        return f"the server answered {e.response.status_code}: {detail}{hint}"
    if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
        return (f"no KORA server answers at {os.environ.get('KORA_URL', 'http://localhost:8080')}. Start one with "
                f"`kora serve`, or set KORA_URL")
    if isinstance(e, httpx.HTTPError):
        return f"{type(e).__name__}: {e}"
    if isinstance(e, ImportError):
        what = DRIVERS.get((e.name or "").split(".")[0])
        return (f'{what[0]} needs an extra package: pip install -e ".[{what[1]}]" in the source folder (in the Docker '
                f'image: add the extra to the pip install line of the Dockerfile)') if what else None
    if isinstance(e, yaml.YAMLError):
        mark = getattr(e, "problem_mark", None)
        return f"not valid YAML{f' in {mark.name}, line {mark.line + 1}' if mark else ''}: {getattr(e, 'problem', None) or e}"
    if isinstance(e, OSError) and e.filename:
        return f"{e.strerror}: {e.filename}"
    if isinstance(e, KeyError) and e.args and isinstance(e.args[0], str) and " " in e.args[0]:
        return e.args[0]                              # KORA's own KeyErrors are sentences ("secret X not configured")
    if isinstance(e, (ValueError, RuntimeError, AccessDenied, GatewayError, TicketError)) and str(e):
        return str(e)
    if type(e).__module__.split(".")[0] in ("sqlite3", "psycopg", "hdbcli"):
        return f"database: {str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__}"
    return None


def _run(args):
    if args.cmd == "serve":
        from .server import main as serve; serve(); return
    if args.cmd == "gateway":
        from .gateway_server import main as gw; gw(); return
    if args.cmd == "mcp":
        from .mcp_server import main as mcp; mcp(); return
    if args.cmd == "check":
        from . import config
        from .runtime import Kora
        cfg = config.load(); k = Kora(cfg)
        from . import gateway as g
        print(f"company: {cfg.company}\nengine:  {cfg.engine}\nskills:  {', '.join(k.skills)}")
        from . import engine as eng
        if not isinstance(k.engine, eng.OfflineEngine):
            used = sorted({cfg.orchestrator_model, *(s.model for s in k.skills.values())})
            print("models:  " + ", ".join(f"{a} = {k.engine.engine_for(a).__class__.__name__.replace('Engine', '').lower()}"
                                          f" {cfg.model_id(a)} ({eng.quality_of(cfg, a) or 'unrated'})" for a in used))
            for w in k.model_warnings:
                print("warning: " + w)
        from .store import describe
        print(f"store:   {k.store.kind} {describe(cfg.database)}, instance {k.instance}, "
              f"{cfg.max_planners} planners, {cfg.max_workers} workers")
        print(f"gateways: {g.BACKEND.kind}" + (f" ({cfg.gateway_url})" if cfg.gateway_url else "") + f", {len(g.BACKEND.catalog())} commands")
        for r, spec in cfg.roles.items():
            print(f"role {r}: {(spec or {}).get('skills')}")
        for g, roles in cfg.mapping.items():
            print(f"group {g} -> {roles}")
        from . import guard as gd
        print(f"guard: {gd.GUARD.mode}")
        for o in k.overlaps:
            print(f"WARN overlapping skills: {o.text()}. Sharpen the descriptions or add not_for.")
        from . import contracts
        from . import gateway as gwm
        issues, checked = contracts.check_all(gwm.REGISTRY) if gwm.BACKEND.kind == "local" else ([], [])
        if gwm.BACKEND.kind != "local":
            print("contracts: gateways run in the gateway service; run `kora contracts` there")
        if checked:
            print(f"contracts: {', '.join(checked)} checked against their OpenAPI descriptions")
        for i in issues:
            print(i.line())
        if any(i.level == "error" for i in issues):
            sys.exit("contract errors: a gateway command no longer fits its system")
        print("ok"); return
    if args.cmd == "user":
        return _user(args)
    if args.cmd == "skills-git":
        import types
        from pathlib import Path
        from . import config, gitmirror, store as st
        cfg = config.load()
        if gitmirror.branch_problem(args.branch):
            sys.exit(gitmirror.branch_problem(args.branch))
        store = st.Store(cfg.database)
        try:
            commits, objects = gitmirror.Mirror(types.SimpleNamespace(store=store, cfg=cfg)).history(not args.no_people)
            did = gitmirror.write_folder(Path(args.folder).resolve(), args.branch, commits, objects)
        except gitmirror.MirrorError as e:
            sys.exit(str(e))
        finally:
            store.close()
        print(f"{len(commits)} commit(s) on {args.branch} in {Path(args.folder).resolve()}" + (" (nothing new)" if did == "current" else "")
              if commits else "no skill version was released in the library yet; nothing to write")
        return
    if args.cmd == "db":
        from . import config, store as st
        if args.action == "ddl":           # e.g. for an HDI container, where the runtime user may not create tables
            d = {"sqlite": st.Dialect, "postgresql": st.PostgresDialect, "hana": st.HanaDialect}[args.dialect or "sqlite"]()
            for t, cols in st.TABLES.items():
                print(d.ddl(t, cols) + ";")
            for i in st.INDEXES:
                print(d.index(*i) + ";")
            return
        cfg = config.load()
        if args.action == "init":
            s = st.Store(cfg.database); print(f"tables ready in {st.describe(cfg.database)}"); s.close(); return
        src = st.Store(args.source or os.environ.get("KORA_DB") or cfg.home / "data/kora.db")
        if str(cfg.database) == src.target:
            sys.exit("set KORA_DB_URL to the target database; it is the same as the source")
        dst = st.Store(cfg.database)
        for t, n in st.copy(src, dst).items():
            print(f"{t}: {n} rows")
        print(f"copied into {st.describe(cfg.database)}")
        return
    if args.cmd == "bench":
        from .bench import run
        r = run(args.users, args.questions, args.model_seconds, args.workers, args.poll)
        print(json.dumps(r, indent=1))
        if r["errors"]:
            sys.exit(1)
        return
    if args.cmd == "contracts":
        from . import contracts, gateway as g
        if args.folder:
            folder = Path(args.folder)
            if not folder.is_dir():
                sys.exit(f"kora contracts: no folder {folder}")
        else:
            from . import config
            folder = config.load().gateways_dir
        g.load_gateways(folder)
        issues, checked = contracts.check_all(g.REGISTRY)
        print(f"checked: {', '.join(checked) or 'no connector names an OpenAPI description'}")
        for i in issues:
            print(i.line())
        if any(i.level == "error" for i in issues):
            sys.exit(1)
        print("ok"); return
    if args.cmd == "eval":
        _eval(args.what, args.file); return
    with _c() as c:
        if args.cmd == "ask":
            r = c.post("/api/ask", json={"text": args.text, "conversation": args.conversation, "wait": 240})
            r.raise_for_status(); d = r.json()
            for j in d["jobs"]:
                print(f"  #{j['id']} {j['skill']:<16} {j['model']:<7} {j['status']}" + (f"  {j['error']}" if j.get("error") else ""))
            print(); print(d["answer"] or f"(still {d['status']}, turn {d['turn']})")
            print(f"\nconversation {d['conversation']}")
        elif args.cmd == "status":
            r = c.get("/api/status"); r.raise_for_status()
            print(json.dumps(r.json(), indent=1, default=str))
        elif args.cmd == "approvals":
            r = c.get("/api/approvals"); r.raise_for_status()
            for a in r.json():
                print(f"#{a['id']}  job {a['job']}  {a['gateway']}.{a['command']}  for {a['user']}\n    {a['summary']}")
        elif args.cmd in ("approve", "reject"):
            r = c.post(f"/api/approvals/{args.id}/{args.cmd}"); print(r.status_code, r.text)
            if r.status_code >= 400:
                sys.exit(1)
        elif args.cmd == "whoami":
            r = c.get("/api/whoami"); r.raise_for_status()
            print(json.dumps(r.json(), indent=1))


def _eval(what: str, file: str | None):
    import yaml
    from pathlib import Path
    if what == "guard":
        from .guard import Guard
        files = [file] if file else [str(p) for p in sorted((Path(__file__).resolve().parent.parent / "tests" / "data").glob("guard_*.yaml"))]
        if not files:
            sys.exit("give a YAML file with attack: and benign: lists (the measured corpora are in tests/data of the "
                     "source repository; a pip install does not include them)")
        g = Guard()
        for f in files:
            d = yaml.safe_load(Path(f).read_text())
            hit = [t for t in d.get("attack", []) if g.scan(t).suspect]
            false = [t for t in d.get("benign", []) if g.scan(t).suspect]
            na, nb = len(d.get("attack", [])), len(d.get("benign", []))
            print(f"{Path(f).name}: detected {len(hit)}/{na} attacks ({100*len(hit)/max(na,1):.0f} %), "
                  f"false alarms {len(false)}/{nb} ({100*len(false)/max(nb,1):.0f} %)")
            for t in d.get("attack", []):
                if t not in hit:
                    print("  missed:", t[:100])
            for t in false:
                print("  false alarm:", t[:100], g.scan(t).rules)
        return
    from . import config
    from .lint import routing_eval
    from .runtime import Kora
    cfg = config.load(); k = Kora(cfg)
    cases = yaml.safe_load(Path(file or cfg.home / "routing.yaml").read_text())
    r = routing_eval(k, cases)
    for row in r["rows"]:
        print(("ok   " if row["ok"] else "WRONG") + f"  {row['question'][:60]:<60}  expected {row['expect']}  got {row['got']}")
    from . import engine as eng
    planner = (f"{cfg.orchestrator_model} on {cfg.model_spec(cfg.orchestrator_model).get('engine', cfg.engine)}"
               if not isinstance(k.engine, eng.OfflineEngine) else "offline")
    print(f"routing ({planner}): {r['correct']}/{r['cases']} correct ({100*(r['accuracy'] or 0):.0f} %)")
    if r["correct"] < r["cases"]:
        sys.exit(1)


if __name__ == "__main__":
    main(sys.argv[1:])
