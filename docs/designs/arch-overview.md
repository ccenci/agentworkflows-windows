# Architecture overview

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-04 |
| Status | Current |

## 1. System context

The runner is a CLI tool that orchestrates multi-agent LLM workflows defined in YAML. It manages three external systems:

1. **An AgentBus server** — started as a child subprocess, used for all inter-process coordination.
2. **Agent processes** — spawned as child subprocesses; each agent is a long-lived LLM-backed process.
3. **The filesystem** — run state, event logs, outputs, and artifacts all live in a per-run directory.

```text
┌──────────────────────────────────────────────────────────────┐
│  runner CLI                                                  │
│                                                              │
│  execute()                                                   │
│    ├─► load_workflow() + normalize_inputs()   (workflow.py)  │
│    ├─► BusClient.start_server()               (bus.py)       │
│    ├─► AgentManager.start_all()               (agents.py)    │
│    └─► StageRunner.run() × N                  (stages.py)    │
│               │                     │                        │
└───────────────┼─────────────────────┼────────────────────────┘
                │ Unix socket          │ subprocess
                ▼                     ▼
       ┌─────────────────┐   ┌─────────────────────────┐
       │ agent-bus serve  │   │ agent process(es)        │
       │ (AgentBus MVP)   │   │ e.g. llm-agent.sh        │
       └─────────────────┘   └─────────────────────────┘
```

## 2. Module map

```text
runner/
├── cli.py             CLI entry point (Typer)
├── run.py             Top-level orchestrator: execute()
├── workflow.py        Workflow YAML loading and data model
├── bus.py             AgentBus CLI subprocess wrapper
├── agents.py          Agent process lifecycle
├── stages.py          Stage state machine
├── interactive.py     Interactive human session (mail-reader REPL)
├── prompts/
│   └── agent-bootstrap.md   Bootstrap prompt template
└── schemas/
    └── workflow-v1.json     JSON Schema for workflow YAML
```

### Dependency rules

```text
cli.py        → run.py
run.py        → workflow.py, bus.py, agents.py, stages.py, interactive.py
stages.py     → bus.py, workflow.py
agents.py     → workflow.py
interactive.py → bus.py
bus.py        (no internal deps)
workflow.py   (no internal deps)
```

No circular dependencies.

### Module responsibilities

| Module | Responsibility |
| --- | --- |
| `cli.py` | Typer `run` and `validate` commands. Translates CLI flags to `execute()` arguments. Sets up logging. |
| `run.py` | Top-level orchestrator. Creates run directory, generates `run_id` and scope, sequences bus + agent startup, iterates stages, checks artifacts, writes summaries, handles abort. |
| `workflow.py` | Parses and validates workflow YAML against `workflow-v1.json`. Builds frozen dataclasses (`Workflow`, `AgentSpec`, `StageSpec`, etc.). Normalises inputs. |
| `bus.py` | Thin wrapper around the `agent-bus` CLI. Starts/stops the server subprocess. Exposes `emit()`, `wait()`, `log()` as Python methods. Returns `Event` dataclass instances. |
| `agents.py` | Spawns agent subprocesses. Renders bootstrap prompts (8 substitutions + optional extra). Writes `bootstrap.md`, `pid`. Shuts down process groups on completion. |
| `stages.py` | Emits `STAGE_START` and directed `STAGE_INSTRUCTION` events. Polls the bus in a deadline loop. Evaluates event and file completion criteria. Logs `PROGRESS` events without counting them. Emits `STAGE_COMPLETE` when all criteria pass. |
| `interactive.py` | Interactive human session. Runs a mail-reader REPL on the main thread with a background event poller, renders bus events live, manages a pending `dest=human` inbox, and emits the human's replies and composed messages over the bus. |
| `prompts/agent-bootstrap.md` | Self-contained template for the behavioral contract delivered to each agent via stdin. Contains the standard event loop, cursor guidance, file output rules, progress reporting, permission enforcement, and termination rules. |
| `schemas/workflow-v1.json` | JSON Schema Draft 2020-12 for `workflow.yaml`. Defines patterns, enums, required fields, and size constraints. |

## 3. Run lifecycle

