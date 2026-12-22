"""Engines run the model. The model is chosen per skill and can come from different vendors in one installation.

- AnthropicEngine: Claude with tool use, on one of four platforms (kora.yaml `engine:`, or `engine:` per model):
    anthropic   the Claude API                      ANTHROPIC_API_KEY (or `ant auth login`)
    bedrock     Claude on Amazon Bedrock            AWS credentials, KORA_AWS_REGION or AWS_REGION
    vertex      Claude on Google Cloud Vertex AI    Google ADC, KORA_VERTEX_PROJECT, KORA_VERTEX_REGION (default global)
    foundry     Claude on Microsoft Foundry (Azure) ANTHROPIC_FOUNDRY_API_KEY, KORA_FOUNDRY_RESOURCE
  The model names in kora.yaml (`models:`) are mapped to each platform's IDs: Bedrock gets the
  "anthropic." prefix, Vertex uses the plain IDs, Foundry uses your deployment names (set them in `models:`).
- OpenAIEngine (since 1.9): any model behind the OpenAI chat completions interface with tool calling:
  OpenAI, Azure OpenAI, Mistral, and local models through Ollama or vLLM. Set per model in `models:`
  (engine: openai, id, base_url or url, api_key_env, api_version for Azure; oauth and headers for an AI gateway
  that signs in with client credentials, such as SAP Generative AI Hub). No extra package: plain HTTPS.
- OfflineEngine: no model at all. Plans by keywords and calls the skill's commands with defaults.
  It exists so that the demo runs without any key and so that tests are deterministic.
- Router: picks the engine of each model alias, so a skill on a local model and the orchestrator on Claude
  (or the other way round) work side by side.

Every model has a quality (strong, standard, light). The orchestrator plans for everybody, so it runs only on a
model marked strong; KORA refuses to start otherwise. Claude Opus and Sonnet are strong, Haiku light; any other
model must be rated by the operator in `models:`.
"""
from __future__ import annotations
import json, logging, os, random, re, threading, time, urllib.error, urllib.parse, urllib.request
from dataclasses import dataclass


@dataclass
class Result:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0


PLATFORMS = ("anthropic", "bedrock", "vertex", "foundry")


def _need(*names: str) -> str:
    for n in names:
        if os.environ.get(n):
            return os.environ[n]
    raise RuntimeError(f"engine needs {' or '.join(names)} in the environment")


def make_client(platform: str):
    """The SDK's own client class for each platform; all of them offer the same messages.create."""
    import anthropic
    if platform == "anthropic":
        return anthropic.Anthropic()
    if platform == "bedrock":
        return anthropic.AnthropicBedrockMantle(aws_region=_need("KORA_AWS_REGION", "AWS_REGION"))
    if platform == "vertex":
        return anthropic.AnthropicVertex(project_id=_need("KORA_VERTEX_PROJECT", "GOOGLE_CLOUD_PROJECT"),
                                         region=os.environ.get("KORA_VERTEX_REGION", "global"))
    if platform == "foundry":
        return anthropic.AnthropicFoundry(api_key=_need("ANTHROPIC_FOUNDRY_API_KEY"), resource=_need("KORA_FOUNDRY_RESOURCE"))
    raise ValueError(f"unknown engine {platform!r}; use one of {', '.join(PLATFORMS)} or offline")


def platform_model(platform: str, model_id: str) -> str:
    if platform == "bedrock" and not model_id.startswith(("anthropic.", "global.", "us.", "eu.", "apac.", "arn:")):
        return "anthropic." + model_id
    return model_id


class Stop(Exception):
    """The job must end now (its time limit is over). Unlike other errors of a tool call, the model does not
    get to see this one and go on: it ends the work loop."""


