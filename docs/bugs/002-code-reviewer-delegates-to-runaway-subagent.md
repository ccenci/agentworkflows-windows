# Bug 002: Code-reviewer delegates its review to a runaway sub-agent and never emits REVIEW_DONE

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-07 |
| Status | Open — fix proposed, not yet implemented |
| Severity | High (a silent reviewer stalls the whole stage until it times out) |
| Component | Agent behaviour — `code-reviewer` role (model `qwen-3-coder-next-onprem`); compounded by the missing harness/runner watchdog (see Bug 001) |
| Discovered in | `runs/006-tui-improvements` (scope `code-update.f4787e23ecc8`, implementation stage) |
| Reported as | "The code-reviewer seems DoA." |

## 1. Summary

In the implementation stage the `code-reviewer` received its `STAGE_INSTRUCTION`
and the implementer's `DRAFT_READY`, read the implementation summary, design and
test plan — and then **never emitted `REVIEW_DONE`**. The implementer may only
emit `STAGE_COMPLETE` after **both** the `code-reviewer` and the `tester` have
emitted `REVIEW_DONE` (see
[runs/006-tui-improvements/workflow.yaml](../../runs/006-tui-improvements/workflow.yaml),
lines 74–75). With the reviewer silent, the tester's `REVIEW_DONE` was not
enough, so the stage idled until its 7200s deadline and the run aborted.

The reviewer was not idle in the Bug 001 sense (it did not exit and wait for a
trigger). It was **actively stuck**: its model (`qwen-3-coder-next-onprem`) could
not reliably call its file-reading tools, so it tried to delegate the review to a
**sub-agent launched via the task tool**, and that sub-agent ran away — 3h 55m,
260.2M tokens uploaded, **zero changes** — until it was cancelled, never
returning a result the parent could turn into a `REVIEW_DONE`.

## 2. Impact

| Stage | Outcome |
| --- | --- |
| requirements | `ok` (after a separate clarification storm — see Bug 004) |
| design-and-testplan | `ok` |
| implementation | **`timeout after 7200s` → `WORKFLOW_ABORT`** |

[runs/006-tui-improvements/summary.json](../../runs/006-tui-improvements/summary.json)
records `ok: false`, `reason: "stage implementation failed: timeout after 7200s"`.
The implementer's code and the tester's review were both ready; the entire run
was lost solely because one required reviewer never reported.

## 3. Evidence — scope `f4787e23ecc8`, implementation stage

Bus timeline (events; turn boundaries from
[agents/code-reviewer/copilot.log](../../runs/006-tui-improvements/agents/code-reviewer/copilot.log)):

| seq | event | source → dest |
| --- | --- | --- |
| 1376 | `STAGE_START` (implementation) | runner |
| 1377 | `STAGE_INSTRUCTION` | runner → implementer |
| 1378 | `STAGE_INSTRUCTION` | runner → **code-reviewer** |
| 1379 | `STAGE_INSTRUCTION` | runner → tester |
| 1381 | `DRAFT_READY` ("All 168 tests pass") | implementer |
| 1446 | `REVIEW_DONE` | tester (`gpt-5.4`) ✓ |
| — | *(no `REVIEW_DONE` ever)* | **code-reviewer ✗** |
| 1449 | `WORKFLOW_ABORT` — implementation timeout 7200s | runner |

Across the whole run the `code-reviewer` emitted **only two `AGENT_READY`
events** and nothing else.

### 3.1 The reviewer's tooling failed, so it delegated

Its cursor hygiene was good (67 of 68 `agent-bus wait` calls used `--after`; it
advanced seq-by-seq from 13 → 1378). After `DRAFT_READY` it read
`implementation-summary.md`, the design and the test plan. Then its file-view /
read tools began failing — roughly **30 consecutive dead attempts** narrated as
"Let me read the files directly", "Let me view the files directly", "Let me use
the view tool", with no file contents ever returned. To work around it, it
escalated:

> "Let me use the task tool to launch a code-review agent to read all these files
> and analyze them"

### 3.2 The sub-agent ran away

The launched sub-agent (also `qwen-3-coder-next-onprem`) recursed — *Review
implementation files → Review TUI implementation → Detailed TUI review* — gave
contradictory output (at one point claiming the run directory "doesn't exist"),
and never converged. The parent turn blocked on it the entire time. The cancelled
sub-agent footer tells the story:

```
✗ Code-review(qwen-3-coder-next-onprem) Review implementation files
  └ Operation aborted by user
Changes    +0 -0
Duration   3h 55m 41s
Tokens     ↑ 260.2m • ↓ 159.2k
```

3h 55m and 260.2M tokens uploaded for **+0 −0** changes — meanwhile the runner's
7200s (2h) stage deadline had already expired.

### 3.3 The resume reproduces it

