# Agent guide

This page explains how the runner delivers work to agent processes, what bus events they send and receive, and how the permission model works.

## What an agent is

An agent is a long-lived subprocess spawned by the runner before the first stage begins. The runner pipes a bootstrap prompt into the agent's stdin and leaves it running. The agent then drives itself using the AgentBus skill, emitting and waiting for events until it receives a termination signal.

The default executable is `/opt/agentic/llm-agent.sh`. Override it per-agent with the `command` field in the workflow YAML.

## Runner-provided vs workflow-provided instructions

The agent's bootstrap prompt has two sections, separated by a horizontal rule and the heading `## Workflow-specific instructions`:

| Section | Source | What it covers |
| --- | --- | --- |
| **Runner bootstrap** | `runner/prompts/agent-bootstrap.md` (always prepended) | Bus-wait loop, `STAGE_INSTRUCTION` metadata fields, emitting `STAGE_COMPLETE`/`STAGE_FAILED`, permission enforcement, termination on `WORKFLOW_COMPLETE`/`ABORT`, secret handling, event brevity, file-output rules. |
| **Workflow-specific instructions** | `bootstrap_prompt_file` (appended, optional) | Agent ownership (directories/files), coordination protocols per stage, output formats, workflow-specific file-boundary constraints. |

The runner bootstrap is the single source of truth for generic agent-framework interaction. Workflow bootstrap files should **not** repeat bus-loop instructions, secret-handling rules, or termination behaviour — the runner already injects them. Duplicating runner-provided instructions is tolerated (for backward compatibility during migration) but is no longer recommended.

The runner bootstrap ends with a **startup sequence** whose first step is to emit `AGENT_READY` before blocking on the bus (see *The agent event loop* below).

When a `bootstrap_prompt_file` is present, the rendered prompt always follows this structure:

```markdown
{runner bootstrap content}

---

## Workflow-specific instructions

{workflow bootstrap content}
```

## Environment variables

The runner sets these variables in every agent's environment:

| Variable | Value | Notes |
| --- | --- | --- |
| `AGENTIC_AGENT_NAME` | agent `name` from YAML | The agent's identity on the bus. |
| `AGENTIC_AGENT_PERMISSION` | `review_only` or `code_suggestion_allowed` | The declared permission level. |
| `AGENTIC_SCOPE` | `{workflow.name}.{run_id}` | AgentBus scope for this run. |
| `AGENTIC_BUS_SOCKET` | path to `bus.sock` | Connect to the bus with `--socket "$AGENTIC_BUS_SOCKET"`. |
| `AGENTIC_RUN_ID` | 12-character hex string | Unique identifier for this run. |
| `AGENTIC_RUN_DIR` | absolute path | Root of the run directory. |
| `COPILOT_MODEL` | model `name` from YAML | LLM model identifier. |
| `COPILOT_PROVIDER_BASE_URL` | `model.provider_base_url` | LLM gateway URL, if set. |
| `COPILOT_OFFLINE` | `true` | Set when `model.offline` is `true`. |
| `COPILOT_PROVIDER_API_KEY` | value of `model.api_key_env` | Forwarded from host environment. |

## The agent event loop

The runner delivers the full behavioral contract in the bootstrap prompt piped to stdin. In summary, agents follow this loop:

**1. Emit `AGENT_READY`**

After reading the bootstrap prompt, emit `AGENT_READY` to signal readiness:

```bash
agent-bus emit "$AGENTIC_SCOPE" AGENT_READY \
  --source "$AGENTIC_AGENT_NAME" \
  --body 'Ready.' \
  --socket "$AGENTIC_BUS_SOCKET"
```

The runner will not dispatch the first stage until every declared agent has emitted `AGENT_READY`. Use `defaults.agent_ready_timeout_seconds` (default 60 s) to control how long the runner waits.

**2. Wait for `STAGE_INSTRUCTION`**

Block on a directed wait. Use a long timeout because agents may sit idle between stages:

```bash
agent-bus wait "$AGENTIC_SCOPE" \
  --type STAGE_INSTRUCTION \
  --dest "$AGENTIC_AGENT_NAME" \
  --after "$last_seq" \
  --timeout 600 \
  --socket "$AGENTIC_BUS_SOCKET"
```

Always pass `--after "$last_seq"` and advance `last_seq` to the event's `seq` after every successful wait or emit.

**3. Read the instruction**

The `STAGE_INSTRUCTION` event contains:

| Field | Content |
| --- | --- |
| `body` | The stage prompt (from `instructions.<agent>` in the workflow YAML, or a default). |
| `metadata.stage_id` | The stage being executed. |
| `metadata.run_dir` | Absolute path to the run directory. Read inputs from here. |
| `metadata.outputs_dir` | `{run_dir}/stages/{stage_id}/outputs` — write output files here. |
| `metadata.inputs` | Normalised workflow inputs as a JSON object. |

**4. Do the work**

Execute the task described in `body`. Stay within your declared role. Write output files under `outputs_dir`.

**5. Emit `STAGE_COMPLETE` or `STAGE_FAILED`**

When done, emit the result as a broadcast:

```bash
# Success
agent-bus emit "$AGENTIC_SCOPE" STAGE_COMPLETE \
  --source "$AGENTIC_AGENT_NAME" \
  --body "Stage $stage_id done." \
  --metadata "{\"stage_id\":\"$stage_id\",\"outputs\":[\"findings.json\"]}" \
  --socket "$AGENTIC_BUS_SOCKET"

# Failure
agent-bus emit "$AGENTIC_SCOPE" STAGE_FAILED \
  --source "$AGENTIC_AGENT_NAME" \
  --body "Could not fetch PR diff: HTTP 403." \
  --metadata "{\"stage_id\":\"$stage_id\"}" \
  --socket "$AGENTIC_BUS_SOCKET"
```

A `STAGE_FAILED` event causes the runner to abort the run immediately — no subsequent stages execute.

**6. Loop**

Return to step 2 to wait for the next `STAGE_INSTRUCTION`.

## Progress reporting

When you begin a substantive task that will take more than a couple of minutes (writing a design or test plan, implementing code, updating documentation), emit a `PROGRESS` broadcast so other agents and any human observer can see that you are advancing:

```bash
agent-bus emit "$AGENTIC_SCOPE" PROGRESS \
  --source "$AGENTIC_AGENT_NAME" \
  --body 'Optional one-line detail.' \
  --metadata "{\"stage_id\":\"$stage_id\",\"task\":\"writing error-handling section\",\"progress\":\"3 of 7 sections\"}" \
  --socket "$AGENTIC_BUS_SOCKET"
```

- Emit a first `PROGRESS` when you start, then follow-ups at natural checkpoints (a finished subsection, file, or milestone). Prefer a quantitative indicator (`X of Y`, `section N of M`).
- Every `PROGRESS` event carries `metadata.stage_id`, `metadata.task`, and `metadata.progress`. Keep `body` to one line.
- `PROGRESS` is a broadcast (no `--dest`) and fire-and-forget: never wait for an acknowledgement and never block on it.
- Do **not** emit `PROGRESS` for trivial work (a single file read, a short clarification). Only for substantive work.
- `PROGRESS` is informational only: the runner logs it at INFO level and surfaces it in interactive mode, but it never counts toward stage completion and never requires a response.

## Termination

When you receive `WORKFLOW_COMPLETE` or any event with `interrupt: true` (including `WORKFLOW_ABORT`), stop processing and exit cleanly.

Always check the `interrupt` field before processing a received event as a normal match. Interrupt events bypass wait filters for type, source, and destination — they will arrive even if your filter did not request them.

## Permission model

| Permission | Requirement |
| --- | --- |
| `review_only` | Agent MUST NOT propose code changes, patches, or file edits. Produce findings, analysis, and recommendations in prose or structured data only. |
| `code_suggestion_allowed` | Agent may produce code suggestions and file edits. |

The runner enforces this by setting `AGENTIC_AGENT_PERMISSION`. The agent executable is expected to read and honour the value.

## Bus event types reference

All events use the AgentBus scope `{workflow.name}.{run_id}`.

| Event type | Who emits | Direction | When |
| --- | --- | --- | --- |
| `WORKFLOW_START` | runner | broadcast | Before any agents are started. |
| `AGENT_READY` | agent | broadcast | After agent reads bootstrap prompt and is ready. |
| `STAGE_START` | runner | broadcast | At the beginning of each stage. |
| `STAGE_INSTRUCTION` | runner | directed to agent | Delivers the stage prompt to each participating agent. |
| `STAGE_COMPLETE` | agent or runner | broadcast | Agent signals completion; runner echoes when all criteria pass. |
| `STAGE_FAILED` | agent | broadcast | Agent signals unrecoverable failure for the stage. |
| `PROGRESS` | agent | broadcast | Periodic status during a long-running task. Informational only; never counts toward completion. |
| `DRAFT_READY` | runner | directed to approver | The producer's draft is ready for review. Used in task-based stages to request APPROVE/COMMENT from reviewers or `human`. |
| `WORKFLOW_COMPLETE` | runner | broadcast | All stages and artifact checks passed. |
| `WORKFLOW_ABORT` | runner | broadcast, interrupt | Run aborted due to stage failure, timeout, or unhandled exception. |

## Cursor tracking

Track the highest fully processed `seq` and pass it as `--after` on every `wait` and `log` call:

1. Start with `last_seq=0`.
2. After every successful `agent-bus emit`, update `last_seq` to the returned event's `seq`.
3. After every successful `agent-bus wait`, update `last_seq` to the returned event's `seq`.
4. If a wait times out, do not advance `last_seq`.
5. Pass `--after "$last_seq"` on the next call.

This prevents re-processing old events after a restart or timeout.

## File output conventions

- Write all output files under `outputs_dir` (`{run_dir}/stages/{stage_id}/outputs/`).
- Do not write to arbitrary locations in the run directory unless the stage instruction says otherwise.
- Keep `body` in bus events short. Put structured content in files and reference the path in `metadata`.
- Never write API keys, tokens, or passwords to output files or event bodies.
