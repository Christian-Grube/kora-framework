"""Before and after: how long the same questions take on two versions of KORA.

    python tools/speed_compare.py run --repo /path/to/kora-old --label before --out before.json
    python tools/speed_compare.py run --repo . --label after --out after.json
    python tools/speed_compare.py compare before.json after.json

`run` starts the example company of the given checkout in this process, with a stand-in for the Claude API that
answers like a model would, only without a network: every model request takes a fixed time to the first token
plus a time per character it writes, every gateway call takes a fixed time. The KORA code is the real one of that
checkout: its planner, pool, chains, tool loop, prompts and answer. So the difference between two runs is what
KORA does differently, not what a model happened to do. The times of a real model differ; the shape does not.

The stand-in plans like a careful orchestrator: one job for a question about one thing, two jobs side by side
for two things, a chain where the second step needs the first. A worker asks for all tools of its skill in one
step and then answers. New settings (read cache, router, ...) are switched on only where the checkout knows them,
and the result lists which ones were on.

No key, no cost, no network. For figures with a real model run the same questions against two installations
and compare `kora speed` (1.25 and later) or the time of /v1/ask.
"""
from __future__ import annotations
import argparse, json, os, shutil, statistics, subprocess, sys, tempfile, threading, time
from pathlib import Path

QUESTIONS = [   # (name, question, plan) - the plan is what the stand-in orchestrator answers
    ("one skill", "How many units of the Tamagotchi are left in stock?",
     [{"id": "s", "skill": "stock-keeper", "task": "Stock of the Tamagotchi"}]),
    ("one skill, again", "And how many Tamagotchis are in stock now?",
     [{"id": "s", "skill": "stock-keeper", "task": "Stock of the Tamagotchi"}]),
    ("two side by side", "Show me the stock levels and the sales of August 1996.",
     [{"id": "s", "skill": "stock-keeper", "task": "All stock levels"},
      {"id": "v", "skill": "sales-report", "task": "Sales of 1996-08"}]),
    ("chain", "Which products run low, and what margin do they make at list price?",
     [{"id": "s", "skill": "stock-keeper", "task": "Products below minimum stock"},
      {"id": "m", "skill": "margin-check", "task": "Margin at list price of the products found", "after": ["s"]}]),
    ("big task", "What margin do the Tamagotchi, the pager, the Discman and the Game Boy make at list price?",
     [{"id": "m", "skill": "margin-check", "task": "Margin at list price of each of these four products: Tamagotchi, pager, Discman, Game Boy"}]),
]
BIG = "each of these four products"
LATENCY = {   # seconds: to the first token, and per 1000 characters written
    "strong": (1.2, 6.0), "standard": (0.6, 3.0), "light": (0.3, 1.5), "gateway": 0.4,
}


def _text(system) -> str:
    if isinstance(system, list):
        return "".join(b.get("text", "") for b in system if isinstance(b, dict))
    return system or ""


class _Block:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class _Usage:
    def __init__(self, tin, tout):
        self.input_tokens, self.output_tokens = tin, tout
        self.cache_read_input_tokens = self.cache_creation_input_tokens = 0


class _Message:
    def __init__(self, content, stop_reason, tin, tout):
        self.content, self.stop_reason, self.usage = content, stop_reason, _Usage(tin, tout)


def _plan_for(question: str) -> list[dict]:
    for _, q, plan in QUESTIONS:
        if q in question:
            return plan
    return []


def _tier(model: str) -> str:
    m = model.lower()
    return "strong" if ("opus" in m or "sonnet" in m) else "light" if "haiku" in m else "standard"


