# AGENTS.md

Guidance for AI coding agents (Claude Code, Codex, Copilot, Cursor and others) working in this repository.

## What this is
KORA is a framework for running AI agents in companies: orchestrator, job queue, elastic worker pool, skills with model and permission, role-based admission, gateways to business systems, approval gate. Python 3.11+, FastAPI, SQLite, Anthropic SDK.

## Map
- `kora/runtime.py`: orchestrator (plan, gather), worker pool, scheduler, status. Start here.
- `kora/access.py`: identity (dev users, OIDC), group → role → skill mapping, admission.
- `kora/gateway.py`: gateway framework, permission levels, approvals, audit.
- `kora/engine.py`: AnthropicEngine (tool-use loop) and OfflineEngine (no model).
- `kora/store.py`: SQLite schema and queue claiming.
- `kora/server.py`: `/v1` REST API for API-only systems (API keys, OpenAPI) and the internal `/api`.
- `kora/cli.py`, `kora/mcp_server.py`, `kora/monitor/index.html`: front ends.
- `demo/`: a complete example project (kora.yaml, roles.yaml, skills, gateways, knowledge).
- `docs/`: the website (GitHub Pages), concept and feasibility check, in English and German (`docs/de/`).
- `tests/`: end-to-end tests with the offline engine.

## Rules that must hold
1. Workers never receive tokens, passwords or identities. Gateways read the identity from the job in the store.
2. Admission happens before a job is queued (`Access.admit`). Never move it into a prompt.
3. Commands with level `draft` must not change anything; they return `{"summary", "payload"}` and the change happens in the `on_approve` handler after a human decision.
4. Every gateway call and every decision is written to the audit table.
5. The orchestrator has no tools and no data access.

## Commands
- Run tests: `pytest`
- Run the demo without a model: `KORA_HOME=demo KORA_ENGINE=offline kora serve`
- Validate a project: `KORA_HOME=<dir> kora check`

## Style
Small modules, plain functions, no framework magic. Docstrings explain why. Keep the demo company fictional; never add real company data.
