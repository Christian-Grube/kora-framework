"""Command line: kora serve | gateway | ask | status | approvals | approve | reject | mcp | check"""
from __future__ import annotations
import argparse, json, os, sys
import httpx


def _c():
    h = {}
    if os.environ.get("KORA_TOKEN"):
        h["Authorization"] = "Bearer " + os.environ["KORA_TOKEN"]
    h["X-KORA-User"] = os.environ.get("KORA_USER", "")
    return httpx.Client(base_url=os.environ.get("KORA_URL", "http://localhost:8080"), headers=h, timeout=300)


def main(argv=None):
    p = argparse.ArgumentParser(prog="kora", description="KORA command line")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("serve", help="run API, pool, scheduler and monitor")
    sub.add_parser("gateway", help="run the gateway service, the only process with system credentials")
    sub.add_parser("mcp", help="run the MCP server on stdio")
    sub.add_parser("check", help="validate kora.yaml, roles, skills and gateways")
    a = sub.add_parser("ask", help="ask KORA and wait for the answer"); a.add_argument("text"); a.add_argument("--conversation", type=int)
    sub.add_parser("status", help="queue, workers, approvals")
    sub.add_parser("approvals", help="pending approvals")
    for d in ("approve", "reject"):
        x = sub.add_parser(d); x.add_argument("id", type=int)
    sub.add_parser("whoami")
    args = p.parse_args(argv)

    if args.cmd == "serve":
        from .server import main as serve; serve(); return
    if args.cmd == "gateway":
        from .gateway_server import main as gw; gw(); return
    if args.cmd == "mcp":
        from .mcp_server import main as mcp; mcp(); return
    if args.cmd == "check":
        from . import config
        from .runtime import Kora
        cfg = config.load(); k = Kora(cfg)
        from . import gateway as g
        print(f"company: {cfg.company}\nengine:  {cfg.engine}\nskills:  {', '.join(k.skills)}")
        print(f"gateways: {g.BACKEND.kind}" + (f" ({cfg.gateway_url})" if cfg.gateway_url else "") + f", {len(g.BACKEND.catalog())} commands")
        for r, spec in cfg.roles.items():
            missing = [s for s in spec.get("skills", []) if s not in k.skills]
            print(f"role {r}: {spec.get('skills')}" + (f"  UNKNOWN: {missing}" if missing else ""))
        for g, roles in cfg.mapping.items():
            print(f"group {g} -> {roles}")
        print("ok"); return
    with _c() as c:
        if args.cmd == "ask":
            r = c.post("/api/ask", json={"text": args.text, "conversation": args.conversation, "wait": 240})
            r.raise_for_status(); d = r.json()
            for j in d["jobs"]:
                print(f"  #{j['id']} {j['skill']:<16} {j['model']:<7} {j['status']}" + (f"  {j['error']}" if j.get("error") else ""))
            print(); print(d["answer"] or f"(still {d['status']}, turn {d['turn']})")
            print(f"\nconversation {d['conversation']}")
        elif args.cmd == "status":
            print(json.dumps(c.get("/api/status").json(), indent=1, default=str))
        elif args.cmd == "approvals":
            r = c.get("/api/approvals"); r.raise_for_status()
            for a in r.json():
                print(f"#{a['id']}  job {a['job']}  {a['gateway']}.{a['command']}  for {a['user']}\n    {a['summary']}")
        elif args.cmd in ("approve", "reject"):
            r = c.post(f"/api/approvals/{args.id}/{args.cmd}"); print(r.status_code, r.text)
        elif args.cmd == "whoami":
            print(json.dumps(c.get("/api/whoami").json(), indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
