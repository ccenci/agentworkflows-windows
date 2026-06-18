"""Tests for the Ralph loop (invoker.py): convergence, re-prompt, bound exhaustion."""

from __future__ import annotations

import shutil

import pytest

from runner.bus import BusClient
from runner.dod import DodResult, CheckResult
from runner.invoker import StageFailed, drive_emit, drive_producer


pytestmark = pytest.mark.skipif(
    shutil.which("agent-bus") is None, reason="agent-bus CLI not installed"
)


@pytest.fixture()
def bus(tmp_path):
    client = BusClient(scope="test.invoker", socket_path=tmp_path / "bus" / "bus.sock")
    client.start_server(log_path=tmp_path / "bus" / "server.log", storage_dir=tmp_path / "bus" / "storage")
    try:
        yield client
    finally:
        client.stop_server()


def test_reviewer_converges_first_try(bus):
    draft = bus.emit("DRAFT_READY", source="runner", dest="arch")
    calls = []

    def invoke(agent, prompt):
        calls.append((agent, prompt))
        bus.emit("APPROVE", source=agent, in_reply_to=draft.seq, body="lgtm")
        return 0

    ev = drive_emit(
        bus=bus, invoke=invoke, agent="arch", base_prompt="review please",
        reply_to=draft.seq, types=["APPROVE", "COMMENT"], reprompt_cap=3, stage_id="s1",
    )
    assert ev.type == "APPROVE"
    assert len(calls) == 1


def test_reviewer_reprompted_then_emits(bus):
    draft = bus.emit("DRAFT_READY", source="runner", dest="arch")
    state = {"n": 0}

    def invoke(agent, prompt):
        state["n"] += 1
        # Stays silent on the first turn; emits on the second (after re-prompt).
        if state["n"] >= 2:
            bus.emit("COMMENT", source=agent, in_reply_to=draft.seq, body="needs work")
        return 0

    ev = drive_emit(
        bus=bus, invoke=invoke, agent="arch", base_prompt="review please",
        reply_to=draft.seq, types=["APPROVE", "COMMENT"], reprompt_cap=3, stage_id="s1",
    )
    assert ev.type == "COMMENT"
    assert state["n"] == 2


def test_reviewer_exhaustion_fails_stage(bus):
    draft = bus.emit("DRAFT_READY", source="runner", dest="arch")

    def invoke(agent, prompt):
        return 0  # never emits

    with pytest.raises(StageFailed) as exc:
        drive_emit(
            bus=bus, invoke=invoke, agent="arch", base_prompt="review",
            reply_to=draft.seq, types=["APPROVE", "COMMENT"], reprompt_cap=2, stage_id="s1",
        )
    assert exc.value.stage_id == "s1"
    # A STAGE_FAILED event was emitted.
    assert bus.log(types=["STAGE_FAILED"])


def test_reviewer_already_emitted_skips_invoke(bus):
    draft = bus.emit("DRAFT_READY", source="runner", dest="arch")
    bus.emit("APPROVE", source="arch", in_reply_to=draft.seq)
    called = []

    def invoke(agent, prompt):
        called.append(agent)
        return 0

    ev = drive_emit(
        bus=bus, invoke=invoke, agent="arch", base_prompt="review",
        reply_to=draft.seq, types=["APPROVE", "COMMENT"], reprompt_cap=3, stage_id="s1",
    )
    assert ev.type == "APPROVE"
    assert called == []  # idempotent: no invocation needed


def test_producer_converges_when_dod_passes(bus):
    state = {"n": 0}

    def invoke(agent, prompt):
        state["n"] += 1
        return 0

    def dod_check():
        # Fails first, passes after the first invoke.
        if state["n"] >= 1:
            return DodResult(ok=True, results=[CheckResult("file", True)])
        return DodResult(ok=False, results=[CheckResult("file", False, "missing")])

    res = drive_producer(
        invoke=invoke, agent="po", base_prompt="write the doc",
        dod_check=dod_check, reprompt_cap=3, stage_id="s1", bus=bus,
    )
    assert res.ok
    assert state["n"] == 1


def test_producer_exhaustion_fails_stage(bus):
    def invoke(agent, prompt):
        return 0

    def dod_check():
        return DodResult(ok=False, results=[CheckResult("command", False, "pytest failed")])

    with pytest.raises(StageFailed):
        drive_producer(
            invoke=invoke, agent="po", base_prompt="write",
            dod_check=dod_check, reprompt_cap=2, stage_id="s1", bus=bus,
        )
    assert bus.log(types=["STAGE_FAILED"])
