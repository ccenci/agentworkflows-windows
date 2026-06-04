# Repository instructions

This repository is the **agentic workflow runner** — a Python CLI engine that
drives multi-agent LLM workflows defined in YAML over AgentBus.

## What this repo is (and is not)

- This repo is the **generic engine**. It knows nothing about Bitbucket, Jira,
  code review, or any specific task domain.
- Workflow definitions (`workflow.yaml`, prompt templates, Dockerfiles) live in
  **separate workflow packages** that build container images `FROM` the runner
  base image. Do not add workflow-specific logic here.
- The runner's job is: load YAML → start agents → drive stages → collect
  criteria → write summary.

## Key source files

```
runner/
  cli.py             — Typer CLI: `runner run` and `runner validate`
  run.py             — Top-level orchestrator: execute()
  workflow.py        — Workflow YAML loading and frozen dataclasses
  bus.py             — AgentBus CLI subprocess wrapper (BusClient)
  agents.py          — Agent process lifecycle (AgentManager, render_bootstrap)
  stages.py          — Stage state machine (StageRunner, EventCriterionState)
  prompts/agent-bootstrap.md  — Bootstrap prompt template delivered to agents
  schemas/workflow-v1.json    — JSON Schema for workflow.yaml
```

Dependency order (no circular deps):
`cli → run → {workflow, bus, agents, stages} → {workflow, bus}`

## Documentation

All detailed documentation lives in `docs/`. Start here:

| Purpose | Path |
| --- | --- |
| User manual (quickstart, reference, agent guide) | `docs/manual/` |
| Architecture overview | `docs/designs/arch-overview.md` |
| Functional requirements (FR-001–FR-020) | `docs/requirements/functional-requirements.md` |
| Acceptance test plan | `docs/testplans/acceptance-test-plan.md` |

Read `docs/designs/arch-overview.md` before making structural changes.

## Implementation conventions

- Python 3.12+. No third-party dependencies beyond those declared in
  `pyproject.toml` (`PyYAML`, `jsonschema`, `typer`, `agent-bus`).
- Frozen dataclasses for all data model objects (`Workflow`, `AgentSpec`,
  `StageSpec`, etc.). Do not change them to mutable without a reason.
- No comments in code unless the *why* is non-obvious. Do not add docstrings or
  type annotations to code you did not change.
- `runner/` is the installable package. Generic engine concerns only.
- Tests live in `tests/`. Run with `pytest`.

## AgentBus integration

- The runner wraps the `agent-bus` CLI as a subprocess. It does not import the
  AgentBus Python API directly — this keeps the runner decoupled from the
  AgentBus release cycle.
- `BusClient` in `bus.py` is the only place the bus is touched. Do not call
  `agent-bus` CLI directly from other modules.
- Bus scope for every run: `{workflow.name}.{run_id}`.
- Standard event types the runner uses: `WORKFLOW_START`, `AGENT_READY`,
  `STAGE_START`, `STAGE_INSTRUCTION`, `STAGE_COMPLETE`, `STAGE_FAILED`,
  `WORKFLOW_COMPLETE`, `WORKFLOW_ABORT`.

## Run directory layout

Every run writes to a dedicated directory:

```
{run_dir}/
  workflow.yaml          — audit copy
  inputs.normalized.json — merged inputs
  summary.json / .md     — run outcome
  bus/                   — AgentBus server socket, storage, logs
  agents/{name}/         — bootstrap.md, pid, stdout.log, stderr.log
  stages/{id}/           — instructions/{agent}.md, outputs/, status.json
  artifacts/             — staging area for declared artifacts
```

Do not write run state outside this tree.

## Model policy

- Agents declared `permission: review_only` MUST NOT produce code changes or
  file edits. The runner enforces this by setting `AGENTIC_AGENT_PERMISSION`.
- Only agents declared `permission: code_suggestion_allowed` may propose
  patches.
- The runner itself never interprets agent output as a patch.

## Workflow YAML schema

The schema is at `runner/schemas/workflow-v1.json` (JSON Schema Draft 2020-12).
Always validate against the schema before trusting a workflow document.
Required top-level keys: `apiVersion`, `kind`, `metadata`, `agents`, `stages`.

## Secrets

- Never commit API keys, tokens, or passwords.
- Model credentials (`COPILOT_PROVIDER_API_KEY`, etc.) are runtime env vars
  injected by the caller. The runner forwards them to agents via
  `model.api_key_env` remapping — never hardcode them.
- Do not log secrets or include them in bus event bodies.
