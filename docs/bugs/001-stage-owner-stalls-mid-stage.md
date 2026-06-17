# Bug 001: Stage agents stall at turn boundaries and only resume when a human pokes them

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-06 |
| Status | Open — fix proposed, not yet implemented |
| Severity | High (an idle stage agent can stall a whole stage until it times out) |
| Component | Agent harness — `scripts/llm-agent.sh` (safety-net resume loop) |
| Discovered in | `runs/004-better-interactive-mode` (resume attempt, scope `code-update.c821351f8a35`) |
| Reported as | "The implementer keeps stopping." |

## 1. Summary

An agent's `copilot` process exits at a model-turn boundary. The harness
safety-net loop is **purely event-driven**: after the process exits it advances
the bus cursor to "now" and blocks on `agent-bus wait` for the *next inbound
message addressed to the agent or a broadcast*. It re-launches the agent only
when such a message arrives.

That model works for an agent whose work is always triggered by an inbound
message, but it deadlocks an agent that is expected to make progress **without**
a fresh trigger:

- A **stage owner** mid-stage (e.g. `implementer` while writing code) has just
  read its `STAGE_INSTRUCTION` and needs to keep working — but nothing new is
  addressed to it, because peers are blocked waiting for its `DRAFT_READY`.
- A **reviewer** that has already seen the work and is between events likewise
  receives nothing further.

So the agent stays dead until a human happens to message it. It then handles
only that one event and exits again. The visible effect is an agent that "keeps
stopping" and only inches forward when a human nudges it.

## 2. Impact observed in run 004

Run 004 was driven to completion across **three** attempts that share one run
directory (via `--resume`). Each scope below is one attempt:

| Attempt | Scope | Outcome | Relevant detail |
| --- | --- | --- | --- |
| 1 | `095dd3edd0c0` | `WORKFLOW_ABORT` — `design-and-testplan` timeout after 7200s | Unrelated interactive-approval issue (see §6). The implementer never reached its stage. |
| 2 | `c821351f8a35` | `WORKFLOW_ABORT` — `implementation` timeout after 7200s | **This bug.** Two agents stalled in the implementation stage. |
| 3 | `79e89ef151a5` | `WORKFLOW_COMPLETE` | All reviewers responded; `implementer` emitted `STAGE_COMPLETE` (129 tests pass). The run finally succeeded. |

The implementation work itself *did* eventually land — attempt 3 wrote
`stages/implementation/outputs/implementation-summary.md`, set
`stages/implementation/status.json` to `ok: true`, and produced the
`runner/interactive.py` / `tests/test_interactive.py` / `pyproject.toml` changes
now present in the working tree. The bug is not "work is lost" — it is that a
stage agent **silently stalls until a human intervenes**, and when no human is
watching the stage simply times out. Attempt 2 burned its full 7200s budget and
aborted purely because of these stalls.

## 3. Evidence — attempt 2 (`c821351f8a35`), implementation stage

Events from the scope log; turn boundaries from
[agents/implementer/copilot.log](../../runs/004-better-interactive-mode/agents/implementer/copilot.log).

### 3.1 The `implementer` (stage owner) stalled until nudged

| Turn | Re-launch trigger | What it did | Why it stopped |
| --- | --- | --- | --- |
| 1 | startup | emitted `JOINING`, blocked on the bus | normal wait |
| 2 | `STAGE_INSTRUCTION` (seq 24) | emitted `PROGRESS`, **read** design/test plan/`interactive.py`/tests/`pyproject.toml` | ended the turn after reading — never started writing (`Changes +0 -0`) |
| 3 | human `QUESTION` (seq 28) | answered, then **launched a background `coder` sub-agent** to do the coding | turn ended → the background sub-agent was **cleared**, its work discarded |
| 4 | human `NUDGE` (seq 31) | "coder agent was cleared. I'll implement directly", then `PROGRESS` 1/2/3-of-3 (seq 33–35) and finally `DRAFT_READY` (seq 36) | it only got moving — and stayed moving — after the human's second poke |

The **only** events ever addressed to `implementer` during its stage were the
two human messages (seq 28 `QUESTION`, seq 31 `NUDGE`). There was no
agent-generated inbound traffic, because reviewers were blocked waiting for the
`DRAFT_READY` the owner had not yet produced. Without those human pokes the owner
would have stayed dead.

### 3.2 The `code-reviewer` stalled for the entire stage → the stage timed out

