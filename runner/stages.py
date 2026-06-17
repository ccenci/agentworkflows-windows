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
from typing import Any

from .bus import BusClient, Event
from .workflow import StageSpec, Workflow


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
