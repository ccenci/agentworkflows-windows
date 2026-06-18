"""Integration test for TaskStageRunner: producer + 2 reviewers converge to approval."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from runner.bus import BusClient
from runner.stages import TaskStageRunner
from runner.workflow import load_workflow


pytestmark = pytest.mark.skipif(
    shutil.which("agent-bus") is None, reason="agent-bus CLI not installed"
)


WORKFLOW = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: demo
agents:
  - name: po
    model: {name: dummy}
  - name: arch
    model: {name: dummy}
  - name: qa
    model: {name: dummy}
stages:
  - id: requirements
    tasks:
      - agent: po
        type: producer
        artifact: stages/requirements/outputs/requirements.md
        approvals: [arch, qa]
        dod:
          - kind: file
            path: stages/requirements/outputs/requirements.md
            min_bytes: 10
      - agent: arch
        type: reviewer
        reviews: po
      - agent: qa
        type: reviewer
        reviews: po
"""


@pytest.fixture()
def bus(tmp_path):
    client = BusClient(scope="test.taskstage", socket_path=tmp_path / "bus" / "bus.sock")
    client.start_server(log_path=tmp_path / "bus" / "server.log", storage_dir=tmp_path / "bus" / "storage")
    try:
        yield client
    finally:
        client.stop_server()


def _load(tmp_path) -> "Workflow":
    p = tmp_path / "workflow.yaml"
    p.write_text(WORKFLOW, encoding="utf-8")
    return load_workflow(p)


def test_producer_and_two_reviewers_converge(tmp_path, bus):
    workflow = _load(tmp_path)
    stage = workflow.stages[0]
    run_dir = tmp_path / "run"
    artifact = run_dir / "stages" / "requirements" / "outputs" / "requirements.md"

    def invoke(agent, prompt):
        if agent == "po":
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_text("These are the requirements, in detail.", encoding="utf-8")
            return 0
        # Reviewers approve the latest draft. Find the DRAFT_READY directed to them.
        drafts = bus.log(types=["DRAFT_READY"], dest=agent)
        if drafts:
            bus.emit("APPROVE", source=agent, in_reply_to=drafts[-1].seq, body="ok")
        return 0

    runner = TaskStageRunner(
        run_dir=run_dir, bus=bus, invoke=invoke, defaults=workflow.defaults,
    )
    result = runner.run(workflow=workflow, stage=stage, inputs={})
    assert result.ok, result.reason
    assert artifact.exists()
    # STAGE_COMPLETE emitted by the runner.
    assert bus.log(types=["STAGE_COMPLETE"])


def test_reviewer_comment_triggers_redraft_then_approval(tmp_path, bus):
    workflow = _load(tmp_path)
    stage = workflow.stages[0]
    run_dir = tmp_path / "run"
    artifact = run_dir / "stages" / "requirements" / "outputs" / "requirements.md"
    state = {"arch_round": 0}

    def invoke(agent, prompt):
        if agent == "po":
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_text("Requirements draft content here.", encoding="utf-8")
            return 0
        drafts = bus.log(types=["DRAFT_READY"], dest=agent)
        if not drafts:
            return 0
        latest = drafts[-1].seq
        if agent == "arch":
            state["arch_round"] += 1
            if state["arch_round"] == 1:
                bus.emit("COMMENT", source=agent, in_reply_to=latest, body="needs more detail")
            else:
                bus.emit("APPROVE", source=agent, in_reply_to=latest, body="better")
        else:
            bus.emit("APPROVE", source=agent, in_reply_to=latest, body="ok")
        return 0

    runner = TaskStageRunner(run_dir=run_dir, bus=bus, invoke=invoke, defaults=workflow.defaults)
    result = runner.run(workflow=workflow, stage=stage, inputs={})
    assert result.ok, result.reason
    # arch commented once then approved -> at least two review rounds happened.
    assert state["arch_round"] >= 2


def test_reviewer_never_approves_fails_stage(tmp_path, bus):
    workflow = _load(tmp_path)
    stage = workflow.stages[0]
    run_dir = tmp_path / "run"
    artifact = run_dir / "stages" / "requirements" / "outputs" / "requirements.md"

    def invoke(agent, prompt):
        if agent == "po":
            artifact.parent.mkdir(parents=True, exist_ok=True)
            artifact.write_text("Requirements draft content here.", encoding="utf-8")
            return 0
        drafts = bus.log(types=["DRAFT_READY"], dest=agent)
        if drafts:
            bus.emit("COMMENT", source=agent, in_reply_to=drafts[-1].seq, body="never happy")
        return 0

    runner = TaskStageRunner(run_dir=run_dir, bus=bus, invoke=invoke, defaults=workflow.defaults)
    result = runner.run(workflow=workflow, stage=stage, inputs={})
    assert not result.ok
    assert bus.log(types=["STAGE_FAILED"])


def test_resume_pending_review_skips_producer(tmp_path, bus):
    workflow = _load(tmp_path)
    stage = workflow.stages[0]
    run_dir = tmp_path / "run"
    artifact = run_dir / "stages" / "requirements" / "outputs" / "requirements.md"
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text("Requirements draft content here.", encoding="utf-8")

    # Simulate an in-flight prior review round from an earlier failed attempt.
    draft_arch = bus.emit(
        "DRAFT_READY",
        source="runner",
        dest="arch",
        body="po has a draft ready",
        metadata={
            "stage_id": "requirements",
            "producer": "po",
            "artifact": "stages/requirements/outputs/requirements.md",
        },
    )
    draft_qa = bus.emit(
        "DRAFT_READY",
        source="runner",
        dest="qa",
        body="po has a draft ready",
        metadata={
            "stage_id": "requirements",
            "producer": "po",
            "artifact": "stages/requirements/outputs/requirements.md",
        },
    )
    bus.emit("APPROVE", source="arch", in_reply_to=draft_arch.seq, body="already approved")

    state = {"po_calls": 0, "qa_calls": 0}

    def invoke(agent, prompt):
        if agent == "po":
            state["po_calls"] += 1
            return 0
        if agent == "qa":
            state["qa_calls"] += 1
            bus.emit("APPROVE", source="qa", in_reply_to=draft_qa.seq, body="ok")
        return 0

    runner = TaskStageRunner(
        run_dir=run_dir,
        bus=bus,
        invoke=invoke,
        defaults=workflow.defaults,
        resume=True,
    )
    result = runner.run(workflow=workflow, stage=stage, inputs={})
    assert result.ok, result.reason
    assert state["po_calls"] == 0
    assert state["qa_calls"] == 1