class AnthropicEngine:
    def __init__(self, cfg, client=None, platform: str | None = None):
        self.cfg = cfg
        self.platform = platform or cfg.engine
        self.client = client or make_client(self.platform)

    def model(self, alias: str) -> str:
        return platform_model(self.platform, self.cfg.model_id(alias))

    def _create(self, alias: str, **kw):
        """messages.create with the two setup mistakes named: no credentials, or credentials the platform refuses."""
        try:
            return self.client.messages.create(model=self.model(alias), **kw)
        except TypeError as e:                       # the SDK's way of saying that it found no key
            if "auth" not in str(e).lower() and "api_key" not in str(e).lower():
                raise
            raise EngineError(f"model {alias}: no credentials for the Claude API. Set ANTHROPIC_API_KEY, give the "
                              f"alias a model you have in kora.yaml, or run without a model with KORA_ENGINE=offline") from None
        except Exception as e:
            if type(e).__name__ in ("AuthenticationError", "PermissionDeniedError"):
                raise EngineError(f"model {alias}: the platform refused the credentials "
                                  f"(HTTP {getattr(e, 'status_code', '?')})") from None
            raise

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        r = self._create(model, max_tokens=max_tokens, system=system, messages=messages)
        text = "".join(b.text for b in r.content if b.type == "text")
        return Result(text, r.usage.input_tokens, r.usage.output_tokens)

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "user", "content": task}]
        tin = tout = 0
        for _ in range(max_steps):
            kw = {"tools": tools} if tools else {}
            r = self._create(model, max_tokens=4000, system=system, messages=messages, **kw)
            tin += r.usage.input_tokens; tout += r.usage.output_tokens
            if r.stop_reason != "tool_use":
                return Result("".join(b.text for b in r.content if b.type == "text"), tin, tout)
            messages.append({"role": "assistant", "content": r.content})
            results = []
            for b in r.content:
                if b.type == "tool_use":
                    try:
                        out, err = call_tool(b.name, b.input or {}), False
                    except Stop:
                        raise
                    except Exception as e:          # the model sees the refusal and can explain it
                        out, err = f"ERROR: {e}", True
                    results.append({"type": "tool_result", "tool_use_id": b.id,
                                    "content": out if isinstance(out, str) else json.dumps(out, default=str), "is_error": err})
            messages.append({"role": "user", "content": results})
        return Result("Stopped after too many tool steps.", tin, tout)


class OfflineEngine:
    """Deterministic stand-in for a model. Good enough to see every part of KORA move."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.delay = float(os.environ.get("KORA_OFFLINE_DELAY", "2.5"))   # simulated thinking time, so the pool is visible

    def plan(self, question: str, catalog: list[dict]) -> dict:
        q = question.lower()
        jobs = []
        for s in catalog:
            if any(re.search(r"\b" + re.escape(k.lower()), q) for k in s.get("keywords", [])):
                jobs.append({"skill": s["name"], "task": question})
        if not jobs:
            return {"answer": "I found no skill for this. Try asking about stock, sales, margins, quotes or customer mail.", "jobs": []}
        return {"answer": "", "jobs": jobs}

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        if self.delay:
            time.sleep(self.delay * random.uniform(0.6, 1.4))
        parts = []
        for t in tools:
            args = {k: v["default"] for k, v in t["input_schema"]["properties"].items() if "default" in v}
            try:
                out = call_tool(t["name"], args)
            except Stop:
                raise
            except Exception as e:
                out = f"ERROR: {e}"
            parts.append(_short(t["name"].split("__", 1)[-1], out))
        return Result("; ".join(parts) or "nothing to do")

    def summarize(self, question: str, results: list[tuple[str, str]]) -> Result:
        return Result("\n".join(f"{skill}: {text}" for skill, text in results))


def _short(name: str, out) -> str:
    if isinstance(out, dict) and "summary" in out:
        return f"{name}: {out['summary']} ({out.get('status', '')})"
    if isinstance(out, list):
        return f"{name}: " + ", ".join(_flat(x) for x in out[:12]) + (f" (+{len(out)-12} more)" if len(out) > 12 else "")
    return f"{name}: {_flat(out)}"


def _flat(x) -> str:
    if isinstance(x, dict):
        return " ".join(str(v) for v in x.values())
    return str(x)


class EngineError(RuntimeError):
    """A model call failed. The message names the model and the HTTP status, never the request or the answer."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A key is meant for the server it is configured for. urllib would carry it along a 301/302/303 to any other
    host, so KORA follows no redirect at all: the endpoint in kora.yaml must be the final address."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect refused", headers, fp)


