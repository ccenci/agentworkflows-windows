# Requirements

This folder captures product requirements for the agentic workflow runner.

## Document map

| Document | Purpose |
| --- | --- |
| [product-overview.md](product-overview.md) | Product vision, users, core concepts, MVP scope, and non-goals. |
| [functional-requirements.md](functional-requirements.md) | Required product capabilities and acceptance criteria (FR-001–FR-020). |

## MVP summary

The first finished product must provide a YAML-driven runner that:

1. Loads and validates a workflow YAML against a versioned JSON schema.
2. Starts an AgentBus server and all declared agent processes at run start.
3. Delivers a rendered bootstrap prompt to each agent via stdin.
4. Drives stages in declaration order, dispatching instructions over AgentBus.
5. Evaluates configurable event and file completion criteria per stage.
6. Aborts on any stage failure and cleans up all child processes.
7. Writes audit files, per-stage outcomes, and a human-readable summary.

## Out of scope for MVP

1. Parallel stage execution.
2. Retry or resume of failed stages.
3. MCP server or API interface.
4. Web UI or live dashboard.
5. Distributed or containerised agent execution beyond a single host.
6. Built-in secret management (secrets are injected via environment variables by the caller).
