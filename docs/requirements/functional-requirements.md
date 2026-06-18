# Functional requirements

## Requirement status terms

| Term | Meaning |
| --- | --- |
| MUST | Required for the first finished product. |
| SHOULD | Strongly recommended unless implementation cost is disproportionate. |
| MAY | Optional. |

---

## FR-001: Workflow YAML loading and schema validation

The runner MUST load and validate workflow YAML against a versioned JSON schema.

Acceptance criteria:

1. A valid `workflow.yaml` is loaded without error.
2. An invalid YAML (schema violation, missing required field, bad pattern) produces a `WorkflowError` with the field path and error message.
3. Duplicate agent names produce a `WorkflowError`.
4. Duplicate stage IDs produce a `WorkflowError`.
5. A stage referencing an unknown agent name produces a `WorkflowError`.
6. `runner validate` exits `0` for valid workflows and `1` for invalid workflows with a human-readable error.

---

## FR-002: Input normalisation

The runner MUST merge supplied runtime inputs with declared defaults.

Acceptance criteria:

1. A supplied value overrides a declared default.
2. A declared default is used when the input is absent from the supplied file.
3. A required input with no value and no default produces a `WorkflowError` at run start.
4. The merged result is written to `inputs.normalized.json`.
5. Extra supplied keys (not declared in the workflow) are passed through without error.

---

## FR-003: Run directory creation and audit files

The runner MUST create a structured run directory and persist audit files.

Acceptance criteria:

1. Subdirectories `inputs/`, `prompts/`, `bus/`, `agents/`, `stages/`, `artifacts/` are created within the run directory at run start.
2. `workflow.yaml` is copied to the run directory.
3. The supplied inputs file (if any) is copied to `inputs.yaml` in the run directory.
4. `inputs.normalized.json` is written with the merged inputs.
5. The run directory and any missing parents are created automatically.

---

## FR-004: AgentBus server lifecycle

The runner MUST start and stop an `agent-bus` server for each run.

Acceptance criteria:

1. `agent-bus serve` is started with the run-scoped socket and storage paths.
2. The runner polls for the socket to appear for up to 10 seconds; failure raises `BusUnavailable`.
3. A `WORKFLOW_START` event is emitted after the server is ready.
4. The server is stopped (SIGTERM → 5 s grace → SIGKILL) in the `finally` block regardless of run outcome.
5. `bus/server.log` captures combined stdout/stderr from the `agent-bus serve` process.

---

## FR-005: Bootstrap prompt rendering

The runner MUST render a personalised bootstrap prompt for each agent.

Acceptance criteria:

1. The standard template (`prompts/agent-bootstrap.md`) is loaded from the package at render time.
2. All 8 substitutions are performed: `{agent_name}`, `{agent_role}`, `{workflow_name}`, `{run_id}`, `{scope}`, `{bus_socket}`, `{events_log}`, `{permission}`.
3. If `bootstrap_prompt_file` is set, the file is resolved relative to `workflow.yaml` and appended after a `---` separator.
4. The rendered prompt is written to `agents/{name}/bootstrap.md` before the agent is spawned.

---

## FR-006: Agent process spawning and bootstrap delivery

The runner MUST spawn each declared agent as a subprocess and deliver the bootstrap prompt via stdin.

Acceptance criteria:

1. Each agent subprocess is started using the declared `command` or the default (`/opt/agentic/llm-agent.sh`).
2. The bootstrap prompt is written to stdin and stdin is closed before the agent runs.
3. Agent stdout and stderr are redirected to `agents/{name}/stdout.log` and `agents/{name}/stderr.log`.
4. The agent PID is written to `agents/{name}/pid`.
5. Each agent is started with `start_new_session=True` so SIGTERM reaches the full process group on shutdown.
6. Model environment variables are set according to the `model` spec:
   - `COPILOT_MODEL` is always set to `model.name`.
   - `COPILOT_PROVIDER_BASE_URL` is set only when `model.provider_base_url` is present; it is not set otherwise (allows the Copilot CLI to use its default provider).
   - `COPILOT_OFFLINE=true` is set only when `model.offline` is explicitly `true`; the default is `false` (not set).
   - `COPILOT_PROVIDER_API_KEY` is only explicitly set when `model.api_key_env` names a variable other than `COPILOT_PROVIDER_API_KEY`; otherwise the agent inherits the value from the runner's host environment via `os.environ.copy()`.
