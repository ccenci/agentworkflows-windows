# Acceptance test plan

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-18 |
| Status | Draft |
| Tested sources | `docs/requirements/functional-requirements.md`, `docs/requirements/ralph-loop-requirements.md`, `docs/designs/arch-overview.md`, `docs/manual/cli-reference.md`, `docs/manual/quickstart.md`, `docs/manual/agent-guide.md`, `runner/prompts/agent-bootstrap.md`, `tests/test_agents.py`, `tests/test_interactive.py`, `tests/test_run_interactive.py`, `tests/test_task_stage.py`, `tests/test_workflow.py` |

## 1. Purpose

This plan defines acceptance validation for the agentic workflow runner MVP. The runner is a CLI orchestration engine that loads workflow YAML, spawns agent subprocesses, drives them through sequential stages over AgentBus, and writes a structured run directory.

## 2. Source documents

| Source | Coverage |
| --- | --- |
| `docs/requirements/product-overview.md` | Product vision, users, core concepts, MVP boundaries. |
| `docs/requirements/functional-requirements.md` | FR-001 through FR-027. |
| `docs/designs/arch-overview.md` | Module map, run lifecycle, stage state machine, agent lifecycle, concurrency model, progress reporting, interactive mode, bootstrap composition. |
| `docs/manual/cli-reference.md`, `docs/manual/quickstart.md` | User-facing interactive-mode invocation, keybindings, and compose/reply behaviour. |
| `docs/manual/agent-guide.md` | Runner-provided bootstrap instructions, including the mandatory startup sequence. |

## 3. Quality gates

| Priority | Gate |
| --- | --- |
| P0 | Valid workflow YAML loads without error; invalid YAML produces clear error messages with field paths. |
| P0 | All agent processes are started before any stage begins; a missing `AGENT_READY` produces a clear timeout or crash error. |
| P0 | Stage instructions are delivered to each participating agent via directed bus events. |
| P0 | A `STAGE_FAILED` event aborts the run immediately with `WORKFLOW_ABORT` (interrupt). |
| P0 | Stage timeout terminates the stage with a clear reason after the declared seconds. |
| P0 | `AGENTIC_AGENT_PERMISSION` is set correctly for every agent. |
| P0 | `finally` block executes on any outcome: agents shut down, bus stops, summary is written. |
| P0 | Interactive mode shows a live mail-reader-style event list, keeps reply composition isolated from concurrent event traffic, and aborts or fails cleanly on quit and bus loss. |
| P0 | The shared bootstrap prompt tells every agent to emit `AGENT_READY` before entering the blocking bus-wait loop, and the rendered startup command uses the concrete agent identity. |
| P0 | Task-based producer reviews accept `human` as an approver, converge on human `APPROVE`/`COMMENT` verdicts, preserve mixed-approver behaviour, and fail fast with a clear message when `--interactive` is absent. |
| P1 | Input normalisation honours required fields, defaults, and override precedence. |
| P1 | Event criteria (source-set, count) and file criteria are evaluated correctly. |
| P1 | Dry-run mode validates and renders prompts without starting bus or agents. |
| P1 | Run directory layout matches specification. |
| P1 | `runner validate` catches all schema violations with stable exit codes. |
| P1 | Interactive detail, reply, and compose flows preserve the `InteractiveSession` lifecycle contract while exposing the documented keybindings and validation rules. |
| P1 | The agent guide documents `AGENT_READY` as the mandatory first bus event, without changing ready-gate behaviour. |

## 4. Test environment

Use isolated temporary directories for all automated tests.

| Item | Expectation |
| --- | --- |
| OS | Linux or macOS (Unix domain sockets required by AgentBus). |
| Runtime | Python 3.12+. |
| `agent-bus` | Real `agent-bus` CLI available on PATH for integration tests. |
| Agent stubs | Lightweight shell scripts or Python scripts that emit bus events on cue. |
| Run directory | Temporary directory per test; cleaned up after the test. |
| Bus socket | Default `bus/bus.sock` inside the temporary run directory. |