A second scope (`code-update.602cf8f348d6`) relaunches the agent: it emits
`AGENT_READY`, waits correctly, sees `DRAFT_READY`, reads the summary — then tries
the `Code-review` task **again** and errors with `"name": Required`, loses its
shell sessions, and still never emits `REVIEW_DONE`.

### 3.4 Model correlation

Only the `qwen` reviewer failed; every other role completed its work:

| Agent | Model | Outcome |
| --- | --- | --- |
| product-owner | `gpt-5.4` | ok |
| architect | `claude-opus-4.8` | ok |
| tester | `gpt-5.4` | ok (emitted `REVIEW_DONE`) |
| implementer | `claude-sonnet-4.6` | ok (emitted `DRAFT_READY`) |
| **code-reviewer** | **`qwen-3-coder-next-onprem`** | **stalled — no `REVIEW_DONE`** |
| documenter | `qwen-3.6-27b-onprem` | never reached (stage aborted first) |

## 4. Root cause

Two compounding causes:

1. **Behavioural (primary): the reviewer delegated its stage work to an
   autonomous sub-agent.** A reviewer's job is to read the diff, reason about it,
   and emit `REVIEW_DONE`. Handing that to a task-tool sub-agent (a) makes the
   parent's `REVIEW_DONE` depend on the child returning cleanly, and (b) gives the
   child no obligation to the bus, so when it loops there is no convergence
   pressure and no stage event is ever emitted. This is the same
   "never delegate your stage work to a background/sub-agent" anti-pattern called
   out in [Bug 001](001-stage-owner-stalls-mid-stage.md) §5.3, here in its most
   destructive form.

2. **Model tool-calling (trigger): `qwen-3-coder-next-onprem` could not reliably
   call its file-read tools** in this run, which is what pushed the agent toward
   delegation in the first place, and then the sub-agent (same model) inherited
   the same instability and ran away.

3. **No watchdog to fail fast (amplifier):** nothing bounded the stall. The
   ownership/progress-aware watchdog proposed in
   [Bug 001](001-stage-owner-stalls-mid-stage.md) §5.1 (`owes_stage_event`) would
   have detected that the reviewer owed a `REVIEW_DONE` and failed the stage
   quickly, instead of letting a sub-agent burn 260M tokens against a 7200s clock.

## 5. Proposed fix

### 5.1 Reviewer contract (code-reviewer bootstrap)

Make the reviewer do the review **inline, in one continuous turn**:

- Read the changed files yourself with `read_file` and reason about them directly.
- **Never** spawn a task/sub-agent (or any background helper) to perform the
  review — sub-agents have no obligation to the bus and are cleared at turn end.
- Emit `REVIEW_DONE` (or `CLARIFICATION_REQUEST`) **before** yielding the turn.
- If a file-read tool fails, retry a bounded number of times, then fall back to
  `git diff` / shell `cat`; if still blocked, emit `CLARIFICATION_REQUEST`
  describing the tooling failure rather than going silent.

### 5.2 Model assignment

Until `qwen-3-coder-next-onprem`'s file-read and task tool-calling is reliable,
either do not assign it to a review role, or constrain its toolset so the task
tool is unavailable (removing the delegation escape hatch).

### 5.3 Runner/harness watchdog

Adopt the `owes_stage_event` watchdog from
[Bug 001](001-stage-owner-stalls-mid-stage.md) §5.1 so a reviewer that holds a
`STAGE_INSTRUCTION` without ever emitting its `REVIEW_DONE` causes a fast,
explicit `STAGE_FAILED` instead of a silent 7200s timeout.

## 6. Verification plan

1. **Reviewer inline:** run the implementation stage with the code-reviewer on a
   model with reliable tools; assert it reads the diff and emits `REVIEW_DONE`
   without launching any sub-agent.
2. **No-delegation guard:** assert the code-reviewer never invokes the task tool
   during a review (scan its `copilot.log` for `Code-review(` / task-launch
   markers).
3. **Tool-failure fallback:** inject a file-read failure; assert the reviewer
   falls back to `git diff`/`cat` and still emits a terminal event, never going
   silent.
4. **Watchdog:** with the Bug 001 watchdog in place, a reviewer that emits no
   `REVIEW_DONE` must produce `STAGE_FAILED` well before the 7200s deadline.

## 7. Related / out of scope

- [Bug 001](001-stage-owner-stalls-mid-stage.md) — the harness watchdog gap that
  let this stall run to the full timeout, and the shared "no background
  sub-agent delegation" anti-pattern.
- [Bug 004](004-clarification-storm-detached-daemons.md) — the *same run's*
  requirements stage separately suffered a non-converging clarification storm
  (~6307s) before this stage was even reached. Different mechanism, same family
  of "agents spawning autonomous, unbounded helpers".