7. Runner environment variables (`AGENTIC_SCOPE`, `AGENTIC_BUS_SOCKET`, `AGENTIC_RUN_ID`, `AGENTIC_RUN_DIR`, `AGENTIC_AGENT_NAME`, `AGENTIC_AGENT_PERMISSION`) are set for every agent.
8. Per-agent `env` overrides are applied on top of the inherited host environment.

---

## FR-007: AGENT_READY collection

The runner MUST wait for every declared agent to emit `AGENT_READY` before dispatching the first stage.

Acceptance criteria:

1. The runner blocks on `bus.wait(types=["AGENT_READY"])` in a loop until every declared agent name appears as a source.
2. Deadline is `defaults.agent_ready_timeout_seconds` (default 60 s).
3. A `TimeoutError` is raised with the names of the missing agents if the deadline passes.
4. Agent liveness is checked on each timeout slice; if a process has exited, a `RuntimeError` is raised immediately with the agent names.

---

## FR-008: Stage instruction dispatch

The runner MUST emit per-stage instructions to each participating agent.

Acceptance criteria:

1. A `STAGE_START` broadcast is emitted at the beginning of each stage with `stage_id` and `agents` in metadata.
2. A directed `STAGE_INSTRUCTION` event is emitted to each participating agent with the rendered instruction as the `body`.
3. Instruction `metadata` includes `stage_id`, `run_dir`, `outputs_dir`, and `inputs`.
4. If an `instructions` entry exists for an agent, the file is resolved relative to `workflow.yaml` and its content used as the body.
5. If no `instructions` entry exists for an agent, a default instruction is generated from the stage description.
6. Rendered instruction text is written to `stages/{id}/instructions/{agent}.md` for audit.

---

## FR-009: Event completion criteria evaluation

The runner MUST evaluate per-stage event completion criteria.

Acceptance criteria:

1. If `completion.events` is empty, the default criterion is: all participating agents must emit `STAGE_COMPLETE`.
2. A source-list criterion (`source: [a, b]`) is satisfied when every named agent has emitted the required event type.
3. A single-source criterion (`source: "a"`) is satisfied when that agent has emitted the required event type at least once.
4. A count criterion (`count: N`, no source) is satisfied when N events of the required type have arrived from any source.
5. An event with no `source` criterion and no `count` defaults to `count: 1`.
6. All declared event criteria must be satisfied simultaneously before the stage advances.
7. Events are filtered to the current stage: events with `metadata.stage_id` not matching the current stage ID are ignored; events without `metadata.stage_id` are accepted permissively.

---

## FR-010: File completion criteria evaluation

The runner MUST evaluate per-stage file completion criteria.

Acceptance criteria:

1. A file criterion is satisfied when the file at `{run_dir}/{path}` exists and has size ≥ `min_bytes` (default 0 — existence only).
2. File criteria are checked on every iteration of the stage deadline loop (not only on event arrival).
3. All declared file criteria must be satisfied simultaneously (along with all event criteria) before the stage advances.

---

## FR-011: STAGE_FAILED abort

The runner MUST abort the run immediately when any agent reports stage failure.

Acceptance criteria:

1. A `STAGE_FAILED` event from any source that matches the current stage causes `StageRunResult(ok=False)`.
2. The failure reason includes the agent name and the event body.
3. The stage runner returns immediately without processing further events.
4. The `execute()` function raises `RuntimeError`, which triggers `WORKFLOW_ABORT` (interrupt) and the finally cleanup block.

---

## FR-012: Stage timeout enforcement

The runner MUST enforce a per-stage timeout.

Acceptance criteria:

1. Each stage has a deadline of `stage.timeout_seconds` from the moment `STAGE_START` is emitted.
2. When the deadline passes, `StageRunResult(ok=False, reason="timeout after {N}s")` is returned.
3. The stage runner uses 30-second timeout slices on `bus.wait()` to remain responsive within the deadline.
4. Stage timeout is independent of `defaults.agent_ready_timeout_seconds`.

---

## FR-013: WORKFLOW_COMPLETE and WORKFLOW_ABORT events

The runner MUST emit lifecycle events for run completion and abort.

Acceptance criteria:

1. `WORKFLOW_COMPLETE` is emitted after all stages succeed and all required artifacts are present.
2. `WORKFLOW_ABORT` is emitted with `interrupt=True` when the run fails for any reason.
3. Both events include `run_id` in metadata.
4. Interrupt on `WORKFLOW_ABORT` wakes all blocked agent waits.

---

## FR-014: Artifact presence check

The runner MUST check declared artifacts at the end of a successful run.

Acceptance criteria:

1. For each artifact with `required: true`, the file at `{run_dir}/{path}` must exist.
2. A missing required artifact raises `RuntimeError` and aborts the run.
3. Optional artifacts (`required: false`) are recorded in the summary as present or absent without failing the run.

