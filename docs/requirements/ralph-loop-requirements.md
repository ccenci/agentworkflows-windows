# Ralph-loop execution model — requirements

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-17 |
| Status | Draft — proposed redesign of the stage execution engine |
| Supersedes | FR-007 (AGENT_READY gate), FR-008–FR-012 (stage-level instruction/completion model) for stages that adopt the task model |
| Depends on | agent-bus >= 0.2.0 (in_reply_to, server-side filters, idempotency_key, tail) |

## Requirement status terms

| Term | Meaning |
| --- | --- |
| MUST | Required for the first finished product. |
| SHOULD | Strongly recommended unless implementation cost is disproportionate. |
| MAY | Optional. |

## Motivation

The current engine makes each agent own its AgentBus `wait` loop and decide
when to act and when to stop. Two recurring failures result (see docs/bugs):

- Bug 001 (stalls): a stage owner mid-task, or a reviewer that still owes a
  verdict, has no inbound message coming, so the event-driven harness never
  re-launches it; the stage stalls until a human pokes it or it times out.
- Bug 004 (storms): told to "keep looping", agents built detached auto-reply
  daemons that re-emitted the same event hundreds of times with no convergence.

Both share one root cause: the LLM agent owns loop control and termination, and
is bad at both. The Ralph-loop model inverts control — the RUNNER drives a loop
that hands each agent one bounded task at a time with a machine-checkable exit
criterion, re-invoking until the criterion is met or a hard bound trips.

---

## RL-001: Runner-owned task loop (control inversion)

The runner MUST own the per-task execution loop. Agents are invoked to perform a
single bounded task and are not responsible for waiting on or polling the bus.

Acceptance criteria:
1. For each task the runner builds a prompt, invokes the agent once, then checks
   a structural exit criterion; it re-invokes until the criterion is met or a
   bound trips.
2. The runner, not the agent, decides when a task is complete.
3. No agent is required to call `agent-bus wait`/`log`/`tail` to make progress.

## RL-002: Task archetypes

Each agent's participation in a stage MUST be one of three typed archetypes:
`producer`, `reviewer`, or `responder`. A stage has EXACTLY ONE producer
(RL-016); reviewers and responders are supporting tasks.

Acceptance criteria:
1. `producer` — creates or updates an artifact and drives it to approval by a
   declared set of approver agents.
2. `reviewer` — examines a producer's current draft and emits exactly one
   verdict per draft revision: `APPROVE` or `COMMENT` (changes requested).
3. `responder` — stays available for the stage and answers directed questions;
   has no independent completion.
4. An unknown archetype is a `WorkflowError` at load time.

## RL-003: Producer task lifecycle

Acceptance criteria:
1. The producer is invoked to draft/update its declared artifact (a document or
   code changes in the workspace).
2. The runner evaluates the producer's definition-of-done check set (RL-017);
   all checks must pass before review is requested.
3. The runner emits a directed review request (e.g. `DRAFT_READY`) to each
   approver, carrying the draft's seq for correlation.
4. The runner waits until every approver has emitted a verdict
   `in_reply_to` the current draft seq.
5. If all verdicts are `APPROVE`, the task is complete (approved).
6. If any verdict is `COMMENT`, or any DoD check fails, the runner re-invokes the
   producer with the aggregated comments and/or failed-check output; on a new
   draft the cycle repeats (new draft seq).
7. The producer is approved against the LATEST draft only; an `APPROVE` of a
   superseded draft does not count.

## RL-004: Reviewer task lifecycle

Acceptance criteria:
1. The reviewer is invoked with the producer's current draft and the draft seq
   it must reply to.
2. The exit criterion is exactly one `APPROVE` or `COMMENT` event from this
   reviewer `in_reply_to` the current draft seq.
