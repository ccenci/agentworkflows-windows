# Agentic Workflow Runner — manual

The runner is a command-line orchestration engine for multi-agent LLM workflows. It loads a `workflow.yaml`, starts all declared agent processes, drives them through numbered stages over AgentBus, and writes artifacts and a summary to a per-run directory.

## Start here

| Page | Use it for |
| --- | --- |
| [Quickstart](quickstart.md) | Install the runner, validate a workflow, and execute your first run. |
| [Workflow reference](workflow-reference.md) | Every YAML field, type, constraint, and annotated example. |
| [Agent guide](agent-guide.md) | How agents receive instructions, what events they send and receive, and how the permission model works. |
| [Run directory layout](run-directory.md) | What the runner writes to disk, where to find logs, outputs, and artifacts. |
| [CLI reference](cli-reference.md) | `runner run` and `runner validate` options, exit codes, and dry-run mode. |
| [Troubleshooting](troubleshooting.md) | Common failure modes and how to diagnose them. |

## What to know before you begin

- **AgentBus is a dependency.** The runner starts an `agent-bus` server as a subprocess. The `agent-bus` CLI must be on `PATH` before `runner run` is invoked.
- **Stages are sequential.** The runner drives stages in declaration order. Stage `N+1` does not begin until stage `N` completes or the run aborts.
- **Agents run in parallel throughout the whole run.** All agents are spawned before the first stage, receive stage instructions via bus events, and remain alive until `WORKFLOW_COMPLETE` or `WORKFLOW_ABORT`.
- **Each run writes to its own directory.** Pass `--run-dir` to control where. The directory is created if it does not exist.
- **Workflow packages live elsewhere.** This runner is the base engine. Workflow definitions (`workflow.yaml`, prompt templates, Dockerfiles) live in separate packages that build container images `FROM` the runner base image.
