"""Tests for stage state-machine helpers."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from runner.bus import Event
from runner.stages import EventCriterionState, StageRunner, _expand_event_sources
from runner.workflow import AgentSpec, StageSpec, Workflow, WorkflowDefaults


def test_event_criterion_satisfied_when_all_sources_seen():
    s = EventCriterionState(type="STAGE_COMPLETE", sources_required=["a", "b"])
    assert not s.satisfied
    s.sources_seen.add("a")
    assert not s.satisfied
    s.sources_seen.add("b")
    assert s.satisfied


def test_event_criterion_count_based():
    s = EventCriterionState(type="REVIEW_DONE", sources_required=[], count_required=3)
    assert not s.satisfied
    s.count_seen = 3
    assert s.satisfied


def test_expand_event_sources_handles_string_and_list():
    assert _expand_event_sources({"type": "X", "source": "a"}) == ["a"]
    assert _expand_event_sources({"type": "X", "source": ["a", "b"]}) == ["a", "b"]
    assert _expand_event_sources({"type": "X"}) == []


# ---------------------------------------------------------------------------
# Helpers for StageRunner integration tests
# ---------------------------------------------------------------------------


def _make_event(seq: int, event_type: str, source: str, metadata: dict[str, Any] | None = None) -> Event:
    return Event(
        seq=seq,
        timestamp="2000-01-01T00:00:00Z",
        type=event_type,
        source=source,
        dest=None,
        body="",
        interrupt=False,
        metadata=metadata or {},
        scope="test",
    )


class _StubBus:
    """Minimal BusClient stand-in for StageRunner tests (no subprocess)."""

    def __init__(self, scripted: list[Event]) -> None:
        self._queue = list(scripted)
        self._seq = 100
        self.emitted: list[Event] = []

    def emit(
        self,
        event_type: str,
        *,
        source: str,
        dest: str | None = None,
        body: str | None = None,
        metadata: dict[str, Any] | None = None,
        interrupt: bool = False,
    ) -> Event:
        ev = Event(
            seq=self._seq,
            timestamp="2000-01-01T00:00:00Z",
            type=event_type,
            source=source,
            dest=dest,
            body=body or "",
            interrupt=interrupt,
            metadata=metadata or {},
            scope="test",
        )
        self._seq += 1
        self.emitted.append(ev)
        return ev

    def wait(
        self,
        *,
        after: int,
        timeout: float | None = None,
        types: Any = None,
        source: str | None = None,
        dest: str | None = None,
    ) -> Event | None:
        for ev in list(self._queue):
            if ev.seq > after:
                self._queue.remove(ev)
                return ev
        return None


def _minimal_workflow(tmp_path: Path) -> Workflow:
    agent = AgentSpec(
        name="architect",
        role="test",
        permission="code_suggestion_allowed",
        model={},
        command=None,
        bootstrap_prompt_file=None,
        env={},
    )
    return Workflow(
        name="test",
        description="",
        version="0.0.0",
        inputs=[],
        agents=[agent],
        stages=[],
        artifacts=[],
        defaults=WorkflowDefaults(),
        source_path=tmp_path / "workflow.yaml",
        raw={},
    )


def _minimal_stage(timeout_seconds: int = 2) -> StageSpec:
    return StageSpec(
        id="test-stage",
        description="",
        agents=["architect"],
        instructions={},
        timeout_seconds=timeout_seconds,
        completion_events=[],
        completion_files=[],
    )


# ---------------------------------------------------------------------------
# PROGRESS non-completion tests
# ---------------------------------------------------------------------------


def test_progress_does_not_satisfy_completion(tmp_path: Path) -> None:
    """A PROGRESS event alone must not complete the stage; it should time out."""
    progress = _make_event(
        200,
        "PROGRESS",
        "architect",
        {"stage_id": "test-stage", "task": "writing", "progress": "1 of 3 sections"},
    )
    bus = _StubBus([progress])
    runner = StageRunner(run_dir=tmp_path, bus=bus)
    wf = _minimal_workflow(tmp_path)
    stage = _minimal_stage(timeout_seconds=1)

    result, _ = runner.run(
        workflow=wf,
        stage=stage,
        inputs={},
        cursor_after=0,
        wait_slice_seconds=0.2,
        deadline_enabled=True,
    )

    assert not result.ok
    assert "timeout" in result.reason


def test_progress_then_complete_completes(tmp_path: Path) -> None:
    """PROGRESS followed by STAGE_COMPLETE must complete the stage successfully."""
    progress = _make_event(
        200,
        "PROGRESS",
        "architect",
        {"stage_id": "test-stage", "task": "writing", "progress": "1 of 3 sections"},
    )
    complete = _make_event(
        201,
        "STAGE_COMPLETE",
        "architect",
        {"stage_id": "test-stage"},
    )
    bus = _StubBus([progress, complete])
    runner = StageRunner(run_dir=tmp_path, bus=bus)
    wf = _minimal_workflow(tmp_path)
    stage = _minimal_stage(timeout_seconds=5)

    result, _ = runner.run(
        workflow=wf,
        stage=stage,
        inputs={},
        cursor_after=0,
        wait_slice_seconds=0.2,
    )

    assert result.ok
    # Verify runner emitted STAGE_COMPLETE (last emitted event)
    assert any(e.type == "STAGE_COMPLETE" and e.source == "runner" for e in bus.emitted)


# ---------------------------------------------------------------------------
# deadline_enabled=False tests
# ---------------------------------------------------------------------------


def test_deadline_disabled_does_not_timeout(tmp_path: Path) -> None:
    """When deadline_enabled=False the stage waits indefinitely — abort ends it."""
    import threading

    bus = _StubBus([])  # no events at all
    runner = StageRunner(run_dir=tmp_path, bus=bus)
    wf = _minimal_workflow(tmp_path)
    stage = _minimal_stage(timeout_seconds=1)  # would expire immediately if enabled

    from runner.run import RunControl
    control = RunControl(
        workflow_done=threading.Event(),
        abort_requested=threading.Event(),
    )

    def _abort_after():
        import time
        time.sleep(0.15)
        control.abort_requested.set()

    threading.Thread(target=_abort_after, daemon=True).start()

    result, _ = runner.run(
        workflow=wf,
        stage=stage,
        inputs={},
        cursor_after=0,
        wait_slice_seconds=0.05,
        control=control,
        deadline_enabled=False,
    )

    # Must be aborted, not timed-out
    assert not result.ok
    assert "aborted" in result.reason
    assert "timeout" not in result.reason


def test_deadline_disabled_completes_when_criteria_met(tmp_path: Path) -> None:
    """deadline_enabled=False still completes normally when criteria are satisfied."""
    complete = _make_event(201, "STAGE_COMPLETE", "architect", {"stage_id": "test-stage"})
    bus = _StubBus([complete])
    runner = StageRunner(run_dir=tmp_path, bus=bus)
    wf = _minimal_workflow(tmp_path)
    stage = _minimal_stage(timeout_seconds=1)

    result, _ = runner.run(
        workflow=wf,
        stage=stage,
        inputs={},
        cursor_after=0,
        wait_slice_seconds=0.1,
        deadline_enabled=False,
    )

    assert result.ok
    assert result.reason == "ok"
