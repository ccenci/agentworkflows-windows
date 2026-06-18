"""Stage state machine.

A stage is dispatched to its participating agents via directed
`STAGE_INSTRUCTION` events. The stage completes only when every declared
exit criterion (event-based and file-based) is satisfied within the
timeout.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .bus import BusClient, Event
from .workflow import StageSpec, Workflow, TaskSpec, Archetype


LOG = logging.getLogger(__name__)


@dataclass
class EventCriterionState:
    type: str
    sources_required: list[str]
    sources_seen: set[str] = field(default_factory=set)
    count_required: int = 1
    count_seen: int = 0

    @property
    def satisfied(self) -> bool:
        if self.sources_required:
            return all(s in self.sources_seen for s in self.sources_required)
        return self.count_seen >= self.count_required


@dataclass
class StageRunResult:
    ok: bool
    reason: str
    events_seen: list[dict[str, Any]] = field(default_factory=list)


def _expand_event_sources(spec: dict[str, Any]) -> list[str]:
    src = spec.get("source")
    if isinstance(src, str):
        return [src]
    if isinstance(src, list):
        return list(src)
    return []


def render_instructions(
    *,
    workflow: Workflow,
    stage: StageSpec,
    inputs: dict[str, Any],
    run_dir: Path,
) -> dict[str, str]:
    out: dict[str, str] = {}
    for agent_name in stage.agents:
        rel = stage.instructions.get(agent_name)
        if rel is None:
            out[agent_name] = (
                f"Stage `{stage.id}`: {stage.description or '(no description)'}\n"
                f"You have no specific prompt for this stage. Use your role to decide what to do."
            )
            continue
        prompt_path = (workflow.source_path.parent / rel).resolve()
        out[agent_name] = prompt_path.read_text(encoding="utf-8")
    # persist rendered instructions for audit
    inst_dir = run_dir / "stages" / stage.id / "instructions"
    inst_dir.mkdir(parents=True, exist_ok=True)
    for agent_name, text in out.items():
        (inst_dir / f"{agent_name}.md").write_text(text, encoding="utf-8")
    return out


class StageRunner:
    def __init__(self, *, run_dir: Path, bus: BusClient, runner_source: str = "runner") -> None:
        self.run_dir = run_dir
        self.bus = bus
        self.runner_source = runner_source

    def run(
        self,
        *,
        workflow: Workflow,
        stage: StageSpec,
        inputs: dict[str, Any],
        cursor_after: int,
        wait_slice_seconds: float = 30.0,
        control: Any = None,
        deadline_enabled: bool = False,
    ) -> tuple[StageRunResult, int]:
        LOG.info("stage %s: starting", stage.id)
        outputs_dir = self.run_dir / "stages" / stage.id / "outputs"
        outputs_dir.mkdir(parents=True, exist_ok=True)

        instructions = render_instructions(
            workflow=workflow, stage=stage, inputs=inputs, run_dir=self.run_dir
        )

        # Announce stage start.
        ev = self.bus.emit(
            "STAGE_START",
            source=self.runner_source,
            body=f"Stage {stage.id} starting.",
            metadata={"stage_id": stage.id, "agents": list(stage.agents)},
        )
        cursor_after = max(cursor_after, ev.seq)

        # Dispatch directed STAGE_INSTRUCTION to each participating agent.
        for agent_name in stage.agents:
            ev = self.bus.emit(
                "STAGE_INSTRUCTION",
                source=self.runner_source,
                dest=agent_name,
                body=instructions[agent_name],
                metadata={
                    "stage_id": stage.id,
                    "run_dir": str(self.run_dir),
                    "outputs_dir": str(outputs_dir),
                    "inputs": inputs,
                },
            )
            cursor_after = max(cursor_after, ev.seq)

        # Build criteria.
        event_states = self._build_event_states(stage)
        if not event_states:
            # Default: every participating agent must emit STAGE_COMPLETE
            event_states = [
                EventCriterionState(
                    type="STAGE_COMPLETE",
                    sources_required=list(stage.agents),
                )
            ]

        deadline = (time.monotonic() + max(stage.timeout_seconds, 1)) if deadline_enabled else None
        events_seen: list[dict[str, Any]] = []

        while True:
            if control is not None and control.abort_requested.is_set():
                return StageRunResult(ok=False, reason="aborted by human"), cursor_after

            if all(s.satisfied for s in event_states) and self._files_satisfied(stage):
                LOG.info("stage %s: all criteria satisfied", stage.id)
                ev = self.bus.emit(
                    "STAGE_COMPLETE",
                    source=self.runner_source,
                    body=f"Stage {stage.id} completed.",
                    metadata={"stage_id": stage.id},
                )
                cursor_after = max(cursor_after, ev.seq)
                return StageRunResult(ok=True, reason="ok", events_seen=events_seen), cursor_after

            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return (
                        StageRunResult(
                            ok=False,
                            reason=f"timeout after {stage.timeout_seconds}s",
                            events_seen=events_seen,
                        ),
                        cursor_after,
                    )
                slice_ = min(remaining, wait_slice_seconds)
            else:
                slice_ = wait_slice_seconds

            event = self.bus.wait(after=cursor_after, timeout=slice_)
            if event is None:
                continue
            if control is not None and control.abort_requested.is_set():
                return StageRunResult(ok=False, reason="aborted by human"), cursor_after
            cursor_after = max(cursor_after, event.seq)
            events_seen.append(self._event_to_record(event))

            if event.type == "STAGE_FAILED" and self._is_for_stage(event, stage):
                return (
                    StageRunResult(
                        ok=False,
                        reason=f"agent {event.source} reported STAGE_FAILED: {event.body}",
                        events_seen=events_seen,
                    ),
                    cursor_after,
                )

            if event.type == "PROGRESS":
                meta = event.metadata or {}
                LOG.info(
                    "stage %s: PROGRESS from %s — task=%r progress=%r",
                    stage.id,
                    event.source,
                    meta.get("task", "?"),
                    meta.get("progress", "?"),
                )
                continue

            for state in event_states:
                if event.type != state.type:
                    continue
                if not self._is_for_stage(event, stage):
                    continue
                if state.sources_required:
                    if event.source in state.sources_required:
                        state.sources_seen.add(event.source)
                else:
                    state.count_seen += 1

    @staticmethod
    def _build_event_states(stage: StageSpec) -> list[EventCriterionState]:
        states: list[EventCriterionState] = []
        for spec in stage.completion_events:
            states.append(
                EventCriterionState(
                    type=spec["type"],
                    sources_required=_expand_event_sources(spec),
                    count_required=int(spec.get("count", 1)),
                )
            )
        return states

    def _files_satisfied(self, stage: StageSpec) -> bool:
        for f in stage.completion_files:
            p = (self.run_dir / f["path"]).resolve()
            if not p.exists():
                return False
            min_bytes = int(f.get("min_bytes", 0))
            if min_bytes and p.stat().st_size < min_bytes:
                return False
        return True

    @staticmethod
    def _is_for_stage(event: Event, stage: StageSpec) -> bool:
        meta_stage = (event.metadata or {}).get("stage_id")
        if meta_stage is None:
            # Permit events that don't tag stage_id, since the bootstrap prompt
            # asks agents to include it but we don't want to be overly strict.
            return True
        return meta_stage == stage.id

    @staticmethod
    def _event_to_record(event: Event) -> dict[str, Any]:
        return {
            "seq": event.seq,
            "type": event.type,
            "source": event.source,
            "dest": event.dest,
            "body": event.body,
            "metadata": event.metadata,
            "interrupt": event.interrupt,
        }


# ===========================================================================
# Ralph-loop task stage runner (RL-001..RL-019)
# ===========================================================================

from . import dod as dod_engine
from .invoker import StageFailed, await_human_verdict, drive_emit, drive_producer
from .workflow import HUMAN, WorkflowDefaults

VERDICT_TYPES = ["APPROVE", "COMMENT"]


def _load_instructions(workflow: Workflow, task: TaskSpec) -> str:
    if not task.instructions:
        return ""
    path = (workflow.source_path.parent / task.instructions).resolve()
    return path.read_text(encoding="utf-8")


def _format_inputs(inputs: dict[str, Any]) -> str:
    if not inputs:
        return ""
    lines = [f"- {k}: {v!r}" for k, v in inputs.items()]
    return "## Run inputs\n\n" + "\n".join(lines) + "\n"


class TaskStageRunner:
    """Drives a task-based stage: one producer, its reviewers, and responders.

    The runner owns the loop end-to-end (RL-001). The producer is driven to its
    definition of done, reviewers are driven to a verdict against each draft, and
    the stage completes when the producer is approved (RL-009/RL-016)."""

    def __init__(
        self,
        *,
        run_dir: Path,
        bus: BusClient,
        invoke,
        defaults: WorkflowDefaults,
        workspace: Path | None = None,
        runner_source: str = "runner",
        resume: bool = False,
        interactive: bool = False,
        is_aborted: Callable[[], bool] | None = None,
        wait_slice_seconds: float = 1.0,
    ) -> None:
        self.run_dir = run_dir
        self.bus = bus
        self.invoke = invoke
        self.defaults = defaults
        self.workspace = workspace
        self.runner_source = runner_source
        self.resume = resume
        self.interactive = interactive
        self.is_aborted = is_aborted
        self.wait_slice_seconds = wait_slice_seconds

    def run(self, *, workflow: Workflow, stage: StageSpec, inputs: dict[str, Any]) -> StageRunResult:
        LOG.info("stage %s: starting (task model)", stage.id)
        stage_dir = self.run_dir / "stages" / stage.id
        (stage_dir / "outputs").mkdir(parents=True, exist_ok=True)
        (stage_dir / "tasks").mkdir(parents=True, exist_ok=True)

        producer = stage.producer
        if producer is None:
            return StageRunResult(ok=False, reason="no producer task in stage")
        reviewers = [t for t in stage.tasks if t.archetype is Archetype.REVIEWER]
        responders = [t for t in stage.tasks if t.archetype is Archetype.RESPONDER]
        reviewers_by_agent = {t.agent: t for t in reviewers}
        approvers = list(producer.approvals)

        self.bus.emit(
            "STAGE_START",
            source=self.runner_source,
            body=f"Stage {stage.id} starting.",
            metadata={"stage_id": stage.id, "agents": list(stage.agents)},
        )

        try:
            self._run_producer_cycle(
                workflow=workflow,
                stage=stage,
                inputs=inputs,
                producer=producer,
                approvers=approvers,
                reviewers_by_agent=reviewers_by_agent,
                responders=responders,
            )
        except StageFailed as exc:
            self._write_task_status(stage, producer.agent, ok=False, reason=exc.reason)
            return StageRunResult(ok=False, reason=exc.reason)

        # Drain any pending questions to responders (best-effort; non-gating).
        for responder in responders:
            self._drain_responder(workflow, stage, inputs, responder)

        self._write_task_status(stage, producer.agent, ok=True, reason="approved")
        self.bus.emit(
            "STAGE_COMPLETE",
            source=self.runner_source,
            body=f"Stage {stage.id} completed.",
            metadata={"stage_id": stage.id},
        )
        return StageRunResult(ok=True, reason="ok")

    def _run_producer_cycle(
        self,
        *,
        workflow: Workflow,
        stage: StageSpec,
        inputs: dict[str, Any],
        producer: TaskSpec,
        approvers: list[str],
        reviewers_by_agent: dict[str, TaskSpec],
        responders: list[TaskSpec],
    ) -> None:
        base_producer_prompt = self._producer_prompt(workflow, stage, inputs, producer)
        comments_feedback = ""
        reprompt_cap = max(self.defaults.reprompt_cap, 1)
        review_round_cap = max(self.defaults.review_round_cap, 1)
        start_round = 0

        if self.resume and approvers:
            resumed = self._resume_reviewer_cycle(
                workflow=workflow,
                stage=stage,
                inputs=inputs,
                producer=producer,
                approvers=approvers,
                reviewers_by_agent=reviewers_by_agent,
                reprompt_cap=reprompt_cap,
            )
            if resumed is not None:
                approved, comments_feedback = resumed
                if approved:
                    LOG.info("stage %s: resumed pending review and reached approval", stage.id)
                    return
                start_round = 1

        for review_round in range(start_round, review_round_cap):
            producer_prompt = base_producer_prompt
            if comments_feedback:
                producer_prompt = (
                    f"{base_producer_prompt}\n\n---\n\n## Reviewers requested changes\n\n"
                    f"Address every comment below, update your artifact, then stop:\n\n"
                    f"{comments_feedback}\n"
                )

            def dod_check():
                return dod_engine.evaluate(
                    producer.dod,
                    workspace=self.workspace or self.run_dir,
                    run_dir=self.run_dir,
                    command_timeout_seconds=self.defaults.command_timeout_seconds,
                )

            drive_producer(
                invoke=self.invoke,
                agent=producer.agent,
                base_prompt=producer_prompt,
                dod_check=dod_check,
                reprompt_cap=reprompt_cap,
                stage_id=stage.id,
                bus=self.bus,
                force_invoke=bool(comments_feedback),
            )

            if not approvers:
                LOG.info("stage %s: producer %s done (no approvers required)", stage.id, producer.agent)
                return

            # New draft: announce to each approver with a per-approver seq.
            draft_seqs: dict[str, int] = {}
            for ap in approvers:
                ev = self.bus.emit(
                    "DRAFT_READY",
                    source=self.runner_source,
                    dest=ap,
                    body=f"{producer.agent} has a draft of {producer.artifact} ready for your review.",
                    metadata={"stage_id": stage.id, "producer": producer.agent, "artifact": producer.artifact},
                )
                draft_seqs[ap] = ev.seq

            verdicts: dict[str, Event] = {}
            for ap in approvers:
                if ap == HUMAN:
                    verdict = await_human_verdict(
                        bus=self.bus,
                        reply_to=draft_seqs[ap],
                        types=VERDICT_TYPES,
                        stage_id=stage.id,
                        wait_slice_seconds=self.wait_slice_seconds,
                        is_aborted=self.is_aborted,
                    )
                else:
                    reviewer_task = reviewers_by_agent.get(ap)
                    base_prompt = self._reviewer_prompt(
                        workflow, stage, inputs, producer, reviewer_task, draft_seqs[ap]
                    )
                    verdict = drive_emit(
                        bus=self.bus,
                        invoke=self.invoke,
                        agent=ap,
                        base_prompt=base_prompt,
                        reply_to=draft_seqs[ap],
                        types=VERDICT_TYPES,
                        reprompt_cap=reprompt_cap,
                        stage_id=stage.id,
                    )
                verdicts[ap] = verdict

            if all(v.type == "APPROVE" for v in verdicts.values()):
                LOG.info("stage %s: producer %s approved by all reviewers", stage.id, producer.agent)
                return

            comments = [
                f"- {ap}: {v.body or '(no detail)'}"
                for ap, v in verdicts.items()
                if v.type == "COMMENT"
            ]
            comments_feedback = "\n".join(comments)
            LOG.info("stage %s: review round %d not approved; re-drafting", stage.id, review_round + 1)

        reason = (
            f"producer {producer.agent} not approved after {review_round_cap} review rounds"
        )
        self.bus.emit("STAGE_FAILED", source=self.runner_source, body=reason, metadata={"stage_id": stage.id})
        raise StageFailed(stage.id, reason)

    def _resume_reviewer_cycle(
        self,
        *,
        workflow: Workflow,
        stage: StageSpec,
        inputs: dict[str, Any],
        producer: TaskSpec,
        approvers: list[str],
        reviewers_by_agent: dict[str, TaskSpec],
        reprompt_cap: int,
    ) -> tuple[bool, str] | None:
        """Continue a pending review round when prior DRAFT_READY events exist.

        Returns:
          - (True, "") when all approvers approved the latest draft.
          - (False, comments_feedback) when comments require a producer redraft.
          - None when no recoverable pending review is found.
        """
        draft_seqs: dict[str, int] = {}
        for ap in approvers:
            drafts = self.bus.log(types=["DRAFT_READY"], source=self.runner_source, dest=ap)
            matched = [
                e for e in drafts
                if e.metadata.get("stage_id") == stage.id
                and e.metadata.get("producer") == producer.agent
                and e.metadata.get("artifact") == producer.artifact
            ]
            if not matched:
                return None
            draft_seqs[ap] = matched[-1].seq

        verdicts: dict[str, Event] = {}
        for ap in approvers:
            verdict = self.bus.find_reply(
                source=ap,
                types=VERDICT_TYPES,
                in_reply_to=draft_seqs[ap],
            )
            if verdict is None:
                reviewer_task = reviewers_by_agent.get(ap)
                base_prompt = self._reviewer_prompt(workflow, stage, inputs, producer, reviewer_task, draft_seqs[ap])
                verdict = drive_emit(
                    bus=self.bus,
                    invoke=self.invoke,
                    agent=ap,
                    base_prompt=base_prompt,
                    reply_to=draft_seqs[ap],
                    types=VERDICT_TYPES,
                    reprompt_cap=reprompt_cap,
                    stage_id=stage.id,
                )
            verdicts[ap] = verdict

        if all(v.type == "APPROVE" for v in verdicts.values()):
            return True, ""

        comments = [
            f"- {ap}: {v.body or '(no detail)'}"
            for ap, v in verdicts.items()
            if v.type == "COMMENT"
        ]
        return False, "\n".join(comments)

    def _drain_responder(
        self, workflow: Workflow, stage: StageSpec, inputs: dict[str, Any], responder: TaskSpec
    ) -> None:
        answer_types = list(responder.answers) or ["QUESTION"]
        questions = self.bus.log(types=answer_types, dest=responder.agent)
        for q in questions:
            existing = self.bus.find_reply(source=responder.agent, types=["ANSWER"], in_reply_to=q.seq)
            if existing is not None:
                continue
            base_prompt = self._responder_prompt(workflow, stage, inputs, responder, q)
            try:
                drive_emit(
                    bus=self.bus,
                    invoke=self.invoke,
                    agent=responder.agent,
                    base_prompt=base_prompt,
                    reply_to=q.seq,
                    types=["ANSWER"],
                    reprompt_cap=max(self.defaults.reprompt_cap, 1),
                    stage_id=stage.id,
                )
            except StageFailed:
                LOG.warning("stage %s: responder %s failed to answer seq %d (non-gating)", stage.id, responder.agent, q.seq)

    # -- prompt assembly ----------------------------------------------------

    def _artifact_root(self, producer: TaskSpec) -> Path:
        """Where the producer should write its declared artifact.

        The artifact lands in the git workspace only when a `root: workspace`
        file/contains DoD check targets that exact artifact path (e.g. the code
        file itself). Otherwise it is a run-directory meta-artifact (e.g. an
        implementation summary), even when the producer also makes scoped code
        changes validated by separate `diff`/`command` checks."""
        if self.workspace is not None and producer.artifact:
            for c in producer.dod:
                if (
                    c.kind in {"file", "contains"}
                    and c.params.get("root") == "workspace"
                    and c.params.get("path") == producer.artifact
                ):
                    return self.workspace
        return self.run_dir

    def _artifact_path(self, producer: TaskSpec) -> Path | None:
        if not producer.artifact:
            return None
        return self._artifact_root(producer) / producer.artifact

    def _stage_header(self, stage: StageSpec, inputs: dict[str, Any]) -> str:
        parts = [f"# Stage `{stage.id}`\n", stage.description.strip() + "\n" if stage.description else ""]
        fi = _format_inputs(inputs)
        if fi:
            parts.append(fi)
        return "\n".join(p for p in parts if p)

    def _producer_prompt(self, workflow, stage, inputs, producer: TaskSpec) -> str:
        instructions = _load_instructions(workflow, producer)
        artifact_path = self._artifact_path(producer)
        dod_summary = "\n".join(f"  - {c.kind}: {c.params}" for c in producer.dod)
        scope_note = ""
        if producer.allowed_paths:
            scope_note = (
                f"\nYou may only modify files under: {list(producer.allowed_paths)}. "
                f"Changes elsewhere will be rejected.\n"
            )
        ws_note = f"Your code workspace is: {self.workspace}\n" if self.workspace else ""
        stage_all_note = ""
        if self.workspace:
            stage_all_note = (
                f"\n**Before emitting DRAFT_READY**, stage ALL your changes so reviewers "
                f"can see them with `git diff --staged HEAD`:\n"
                f"  cd {self.workspace} && git add -A\n"
                f"Untracked new files are invisible to `git diff HEAD` and will be missed by reviewers.\n"
            )
        return (
            f"{self._stage_header(stage, inputs)}\n\n"
            f"You are **{producer.agent}**. Produce the deliverable for this stage, then stop.\n\n"
            f"{instructions}\n\n"
            f"## Deliverable\n\n"
            f"Write your artifact to: `{artifact_path}`\n"
            f"{ws_note}{scope_note}{stage_all_note}\n"
            f"## Definition of done (all must pass)\n\n{dod_summary}\n\n"
            f"Do the work now in this single turn, then stop. Do not poll or wait on the bus."
        )

    def _reviewer_prompt(self, workflow, stage, inputs, producer: TaskSpec, reviewer_task, draft_seq: int) -> str:
        instructions = _load_instructions(workflow, reviewer_task) if reviewer_task else ""
        artifact_path = self._artifact_path(producer) or "(see workspace)"
        ws_review_note = ""
        if self.workspace:
            ws_review_note = (
                f"\n**Reviewing code changes**: use `git diff --staged HEAD` (not `git diff HEAD`) "
                f"in `{self.workspace}` to see ALL proposed changes including newly added files.\n"
                f"  cd {self.workspace} && git diff --staged HEAD\n"
                f"`git diff HEAD` only shows modifications to already-tracked files and misses new untracked files that were staged with `git add`.\n"
            )
        return (
            f"{self._stage_header(stage, inputs)}\n\n"
            f"You are **{reviewer_task.agent if reviewer_task else 'reviewer'}**, reviewing "
            f"{producer.agent}'s draft of `{producer.artifact}`.\n\n"
            f"{instructions}\n\n"
            f"## Your task\n\n"
            f"{ws_review_note}"
            f"Read the draft at `{artifact_path}`. Then emit EXACTLY ONE verdict in reply to "
            f"message seq {draft_seq}, and stop:\n"
            f"- `APPROVE` if it is acceptable.\n"
            f"- `COMMENT` (with specific, actionable feedback in the body) if changes are needed.\n\n"
            f"For example:\n"
            f"  agent-bus emit <scope> APPROVE --source {reviewer_task.agent if reviewer_task else 'you'} "
            f"--in-reply-to {draft_seq} --body \"looks good\"\n\n"
            f"Do not poll or wait on the bus. Emit one verdict, then stop."
        )

    def _responder_prompt(self, workflow, stage, inputs, responder: TaskSpec, question: Event) -> str:
        instructions = _load_instructions(workflow, responder)
        return (
            f"{self._stage_header(stage, inputs)}\n\n"
            f"You are **{responder.agent}**. Answer the question below, then stop.\n\n"
            f"{instructions}\n\n"
            f"## Question (seq {question.seq}) from {question.source}\n\n"
            f"{question.body or '(no body)'}\n\n"
            f"Emit an `ANSWER` in reply to seq {question.seq}, then stop:\n"
            f"  agent-bus emit <scope> ANSWER --source {responder.agent} "
            f"--in-reply-to {question.seq} --body \"<your answer>\"\n"
        )

    def _write_task_status(self, stage: StageSpec, agent: str, *, ok: bool, reason: str) -> None:
        import json

        path = self.run_dir / "stages" / stage.id / "tasks" / f"{agent}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"agent": agent, "ok": ok, "reason": reason}, indent=2), encoding="utf-8")
