"""The keys KORA knows in its configuration files, and the checks that tie the files together.

A mistyped key must never switch a safeguard off without a word: `levl: draft` would leave a command at the
default level `read`, `aprover: true` would give nobody the right to approve. So an unknown key stops the start
(`kora check`, `kora serve`, `kora gateway`) with the file, the key and the nearest known key.
"""
from __future__ import annotations
import difflib, re

KORA = {"company", "installation", "engine", "models", "orchestrator_model", "pool", "auth", "dev_users", "users", "api_keys",
        "scheduler_identity", "schedule", "gateway", "approvals", "guard", "database", "skill_library", "connections", "budget", "updates", "prompt_cache", "cache", "orchestrator", "scope_check", "schedule_cache", "language", "setup", "timezone"}
ORCHESTRATOR = {"router", "stream_plan", "answer_check", "answer_allow", "general"}
CACHE = {"reads", "max_entries"}
UPDATES = {"check", "url"}
BUDGET = {"currency", "month", "prices", "at_limit"}
SKILL_LIBRARY = {"four_eyes", "git", "gate", "review_model", "owner", "unused_days"}
SKILL_GIT = {"url", "branch", "user", "people", "folder"}
CONNECTIONS = {"four_eyes"}
POOL = {"max_workers", "max_per_model", "max_planners", "worker_timeout", "parallel_tools", "max_sub_workers"}
AUTH = {"mode", "issuer", "audience", "jwks_url", "user_claim", "groups_claim",
        "mfa", "session_hours", "idle_minutes", "password_min", "allow_http"}      # the second line: mode local
AUTH_LOCAL = {"mfa": ("off", "optional", "admins", "all"), "session_hours": (1, 168), "idle_minutes": (5, 1440),
              "password_min": (12, 128)}
API_KEY = {"name", "key_env", "user", "groups", "roles", "scope", "on_behalf_of", "approver", "admin"}
SCHEDULER_IDENTITY = {"user", "roles", "scope"}
SCHEDULE = {"skill", "cron", "task", "cache"}
SCHEDULE_CACHE = {"prefetch", "skip_same", "refresh_hours"}
GATEWAY_SERVICE = {"url"}
APPROVALS = {"self_approval", "rules", "batch", "watch"}
BATCH = {"sample", "share", "max"}                       # 1.28: approve similar drafts together, after a sample
APPROVAL_WATCH = {"min_decisions", "seconds", "share", "people"}
GUARD = {"mode", "classifier", "extra_patterns"}
CLASSIFIER = {"model", "when"}
ROLES_FILE = {"roles", "mapping"}
ROLE = {"skills", "scope", "approver", "admin", "monitor", "skill_library", "connections", "description"}
LIBRARY = ("view", "manage", "edit", "owner")
# name, description, license, compatibility, metadata and allowed-tools are the keys of the Agent Skills format
SKILL = {"name", "description", "owner", "draft_language", "companies", "local_only", "report", "not_for", "model", "permission", "gateways", "knowledge", "precheck", "activity",
         "keywords", "delegate", "license", "compatibility", "metadata", "allowed-tools"}
MODEL = {"id", "engine", "quality", "base_url", "url", "api_key_env", "api_version", "no_key", "oauth", "headers",
         "timeout", "retries", "token_param", "send_model", "local"}
MODEL_OAUTH = {"token_url", "client_id_env", "client_secret_env"}
SYSTEM_AUTH = {"type", "token_url", "client_id_env", "client_secret_env", "scope", "audience", "grant",
               "subject_token_type", "params", "user_env", "password_env", "token_env", "header", "key_env",
               "destination", "service", "service_env", "connectivity", "connectivity_env", "principal_propagation",
               "user_token"}
AUTH_TYPES = {"none", "basic", "bearer", "api_key", "oauth2", "on_behalf_of", "btp_destination"}
REST = {"gateway", "type", "description", "base_url", "base_url_env", "auth", "forward_user", "forward_approver",
        "openapi", "timeout", "commands"}
REST_COMMAND = {"level", "description", "summary", "key", "params", "method", "path", "query", "body", "pick"}
MCP = {"gateway", "type", "description", "transport", "url", "url_env", "command", "args", "env", "auth",
       "forward_user", "timeout", "tools"}
