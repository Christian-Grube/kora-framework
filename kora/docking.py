"""Docking in the dashboard (1.13): systems, their secrets, and the models of the AI engine.

Every building block is either the one the company has, or KORA's own. Systems in the gateways folder, models
in kora.yaml and credentials in the environment are the company's way and stay as they are. Without that
machinery, someone whose role says `connections: manage` does the same in the dashboard:

  systems   dock a REST or OData service, an MCP server or a remote agent (systems.py; the gateway process keeps
            it and its secrets)
  secrets   enter a credential into KORA's own secret store. It can be replaced and removed, never read back
  models    name the models of the AI engine: the platform or endpoint, the model id, how strong it is, and
            which one plans (the orchestrator). The key of an endpoint goes into the core's secret store

Changing a system or the models is a change to what KORA can reach and where requests are sent, so by default
a second person with the same right releases it (kora.yaml `connections: {four_eyes: false}` for a single
maintainer). Entering a secret needs no second person: a secret is bound to the address it was entered for and
is never sent anywhere else. Every step is in the audit log with the person and what changed, never a value.

What a docked system may do is bounded from outside this module, as for every gateway: its commands are usable
only by a skill that lists them, a skill only by the roles that name it, and the level of each command is
checked for every call.
"""
from __future__ import annotations
import copy, json, logging, os, re, time

from . import engine as engine_mod, gateway
from .access import Identity
from .secretstore import SecretError, SecretStore, origin, url_problem
from .systems import HEADER, SystemsError

log = logging.getLogger("kora.docking")
ALIAS = re.compile(r"[a-z][a-z0-9]*(?:[._-][a-z0-9]+)*")
MODEL_KEYS = {"formerly", "id", "engine", "quality", "base_url", "url", "api_version", "no_key", "oauth", "headers", "timeout",
              "retries", "token_param", "send_model"}
ENDPOINT_KEYS = ("base_url", "url", "api_version", "no_key", "oauth", "headers", "token_param", "send_model")
NO_HEADER = {"authorization", "api-key", "host", "content-length", "content-type", "transfer-encoding", "connection", "cookie"}
SECRET_HEADER = re.compile(r"key|token|secret|auth|password|credential", re.I)   # such a header would keep a secret in clear text
OPENAI_API = "https://api.openai.com/v1"
RELEASE_TIME = 300.0        # seconds a release may take; a change that is "releasing" for longer waits again


# Starting points for the editor in the dashboard. The names under auth are names in KORA's secret store; the
# values are entered after the system is docked.
TEMPLATES = [
    {"id": "rest-key", "label": "REST service with an API key", "text": """gateway: crm
description: Customers of the sales team
base_url: https://crm.example.com/api
auth:
  type: api_key
  header: X-API-Key
  key_env: CRM_API_KEY
commands:
  customer.list:
    description: Customers, optionally filtered by name
    path: /customers
    query: {name: "{name}"}
    params:
      name: {type: string, description: Part of the name}
  customer.note:
    description: Add a note to a customer (needs approval)
    method: POST
    path: /customers/{id}/notes
    level: draft
    summary: "Note for customer {id}"
    body: {text: "{text}"}
    params:
      id: {type: string, required: true}
      text: {type: string, required: true}
"""},
    {"id": "rest-oauth", "label": "REST service with OAuth 2.0 (client credentials)", "text": """gateway: erp
description: Orders in the ERP
base_url: https://erp.example.com/api/v1
auth:
  type: oauth2
  token_url: https://login.example.com/oauth/token
  client_id_env: ERP_CLIENT_ID
  client_secret_env: ERP_CLIENT_SECRET
  scope: orders.read
forward_user: X-On-Behalf-Of
commands:
  order.list:
    description: Open orders of a customer
    path: /orders
    query: {customer: "{customer}", status: open}
    params:
      customer: {type: string, required: true}
"""},
    {"id": "odata-basic", "label": "OData service with user and password", "text": """gateway: finance
description: Cost centres from the finance system
base_url: https://finance.example.com/odata/v4
auth:
  type: basic
  user_env: FINANCE_USER
  password_env: FINANCE_PASSWORD
commands:
  costcentre.list:
    description: Cost centres of a company code
    path: /CostCentres
    query: {"$filter": "CompanyCode eq '{company_code}'", "$top": "50"}
    pick: value
    params:
      company_code: {type: string, required: true}
"""},
    {"id": "mcp", "label": "MCP server (HTTP)", "text": """gateway: wiki
type: mcp
description: Company wiki
url: https://wiki.example.com/mcp
auth:
  type: bearer
  token_env: WIKI_TOKEN
forward_user: true
tools:
  search:
    level: read
    description: Search the wiki
    params:
      query: {type: string, required: true}
  page.create:
    level: draft
    tool: create_page
    description: Create a page (needs approval)
    summary: "New wiki page {title}"
    params:
      title: {type: string, required: true}
      text: {type: string, required: true}
"""},
    {"id": "a2a", "label": "Agent of another vendor (A2A)", "text": """gateway: travel
type: a2a
description: Travel agent
agent_card_url: https://agents.example.com/travel/.well-known/agent-card.json
auth:
  type: api_key
  header: X-API-Key
  key_env: TRAVEL_KEY
forward_user: true
timeout: 120
commands:
  ask:
    level: read
    description: Ask about trains, flights and hotels
  book:
    level: draft
    description: Request a booking (needs approval)
    summary: "Booking request: {text}"
"""},
]


