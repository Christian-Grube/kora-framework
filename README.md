# KORA Framework

**Run AI agents like a well-run company.** KORA (Knowledge-Orchestrated Runtime for Agents) is an open-source framework for putting AI agents to productive work in real organisations: one orchestrator, an elastic pool of parallel workers, skills that carry their own model and permissions, role-based access from your identity provider, gateways to business systems, and a human approval gate.

[Website](https://kora-framework.dev) · [Concept](https://kora-framework.dev/concept.html) · [Get started](https://kora-framework.dev/getting-started.html) · [Live demo](https://kora-framework.dev/demo.html) · [Feasibility check](https://kora-framework.dev/feasibility-check.html) · [Deutsch](https://kora-framework.dev/de/)

> *"Don't build agents, build skills instead."* (Barry Zhang and Mahesh Murag, Anthropic, [talk](https://www.youtube.com/watch?v=CEvIs9y1uog)). KORA builds on this idea and turns it into an operating model: many skills, run in parallel, safely, within budget and under human control.

## Why

Most organisations start with one agent, then build the next, and the next. By agent number ten, knowledge is copied into every prompt, permissions pile up per agent and nobody can audit them, and capacity is fixed while easy work runs on expensive models. KORA replaces "one agent per use case" with **skills on one platform**.

| | One agent per use case | KORA |
|---|---|---|
| Knowledge | copied into every prompt | one versioned knowledge base |
| Permissions | keys per agent, in the prompt | roles from your directory, enforced by gateways |
| Capacity | fixed agents, idle or overloaded | elastic worker pool with ceilings |
| Cost | big model for everything | model per skill, zero tokens when there is nothing to do |
| Outside effects | agent sends, books, deletes | drafts wait at the approval gate |

## Quick start (5 minutes, no API key needed)

```bash
git clone https://github.com/Christian-Grube/kora-framework
cd kora-framework
cp .env.example .env              # add ANTHROPIC_API_KEY, or leave it empty and set KORA_ENGINE=offline
docker compose up --build         # then open http://localhost:8080
```

Without Docker:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .
KORA_HOME=demo KORA_ENGINE=offline kora serve      # monitor on http://localhost:8080
KORA_USER=robin kora ask "Show me the stock and the sales figures for August 1996"
```

The demo company **Totally Rad Trading Co.** (a fictional 1996 retailer: lava lamps, slap bracelets, floppy disks, see-through pagers, 56k modems) ships with a warehouse, a shop, books, a mailbox and purchasing, all with test data. Try it as different people:

| Dev user | Directory groups | KORA roles | Can |
|---|---|---|---|
| `alex` | TR-Staff | staff | stock, customer mail |
| `sam` | TR-Sales | sales | stock, mail, quotes, margins |
| `robin` | TR-Finance, TR-Managers | finance-basic, manager | sales figures (all regions), margins, reorders, **approve drafts** |
| `jo` | TR-Finance-West | finance-west | sales figures, **region west only** |

Ask as `alex` for the sales figures and KORA refuses before any worker starts. Ask as `jo` and the gateway returns only region west. Ask as `sam` for a quote and it waits at the approval gate until `robin` approves it.

## How it works

```
person ── chat / MCP / API (identity from SSO) ──► admission: group → KORA role → allowed skills
                                                        │
                                   orchestrator (plans jobs, no data access, no tools)
                                                        │
scheduler (cron, no AI) ──────────────────────────► job queue ──► worker pool (parallel, ceilings per model)
                                                                     │  pre-check: 0 tokens if nothing to do
                                                                     ▼
                                       gateway (identity from the job, fixed commands, secrets, scope, audit)
                                                                     │
                                                       business systems (SAP, shop, mail, books …)
                                                                     │
                                       draft commands ──► approval gate ──► human approves ──► applied
```

- **Orchestrator** ([`kora/runtime.py`](kora/runtime.py)): reads the message, the conversation and the skill catalogue and returns a plan of jobs. It never touches data. When all jobs of a turn are done it writes one answer.
- **Job queue** ([`kora/store.py`](kora/store.py)): SQLite table; every job has a number, skill, task, identity, model, status, result and token count.
- **Worker pool**: starts one worker per job below `max_workers` and `max_per_model`; prompt jobs before scheduled ones.
- **Skills** ([`demo/skills`](demo/skills)): `SKILL.md` files with front matter (`model`, `permission`, `gateways`, `precheck`, `knowledge`) and an instruction.
- **Roles** ([`demo/roles.yaml`](demo/roles.yaml)): directory group → KORA role → skills, plus data scope and approver flag.
- **Access** ([`kora/access.py`](kora/access.py)): dev users or OIDC tokens (Entra ID, SAP Cloud Identity Services, Okta, Keycloak); admission before a job is queued.
- **Gateways** ([`kora/gateway.py`](kora/gateway.py), [`demo/gateways`](demo/gateways)): the only way to a system. Commands have a level (`read`, `draft`, `act`); the identity comes from the job, never from the worker; every call is audited; `draft` commands create approvals.
- **Engines** ([`kora/engine.py`](kora/engine.py)): Claude API with tool use, or an offline engine without any model for demos and tests.
- **API, monitor, MCP, CLI** ([`kora/server.py`](kora/server.py), [`kora/monitor`](kora/monitor), [`kora/mcp_server.py`](kora/mcp_server.py), [`kora/cli.py`](kora/cli.py)).

## Use KORA in your company

1. Copy `demo/` to a folder of your own and set `KORA_HOME` to it.
2. Describe the company in `knowledge/*.md`.
3. Write a gateway per system in `gateways/*.py` (see [`demo/gateways/totally_rad.py`](demo/gateways/totally_rad.py)). Use your platform's secret store (`ctx.secret`); prefer user propagation (for example SAP BTP destinations with principal propagation).
4. Write skills in `skills/<name>/SKILL.md`; start read-only.
5. Map your directory groups to KORA roles in `roles.yaml`.
6. Switch `auth.mode` to `oidc` with your issuer, JWKS URL and audience.
7. Connect people: MCP (`kora mcp`), your chat, or the API. Run a pilot and measure.

Details, including identity propagation and connecting SAP through BTP, are in the [concept](https://kora-framework.dev/concept.html#access) and the [getting-started guide](https://kora-framework.dev/getting-started.html).

### Connect an MCP client

```json
{
  "mcpServers": {
    "kora": { "command": "kora", "args": ["mcp"], "env": { "KORA_URL": "http://localhost:8080", "KORA_USER": "robin" } }
  }
}
```

In production, use `KORA_TOKEN` with a token for KORA's application registration instead of `KORA_USER`.

## REST API for systems that can only call an API

Chat assistants, low-code platforms, workflow engines and ticket systems often cannot speak MCP or OIDC. For them KORA offers a small, stable REST API with an OpenAPI description at `/openapi.json` (interactive docs at `/docs`), ready to import as a tool or action.

```bash
curl -s http://localhost:8080/v1/ask \
  -H "X-API-Key: $KORA_KEY_CHAT" -H "X-KORA-On-Behalf-Of: robin" \
  -H "Content-Type: application/json" \
  -d '{"question": "Show me the stock and the sales figures for August 1996"}'
```

```json
{"answer": "...", "status": "answered", "conversation_id": 1, "turn_id": 1,
 "jobs": [{"skill": "sales-report", "status": "done"}, {"skill": "stock-keeper", "status": "done"}],
 "pending_approvals": []}
```

| Method | Path | operationId | Purpose |
|---|---|---|---|
| POST | `/v1/ask` | `askKora` | ask or give a task; waits up to `timeout_seconds` (default 120) |
| GET | `/v1/answers/{turn_id}` | `getAnswer` | fetch an answer that took longer |
| GET | `/v1/skills` | `listMySkills` | what the caller may ask for |
| GET | `/v1/health` | `health` | liveness, no authentication |

API keys are declared in `kora.yaml` under `api_keys`; the secret itself stays in an environment variable. A key either stands for **one technical identity with its own roles** (for example a reporting tool), or, for a **trusted system** that already knows who is typing, it may name the person in `X-KORA-On-Behalf-Of`. KORA then applies exactly that person's roles, and the audit log records both the person and the key. Send the key as `X-API-Key` or as `Authorization: Bearer`. Set `KORA_PUBLIC_URL` for the server address in the OpenAPI file and `KORA_CORS_ORIGINS` if a browser calls KORA directly. For production, prefer a token per person (OIDC); keys are the bridge for systems that cannot pass one.

## Internal API

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/ask` | `{"text": "...", "conversation": 12?, "wait": 60?}` → turn with jobs and answer |
| GET | `/api/turns/{id}` | status and answer of a turn (own conversations only) |
| GET | `/api/whoami` | identity, roles, scope and allowed skills |
| GET | `/api/approvals` | pending drafts |
| POST | `/api/approvals/{id}/approve` · `/reject` | decide (roles with `approver: true`) |
| GET | `/api/audit` | audit log (approvers) |
| GET | `/api/status` | queue, workers, approvals, today's counters (monitor) |

OpenAPI docs at `/docs`.

## Tests

```bash
pip install -e ".[test]" && pytest
```

## Status and roadmap

Version 1.0. The pattern runs in daily production at a small online retailer; this repository is a clean reimplementation with a fictional company. Next: engine adapters for SAP Generative AI Hub, Azure OpenAI and Amazon Bedrock; process isolation per worker (separate OS user or container); Kubernetes manifests; skill lifecycle tooling. See [CONTRIBUTING.md](CONTRIBUTING.md).

## Contact

Questions, pilots, ideas: **chris@kora-framework.dev**, or open an [issue](https://github.com/Christian-Grube/kora-framework/issues).

## Author and licence

Created by Christian Grube. Licensed under the [Apache License 2.0](LICENSE). If you use KORA in research or a product, see [CITATION.cff](CITATION.cff).