_OPENER = urllib.request.build_opener(_NoRedirect)
log = logging.getLogger("kora.engine")


class OpenAIEngine:
    """Chat completions with tool calling (OpenAI, Azure OpenAI, Mistral, Ollama, vLLM and other compatible servers).

    One instance per model alias; spec is the entry in `models:`. post(url, headers, body) -> dict is replaceable
    for tests."""

    def __init__(self, cfg, alias: str, spec: dict, post=None):
        self.cfg, self.alias, self.spec = cfg, alias, spec
        self.id = spec.get("id") or alias
        self.base = (spec.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        self.azure = bool(spec.get("api_version"))
        for k, kind in (("oauth", dict), ("headers", dict), ("id", str), ("base_url", str), ("url", str), ("api_version", str),
                        ("api_key_env", str), ("token_param", str)):
            if spec.get(k) is not None and not isinstance(spec[k], kind):
                raise RuntimeError(f"model {alias!r}: {k} must be {'a mapping' if kind is dict else 'text'}")
        for k in ("timeout", "retries"):
            try:
                if k in spec and float(spec[k]) < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise RuntimeError(f"model {alias!r}: {k} must be a number of 0 or more") from None
        for k, v in (("base_url", spec.get("base_url")), ("url", spec.get("url")), ("token_url", (spec.get("oauth") or {}).get("token_url"))):
            if v and not str(v).lower().startswith(("https://", "http://")):
                raise RuntimeError(f"model {alias!r}: {k} must start with https:// or http://")
        self.oauth = spec.get("oauth") or None          # {token_url, client_id_env, client_secret_env}: client credentials
        self.extra = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
        self.key = ""
        if self.oauth:
            for k in ("token_url", "client_id_env", "client_secret_env"):
                if not self.oauth.get(k):
                    raise RuntimeError(f"model {alias!r}: oauth needs {k}")
            for k in ("client_id_env", "client_secret_env"):
                if not os.environ.get(self.oauth[k]):
                    raise RuntimeError(f"model {alias!r} needs {self.oauth[k]} in the environment")
        elif not spec.get("no_key"):
            # a key goes only where it belongs: OPENAI_API_KEY to OpenAI itself, AZURE_OPENAI_API_KEY to Azure; any other
            # endpoint names its own variable, so no key of one vendor is ever sent to another server
            default = "AZURE_OPENAI_API_KEY" if self.azure else ("OPENAI_API_KEY" if not spec.get("base_url") and not spec.get("url") else None)
            key_env = spec.get("api_key_env") or default
            if not key_env:
                raise RuntimeError(f"model {alias!r}: name the key with api_key_env (or no_key: true for a local server)")
            self.key = os.environ.get(key_env, "")
            if not self.key:
                raise RuntimeError(f"model {alias!r} needs {key_env} in the environment (or no_key: true for a local server)")
        self.timeout = float(spec.get("timeout", 300))
        self.retries = max(0, int(spec.get("retries", 2)))
        self.token_param = spec.get("token_param", "max_tokens")   # max_completion_tokens for reasoning models
        if self.token_param not in ("max_tokens", "max_completion_tokens"):
            raise RuntimeError(f"model {alias!r}: token_param must be max_tokens or max_completion_tokens")
        self._post = post or self._http
        self._token = ("", 0.0)
        self._token_lock = threading.Lock()

    def _url(self) -> str:
        if self.spec.get("url"):                        # a full address, for example a deployment behind an AI gateway
            u = self.spec["url"]
            return u + (("&" if "?" in u else "?") + "api-version=" + self.spec["api_version"] if self.azure and "api-version=" not in u else "")
        if self.azure:      # Azure OpenAI: the deployment is in the path, the version in the query
            return f"{self.base}/openai/deployments/{self.id}/chat/completions?api-version={self.spec['api_version']}"
        return f"{self.base}/chat/completions"

    def _bearer(self) -> str:
        with self._token_lock:                          # parallel first calls share one token request
            tok, until = self._token
            if tok and time.time() < until:
                return tok
            return self._fetch_token()

    def _fetch_token(self) -> str:
        data = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": os.environ[self.oauth["client_id_env"]],
                                       "client_secret": os.environ[self.oauth["client_secret_env"]]}).encode()
        req = urllib.request.Request(self.oauth["token_url"], data=data, method="POST",  # nosec B310 - scheme checked in __init__
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        try:
            with _OPENER.open(req, timeout=30) as r:  # nosec B310 - http(s) only, checked in __init__
                d = json.load(r)
            tok, life = d["access_token"], float(d.get("expires_in", 3600))
        except urllib.error.HTTPError as e:
            raise EngineError(f"model {self.alias}: token endpoint answered HTTP {e.code}") from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise EngineError(f"model {self.alias}: token endpoint not reachable") from None
        except (ValueError, KeyError, TypeError):
            raise EngineError(f"model {self.alias}: token endpoint gave no usable token") from None
        # renew a little before the end: a tenth of the lifetime, at most a minute
        self._token = (tok, time.time() + max(1.0, life - min(60.0, life / 10)))
        return tok

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", **self.extra}
        if self.oauth:
            h["Authorization"] = "Bearer " + self._bearer()
        elif self.key:
            h["api-key" if self.azure else "Authorization"] = self.key if self.azure else "Bearer " + self.key
        return h

    def _http(self, url: str, headers: dict, body: dict) -> dict:
        """One POST, retried on 429 and 5xx. Errors name the model and the status, never the request or the answer."""
        data = json.dumps(body).encode()
        deadline = time.monotonic() + self.timeout    # retries share one budget, so a call never outlasts `timeout`
        for attempt in range(self.retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            left = deadline - time.monotonic()
            try:
                with _OPENER.open(req, timeout=max(1.0, left)) as r:  # nosec B310 - http(s) only, checked in __init__
                    raw = r.read()
            except urllib.error.HTTPError as e:
                wait = self._wait(e, attempt)
                if (e.code == 429 or e.code >= 500) and attempt < self.retries and time.monotonic() + wait < deadline - 1:
                    time.sleep(wait); continue
                raise EngineError(f"model {self.alias}: HTTP {e.code}") from None
            except TimeoutError:                      # the budget is spent; waiting again would only delay the job
                raise EngineError(f"model {self.alias}: no answer in time") from None
            except (urllib.error.URLError, OSError) as e:
                wait = self._wait(None, attempt)
                if isinstance(getattr(e, "reason", None), TimeoutError):
                    raise EngineError(f"model {self.alias}: no answer in time") from None
                if attempt < self.retries and time.monotonic() + wait < deadline - 1:
                    time.sleep(wait); continue
                raise EngineError(f"model {self.alias}: endpoint not reachable") from None
            try:
                return json.loads(raw)
            except ValueError:
                raise EngineError(f"model {self.alias}: answer is not JSON") from None
        raise EngineError(f"model {self.alias}: no answer")

    @staticmethod
    def _wait(err, attempt: int) -> float:
        try:
            after = float(err.headers.get("Retry-After")) if err is not None and err.headers else None
        except (TypeError, ValueError):
            after = None
        return min(30.0, after if after is not None else 2.0 * (2 ** attempt) + random.random())  # nosec B311 - jitter

    def _call(self, messages: list[dict], max_tokens: int, tools: list[dict] | None = None) -> dict:
        body = {"messages": messages, self.token_param: max_tokens}
        if not self.azure and self.spec.get("send_model", True):
            body["model"] = self.id
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                               "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}}
                             for t in tools]
        r = self._post(self._url(), self._headers(), body)
        try:
            msg = r["choices"][0]["message"]
            if not isinstance(msg, dict):
                raise TypeError
        except (KeyError, IndexError, TypeError):
            raise EngineError(f"model {self.alias}: answer without a message") from None
        return msg, r

    @staticmethod
    def _int(v) -> int:
        try:
            return max(0, int(v or 0))
        except (TypeError, ValueError):
            return 0

    def _usage(self, r) -> tuple[int, int]:
        u = r.get("usage") if isinstance(r, dict) else None
        u = u if isinstance(u, dict) else {}
        return self._int(u.get("prompt_tokens")), self._int(u.get("completion_tokens"))

    @staticmethod
    def _content(msg: dict) -> str:
        c = msg.get("content")
        return c if isinstance(c, str) else _text_of(c) if isinstance(c, list) else ""

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        msgs = [{"role": "system", "content": system}] + [{"role": m["role"], "content": _text_of(m["content"])} for m in messages]
        msg, r = self._call(msgs, max_tokens)
        tin, tout = self._usage(r)
        return Result(self._content(msg), tin, tout)

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": task}]
        tin = tout = 0
        for _ in range(max_steps):
            msg, r = self._call(messages, 4000, tools)
            a, b = self._usage(r); tin += a; tout += b
            calls = msg.get("tool_calls") or []
            if not isinstance(calls, list) or not all(isinstance(c, dict) for c in calls):
                raise EngineError(f"model {self.alias}: malformed tool calls")
            if not calls:
                return Result(self._content(msg), tin, tout)
            messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
            for c in calls:
                fn = c.get("function") if isinstance(c.get("function"), dict) else {}
                try:
                    raw = fn.get("arguments")
                    args = raw if isinstance(raw, dict) else json.loads(raw or "{}")
                    if not isinstance(args, dict):  # null or a list would run the tool with made-up defaults
                        raise ValueError("arguments must be a JSON object")
                    out = call_tool(str(fn.get("name", "")), args)
                except Stop:
                    raise
                except Exception as e:          # the model sees the refusal and can explain it
                    out = f"ERROR: {e}"
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                 "content": out if isinstance(out, str) else json.dumps(out, default=str)})
        return Result("Stopped after too many tool steps.", tin, tout)


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(b.get("text", "") for b in content if isinstance(b, dict))


