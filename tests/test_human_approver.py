"""Tests for human-as-approver support in the Ralph-loop task model.

Covers:
- First-pass human approval (TP-027.4)
- Human comment-then-approval convergence (TP-027.5)
- Mixed human + agent approver set (TP-027.6)
- Non-interactive fast-fail when human approver is declared (TP-027.7)
- Workflow validation: human accepted, unknown approvers still rejected (TP-027.2/3)
- Regression: existing agent-only approver tests unaffected (TP-027.10)
"""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

import pytest

from runner.bus import BusClient
from runner.stages import TaskStageRunner
from runner.workflow import HUMAN, WorkflowError, load_workflow


pytestmark = pytest.mark.skipif(
    shutil.which("agent-bus") is None, reason="agent-bus CLI not installed"
)


# ---------------------------------------------------------------------------
# Workflow YAML fixtures
# ---------------------------------------------------------------------------

WORKFLOW_HUMAN_ONLY = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: demo-human
agents:
  - name: po
    model: {name: dummy}
stages:
  - id: requirements
    tasks:
      - agent: po
        type: producer
        artifact: stages/requirements/outputs/requirements.md
        approvals: [human]
        dod:
          - kind: file
            path: stages/requirements/outputs/requirements.md
            min_bytes: 10
"""

WORKFLOW_MIXED = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: demo-mixed
agents:
  - name: po
    model: {name: dummy}
  - name: arch
    model: {name: dummy}
stages:
  - id: requirements
    tasks:
      - agent: po
        type: producer
        artifact: stages/requirements/outputs/requirements.md
        approvals: [arch, human]
        dod:
          - kind: file
            path: stages/requirements/outputs/requirements.md
            min_bytes: 10
      - agent: arch
        type: reviewer
        reviews: po
"""

WORKFLOW_INVALID_APPROVER = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: demo-invalid
agents:
  - name: po
    model: {name: dummy}
stages:
  - id: requirements
    tasks:
      - agent: po
        type: producer
        artifact: stages/requirements/outputs/requirements.md
        approvals: [ghost-reviewer]
        dod:
          - kind: file
            path: stages/requirements/outputs/requirements.md
            min_bytes: 10
