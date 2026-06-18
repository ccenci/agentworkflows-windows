# Ralph-loop execution model — design

## Status

| Field | Value |
| --- | --- |
| Date | 2026-06-17 |
| Status | Draft |
| Implements | Ralph-loop requirements (RL-001–RL-019) |
| Depends on | agent-bus >= 0.2.0 |

## 1. Summary

Invert loop control. Today each agent owns an `agent-bus wait` loop and decides
when to act/stop (root cause of Bug 001 stalls and Bug 004 storms). In the new
model the RUNNER owns a per-task Ralph loop: it builds a prompt, invokes the
agent once, checks a structural exit criterion against the bus, and re-invokes
with an imperative until the criterion is met or a hard bound trips. Agents only
emit; they never wait.

## 2. Key concepts

- Task: one (agent, stage) unit of work with an archetype and exit wiring.
- Archetype: producer | reviewer | responder (RL-002).
- Exit criterion: a single filtered bus query keyed on
  `source`+`type`+`in_reply_to` (RL-006), enabled by agent-bus 0.2.0.
- Ralph loop: invoke -> structural check -> re-prompt (bounded) -> fail visibly.

## 3. AgentBus 0.2.0 features used

- `Event.in_reply_to` (top-level) + `--in-reply-to` filter on `wait`/`log`/`tail`
  (repeatable, OR-combined; server validates the referenced seq exists).
- Server-side `--type/--source/--dest/--in-reply-to/--after` on `wait`/`log`/`tail`.
- `--idempotency-key` on emit (duplicate returns original; survives restart).
- `tail` streaming JSONL (replaces the orchestrator poll loop).

## 4. Module map (changes)

```
runner/
  workflow.py    + TaskSpec, Archetype enum; StageSpec.tasks replaces
                   instructions/completion
  schemas/workflow-v1.json   + tasks schema (archetype-specific required fields)
  bus.py         + emit(in_reply_to, idempotency_key); wait/log filters;
                   Event.in_reply_to; tail() generator; exit-check helpers
  invoker.py     NEW: drive(agent, task) Ralph loop + structural exit + bounds
  dod.py         NEW: definition-of-done check engine (file/command/diff/contains/json_schema)
  workspace.py   NEW: git worktree + run branch; per-stage commit; diff capture
  agents.py      AgentManager -> invoke-one-task (persistent session, single run)
  stages.py      StageRunner -> producer/reviewer/responder state machines
  run.py         execute(): drop AGENT_READY gate; tail-based orchestration
  prompts/agent-bootstrap.md   rewritten (emit-only) + per-archetype templates
  interactive.py human routed as reviewer/approver
scripts/llm-agent.sh   safety-net wait loop removed
```

Dependency rules unchanged: `invoker.py -> bus.py, workflow.py`;
`stages.py -> invoker.py, bus.py, workflow.py`.

## 5. Data model (workflow.py)

```
class Archetype(str, Enum): PRODUCER; REVIEWER; RESPONDER

@dataclass(frozen=True)
class Check:                 # one DoD check
    kind: str               # file|command|diff|contains|json_schema
    # file: path, min_bytes
    # command: cmd, timeout_seconds
    # diff: non_empty: bool, paths: tuple[str,...] (allowed), since_prev_stage
    # contains: path, pattern
    # json_schema: path, schema
    params: Mapping[str, Any]

@dataclass(frozen=True)
class TaskSpec:
    agent: str
    archetype: Archetype
    instructions: str | None
    # producer:
    artifact: str | None
    dod: tuple[Check, ...]          # definition of done (AND-set)
    approvals: tuple[str, ...]
    allowed_paths: tuple[str, ...]  # scope enforcement (RL-019)
    # reviewer:
    reviews: str | None
    # responder:
    answers: tuple[str, ...]

StageSpec.tasks: tuple[TaskSpec, ...]   # EXACTLY ONE producer (RL-016)
                                        # replaces instructions + completion
```

