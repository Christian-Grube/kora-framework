"""Loads kora.yaml and roles.yaml from the project directory (KORA_HOME)."""
from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path
import yaml

DEFAULT_MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-6", "opus": "claude-opus-5-6"}


@dataclass
class Config:
    home: Path
    company: str = "My company"
    engine: str = "anthropic"                      # default for models: anthropic | bedrock | vertex | foundry | openai | offline
    engine_file: str = ""                          # what kora.yaml says; KORA_ENGINE can run all of it offline
    models: dict = field(default_factory=lambda: dict(DEFAULT_MODELS))
    orchestrator_model: str = "sonnet"
    installation: str = ""                         # 1.34: the name of this installation (firm, private, ...)
    language: str = ""                             # 1.33: answers in this language when the person's is not known
    general: dict = field(default_factory=dict)    # 1.33: {light: haiku, strong: sonnet}: general questions without a skill
    router: str = ""                               # 1.26: a fast model that sends a one-skill question straight to the worker ("" = off)
    stream_plan: bool = True                       # 1.26: jobs start while the orchestrator still writes the plan
    schedule_cache: dict = field(default_factory=dict)  # 1.32: prefetch, skip_same, refresh_hours
    scope_check: str = "warn"                      # 1.30: a command that does not filter by a role's scope: warn | strict
    answer_check: str = "block"                    # 1.29: links and addresses in no source: block | warn | off
    answer_allow: list = field(default_factory=list)   # 1.29: domains whose links and addresses always pass
    max_workers: int = 32                          # 1.33: was 8 (1.25: 3); a worker mostly waits for the model
    parallel_tools: int = 4                        # 1.25: read commands of one model step that run at the same time (1: one by one)
    max_sub_workers: int = 4                       # 1.27: delegated jobs that run at the same time in this instance
    max_per_model: dict = field(default_factory=lambda: {"opus": 1})
    max_planners: int = 16                          # turns planned at once by this instance; more wait in the queue
    worker_timeout: int = 600
    auth: dict = field(default_factory=lambda: {"mode": "dev"})
    dev_users: dict = field(default_factory=dict)  # dev mode only: who may sign in with X-KORA-User
    users: dict = field(default_factory=dict)      # any mode: people an on-behalf-of API key may name (groups, attributes)
    api_keys: list = field(default_factory=list)
    scheduler_identity: dict = field(default_factory=lambda: {"user": "kora-scheduler", "roles": []})
    schedule: list = field(default_factory=list)
    roles: dict = field(default_factory=dict)
    mapping: dict = field(default_factory=dict)
    gateway_url: str | None = None                 # set: gateways run in their own service (kora gateway)
    approvals: dict = field(default_factory=lambda: {"self_approval": False})
    skill_library: dict = field(default_factory=lambda: {"four_eyes": True})
    guard: dict = field(default_factory=lambda: {"mode": "warn"})
    updates: dict = field(default_factory=dict)            # 1.17: check (daily, default off), url of the version file
    prompt_cache: str = "5m"                               # 1.19: off | 5m | 1h, how long the platform keeps a repeated prompt start
    budget: dict = field(default_factory=dict)             # 1.16: currency, month, prices per model; enforced only with at_limit (1.20)
    connections: dict = field(default_factory=lambda: {"four_eyes": True})   # 1.13: systems and models changed in the dashboard
    file_models: dict = field(default_factory=dict)        # models and orchestrator as kora.yaml says; the dashboard's
    file_orchestrator: str = ""                            # settings are laid over them (connections.py)
    managed_models: set = field(default_factory=set)       # aliases that come from the dashboard
    model_aka: dict = field(default_factory=dict)          # 1.39.1: earlier name of a model -> its name now (it keeps working)
    engine_secret: object = None                           # (kind, url) -> value from KORA's secret store, or None
    cache: dict = field(default_factory=dict)              # 1.25: read results kept in memory for a few seconds (readcache.py)
    setup: str = ""                                        # 1.37: "assistant": the dashboard leads through the set-up by itself
    timezone: str = ""                                     # 1.37: the time zone the schedule is read in ("" = the server's)
    file_keys: set = field(default_factory=set)            # 1.37: the keys kora.yaml has; such a value is not changed in the dashboard
    roles_file: bool = False                               # 1.37: roles.yaml names roles; then the dashboard only shows them
    file_values: dict = field(default_factory=dict)        # 1.37: what the files say, before the dashboard's settings are laid over
    knowledge_extra: dict = field(default_factory=dict)    # 1.37: knowledge texts written in the dashboard (name -> text)
    database: Path | str | None = None             # SQLite file, or postgresql://..., hana://..., vcap:postgresql, vcap:hana

    @property
    def skills_dir(self) -> Path: return self.home / "skills"
    @property
    def knowledge_dir(self) -> Path: return self.home / "knowledge"
    @property
    def gateways_dir(self) -> Path: return self.home / "gateways"

    def model_spec(self, alias: str) -> dict:
        """The entry of a model alias in `models:` as a dict: a plain string is the model id on the default engine."""
        v = self.models.get(alias, alias)
        if isinstance(v, dict):
            return dict(v)
        if isinstance(v, str) and v:
            return {"id": v}
        raise ValueError(f"model {alias!r}: the entry in models: must be a model id or a mapping, not {type(v).__name__}")

    def model_id(self, alias: str) -> str:
        return self.model_spec(alias).get("id") or alias

    def shown(self, alias):
        """The name a model is shown and counted under: a model that was renamed answers to its earlier name too."""
        return self.model_aka.get(alias, alias) if isinstance(alias, str) else alias

    def listed(self) -> list[str]:
        """The model names to offer and to list: without the earlier names of renamed models."""
        return [a for a in self.models if a not in self.model_aka]