## 5. Test data and fixtures

| Fixture | Example values |
| --- | --- |
| Workflow names | `code-review`, `test.workflow`, `w-1` |
| Invalid workflow names | `""`, `_starts-invalid`, `name/with/slash`, 65-character name |
| Agent names | `reviewer`, `summariser`, `coder` |
| Stage IDs | `fetch`, `review.loop`, `stage-1` |
| Inputs | `pr_url: "https://example.com/pr/1"`, `count: 3` |
| Permission values | `review_only`, `code_suggestion_allowed` |
| Completion event types | `STAGE_COMPLETE`, `READY_FOR_REVIEW` (custom) |
| Bootstrap substitutions | All 8 placeholder strings and their replacements |

## 6. Acceptance test suites

### ATP-001: Workflow loading and schema validation

**References:** FR-001  
**Priority:** P0  
**Method:** Unit tests and CLI integration tests.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-001.1 | Load a valid minimal workflow YAML. | `load_workflow()` returns a `Workflow` with correct `name`, `agents`, `stages`. |
| ATP-001.2 | Load a workflow with all optional fields set. | All fields are populated correctly in the dataclasses. |
| ATP-001.3 | YAML missing `apiVersion`. | `WorkflowError` with field path and message. |
| ATP-001.4 | YAML with invalid `metadata.name` pattern. | `WorkflowError` naming the invalid field. |
| ATP-001.5 | YAML with `metadata.name` exceeding 64 characters. | `WorkflowError`. |
| ATP-001.6 | Two agents with the same `name`. | `WorkflowError: duplicate agent names`. |
| ATP-001.7 | Two stages with the same `id`. | `WorkflowError: duplicate stage id`. |
| ATP-001.8 | Stage `agents` list references an unknown agent. | `WorkflowError` naming the unknown agent. |
| ATP-001.9 | Stage with neither `agents` nor `instructions`. | `WorkflowError`. |
| ATP-001.10 | `runner validate` on valid workflow. | Exit `0`; output includes `OK: workflow={name} agents={N} stages={M}`. |
| ATP-001.11 | `runner validate` on invalid workflow. | Exit `1`; output includes `INVALID:` and the validation message. |

### ATP-002: Input normalisation

**References:** FR-002  
**Priority:** P1  
**Method:** Unit tests.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-002.1 | All required inputs supplied. | Normalised dict contains all supplied values. |
| ATP-002.2 | Optional input absent; default declared. | Default value is used. |
| ATP-002.3 | Optional input supplied; default declared. | Supplied value overrides default. |
| ATP-002.4 | Required input absent, no default. | `WorkflowError: missing required input: {name}`. |
| ATP-002.5 | Extra key not declared in workflow. | Key is passed through without error. |
| ATP-002.6 | Inputs file is an empty YAML document (`null`). | Treated as empty dict; required-field check applies. |

### ATP-003: Run directory layout

**References:** FR-003  
**Priority:** P1  
**Method:** Integration test.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-003.1 | `execute()` completes (dry run or real). | Subdirs `inputs/`, `prompts/`, `bus/`, `agents/`, `stages/`, `artifacts/` are created. |
| ATP-003.2 | Run dir path has missing parents. | Parents are created automatically. |
| ATP-003.3 | `workflow.yaml` is copied. | `{run_dir}/workflow.yaml` matches source. |
| ATP-003.4 | Inputs file is supplied. | `{run_dir}/inputs.yaml` is created. |
| ATP-003.5 | `inputs.normalized.json` is written. | File exists; JSON matches merged inputs. |

### ATP-004: Bootstrap prompt rendering