def _wait(model: str, chars: int, on_text=None, text: str = "") -> None:
    first, per_k = LATENCY[_tier(model)]
    time.sleep(first)
    if on_text is None:
        time.sleep(per_k * chars / 1000)
        return
    step = max(1, len(text) // 20)              # streaming: the text arrives in pieces over the same time
    for i in range(0, len(text), step):
        time.sleep(per_k * min(step, len(text) - i) / 1000)
        on_text(text[i:i + step])


def fake_reply(model: str, system, messages, tools=None, on_text=None):
    """What a careful model would answer to this request of KORA, after the time such an answer takes."""
    s = _text(system)
    question = ""
    for m in messages:
        if m["role"] == "user":
            c = m["content"]
            question = c if isinstance(c, str) else question
    if tools:                                   # a worker: all tools in one step, then the answer
        done = any(isinstance(m["content"], list) and any((b.get("type") if isinstance(b, dict) else getattr(b, "type", "")) == "tool_result"
                                                            for b in m["content"]) for m in messages if m["role"] == "user")
        task = messages[0]["content"] if isinstance(messages[0]["content"], str) else ""
        names = [t["name"] for t in tools]
        if BIG in task and "kora_delegate" in names:   # 1.27: one part per product, side by side, then join
            if not done:
                parts = [{"skill": "margin-check", "task": f"part {p}: margin at list price of the {p}"}
                         for p in ("Tamagotchi", "pager", "Discman", "Game Boy")]
                _wait(model, 300)
                return _Message([_Block(type="tool_use", id="d1", name="kora_delegate", input={"jobs": parts})], "tool_use", 1500, 80)
            text = "The four margins: " + "z" * 400
            _wait(model, len(text))
            return _Message([_Block(type="text", text=text)], "end_turn", 3000, len(text) // 4)
        if not done:
            calls = [_Block(type="tool_use", id=f"t{i}", name=t["name"],
                            input={k: v["default"] for k, v in t["input_schema"]["properties"].items() if "default" in v})
                     for i, t in enumerate(tools)]
            _wait(model, 60 * len(calls))
            return _Message(calls, "tool_use", 1500, 60 * len(calls))
        text = "Here is what I found: " + "x" * (1600 if BIG in task else 400)   # four products in one answer
        _wait(model, len(text))
        return _Message([_Block(type="text", text=text)], "end_turn", 2000, len(text) // 4)
    if "Several workers answered" in s:         # the answer that joins several results
        text = "In short: " + "y" * 500
        _wait(model, len(text))
        return _Message([_Block(type="text", text=text)], "end_turn", 1200, len(text) // 4)
    if "Pick the one skill" in s:               # the router of 1.26: one skill, or the planner
        plan = _plan_for(question)
        text = json.dumps({"skill": plan[0]["skill"], "task": plan[0]["task"]} if len(plan) == 1 else {"skill": None})
        _wait(model, len(text))
        return _Message([_Block(type="text", text=text)], "end_turn", 600, len(text) // 4)
    plan = {"answer": "", "not_planned": "", "jobs": _plan_for(question)}   # the planner
    text = json.dumps(plan, indent=1)
    _wait(model, len(text), on_text, text)
    return _Message([_Block(type="text", text=text)], "end_turn", 900, len(text) // 4)


def run(repo: Path, label: str, rounds: int, router: bool = False) -> dict:
    sys.path.insert(0, str(repo))
    os.chdir(repo)
    import kora
    from kora import config, engine, gateway, schema
    home = Path(tempfile.mkdtemp(prefix="kora-speed-")) / "demo"
    shutil.copytree(repo / "demo", home, ignore=shutil.ignore_patterns("*.db*"))
    yaml_path = home / "kora.yaml"
    extra, on = "", []
    if "cache" in getattr(schema, "KORA", set()):
        extra += "\ncache:\n  reads:\n    warehouse.*: 60\n    shop.*: 60\n    books.*: 60\n"
        on.append("read cache")
    if router and "router" in getattr(schema, "ORCHESTRATOR", set()):
        extra += "\norchestrator:\n  router: haiku\n"
        on.append("router")
    yaml_path.write_text(yaml_path.read_text() + extra)
    os.environ.update({"KORA_HOME": str(home), "ANTHROPIC_API_KEY": "sk-ant-not-a-key", "KORA_DB": str(home / "speed.db")})
    os.environ.pop("KORA_ENGINE", None)
    if hasattr(engine.Result, "__dataclass_fields__") and "tool_seconds" in engine.Result.__dataclass_fields__:
        on.append("parallel tool calls")

    def create(self, alias, **kw):
        return fake_reply(alias, kw.get("system"), kw.get("messages") or [], kw.get("tools"))
    engine.AnthropicEngine._create = create
    if hasattr(engine.AnthropicEngine, "_stream"):
        def stream(self, alias, on_text, **kw):
            return fake_reply(alias, kw.get("system"), kw.get("messages") or [], kw.get("tools"), on_text)
        engine.AnthropicEngine._stream = stream
        on.append("streamed plan")
    real_call = gateway.LocalBackend.call

    def slow_call(self, *a, **kw):
        time.sleep(LATENCY["gateway"])
        return real_call(self, *a, **kw)
    gateway.LocalBackend.call = slow_call

    from fastapi.testclient import TestClient
    from kora.runtime import Kora
    from kora.server import create_app
    gateway.REGISTRY.clear()
    k = Kora(config.load(home))
    c = TestClient(create_app(k, start=True))
    times: dict[str, list[float]] = {name: [] for name, _, _ in QUESTIONS}
    try:
        for r in range(rounds):
            for name, q, _ in QUESTIONS:
                began = time.monotonic()
                res = c.post("/api/ask", json={"text": q, "wait": 120}, headers={"X-KORA-User": "robin"})
                took = time.monotonic() - began
                d = res.json()
                status = d.get("status") if isinstance(d, dict) else None
                if res.status_code != 200 or status not in (None, "answered"):
                    raise SystemExit(f"{name}: {res.status_code} {str(d)[:300]}")
                times[name].append(took)
            time.sleep(0.2)
    finally:
        k.stop()
    per = {n: {"median": round(statistics.median(v), 2), "runs": [round(x, 2) for x in v]} for n, v in times.items()}
    every = [x for v in times.values() for x in v]
    return {"label": label, "version": kora.__version__, "on": on, "latency": LATENCY, "rounds": rounds,
            "questions": per, "all": {"median": round(statistics.median(every), 2), "mean": round(statistics.mean(every), 2)}}


def compare(a: dict, b: dict) -> str:
    out = [f"{'question':<22}{a['label'] + ' ' + a['version']:>22}{b['label'] + ' ' + b['version']:>22}{'faster':>10}", "-" * 76]
    for name in a["questions"]:
        x, y = a["questions"][name]["median"], b["questions"].get(name, {}).get("median")
        out.append(f"{name:<22}{x:>20.1f} s{y:>20.1f} s{(1 - y / x) * 100:>9.0f}%" if y else f"{name:<22}{x:>20.1f} s{'–':>22}")
    x, y = a["all"]["mean"], b["all"]["mean"]
    out += ["-" * 76, f"{'mean of all':<22}{x:>20.1f} s{y:>20.1f} s{(1 - y / x) * 100:>9.0f}%", "",
            f"{a['label']}: {', '.join(a['on']) or 'nothing new switched on'}",
            f"{b['label']}: {', '.join(b['on']) or 'nothing new switched on'}",
            f"stand-in model: strong {a['latency']['strong'][0]} s to the first token + {a['latency']['strong'][1]} s per 1000 characters, "
            f"light {a['latency']['light'][0]} s + {a['latency']['light'][1]} s, gateway call {a['latency']['gateway']} s; median of {a['rounds']} rounds"]
    return "\n".join(out)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("--repo", default="."); r.add_argument("--label", default="run")
    r.add_argument("--rounds", type=int, default=3); r.add_argument("--out")
    r.add_argument("--router", action="store_true", help="switch the router on (orchestrator.router: haiku), where the checkout has one")
    r.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    c = sub.add_parser("compare"); c.add_argument("a"); c.add_argument("b")
    args = p.parse_args()
    if args.cmd == "compare":
        print(compare(json.loads(Path(args.a).read_text()), json.loads(Path(args.b).read_text()))); return
    repo = Path(args.repo).resolve()
    if not args.child:                          # a fresh interpreter, so that exactly this checkout's kora is imported
        env = {k: v for k, v in os.environ.items() if not k.startswith("KORA_")}
        env["PYTHONPATH"] = str(repo)
        out = subprocess.run([sys.executable, "-I", str(Path(__file__).resolve()), "run", "--repo", str(repo), "--label", args.label,
                              "--rounds", str(args.rounds), "--child", *(["--router"] if args.router else [])], env=env, capture_output=True, text=True)
        if out.returncode:
            raise SystemExit(out.stderr[-3000:])
        res = json.loads(out.stdout.strip().splitlines()[-1])
        if args.out:
            Path(args.out).write_text(json.dumps(res, indent=1) + "\n")
        print(f"{res['label']} {res['version']}: mean {res['all']['mean']} s, median {res['all']['median']} s ({', '.join(res['on']) or 'nothing new'})")
        return
    import logging
    logging.disable(logging.CRITICAL)
    print(json.dumps(run(repo, args.label, args.rounds, args.router)))


if __name__ == "__main__":
    main()