QUALITIES = ("strong", "standard", "light")
# Claude models KORA knows; any other model needs `quality:` in kora.yaml
KNOWN_QUALITY = (("opus", "strong"), ("sonnet", "strong"), ("haiku", "light"))


PLATFORM_NAMES = {"anthropic": "Claude API", "bedrock": "Amazon Bedrock", "vertex": "Google Vertex AI", "foundry": "Microsoft Foundry",
                  "offline": "offline, no model"}


def where(cfg, alias: str | None) -> dict:
    """Where a model alias runs, for people who read a skill: the platform in words, the model id and the quality.
    No address and no key name. It tells what kora.yaml says, also while KORA_ENGINE=offline calls no model."""
    if not alias:
        return {"platform": None, "model_id": None, "quality": None}
    try:
        spec = cfg.model_spec(alias)
    except ValueError:
        spec = {}
    kind = spec.get("engine") or cfg.engine_file or cfg.engine
    if kind == "openai":
        base = str(spec.get("base_url") or spec.get("url") or "")
        host = base.split("//", 1)[-1].split("/", 1)[0].lower()
        name = ("Azure OpenAI" if spec.get("api_version") or host.endswith(".openai.azure.com")
                else "OpenAI API" if not base or host == "api.openai.com" else "OpenAI-compatible endpoint")
    else:
        name = PLATFORM_NAMES.get(kind, str(kind))
    quality = spec.get("quality")
    if quality not in QUALITIES:
        mid = str(spec.get("id") or alias).lower()
        quality = next((q for part, q in KNOWN_QUALITY if kind in PLATFORMS and part in mid), None)
    return {"platform": name, "model_id": spec.get("id") or alias, "quality": quality}