**References:** FR-005  
**Priority:** P0  
**Method:** Unit tests.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-004.1 | Render standard bootstrap for a `review_only` agent. | All 8 placeholders are replaced; `{permission}` → `review_only`. |
| ATP-004.2 | Render standard bootstrap for a `code_suggestion_allowed` agent. | `{permission}` → `code_suggestion_allowed`. |
| ATP-004.3 | `bootstrap_prompt_file` is set. | Extra prompt is appended after `---` separator. |
| ATP-004.4 | `bootstrap_prompt_file` is not set. | No separator or extra content appended. |
| ATP-004.5 | Rendered prompt is written to `agents/{name}/bootstrap.md`. | File exists and matches rendered text. |
| ATP-004.6 | Placeholder `{bus_socket}` contains the correct socket path. | Value matches `bus/bus.sock` inside the run dir. |

### ATP-005: Agent process spawning and environment

**References:** FR-006  
**Priority:** P0  
**Method:** Integration tests with a stub agent that writes its environment to a file.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-005.1 | Start an agent with default command. | Process is spawned; `pid` file is written. |
| ATP-005.2 | Start an agent with custom `command`. | The custom executable is invoked. |
| ATP-005.3 | Bootstrap prompt is delivered via stdin. | Agent reads the full prompt before stdin is closed. |
| ATP-005.4 | `AGENTIC_SCOPE` is set to `{name}.{run_id}`. | Agent process sees correct env var. |
| ATP-005.5 | `AGENTIC_BUS_SOCKET` points to the correct socket. | Agent can connect to the bus. |
| ATP-005.6 | `AGENTIC_AGENT_PERMISSION` matches declared `permission`. | `review_only` or `code_suggestion_allowed` as declared. |
| ATP-005.7 | `COPILOT_MODEL` is set from `model.name`. | Env var matches workflow declaration. |
| ATP-005.8 | `model.api_key_env` remapping. | Value of the named host variable becomes `COPILOT_PROVIDER_API_KEY` in the agent env. |
| ATP-005.9 | Per-agent `env` overrides are applied. | Declared key-value pairs appear in agent env. |
| ATP-005.10 | `stdout.log` and `stderr.log` capture agent output. | Files exist; agent output is written there. |

### ATP-006: AGENT_READY collection

**References:** FR-007  
**Priority:** P0  
**Method:** Integration tests with stub agents.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-006.1 | All agents emit `AGENT_READY` before the deadline. | First stage begins normally. |
| ATP-006.2 | One agent emits `AGENT_READY` after a short delay. | Runner waits and proceeds once all agents are ready. |
| ATP-006.3 | An agent does not emit `AGENT_READY` within the deadline. | `TimeoutError` naming the missing agent. |
| ATP-006.4 | An agent process exits before emitting `AGENT_READY`. | `RuntimeError` naming the crashed agent, raised before the deadline. |
| ATP-006.5 | Multiple agents: one ready immediately, one slow. | Runner collects both; proceeds once all are seen. |

### ATP-007: Stage instruction dispatch

**References:** FR-008  
**Priority:** P0  
**Method:** Integration tests; inspect bus event history.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-007.1 | Stage with two agents and `instructions` entries. | `STAGE_START` broadcast and two directed `STAGE_INSTRUCTION` events are emitted. |
| ATP-007.2 | `STAGE_INSTRUCTION` body for agent with `instructions` entry. | Body matches the content of the referenced prompt file. |
| ATP-007.3 | `STAGE_INSTRUCTION` for agent with no `instructions` entry. | Body contains a default message derived from the stage description. |
| ATP-007.4 | `STAGE_INSTRUCTION` metadata. | Includes `stage_id`, `run_dir`, `outputs_dir`, `inputs`. |
| ATP-007.5 | Instruction file is written to `stages/{id}/instructions/{agent}.md`. | File exists and matches the dispatched body. |
| ATP-007.6 | `outputs_dir` in metadata points to `stages/{id}/outputs/`. | Directory is created; path in metadata is accurate. |

### ATP-008: Event completion criteria evaluation