def _yaml(path: Path):
    try:
        return yaml.safe_load(path.read_text())
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        where = f", line {mark.line + 1}" if mark else ""
        raise ValueError(f"{path.name}{where}: not valid YAML ({getattr(e, 'problem', None) or 'syntax error'})") from None


def _number(name: str, value, default):
    """A number from the environment or the file; text that is no number is named, not silently replaced."""
    try:
        return int(value if value not in (None, "") else default)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number, not {value!r}") from None


EMPTY = """# Written by KORA at the first start of an empty project folder (KORA_INIT=1).
# The assistant in the dashboard sets up the rest: company, models, systems, knowledge, skills, people and roles.
# What it sets is kept in the database. A value you write into this file applies instead and is then only shown
# in the dashboard. "Project as files" on the last page of the assistant downloads everything as files.
setup: assistant
auth:
  mode: local        # KORA keeps the users; the first administrator is created with the setup code from the log
"""


def init_home(home: str | os.PathLike | None = None) -> bool:
    """A project folder without kora.yaml gets the smallest one there is. True if this call wrote it."""
    home = Path(home or os.environ.get("KORA_HOME", ".")).resolve()
    home.mkdir(parents=True, exist_ok=True)
    try:
        with open(home / "kora.yaml", "x", encoding="utf-8") as f:      # two processes at once: one of them writes it
            f.write(EMPTY)
    except FileExistsError:
        return False
    return True