MCP_TOOL = {"level", "description", "summary", "tool", "fixed", "params"}
A2A = {"gateway", "type", "description", "agent_card_url", "agent_card_url_env", "url", "allowed_hosts", "auth",
       "forward_user", "timeout", "poll_seconds", "commands"}
A2A_COMMAND = {"level", "description", "summary"}
LEVELS = ("read", "draft", "act")


def known(where: str, d, allowed: set, required: tuple = ()) -> dict:
    """d must be a mapping with known keys only. Returns d (an empty dict for nothing)."""
    if d is None:
        d = {}
    if not isinstance(d, dict):
        raise ValueError(f"{where}: must be a mapping (key: value), not {type(d).__name__}")
    bad = []
    for k in d:
        if k not in allowed:
            near = difflib.get_close_matches(str(k), sorted(allowed), n=1)
            bad.append(f"{k!r}" + (f" (did you mean {near[0]!r}?)" if near else ""))
    if bad:
        raise ValueError(f"{where}: unknown key {', '.join(bad)}. Known keys: {', '.join(sorted(allowed))}")
    missing = [k for k in required if d.get(k) in (None, "")]
    if missing:
        raise ValueError(f"{where}: {', '.join(missing)} missing")
    return d


def items(where: str, d, what: str = "entries") -> dict:
    if d is None:
        return {}
    if not isinstance(d, dict):
        raise ValueError(f"{where}: {what} must be a mapping (name: ...), not {type(d).__name__}")
    return d


def level(where: str, c: dict, explicit: bool) -> str:
    """The level of a gateway command. Where a wrong default would let a write run without approval
    (anything but a GET, every MCP tool, every message to another agent) it has to be written out."""
    if "level" not in c:
        if explicit:
            raise ValueError(f"{where}: level missing. Say read, draft or act; there is no default for a command "
                             f"that can change something")
        return "read"
    if c["level"] not in LEVELS:
        raise ValueError(f"{where}: unknown level {c['level']!r}; use read, draft or act")
    return c["level"]


def system_auth(where: str, a) -> None:
    a = known(where, a, SYSTEM_AUTH)
    if a and a.get("type", "none") not in AUTH_TYPES:
        raise ValueError(f"{where}: unknown type {a.get('type')!r}; use one of {', '.join(sorted(AUTH_TYPES))}")
    if a.get("user_token") is not None:
        known(where + ".user_token", a["user_token"], SYSTEM_AUTH)