Validation: exactly one producer per stage (RL-016); archetype-specific required
fields; `approvals`/`reviews` must name agents present in the stage; producer must
declare `artifact` and a non-empty `dod`.

## 5a. Definition-of-done engine (new: runner/dod.py)

```
def evaluate(checks, *, workspace, run_dir, prev_commit) -> DodResult
# returns ok: bool, failures: list[(check, captured_output_truncated)]
```
- `file`: exists + >= min_bytes.
- `command`: subprocess in workspace, per-check timeout, rc==0; capture+truncate
  stdout/stderr for feedback.
- `diff`: `git diff` (since prev_commit) non-empty; if `paths` set, every changed
  path must be under an allowed prefix (RL-019), else fail listing offenders.
- `contains`: regex search in file.
- `json_schema`: jsonschema validate.
Failures feed RL-007 re-prompts. All deterministic (RL-006).

## 5b. Git workspace (new: runner/workspace.py)

- On run start: `git worktree add {run_dir}/workspace -b agentic/{workflow}/{run_id}`.
- Expose path as `AGENTIC_WORKSPACE`; agents edit there.
- On stage approval: stage commit (one commit/stage, RL-018); record SHA in
  stage status.json; next stage diffs against it.
- Never push (RL-018.6). On teardown leave branch/worktree for human inspection.
- Operationally reversible: deleting the branch+worktree undoes the whole run.

## 6. The Ralph loop (invoker.py)

```
def drive(agent, task, *, draft_seq=None, question_seq=None, reprompt_cap):
    streak = 0
    while True:
        prompt = build_prompt(task, attempt=streak, reply_to=draft_seq or question_seq)
        agent_mgr.invoke_once(agent, prompt)          # one copilot run, persistent session
        hit = exit_query(task, draft_seq, question_seq) # single filtered bus query
        if hit: return hit
        streak += 1
        if streak >= reprompt_cap:
            bus.emit("STAGE_FAILED", source="runner", body=...unmet criterion...)
            raise StageFailed(...)
```

Exit queries (RL-006):
- reviewer: `bus.log(source=reviewer, types=[APPROVE,COMMENT], in_reply_to=draft_seq)`
- responder: `bus.log(source=agent, types=[ANSWER], in_reply_to=question_seq)`
- producer artifact gate: file exists + min_bytes.

Re-prompts carry an `idempotency_key` of `f"{stage}:{task.agent}:{attempt}"`.

## 7. Archetype state machines (stages.py)

PRODUCER (exactly one per stage):
```
draft_round = 0
while draft_round < review_round_cap:
    drive(producer, draft_task)                 # writes artifact / edits workspace
    dod = dod.evaluate(producer.dod, workspace, run_dir, prev_commit)
    if not dod.ok:                              # failed checks -> re-prompt with output
        re-invoke producer with dod.failures; draft_round += 1; continue
    draft_seq = bus.emit("DRAFT_READY", dest=each approver, in_reply_to=...) per approver
    verdicts = wait_all_approvers(draft_seq)    # reviewer drive() per approver
    if all APPROVE: mark approved; commit_stage(); break
    aggregate COMMENTs -> producer re-draft     # next loop, new draft_seq
    draft_round += 1
else: STAGE_FAILED (producer not approved in N rounds)
```

REVIEWER: `drive(reviewer, review_task, draft_seq=draft_seq)`.

RESPONDER: for each directed question (consumed from a `tail`/`log` filtered to
`dest=agent`, type in `answers`), `drive(responder, q_task, question_seq=q.seq)`.
Runs until stage end; never gates completion.

Stage completes when its single producer task is approved (RL-009/RL-016), after
which the runner makes the per-stage commit.

## 8. Orchestration (run.py)

- Drop the AGENT_READY barrier (FR-007): agents no longer pre-block; the first
  thing the runner does with an agent is invoke a task.