def load(home: str | os.PathLike | None = None) -> Config:
    from . import schema
    home = Path(home or os.environ.get("KORA_HOME", ".")).resolve()
    if os.environ.get("KORA_INIT") == "1" and not (home / "kora.yaml").is_file():
        init_home(home)
    if not (home / "kora.yaml").is_file():
        raise ValueError(f"no kora.yaml in {home}. Start in the project folder or set KORA_HOME to it "
                         f"(the demo company is in the folder demo)")
    schema.environment(os.environ)
    raw = schema.kora_yaml(_yaml(home / "kora.yaml"))
    roles_file = home / "roles.yaml"
    roles = schema.roles_yaml(_yaml(roles_file)) if roles_file.exists() else {}
    pool = raw.get("pool") or {}
    cfg = Config(
        home=home,
        company=raw.get("company", "My company"),
        engine=os.environ.get("KORA_ENGINE") or raw.get("engine", "anthropic"),
        engine_file=raw.get("engine", "anthropic"),
        models={**DEFAULT_MODELS, **(raw.get("models") or {})},
        orchestrator_model=raw.get("orchestrator_model", "sonnet"),
        router=(raw.get("orchestrator") or {}).get("router") or "",
        language=str(raw.get("language") or ""),
        installation=str(raw.get("installation") or ""),
        general=dict(g) if isinstance(g := (raw.get("orchestrator") or {}).get("general"), dict) else {},
        stream_plan=(raw.get("orchestrator") or {}).get("stream_plan", True) is not False,
        answer_check=(raw.get("orchestrator") or {}).get("answer_check") or "block",
        scope_check=raw.get("scope_check") or "warn",
        schedule_cache=dict(raw.get("schedule_cache") or {}),
        answer_allow=[str(d).lower() for d in ((raw.get("orchestrator") or {}).get("answer_allow") or [])],
        max_workers=_number("KORA_MAX_WORKERS / pool.max_workers", os.environ.get("KORA_MAX_WORKERS") or pool.get("max_workers"), 32),
        parallel_tools=_number("pool.parallel_tools", pool.get("parallel_tools"), 4),
        max_sub_workers=_number("pool.max_sub_workers", pool.get("max_sub_workers"), 4),
        max_per_model=pool.get("max_per_model", {"opus": 1}),
        max_planners=_number("KORA_MAX_PLANNERS / pool.max_planners", os.environ.get("KORA_MAX_PLANNERS") or pool.get("max_planners"), 16),
        worker_timeout=_number("pool.worker_timeout", pool.get("worker_timeout"), 600),
        auth=raw.get("auth") or {"mode": "dev"},
        dev_users=raw.get("dev_users") or raw.get("users") or {},
        users=raw.get("users") or {},
        api_keys=raw.get("api_keys") or [],
        scheduler_identity=raw.get("scheduler_identity") or {"user": "kora-scheduler", "roles": []},
        schedule=raw.get("schedule") or [],
        roles=(roles or {}).get("roles") or {},
        mapping=(roles or {}).get("mapping") or {},
        gateway_url=os.environ.get("KORA_GATEWAY_URL") or (raw.get("gateway") or {}).get("url"),
        approvals={"self_approval": False, **(raw.get("approvals") or {})},
        skill_library={"four_eyes": True, **(raw.get("skill_library") or {})},
        guard={"mode": "warn", **(raw.get("guard") or {})},
        connections={"four_eyes": True, **(raw.get("connections") or {})},
        budget=raw.get("budget") or {},
        prompt_cache={False: "off", None: "5m", True: "5m"}.get(raw.get("prompt_cache"), raw.get("prompt_cache")),
        updates=raw.get("updates") or {},
        cache=raw.get("cache") or {},
        setup=str(raw.get("setup") or ""),
        timezone=str(raw.get("timezone") or ""),
        file_keys=set(raw),
        roles_file=bool((roles or {}).get("roles")),
    )
    cfg.file_models, cfg.file_orchestrator = dict(cfg.models), cfg.orchestrator_model
    db = str(os.environ.get("KORA_DB_URL") or os.environ.get("KORA_DB") or raw.get("database") or "data/kora.db")
    if "://" in db or db.startswith("vcap:"):
        scheme = db.split(":", 1)[0].lower()
        if scheme not in ("postgresql", "postgres", "hana", "vcap", "sqlite"):
            raise ValueError(f"database {scheme}://... is not supported; use a SQLite file, postgresql://, hana://, "
                             f"vcap:postgresql or vcap:hana")
        cfg.database = db                          # a database server: several instances can share it
    else:
        cfg.database = (home / db) if not Path(db).is_absolute() else Path(db)
        try:
            cfg.database.parent.mkdir(parents=True, exist_ok=True)
        except OSError:                             # a folder that cannot be written: said where the database is opened
            pass
    return cfg