**References:** FR-009  
**Priority:** P0  
**Method:** Unit tests on `EventCriterionState` and integration tests with stub agents.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-008.1 | Default criteria: all agents emit `STAGE_COMPLETE`. | Stage advances when the last agent's `STAGE_COMPLETE` is received. |
| ATP-008.2 | Source-list criterion: `source: [a, b]`. | Stage does not advance until both `a` and `b` have emitted the required type. |
| ATP-008.3 | Source-list criterion: only one of two emits. | Stage waits; criterion not satisfied. |
| ATP-008.4 | Single-source criterion: `source: "a"`. | Satisfied after one emission from `a`. |
| ATP-008.5 | Count criterion: `count: 3`, no source. | Satisfied after 3 emissions of the type from any source. |
| ATP-008.6 | Count criterion: `count: 3`, only 2 emitted before timeout. | Timeout; criterion not satisfied. |
| ATP-008.7 | Multiple criteria must all be satisfied. | Stage advances only when every criterion is satisfied simultaneously. |
| ATP-008.8 | Event with non-matching `metadata.stage_id` is ignored. | Criterion state does not advance. |
| ATP-008.9 | Event without `metadata.stage_id` is accepted permissively. | Criterion state advances. |

### ATP-009: File completion criteria evaluation

**References:** FR-010  
**Priority:** P0  
**Method:** Integration tests; create/absent files during stage execution.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-009.1 | File exists at start of stage poll. | File criterion satisfied immediately on first loop iteration. |
| ATP-009.2 | File created by agent during stage execution. | Criterion satisfied on the next loop iteration after creation. |
| ATP-009.3 | `min_bytes` set; file smaller than threshold. | Criterion not satisfied until file reaches the threshold size. |
| ATP-009.4 | `min_bytes` not set; file exists but is empty. | Criterion satisfied (existence only). |
| ATP-009.5 | File never created; stage times out. | Timeout; file criterion was the blocker. |

### ATP-010: STAGE_FAILED abort

**References:** FR-011  
**Priority:** P0  
**Method:** Integration tests with a stub agent that emits `STAGE_FAILED`.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-010.1 | One agent emits `STAGE_FAILED`. | Stage returns `ok=False` immediately. |
| ATP-010.2 | `STAGE_FAILED` body is included in the failure reason. | `StageRunResult.reason` contains agent name and body. |
| ATP-010.3 | `execute()` raises on stage failure. | `WORKFLOW_ABORT` (interrupt) is emitted; finally block runs. |
| ATP-010.4 | `WORKFLOW_ABORT` has `interrupt=True`. | Other agent waits wake immediately via interrupt bypass. |
| ATP-010.5 | `summary.json` is written even on abort. | File exists; `ok=false` with the failure reason. |

### ATP-011: Stage timeout

**References:** FR-012  
**Priority:** P0  
**Method:** Integration tests with a stub agent that does not emit completion.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-011.1 | No completion events arrive within `timeout_seconds`. | Stage returns `ok=False, reason="timeout after {N}s"`. |
| ATP-011.2 | Short `timeout_seconds` (e.g., 2 s) causes fast timeout. | Stage aborts within 5 s of the deadline. |
| ATP-011.3 | Criteria partially satisfied (some events arrived) but incomplete at deadline. | Timeout still fires. |
| ATP-011.4 | Stage runner uses ≤30 s timeout slices. | Runner remains responsive; deadline checked each slice. |

### ATP-012: Multi-stage sequencing

**References:** FR-009 (stage ordering implied), product overview  
**Priority:** P1  
**Method:** Integration test with two-stage workflow and stub agents.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-012.1 | Two-stage workflow; both succeed. | Stage 2 `STAGE_INSTRUCTION` is emitted only after stage 1 `STAGE_COMPLETE` is received. |
| ATP-012.2 | Stage 1 fails; stage 2 does not start. | No `STAGE_INSTRUCTION` for stage 2 appears in bus history. |
| ATP-012.3 | `stages/{id}/status.json` is written for each stage. | Files exist with correct `id`, `ok`, `reason`, `started_at`, `ended_at`. |

### ATP-013: Artifact checking