---

## FR-015: Summary generation

The runner MUST write a run summary after every execution.

Acceptance criteria:

1. `summary.json` is written with: `run_id`, `ok`, `reason`, per-stage `id`/`ok`/`reason`/`started_at`/`ended_at`, and artifact `name`/`path`/`present`.
2. `summary.md` is written with a human-readable per-stage table and artifact checklist.
3. Both files are written in the `finally` block regardless of run outcome.

---

## FR-016: CLI `run` command

The runner MUST expose a `runner run` CLI command.

Acceptance criteria:

1. Accepts `WORKFLOW_PATH` as a positional argument.
2. Accepts `--input`/`-i` for the inputs YAML path.
3. Accepts `--run-dir`/`-r` for the run directory (default `./run`).
4. Accepts `--dry-run` flag.
5. Accepts `--log-level` option.
6. Exits `0` and prints `OK: run {run_id}` on success.
7. Exits `1` and prints the failure reason to stderr on failure.

---

## FR-017: CLI `validate` command

The runner MUST expose a `runner validate` CLI command.

Acceptance criteria:

1. Accepts `WORKFLOW_PATH` as a positional argument.
2. Exits `0` and prints `OK: workflow={name} agents={N} stages={M}` for a valid workflow.
3. Exits `1` and prints the validation error for an invalid workflow.
4. Does not start any subprocesses or write any run output.

---

## FR-018: Dry-run mode

The runner MUST support a dry-run mode.

Acceptance criteria:

1. In dry-run mode, the workflow is loaded, inputs are normalised, and bootstrap prompts are rendered to disk.
2. The bus server is not started.
3. Agent subprocesses are not spawned.
4. The dry run exits with `RunResult(ok=True, reason="dry-run")`.
5. Rendered bootstrap prompts are inspectable at `agents/{name}/bootstrap.md` in the run directory.

---

## FR-019: Model policy enforcement

The runner MUST enforce the agent permission model.

Acceptance criteria:

1. Each agent's `AGENTIC_AGENT_PERMISSION` environment variable is set to the declared `permission` value.
2. `{permission}` in the bootstrap template is replaced with the declared value.
3. The runner itself never interprets agent output as code patches or file edits.
4. Agents declared `review_only` receive `AGENTIC_AGENT_PERMISSION=review_only`.
5. Agents declared `code_suggestion_allowed` receive `AGENTIC_AGENT_PERMISSION=code_suggestion_allowed`.

---

## FR-020: Agent liveness check during startup

The runner MUST detect agent process crashes during the AGENT_READY wait.

Acceptance criteria:

1. During the `AGENT_READY` collection loop, agent liveness is checked on each timeout-slice iteration.
2. If any agent process has exited before emitting `AGENT_READY`, a `RuntimeError` is raised with the names of the dead agents.
3. The error message is distinct from the `TimeoutError` raised when agents are alive but slow.

---

## FR-021: Interactive human collaboration mode

The runner MUST support an interactive mode that lets a human join the run as a bus participant through a mail-reader-style terminal UI.

Acceptance criteria:

1. `runner run` accepts an `--interactive` flag; the effective value is resolved from the CLI flag or the `interactive` workflow input and is recorded in `inputs.normalized.json` and `STAGE_INSTRUCTION` metadata.
2. In interactive mode the runner joins the run scope as the participant `human` and starts a terminal interface before stage waiting begins.
3. The participant `human` is excluded from the `AGENT_READY` quorum and from default stage completion criteria unless explicitly named.
4. The interface renders all AgentBus events in one live, scrollable message list with newest events appended at the bottom and no manual refresh.
5. Each message row shows the full sequence number plus timestamp, type, source, destination, and a short body preview; events addressed to `human` use a dedicated `human-directed` visual style that renders as bold when the terminal supports it and remains distinguishable from the default row style in automated tests.
6. The human can move the current selection with the up and down arrow keys and open the selected message for full reading by pressing Enter.
7. The message detail view shows the full sequence number, type, source, destination, timestamp, body, and metadata, and allows scrolling when the content exceeds the viewport; `q` or Escape returns to the message list.
8. From the detail view of a message addressed to `human`, the human can start a reply with `r`, choose one of the outbound event types `ANSWER`, `APPROVE`, `COMMENT`, `REJECT`, or `MESSAGE`, enter a multi-line body, cancel the draft with `:cancel` and return to the detail view with no event emitted, or emit the reply with `source=human`, `dest=` the original sender, and the runner's canonical reply correlation referencing the original event sequence.
9. While the human is composing a reply, concurrently arriving events do not redraw, duplicate, or corrupt the input prompt or any text already entered.
10. From the message list, the human MAY compose a new outbound event with the same compose flow to one or more declared workflow agent names or broadcast; recipients are de-duplicated, and unknown names or `human` are rejected with no event emitted.
11. Pressing `q` from the message list triggers the same human-abort path as the current interactive mode: the run emits `WORKFLOW_ABORT` with `interrupt=true`, the interface exits promptly, and the run finishes unsuccessfully.
12. The interface is non-blocking (it does not stall stage progression), exits cleanly on `WORKFLOW_COMPLETE` or `WORKFLOW_ABORT`, and treats loss of the bus as a fatal run error by surfacing a one-line user-visible error mentioning the bus connection loss and ending the run unsuccessfully.

