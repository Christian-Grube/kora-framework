# AGENTS.md

Guidance for AI coding agents (Claude Code, Codex, Copilot, Cursor and others) working in this repository.

## What this is
KORA is a framework for running AI agents in companies: orchestrator, job queue, elastic worker pool, skills with model and permission, role-based admission, gateways to business systems, approval gate. Python 3.11+, FastAPI; SQLite, PostgreSQL or SAP HANA Cloud; models of any vendor (Anthropic SDK, or any OpenAI-compatible endpoint).

## Map
- `kora/runtime.py`: orchestrator (plan, gather), worker pool, scheduler, status. Start here.
- `kora/access.py`: identity (dev users, OIDC), group → role → skill mapping, admission, and the rights of a role (`approver`, `monitor`, `skill_library`, `admin`).
- `kora/library.py`: the skill library: proposals, release by a second person, versions, pause. Released versions lie over the files in `skills/`.
- `kora/gateway.py`: gateway framework, permission levels, approvals, audit.
- `kora/engine.py`: the tool-use loops: AnthropicEngine (Claude on four platforms), OpenAIEngine (chat completions), OfflineEngine (no model); Router picks the engine per model alias.
- `kora/store.py`: schema and queue claiming for SQLite, PostgreSQL and SAP HANA Cloud; several instances share one database.
- `kora/vault.py`: privacy mode. Questions, answers and results live in memory only; the database holds metadata.
- `kora/schema.py`: the known keys of every configuration file and the checks between the files. A new key goes here first.
- `kora/gateway_server.py`, `kora/ticket.py`: the gateway service (the only process with credentials) and the signed tickets it checks.
- `kora/connectors.py`, `kora/mcp_client.py`, `kora/a2a.py`: gateways from YAML: REST/OData, MCP servers, A2A agents (and KORA as an A2A server).
- `kora/guard.py`: detection of manipulated text in gateway results.
- `kora/lint.py`, `kora/contracts.py`, `kora/bench.py`: similar skills and routing tests, contract tests against OpenAPI, load measurement.
- `kora/server.py`: `/v1` REST API for API-only systems (API keys, OpenAPI) and the internal `/api`.
- `kora/cli.py`, `kora/mcp_server.py`, `kora/monitor/` (the dashboard: `index.html`, `kora.css`, `kora.js`; no framework, no build step, no inline script or style): front ends.
- `tools/demo_site.py`: copies the dashboard to `docs/assets/dashboard/` and records the run the website demo replays. Run `python tools/demo_site.py build` after every change in `kora/monitor/`; a test fails otherwise.
- `demo/`: a complete example project (kora.yaml, roles.yaml, skills, gateways, knowledge).
- `docs/`: the website (GitHub Pages), concept and feasibility check, in English and German (`docs/de/`).
- `tests/`: end-to-end tests with the offline engine.

## Rules that must hold
1. Workers never receive tokens or passwords, and cannot choose an identity: the prompt names the person, but gateways read identity, roles and scope from the job in the store, not from anything the model says.
2. Admission happens before a job is queued (`Access.admit`). Never move it into a prompt.
3. Commands with level `draft` must not change anything; they return `{"summary", "payload"}` and the change happens in the `on_approve` handler after a human decision.
4. Every gateway call and every decision is written to the audit table, as metadata. No question, answer or result goes into the database or a log (privacy mode is the default).
5. The orchestrator has no tools and no data access.
6. A configuration key that is not in `kora/schema.py` stops the start. Never read a key with `.get()` that the schema does not know.

## Commands
- Run tests: `pip install -e ".[test]" && pytest`
- Run the demo without a model: `KORA_HOME=demo KORA_ENGINE=offline kora serve`
- Validate a project: `KORA_HOME=<dir> kora check`

## Style
Small modules, plain functions, no framework magic. Docstrings explain why. Keep the demo company fictional; never add real company data.