**References:** FR-014  
**Priority:** P0  
**Method:** Integration tests; control artifact file presence.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-013.1 | Required artifact present at correct path. | Run exits `0`; artifact listed as present in summary. |
| ATP-013.2 | Required artifact absent. | `RuntimeError` raised; `WORKFLOW_ABORT` emitted; run exits `1`. |
| ATP-013.3 | Optional artifact absent. | Run exits `0`; artifact listed as absent in summary. |
| ATP-013.4 | `summary.json` artifacts list reflects correct presence. | Each artifact entry has `name`, `path`, `present`. |

### ATP-014: Summary generation

**References:** FR-015  
**Priority:** P1  
**Method:** Integration tests; inspect output files.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-014.1 | Successful run. | `summary.json` has `ok=true`, per-stage entries, artifact list. |
| ATP-014.2 | Failed run (stage timeout). | `summary.json` has `ok=false` with the failure reason. |
| ATP-014.3 | `summary.md` contains a human-readable stage table. | Stage IDs, ok/fail, and durations appear in Markdown. |
| ATP-014.4 | Summary is written even when an exception is raised. | `summary.json` and `summary.md` exist after an aborted run. |
| ATP-014.5 | Per-stage `started_at` and `ended_at` are timestamps. | Values are numeric (Unix timestamps). |

### ATP-015: CLI `run` exit codes

**References:** FR-016  
**Priority:** P0  
**Method:** CLI black-box tests.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-015.1 | Successful run. | Exit `0`; stdout contains `OK: run {run_id}`. |
| ATP-015.2 | Workflow fails (e.g., stage failed). | Exit `1`; stderr contains `FAILED:` and the reason. |
| ATP-015.3 | Invalid workflow path. | Exit `1`; error message references the path. |
| ATP-015.4 | Missing required input. | Exit `1`; error message names the missing input. |

### ATP-016: CLI `validate` command

**References:** FR-017  
**Priority:** P1  
**Method:** CLI black-box tests.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-016.1 | Valid workflow. | Exit `0`; `OK: workflow={name} agents={N} stages={M}`. |
| ATP-016.2 | Invalid workflow (schema error). | Exit `1`; `INVALID:` with error details. |
| ATP-016.3 | No bus server started. | AgentBus is never invoked during validate. |
| ATP-016.4 | No agents spawned. | No subprocesses other than the `runner validate` process itself. |

### ATP-017: Dry-run mode

**References:** FR-018  
**Priority:** P1  
**Method:** Integration tests.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-017.1 | `--dry-run` flag with valid workflow. | Exits `0`; `agents/{name}/bootstrap.md` files exist for each agent. |
| ATP-017.2 | Bus socket does not exist after dry run. | `bus/bus.sock` is absent; bus server was never started. |
| ATP-017.3 | No agent processes left running after dry run. | No orphan subprocess from the run. |
| ATP-017.4 | `inputs.normalized.json` is written in dry run. | File exists with merged inputs. |
| ATP-017.5 | Missing required input fails fast in dry run. | `WorkflowError` before any bootstrap rendering. |

### ATP-018: Model policy enforcement

**References:** FR-019  
**Priority:** P0  
**Method:** Integration tests with env-inspection stub agents.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-018.1 | Agent declared `review_only`. | `AGENTIC_AGENT_PERMISSION=review_only` in agent env. |
| ATP-018.2 | Agent declared `code_suggestion_allowed`. | `AGENTIC_AGENT_PERMISSION=code_suggestion_allowed` in agent env. |
| ATP-018.3 | Bootstrap prompt `{permission}` substitution. | `review_only` or `code_suggestion_allowed` appears in `bootstrap.md`. |

### ATP-019: Interactive human collaboration mode

