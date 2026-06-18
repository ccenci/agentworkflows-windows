"""Integration tests for the BusClient wrapper against a real agent-bus 0.2.0 server."""

from __future__ import annotations

import shutil

import pytest

from runner.bus import BusClient


pytestmark = pytest.mark.skipif(
    shutil.which("agent-bus") is None, reason="agent-bus CLI not installed"
)


@pytest.fixture()
def bus(tmp_path):
    client = BusClient(scope="test.scope", socket_path=tmp_path / "bus" / "bus.sock")
    client.start_server(
        log_path=tmp_path / "bus" / "server.log",
        storage_dir=tmp_path / "bus" / "storage",
    )
    try:
        yield client
    finally:
        client.stop_server()


def test_emit_returns_event_with_seq(bus):
    ev = bus.emit("HELLO", source="runner", body="hi")
    assert ev.seq >= 1
    assert ev.type == "HELLO"
    assert ev.source == "runner"


def test_in_reply_to_roundtrips(bus):
    draft = bus.emit("DRAFT_READY", source="runner", dest="arch", body="draft")
    verdict = bus.emit("APPROVE", source="arch", in_reply_to=draft.seq, body="lgtm")
    assert verdict.in_reply_to == draft.seq

    found = bus.find_reply(source="arch", types=["APPROVE", "COMMENT"], in_reply_to=draft.seq)
    assert found is not None
    assert found.seq == verdict.seq


def test_stale_reply_does_not_match_new_draft(bus):
    draft1 = bus.emit("DRAFT_READY", source="runner", dest="arch")
    bus.emit("APPROVE", source="arch", in_reply_to=draft1.seq)
    draft2 = bus.emit("DRAFT_READY", source="runner", dest="arch")

    # The stale approval of draft1 must not satisfy draft2.
    assert bus.find_reply(source="arch", types=["APPROVE", "COMMENT"], in_reply_to=draft2.seq) is None
    # But draft1 is still satisfied.
    assert bus.find_reply(source="arch", types=["APPROVE", "COMMENT"], in_reply_to=draft1.seq) is not None


def test_find_reply_ignores_unexpected_interrupt_types(bus):
    draft = bus.emit("DRAFT_READY", source="runner", dest="arch")
    good = bus.emit("APPROVE", source="arch", in_reply_to=draft.seq, body="lgtm")
    bus.emit("WORKFLOW_ABORT", source="arch", in_reply_to=draft.seq, interrupt=True, body="ignore me")

    found = bus.find_reply(source="arch", types=["APPROVE", "COMMENT"], in_reply_to=draft.seq)
    assert found is not None
    assert found.seq == good.seq
    assert found.type == "APPROVE"


def test_idempotency_key_suppresses_duplicate(bus):
    first = bus.emit("STAGE_INSTRUCTION", source="runner", dest="arch", body="do it", idempotency_key="k1")
    second = bus.emit("STAGE_INSTRUCTION", source="runner", dest="arch", body="do it again", idempotency_key="k1")
    # Duplicate key returns the original event; no new seq is created.
    assert second.seq == first.seq
    assert second.body == first.body


def test_log_filters_by_source_and_type(bus):
    bus.emit("PROGRESS", source="arch")
    bus.emit("APPROVE", source="arch")
    bus.emit("APPROVE", source="qa")

    arch_approvals = bus.log(types=["APPROVE"], source="arch")
    assert len(arch_approvals) == 1
    assert arch_approvals[0].source == "arch"


def test_start_server_recovers_from_stale_socket(tmp_path):
    """A leftover socket file from a previous run must not wedge startup.

    Regression: start_server used to return as soon as the socket *file* existed,
    so a stale dead socket made emit() hit a dead endpoint (ECONNREFUSED)."""
    socket_path = tmp_path / "bus" / "bus.sock"
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    # Simulate a stale socket file left behind by a crashed/previous run.
    socket_path.write_bytes(b"")
    assert socket_path.exists()

    client = BusClient(scope="test.stale", socket_path=socket_path)
    client.start_server(
        log_path=tmp_path / "bus" / "server.log",
        storage_dir=tmp_path / "bus" / "storage",
    )
    try:
        ev = client.emit("HELLO", source="runner", body="alive")
        assert ev.seq >= 1
    finally:
        client.stop_server()


def test_start_server_refuses_live_socket(tmp_path):
    """If a live server already owns the socket, refuse rather than clobber it."""
    socket_path = tmp_path / "bus" / "bus.sock"
    first = BusClient(scope="test.live", socket_path=socket_path)
    first.start_server(
        log_path=tmp_path / "bus" / "server.log",
        storage_dir=tmp_path / "bus" / "storage",
    )
    try:
        second = BusClient(scope="test.live", socket_path=socket_path)
        with pytest.raises(Exception):
            second.start_server(
                log_path=tmp_path / "bus" / "server2.log",
                storage_dir=tmp_path / "bus" / "storage",
            )
    finally:
        first.stop_server()