def kora_yaml(raw, name: str = "kora.yaml") -> dict:
    raw = known(name, raw, KORA)
    pool = known(f"{name}: pool", raw.get("pool"), POOL)
    sw = pool.get("max_sub_workers")
    if sw is not None and (isinstance(sw, bool) or not isinstance(sw, int) or not 1 <= sw <= 32):
        raise ValueError(f"{name}: pool.max_sub_workers must be a whole number from 1 to 32")
    pt = pool.get("parallel_tools")
    if pt is not None and (isinstance(pt, bool) or not isinstance(pt, int) or not 1 <= pt <= 16):
        raise ValueError(f"{name}: pool.parallel_tools must be a whole number from 1 (one call after the other) to 16")
    orch = known(f"{name}: orchestrator", raw.get("orchestrator"), ORCHESTRATOR)
    if orch.get("router") not in (None, False, "off") and (not isinstance(orch["router"], str) or not orch["router"].strip()):
        raise ValueError(f"{name}: orchestrator.router must name a model alias (e.g. haiku), or be off")
    if orch.get("router") in (False, "off"):
        orch["router"] = ""
    gen = orch.get("general")
    if gen not in (None, False, "off"):
        if not isinstance(gen, dict) or not gen or set(gen) - {"light", "strong"} or not all(isinstance(v, str) and v.strip() for v in gen.values()):
            raise ValueError(f"{name}: orchestrator.general maps light and/or strong to a model alias, e.g. {{light: haiku, strong: sonnet}}")
        if not orch.get("router"):
            raise ValueError(f"{name}: orchestrator.general needs orchestrator.router: the router decides which questions it takes")
    if orch.get("stream_plan") is not None and not isinstance(orch["stream_plan"], bool):
        raise ValueError(f"{name}: orchestrator.stream_plan must be true or false")
    if orch.get("answer_check") is False:           # YAML reads a bare off as false
        orch["answer_check"] = "off"
    if orch.get("answer_check") is not None and orch["answer_check"] not in ("block", "warn", "off"):
        raise ValueError(f"{name}: orchestrator.answer_check must be block, warn or off")
    allow = orch.get("answer_allow")
    if allow is not None and not (isinstance(allow, list) and all(isinstance(d, str) and re.fullmatch(r"[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+", d) for d in allow)):
        raise ValueError(f"{name}: orchestrator.answer_allow must be a list of domains, such as [example.com]")
    cache = known(f"{name}: cache", raw.get("cache"), CACHE)
    reads = cache.get("reads")
    if reads is not None and not isinstance(reads, dict):
        raise ValueError(f"{name}: cache.reads must map a read command (shop.stock), a gateway (shop.*) or * to seconds")
    for k, v in (reads or {}).items():
        if not isinstance(k, str) or not re.fullmatch(r"\*|[A-Za-z0-9_-]+\.(\*|[A-Za-z0-9_.-]+)", k):
            raise ValueError(f"{name}: cache.reads: {k!r} is no command name, gateway.* or *")
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 600:
            raise ValueError(f"{name}: cache.reads.{k} must be seconds from 0 to 600")
    me = cache.get("max_entries")
    if me is not None and (isinstance(me, bool) or not isinstance(me, int) or not 1 <= me <= 100000):
        raise ValueError(f"{name}: cache.max_entries must be a whole number from 1 to 100000")
    auth = known(f"{name}: auth", raw.get("auth"), AUTH)
    mode = auth.get("mode", "dev")
    if mode not in ("dev", "oidc", "local"):
        raise ValueError(f"{name}: auth.mode {mode!r} unknown; use dev, oidc or local")
    for key, allowed in AUTH_LOCAL.items():
        v = auth.get(key)
        if v is None:
            continue
        if mode != "local":
            raise ValueError(f"{name}: auth.{key} belongs to auth.mode local, and the mode is {mode}")
        if key == "mfa":
            if not isinstance(v, bool) and v not in allowed:        # YAML reads a bare off as false, on as true (all)
                raise ValueError(f"{name}: auth.mfa {v!r} unknown; use one of {', '.join(allowed)}")
        elif isinstance(v, bool) or not isinstance(v, (int, float)) or not allowed[0] <= v <= allowed[1]:
            raise ValueError(f"{name}: auth.{key} must be a number from {allowed[0]} to {allowed[1]}")
    if auth.get("allow_http") is not None and (mode != "local" or not isinstance(auth["allow_http"], bool)):
        raise ValueError(f"{name}: auth.allow_http must be true or false, and belongs to auth.mode local")
    if mode == "oidc":
        known(f"{name}: auth (mode oidc)", auth, AUTH, required=("issuer", "audience", "jwks_url"))
    known(f"{name}: scheduler_identity", raw.get("scheduler_identity"), SCHEDULER_IDENTITY)
    known(f"{name}: gateway", raw.get("gateway"), GATEWAY_SERVICE)
    inst = raw.get("installation")
    if inst is not None and not (isinstance(inst, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", inst)):
        raise ValueError(f"{name}: installation must be a short name of small letters, digits and dashes, such as firm")
    if raw.get("language") is not None:
        from .language import code as language_code
        if not language_code(raw["language"]):
            raise ValueError(f"{name}: language must be a language code such as de or en")
    if raw.get("setup") is not None and raw["setup"] != "assistant":
        raise ValueError(f"{name}: setup is assistant (the dashboard leads through the set-up), or the line is left out")
    if raw.get("timezone") is not None:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(str(raw["timezone"]))
        except Exception:
            raise ValueError(f"{name}: timezone must be the name of a time zone such as Europe/Berlin") from None
    sc = known(f"{name}: schedule_cache", raw.get("schedule_cache"), SCHEDULE_CACHE)
    for k in ("prefetch", "skip_same"):
        if sc.get(k) is not None and not isinstance(sc[k], bool):
            raise ValueError(f"{name}: schedule_cache.{k} must be true or false")
    if sc.get("refresh_hours") is not None and (isinstance(sc["refresh_hours"], bool) or not isinstance(sc["refresh_hours"], (int, float))
                                                 or not 0 <= sc["refresh_hours"] <= 8760):
        raise ValueError(f"{name}: schedule_cache.refresh_hours must be a number of hours (0: never skip)")
    for i, e in enumerate(raw.get("schedule") or []):
        if isinstance(e, dict) and e.get("cache") is not None and not isinstance(e["cache"], bool):
            raise ValueError(f"{name}: schedule[{i}].cache must be true or false")
    if raw.get("scope_check") is not None and raw["scope_check"] not in ("warn", "strict"):
        raise ValueError(f"{name}: scope_check must be warn or strict")
    appr = known(f"{name}: approvals", raw.get("approvals"), APPROVALS)
    from .approvalrules import parse as parse_rules
    parse_rules(appr.get("rules"), f"{name}: approvals.rules")
    for key, allowed, limits in (("batch", BATCH, {"sample": (1, 20), "share": (0, 1), "max": (2, 200)}),
                                 ("watch", APPROVAL_WATCH, {"min_decisions": (1, 10000), "seconds": (1, 600), "share": (0, 1)})):
        sec = known(f"{name}: approvals.{key}", appr.get(key), allowed)
        for k, (lo, hi) in limits.items():
            v = sec.get(k)
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi):
                raise ValueError(f"{name}: approvals.{key}.{k} must be a number from {lo} to {hi}")
        if key == "watch" and sec.get("people") is not None and not isinstance(sec["people"], bool):
            raise ValueError(f"{name}: approvals.watch.people must be true or false")
    upd = known(f"{name}: updates", raw.get("updates"), UPDATES)
    if upd.get("check") is not None and not isinstance(upd["check"], bool):
        raise ValueError(f"{name}: updates.check must be true or false")
    if upd.get("url") is not None:
        from .updates import url_problem as update_url_problem
        if update_url_problem(upd["url"]):
            raise ValueError(f"{name}: {update_url_problem(upd['url'])}")
    if raw.get("prompt_cache") not in (None, True, False, "off", "5m", "1h"):
        raise ValueError(f"{name}: prompt_cache must be off, 5m or 1h")
    budget = known(f"{name}: budget", raw.get("budget"), BUDGET)
    if budget.get("currency") is not None and (not isinstance(budget["currency"], str) or not re.fullmatch(r"[A-Za-z]{3}", budget["currency"])):
        raise ValueError(f"{name}: budget.currency must be three letters, e.g. USD or EUR")
    if budget.get("month") is not None and (isinstance(budget["month"], bool) or not isinstance(budget["month"], (int, float)) or budget["month"] <= 0):
        raise ValueError(f"{name}: budget.month must be an amount above 0")
    if budget.get("at_limit") is not None and budget["at_limit"] not in ("warn", "hold_scheduled", "stop"):
        raise ValueError(f"{name}: budget.at_limit must be warn, hold_scheduled or stop")
    if budget.get("at_limit") in ("hold_scheduled", "stop") and not (budget.get("month") and budget.get("prices")):
        raise ValueError(f"{name}: budget.at_limit {budget['at_limit']} needs budget.month and budget.prices")
    prices = budget.get("prices")
    if prices is not None and not isinstance(prices, dict):
        raise ValueError(f"{name}: budget.prices must map a model name to in: and out:, the price of a million tokens")
    for model, price in (prices or {}).items():
        price = known(f"{name}: budget.prices.{model}", price, {"in", "out", "cache_read", "cache_write"}, required=("in", "out"))
        for side in [x for x in ("in", "out", "cache_read", "cache_write") if x in price]:
            if isinstance(price[side], bool) or not isinstance(price[side], (int, float)) or price[side] < 0:
                raise ValueError(f"{name}: budget.prices.{model}.{side} must be a number, the price of a million tokens")
    lib = known(f"{name}: skill_library", raw.get("skill_library"), SKILL_LIBRARY)
    if lib.get("four_eyes") is not None and not isinstance(lib["four_eyes"], bool):
        raise ValueError(f"{name}: skill_library.four_eyes must be true or false")
    if lib.get("gate") is True or lib.get("gate") is False:      # YAML reads on and off as true and false
        lib["gate"] = "on" if lib["gate"] else "off"
    if lib.get("gate") is not None and lib["gate"] not in ("on", "required", "off"):
        raise ValueError(f"{name}: skill_library.gate must be on, required or off")
    if lib.get("owner") is not None and lib["owner"] not in ("warn", "required"):
        raise ValueError(f"{name}: skill_library.owner must be warn or required")
    if lib.get("unused_days") is not None and (isinstance(lib["unused_days"], bool) or not isinstance(lib["unused_days"], int)
                                               or not 0 <= lib["unused_days"] <= 3650):
        raise ValueError(f"{name}: skill_library.unused_days must be a number of days (0 switches the check off)")
    if lib.get("review_model") is not None and not isinstance(lib["review_model"], str):
        raise ValueError(f"{name}: skill_library.review_model must be the name of a model, e.g. haiku")
    git = known(f"{name}: skill_library.git", lib.get("git"), SKILL_GIT)
    if git:
        from .gitmirror import USER, address_problems, branch_problem
        for key in ("url", "folder"):
            if git.get(key) is not None and (not isinstance(git[key], str) or not git[key].strip()):
                raise ValueError(f"{name}: skill_library.git.{key} must be text")
        if git.get("url"):                               # a token inside the address would be shown and logged
            wrong = address_problems(git["url"], git.get("branch") or "main", git.get("user") or "git", inside=False)
            if not re.match(r"https?://", git["url"]):
                wrong = ["it must be the https:// address of a repository"]
            if wrong:
                raise ValueError(f"{name}: skill_library.git.url: {wrong[0]}; the token goes into KORA_SKILLS_GIT_TOKEN")
        if git.get("branch") is not None and branch_problem(git["branch"]):
            raise ValueError(f"{name}: skill_library.git.branch must be the name of a branch, e.g. main")
        if git.get("user") is not None and (not isinstance(git["user"], str) or not USER.fullmatch(git["user"])):
            raise ValueError(f"{name}: skill_library.git.user must be one word, e.g. git")
        if git.get("people") is not None and not isinstance(git["people"], bool):
            raise ValueError(f"{name}: skill_library.git.people must be true or false")
    con = known(f"{name}: connections", raw.get("connections"), CONNECTIONS)
    if con.get("four_eyes") is not None and not isinstance(con["four_eyes"], bool):
        raise ValueError(f"{name}: connections.four_eyes must be true or false")
    guard = known(f"{name}: guard", raw.get("guard"), GUARD)
    if guard.get("mode", "warn") not in ("warn", "block", "off"):
        raise ValueError(f"{name}: guard.mode {guard.get('mode')!r} unknown; use warn, block or off")
    if guard.get("classifier") is not None:
        known(f"{name}: guard.classifier", guard["classifier"], CLASSIFIER)
    for what, allowed in (("api_keys", API_KEY), ("schedule", SCHEDULE)):
        entries = raw.get(what) or []
        if not isinstance(entries, list):
            raise ValueError(f"{name}: {what} must be a list")
        for n, e in enumerate(entries, 1):
            known(f"{name}: {what}, entry {n}", e, allowed, required=("skill", "cron") if what == "schedule" else ("key_env",))
    for what in ("dev_users", "users"):
        for user, attrs in items(f"{name}: {what}", raw.get(what)).items():
            if attrs is not None and not isinstance(attrs, dict):
                raise ValueError(f"{name}: {what}.{user} must be a mapping (groups and attributes)")
    for alias, m in items(f"{name}: models", raw.get("models")).items():
        if isinstance(m, dict):
            known(f"{name}: models.{alias}", m, MODEL)
            why = local_problem(m, raw.get("engine") or "anthropic")
            if why:
                raise ValueError(f"{name}: models.{alias}: {why}")
            if m.get("oauth") is not None:
                known(f"{name}: models.{alias}.oauth", m["oauth"], MODEL_OAUTH)
    return raw


def local_problem(m: dict, default_engine: str) -> str | None:
    """1.35: `local: true` says a model runs on machines the operator controls, so data of a local_only skill may go
    to it. Only a model behind an own endpoint can be that: never a cloud platform, never the OpenAI API itself."""
    if m.get("local") is None:
        return None
    if not isinstance(m["local"], bool):
        return "local must be true or false"
    if not m["local"]:
        return None
    if (m.get("engine") or default_engine) != "openai":
        return ("local: true fits only a model behind an own endpoint (engine: openai with base_url, such as Ollama or "
                "vLLM), not one on " + str(m.get("engine") or default_engine))
    base = str(m.get("base_url") or m.get("url") or "")
    host = base.split("//", 1)[-1].split("/", 1)[0].split(":", 1)[0].lower()
    if not host:
        return "local: true needs the address of the own endpoint (base_url or url)"
    if host == "api.openai.com" or host.endswith((".openai.azure.com", ".openai.com", ".anthropic.com", ".googleapis.com",
                                                     ".amazonaws.com", ".mistral.ai", ".ondemand.com")):
        return f"local: true, but {host} is a cloud service"
    return None


def roles_yaml(raw, name: str = "roles.yaml") -> dict:
    raw = known(name, raw, ROLES_FILE)
    for r, spec in items(f"{name}: roles", raw.get("roles")).items():
        spec = known(f"{name}: role {r}", spec, ROLE)
        if not isinstance(spec.get("skills", []), list):
            raise ValueError(f"{name}: role {r}: skills must be a list")
        a = spec.get("approver")
        if a is not None and not isinstance(a, bool) and not (isinstance(a, list) and a and all(isinstance(x, str) for x in a)):
            raise ValueError(f"{name}: role {r}: approver is true (drafts of every skill) or a list of skills")
        for k in ("admin", "monitor"):
            if spec.get(k) is not None and not isinstance(spec[k], bool):
                raise ValueError(f"{name}: role {r}: {k} must be true or false")
        if spec.get("skill_library") is not None and spec["skill_library"] not in LIBRARY:
            raise ValueError(f"{name}: role {r}: skill_library must be one of {', '.join(LIBRARY)}")
        if spec.get("connections") is not None and spec["connections"] != "manage":
            raise ValueError(f"{name}: role {r}: connections must be manage (dock systems, enter secrets, set the models)")
    for g, rs in items(f"{name}: mapping", raw.get("mapping")).items():
        if not isinstance(rs, list):
            raise ValueError(f"{name}: mapping {g}: must be a list of roles")
    return raw


def problems(cfg, skills: dict, also=()) -> list[str]:
    """What the files say about each other: a role that names a skill nobody wrote, a group mapped to a role that
    does not exist, a schedule for an unknown skill. Each of them would otherwise show only as a refusal or an
    error at the first request.
    `also` names the skills of the skill library (1.37): a role, a schedule or a rule may name them too."""
    out = []
    known = set(skills) | set(also)     # also: skills released in the dashboard, which no folder holds
    for r, spec in cfg.roles.items():
        for s in (spec or {}).get("skills", []) or []:
            if s not in known:
                out.append(f"roles.yaml: role {r} names the skill {s!r}, which does not exist" + _near(s, skills))
        a = (spec or {}).get("approver")
        for s in a if isinstance(a, list) else []:
            if s not in known:
                out.append(f"roles.yaml: role {r} approves drafts of the skill {s!r}, which does not exist" + _near(s, skills))
    for g, rs in cfg.mapping.items():
        for r in rs or []:
            if r not in cfg.roles:
                out.append(f"roles.yaml: group {g} is mapped to the role {r!r}, which does not exist" + _near(r, cfg.roles))
    if (cfg.auth or {}).get("mode") == "local" and not any((spec or {}).get("admin") for spec in cfg.roles.values()):
        out.append("roles.yaml: auth.mode local needs a role with admin: true, or nobody can add users")
    if (cfg.auth or {}).get("mode") == "local" and cfg.users:
        technical = {k.get("user") or k.get("name") for k in cfg.api_keys or []}
        people = sorted(u for u in cfg.users if u not in technical)
        if people:
            out.append("kora.yaml: with auth.mode local people are KORA's own accounts and users: does not count. Remove "
                       + ", ".join(people[:5]) + (" and others" if len(people) > 5 else "") + " there and add them on the Users page or with `kora user add`")
    for n, k in enumerate(cfg.api_keys or [], 1):
        for r in k.get("roles") or []:
            if r not in cfg.roles:
                out.append(f"kora.yaml: API key {k.get('name') or n} has the role {r!r}, which does not exist" + _near(r, cfg.roles))
    for r in (cfg.scheduler_identity or {}).get("roles") or []:
        if r not in cfg.roles:
            out.append(f"kora.yaml: scheduler_identity has the role {r!r}, which does not exist" + _near(r, cfg.roles))
    from croniter import croniter
    for n, e in enumerate(cfg.schedule or [], 1):
        if e["skill"] not in known:
            out.append(f"kora.yaml: schedule entry {n} names the skill {e['skill']!r}, which does not exist" + _near(e["skill"], skills))
        if not croniter.is_valid(str(e["cron"])):
            out.append(f"kora.yaml: schedule entry {n}: {e['cron']!r} is not a cron expression")
    from .skills import delegate_problems
    from .engine import is_local as engine_local
    for s in skills.values():
        out += delegate_problems(s, skills)
        for f in s.knowledge:
            if not (cfg.knowledge_dir / str(f)).is_file() and str(f) not in getattr(cfg, "knowledge_extra", {}):
                out.append(f"skill {s.name}: knowledge file {f!r} not found in {cfg.knowledge_dir.name}/")
        if s.model not in cfg.models and "claude" not in str(s.model).lower():
            out.append(f"skill {s.name}: model {s.model!r} is not defined in models: of kora.yaml" + _near(s.model, cfg.models))
        elif getattr(s, "local_only", False) and not engine_local(cfg, s.model):
            out.append(f"skill {s.name}: local_only, but its model {s.model!r} is not marked local: true in models: of "
                       "kora.yaml; give it a model on an own endpoint (Ollama, vLLM)")
    from . import gateway as gateway_mod
    for r in (cfg.approvals or {}).get("rules") or []:
        cmd = r.get("command") if isinstance(r, dict) else None
        if gateway_mod.REGISTRY and isinstance(cmd, str):
            try:
                level = gateway_mod.find(cmd)[1].level
            except KeyError:
                out.append(f"kora.yaml: approval rule {r.get('name')!r} names the command {cmd!r}, which no gateway has")
                continue
            if level != "draft":
                out.append(f"kora.yaml: approval rule {r.get('name')!r} names {cmd}, a command of level {level}; rules decide drafts only")
        for sk in (r.get("skills") or []) if isinstance(r, dict) else []:
            if sk not in known:
                out.append(f"kora.yaml: approval rule {r.get('name')!r} names the skill {sk!r}, which does not exist" + _near(sk, skills))
    if cfg.router and cfg.router not in cfg.models and "claude" not in str(cfg.router).lower():
        out.append(f"kora.yaml: orchestrator.router {cfg.router!r} is not defined in models:" + _near(cfg.router, cfg.models))
    for level, alias in (cfg.general or {}).items():
        if alias not in cfg.models and "claude" not in str(alias).lower():
            out.append(f"kora.yaml: orchestrator.general.{level} {alias!r} is not defined in models:" + _near(alias, cfg.models))
    if cfg.orchestrator_model not in cfg.models and "claude" not in str(cfg.orchestrator_model).lower():
        out.append(f"kora.yaml: orchestrator_model {cfg.orchestrator_model!r} is not defined in models:" + _near(cfg.orchestrator_model, cfg.models))
    return out


NUMBERS = ("KORA_ANSWER_TTL", "KORA_APPROVAL_WAIT", "KORA_APPROVAL_TTL", "KORA_KEEP_DAYS", "KORA_ASKS_PER_MINUTE",
           "KORA_A2A_PER_MINUTE", "KORA_A2A_WAIT", "KORA_MAX_BODY", "KORA_PORT", "KORA_GATEWAY_PORT", "KORA_GATEWAY_WAIT",
           "KORA_DB_POOL", "KORA_MAX_WORKERS", "KORA_MAX_PLANNERS", "KORA_OFFLINE_DELAY")
SWITCHES = ("KORA_KEEP_CONTENT", "KORA_SKILLS_GIT")


def environment(env) -> None:
    """Settings from the environment that are numbers or switches. A value such as `1   keep them` (a comment
    that lost its #) would otherwise be ignored without a word, and privacy settings would not be what was meant."""
    bad = []
    for name in NUMBERS:
        v = env.get(name)
        if v not in (None, ""):
            try:
                if float(v) < 0:
                    raise ValueError
            except ValueError:
                bad.append(f"{name} must be a number of 0 or more, not {v!r}")
    for name in SWITCHES:
        v = env.get(name)
        if v not in (None, "") and v.strip().lower() not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
            bad.append(f"{name} must be 1 or 0, not {v!r}")
    if bad:
        raise ValueError("environment: " + "; ".join(bad))


def _near(name, names) -> str:
    near = difflib.get_close_matches(str(name), sorted(map(str, names)), n=1)
    return f" (did you mean {near[0]!r}?)" if near else ""