**References:** FR-021  
**Priority:** P0  
**Method:** Unit tests around the headless controller/TUI adapter plus integration tests with a scripted bus and terminal harness. Primary automated coverage lives in `tests/test_interactive.py` and `tests/test_run_interactive.py`; exploratory concurrency cases should stay automated so prompt-corruption regressions are caught in CI.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-019.1 | `runner run --interactive`. | Effective `interactive=true` recorded in `inputs.normalized.json` and `STAGE_INSTRUCTION` metadata. |
| ATP-019.2 | Effective-value resolution matrix (CLI flag vs `interactive` input). | CLI flag and input combine to the documented effective value. |
| ATP-019.3 | Interactive run startup. | Runner joins the scope as `human`, starts the interface before stage waiting, and excludes `human` from the `AGENT_READY` quorum and default stage completion unless explicitly named. |
| ATP-019.4 | Unified live message list. | All bus events appear in one scrollable list with newest events appended at the bottom and no manual refresh. |
| ATP-019.5 | Message row rendering. | Each row shows the full sequence number, timestamp, type, source, destination, and a short body preview. |
| ATP-019.6 | Human-directed styling. | Events addressed to `human` use the dedicated `human-directed` style; bold is used when the terminal supports it, and the style remains distinguishable in automated tests. |
| ATP-019.7 | Arrow-key navigation and open. | Up/down moves the current selection, and Enter opens the selected message without typed commands. |
| ATP-019.8 | Detail view content and exit. | Detail view shows full sequence number, type, source, destination, timestamp, body, and metadata; long content scrolls; `q` and Escape return to the list. |
| ATP-019.9 | Reply from detail view. | For a human-addressed message, `r` opens reply compose; allowed types are `ANSWER`/`APPROVE`/`COMMENT`/`REJECT`/`MESSAGE`; multi-line body emits `source=human`, `dest=` original sender, and `metadata.reply_to_seq`. |
| ATP-019.10 | Reply cancel. | Entering `:cancel` abandons the draft, returns to the detail view, and emits no event. |
| ATP-019.11 | Reply under concurrent traffic. | Incoming events during reply composition do not redraw, duplicate, or corrupt the compose prompt or already-entered text. |
| ATP-019.12 | Compose from message list. | Compose supports single-recipient, multi-recipient, and broadcast sends; valid recipients are declared workflow agents only; `human` and unknown names are rejected; valid recipients are de-duplicated. |
| ATP-019.13 | Quit from list view. | Pressing `q` from the list triggers the existing human-abort path: `WORKFLOW_ABORT` is emitted with `interrupt=true`, the interface exits promptly, and the run fails. |
| ATP-019.14 | Terminal lifecycle and fatal bus loss. | Interface exits cleanly on `WORKFLOW_COMPLETE` and `WORKFLOW_ABORT`; bus loss surfaces a one-line user-visible fatal error mentioning the bus connection loss and ends the run unsuccessfully. |
| ATP-019.15 | Interactive regression surface. | Existing interactive activation, quorum, and lifecycle acceptance tests continue to pass alongside the TUI-specific cases. |
| ATP-019.16 | Reply to `DRAFT_READY`. | Replying to a human-directed `DRAFT_READY` defaults to `APPROVE`, allows override to `COMMENT`, and preserves `in_reply_to` correlation to the selected draft sequence. |

### ATP-020: Self-contained runner bootstrap

**References:** FR-022  
**Priority:** P1  
**Method:** Unit tests on `render_bootstrap()` and file inspection.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-020.1 | Render with no `extra_prompt`. | Output names the bus-wait loop, `STAGE_INSTRUCTION` metadata keys, `STAGE_COMPLETE`/`STAGE_FAILED`, permission, `WORKFLOW_COMPLETE`/abort, and secrets. |
| ATP-020.2 | Render with an `extra_prompt`. | Runner content appears before the workflow content. |
| ATP-020.3 | Separator/heading. | The `---` separator and `## Workflow-specific instructions` heading appear exactly once, immediately before the workflow content. |
| ATP-020.4 | No `extra_prompt`. | No separator or transition heading is emitted. |
| ATP-020.5 | Workflow bootstrap line budget. | Total across the six `code-update` bootstrap files is ≤ 293 lines. |
| ATP-020.6 | Backward compatibility. | A workflow bootstrap that duplicates runner-provided instructions still renders and runs without error. |

### ATP-021: PROGRESS broadcast events

