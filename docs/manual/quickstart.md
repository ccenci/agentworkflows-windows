# Agentic Workflow Runner — quickstart

Use this page to install the runner, validate a workflow, and execute your first run.

## Requirements

| Requirement | Notes |
| --- | --- |
| Python 3.12 or later | The runner targets Python 3.12+. |
| `agent-bus` CLI on `PATH` | The runner starts and stops an `agent-bus` server as a subprocess. Install from the [AgentBus](https://github.com/ciena/agentbusmcp) package. |
| A `workflow.yaml` | See [Workflow reference](workflow-reference.md). |
| Agent subprocess | An executable that follows the [Agent guide](agent-guide.md) event loop. The default is `/opt/agentic/llm-agent.sh`; override per-agent via `command`. |

## Install the runner

From a source checkout:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
```

Confirm the CLI is available:

```bash
runner --help
```

## Validate a workflow

Check a workflow YAML against the schema before running it:

```bash
runner validate /path/to/workflow.yaml
```

Exit `0` prints:

```text
OK: workflow=my-workflow agents=3 stages=2
```

Exit `1` prints a validation error with enough context to fix it.

## Execute a run

```bash
runner run /path/to/workflow.yaml \
  --input /path/to/inputs.yaml \
  --run-dir /path/to/run
```

The runner:

1. Validates the workflow and normalises inputs.
2. Creates the run directory tree.
3. Starts an `agent-bus` server scoped to this run.
4. Spawns all declared agent processes and delivers a bootstrap prompt to each via stdin.
5. Waits for every agent to emit `AGENT_READY`.
6. Drives stages in declaration order.
7. Checks artifacts, emits `WORKFLOW_COMPLETE`, and writes a summary.

## Inspect the results

After a run finishes:

```bash
# Human-readable summary with per-stage durations and artifact checklist
cat /path/to/run/summary.md

# Machine-readable summary
cat /path/to/run/summary.json

# Per-stage outcome
cat /path/to/run/stages/<stage-id>/status.json

# Agent transcript
cat /path/to/run/agents/<agent-name>/stdout.log
cat /path/to/run/agents/<agent-name>/stderr.log

# Bus event history
cat /path/to/run/bus/server.log
```

See [Run directory layout](run-directory.md) for the full tree.

## Try a dry run

Dry-run mode validates, renders bootstrap prompts, and logs what would happen — without starting the bus or agents:

```bash
runner run /path/to/workflow.yaml --dry-run --run-dir /path/to/run
```

Use this to verify inputs, agent command resolution, and prompt rendering before a real execution.

## Join a run interactively

Add `--interactive` to `runner run` to join the bus as the participant `human`
and open a full-screen operator-console TUI. You can watch bus events in a
column-aligned table, inspect agent health and tail logs, reply to messages,
compose new messages (with an optional interrupt flag), and switch between the
bus view and agent view — all while the workflow runs in the background:

```bash
runner run /path/to/workflow.yaml --input /path/to/inputs.yaml --interactive
```

Interactive mode can also be turned on from the inputs file with
`interactive: true`; either source enables it. It requires a real terminal — if
stdin or stdout is not a TTY, the run aborts with `interactive mode requires a
TTY on stdin and stdout`.

In interactive mode, the runner does not enforce agent-ready or stage timeout
deadlines. The human operator supervises the run until completion, manual quit,
or a fatal error.

When a task-based workflow declares `human` in a producer's `approvals`, the
runner requires `--interactive` so the human can review and approve (or comment
on) drafts from the console. A non-interactive run with a human approver fails
fast with a clear error message.

See [CLI reference — Interactive mode](cli-reference.md#interactive-mode) for
the full keybinding reference, view descriptions, and compose-flow details.

## Explore the TUI with a demo workflow

A three-agent demo workflow is included for interactive TUI testing. It produces
realistic bus traffic (progress updates, directed messages, review requests,
human-directed questions) without modifying any tracked files in the
repository. Run it repeatedly to exercise the bus view, agent view, reply flow,
compose flow, and log tailing:

```bash
runner run workflows/tui-demo/workflow.yaml \
  --input workflows/tui-demo/inputs.yaml \
  --interactive
```