def quality_of(cfg, alias: str) -> str | None:
    spec = cfg.model_spec(alias)
    q = spec.get("quality")
    if q:
        if q not in QUALITIES:
            raise ValueError(f"model {alias!r}: quality {q!r} is not one of {', '.join(QUALITIES)}")
        return q
    if spec.get("engine", cfg.engine) in PLATFORMS:
        mid = (spec.get("id") or alias).lower()     # the model id decides, not the alias name someone chose
        for part, qual in KNOWN_QUALITY:
            if part in mid:
                return qual
    return None


def check_orchestrator(cfg) -> None:
    """The orchestrator plans for every request and every skill, so it must run on a strong model."""
    alias = cfg.orchestrator_model
    q = quality_of(cfg, alias)
    if q != "strong":
        raise RuntimeError(
            f"orchestrator_model {alias!r} is rated {q or 'not at all'}; the orchestrator runs only on a model with "
            f"quality: strong (in kora.yaml under models:). Use a strong model for planning; light models fit simple skills.")


class Router:
    """One engine per model alias: Claude on its platform, OpenAI-compatible models on their endpoint."""

    def __init__(self, cfg, engines: dict | None = None):
        self.cfg = cfg
        self._engines = dict(engines or {})
        self._claude: dict[str, AnthropicEngine] = {}

    def engine_for(self, alias: str):
        if alias in self._engines:
            return self._engines[alias]
        spec = self.cfg.model_spec(alias)
        kind = spec.get("engine", self.cfg.engine)
        if kind == "openai":
            e = OpenAIEngine(self.cfg, alias, spec)
        elif kind in PLATFORMS:
            if kind not in self._claude:
                self._claude[kind] = AnthropicEngine(self.cfg, platform=kind)
            e = self._claude[kind]
        else:
            raise ValueError(f"model {alias!r}: unknown engine {kind!r}; use one of {', '.join(PLATFORMS)}, openai or offline")
        self._engines[alias] = e
        return e

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        return self.engine_for(model).complete(system, messages, model, max_tokens)

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        return self.engine_for(model).work(system, task, tools, call_tool, model, max_steps)