**References:** FR-023  
**Priority:** P0  
**Method:** Integration tests with a stub bus.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-021.1 | `PROGRESS` only, no completion event. | Stage does not complete; it times out (PROGRESS satisfies no criterion). |
| ATP-021.2 | `PROGRESS` then `STAGE_COMPLETE`. | Stage completes normally; PROGRESS did not interfere. |
| ATP-021.3 | Active-stage `PROGRESS` received. | Logged at INFO with agent, stage id, `task`, and `progress`. |
| ATP-021.4 | Malformed `PROGRESS` metadata. | Logged without raising; stage processing continues. |
| ATP-021.5 | Bootstrap content. | `agent-bootstrap.md` has a progress-reporting section; each `code-update` workflow bootstrap names a role-specific checkpoint. |

### ATP-022: Resume a halted run

**References:** FR-024  
**Priority:** P1  
**Method:** Unit tests on `_load_completed_stages()`; integration tests on `execute()` with a fake bus and patched stage runner; CLI tests.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-022.1 | `status.json` files with mixed `ok` values. | `_load_completed_stages` returns only the `ok: true` stage ids. |
| ATP-022.2 | Missing or malformed `status.json`. | Treated as not-completed; no error raised. |
| ATP-022.3 | `execute(resume=True)` with one completed stage. | The completed stage is not dispatched; remaining stages run; result lists every stage. |
| ATP-022.4 | `execute(resume=False)` with a completed `status.json`. | All stages run; `status.json` is ignored without `--resume`. |
| ATP-022.5 | `--resume` on a directory with nothing completed. | Behaves like a normal run (all stages dispatched). |
| ATP-022.6 | CLI wiring. | `runner run --resume` forwards `resume=True` to `execute()`; the default is `False`. |

### ATP-023: Mandatory AGENT_READY startup sequence

**References:** FR-025, FR-026  
**Priority:** P0  
**Method:** Unit tests on `render_bootstrap()` plus prompt and manual-document inspection.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-023.1 | Inspect `runner/prompts/agent-bootstrap.md`. | The closing startup sequence appears after the rules block and before workflow-specific instructions. |
| ATP-023.2 | Inspect the startup step 1 example in `agent-bootstrap.md`. | The example emits `AGENT_READY` and uses `{agent_name}`, `{scope}`, and `{bus_socket}` template variables. |
| ATP-023.3 | Render a bootstrap with a concrete agent name via `render_bootstrap()`. | The rendered output contains `AGENT_READY` and the `--source` argument contains the concrete agent name rather than `{agent_name}`. |
| ATP-023.4 | Render a bootstrap with workflow-specific content appended after `BOOTSTRAP_TRANSITION`. | The `AGENT_READY` emit command appears before the appended workflow-specific content, and the blocking `agent-bus wait` guidance remains the second startup step. |
| ATP-023.5 | Inspect `docs/manual/agent-guide.md`. | The runner-provided instructions section contains a startup-sequence note stating that every agent emits `AGENT_READY` before blocking on the bus. |

### ATP-024: Human approvers in task-stage review loops

**References:** FR-021, FR-027  
**Priority:** P0  
**Method:** Workflow-validation unit tests, task-stage integration tests with a real bus and fake invoker, and threaded interactive integration tests through `InteractiveSession`. Manual terminal smoke is acceptable only as a fallback for the threaded interactive path.