class DockingError(Exception):
    def __init__(self, message: str, problems: list[str] | None = None, status: int = 400):
        super().__init__(message)
        self.problems, self.status = problems or [], status


def model_problems(alias, spec) -> list[str]:
    """What is wrong with a model entered in the dashboard. An empty list: nothing."""
    w = f"model {alias}"
    if not isinstance(alias, str) or not ALIAS.fullmatch(alias) or len(alias) > 40:
        return [f"{w}: the name has up to 40 characters: lower case letters, digits, and single . - or _ between them"]
    if not isinstance(spec, dict):
        return [f"{w}: must be a mapping"]
    out = [f"{w}: unknown key {k!r}" for k in spec if k not in MODEL_KEYS]
    old = spec.get("formerly")
    if old is not None and not (isinstance(old, list) and len(old) <= 5 and len(set(map(str, old))) == len(old)
                                and all(isinstance(o, str) and ALIAS.fullmatch(o) and len(o) <= 40 and o != alias for o in old)):
        out.append(f"{w}: formerly lists up to five earlier names of this model, each written like a model name")
    kind = spec.get("engine")
    if kind not in (*engine_mod.PLATFORMS, "openai"):
        return out + [f"{w}: engine must be one of {', '.join(engine_mod.PLATFORMS)} or openai"]
    if not isinstance(spec.get("id"), str) or not spec["id"].strip() or len(spec["id"]) > 200 or any(c.isspace() for c in spec["id"]):
        out.append(f"{w}: id is the name of the model at the platform, without spaces")
    if spec.get("quality") is not None and spec["quality"] not in engine_mod.QUALITIES:
        out.append(f"{w}: quality must be one of {', '.join(engine_mod.QUALITIES)}")
    if kind != "openai":
        out += [f"{w}: {k} belongs to an OpenAI-compatible endpoint (engine: openai)" for k in ENDPOINT_KEYS if k in spec]
        return out
    if spec.get("quality") is None:
        out.append(f"{w}: say how strong the model is (quality: strong, standard or light)")
    for k in ("base_url", "url"):
        if spec.get(k) is not None:
            bad = url_problem(spec[k], f"{w}: {k}")
            if bad:
                out.append(bad)
    o = spec.get("oauth")
    if o is not None:
        if not isinstance(o, dict) or set(o) != {"token_url"}:
            out.append(f"{w}: oauth has one entry, token_url; client id and client secret are entered as secrets")
        else:
            bad = url_problem(o.get("token_url"), f"{w}: oauth.token_url")
            if bad:
                out.append(bad)
    h = spec.get("headers")
    if h is not None and (not isinstance(h, dict) or len(h) > 10 or any(
            not isinstance(k, str) or not HEADER.fullmatch(k) or k.lower() in NO_HEADER or SECRET_HEADER.search(k)
            or not isinstance(v, str) or len(v) > 300 or any(ord(c) < 32 or ord(c) > 126 for c in v) for k, v in h.items())):
        out.append(f"{w}: headers are up to ten plain headers; a key or token is entered as a secret, not here")
    for k in ("no_key", "send_model"):
        if spec.get(k) is not None and not isinstance(spec[k], bool):
            out.append(f"{w}: {k} must be true or false")
    for k, top, what in (("timeout", 900, "a number of seconds from 1 to 900"), ("retries", 5, "a whole number from 0 to 5")):
        v = spec.get(k)
        if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float) if k == "timeout" else int)
                              or not (1 if k == "timeout" else 0) <= v <= top):
            out.append(f"{w}: {k} is {what}")
    if spec.get("api_version") is not None and (not isinstance(spec["api_version"], str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,40}", spec["api_version"])):
        out.append(f"{w}: api_version is the version text of Azure OpenAI")
    return out


def endpoint(cfg, alias: str, spec: dict, kind: str) -> str | None:
    """The address a model is called at, where KORA knows it."""
    if kind == "anthropic":
        return engine_mod.claude_api()
    if kind == "openai":
        return spec.get("url") or spec.get("base_url") or OPENAI_API
    return None


class Docking:
    def __init__(self, kora):
        self.kora, self.store, self.cfg = kora, kora.store, kora.cfg
        self.secrets = SecretStore(self.store)
        self.cfg.engine_secret = self.engine_secret
        self.broken: str | None = None              # why the models from the dashboard are not in force
        self._stamp = None
        self._said: set[str] = set()

    # ------------------------------------------------------------------ general
    def four_eyes(self) -> bool:
        return bool((self.cfg.connections or {}).get("four_eyes", True))

    def audit(self, me: str | None, kind: str, **detail) -> None:
        self.store.audit(user=me, job=None, skill=None, kind=kind, **detail)

    def _serial(self) -> None:
        if self.store.d.lock_sql:
            self.store.q(self.store.d.lock_sql, ("connections",))

    def _manage(self, op: str, **kw) -> dict:
        try:
            return gateway.BACKEND.manage(op, **kw)
        except SystemsError as e:
            raise DockingError(str(e), e.problems, e.status) from None
        except gateway.GatewayError as e:
            raise DockingError(gateway._short_error(e), status=502) from None

    # ------------------------------------------------------------------ the secret store of the core (model endpoints)
    @staticmethod
    def _secret_name(kind: str, url: str, also: str | None = None) -> str:
        """A key is kept by the address it is sent to. A client id and a client secret are kept by the token endpoint
        and the model endpoint together: moved to another endpoint, they are a secret that was never entered."""
        return f"{kind} {origin(url)}" + (f" {origin(also)}" if also else "")

    def engine_secret(self, kind: str, url: str, also: str | None = None) -> str | None:
        try:
            return self.secrets.get("engine", self._secret_name(kind, url, also), url, [also] if also else None)
        except SecretError as e:
            if str(e) not in self._said:            # said once: a key that cannot be read is the same as no key
                self._said.add(str(e))
                log.warning("secret store: %s", e)
            return None

    # ------------------------------------------------------------------ systems
    def info(self) -> dict:
        try:
            return self._manage("info")
        except DockingError as e:
            return {"enabled": False, "why": str(e)}

    def _used(self, commands) -> dict[str, list[str]]:
        """Which skills name these commands."""
        out: dict[str, list[str]] = {}
        for s in self.kora.skills.values():
            for c in [*s.gateway_commands, *([s.precheck] if s.precheck else [])]:
                if c in commands:
                    out.setdefault(c, []).append(s.name)
        return out

    @staticmethod
    def system_form(body) -> str:
        """1.37.3: the text of a system that was filled in as a form. The form sends the description as a mapping
        (spec); it becomes the same text a person would have typed, and is checked like it."""
        import yaml
        from . import systems
        spec = body.get("spec") if isinstance(body, dict) else None
        if spec is None:
            text = body.get("text") if isinstance(body, dict) else None
            if not isinstance(text, str):
                raise DockingError("send the description of the system as text or as spec")
            return text
        if not isinstance(spec, dict) or len(json.dumps(spec, default=str)) > systems.MAX_SPEC:
            raise DockingError("spec is the description of the system as a mapping")
        return yaml.safe_dump(spec, sort_keys=False, allow_unicode=True, default_flow_style=False, width=160)

    def check_system(self, text) -> dict:
        info = self._manage("check", text=text)
        try:                                            # for the form in the dashboard: the description as a mapping
            from . import systems
            info["spec"], info["text"] = systems.read(text), text
        except Exception:
            info["spec"] = None
        have = {c for c in gateway.BACKEND.catalog() if c.partition(".")[0] == info["name"]}
        gone = have - {f"{info['name']}.{c['name']}" for c in info["commands"]}
        info["blocked"] = [f"{c} is used by the skill {', '.join(sorted(set(s)))}; change the skill first"
                           for c, s in sorted(self._used(gone).items())]
        return info

    def system_text(self, name: str) -> dict:
        return self._manage("get", name=name)

    def propose_system(self, me: Identity, text, expect: int | None = None, hold: bool = False) -> dict:
        """hold (1.41): the change waits for a person in the dashboard even where one person alone may change
        connections. That is how a key, a token or an MCP client proposes a system without docking it."""
        info = self.check_system(text)
        if info["blocked"]:
            raise DockingError("this change takes away commands that skills use", info["blocked"], 409)
        if expect is not None and expect != info["version"]:       # the editor was opened on an older version
            raise DockingError(f"{info['name']} was changed in the meantime (version {info['version']}); look at it again", status=409)
        if self.four_eyes() or hold:
            return self._propose(me, "system", info["name"], "save", text,
                                 {k: info.get(k) for k in ("kind", "targets", "sign_in", "changes", "exists", "version", "notes")}
                                 | {"commands": len(info["commands"])})
        return {"status": "active", **self._save_system(me.user, text, info["version"], None)}

    def propose_removal(self, me: Identity, name: str) -> dict:
        self.system_text(name)                      # 404, or 409 for a system from files
        have = {c for c in gateway.BACKEND.catalog() if c.partition(".")[0] == name}
        used = self._used(have)
        if used:
            raise DockingError(f"{name} is in use", [f"{c} is used by the skill {', '.join(sorted(set(s)))}" for c, s in sorted(used.items())], 409)
        if self.four_eyes():
            return self._propose(me, "system", name, "remove", "", {"commands": len(have)})
        return {"status": "removed", **self._remove_system(me.user, name, None)}

    def _save_system(self, by: str, text: str, expect: int | None, released_by: str | None) -> dict:
        out = self._manage("save", by=by, text=text, expect=expect)
        self.kora.catalog_changed()
        ch = out.get("changes") or {}
        self.audit(released_by or by, "connection.system.saved", system=out["name"], version=out["version"], kind_of_system=out["kind"],
                   targets=out["targets"], sign_in=out.get("sign_in"), added=[c["command"] for c in ch.get("added", [])],
                   removed=ch.get("removed", []), levels=ch.get("levels", []),
                   changed=[{k: c.get(k) for k in ("command", "from", "to")} for c in ch.get("changed", [])],
                   sign_in_address=ch.get("sign_in_address"), auth_changed=ch.get("auth"), settings_changed=ch.get("settings"),
                   proposed_by=by if released_by else None)
        return {"name": out["name"], "version": out["version"], "secrets": out["secrets"]}

    def _remove_system(self, by: str, name: str, released_by: str | None) -> dict:
        self._manage("remove", by=by, name=name)
        self.kora.catalog_changed()
        self.audit(released_by or by, "connection.system.removed", system=name, proposed_by=by if released_by else None)
        return {"name": name}

    def set_secret(self, me: Identity, system: str, name: str, value) -> dict:
        out = self._manage("secret.set", by=me.user, name=system, secret=name, value=value)
        self.audit(me.user, "connection.secret.set", system=system, secret=name, bound_to=out.get("origins"))
        return {"name": name, "origins": out.get("origins")}

    def drop_secret(self, me: Identity, system: str, name: str) -> dict:
        self._manage("secret.drop", by=me.user, name=system, secret=name)
        self.audit(me.user, "connection.secret.removed", system=system, secret=name)
        return {"name": name}

    def test_system(self, me: Identity, name: str) -> dict:
        out = self._manage("test", by=me.user, name=name)
        self.audit(me.user, "connection.system.tested", system=name, ok=out.get("ok"))
        return out

    # ------------------------------------------------------------------ models
    def settings(self) -> dict:
        r = self.store.one("SELECT content, version, updated, updated_by FROM settings WHERE name='engine'")
        if r is None:
            return {"models": {}, "orchestrator_model": None, "version": 0, "updated": None, "updated_by": None}
        try:
            d = json.loads(r["content"] or "{}")
        except ValueError:
            d = {}
        d = d if isinstance(d, dict) else {}        # a damaged row is the same as none: the file applies
        orch = d.get("orchestrator_model")
        return {"models": d.get("models") if isinstance(d.get("models"), dict) else {},
                "orchestrator_model": orch if isinstance(orch, str) and orch else None, "version": r["version"],
                "updated": r["updated"], "updated_by": r["updated_by"]}

    def overlay(self, cfg, s: dict | None = None) -> None:
        """Lay the models from the dashboard over the ones from kora.yaml."""
        s = self.settings() if s is None else s
        models, aka = {}, {}
        for alias, spec in s["models"].items():
            spec = dict(spec) if isinstance(spec, dict) else spec
            old = spec.pop("formerly", None) if isinstance(spec, dict) else None
            models[alias] = spec
            for o in old or []:                     # 1.39.1: a renamed model answers to its earlier names
                if o not in s["models"]:
                    models[o], aka[o] = spec, alias
        cfg.models = {**cfg.file_models, **models}
        cfg.managed_models = set(s["models"])
        cfg.model_aka = aka
        cfg.orchestrator_model = s["orchestrator_model"] or cfg.file_orchestrator

    def models_problems(self, s: dict) -> list[str]:
        problems = [p for alias, spec in s["models"].items() for p in model_problems(alias, spec)]
        seen: dict[str, str] = {}
        for alias, spec in s["models"].items():
            for o in spec.get("formerly") or []:
                if o in s["models"]:
                    problems.append(f"model {alias}: the earlier name {o} is the name of another model")
                elif seen.setdefault(o, alias) != alias:
                    problems.append(f"model {alias}: the earlier name {o} already belongs to {seen[o]}")
        if problems:
            return problems
        trial = copy.copy(self.cfg)
        self.overlay(trial, s)
        if trial.engine == "offline":               # KORA_ENGINE=offline calls no model; check what would run without it
            trial.engine = trial.engine_file if trial.engine_file != "offline" else "anthropic"
        used = self.kora.models_in_use(trial)
        for alias in s["models"]:
            used.setdefault(alias, set()).add("the dashboard")
        try:
            router = engine_mod.Router(trial)
            engine_mod.check_models(trial, router, used)
            engine_mod.check_orchestrator(trial)
        except (RuntimeError, ValueError) as e:
            return [line.strip() for line in str(e).splitlines() if line.strip()]
        return []

    @staticmethod
    def _models_diff(old: dict, new: dict) -> dict:
        a, b = old["models"], new["models"]
        return {"added": sorted(set(b) - set(a)), "removed": sorted(set(a) - set(b)),
                "changed": sorted(k for k in set(a) & set(b) if a[k] != b[k]),
                "endpoints": sorted({origin(v.get("url") or v.get("base_url")) for v in b.values() if v.get("url") or v.get("base_url")}),
                # where client id and client secret of a model are sent
                "sign_in": sorted({origin(v["oauth"].get("token_url")) for v in b.values() if isinstance(v.get("oauth"), dict)} - {""}),
                "orchestrator": ({"from": old["orchestrator_model"], "to": new["orchestrator_model"]}
                                 if old["orchestrator_model"] != new["orchestrator_model"] else None)}

    def propose_models(self, me: Identity, body) -> dict:
        if not isinstance(body, dict) or not isinstance(body.get("models", {}), dict):
            raise DockingError("the models must be a mapping (name: ...)")
        orch = body.get("orchestrator_model") or None
        if orch is not None and not isinstance(orch, str):
            raise DockingError("orchestrator_model is the name of a model")
        new = {"models": body.get("models") or {}, "orchestrator_model": orch}
        if len(new["models"]) > 50 or len(json.dumps(new, default=str)) > 60_000:
            raise DockingError("too many models")
        old = self.settings()
        if new["models"] == old["models"] and new["orchestrator_model"] == old["orchestrator_model"]:
            raise DockingError("nothing changes", status=409)
        problems = self.models_problems(new)
        if problems:
            raise DockingError("the models cannot be used like this", problems)
        content = json.dumps(new, sort_keys=True)
        if self.four_eyes():
            return self._propose(me, "models", "models", "save", content, {"changes": self._models_diff(old, new), "version": old["version"]})
        return {"status": "active", **self._save_models(me.user, content, old["version"], None)}

    def _save_models(self, by: str, content: str, expect: int | None, released_by: str | None) -> dict:
        new, now = json.loads(content), time.time()
        new = {"models": new.get("models") or {}, "orchestrator_model": new.get("orchestrator_model")}
        problems = self.models_problems(new)       # again at release: kora.yaml or the skills may have changed since
        if problems:
            raise DockingError("the models cannot be used like this", problems)
        old = self.settings()
        ids = {a: self.cfg.model_id(a) for a in self.cfg.models}     # which model stands behind each name now
        with self.store.tx():
            self._serial()
            have = (self.store.one("SELECT version FROM settings WHERE name='engine'") or {}).get("version") or 0
            if expect is not None and expect != have:
                raise DockingError("the models were changed in the meantime; look at them again", status=409)
            if have:
                self.store.x("UPDATE settings SET content=?, version=?, updated=?, updated_by=? WHERE name='engine'", (content, have + 1, now, by))
            else:
                self.store.x("INSERT INTO settings(name,content,version,updated,updated_by) VALUES('engine',?,?,?,?)", (content, 1, now, by))
        self.kora.reload_engine()
        d = self._models_diff(old, new)
        self.audit(released_by or by, "connection.models.saved", version=have + 1, added=d["added"], removed=d["removed"],
                   changed=d["changed"], endpoints=d["endpoints"], sign_in=d["sign_in"], orchestrator=d["orchestrator"],
                   proposed_by=by if released_by else None)
        self.kora.setup.rename_prices(released_by or by)
        return {"version": have + 1, "prices": self.kora.setup.follow_prices(ids, released_by or by)}

    def key_state(self, alias: str) -> dict:
        """Whether a model has the credentials it needs, and where they come from. Never a value."""
        cfg = self.cfg
        try:
            spec = cfg.model_spec(alias)
        except ValueError:
            spec = {}
        managed = alias in cfg.managed_models
        kind = spec.get("engine") or (cfg.engine_file if cfg.engine == "offline" else cfg.engine)
        if kind in ("bedrock", "vertex", "foundry"):
            return {"needed": False, "note": "the platform's own credentials, from the environment"}
        if kind not in ("anthropic", "openai") or (kind == "openai" and spec.get("no_key")):
            return {"needed": False}
        env: dict[str, bool] = {}
        also = None
        if kind == "anthropic":
            url, kinds = engine_mod.claude_api(), ["key"]
            env["key"] = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
        elif spec.get("oauth"):
            o = spec["oauth"]
            url, kinds = o.get("token_url") or "", ["client_id", "client_secret"]
            also = endpoint(cfg, alias, spec, kind)   # the token these buy is sent there
            for k in kinds:
                env[k] = bool(not managed and o.get(k + "_env") and os.environ.get(o[k + "_env"]))
        else:
            url, kinds = endpoint(cfg, alias, spec, kind), ["key"]
            name = spec.get("api_key_env") or ("AZURE_OPENAI_API_KEY" if spec.get("api_version") else
                                               "OPENAI_API_KEY" if not spec.get("base_url") and not spec.get("url") else None)
            env["key"] = bool(not managed and name and os.environ.get(name))
        o = origin(url)
        bound = sorted({o, origin(also)} - {""}) if also else [o]
        names = {k: self._secret_name(k, url, also) for k in kinds}
        have = self.secrets.status("engine")
        stored = {k: have.get(names[k]) for k in kinds}
        missing = [k for k in kinds if not env.get(k) and not stored[k]]
        first = next((v for v in stored.values() if v), None)
        return {"needed": True, "kinds": kinds, "origin": o, "origins": bound, "names": names, "missing": missing,
                "from": "environment" if all(env.get(k) for k in kinds) else "store" if not missing else None,
                "enterable": bool(o) and not all(env.get(k) for k in kinds),
                "updated": first["updated"] if first else None, "updated_by": first["updated_by"] if first else None}

    def set_model_key(self, me: Identity, alias: str, kind: str, value) -> dict:
        if alias not in self.cfg.models:
            raise DockingError(f"no model {alias}", status=404)
        st = self.key_state(alias)
        if not st.get("needed") or kind not in st.get("kinds", []) or not st.get("enterable"):
            raise DockingError(f"model {alias} takes no {kind} from the secret store", status=409)
        try:
            self.secrets.put("engine", st["names"][kind], value, st["origins"], me.user)
        except SecretError as e:
            raise DockingError(str(e), status=e.status) from None
        self.audit(me.user, "connection.model.secret.set", model=alias, secret=kind, bound_to=st["origins"])
        self.kora.reload_engine()
        return {"model": alias, "origin": st["origin"]}

    def drop_model_key(self, me: Identity, alias: str, kind: str) -> dict:
        st = self.key_state(alias) if alias in self.cfg.models else {}
        if not st.get("origin") or kind not in st.get("names", {}) or not self.secrets.drop("engine", st["names"][kind]):
            raise DockingError(f"model {alias} has no {kind} in the secret store", status=404)
        self.audit(me.user, "connection.model.secret.removed", model=alias, secret=kind)
        self.kora.reload_engine()
        return {"model": alias}

    def test_model(self, me: Identity, alias: str) -> dict:
        """One very small request to the model: does the endpoint answer with these credentials? Says how long it
        took and how many tokens it cost, never what was answered."""
        if alias not in self.cfg.models:
            raise DockingError(f"no model {alias}", status=404)
        eng, t0 = self.kora.engine, time.time()
        if isinstance(eng, engine_mod.OfflineEngine):
            return {"model": alias, "ok": False, "detail": "KORA_ENGINE=offline: no model is called"}
        try:
            r = eng.complete("You answer with the single word OK.", [{"role": "user", "content": "Say OK."}], alias, max_tokens=16)
            out = {"model": alias, "ok": True, "ms": int((time.time() - t0) * 1000), "tokens": r.tokens_in + r.tokens_out}
        except Exception as e:                      # the engines name the model and a status, never the request or the answer
            out = {"model": alias, "ok": False, "ms": int((time.time() - t0) * 1000),
                   "detail": (str(e) if isinstance(e, (engine_mod.EngineError, RuntimeError, ValueError)) else type(e).__name__)[:300]}
        self.audit(me.user, "connection.model.tested", model=alias, ok=out["ok"])
        return out

    def list_models(self, me: Identity, alias: str) -> dict:
        """The model ids the endpoint of this model offers, read with its stored key (1.37.3). Ids only."""
        if alias not in self.cfg.models:
            raise DockingError(f"no model {alias}", status=404)
        eng = self.kora.engine
        try:
            one = eng.engine_for(alias) if hasattr(eng, "engine_for") else eng
            return {"model": alias, "ok": True, "ids": engine_mod.list_models(one)}
        except Exception as e:                      # named by the engines: a status or a short reason, never an answer
            return {"model": alias, "ok": False, "ids": [],
                    "detail": (str(e) if isinstance(e, (engine_mod.EngineError, RuntimeError, ValueError)) else type(e).__name__)[:300]}

    def models_view(self) -> dict:
        cfg, s = self.cfg, self.settings()
        used = self.kora.models_in_use(cfg)
        rows = []
        for o, n in cfg.model_aka.items():         # who still writes the earlier name uses the model under its name now
            used.setdefault(n, set()).update(used.pop(o, ()))
        for alias in sorted(set(cfg.listed()) | set(used)):
            try:
                spec = cfg.model_spec(alias)
            except ValueError:
                spec = {}
            managed = alias in cfg.managed_models
            rows.append({"model": alias, **engine_mod.where(cfg, alias), "engine": spec.get("engine") or cfg.engine_file,
                         "source": "dashboard" if managed else "kora.yaml" if alias in cfg.file_models else "built in",
                         "overrides": managed and alias in cfg.file_models, "used_by": sorted(used.get(alias, [])),
                         "endpoint": origin(endpoint(cfg, alias, spec, spec.get("engine") or cfg.engine_file) or "") or None,
                         "key": self.key_state(alias), "spec": s["models"].get(alias) if managed else None})
        return {"offline": isinstance(self.kora.engine, engine_mod.OfflineEngine), "models": rows,
                "orchestrator_model": cfg.shown(cfg.orchestrator_model), "orchestrator_file": cfg.file_orchestrator,
                "orchestrator_from": "dashboard" if s["orchestrator_model"] else "kora.yaml",
                "version": s["version"], "updated": s["updated"], "updated_by": s["updated_by"],
                "settings": {"models": s["models"], "orchestrator_model": s["orchestrator_model"]},
                # a missing key is in the table, model by model; what is left are the other warnings
                "warnings": [w for w in self.kora.model_warnings if "there is no key" not in w], "broken": self.broken,
                "platforms": [*engine_mod.PLATFORMS, "openai"], "qualities": list(engine_mod.QUALITIES)}

    # ------------------------------------------------------------------ changes that wait for a second person
    def _heal(self) -> None:
        """A release that never ended (the process stopped in between) waits again, so it can be released once
        more, rejected or withdrawn, and does not stand in the way of the next change."""
        self.store.changed("UPDATE changes SET status='pending', decided_by=NULL, decided=NULL WHERE status='releasing' AND decided < ?",
                           (time.time() - RELEASE_TIME,))

    def _propose(self, me: Identity, kind: str, name: str, action: str, content: str, summary: dict) -> dict:
        self._heal()
        with self.store.tx():
            self._serial()
            if self.store.one("SELECT id FROM changes WHERE kind=? AND name=? AND status IN ('pending','releasing')", (kind, name)):
                raise DockingError(f"a change to {name} is already waiting; release, reject or withdraw it first", status=409)
            cid = self.store.x("INSERT INTO changes(kind,name,action,content,summary,status,proposed_by,proposed) VALUES(?,?,?,?,?,?,?,?)",
                               (kind, name, action, content, json.dumps(summary, default=str), "pending", me.user, time.time()))
        self.audit(me.user, "connection.change.proposed", change=cid, what=kind, name=name, action=action)
        return {"status": "pending", "change": cid, "name": name}

    def _before(self, r) -> str | None:
        """What a waiting change replaces, so the second person sees both."""
        try:
            if r["kind"] == "mirror":
                return self.kora.mirror.before()
            if r["kind"] == "models":
                s = self.settings()
                return json.dumps({"models": s["models"], "orchestrator_model": s["orchestrator_model"]}, sort_keys=True) if s["version"] else None
            return self.system_text(r["name"])["text"] if r["action"] == "save" else None
        except DockingError:
            return None                             # a new system, or the gateway service is away

    def changes(self, me: Identity) -> list[dict]:
        self._heal()
        rows = self.store.q("SELECT * FROM changes WHERE status IN ('pending','releasing') ORDER BY id") + \
            self.store.q("SELECT * FROM changes WHERE status NOT IN ('pending','releasing') ORDER BY id DESC LIMIT 10")
        out = []
        for r in rows:
            pending = r["status"] in ("pending", "releasing")
            try:
                summary = json.loads(r["summary"] or "{}")
            except ValueError:
                summary = {}
            if r["kind"] in ("roles", "knowledge"):  # 1.37: an administrator releases these (setup.py), on their own page
                continue
            out.append({"id": r["id"], "kind": r["kind"], "name": r["name"], "action": r["action"], "status": r["status"],
                        "summary": summary, "proposed_by": r["proposed_by"], "proposed": r["proposed"],
                        "decided_by": r["decided_by"], "decided": r["decided"], "mine": r["proposed_by"] == me.user,
                        "may_release": pending and me.connections and (r["proposed_by"] != me.user or not self.four_eyes()),
                        # the text is for those who decide on it; everybody else sees what changes
                        "text": r["content"] if pending and me.connections and me.via is None else None,
                        "before": self._before(r) if pending and me.connections and me.via is None else None})
        return out

    def decide(self, me: Identity, cid: int, decision: str, setup: bool = False) -> dict:
        if decision not in ("approve", "reject", "withdraw"):
            raise DockingError("decision must be approve, reject or withdraw")
        self._heal()
        r = self.store.one("SELECT * FROM changes WHERE id=?", (cid,))
        if r is None:
            raise DockingError(f"no change {cid}", status=404)
        if r["status"] != "pending":
            raise DockingError(f"change {cid} is already {r['status']}", status=409)
        mine = r["proposed_by"] == me.user
        if (r["kind"] in ("roles", "knowledge")) != bool(setup):
            raise DockingError("roles and knowledge are released by an administrator on the page Users" if not setup
                               else f"change {cid} is not a change to roles or knowledge", status=403)
        if decision == "withdraw" and not mine:
            raise DockingError("only the person who proposed a change withdraws it", status=403)
        if decision == "approve" and mine and self.four_eyes():
            raise DockingError("another person with the right has to release this (four-eyes); for a single maintainer "
                               "set connections: {four_eyes: false} in kora.yaml", status=403)
        end = {"approve": "releasing", "reject": "rejected", "withdraw": "withdrawn"}[decision]
        if not self.store.changed("UPDATE changes SET status=?, decided_by=?, decided=? WHERE id=? AND status='pending'",
                                  (end, me.user, time.time(), cid)):
            raise DockingError(f"change {cid} was decided a moment ago", status=409)   # two people at once: one of them wins
        if decision != "approve":
            self.audit(me.user, "connection.change." + end, change=cid, what=r["kind"], name=r["name"])
            return {"change": cid, "status": end}
        done = False
        try:
            summary = json.loads(r["summary"] or "{}")
            if r["kind"] == "system" and r["action"] == "save":
                gone = self.check_system(r["content"])["blocked"]
                if gone:
                    raise DockingError("this change takes away commands that skills use", gone, 409)
                out = self._save_system(r["proposed_by"], r["content"], summary.get("version"), me.user)
            elif r["kind"] == "system":
                have = {c for c in gateway.BACKEND.catalog() if c.partition(".")[0] == r["name"]}
                used = self._used(have)             # again at release: a skill may have started to use it since
                if used:
                    raise DockingError(f"{r['name']} is in use", [f"{c} is used by the skill {', '.join(sorted(set(s)))}"
                                                                  for c, s in sorted(used.items())], 409)
                out = self._remove_system(r["proposed_by"], r["name"], me.user)
            elif r["kind"] == "mirror":
                out = self.kora.mirror.save(r["proposed_by"], r["content"], summary.get("version"), me.user)
            elif r["kind"] in ("roles", "knowledge"):
                from .setup import SetupError
                try:
                    out = self.kora.setup.release(r, me)
                except SetupError as e:
                    raise DockingError(str(e), e.problems, e.status) from None
            else:
                out = self._save_models(r["proposed_by"], r["content"], summary.get("version"), me.user)
            done = True
        finally:
            if not done:                            # nothing happened, whatever stopped it: it waits again
                self.store.x("UPDATE changes SET status='pending', decided_by=NULL, decided=NULL WHERE id=? AND status='releasing'", (cid,))
        self.store.x("UPDATE changes SET status='released' WHERE id=?", (cid,))
        return {"change": cid, "status": "released", **out}

    # ------------------------------------------------------------------ keeping instances in line, and what is left to set up
    def stamp(self):
        s = self.store.one("SELECT version FROM settings WHERE name='engine'")
        k = self.store.one("SELECT max(updated) u, count(*) n FROM secrets WHERE scope='engine'")
        return ((s or {}).get("version"), k["u"], k["n"])

    def refresh(self) -> None:
        """What another instance changed: systems (asked from where the gateways run) and models."""
        try:
            if gateway.BACKEND.refresh():
                self.kora.catalog_changed()
        except Exception as e:                      # the gateway service is away: what is known stays
            log.debug("catalog not refreshed: %s", e)
        stamp = self.stamp()
        if self._stamp is not None and stamp != self._stamp:
            self.kora.reload_engine()
        self._stamp = stamp

    def setup(self, systems: int) -> dict:
        """The two things a fresh installation needs before it is of use, for the checklist in the dashboard."""
        fallback = bool(getattr(self.kora.engine, "fallback", False))   # 1.35.1: no key yet, the demo runs without a model
        offline = isinstance(self.kora.engine, engine_mod.OfflineEngine) and not fallback
        st = self.key_state(self.cfg.orchestrator_model)
        ready = offline or not st.get("needed") or not st.get("missing")
        return {"engine": {"done": ready and not offline, "offline": offline, "fallback": fallback,
                           "model": self.cfg.orchestrator_model, "missing": [] if ready else st.get("missing", [])},
                "systems": {"done": systems > 0, "count": systems}}
