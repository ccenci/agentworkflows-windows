# Product overview

## Product vision

The agentic workflow runner is a lightweight CLI orchestration engine for multi-agent LLM workflows. It gives workflow authors a declarative YAML format to describe which agents to run, what instructions they receive per stage, and what evidence is required before a stage can advance.

The product should feel like a simple, reliable engine:

1. Describe your workflow in a YAML file.
2. Run it with one CLI command.
3. Find all outputs, logs, and a summary in a structured run directory.

Interactive mode extends that CLI experience into a durable operator console for
long-running runs: a human can watch bus traffic, inspect agent health and log
output, answer workflow requests, and approve or comment on task-stage review
gates without leaving the terminal.

## Problem statement

Multi-agent LLM workflows require coordination: agents must start in the right order, receive the right instructions at the right time, and signal completion or failure so the orchestrator knows when to advance. Without a dedicated runner, this coordination is ad-hoc — shell scripts, manual timing, or custom glue code that is hard to reproduce or debug.

The runner provides a general-purpose engine that handles the lifecycle and coordination boilerplate so workflow authors focus on prompt engineering and agent behaviour.

## Target users

| User | Need |
| --- | --- |
| Workflow authors | Define and iterate on multi-agent workflows in YAML. |
| Agent/LLM developers | Integrate an agent subprocess with the runner's bootstrap protocol and event loop. |
| Operators / CI systems | Execute workflows reliably, inspect run artifacts, and integrate with existing pipelines. |
| Interactive operators / reviewers | Monitor live workflow state, inspect agent logs, and respond to workflow questions or review gates from the terminal UI. |

## Core concepts

| Concept | Definition |
| --- | --- |
| Workflow | A YAML document declaring agents, stages, inputs, and artifacts. Validated against a versioned JSON schema. |
| Agent | A long-lived subprocess that receives a bootstrap prompt via stdin and communicates over AgentBus. Agents run throughout the entire workflow, not just during their assigned stages. |
| Stage | A unit of work dispatched to one or more agents. Stages execute sequentially in declaration order. |
| Completion criterion | A declared condition that must be true before a stage can advance. Either an event criterion (a set of agents emitting a specific event type) or a file criterion (a file existing at a minimum size). |
| Run | A single execution of a workflow. Each run has a unique `run_id` and scope. |
| Scope | The AgentBus namespace for a run: `{workflow.name}.{run_id}`. All bus events for a run share this scope. |
| Bootstrap prompt | A Markdown document delivered to each agent via stdin at startup. Defines the agent's identity, role, permission, and event loop. |
| Permission | Either `review_only` (no code changes) or `code_suggestion_allowed`. Passed to the agent as `AGENTIC_AGENT_PERMISSION`. |
| Run directory | The directory where all run state is written: audit files, bus events, agent logs, stage outputs, and the summary. |
| Artifact | A declared output file that the runner checks for presence at the end of the run. |
| Interactive console | The terminal UI used in interactive mode to inspect bus events, review agent status, tail agent logs, and send human-originated bus events. |

## MVP scope

The MVP must include:

1. Workflow YAML loading and JSON schema validation.
2. Input normalisation (required fields, defaults, supplied overrides).
3. AgentBus server management (start, health check, stop).
4. Agent process management (spawn, bootstrap delivery, shutdown, liveness check).
5. Stage sequential dispatch (STAGE_INSTRUCTION per agent, STAGE_START broadcast).
6. Event completion criteria evaluation (source-set and count semantics).
7. File completion criteria evaluation (existence and minimum size).
8. Stage failure detection and run abort (STAGE_FAILED event).
9. Stage timeout enforcement.
10. Artifact presence checking.
11. Run directory layout with audit files and summary.
12. CLI `run` and `validate` commands.
13. Dry-run mode.
14. Permission model enforcement via environment variable.

## MVP non-goals

1. Parallel stage execution.
2. Stage retry or partial resume.
3. MCP or REST API interface.
4. Web UI or live progress dashboard.
5. Built-in secrets management.
6. Multi-host or containerised agent execution.
7. Workflow package build system (container images are built by individual workflow packages).

## Relationship to AgentBus

The runner depends on AgentBus for all inter-process communication. It does not implement its own message bus. The `agent-bus` CLI must be on `PATH`; the runner starts and stops the bus server as a subprocess.

The choice to wrap the CLI rather than import the Python API keeps the runner decoupled from the AgentBus release cycle and allows any installed version of `agent-bus` to be used.