Even after the implementer reached `DRAFT_READY` (seq 36) and the **tester**
reviewed and emitted `REVIEW_DONE` (seq 44), the stage still aborted:

- `code-reviewer` received its `STAGE_INSTRUCTION` (seq 25) and then **emitted
  nothing for the rest of the stage** — no `PROGRESS`, no
  `CLARIFICATION_REQUEST`, no `REVIEW_DONE`.
- Per the owner protocol the `implementer` may emit `STAGE_COMPLETE` only after
  **both** reviewers have emitted `REVIEW_DONE`. With `code-reviewer` silent,
  `STAGE_COMPLETE` never came.
- The stage hit its 7200s deadline → seq 45 `WORKFLOW_ABORT — stage
  implementation failed: timeout after 7200s`.

The `code-reviewer` log shows the same exit-at-turn-boundary pattern, made worse
by cross-attempt session memory: it concludes *"I've already completed my
review… keep waiting"*, backgrounds an `agent-bus wait … &`, and the process
exits — so it never re-emits the `REVIEW_DONE` the stage is waiting on.

```mermaid
sequenceDiagram
    participant R as runner
    participant I as implementer (owner)
    participant CR as code-reviewer
    R->>I: STAGE_INSTRUCTION (seq 24)
    R->>CR: STAGE_INSTRUCTION (seq 25)
    I-->>I: read inputs, TURN ENDS, process exits
    Note over I: harness blocks on wait for NEXT inbound (none comes)
    CR-->>CR: read instruction, TURN ENDS, process exits
    Note over CR: harness blocks on wait; believes review already done
    Note over R,CR: no inbound messages, both idle, stage deadline expires
    R-->>R: WORKFLOW_ABORT (implementation timeout 7200s)
```

## 4. Root cause

The resume model in [scripts/llm-agent.sh](../../scripts/llm-agent.sh) launches
the agent once (turn 1) and, on every later process exit, runs a safety-net
loop:

```bash
# Safety-net loop: Copilot has exited. Advance the cursor to "now" and block for
# the next message for this agent or a broadcast, then resume the same session.
LAST_SEQ=$(current_max_seq)
while true; do
  if ! RAW=$(agent-bus wait "$AGENTIC_SCOPE" \
        --dest "$AGENTIC_AGENT_NAME" \
        --after "$LAST_SEQ" \
        --socket "$AGENTIC_BUS_SOCKET"); then
    ...
  fi
  ...
  run_copilot "$PROMPT_FILE" || true
  LAST_SEQ=$(current_max_seq)   # advance past everything; wait for the NEXT msg
done
```

Re-launch is keyed entirely on *"the next message for you arrives"*. For an agent
that must advance without a fresh trigger — a stage owner mid-stage, or a
reviewer that still owes a `REVIEW_DONE` — that message never arrives on its own,
so the agent is never re-launched and the stage stalls until a human intervenes
or the deadline expires.