---

## FR-022: Self-contained runner bootstrap

The runner MUST provide a self-contained, generic agent bootstrap so workflow prompts carry only workflow-specific guidance.

Acceptance criteria:

1. `runner/prompts/agent-bootstrap.md` is self-contained: an agent receiving only the runner bootstrap knows how to block on the bus, read `STAGE_INSTRUCTION` metadata, emit events (including `STAGE_COMPLETE`/`STAGE_FAILED`), respect its permission, handle secrets, and terminate on `WORKFLOW_COMPLETE`/`WORKFLOW_ABORT`.
2. `render_bootstrap()` renders the runner bootstrap first, then appends any workflow `bootstrap_prompt_file` content after a separator and a `## Workflow-specific instructions` heading.
3. The `bootstrap_prompt_file` mechanism and append ordering are unchanged; a missing or unreadable file still fails through the existing explicit error path.
4. Workflows that still repeat runner-provided instructions continue to render and run without error (backward compatible).

---

## FR-023: PROGRESS broadcast events

Agents SHOULD emit `PROGRESS` broadcast events during long-running tasks, and the runner MUST treat them as informational only.

Acceptance criteria:

1. `runner/prompts/agent-bootstrap.md` contains a progress-reporting section instructing agents to emit a `PROGRESS` broadcast when a task will take more than a couple of minutes, plus follow-up events at natural checkpoints, and to omit `PROGRESS` for trivial work.
2. Each `PROGRESS` event carries `metadata.stage_id`, `metadata.task`, and `metadata.progress` (a human-readable indicator, quantitative where possible); the body stays brief.
3. `PROGRESS` events are fire-and-forget broadcasts (no `dest`); agents do not wait for acknowledgement.
4. The stage runner logs active-stage `PROGRESS` events at INFO level and never lets them satisfy an event or file completion criterion; malformed `PROGRESS` metadata does not abort stage processing.
5. In interactive mode `PROGRESS` events appear in the human's event feed.

---

## FR-024: Resume a halted run

The runner MUST be able to resume a halted run, skipping stages that already completed successfully.

Acceptance criteria:

1. `runner run` accepts a `--resume` flag that reuses the supplied `--run-dir` instead of requiring a clean directory.
2. With `--resume`, a stage whose `stages/<id>/status.json` reports `ok: true` is skipped and not re-dispatched; the run continues from the first stage that did not complete.
3. Skipped stages appear in the resumed run's `summary.json`/`summary.md` with their original recorded durations, so the final report covers every stage.
4. The first incomplete stage is re-run in full: each of its agents receives a fresh `STAGE_INSTRUCTION` and reads prior stages' outputs from the run directory.
5. Each resume attempt uses a fresh `run_id` and bus scope; the prior attempt's `bus/storage/<scope>.jsonl` event log is preserved.
6. `--resume` against a directory with no completed stages behaves like a normal run (nothing is skipped); a malformed or missing `status.json` is treated as "not completed".

---

## FR-025: Explicit AGENT_READY startup sequence

The runner MUST instruct every agent to emit `AGENT_READY` as the first step of the bootstrap startup sequence.

Acceptance criteria:

1. `runner/prompts/agent-bootstrap.md` contains a numbered startup sequence placed after the rules block and before any workflow-specific instructions.
2. Step 1 shows an `agent-bus emit {scope} AGENT_READY` example using the template variables `{agent_name}`, `{scope}`, and `{bus_socket}`.
3. Step 2 tells the agent to block on `agent-bus wait` with no timeout for its first message and continue that wait/handle loop for the whole run.
4. A bootstrap rendered by `render_bootstrap()` with a concrete agent name contains `AGENT_READY`, and the rendered `--source` argument contains the concrete agent name rather than the literal `{agent_name}` placeholder.
5. `docs/manual/agent-guide.md` contains a short startup-sequence note in the runner-provided instructions section that documents `AGENT_READY` as the mandatory first bus event for every agent; the note may cross-reference the existing detailed event-loop explanation rather than duplicating it.

