# KORA Framework

**Knowledge-Orchestrated Runtime for Agents.** An open framework for running AI agents in real companies.

- **One orchestrator** talks to people, splits requests into jobs and gathers one answer. It has no data access.
- **An elastic worker pool** runs jobs in parallel, below a ceiling a human sets.
- **Skills carry their own model and permissions** (open `SKILL.md` format plus `model`, `permission`, `tool`, `precheck`, `knowledge`).
- **Permissions are enforced by the system**, not by the prompt.
- **Pre-checks without AI**: scheduled jobs with nothing to do cost zero tokens.
- **Nothing leaves without a human**: drafts and proposals wait at an approval gate.

Website: https://kora-framework.dev · Concept: [docs/concept.html](docs/concept.html) · Feasibility check: [docs/feasibility-check.html](docs/feasibility-check.html) · Live demo: [docs/demo.html](docs/demo.html)

## Status

Concept public. The reference implementation runs in daily production at a small online retailer and is being prepared for release together with a fictional demo company (Totally Rad Trading Co.).

## Author

Created by Christian Grube. Licensed under the Apache License 2.0.