def check_models(cfg, engine, aliases) -> list[str]:
    """Every model KORA will use must be reachable as configured: checked at start, not at the first request.
    Returns warnings that do not stop the start (Claude API without a key in the environment)."""
    problems, warnings = [], []
    for alias, used_by in sorted(aliases.items()):
        if alias not in cfg.models and "claude" not in alias.lower():
            # a model name that is neither defined nor a Claude ID is almost always a typo
            problems.append(f"{alias} (used by {', '.join(sorted(used_by))}): not defined in models: of kora.yaml")
            continue
        try:
            quality_of(cfg, alias)
            e = engine.engine_for(alias)
        except (RuntimeError, ValueError) as x:
            problems.append(f"{alias} (used by {', '.join(sorted(used_by))}): {x}")
            continue
        if isinstance(e, AnthropicEngine) and e.platform == "anthropic" and not (
                os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
            warnings.append(f"{alias} (used by {', '.join(sorted(used_by))}) runs on the Claude API, but ANTHROPIC_API_KEY "
                            f"is not set; fine after `ant auth login`, otherwise give it a model you have in kora.yaml")
    if problems:
        raise RuntimeError("models in kora.yaml that cannot be used:\n  " + "\n  ".join(problems))
    return warnings


def make(cfg):
    if cfg.engine == "offline":
        return OfflineEngine(cfg)
    r = Router(cfg)
    r.engine_for(cfg.orchestrator_model)       # unknown engines and missing settings show at start, not at the first request
    check_orchestrator(cfg)
    return r