---

## FR-026: Interactive operator console

The runner MUST present interactive mode as a durable operator console for long-running workflows.

Acceptance criteria:

1. In bus view, the event list renders aligned columns for sequence, timestamp, source, destination, type, and body, and the column headers remain visible while the list is open.
2. The body preview consumes the remaining terminal width after fixed-width columns are laid out and adapts on the next render after a terminal resize; the preview is not hard-capped to 60 characters.
3. When the human replies from a human-directed message, the selected message remains visible while the compose pane opens in a split layout, and a successful send returns to the same detail context instead of forcing a return to the plain list.
4. The compose pane supports reply mode and new-message mode, multi-line body entry, a visible recipient/type summary, `:cancel` to abandon the draft without emitting an event, and an explicit documented keybinding (for example `c`) to enter new-message mode from the bus view.
5. Before sending a new message or reply, the human can mark the outbound event as interrupting, and the emitted event carries the runner's canonical top-level interrupt representation (`interrupt=true`, equivalent to `agent-bus --interrupt`) rather than a metadata-only flag; automated tests cover the interrupt flag propagation.
6. When interactive mode is enabled, the runner does not fail a run because the AGENT_READY deadline or a stage timeout deadline elapsed; the run continues until the human quits, the workflow completes, an agent explicitly reports failure through the existing failure path, or a fatal runner/bus infrastructure error occurs. A merely exited or non-ready agent is surfaced to the human in the agent view and does not by itself trigger the removed deadline-based auto-fail path.
7. Interactive mode provides an agent-focused view that lists every declared agent with a best-effort runner-supplied liveness snapshot, whether `AGENT_READY` has been observed, the latest meaningful event type, the timestamp of the latest event, and a concise status summary that prefers the latest `PROGRESS` body when available.
8. From the agent-focused view, the human can open read-only tail views for `agents/{name}/stdout.log` and `agents/{name}/stderr.log`, and newly appended lines become visible while the tail view is open.
9. The TUI provides an explicit way to switch between bus view and agent view, the available keybindings are visible in the header or footer, and the documented interaction set includes arrow-key navigation, Enter to open detail, `r` to reply from a human-directed message, an explicit documented keybinding for new-message compose from the bus view, and `q` or Escape to leave the current detail or log pane using the existing quit semantics.
10. Existing bus-view behaviors continue to work after the redesign, including arrow-key navigation, opening message detail, replying to human-directed messages, composing directed or broadcast messages, preserving reply context after send, rejecting invalid compose targets without emitting an event, and distinct styling for human-directed events.
11. The repository includes a repeatable three-agent demo workflow for exploratory TUI testing that produces realistic bus traffic and run-local artifacts without modifying tracked workspace files.

---

## FR-027: Human approvers in task-based review loops

The runner MUST support `human` as a valid approver identity for task-based producer reviews and MUST require interactive execution before such a review can run.

Acceptance criteria:

1. Workflow validation always accepts the literal approver name `human` in a producer task's `approvals` list without requiring a matching declared agent, while other unknown approver names still fail validation through the existing workflow error path.
2. When a task-based producer review targets `human`, the runner emits the existing `DRAFT_READY` review request for the human and does not invoke an agent process on behalf of that approver.
3. In interactive mode, task-based review orchestration waits for a human-emitted `APPROVE` or `COMMENT` verdict correlated to the current draft sequence using the same bounded matching logic used for agent approvers; a round with all approvers approving closes the producer review, and any `COMMENT` verdict sends the producer back through the existing redraft path before a fresh approval round begins.
4. When `--interactive` is enabled for a task-based workflow, the interactive session remains available to the human while task orchestration runs concurrently, so human review requests can be seen and answered from the console without stalling the task runner thread.
5. If any task-based producer declares `human` as an approver and the run is not interactive, the runner fails fast at execution start, before task dispatch, with a clear error stating that a human approver requires `--interactive`.
6. Mixed approver sets that include both `human` and one or more declared agent approvers are in scope; the review round does not close until every configured approver has emitted a verdict for the current draft, regardless of whether that verdict came from a human or an agent.
7. Automated tests cover: a `human` approver approving the first draft; a `human` approver commenting and then approving a redraft; the non-interactive fast-fail path; at least one mixed approver set containing `human` plus an agent reviewer; and preservation of existing non-human approver behavior.
