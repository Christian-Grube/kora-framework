"""Loads kora.yaml and roles.yaml from the project directory (KORA_HOME)."""
from __future__ import annotations
import os
from dataclasses import dataclass, field
from pathlib import Path
import yaml

DEFAULT_MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}


@dataclass
class Config:
    home: Path
    company: str = "My company"
    engine: str = "anthropic"                      # default for models: anthropic | bedrock | vertex | foundry | offline
    models: dict = field(default_factory=lambda: dict(DEFAULT_MODELS))
    orchestrator_model: str = "sonnet"
    max_workers: int = 3
    max_per_model: dict = field(default_factory=lambda: {"opus": 1})
    max_planners: int = 4                          # turns planned at once by this instance; more wait in the queue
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
    guard: dict = field(default_factory=lambda: {"mode": "warn"})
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


def load(home: str | os.PathLike | None = None) -> Config:
    home = Path(home or os.environ.get("KORA_HOME", ".")).resolve()
    raw = yaml.safe_load((home / "kora.yaml").read_text()) or {}
    roles_file = home / "roles.yaml"
    roles = yaml.safe_load(roles_file.read_text()) if roles_file.exists() else {}
    pool = raw.get("pool", {})
    cfg = Config(
        home=home,
        company=raw.get("company", "My company"),
        engine=os.environ.get("KORA_ENGINE") or raw.get("engine", "anthropic"),
        models={**DEFAULT_MODELS, **(raw.get("models") or {})},
        orchestrator_model=raw.get("orchestrator_model", "sonnet"),
        max_workers=int(os.environ.get("KORA_MAX_WORKERS") or pool.get("max_workers", 3)),
        max_per_model=pool.get("max_per_model", {"opus": 1}),
        max_planners=int(os.environ.get("KORA_MAX_PLANNERS") or pool.get("max_planners", 4)),
        worker_timeout=int(pool.get("worker_timeout", 600)),
        auth=raw.get("auth", {"mode": "dev"}),
        dev_users=raw.get("dev_users") or raw.get("users") or {},
        users=raw.get("users") or {},
        api_keys=raw.get("api_keys", []),
        scheduler_identity=raw.get("scheduler_identity", {"user": "kora-scheduler", "roles": []}),
        schedule=raw.get("schedule", []),
        roles=(roles or {}).get("roles", {}),
        mapping=(roles or {}).get("mapping", {}),
        gateway_url=os.environ.get("KORA_GATEWAY_URL") or (raw.get("gateway") or {}).get("url"),
        approvals={"self_approval": False, **(raw.get("approvals") or {})},
        guard={"mode": "warn", **(raw.get("guard") or {})},
    )
    db = str(os.environ.get("KORA_DB_URL") or os.environ.get("KORA_DB") or raw.get("database") or "data/kora.db")
    if "://" in db or db.startswith("vcap:"):
        cfg.database = db                          # a database server: several instances can share it
    else:
        cfg.database = (home / db) if not Path(db).is_absolute() else Path(db)
        cfg.database.parent.mkdir(parents=True, exist_ok=True)
    return cfg
