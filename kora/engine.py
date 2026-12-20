"""Engines run the model. KORA ships two:

- AnthropicEngine: Claude with tool use, on one of four platforms (kora.yaml `engine:`):
    anthropic   the Claude API                      ANTHROPIC_API_KEY (or `ant auth login`)
    bedrock     Claude on Amazon Bedrock            AWS credentials, KORA_AWS_REGION or AWS_REGION
    vertex      Claude on Google Cloud Vertex AI    Google ADC, KORA_VERTEX_PROJECT, KORA_VERTEX_REGION (default global)
    foundry     Claude on Microsoft Foundry (Azure) ANTHROPIC_FOUNDRY_API_KEY, KORA_FOUNDRY_RESOURCE
  The model names in kora.yaml (`models:`) are mapped to each platform's IDs: Bedrock gets the
  "anthropic." prefix, Vertex uses the plain IDs, Foundry uses your deployment names (set them in `models:`).
- OfflineEngine: no model at all. Plans by keywords and calls the skill's commands with defaults.
  It exists so that the demo runs without any key and so that tests are deterministic.

Engines for other model families (Azure OpenAI, SAP Generative AI Hub) implement the same three methods.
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
    raise ValueError(f"unknown engine {platform!r}; use one of {', '.join(PLATFORMS)} or offline")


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
    return OfflineEngine(cfg) if cfg.engine == "offline" else AnthropicEngine(cfg)