| ID | Scenario | Expected result |
| --- | --- | --- |
| ATP-024.1 | Workflow validation with `approvals: ["human"]`. | `load_workflow()` accepts the workflow even though `human` is not a declared agent. |
| ATP-024.2 | Workflow validation with an unknown non-human approver. | Validation still fails through the existing `WorkflowError` path naming the unknown approver. |
| ATP-024.3 | Producer with `approvals: ["human"]`; simulated human emits `APPROVE` in reply to the draft sequence. | The review loop converges on the first round, the stage completes successfully, and the producer is not re-invoked for a redraft. |
| ATP-024.4 | Producer with `approvals: ["human"]`; simulated human emits `COMMENT` then `APPROVE` for the next draft sequence. | The first comment triggers a producer redraft, a fresh `DRAFT_READY` is emitted with a new sequence, and the later approval converges the review loop. |
| ATP-024.5 | Mixed approver set `["reviewer", "human"]`. | The round stays open until both the agent reviewer and the human have emitted verdicts for the current draft; order does not matter. |
| ATP-024.6 | Non-interactive run with a `human` approver. | `execute()` fails before task dispatch with `ok=false` and a clear message that a human approver requires `--interactive`; no reviewer agent is invoked for the human path. |
| ATP-024.7 | Real threaded interactive run; human replies `APPROVE` from the console to `DRAFT_READY`. | Task orchestration runs concurrently with `InteractiveSession`, the review request is surfaced in the console, the emitted verdict has `source="human"` and correct `in_reply_to`, and the run completes successfully. |
| ATP-024.8 | Real threaded interactive run; human replies `COMMENT` then `APPROVE` from the console. | The console-driven comment produces a second `DRAFT_READY`, the second reply targets the new draft sequence, and the run completes after the redraft. |
| ATP-024.9 | Existing all-agent approver flow after human-approver support is added. | Existing agent-only approval tests continue to pass with no behavioural change to non-human reviewers. |

## 7. Requirement traceability matrix

| Requirement | ATP coverage |
| --- | --- |
| FR-001 | ATP-001 |
| FR-002 | ATP-002 |
| FR-003 | ATP-003 |
| FR-004 | ATP-007 (bus start implied), ATP-010 (abort), ATP-014 (finally) |
| FR-005 | ATP-004 |
| FR-006 | ATP-005 |
| FR-007 | ATP-006 |
| FR-008 | ATP-007 |
| FR-009 | ATP-008 |
| FR-010 | ATP-009 |
| FR-011 | ATP-010 |
| FR-012 | ATP-011 |
| FR-013 | ATP-010, ATP-013 |
| FR-014 | ATP-013 |
| FR-015 | ATP-014 |
| FR-016 | ATP-015 |
| FR-017 | ATP-016 |
| FR-018 | ATP-017 |
| FR-019 | ATP-018 |
| FR-020 | ATP-006 |
| FR-021 | ATP-019, ATP-024 |
| FR-022 | ATP-020 |
| FR-023 | ATP-021 |
| FR-024 | ATP-022 |
| FR-025 | ATP-023 |
| FR-026 | ATP-023 |
| FR-027 | ATP-024 |

## 8. Suggested automation layers

| Layer | Purpose | Example coverage |
| --- | --- | --- |
| Unit | Fast core logic without subprocesses | workflow parsing, input normalisation, bootstrap rendering, criterion evaluation |
| Integration | Real bus + stub agents in temp dir | stage dispatch, AGENT_READY, STAGE_FAILED, timeout, artifact check |
| CLI black-box | Installed `runner` command | exit codes, output format, dry-run, validate |
| Negative | Fault injection | invalid YAML, missing inputs, crashed agents, missing artifacts |

## 9. Open risks

| Risk | Severity | Recommendation |
| --- | --- | --- |
| Stub agents must faithfully simulate the event loop; complex scenarios may require multi-step choreography. | S3 | Build a reusable stub agent library that can be scripted per test case. |
| Full-screen TUI automation can be flaky if rendering and key handling are not separable from the terminal adapter. | S2 | Keep the navigation/composition state machine headless and cover terminal-specific rendering with a thin adapter harness. |
| Stage timeout tests require real elapsed time, slowing the test suite. | S3 | Use very short `timeout_seconds` (2–3 s) in timeout-specific tests; isolate them from the main suite. |
| Agent process group cleanup varies between OS versions. | S3 | Test shutdown (SIGTERM → SIGKILL) explicitly; verify no orphan processes remain after the run. |
| Bootstrap prompt `{events_log}` path is currently not used by the runner itself (it is informational for agents). | S4 | Confirm the path is valid and document its purpose clearly. |
