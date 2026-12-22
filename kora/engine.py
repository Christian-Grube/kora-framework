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
import json, os, random, re, time, urllib.error, urllib.parse, urllib.request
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


class AnthropicEngine:
    def __init__(self, cfg, client=None, platform: str | None = None):
        self.cfg = cfg
        self.platform = platform or cfg.engine
        self.client = client or make_client(self.platform)

    def model(self, alias: str) -> str:
        return platform_model(self.platform, self.cfg.model_id(alias))

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        r = self.client.messages.create(model=self.model(model), max_tokens=max_tokens, system=system, messages=messages)
        text = "".join(b.text for b in r.content if b.type == "text")
        return Result(text, r.usage.input_tokens, r.usage.output_tokens)

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "user", "content": task}]
        tin = tout = 0
        for _ in range(max_steps):
            kw = {"tools": tools} if tools else {}
            r = self.client.messages.create(model=self.model(model), max_tokens=4000, system=system, messages=messages, **kw)
            tin += r.usage.input_tokens; tout += r.usage.output_tokens
            if r.stop_reason != "tool_use":
                return Result("".join(b.text for b in r.content if b.type == "text"), tin, tout)
            messages.append({"role": "assistant", "content": r.content})
            results = []
            for b in r.content:
                if b.type == "tool_use":
                    try:
                        out, err = call_tool(b.name, b.input or {}), False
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


class OpenAIEngine:
    """Chat completions with tool calling (OpenAI, Azure OpenAI, Mistral, Ollama, vLLM and other compatible servers).

    One instance per model alias; spec is the entry in `models:`. post(url, headers, body) -> dict is replaceable
    for tests."""

    def __init__(self, cfg, alias: str, spec: dict, post=None):
        self.cfg, self.alias, self.spec = cfg, alias, spec
        self.id = spec.get("id") or alias
        self.base = (spec.get("base_url") or "https://api.openai.com/v1").rstrip("/")
        self.azure = bool(spec.get("api_version"))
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
        self._post = post or self._http
        self._token = ("", 0.0)

    def _url(self) -> str:
        if self.spec.get("url"):                        # a full address, for example a deployment behind an AI gateway
            u = self.spec["url"]
            return u + (("&" if "?" in u else "?") + "api-version=" + self.spec["api_version"] if self.azure and "api-version=" not in u else "")
        if self.azure:      # Azure OpenAI: the deployment is in the path, the version in the query
            return f"{self.base}/openai/deployments/{self.id}/chat/completions?api-version={self.spec['api_version']}"
        return f"{self.base}/chat/completions"

    def _bearer(self) -> str:
        tok, until = self._token
        if tok and time.time() < until - 60:
            return tok
        data = urllib.parse.urlencode({"grant_type": "client_credentials", "client_id": os.environ[self.oauth["client_id_env"]],
                                       "client_secret": os.environ[self.oauth["client_secret_env"]]}).encode()
        req = urllib.request.Request(self.oauth["token_url"], data=data, method="POST",  # nosec B310 - scheme checked in __init__
                                     headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:  # nosec B310 - http(s) only, checked in __init__
                d = json.load(r)
        except (urllib.error.HTTPError, urllib.error.URLError) as e:
            raise EngineError(f"model {self.alias}: token endpoint answered {getattr(e, 'code', 'nothing')}") from None
        self._token = (d["access_token"], time.time() + float(d.get("expires_in", 3600)))
        return self._token[0]

    def _headers(self) -> dict:
        h = {"Content-Type": "application/json", **self.extra}
        if self.oauth:
            h["Authorization"] = "Bearer " + self._bearer()
        elif self.key:
            h["api-key" if self.azure else "Authorization"] = self.key if self.azure else "Bearer " + self.key
        return h

    def _http(self, url: str, headers: dict, body: dict) -> dict:
        req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:  # nosec B310 - http(s) only, checked in __init__
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise EngineError(f"model {self.alias}: HTTP {e.code}") from None
        except urllib.error.URLError as e:
            raise EngineError(f"model {self.alias}: endpoint not reachable") from None

    def _call(self, messages: list[dict], max_tokens: int, tools: list[dict] | None = None) -> dict:
        body = {"messages": messages, "max_tokens": max_tokens}
        if not self.azure and self.spec.get("send_model", True):
            body["model"] = self.id
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                               "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}}
                             for t in tools]
        r = self._post(self._url(), self._headers(), body)
        if not r.get("choices"):
            raise EngineError(f"model {self.alias}: answer without choices")
        return r

    @staticmethod
    def _usage(r: dict) -> tuple[int, int]:
        u = r.get("usage") or {}
        return int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        msgs = [{"role": "system", "content": system}] + [{"role": m["role"], "content": _text_of(m["content"])} for m in messages]
        r = self._call(msgs, max_tokens)
        tin, tout = self._usage(r)
        return Result(r["choices"][0]["message"].get("content") or "", tin, tout)

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": task}]
        tin = tout = 0
        for _ in range(max_steps):
            r = self._call(messages, 4000, tools)
            a, b = self._usage(r); tin += a; tout += b
            msg = r["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if not calls:
                return Result(msg.get("content") or "", tin, tout)
            messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
            for c in calls:
                fn = c.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    out = call_tool(fn.get("name", ""), args if isinstance(args, dict) else {})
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


def quality_of(cfg, alias: str) -> str | None:
    spec = cfg.model_spec(alias)
    q = spec.get("quality")
    if q:
        if q not in QUALITIES:
            raise ValueError(f"model {alias!r}: quality {q!r} is not one of {', '.join(QUALITIES)}")
        return q
    if spec.get("engine", cfg.engine) in PLATFORMS:
        mid = (spec.get("id") or alias).lower()
        for part, qual in KNOWN_QUALITY:
            if part in mid or part in alias.lower():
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


def make(cfg):
    if cfg.engine == "offline":
        return OfflineEngine(cfg)
    r = Router(cfg)
    r.engine_for(cfg.orchestrator_model)       # unknown engines and missing settings show at start, not at the first request
    check_orchestrator(cfg)
    return r