```text
execute()
  │
  ├── 1. load_workflow() — parse YAML, validate schema, build dataclasses
  ├── 2. normalize_inputs() — merge supplied values with declared defaults
  ├── 3. Create run directory tree (inputs/, bus/, agents/, stages/, artifacts/)
  ├── 4. Generate run_id (12-char uuid4 hex) and scope ({name}.{run_id})
  ├── 5. Copy workflow.yaml + inputs.yaml for audit; write inputs.normalized.json
  │
  ├── [dry-run exit here] — render bootstraps to disk, return ok
  │
  ├── 6. BusClient.start_server() — spawn agent-bus serve; poll for socket (10s)
  ├── 7. bus.emit(WORKFLOW_START)
  ├── 8. AgentManager.start_all() — spawn each agent; deliver bootstrap via stdin
  ├── 9. Wait for AGENT_READY from every agent (deadline = agent_ready_timeout_seconds)
  │
  ├── 10. For each stage in declaration order:
  │       StageRunner.run() → (StageRunResult, new_cursor)
  │       Write stages/{id}/status.json
  │       If not ok → raise RuntimeError (triggers abort path)
  │
  ├── 11. Artifact presence check (required artifacts must exist)
  ├── 12. bus.emit(WORKFLOW_COMPLETE)
  │
  └── finally:
        AgentManager.shutdown() — SIGTERM → wait grace → SIGKILL
        BusClient.stop_server()
        _write_summaries() — summary.json + summary.md

  On exception anywhere in steps 6–12:
        bus.emit(WORKFLOW_ABORT, interrupt=True)
        result.ok = False
        → proceeds to finally block
```

## 4. Stage state machine

```text
StageRunner.run()
  │
  ├── 1. Create outputs dir: stages/{id}/outputs/
  ├── 2. render_instructions() — resolve prompt files, write stages/{id}/instructions/{agent}.md
  ├── 3. bus.emit(STAGE_START) — broadcast
  ├── 4. For each participating agent:
  │       bus.emit(STAGE_INSTRUCTION, dest=agent) — directed
  │       (body=instruction text, metadata={stage_id, run_dir, outputs_dir, inputs})
  ├── 5. Build EventCriterionState list
  │       Default: all participating agents must emit STAGE_COMPLETE
  │
  └── 6. Deadline loop (timeout = stage.timeout_seconds):
          ├── Are all event criteria satisfied AND all file criteria present?
          │     → bus.emit(STAGE_COMPLETE) — broadcast
          │     → return StageRunResult(ok=True)
          │
          ├── Remaining time ≤ 0?
          │     → return StageRunResult(ok=False, reason="timeout")
          │
          ├── bus.wait(after=cursor, timeout=min(remaining, 30s))
          │     → None (timeout slice expired): continue
          │
          ├── event.type == STAGE_FAILED and matches this stage?
          │     → return StageRunResult(ok=False, reason=...)
          │
          └── Advance matching EventCriterionState(s):
                source-based criteria: add event.source to sources_seen
                count-based criteria: increment count_seen
```

### Event criterion satisfaction

| Criterion shape | Satisfied when |
| --- | --- |
| `{type, source: "agent-a"}` | `agent-a` has emitted an event of that type. |
| `{type, source: ["a","b"]}` | Both `a` and `b` have emitted an event of that type. |
| `{type, count: N}` | N events of that type have been received from any source. |
| `{type}` (no source, no count) | 1 event of that type from any source. |

### File criterion satisfaction

A file criterion is satisfied when the file at `{run_dir}/{path}` exists and its size is ≥ `min_bytes` (default 0). Checked on every loop iteration, not only when an event arrives.

### PROGRESS events