3. If the reviewer exits without emitting a verdict, the runner re-invokes it
   with an explicit imperative ("you are not done until you emit APPROVE or
   COMMENT in reply to message N") and concrete emit examples.
4. A verdict against a prior draft does not satisfy a later draft.

## RL-005: Responder task lifecycle

Acceptance criteria:
1. For each inbound question directed to the responder, the runner invokes it
   with that question and the question's seq.
2. The exit criterion is an `ANSWER` event from the responder `in_reply_to` the
   question seq.
3. Questions are handled serially per responder for v1.
4. A responder has no independent completion; it remains available until the
   stage ends.

## RL-006: Structural exit criteria via correlation

Exit criteria MUST be checked structurally against the bus using native
correlation, not by trusting agent self-report.

Acceptance criteria:
1. Each check is a single filtered bus query keyed on
   `source` + `type` + `in_reply_to=<draft|question seq>`.
2. The runner never parses free-form agent stdout to decide completion.
3. A missing expected emission triggers a re-prompt (RL-007), not a stall.

## RL-007: Re-prompt with imperative and examples

When an invocation ends without satisfying its exit criterion, the runner MUST
re-invoke with an explicit, imperative instruction.

Acceptance criteria:
1. The re-prompt names the exact required emission (type + `in_reply_to` seq).
2. The re-prompt includes a concrete emit example for each acceptable verdict.
3. The re-prompt re-includes the active task context (instruction, draft).
4. Persistent agent memory MUST NOT let an agent self-conclude "already done";
   the runner re-prompts until the structural check passes.

## RL-008: Idempotent re-prompts / storm prevention

The runner MUST prevent duplicate-emission storms regardless of agent behaviour.

Acceptance criteria:
1. Re-emitted runner instructions carry an `idempotency_key` so a duplicate is
   suppressed server-side.
2. The runner checks the bus for an existing satisfying emission BEFORE
   re-prompting an agent.
3. No single `(type, source, in_reply_to)` verdict is counted more than once.

## RL-009: Stage completion from task states

Acceptance criteria:
1. A stage is complete when its single `producer` task is approved (RL-016).
2. `reviewer` and `responder` tasks do not gate stage completion directly
   (reviewers gate their producer; responders never gate).
3. On completion the runner emits `STAGE_COMPLETE` (source `runner`) and commits
   the stage deliverable (RL-018).

## RL-010: Agents emit-only

Acceptance criteria:
1. The bootstrap and per-archetype prompts instruct agents to emit required
   events and stop, never to poll or block on the bus.
2. The agent harness no longer contains an event-driven re-launch wait loop.
3. An agent that writes/launches a standalone bus-polling daemon is a defect
   (asserted against in tests).

## RL-011: Bound exhaustion -> visible failure

Acceptance criteria:
1. Each task has a re-prompt cap; each producer has a review-round cap.
2. On exhaustion the runner emits `STAGE_FAILED` with the unmet criterion and
   fails the stage (and run) visibly — it does not wait out a long timeout.
3. Caps are configurable under `defaults` with documented values.

## RL-012: Workflow schema — per-agent typed tasks

Acceptance criteria:
1. A stage declares a `tasks` list; each entry binds one `agent` to one
   archetype with its wiring (`artifact`/`min_bytes`/`approvals` for producer;
   `reviews` for reviewer; `answers` for responder) and an `instructions` file.
2. The schema validates archetype-specific required fields.
3. `approvals`/`reviews` referencing an agent not in the stage is a
   `WorkflowError`.
4. The legacy `agents`+`instructions`+`completion` stage form is removed (full
   redesign) OR rejected by the v2 schema.

## RL-013: Persistent session with forced re-invocation

Acceptance criteria:
1. Each agent keeps one persistent Copilot session (`--session-id`) across
   re-invocations for memory continuity.
2. Memory continuity MUST NOT be relied on for correctness; correctness comes
   from the runner's structural checks and imperative re-prompts.

## RL-014: Resume at task granularity

Acceptance criteria:
1. Per-task and per-stage status is persisted (status.json).
2. On `--resume`, approved producer tasks and completed stages are skipped.
3. A re-run reconstructs task state from the bus log + status files.

## RL-015: Human as reviewer/approver in interactive mode

Acceptance criteria:
1. In interactive mode a human identity MAY be a producer's approver.
2. The runner routes the review request to the human via the interactive TUI
   and treats the human's APPROVE/COMMENT like any other verdict.
3. Non-interactive runs close producer tasks on peer-agent approval alone.

## RL-016: One producer per stage

Acceptance criteria:
1. A stage MUST declare exactly one `producer` task.
2. Zero or many `reviewer`/`responder` tasks MAY accompany it.
3. A stage with zero or more than one producer is a `WorkflowError` at load.
4. Parallel multi-producer work is achieved by splitting into multiple stages
   (parallel stage execution is out of scope for v1).

## RL-017: Composable definition of done (DoD)

A producer's definition of done MUST be an AND-set of declarative, deterministic
checks. The task is done only when every check passes AND all approvals are in.

Acceptance criteria:
1. Supported check kinds for v1: `file` (path exists, >= min_bytes), `command`
   (shell exits 0), `diff` (git diff non-empty and/or path-scoped), `contains`
   (file matches a regex), `json_schema` (file validates), plus the implicit
   `approvals` gate.
2. Each check is deterministic and machine-checkable; no semantic/LLM judgment in
   v1 (`judge` deferred to v2).
3. A failing check produces feedback (captured output, truncated) that the runner
   includes in the producer's re-prompt (RL-007).
4. The DoD is evaluated before review is requested and again on each re-draft.
5. `command` checks run only from trusted workflow YAML, in the workspace dir,
   with a per-check timeout and truncated captured output.

## RL-018: Code production via workspace + git

A code-producing task MUST edit files in a git workspace; the deliverable is the
captured diff, pinned by a per-stage commit.

Acceptance criteria:
1. The run operates on a dedicated git WORKTREE on a run branch
   `agentic/{workflow}/{run_id}`; the user's checkout and current branch are
   never modified.
2. The workspace path is exposed to agents as `AGENTIC_WORKSPACE`.
3. A code producer's DoD includes a `command` verification check (e.g. tests) and
   a non-empty `diff` check.
4. On stage approval the runner makes EXACTLY ONE commit
   (`{workflow}/{run_id}: stage {id} by {agent}`) and records the SHA in the
   stage `status.json`.
5. The next stage measures its diff against the previous stage's commit.
6. The run branch is NEVER pushed; it is left local for the human to inspect/merge.

## RL-019: Per-stage path ownership enforcement

Acceptance criteria:
1. A producer task MAY declare allowed paths; a `diff` check fails if any change
   falls outside them (measured since the previous stage commit).
2. On violation the runner re-prompts the producer to revert the out-of-scope
   change, naming the offending paths.
3. A repeated violation after re-prompt is a hard `STAGE_FAILED` (RL-011).
4. The runner does NOT auto-revert files (no destructive magic).

---

## Out of scope (v1)

1. Semantic (LLM-judge) validation of answers/verdicts — structural only.
2. A separate supervisor agent (escalation-only) — deferred to v2.
3. Parallel in-flight questions per responder — serial for v1.
4. Real A2A protocol / SDK migration — AgentBus remains the substrate.