- Replace the timeout-sliced `wait` loop with a `bus.tail(after=cursor)` consumer
  for stage event observation / interactive surfacing.
- Per-stage: instantiate the archetype state machines for that stage's tasks,
  run producers (with their reviewers) to approval, keep responders available.

## 9. Failure & bounds (RL-011)

- `defaults.reprompt_cap` (per task, ~3) and `defaults.review_round_cap`
  (per producer, ~3).
- Exhaustion -> `STAGE_FAILED` + stage fails immediately (no 7200s wait).

## 10. Resume (RL-014)

- Per-task status.json under `stages/{id}/tasks/{agent}.json`.
- `--resume`: skip approved producers and completed stages; reconstruct draft
  seqs / verdicts from the bus log.

## 11. Interactive / human (RL-015)

- A producer may list a human identity in `approvals`.
- The review request is surfaced in interactive.py's TUI; the human's
  APPROVE/COMMENT is emitted to the bus with `in_reply_to=draft_seq` and treated
  like any agent verdict.

## 12. Prompts

- agent-bootstrap.md: minimal role brief + "you get ONE task at a time; emit the
  required events; never poll or block on the bus; then stop."
- Per-archetype templates: producer (write artifact, expect review), reviewer
  (emit APPROVE or COMMENT in reply to seq N — with examples), responder (answer
  in reply to seq N).

## 13. Phased delivery

| Phase | Scope | Verifiable outcome |
| --- | --- | --- |
| P1 | workflow.py TaskSpec/Archetype/Check + schema + validation (one producer/stage); migrate code-update (split stage 2 into design + testplan stages) & tui-demo | `runner validate` passes on migrated workflows; unit tests for task + one-producer validation |
| P2 | bus.py: in_reply_to + idempotency_key on emit; filters on wait/log; Event.in_reply_to; tail(); exit-check helpers | bus unit tests: filtered queries + idempotent emit |
| P2b | dod.py DoD engine + workspace.py git worktree/commit | dod unit tests (each check kind + path-scope fail); workspace test: worktree create, per-stage commit, diff since prev |
| P3 | invoker.py drive() loop + AgentManager invoke-one-task | invoker unit tests: converge, re-prompt with failed-check output, bound-exhaustion fails visibly |
| P4 | stages.py archetype state machines + DoD gate + per-stage commit; run.py tail orchestration + worktree lifecycle; drop AGENT_READY | integration: producer + 2 reviewers -> approved -> committed; Bug 001/004 regressions; scope-violation re-prompt |
| P5 | prompts rewrite + per-archetype templates; strip llm-agent.sh wait loop | bootstrap-render tests updated; no daemon in a fresh run |
| P6 | interactive human reviewer; resume at task/stage granularity (checkout last stage commit) | interactive approval test; resume skips approved tasks |

Each phase keeps `pytest` green. P1, P2, P2b can proceed in parallel; P3 depends
on P1+P2; P4 depends on P3+P2b; P5/P6 depend on P4.

## 14. Verification (maps to acceptance-test-plan.md additions)

1. Producer convergence: artifact written, all approvers APPROVE latest draft.
2. Stale-approval rejection: APPROVE of draft N does not satisfy draft N+1.
3. Reviewer re-prompt: reviewer that exits silent is re-invoked and emits verdict.
4. Bug 001 regression: producer that exits after reading is re-invoked & finishes
   with no human poke.
5. Bug 004 regression: idempotency-keyed re-prompts cannot storm; reviews
   converge; no `*_bus_loop.py` daemon written.
6. Bound exhaustion -> STAGE_FAILED quickly (no long timeout).
7. Resume: approved producers/stages skipped.

## 15. Scope boundaries

In: control inversion, three archetypes, structural exit via in_reply_to,
idempotent re-prompts, bounded loops, task-granular resume, human-as-approver.
Out (v2): semantic LLM judges, escalation supervisor agent, parallel responder
questions, A2A/SDK migration.
