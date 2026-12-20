"""Engines run the model. KORA ships two:

- AnthropicEngine: the Claude API with tool use (needs ANTHROPIC_API_KEY).
- OfflineEngine: no model at all. Plans by keywords and calls the skill's commands with defaults.
  It exists so that the demo runs without any key and so that tests are deterministic.

Other engines (Claude Code CLI, SAP Generative AI Hub, Azure OpenAI, Bedrock) implement the same three methods.
"""
from __future__ import annotations
import json, os, random, re, time
from dataclasses import dataclass


@dataclass
class Result:
    text: str
    tokens_in: int = 0
    tokens_out: int = 0


class AnthropicEngine:
    def __init__(self, cfg):
        import anthropic
        self.cfg = cfg
        self.client = anthropic.Anthropic()

    def complete(self, system: str, messages: list[dict], model: str, max_tokens: int = 2000) -> Result:
        r = self.client.messages.create(model=self.cfg.model_id(model), max_tokens=max_tokens, system=system, messages=messages)
        text = "".join(b.text for b in r.content if b.type == "text")
        return Result(text, r.usage.input_tokens, r.usage.output_tokens)

    def work(self, system: str, task: str, tools: list[dict], call_tool, model: str, max_steps: int = 12) -> Result:
        messages = [{"role": "user", "content": task}]
        tin = tout = 0
        for _ in range(max_steps):
            kw = {"tools": tools} if tools else {}
            r = self.client.messages.create(model=self.cfg.model_id(model), max_tokens=4000, system=system, messages=messages, **kw)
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
