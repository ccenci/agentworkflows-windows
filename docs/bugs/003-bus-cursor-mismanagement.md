# Bug 003: Agents mismanage the bus cursor — missing `--after` replays early events; cursor-init too high skips the STAGE_INSTRUCTION

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-07 |
| Status | Fixed (2026-06-06) in `runner/prompts/agent-bootstrap.md` — pending confirmation in a fresh run |
| Severity | High (an agent can burn its whole turn replaying old events, or silently skip its own instruction) |
| Component | Agent bootstrap prompt — [runner/prompts/agent-bootstrap.md](../../runner/prompts/agent-bootstrap.md) (bus cursor guidance) |
| Discovered in | `runs/005-agent-ready-startup` (missing `--after` replay); regression in `runs/006-tui-improvements` (cursor-init too high) |
| Reported as | "agents stuck on agent-bus / replaying the same event" |

## 1. Summary

`agent-bus wait <scope> --dest <agent>` takes an optional `--after <seq>` cursor.
With **no** `--after`, the default cursor is 0, so the call returns the
*earliest* matching event every time — and `WORKFLOW_START` (seq 1, a broadcast)
matches every agent forever. An agent that does not pass and advance `--after`
therefore re-reads the same early event on every `wait`, never reaching its
`STAGE_INSTRUCTION`.

The original bootstrap template showed the `wait` example **without** `--after`
and never mentioned cursor tracking — it deferred those rules to the
`agent-bus` skill, which agents that did not load the skill never saw. The fix
(bake cursor guidance into the always-in-context bootstrap) then introduced the
**opposite** failure: agents that initialised the cursor to their *own*
`AGENT_READY` seq skipped instructions that had arrived *earlier*. Both are the
same class of bug — getting the starting cursor wrong — with opposite symptoms.

## 2. Impact

- **Cursor too low / missing (`--after` absent):** the agent spends its entire
  turn re-blocking on `WORKFLOW_START`, wasting thousands of `wait` calls and
  large token budgets, and can time the stage out before it ever sees its
  instruction.
- **Cursor too high (init = own `AGENT_READY` seq):** the agent **permanently
  skips** the `STAGE_INSTRUCTION` that arrived before it emitted `AGENT_READY`,
  so it never starts its task and a human must intervene.

The asymmetry matters: a too-low cursor self-corrects (the agent re-sees an event
and skips it by judgment); a too-high cursor **loses messages forever**.

## 3. Evidence

### 3.1 Missing `--after` → replay storm (run 005, scope `b843050582dd`)

In its first turn the `code-reviewer` issued **2972 `agent-bus wait` calls with
no `--after`** (out of ~2995 waits in the whole
[agents/code-reviewer/copilot.log](../../runs/005-agent-ready-startup/agents/code-reviewer/copilot.log)),
with ~33 narrations about seeing "the same"/"again" event. Its
`STAGE_INSTRUCTION` was seq 41; the scope aborted at seq 56
(`WORKFLOW_ABORT`). A later turn that *did* use `--after` (cursor values 9–24,
54) behaved normally — the contrast is the diagnosis.

### 3.2 Cursor init too high → skipped instruction (run 006, scope `f4787e23ecc8`)

The runner sends each stage agent its `STAGE_INSTRUCTION` *before* the agents
finish announcing themselves:

| seq | event | source → dest |
| --- | --- | --- |
| 10 | `STAGE_INSTRUCTION` | runner → product-owner |
| 11 | `STAGE_INSTRUCTION` | runner → architect |
| 12 | `STAGE_INSTRUCTION` | runner → tester |
| 16 | `AGENT_READY` | architect |
| 17 | `AGENT_READY` | tester |
| 18 | `AGENT_READY` | product-owner |
| 19 | `MESSAGE` "UPDATE TO INSTRUCTIONS: **You are missing messages** that came in before you…" | human |

An agent that set `last_seq` to its own `AGENT_READY` seq (e.g. tester=17,
product-owner=18) would wait `--after 17/18` and never see its instruction at
seq 10–12. A human had to post seq 19 telling them they were missing messages;
the tester and product-owner then re-announced (seq 20–21) and finally started
(seq 22).

## 4. Root cause

The bootstrap prompt is the agent's always-in-context contract. Originally it:

- showed `agent-bus wait` **without** `--after`, and
- said nothing about maintaining a cursor (deferring to a skill many agents never
  loaded),

so agents looped on seq 1. The first fix added cursor guidance but instructed
agents to *"initialise `last_seq` to the seq returned by your own `AGENT_READY`
emit."* Because the runner addresses instructions before agents announce
themselves, that initial cursor is **too high** and skips the instruction.

## 5. Fix

Implemented (2026-06-06) as three edits to
[runner/prompts/agent-bootstrap.md](../../runner/prompts/agent-bootstrap.md):

1. **"Cursor tracking is mandatory"** — the `wait` example now passes
   `--after <last_seq>`; initialise `last_seq` to the highest seq actually
   **handled** (0 on a fresh start, the remembered value on relaunch — **never**
   your own `AGENT_READY` seq); **catch up** with `agent-bus log --after
   <last_seq>` before the first block; and the too-low (safe, self-correcting)
   vs too-high (loses messages) asymmetry is spelled out.
2. **Startup step** — replaced "note the seq from your `AGENT_READY` emit as
   `last_seq`" with "initialise to highest-handled and catch up first".
3. (Companion guard for the related regression is documented separately in
   [Bug 004](004-clarification-storm-detached-daemons.md).)

`pytest` still passes (132 tests); the bootstrap-rendering assertions were
updated to tolerate the new cursor section.

## 6. Verification plan

1. **No-replay:** in a fresh run, assert every agent's `agent-bus wait` after the
   first carries `--after`, and that no agent issues more than a small number of
   waits before reaching its `STAGE_INSTRUCTION`.
2. **No-skip:** with instructions delivered before `AGENT_READY` (as in run 006
   seq 10–12 vs 16–18), assert each agent still processes its instruction — i.e.
   it catches up from the last handled seq rather than from its own ready seq.
3. **Regression:** confirm the human "you are missing messages" nudge is no
   longer needed for agents to start.

## 7. Related / out of scope

- [Bug 004](004-clarification-storm-detached-daemons.md) — the *other* regression
  introduced by the same first cursor fix: agents writing detached auto-reply
  daemons that never converge. Documented separately because its root cause
  (convergence/judgment) is distinct from cursor tracking.
- A runner-side guard that detects and aborts tight `wait`/emit loops (same
  type+source repeated N times in a short window) is a possible follow-up; it
  would catch both this bug and Bug 004 defensively, independent of agent
  behaviour. Not implemented.
