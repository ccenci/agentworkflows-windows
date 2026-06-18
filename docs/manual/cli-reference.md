# CLI reference

The runner exposes two commands: `run` and `validate`.

## `runner run`

Execute a workflow.

```
runner run WORKFLOW_PATH [OPTIONS]
```

| Argument / Option | Required | Default | Description |
| --- | --- | --- | --- |
| `WORKFLOW_PATH` | yes | — | Path to the workflow YAML file. |
| `--input`, `-i` | no | none | Path to a YAML file supplying runtime input values. |
| `--run-dir`, `-r` | no | `./run` | Directory for all run output. Created if it does not exist. |
| `--dry-run` | no | `false` | Validate, normalise inputs, and render bootstrap prompts without starting the bus or agents. |
| `--interactive` | no | `false` | Join the bus as participant `human` and open the interactive mail-reader UI. Requires a TTY. See [Interactive mode](#interactive-mode). |
| `--resume` | no | `false` | Reuse an existing `--run-dir`, skipping stages that already completed successfully. See [Resuming a halted run](#resuming-a-halted-run). |
| `--log-level` | no | `info` | Runner log verbosity: `debug`, `info`, `warning`, `error`. |

### Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Workflow completed successfully. All required artifacts are present. |
| `1` | Workflow failed: stage failure, timeout, agent crash, missing artifact, or workflow YAML error. |

On exit `0`, the runner prints:

```text
OK: run <run_id>
```

On exit `1`, the runner prints the failure reason to stderr:

```text
FAILED: RuntimeError: stage fetch-and-review failed: timeout after 300s
```

### Dry-run mode

`--dry-run` resolves the workflow, normalises inputs, renders every agent's bootstrap prompt to disk, and logs what would happen — then exits without starting the bus or spawning any agents. Use it to verify:

- The workflow YAML is valid.
- All required inputs are present.
- All `bootstrap_prompt_file` paths resolve correctly.
- Prompt rendering substitutions produce the expected output (inspect `agents/{name}/bootstrap.md` in the run dir).

```bash
runner run workflow.yaml --input inputs.yaml --run-dir ./dry-run --dry-run
```

### Resuming a halted run

If a run fails partway through — a stage times out, an agent crashes, or you abort
it — you can finish it without redoing the stages that already succeeded. Re-issue
the **same** command against the **same** `--run-dir`, adding `--resume`:

```bash
runner run workflow.yaml --input inputs.yaml --run-dir ./run --resume
```

The runner reads each stage's `stages/<id>/status.json` and skips every stage
that reported `ok: true`, starting fresh from the first stage that did not
complete. Skipped stages still appear in the new `summary.json` (with their
original durations) so the final report is complete.

Notes:

- **Pass the original `WORKFLOW_PATH` and `--input`.** Stage prompt files are
  resolved relative to the workflow file, so resume needs the same workflow
  location, not the audit copy inside the run directory.
- **Each resume gets a fresh `run_id`** (and therefore a fresh bus scope and a
  new `bus/storage/<scope>.jsonl`). The previous attempt's event log is left in
  place for audit; `summary.json` is overwritten to reflect the resumed run.
- **Resume is stage-grained.** The first incomplete stage is re-run in full —
  every agent in that stage receives a fresh `STAGE_INSTRUCTION` and redoes its
  work, reading prior stages' outputs from the run directory. Agents are
  stateless across attempts, so a partially-finished stage is restarted, not
  continued mid-step.
- **Add `--resume` to a fresh directory** and it behaves like a normal run
  (nothing to skip).

### Interactive mode

With `--interactive`, the runner joins the AgentBus as the participant `human`
and opens a full-screen operator-console TUI alongside the running workflow.
Use it to watch all bus traffic live, inspect agent health, reply to messages,
send new messages (optionally as interrupts), and tail agent logs — all without
stopping the run.

Interactive mode is **required** when a task-based workflow declares `human` in
a producer's `approvals`. If the workflow has a human approver and the run is not
interactive, the runner fails fast with:

```text
FAILED: a human approver requires --interactive; this workflow declares 'human' in a producer's approvals but the run is non-interactive
```

Interactive mode can also be enabled from the workflow inputs by setting
`interactive: true`. The effective mode is the logical OR of the `--interactive`
flag and that input value; either one turns it on. The resolved value is written
to `inputs.normalized.json` and made visible to agents, so they know whether to
route review gates to the human.

```bash
runner run workflow.yaml --input inputs.yaml --run-dir ./run --interactive
```

**TTY requirement.** Interactive mode reads keyboard input and needs a real
terminal. If either stdin or stdout is not a TTY (for example, when output is
piped or run under CI), the run aborts immediately with:

```text
FAILED: interactive mode requires a TTY on stdin and stdout
```

Run non-interactively (omit `--interactive` and leave `interactive` unset/false)
in those environments.

**No automatic timeouts.** In interactive mode, the runner does not fail the
run because the AGENT_READY deadline or a stage timeout deadline has elapsed.
The human operator supervises the run — it continues until the user quits, the
workflow completes normally, an agent explicitly reports failure, or a fatal
infrastructure error occurs. Dead or non-ready agents are surfaced in the agent
view rather than auto-failing the run.

#### Views

The TUI has two top-level views. Switch between them with `b` (bus) and `a`
(agent). The header line always shows which view is active.

##### Bus view

The bus view is the primary event-monitoring interface. It shows all AgentBus
events in a scrollable **table** with aligned columns, and supports replying to
and composing new messages.

The TUI is divided into three regions:

- **Header** — one line showing the current run ID and a compact key hint,
  including the active view.
- **Main area** — the scrollable message table (with a pinned header row),
  message detail, or the split detail+compose pane.
- **Footer** — the current mode hint, a status message, or a keybinding hint.

All AgentBus events appear in the unified message table as they arrive, newest
at the bottom. Messages addressed to `human` are shown in **bold** so they
stand out.

**Bus table columns.** The message list renders fixed-width columns for sequence,
timestamp, source, destination, and type. The body preview consumes the
remaining terminal width (not hard-capped at a fixed character count). If the
terminal is resized, the preview width adapts on the next render. The column
header row stays pinned at the top while the list scrolls.

##### Agent view

The agent view lists every agent declared in the workflow and shows its current
status. Each row includes:

- agent name
- whether the process appears alive (best-effort `Popen.poll()` snapshot)
- whether the agent has emitted `AGENT_READY`
- the latest meaningful event type seen from that agent
- the timestamp of the latest event
- a short status summary (the latest `PROGRESS` body when available)

From the agent view, you can open a read-only **log tail** for `stdout` or
`stderr` of the selected agent. Newly appended lines appear while the tail view
is open.

#### Keybindings

Global keys (available from any list view):

| Key | Action |
| --- | --- |
| `b` | Switch to bus view. |
| `a` | Switch to agent view. |
| `q` | Abort the run and exit. |

Bus view — list:

| Key | Action |
| --- | --- |
| `↑` / `↓` | Move the selection up or down one row. |
| `Enter` | Open the selected message in the detail view. |
| `r` | Start a reply (only for messages addressed to `human`). |
| `c` | Open the compose panel to send a new message. |
| `q` | Abort the run and exit. |

Bus view — detail:

| Key | Action |
| --- | --- |
| `↑` / `↓` | Scroll the message body up or down. |
| `r` | Start a reply (only for messages addressed to `human`). |
| `q` / `Esc` | Return to the message list. |

Agent view — list:

| Key | Action |
| --- | --- |
| `↑` / `↓` | Move the selection up or down one agent. |
| `Enter` | Open the log tail for the selected agent. |
| `l` | Toggle between `stdout` and `stderr` log tail. |
| `q` / `Esc` | Return to the agent list (from log tail). |

#### Reply flow

Press `r` in the detail view on any message addressed to `human` to open the
reply panel. The main area splits: the top half shows the original message
detail, and the bottom half becomes the compose pane. The original message
stays visible while you compose your reply.

The compose pane shows a visible summary (recipient, event type, interrupt state),
the body you have entered so far, and the active input line. Commands available
in the compose pane:

- Send — finish with a **blank line**.
- `:cancel` — discard the draft and return to detail view.
- `:interrupt` — toggle the interrupt flag on the outbound event.

The reply is sent to the original sender as `source=human` with
`metadata.reply_to_seq` referencing the original event. If the bus is
temporarily unavailable when you submit, the draft is preserved and the footer
shows an error; press `r` again to retry.

After a successful reply, the view returns to the **detail** of the replied-to
message (not the plain list), so you can verify what you replied to.

Concurrent bus events arriving while you are composing do not affect the compose
pane — they append to the message list silently.

#### Compose flow

Press `c` from the bus list view to open the compose panel for a new message.
The main area splits: the top half shows a `"New message"` banner, and the
bottom half becomes the compose pane.

The compose pane walks you through:

1. **Recipients** — type agent names separated by commas or spaces, or `*` for a
   broadcast. Unknown names are rejected and no event is sent. `human` is not a
   valid recipient. Duplicate names are de-duplicated.
2. **Event type** — one of `ANSWER`, `APPROVE`, `COMMENT`, `REJECT`, or `MESSAGE`.
3. **Body** — type one or more lines; finish with a **blank line** to send.
   Available compose commands:
   - `:cancel` — abort without sending.
   - `:interrupt` — toggle the interrupt flag.

On success, one directed event is emitted per unique recipient, or one broadcast
event if `*` was chosen.

#### Interrupting messages

While composing a reply or a new message, type `:interrupt` to toggle the
interrupt flag. The compose pane always shows the current state
(`interrupt: ON/OFF`) in its summary line so you can verify before sending.

When set, the emitted event carries the top-level `interrupt` field
(equivalent to `agent-bus --interrupt`). Interrupt events are processed before
non-interrupt events by other agents.

#### Quit

Press `q` from the bus list view or the agent list view to abort the run. The
runner emits `WORKFLOW_ABORT` with `interrupt=true`, exits the UI, and reports
the run as failed.

When the workflow reaches a terminal state (`WORKFLOW_COMPLETE` or
`WORKFLOW_ABORT`), the UI exits automatically. `render_final` drains any
remaining events and prints the run outcome.

### Examples

```bash
# Minimal invocation
runner run workflow.yaml

# Specify inputs and run directory
runner run workflow.yaml --input inputs.yaml --run-dir /runs/pr-1234

# Interactive run: join the bus as 'human' and open the mail-reader UI
runner run workflow.yaml --input inputs.yaml --interactive

# Resume a halted run, skipping stages that already completed
runner run workflow.yaml --input inputs.yaml --run-dir /runs/pr-1234 --resume

# Dry run with debug logging
runner run workflow.yaml --input inputs.yaml --dry-run --log-level debug
```

## `runner validate`

Validate a workflow YAML against the schema.

```
runner validate WORKFLOW_PATH
```

| Argument | Required | Description |
| --- | --- | --- |
| `WORKFLOW_PATH` | yes | Path to the workflow YAML file. |

On success (exit `0`):

```text
OK: workflow=my-workflow agents=3 stages=2
```

On failure (exit `1`):

```text
INVALID: workflow.yaml: schema validation failed: 'required' is a required property
```

`validate` does not start the bus, spawn agents, or write any run output. Use it in CI to catch authoring errors before runtime.

## Environment variables

The runner does not read any environment variables of its own. Model-related variables (`COPILOT_PROVIDER_API_KEY`, etc.) are forwarded from the host environment to agent processes as described in `model.api_key_env`. See [Agent guide — environment variables](agent-guide.md#environment-variables).
