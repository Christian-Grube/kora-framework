"""Engines run the model. KORA ships two:

- AnthropicEngine: Claude with tool use, on one of four platforms (kora.yaml `engine:`):
    anthropic   the Claude API                      ANTHROPIC_API_KEY (or `ant auth login`)
    bedrock     Claude on Amazon Bedrock            AWS credentials, KORA_AWS_REGION or AWS_REGION
    vertex      Claude on Google Cloud Vertex AI    Google ADC, KORA_VERTEX_PROJECT, KORA_VERTEX_REGION (default global)
    foundry     Claude on Microsoft Foundry (Azure) ANTHROPIC_FOUNDRY_API_KEY, KORA_FOUNDRY_RESOURCE
  The model names in kora.yaml (`models:`) are mapped to each platform's IDs: Bedrock gets the
  "anthropic." prefix, Vertex uses the plain IDs, Foundry uses your deployment names (set them in `models:`).
- OpenAIEngine (`engine: openai`): any model behind the OpenAI-compatible chat completions API with
  function calling: OpenAI, Azure OpenAI, Gemini (its OpenAI-compatible endpoint), Mistral, or a model in
  your own data centre behind vLLM or Ollama. KORA_OPENAI_BASE_URL (default https://api.openai.com/v1),
  key in KORA_OPENAI_API_KEY or OPENAI_API_KEY (optional for a local server). Map the aliases in `models:`
  to the provider's model or deployment names. Rights, gateways, approvals and the guard do not depend on
  the model; how well a model follows the skills does, so test your skills with `kora lint` first.
- OfflineEngine: no model at all. Plans by keywords and calls the skill's commands with defaults.
  It exists so that the demo runs without any key and so that tests are deterministic.

Further engines (for example SAP Generative AI Hub) implement the same two methods, complete and work.
"""
from __future__ import annotations
import json, os, random, re, time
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
    raise ValueError(f"unknown engine {platform!r}; use one of {', '.join(PLATFORMS)}, openai or offline")


def platform_model(platform: str, model_id: str) -> str:
    if platform == "bedrock" and not model_id.startswith(("anthropic.", "global.", "us.", "eu.", "apac.", "arn:")):
        return "anthropic." + model_id
    return model_id


class AnthropicEngine:
    def __init__(self, cfg, client=None):
        self.cfg = cfg
        self.platform = cfg.engine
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


class OpenAIEngine:
    """Models behind the OpenAI-compatible chat completions API, with function calling.

    Plain HTTP (httpx), no extra SDK. The same tool loop as AnthropicEngine: KORA's tools become functions,
    every call goes through call_tool (and so through the gateway, its rights and its audit)."""

    MIN_TOKENS = 1024     # reasoning models spend tokens before the answer; a tiny limit would return nothing

    def __init__(self, cfg, client=None):
        import httpx
        self.cfg = cfg
        self.base = os.environ.get("KORA_OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
        key = os.environ.get("KORA_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""
        azure = ".openai.azure.com" in self.base or ".cognitiveservices.azure.com" in self.base
        headers = {"Content-Type": "application/json"}
        if key:
            headers.update({"api-key": key} if azure else {"Authorization": f"Bearer {key}"})
        if not key and self.base.startswith("https://api.openai.com"):
            raise RuntimeError("engine needs KORA_OPENAI_API_KEY or OPENAI_API_KEY in the environment")
        # OpenAI and Azure want max_completion_tokens; most other compatible servers still read max_tokens
        self.limit_field = os.environ.get("KORA_OPENAI_LIMIT_FIELD") or (
            "max_completion_tokens" if azure or self.base.startswith("https://api.openai.com") else "max_tokens")
        self.http = client or httpx.Client(headers=headers, timeout=float(os.environ.get("KORA_OPENAI_TIMEOUT", "180")))

    def model(self, alias: str) -> str:
        return self.cfg.model_id(alias)

    def _post(self, body: dict) -> dict:
        for attempt in range(4):
            r = self.http.post(f"{self.base}/chat/completions", json=body)
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                time.sleep(min(float(r.headers.get("retry-after") or 2 ** attempt), 30))
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"model API {r.status_code}: {r.text[:300]}")
            return r.json()
        raise RuntimeError("model API: no answer after retries")

    def _create(self, system: str, messages: list[dict], model: str, max_tokens: int, tools=None) -> dict:
        body = {"model": self.model(model), "messages": [{"role": "system", "content": system}, *messages],
                self.limit_field: max(max_tokens, self.MIN_TOKENS)}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                                               "parameters": t.get("input_schema") or {"type": "object", "properties": {}}}}
                             for t in tools]
        return self._post(body)

    @staticmethod
    def _usage(r: dict) -> tuple[int, int]:
        u = r.get("usage") or {}
        return u.get("prompt_tokens", 0) or 0, u.get("completion_tokens", 0) or 0

    @staticmethod
    def _text(content) -> str:
        if isinstance(content, list):                 # content blocks from KORA's own messages
            return "".join(b.get("text", "") for b in content if isinstance(b, dict))
        return content or ""

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        msgs = [{"role": m["role"], "content": self._text(m["content"])} for m in messages]
        r = self._create(system, msgs, model, max_tokens)
        tin, tout = self._usage(r)
        return Result(self._text(r["choices"][0]["message"].get("content")), tin, tout)

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "user", "content": task}]
        tin = tout = 0
        for _ in range(max_steps):
            r = self._create(system, messages, model, 4000, tools)
            a, b = self._usage(r); tin += a; tout += b
            msg = r["choices"][0]["message"]
            calls = msg.get("tool_calls") or []
            if not calls:
                return Result(self._text(msg.get("content")), tin, tout)
            messages.append({"role": "assistant", "content": msg.get("content"), "tool_calls": calls})
            for c in calls:
                fn = c.get("function") or {}
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                    if not isinstance(args, dict):
                        raise ValueError("arguments must be a JSON object")
                    out = call_tool(fn.get("name", ""), args)
                except Exception as e:              # the model sees the refusal and can explain it
                    out = f"ERROR: {e}"
                messages.append({"role": "tool", "tool_call_id": c.get("id", ""),
                                 "content": out if isinstance(out, str) else json.dumps(out, default=str)})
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


def make(cfg):
    if cfg.engine == "offline":
        return OfflineEngine(cfg)
    if cfg.engine == "openai":
        return OpenAIEngine(cfg)
    return AnthropicEngine(cfg)