When the wait loop receives a `PROGRESS` event for the active stage, the runner logs it at INFO level (emitting agent, stage id, `task`, `progress`) and continues. `PROGRESS` never advances an event or file criterion, and malformed `PROGRESS` metadata is tolerated without aborting the stage. See [§11](#11-progress-reporting).

## 5. Agent lifecycle

```text
AgentManager.start_all()
  For each AgentSpec:
    1. Load standard bootstrap template (importlib.resources)
    2. Perform 8 string substitutions:
         {agent_name}, {agent_role}, {workflow_name}, {run_id},
         {scope}, {bus_socket}, {events_log}, {permission}
    3. If bootstrap_prompt_file set → append extra prompt after a '---' separator and a '## Workflow-specific instructions' heading
    4. Write rendered prompt to agents/{name}/bootstrap.md
    5. Build env: os.environ.copy() + model vars + AGENTIC_* vars + spec.env overrides
    6. subprocess.Popen(cmd, stdin=PIPE, ..., start_new_session=True)
    7. Write bootstrap to stdin then close it
    8. Write PID to agents/{name}/pid

AgentManager.shutdown()
  For each alive agent:
    SIGTERM to process group → wait grace_seconds → SIGKILL if still running
```

The runner never reads agent stdout or stderr — they go directly to log files. All runner-agent communication is over the bus.

## 6. Bus integration approach

The runner wraps the `agent-bus` CLI as a subprocess rather than importing the AgentBus Python API directly. This means:

1. The runner is decoupled from the AgentBus library version — it targets whatever `agent-bus` is on `PATH`.
2. The bus server runs in its own process group, isolated from the runner process.
3. Bus events are visible to any process with socket access, including human operators inspecting a live run.
4. The runner can be tested against a real `agent-bus` binary using the standard subprocess call pattern.

`BusClient` opens a new CLI subprocess for each `emit`, `wait`, or `log` call (one-shot invocations). This matches the AgentBus one-request-per-connection model.

## 7. Model policy enforcement

The runner enforces the `permission` field by setting `AGENTIC_AGENT_PERMISSION` in the agent's environment:

| Permission value | `AGENTIC_AGENT_PERMISSION` | Expected agent behaviour |
| --- | --- | --- |
| `review_only` | `review_only` | No code changes, patches, or file edits. Analysis and findings only. |
| `code_suggestion_allowed` | `code_suggestion_allowed` | Code suggestions and file edits permitted. |

The runner itself never interprets agent output as patches. The constraint is behavioural, enforced by the agent process reading the environment variable.

## 8. Concurrency model

- **Stages are sequential.** Stage N+1 begins only when stage N's `StageRunResult.ok` is `True`.
- **Agents within a stage run concurrently.** Each agent is an independent subprocess; the runner dispatches `STAGE_INSTRUCTION` to all stage agents and then polls the bus for completion criteria from any of them.
- **The orchestration loop is single-threaded.** `bus.wait()` blocks the runner loop with a 30-second timeout slice. The stage deadline is checked on each iteration.
- **Interactive mode adds one background thread.** When `--interactive` is active, the stage orchestration runs on a background worker thread while `InteractiveSession` owns the main-thread REPL. Ownership is lock-free: `workflow_done`/`outcome` are written only by the worker, `abort_requested` may be set idempotently by either side, and `fatal_reason` is published before `abort_requested` so it is observed first. Non-interactive runs remain single-threaded.
- **Agent subprocesses use `start_new_session=True`.** Shutdown sends SIGTERM to the process group, ensuring agent child processes are also terminated.

## 9. Scope and run identity

Each run is assigned:

- `run_id`: 12-character lowercase hex string from `uuid4().hex[:12]`.
- `scope`: `{workflow.name}.{run_id}` — the AgentBus scope for all events in this run.

The scope is used as the directory-style namespace within AgentBus and appears in every bus event. Different runs of the same workflow use different scopes and do not interfere.

## 10. Error handling and abort

Any unhandled exception in the main execution path triggers:

1. `bus.emit(WORKFLOW_ABORT, interrupt=True)` — wakes all blocked agent waits.
2. `result.ok = False` with the exception message as the reason.
3. The `finally` block shuts down agents and the bus server, and writes the summary.

## 11. Progress reporting

Long-running agent tasks emit `PROGRESS` broadcast events so reviewers and any human observer can see work advancing between coordination events.

- **Emission is the agent's responsibility.** The runner bootstrap instructs agents to emit a `PROGRESS` broadcast when a task will take more than a couple of minutes, plus follow-up events at natural checkpoints (a finished file, a completed section, an `X of Y` milestone). Trivial work is excluded.
- **Required metadata.** Every `PROGRESS` event carries `metadata.stage_id`, `metadata.task`, and `metadata.progress`; the body stays brief.
- **Fire-and-forget.** `PROGRESS` is a broadcast (no `dest`); agents never wait for acknowledgement.
- **Runner handling.** `StageRunner.run()` logs active-stage `PROGRESS` at INFO and `continue`s, so it is preserved in `stages/{id}/status.json` but never satisfies a completion criterion. In interactive mode the event also surfaces in the human's feed (de-emphasised colour).

## 12. Interactive mode (human-in-the-loop)

When `runner run --interactive` (or the `interactive` workflow input) is set, a human joins the run scope as the bus participant `human`.

- **Session startup.** `run.py` resolves the effective `interactive` value, records it in the normalized inputs and `STAGE_INSTRUCTION` metadata, and starts `InteractiveSession` before stage waiting. The participant `human` is excluded from the `AGENT_READY` quorum and from default stage completion criteria unless explicitly named.
- **Mail-reader REPL.** `interactive.py` renders bus events live, maintains an inbox of pending `dest=human` events (broadcasts excluded), and lets the human open, reply to, or dismiss each item. Replies (`ANSWER`/`APPROVE`/`REJECT`/`MESSAGE`) are emitted with `source=human`, `dest=` the original sender, and `metadata.reply_to_seq`. The human may also compose new outbound events to one agent, several named agents, or broadcast; recipients are de-duplicated and unknown names are rejected.
- **Non-blocking input.** A background poller drains the bus on each `select.select()` timeout slice (POSIX-only) so new mail appears even while an input prompt is open. Failed sends preserve the draft for retry.
- **Lifecycle.** The session exits cleanly on `WORKFLOW_COMPLETE` and on `WORKFLOW_ABORT`/fatal error (after rendering the final outcome). The inbox is run-local and not persisted. Persistent bus failure sets `fatal_reason` and requests abort.

## 13. Bootstrap composition (runner vs workflow)

The bootstrap delivered to each agent is composed from two parts so workflow authors write only workflow-specific guidance.

- **Runner bootstrap (always first).** `runner/prompts/agent-bootstrap.md` is the self-contained, generic contract: bus-wait loop, `STAGE_INSTRUCTION` metadata, event emission, progress reporting, permission enforcement, secret handling, termination, and file-output rules. It is a plain string template (eight substitutions).
- **Workflow bootstrap (appended).** If an agent declares `bootstrap_prompt_file`, `render_bootstrap()` appends it after a `---` rule and a `## Workflow-specific instructions` heading. Workflow files carry only ownership, coordination protocols, output formats, and workflow-specific constraints.
- **Compatibility.** Ordering and the `bootstrap_prompt_file` mechanism are unchanged; a missing/unreadable file fails through the existing error path; workflows that still duplicate runner-provided instructions render and run without error.

A `STAGE_FAILED` event from any agent raises `RuntimeError` inside `execute()`, which then follows the same abort path. This means a single agent failure always terminates the entire run.

## 14. Resume (skipping completed stages)

`runner run --resume` finishes a halted run without repeating work that already succeeded.

- **Completion source of truth.** `_load_completed_stages()` reads each `stages/<id>/status.json`; a stage with `ok: true` is treated as done. Malformed or missing files mean "not completed".
- **Skip in the stage loop.** `execute()` iterates stages in declaration order; a completed stage is appended to the result (preserving its original `started_at`/`ended_at`) and its `StageRunner.run()` is not called. The first non-completed stage onward runs normally.
- **Stage granularity.** Resume restarts the first incomplete stage in full — agents are stateless across attempts and re-read prior stages' outputs from the run directory. There is no mid-stage continuation.
- **Fresh identity per attempt.** Each resume generates a new `run_id`/scope, so the bus starts clean and writes a new `bus/storage/<scope>.jsonl`; earlier event logs remain for audit. `summary.json` is overwritten to describe the resumed run.
- **Prompt resolution.** Resume reuses the original `workflow_path` and `--input`, so stage prompt files resolve relative to the workflow file (not the run-directory audit copy).