The bootstrap advertises this re-launch as a guarantee (*"a supervisor
re-launches you … when the next message for you arrives"*), but that guarantee
silently does not hold precisely for the agents whose turn it is to act.

### Contributing factors (aggravating, not root cause)

- **Owner stops after context-gathering** (turn 2): treats "read everything" as a
  terminal phase instead of continuing into writing.
- **Background sub-agent delegation** (turn 3): offloading the real file edits to
  a background `coder` sub-agent guarantees the work is discarded at turn end.
- **Cross-attempt session memory** makes a re-launched reviewer believe it has
  already finished, so it declines to re-emit the `REVIEW_DONE` the stage needs.

## 5. Proposed fix

Make the harness watchdog **ownership/progress-aware** instead of purely
event-driven, and reinforce the behavior in the agent contract.

### 5.1 Harness: auto-continue an unfinished obligation (`scripts/llm-agent.sh`)

When `copilot` exits, **before** blocking on a new inbound event, check whether
the agent still owes a stage event for the current stage:

- It received a `STAGE_INSTRUCTION` addressed to it for the active stage, **and**
- it has not yet emitted the terminal event that stage expects from it
  (owner: `DRAFT_READY` then ultimately `STAGE_COMPLETE`/`STAGE_FAILED`;
  reviewer: `REVIEW_DONE`).

If so, **immediately re-launch the same session** with a *"you still owe X —
continue and finish it now"* prompt that re-includes the active
`STAGE_INSTRUCTION` (and, for a reviewer, the `DRAFT_READY` it must respond to),
rather than blocking for a message that will not come. Otherwise fall back to the
existing event-driven wait.

Bound it so a genuinely stuck agent fails visibly instead of spinning:

- Track a consecutive auto-continue counter; reset it whenever the agent emits a
  new event (a later seq whose `source` is this agent).
- After `MAX_CONTINUE` consecutive auto-continues with **no** newly emitted
  event, stop auto-continuing, emit `STAGE_FAILED` (per policy), and fall back to
  the event-driven wait so the run fails fast instead of waiting out 7200s.

Sketch:

```bash
run_copilot "$PROMPT_FILE" || true

if owes_stage_event "$AGENTIC_AGENT_NAME"; then
  if (( CONTINUE_STREAK < MAX_CONTINUE )); then
    CONTINUE_STREAK=$((CONTINUE_STREAK + 1))
    PROMPT_FILE=$(render_continue_prompt)   # re-include active instruction / DRAFT_READY
    continue
  fi
  emit STAGE_FAILED --body "${AGENTIC_AGENT_NAME} stalled without finishing its stage obligation" ...
fi
CONTINUE_STREAK=0
LAST_SEQ=$(current_max_seq)   # genuinely reactive again
```

`owes_stage_event` is derivable from the existing bus log: find the latest
`STAGE_INSTRUCTION --dest <agent>` and check there is no later terminal event
from `<agent>` for that `stage_id`.

### 5.2 Resume-prompt framing

The current resumed-turn prompt says *"handle [this event] … then go back to
blocking on the bus."* For an agent that still owes a stage event this reinforces
the wrong behavior. The continue-prompt variant must instead say: *"you have an
unfinished obligation for stage `<id>` — complete it now in one continuous pass
and emit `<DRAFT_READY|REVIEW_DONE|…>`; do not stop to block on the bus until it
is emitted."*

### 5.3 Agent contract guidance (bootstrap / agent-guide)

- A stage **owner** must complete its stage as one continuous tool-call sequence
  ending in its stage event (`DRAFT_READY` → … → `STAGE_COMPLETE`). Reading
  inputs is not a stopping point.
- An agent must **never** delegate the actual file edits of its stage to a
  background sub-agent; background sub-agents are cleared at parent turn end.
- A **reviewer** that is re-launched for a stage it has work outstanding in must
  re-evaluate the current `DRAFT_READY` and (re-)emit `REVIEW_DONE`/
  `CLARIFICATION_REQUEST`, rather than assuming a prior attempt's review still
  counts.

## 6. Verification plan

1. **Unit (harness logic):** test `owes_stage_event` against a synthetic bus log
   — true after `STAGE_INSTRUCTION` with no terminal event from the agent; false
   once the expected `DRAFT_READY`/`REVIEW_DONE`/`STAGE_COMPLETE` is present.
2. **Integration — owner:** drive a stage where the owner exits right after
   `STAGE_INSTRUCTION` with no inbound traffic; assert the harness auto-continues
   (re-launch without a new message) and the stage reaches `DRAFT_READY`.
3. **Integration — reviewer:** reviewer exits after reading `STAGE_INSTRUCTION`;
   on `DRAFT_READY` it must end up emitting `REVIEW_DONE` without a human poke.
4. **Anti-spin:** an agent that emits nothing for `MAX_CONTINUE` attempts must
   fail visibly (`STAGE_FAILED`) instead of looping forever.
5. **Regression:** purely reactive agents (no outstanding obligation) still block
   on the event-driven `wait` and are unaffected.

## 7. Related / out of scope

- **Cursor/`--after` tracking (separate fix, in progress).** Uncommitted changes
  to [runner/prompts/agent-bootstrap.md](../../runner/prompts/agent-bootstrap.md)
  address a *different* failure mode — agents omitting `--after <last_seq>` and
  re-reading the seq-1 event forever (the run-005 `AGENT_READY`-startup work).
  That does not fix this stall, and `scripts/llm-agent.sh` is unchanged by it.
- **Interactive approval UX.** Attempt 1 (`095dd3edd0c0`) aborted with
  `design-and-testplan failed: timeout after 7200s` for an unrelated reason: a
  single human `APPROVE` reached only `tester`, leaving `architect` blocked on
  its own approval. That interactive review-gate issue is tracked separately.
