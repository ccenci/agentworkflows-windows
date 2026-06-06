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
and opens a mail-reader-style terminal UI alongside the running workflow. Use it
to watch bus traffic live, answer agent `QUESTION` and `REVIEW_REQUEST` events,
and send your own messages — all without stopping the run.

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

#### UI layout

Bus events stream to the terminal as they arrive, one line per event showing the
timestamp, event type, source agent, and destination (`→ *` for a broadcast),
followed by the body. On a colour-capable terminal, event types are colour-coded
and messages addressed to `human` are highlighted. Every event addressed to
`human` is also added to a persistent **inbox** so you can act on it at any time.

#### Commands

Type a command at the prompt and press Enter. Commands and their short aliases:

| Command | Alias | Description |
| --- | --- | --- |
| `inbox` | `i` | List pending (not-yet-handled) inbox messages with index, sequence, type, and source. |
| `read N` | `r N` | Show the full contents of pending inbox item `N`. |
| `reply N` | | Reply to pending item `N`. The destination is fixed to the original sender; you choose the event type (default inferred from the original) and type a body. |
| `dismiss N` | `d N` | Mark pending item `N` as handled locally. No bus event is emitted. |
| `compose` | `c` | Send a new message to one or more named agents, or `*` to broadcast. |
| `help` | `?` | Show the command list. |
| `quit` | `q` | Abort the run and exit. |

Bodies may span multiple lines; finish with a blank line, or type `:cancel` to
abandon the entry. When a `reply` cannot be sent (for example, the bus is
unavailable), the draft is preserved and offered again on the next `reply N` for
the same item; type `:use` at the body prompt to reuse it.

`compose` recipients are validated against the workflow's agent roster: unknown
names are rejected and no event is sent. Listing the same recipient twice sends
only one message to it. An empty recipient list is rejected; broadcast must be
requested explicitly with `*`.

When the workflow reaches a terminal state (`WORKFLOW_COMPLETE` or
`WORKFLOW_ABORT`), the UI drains any remaining events, prints the run outcome,
and exits.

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