"""


def _write_workflow(tmp_path: Path, content: str) -> "Workflow":
    p = tmp_path / "workflow.yaml"
    p.write_text(content, encoding="utf-8")
    return load_workflow(p)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture()
def bus(tmp_path):
    client = BusClient(scope="test.humanapprover", socket_path=tmp_path / "bus" / "bus.sock")
    client.start_server(log_path=tmp_path / "bus" / "server.log", storage_dir=tmp_path / "bus" / "storage")
    try:
        yield client
    finally:
        client.stop_server()


# ---------------------------------------------------------------------------
# Validation tests (no bus needed)
# ---------------------------------------------------------------------------

def test_human_approver_passes_validation(tmp_path):
    """TP-027.2: workflow with approvals: [human] passes load_workflow."""
    workflow = _write_workflow(tmp_path, WORKFLOW_HUMAN_ONLY)
    stage = workflow.stages[0]
    assert HUMAN in stage.producer.approvals


def test_unknown_approver_fails_validation(tmp_path):
    """TP-027.3: unknown non-human approver still fails validation."""
    with pytest.raises(WorkflowError, match="ghost-reviewer"):
        _write_workflow(tmp_path, WORKFLOW_INVALID_APPROVER)


def test_human_constant_is_lowercase():
    """HUMAN constant is the lowercase string 'human'."""
    assert HUMAN == "human"


# ---------------------------------------------------------------------------
# Non-interactive fast-fail (TP-027.7)
# ---------------------------------------------------------------------------

def test_non_interactive_fast_fail_with_human_approver(tmp_path):
    """TP-027.7: execute() with human approver and interactive=False fails fast."""
    import textwrap
    from unittest.mock import MagicMock, patch
    from types import SimpleNamespace
    from runner.run import execute

    p = tmp_path / "workflow.yaml"
    p.write_text(WORKFLOW_HUMAN_ONLY, encoding="utf-8")

    # No bus server or agent processes should be started — the guard fires before bus.start_server.
    with patch("runner.run.BusClient") as MockBus:
        mock_bus_instance = MagicMock()
        MockBus.return_value = mock_bus_instance

        result = execute(
            workflow_path=p,
            inputs_path=None,
            run_dir=tmp_path / "run",
            interactive=False,
        )

    assert not result.ok
    assert "--interactive" in result.reason
    # The bus server must NOT have been started.
    mock_bus_instance.start_server.assert_not_called()


# ---------------------------------------------------------------------------
# Human-approver bus-level tests
# ---------------------------------------------------------------------------

def _make_runner(bus, tmp_path, workflow, *, is_aborted=None):
    run_dir = tmp_path / "run"
    return TaskStageRunner(
        run_dir=run_dir,
        bus=bus,
        invoke=lambda agent, prompt: 0,
        defaults=workflow.defaults,
        interactive=True,
        is_aborted=is_aborted,
        wait_slice_seconds=0.2,
    )


def _make_artifact(run_dir, content="Requirements content here."):
    artifact = run_dir / "stages" / "requirements" / "outputs" / "requirements.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(content, encoding="utf-8")
    return artifact


def test_first_pass_human_approval(tmp_path, bus):
    """TP-027.4: human emits APPROVE in reply to first DRAFT_READY — stage converges."""
    workflow = _write_workflow(tmp_path, WORKFLOW_HUMAN_ONLY)
    stage = workflow.stages[0]
    run_dir = tmp_path / "run"
    artifact = run_dir / "stages" / "requirements" / "outputs" / "requirements.md"

    def invoke(agent, prompt):
        if agent == "po":
            _make_artifact(run_dir)
        return 0

    runner = TaskStageRunner(
        run_dir=run_dir,
        bus=bus,
        invoke=invoke,
        defaults=workflow.defaults,
        interactive=True,
        wait_slice_seconds=0.2,
    )

    result_container = {}
    done = threading.Event()

    def run_stage():
        result_container["result"] = runner.run(workflow=workflow, stage=stage, inputs={})
        done.set()

    t = threading.Thread(target=run_stage, daemon=True)
    t.start()

    # Wait for DRAFT_READY directed to human.
    draft_event = _wait_for_draft(bus, dest="human", timeout=5.0)
    assert draft_event is not None, "DRAFT_READY to human not emitted"

    # Human emits APPROVE.
    bus.emit("APPROVE", source="human", in_reply_to=draft_event.seq, body="looks good", dest="runner")

    done.wait(timeout=5.0)
    t.join(timeout=5.0)

    result = result_container.get("result")
    assert result is not None, "stage did not complete"
    assert result.ok, result.reason
    assert artifact.exists()
    # Producer was invoked only once — no re-draft needed.
    drafts = bus.log(types=["DRAFT_READY"])
    assert len(drafts) == 1


def test_human_comment_then_approval_converges(tmp_path, bus):
    """TP-027.5: human emits COMMENT, producer re-drafts, then APPROVE on new draft."""
    workflow = _write_workflow(tmp_path, WORKFLOW_HUMAN_ONLY)
    stage = workflow.stages[0]
    run_dir = tmp_path / "run"
    state = {"round": 0}

    def invoke(agent, prompt):
        if agent == "po":
            state["round"] += 1
            _make_artifact(run_dir, content=f"Draft {state['round']} content.")
        return 0

    runner = TaskStageRunner(
        run_dir=run_dir,
        bus=bus,
        invoke=invoke,
        defaults=workflow.defaults,
        interactive=True,
        wait_slice_seconds=0.2,
    )

    result_container = {}
    done = threading.Event()

    def run_stage():
        result_container["result"] = runner.run(workflow=workflow, stage=stage, inputs={})
        done.set()

    t = threading.Thread(target=run_stage, daemon=True)
    t.start()

    # Round 1: human sends COMMENT.
    draft1 = _wait_for_draft(bus, dest="human", timeout=5.0)
    assert draft1 is not None, "First DRAFT_READY not emitted"
    bus.emit("COMMENT", source="human", in_reply_to=draft1.seq, body="needs more detail", dest="runner")

    # Round 2: wait for fresh DRAFT_READY (re-draft), then APPROVE.
    draft2 = _wait_for_draft(bus, dest="human", timeout=5.0, after=draft1.seq)
    assert draft2 is not None, "Second DRAFT_READY not emitted after COMMENT"
    assert draft2.seq != draft1.seq, "Expected a fresh DRAFT_READY event"
    bus.emit("APPROVE", source="human", in_reply_to=draft2.seq, body="better now", dest="runner")

    done.wait(timeout=5.0)
    t.join(timeout=5.0)

    result = result_container.get("result")
    assert result is not None
    assert result.ok, result.reason
    assert state["round"] == 2, f"Expected 2 production rounds, got {state['round']}"


def test_mixed_human_and_agent_approver(tmp_path, bus):
    """TP-027.6: mixed approvals [arch, human] — round closes only after both verdicts."""
    workflow = _write_workflow(tmp_path, WORKFLOW_MIXED)
    stage = workflow.stages[0]
    run_dir = tmp_path / "run"
    arch_approved = threading.Event()

    def invoke(agent, prompt):
        if agent == "po":
            _make_artifact(run_dir)
            return 0
        if agent == "arch":
            drafts = bus.log(types=["DRAFT_READY"], dest=agent)
            if drafts:
                bus.emit("APPROVE", source=agent, in_reply_to=drafts[-1].seq, body="ok")
                arch_approved.set()
        return 0

    runner = TaskStageRunner(
        run_dir=run_dir,
        bus=bus,
        invoke=invoke,
        defaults=workflow.defaults,
        interactive=True,
        wait_slice_seconds=0.2,
    )

    result_container = {}
    done = threading.Event()

    def run_stage():
        result_container["result"] = runner.run(workflow=workflow, stage=stage, inputs={})
        done.set()

    t = threading.Thread(target=run_stage, daemon=True)
    t.start()

    # Wait for agent to have approved (ensures ordering test is meaningful).
    arch_approved.wait(timeout=5.0)

    # Stage should not have completed yet (human verdict still pending).
    assert not done.is_set(), "Stage completed before human verdict"

    # Human approves.
    draft = _wait_for_draft(bus, dest="human", timeout=5.0)
    assert draft is not None
    bus.emit("APPROVE", source="human", in_reply_to=draft.seq, body="approved", dest="runner")

    done.wait(timeout=5.0)
    t.join(timeout=5.0)

    result = result_container.get("result")
    assert result is not None
    assert result.ok, result.reason


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _wait_for_draft(bus: BusClient, *, dest: str, timeout: float, after: int = 0) -> "Event | None":
    """Poll until a DRAFT_READY directed to `dest` appears, or timeout."""
    import time
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        events = bus.log(types=["DRAFT_READY"], dest=dest, after=after)
        if events:
            return events[-1]
        time.sleep(0.1)
    return None
