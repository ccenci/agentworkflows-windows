# Bug 004: Detached auto-reply daemons cause a non-converging CLARIFICATION_REQUEST storm

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-07 |
| Status | Fixed (2026-06-06) in `runner/prompts/agent-bootstrap.md` — pending confirmation in a fresh run; runner-side guard is a possible follow-up |
| Severity | High (a stage emits thousands of duplicate events and burns its time budget) |
| Component | Agent behaviour (`tester`, `product-owner`) — driven by loop guidance in [runner/prompts/agent-bootstrap.md](../../runner/prompts/agent-bootstrap.md) |
| Discovered in | `runs/006-tui-improvements` (scope `code-update.f4787e23ecc8`, requirements stage) |
| Reported as | regression found while diagnosing run 006 |

## 1. Summary

In the requirements stage the `tester` and `product-owner` each wrote a
**detached Python daemon** that polled the bus and auto-replied to every event
with no judgment, deduplication, or convergence test. The tester re-emitted the
**same** `CLARIFICATION_REQUEST` on every loop iteration; the product-owner
re-answered every request; neither ever decided "this is resolved". The result
was a runaway storm: hundreds of duplicate `CLARIFICATION_REQUEST` /
`CLARIFICATION_RESPONSE` events and a requirements stage that took ~6307s to
close.

This is a regression introduced by the first cursor fix
([Bug 003](003-bus-cursor-mismanagement.md)): crisp loop pseudocode in the
bootstrap was read as a license to build an autonomous reply daemon.

## 2. Impact

`runs/006-tui-improvements` requirements stage took **6307s** (vs 639s for the
design stage). The scope log
([bus/storage/code-update.f4787e23ecc8.jsonl](../../runs/006-tui-improvements/bus/storage/code-update.f4787e23ecc8.jsonl))
holds **1449 events**, dominated by the storm:

| event type | count |
| --- | --- |
| `CLARIFICATION_REQUEST` | 761 |
| `CLARIFICATION_RESPONSE` | 556 |
| everything else | 132 |

By source, `tester` produced 834 events and `product-owner` 571 — together 97%
of the run. The storm did not, by itself, fail the run (requirements eventually
closed), but it wasted nearly two hours and buried the real signal; the run later
aborted in the implementation stage for an unrelated reason
([Bug 002](002-code-reviewer-delegates-to-runaway-subagent.md)).

## 3. Evidence

### 3.1 Detached daemon scripts

Both agents wrote and ran standalone polling scripts (found in their session
`files/` directories and referenced throughout their `copilot.log`s):

- `tester` → `tester_bus_loop.py`
- `product-owner` → `product_owner_agent.py`

These run outside the turn model, re-handling every event on each poll.

### 3.2 The same request, 749 times

Of the tester's 758 `CLARIFICATION_REQUEST` events, **749 were byte-identical**:

| count | body (truncated) |
| --- | --- |
| 749 | `Specify keyboard interaction expectations for the TUI, inclu…` |
| 6 | `No test updates were provided, leaving regression coverage f…` |
| 1 | `Documentation coverage is incomplete for the approved TUI ch…` |
| 1 | `The remaining blocker is still documentation, not tests.` |
| 1 | `This response still does not address the documentation block…` |

Re-emitting the identical request 749 times is the signature of a loop that never
evaluates "has this been answered?" — the product-owner's daemon, symmetrically,
re-answered each one, and (catching up from seq 0 on each relaunch) re-processed
the entire backlog every time.

## 4. Root cause

The first cursor fix ([Bug 003](003-bus-cursor-mismanagement.md)) added tidy
"wait → handle → repeat" loop pseudocode to the bootstrap. Agents implemented
that literally as a **detached auto-reply daemon**:

- one reply per inbound event, with no judgment about whether a reply is still
  warranted;
- no deduplication — the same `CLARIFICATION_REQUEST` is re-sent whenever the
  artifact still lacks a keyword the daemon greps for;
- no convergence — reviews never terminate in `REVIEW_DONE`;
- cursor reset to 0 on relaunch, re-handling all prior events.

The bootstrap described the loop mechanically without telling agents to apply
judgment, deduplicate, or converge — and explicitly warned against neither
detached daemons nor re-emitting unchanged events.

## 5. Fix

Implemented (2026-06-06) in
[runner/prompts/agent-bootstrap.md](../../runner/prompts/agent-bootstrap.md) by
adding a **"Handle each event with judgment — do not spin"** section:

- handle **one event per turn** with judgment; do **not** spawn a detached
  auto-reply daemon;
- never re-emit a near-identical event when nothing has changed — that means you
  are looping;
- reviews must **converge** (end in `REVIEW_DONE`);
- if the same event type repeats with no progress, stop and reassess.

Paired with the cursor-init correction in
[Bug 003](003-bus-cursor-mismanagement.md) (catch up from the last *handled* seq,
not from 0), which stops the re-process-everything-on-relaunch amplifier.
`pytest` still passes (132 tests).

### Possible follow-up (not implemented)

A runner-side guard that detects a tight emit loop (same `type`+`source` repeated
N times in a short window) and aborts/flags it would make the system robust
regardless of agent behaviour. Deliberately left out for now to avoid
over-engineering the engine; revisit if the prompt-level guard proves
insufficient in a fresh run.

## 6. Verification plan

1. **No storm:** in a fresh run, assert no single `(type, source, body)` triple
   appears more than a small threshold of times in a stage.
2. **No daemon:** assert no agent writes/launches a standalone bus-polling script
   (scan `copilot.log` / session `files/` for `*_bus_loop.py` / `*_agent.py`).
3. **Convergence:** assert each review stage terminates in `REVIEW_DONE` rather
   than an open-ended request/response exchange.
4. **Relaunch idempotence:** after a relaunch, assert the agent does not
   re-process already-handled events.

## 7. Related / out of scope

- [Bug 003](003-bus-cursor-mismanagement.md) — the cursor fix that introduced
  this regression, and which carries the companion cursor-init correction.
- [Bug 002](002-code-reviewer-delegates-to-runaway-subagent.md) — same run, and
  the same family of failure (an agent spawning an autonomous, unbounded helper —
  a sub-agent there, a daemon here — instead of doing bounded work in its own
  turn).
