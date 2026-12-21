"""Load measurement: how much time does KORA itself add, and how does it behave with many people at once?

`kora bench` starts KORA with the demo company in a temporary folder, with the offline engine instead of a
model, and lets simulated people ask questions over the real HTTP API at the same time (ask, then poll the
turn, as a chat front end does). The model's thinking time is simulated (--model-seconds), so the run costs
nothing and measures exactly what KORA adds: API, admission, queue, pool, gateway calls, audit, gathering.

It does not measure the model. With a real model, add the model's own response time per job; the pool
ceiling (--workers) then decides how many jobs think at the same time.
"""
from __future__ import annotations
import asyncio, os, shutil, socket, tempfile, time
from pathlib import Path

QUESTIONS = ["How much stock do we have?", "Show me the stock and the sales figures for August 1996",
             "What is our margin on the windbreaker?", "Which products are below minimum?"]
USERS = ["robin", "alex", "sam", "jo"]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    v = sorted(values)
    return v[min(len(v) - 1, int(round(p / 100 * (len(v) - 1))))]


def demo_home() -> Path:
    """The demo company to copy: next to the package in a source checkout, else KORA_HOME (the container image
    keeps it in /app/demo). A plain pip install has no demo; then say so instead of failing on a missing path."""
    for p in (Path(__file__).resolve().parent.parent / "demo", Path(os.environ.get("KORA_HOME", "") or "/nonexistent")):
        if (p / "kora.yaml").exists() and (p / "skills").is_dir():
            return p
    raise SystemExit("kora bench needs the demo company: run it from a source checkout or set KORA_HOME to the demo folder")


def run(users: int = 20, questions: int = 5, model_seconds: float = 0.0, workers: int = 20, poll: float = 0.5) -> dict:
    """KORA runs in its own process (as in production); this process only plays the people."""
    import httpx, subprocess, sys
    from .store import Store
    root = demo_home()
    tmp = Path(tempfile.mkdtemp(prefix="kora-bench-"))
    home = tmp / "demo"
    shutil.copytree(root, home, ignore=shutil.ignore_patterns("*.db*", "__pycache__"))
    port = _free_port()
    env = {k: v for k, v in os.environ.items() if k not in ("KORA_GATEWAY_URL", "ANTHROPIC_API_KEY")}
    env.update(KORA_HOME=str(home), KORA_ENGINE="offline", KORA_OFFLINE_DELAY=str(model_seconds),
               KORA_MAX_WORKERS=str(workers), KORA_DB=str(tmp / "kora.db"), KORA_HOST="127.0.0.1", KORA_PORT=str(port))
    db_target = env.get("KORA_DB_URL") or str(tmp / "kora.db")     # with KORA_DB_URL set, bench a database server
    proc = subprocess.Popen([sys.executable, "-c", "from kora.server import main; main()"], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(200):
            try:
                if httpx.get(base + "/v1/health", timeout=1).status_code < 500:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(0.1)
        else:
            raise RuntimeError("KORA did not start")
        lat, errors = [], 0

        async def person(i: int, client):
            nonlocal errors
            who = {"X-KORA-User": USERS[i % len(USERS)]}
            await asyncio.sleep(i * 0.01)                    # people do not press enter in the same millisecond
            for q in range(questions):
                t0 = time.perf_counter()
                r = await client.post("/api/ask", json={"text": QUESTIONS[(i + q) % len(QUESTIONS)]}, headers=who)
                if r.status_code != 200:
                    errors += 1; continue
                turn = r.json()["turn"]
                while True:
                    await asyncio.sleep(poll)
                    t = (await client.get(f"/api/turns/{turn}", headers=who)).json()
                    if t.get("status") in ("answered", "failed"):
                        break
                if t["status"] != "answered":
                    errors += 1
                lat.append(time.perf_counter() - t0)

        async def main():
            limits = httpx.Limits(max_connections=users + 10, max_keepalive_connections=users + 10)
            async with httpx.AsyncClient(base_url=base, timeout=300, limits=limits) as c:
                await asyncio.gather(*(person(i, c) for i in range(users)))

        t0 = time.perf_counter()
        asyncio.run(main())
        wall = time.perf_counter() - t0
    finally:
        proc.terminate()
        proc.wait(10)
    db = Store(db_target)
    jobs = [(r["w"], r["r"]) for r in db.q("SELECT started-created w, finished-started r FROM jobs "
                                             "WHERE started IS NOT NULL AND finished IS NOT NULL")]
    db.close()
    shutil.rmtree(tmp, ignore_errors=True)
    waits = [w for w, _ in jobs]
    work = [r for _, r in jobs]
    return {"users": users, "questions_each": questions, "model_seconds": model_seconds, "workers": workers, "poll_seconds": poll,
            "requests": len(lat) + errors, "errors": errors, "jobs": len(jobs), "seconds": round(wall, 2),
            "answers_per_second": round(len(lat) / wall, 1) if wall else None,
            "answer_p50": round(_pct(lat, 50), 3), "answer_p95": round(_pct(lat, 95), 3), "answer_max": round(max(lat), 3) if lat else None,
            "queue_wait_p50": round(_pct(waits, 50), 3), "queue_wait_p95": round(_pct(waits, 95), 3),
            "job_run_p50": round(_pct(work, 50), 3), "job_run_p95": round(_pct(work, 95), 3),
            "note": "model excluded: offline engine; job_run = KORA + gateways + simulated model time; "
                    "answer times include the polling interval of the simulated front end"}
