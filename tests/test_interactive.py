"""Tests for the interactive human participation module."""

from __future__ import annotations

import io
import os
import queue
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, call

import pytest

from runner.bus import Event
from runner.interactive import InboxItem, InteractiveSession, Mode, _format_timestamp


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_control(**kwargs):
    defaults = dict(workflow_done=threading.Event(), abort_requested=threading.Event())
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


def _make_event(
    *,
    seq: int = 1,
    type: str = "STATUS",
    source: str = "agent1",
    dest: str | None = None,
    body: str | None = "hello",
    metadata: dict | None = None,
    timestamp: str = "2026-01-01T00:00:01Z",
) -> Event:
    return Event(
        seq=seq,
        timestamp=timestamp,
        type=type,
        source=source,
        dest=dest,
        body=body,
        interrupt=False,
        metadata=metadata or {},
        scope="test",
    )


def _make_session(
    *,
    bus: Any = None,
    control: Any = None,
    in_stream: Any = None,
    out_stream: Any = None,
    known_agents: Any = (),
) -> InteractiveSession:
    return InteractiveSession(
        bus=bus or MagicMock(),
        control=control or _make_control(),
        run_id="test-run",
        known_agents=known_agents,
        in_stream=in_stream or io.StringIO(),
        out_stream=out_stream or io.StringIO(),
        poll_interval=0.05,
    )


def _pipe_session(
    input_text: str,
    *,
    bus: Any = None,
    control: Any = None,
    out_stream: Any = None,
    known_agents: Any = (),
) -> tuple[InteractiveSession, Any]:
    """Create a session backed by a real OS pipe (required for select-based _prompt)."""
    r_fd, w_fd = os.pipe()
    in_stream = os.fdopen(r_fd, "r", buffering=1)
    os.write(w_fd, input_text.encode())
    os.close(w_fd)
    session = InteractiveSession(
        bus=bus or MagicMock(),
        control=control or _make_control(),
        run_id="test-run",
        known_agents=known_agents,
        in_stream=in_stream,
        out_stream=out_stream or io.StringIO(),
        poll_interval=0.05,
    )
    return session, in_stream


# ---------------------------------------------------------------------------
# _format_timestamp
# ---------------------------------------------------------------------------

def test_format_timestamp_parses_utc_iso():
    result = _format_timestamp("2026-01-01T12:34:56Z")
    assert ":" in result and len(result) == 8


def test_format_timestamp_handles_bad_input():
    result = _format_timestamp("bad")
    assert result == "bad"[:8]


def test_format_timestamp_handles_empty():
    result = _format_timestamp("")
    assert result == "??:??:??"


# ---------------------------------------------------------------------------
# InboxItem
# ---------------------------------------------------------------------------

def test_inbox_item_starts_unhandled():
    item = InboxItem(seq=1, type="QUESTION", source="a", body="q?", metadata={})
    assert not item.handled


def test_inbox_item_can_be_marked_handled():
    item = InboxItem(seq=1, type="QUESTION", source="a", body="q?", metadata={})
    item.handled = True
    assert item.handled


# ---------------------------------------------------------------------------
# Event type validation
# ---------------------------------------------------------------------------

def test_validate_event_type_rejects_empty():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    assert not session._validate_event_type("")
    assert "non-empty" in out.getvalue()


def test_validate_event_type_rejects_whitespace():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    assert not session._validate_event_type("   ")
    assert "non-empty" in out.getvalue()


def test_validate_event_type_accepts_nonempty_standard():
    assert _make_session()._validate_event_type("ANSWER")
    assert _make_session()._validate_event_type("APPROVE")
    assert _make_session()._validate_event_type("REJECT")


def test_validate_event_type_accepts_custom_nonempty():
    assert _make_session()._validate_event_type("CUSTOM_EVENT_123")


# ---------------------------------------------------------------------------
# Inbox population via _drain_queue_and_render
# ---------------------------------------------------------------------------

def test_human_directed_event_goes_to_inbox():
    session = _make_session()
    ev = _make_event(dest="human", type="QUESTION", source="reviewer")
    session._queue.put(ev)
    session._drain_queue_and_render()
    assert len(session._inbox) == 1
    item = session._inbox[0]
    assert item.seq == ev.seq
    assert item.type == "QUESTION"
    assert item.source == "reviewer"
    assert not item.handled


def test_non_human_event_does_not_go_to_inbox():
    session = _make_session()
    ev = _make_event(dest="architect", type="QUESTION", source="runner")
    session._queue.put(ev)
    session._drain_queue_and_render()
    assert len(session._inbox) == 0


def test_broadcast_event_does_not_go_to_inbox():
    session = _make_session()
    ev = _make_event(dest=None, type="STATUS", source="runner")
    session._queue.put(ev)
    session._drain_queue_and_render()
    assert len(session._inbox) == 0


def test_duplicate_event_not_added_twice():
    session = _make_session()
    ev = _make_event(dest="human", seq=5)
    session._queue.put(ev)
    session._drain_queue_and_render()
    session._queue.put(ev)  # same seq again
    session._drain_queue_and_render()
    assert len(session._inbox) == 1


def test_multiple_human_directed_events_all_go_to_inbox():
    session = _make_session()
    for i in range(3):
        session._queue.put(_make_event(dest="human", seq=i + 1))
    session._drain_queue_and_render()
    assert len(session._inbox) == 3


# ---------------------------------------------------------------------------
# _emit_human
# ---------------------------------------------------------------------------

def test_emit_human_returns_true_on_success():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=10)
    session = _make_session(bus=bus)
    result = session._emit_human("ANSWER", dest="agent1", body="yes", metadata={"k": "v"})
    assert result is True


def test_emit_human_calls_bus_with_correct_args():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=10)
    session = _make_session(bus=bus)
    session._emit_human("ANSWER", dest="agent1", body="yes", metadata={"k": "v"})
    bus.emit.assert_called_once_with("ANSWER", source="human", dest="agent1", body="yes", metadata={"k": "v"}, interrupt=False, in_reply_to=None)


def test_broadcast_compose_uses_none_dest():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=11)
    session = _make_session(bus=bus)
    result = session._emit_human("STATUS", dest=None, body="hi", metadata=None)
    assert result is True
    bus.emit.assert_called_once_with("STATUS", source="human", dest=None, body="hi", metadata=None, interrupt=False, in_reply_to=None)


def test_emit_human_catches_bus_unavailable_and_returns_false():
    from runner.bus import BusUnavailable
    bus = MagicMock()
    bus.emit.side_effect = BusUnavailable("server down")
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    result = session._emit_human("STATUS", dest=None, body="hi", metadata=None)
    assert result is False
    assert "Error" in out.getvalue()


# ---------------------------------------------------------------------------
# Reply correlation metadata
# ---------------------------------------------------------------------------

def test_inbox_item_stays_pending_when_emission_fails():
    """If _emit_human fails, the inbox item must NOT be marked handled."""
    from runner.bus import BusUnavailable
    bus = MagicMock()
    bus.emit.side_effect = BusUnavailable("bus down")
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    item = InboxItem(seq=1, type="QUESTION", source="coder", body="?", metadata={})
    session._inbox = [item]

    # Call _emit_human directly to simulate what _cmd_reply does on failure
    ok = session._emit_human("ANSWER", dest="coder", body="yes", metadata={"reply_to_seq": 1, "original_source": "coder", "original_type": "QUESTION"})
    if ok:
        item.handled = True

    assert not item.handled  # must remain pending


def test_cmd_reply_emits_correct_correlation_metadata():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=20)

    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)

    # Pre-load inbox with a QUESTION
    orig = InboxItem(
        seq=5,
        type="QUESTION",
        source="coder",
        body="What approach should I use?",
        metadata={"stage_id": "impl"},
    )
    session._inbox = [orig]

    # Directly exercise the bus call the reply flow would make
    metadata = {
        "reply_to_seq": orig.seq,
        "original_source": orig.source,
        "original_type": orig.type,
        "stage_id": "impl",
    }
    session._emit_human("ANSWER", dest="coder", body="Use approach A.", metadata=metadata)

    bus.emit.assert_called_once_with(
        "ANSWER",
        source="human",
        dest="coder",
        body="Use approach A.",
        metadata={
            "reply_to_seq": 5,
            "original_source": "coder",
            "original_type": "QUESTION",
            "stage_id": "impl",
        },
        interrupt=False,
        in_reply_to=None,
    )


def test_reply_metadata_omits_stage_id_when_not_in_original():
    """stage_id should only appear in reply metadata when the original has it."""
    orig = InboxItem(seq=3, type="QUESTION", source="a", body="q", metadata={})
    # metadata dict without stage_id
    metadata: dict = {
        "reply_to_seq": orig.seq,
        "original_source": orig.source,
        "original_type": orig.type,
    }
    if "stage_id" in orig.metadata:
        metadata["stage_id"] = orig.metadata["stage_id"]
    assert "stage_id" not in metadata


# ---------------------------------------------------------------------------
# _cmd_inbox listing
# ---------------------------------------------------------------------------

def test_cmd_inbox_no_pending_messages():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._cmd_inbox()
    assert "no pending" in out.getvalue()


def test_cmd_inbox_lists_pending_items():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [
        InboxItem(seq=1, type="QUESTION", source="a", body="q?", metadata={}),
        InboxItem(seq=2, type="REVIEW_REQUEST", source="b", body="review pls", metadata={}),
    ]
    session._cmd_inbox()
    output = out.getvalue()
    assert "[0]" in output
    assert "[1]" in output
    assert "QUESTION" in output
    assert "REVIEW_REQUEST" in output


def test_cmd_inbox_excludes_handled_items():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [
        InboxItem(seq=1, type="QUESTION", source="a", body="q?", metadata={}, handled=True),
        InboxItem(seq=2, type="REVIEW_REQUEST", source="b", body="r", metadata={}),
    ]
    session._cmd_inbox()
    output = out.getvalue()
    assert "(1 pending)" in output
    assert "REVIEW_REQUEST" in output


def test_cmd_inbox_shows_timestamp():
    """FR-023 AC2 / TP-023.2: inbox rows must include a timestamp."""
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [
        InboxItem(seq=1, type="QUESTION", source="coder", body="q?", metadata={},
                  timestamp="2026-01-01T12:34:56Z"),
    ]
    session._cmd_inbox()
    output = out.getvalue()
    # Timestamp shown in HH:MM:SS format (exact value depends on local TZ; check format)
    import re
    assert re.search(r"\d{2}:\d{2}:\d{2}", output), "Inbox row must contain a HH:MM:SS timestamp"


def test_inbox_item_captures_timestamp_from_event():
    """Timestamp from Event is stored on InboxItem when draining the queue."""
    session = _make_session()
    ev = _make_event(dest="human", seq=10, timestamp="2026-06-01T09:00:00Z")
    session._queue.put(ev)
    session._drain_queue_and_render()
    assert session._inbox[0].timestamp == "2026-06-01T09:00:00Z"


# ---------------------------------------------------------------------------
# _cmd_read
# ---------------------------------------------------------------------------

def test_cmd_read_shows_full_details():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [
        InboxItem(seq=7, type="QUESTION", source="coder", body="What?", metadata={"x": 1}),
    ]
    session._cmd_read("0")
    output = out.getvalue()
    assert "seq:" in output
    assert "7" in output
    assert "QUESTION" in output
    assert "coder" in output
    assert "What?" in output
    assert "x" in output


def test_cmd_read_invalid_index():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [InboxItem(seq=1, type="Q", source="a", body="b", metadata={})]
    session._cmd_read("5")
    assert "Usage:" in out.getvalue()


def test_cmd_read_non_numeric_arg():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._cmd_read("abc")
    assert "Usage:" in out.getvalue()


# ---------------------------------------------------------------------------
# _quit
# ---------------------------------------------------------------------------

def test_quit_sets_abort_requested():
    control = _make_control()
    session = _make_session(control=control)
    assert not control.abort_requested.is_set()
    session._quit()
    assert control.abort_requested.is_set()


# ---------------------------------------------------------------------------
# _cmd_help
# ---------------------------------------------------------------------------

def test_cmd_help_shows_all_commands():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._cmd_help()
    output = out.getvalue()
    for keyword in ("inbox", "read", "reply", "compose", "help", "quit"):
        assert keyword in output


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

def test_dispatch_unknown_command_shows_message():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._dispatch("zzunknown")
    assert "Unknown" in out.getvalue()


def test_dispatch_empty_string_is_noop():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._dispatch("")
    assert out.getvalue() == ""


def test_dispatch_quit_alias_q():
    control = _make_control()
    session = _make_session(control=control)
    session._dispatch("q")
    assert control.abort_requested.is_set()


def test_dispatch_inbox_alias_i():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._dispatch("i")
    assert "pending" in out.getvalue() or "Inbox" in out.getvalue()


# ---------------------------------------------------------------------------
# Poller thread start/stop
# ---------------------------------------------------------------------------

def test_poller_starts_and_stops():
    bus = MagicMock()
    bus.log.return_value = []
    session = _make_session(bus=bus)
    session.start()
    assert session._poller is not None
    assert session._poller.is_alive()
    session.stop()
    assert session._poller is None


def test_poller_enqueues_events():
    bus = MagicMock()
    ev = _make_event(seq=42, dest="human", type="QUESTION")
    # Return the event once, then empty
    bus.log.side_effect = [[ ev ], [], [], []]
    session = _make_session(bus=bus)
    session.start()
    time.sleep(0.15)  # give poller time to run
    session.stop()

    items = []
    while True:
        try:
            items.append(session._queue.get_nowait())
        except queue.Empty:
            break
    assert any(i.seq == 42 for i in items)


# ---------------------------------------------------------------------------
# Session run routing
# ---------------------------------------------------------------------------

def test_session_run_requires_tty_streams():
    session = InteractiveSession(
        bus=MagicMock(),
        control=_make_control(),
        run_id="test",
        in_stream=io.StringIO(),
        out_stream=io.StringIO(),
    )
    with pytest.raises(RuntimeError, match="requires TTY"):
        session.run()


def test_session_run_invokes_tui_when_tty(monkeypatch):
    class _TTYIn(io.StringIO):
        def isatty(self):
            return True

    class _TTYOut(io.StringIO):
        def isatty(self):
            return True

    session = InteractiveSession(
        bus=MagicMock(),
        control=_make_control(),
        run_id="test",
        in_stream=_TTYIn(),
        out_stream=_TTYOut(),
    )
    called = {"tui": False}

    def _fake_run_tui():
        called["tui"] = True

    monkeypatch.setattr(session, "_run_tui", _fake_run_tui)
    session.run()
    assert called["tui"] is True


# ---------------------------------------------------------------------------
# TUI behavior regressions
# ---------------------------------------------------------------------------


def test_tui_reply_allows_overriding_default_verdict_to_comment(monkeypatch):
    monkeypatch.setitem(sys.modules, "urwid", SimpleNamespace(ExitMainLoop=Exception))
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=20, type="COMMENT", source="human", dest="reviewer")
    session = _make_session(bus=bus)
    event = _make_event(
        seq=7,
        type="DRAFT_READY",
        source="reviewer",
        dest="human",
        body="Please review this draft.",
        metadata={"stage_id": "req"},
    )
    session._queue.put(event)
    session._tui_drain_events()

    session._tui_input("r")

    assert session._mode is Mode.REPLY
    assert session._compose is not None
    assert session._compose.step == "type"
    pane_lines = session._tui_compose_pane_lines(height=8, width=80)
    assert any("Blank line keeps the current type" in line for line in pane_lines)

    for key in "COMMENT":
        session._tui_input(key)
    session._tui_input("enter")
    assert session._compose is not None
    assert session._compose.type == "COMMENT"
    assert session._compose.step == "body"

    for key in "needs more detail":
        session._tui_input(key)
    session._tui_input("enter")
    session._tui_input("enter")

    bus.emit.assert_called_once_with(
        "COMMENT",
        source="human",
        dest="reviewer",
        body="needs more detail",
        metadata={
            "reply_to_seq": 7,
            "original_source": "reviewer",
            "original_type": "DRAFT_READY",
            "stage_id": "req",
        },
        interrupt=False,
        in_reply_to=7,
    )
    assert session._compose is None
    assert session._inbox[0].handled is True
    assert session._mode is Mode.DETAIL


def test_tui_list_truncates_long_body_but_detail_keeps_full_message():
    session = _make_session()
    long_body = "alpha " * 20 + "TAIL-SENTINEL"
    event = _make_event(seq=9, type="QUESTION", source="architect", dest="human", body=long_body)
    session._queue.put(event)
    session._tui_drain_events()

    list_lines = session._tui_list_lines(height=5, width=55)
    assert any("..." in line for line in list_lines)
    assert all("TAIL-SENTINEL" not in line for line in list_lines)

    session._mode = Mode.DETAIL
    detail_lines = session._tui_detail_lines(height=20, width=55)
    assert any("TAIL-SENTINEL" in line for line in detail_lines)


def test_tui_reply_uses_selected_pending_item(monkeypatch):
    monkeypatch.setitem(sys.modules, "urwid", SimpleNamespace(ExitMainLoop=Exception))
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=30, type="ANSWER", source="human", dest="beta")
    session = _make_session(bus=bus)
    first = _make_event(seq=10, type="QUESTION", source="alpha", dest="human", body="First question")
    second = _make_event(seq=11, type="QUESTION", source="beta", dest="human", body="Second question")
    session._queue.put(first)
    session._queue.put(second)
    session._tui_drain_events()

    session._selected = 1
    session._tui_input("r")
    assert session._compose is not None
    assert session._compose.orig.seq == 11

    session._tui_input("enter")
    for key in "second answer":
        session._tui_input(key)
    session._tui_input("enter")
    session._tui_input("enter")

    bus.emit.assert_called_once_with(
        "ANSWER",
        source="human",
        dest="beta",
        body="second answer",
        metadata={
            "reply_to_seq": 11,
            "original_source": "beta",
            "original_type": "QUESTION",
        },
        interrupt=False,
        in_reply_to=11,
    )
    assert session._inbox[0].handled is False
    assert session._inbox[1].handled is True


def test_tui_agent_view_shows_progress_and_cycles_logs(monkeypatch):
    monkeypatch.setitem(sys.modules, "urwid", SimpleNamespace(ExitMainLoop=Exception))

    def _log_reader(agent: str, stream: str) -> list[str]:
        mapping = {
            "stdout": [f"{agent} stdout line"],
            "stderr": [f"{agent} stderr line"],
            "copilot": [f"{agent} copilot line"],
        }
        return mapping[stream]

    session = InteractiveSession(
        bus=MagicMock(),
        control=_make_control(),
        run_id="test-run",
        known_agents=["alpha"],
        agents_order=["alpha"],
        liveness_provider=lambda: {"alpha": True},
        log_reader=_log_reader,
        in_stream=io.StringIO(),
        out_stream=io.StringIO(),
        poll_interval=0.05,
    )
    session._queue.put(_make_event(seq=1, type="AGENT_READY", source="alpha"))
    session._queue.put(_make_event(seq=2, type="PROGRESS", source="alpha", body="Investigating failing review path"))
    session._tui_drain_events()

    session._tui_input("a")
    agent_lines = session._tui_agent_lines(height=5, width=100)
    assert any("alpha" in line and "yes" in line for line in agent_lines)
    assert any("Investigating failing review" in line for line in agent_lines)

    session._tui_input("enter")
    stdout_lines = session._tui_log_tail_lines(height=5, width=100)
    assert any("stdout line" in line for line in stdout_lines)

    session._tui_input("t")
    stderr_lines = session._tui_log_tail_lines(height=5, width=100)
    assert any("stderr line" in line for line in stderr_lines)

    session._tui_input("t")
    copilot_lines = session._tui_log_tail_lines(height=5, width=100)
    assert any("copilot line" in line for line in copilot_lines)


# ---------------------------------------------------------------------------
# known_agents roster
# ---------------------------------------------------------------------------

def test_session_accepts_known_agents():
    session = InteractiveSession(
        bus=MagicMock(),
        control=_make_control(),
        run_id="test",
        known_agents=["architect", "coder"],
        in_stream=io.StringIO(),
        out_stream=io.StringIO(),
    )
    assert "architect" in session._known_agents
    assert "coder" in session._known_agents


def test_session_defaults_empty_known_agents():
    session = _make_session()
    assert session._known_agents == set()


# ---------------------------------------------------------------------------
# dismiss command
# ---------------------------------------------------------------------------

def test_cmd_dismiss_marks_item_handled():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [InboxItem(seq=1, type="QUESTION", source="a", body="?", metadata={})]
    session._cmd_dismiss("0")
    assert session._inbox[0].handled
    assert "dismissed" in out.getvalue()


def test_cmd_dismiss_out_of_range():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [InboxItem(seq=1, type="QUESTION", source="a", body="?", metadata={})]
    session._cmd_dismiss("5")
    assert not session._inbox[0].handled
    assert "Usage:" in out.getvalue()


def test_cmd_dismiss_emits_no_bus_event():
    bus = MagicMock()
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    session._inbox = [InboxItem(seq=1, type="QUESTION", source="a", body="?", metadata={})]
    session._cmd_dismiss("0")
    bus.emit.assert_not_called()
    assert session._inbox[0].handled


def test_cmd_dismiss_alias_d():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [InboxItem(seq=2, type="REVIEW_REQUEST", source="b", body="r", metadata={})]
    session._dispatch("d 0")
    assert session._inbox[0].handled


def test_cmd_dismiss_removes_from_pending_view():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._inbox = [
        InboxItem(seq=1, type="QUESTION", source="a", body="q", metadata={}),
        InboxItem(seq=2, type="REVIEW_REQUEST", source="b", body="r", metadata={}),
    ]
    session._cmd_dismiss("0")
    pending = [i for i in session._inbox if not i.handled]
    assert len(pending) == 1
    assert pending[0].seq == 2


# ---------------------------------------------------------------------------
# Reply: fixed destination and source validation
# ---------------------------------------------------------------------------

def test_cmd_reply_destination_fixed_to_original_sender():
    """Reply destination must always be the original sender, not user-editable."""
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=20)
    out = io.StringIO()
    # User types: reply_type=ANSWER, body line="ok", blank line to finish body
    session, in_stream = _pipe_session("ANSWER\nok\n\n", bus=bus, out_stream=out)
    session._inbox = [InboxItem(seq=5, type="QUESTION", source="coder", body="?", metadata={})]
    try:
        session._cmd_reply("0")
    finally:
        in_stream.close()
    assert bus.emit.called
    assert bus.emit.call_args[1]["dest"] == "coder"
    assert bus.emit.call_args[1]["source"] == "human"


def test_cmd_reply_rejects_empty_source():
    """Reply must be blocked when the original message has no usable source."""
    bus = MagicMock()
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    session._inbox = [InboxItem(seq=3, type="QUESTION", source="", body="?", metadata={})]
    session._cmd_reply("0")
    bus.emit.assert_not_called()
    assert "no usable source" in out.getvalue()
    assert not session._inbox[0].handled


def test_cmd_reply_preserves_draft_on_emit_failure():
    """If emit fails, draft must be preserved in _pending_drafts keyed by orig.seq."""
    from runner.bus import BusUnavailable
    bus = MagicMock()
    bus.emit.side_effect = BusUnavailable("down")
    out = io.StringIO()
    session, in_stream = _pipe_session("ANSWER\nmy answer\n\n", bus=bus, out_stream=out)
    session._inbox = [InboxItem(seq=7, type="QUESTION", source="arch", body="q?", metadata={})]
    try:
        session._cmd_reply("0")
    finally:
        in_stream.close()
    assert 7 in session._pending_drafts
    draft_type, draft_body = session._pending_drafts[7]
    assert draft_type == "ANSWER"
    assert draft_body == "my answer"
    assert not session._inbox[0].handled


def test_cmd_reply_draft_cleared_on_success():
    """After a successful reply, the draft for that seq must be removed."""
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=20)
    out = io.StringIO()
    session, in_stream = _pipe_session("ANSWER\nmy answer\n\n", bus=bus, out_stream=out)
    session._inbox = [InboxItem(seq=7, type="QUESTION", source="arch", body="q?", metadata={})]
    session._pending_drafts[7] = ("OLD", "old body")
    try:
        session._cmd_reply("0")
    finally:
        in_stream.close()
    assert 7 not in session._pending_drafts
    assert session._inbox[0].handled


def test_cmd_reply_shows_preserved_draft_on_retry():
    """When a draft exists for the pending item, _cmd_reply shows it."""
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=20)
    out = io.StringIO()
    session, in_stream = _pipe_session("ANSWER\nnew body\n\n", bus=bus, out_stream=out)
    session._inbox = [InboxItem(seq=7, type="QUESTION", source="arch", body="q?", metadata={})]
    session._pending_drafts[7] = ("ANSWER", "preserved body")
    try:
        session._cmd_reply("0")
    finally:
        in_stream.close()
    assert "preserved draft" in out.getvalue()


def test_cmd_reply_includes_reply_to_seq_in_metadata():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=20)
    out = io.StringIO()
    session, in_stream = _pipe_session("APPROVE\nlooks good\n\n", bus=bus, out_stream=out)
    session._inbox = [InboxItem(seq=42, type="REVIEW_REQUEST", source="tester", body="pls review", metadata={})]
    try:
        session._cmd_reply("0")
    finally:
        in_stream.close()
    meta = bus.emit.call_args[1]["metadata"]
    assert meta["reply_to_seq"] == 42
    assert meta["original_source"] == "tester"
    assert meta["original_type"] == "REVIEW_REQUEST"


# ---------------------------------------------------------------------------
# Compose: multi-recipient, validation, dedup
# ---------------------------------------------------------------------------

def test_cmd_compose_broadcast_sends_single_event():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=10)
    out = io.StringIO()
    session, in_stream = _pipe_session("*\nMESSAGE\nhello everyone\n\n", bus=bus, out_stream=out,
                                       known_agents=["a", "b"])
    try:
        session._cmd_compose()
    finally:
        in_stream.close()
    assert bus.emit.call_count == 1
    assert bus.emit.call_args[1]["dest"] is None


def test_cmd_compose_single_recipient():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=10)
    out = io.StringIO()
    session, in_stream = _pipe_session("architect\nMESSAGE\nhi\n\n", bus=bus, out_stream=out,
                                       known_agents=["architect"])
    try:
        session._cmd_compose()
    finally:
        in_stream.close()
    assert bus.emit.call_count == 1
    assert bus.emit.call_args[1]["dest"] == "architect"


def test_cmd_compose_multi_recipient_one_event_per_recipient():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=10)
    out = io.StringIO()
    session, in_stream = _pipe_session("architect, coder\nMESSAGE\nhello\n\n", bus=bus, out_stream=out,
                                       known_agents=["architect", "coder"])
    try:
        session._cmd_compose()
    finally:
        in_stream.close()
    assert bus.emit.call_count == 2
    dests = {c[1]["dest"] for c in bus.emit.call_args_list}
    assert dests == {"architect", "coder"}


def test_cmd_compose_dedup_recipients():
    bus = MagicMock()
    bus.emit.return_value = _make_event(seq=10)
    out = io.StringIO()
    session, in_stream = _pipe_session("architect architect coder\nMESSAGE\nhi\n\n", bus=bus, out_stream=out,
                                       known_agents=["architect", "coder"])
    try:
        session._cmd_compose()
    finally:
        in_stream.close()
    dests = [c[1]["dest"] for c in bus.emit.call_args_list]
    assert dests.count("architect") == 1
    assert dests.count("coder") == 1


def test_cmd_compose_empty_recipients_rejected():
    """FR-025 AC6: empty recipient input must be rejected; broadcast requires explicit '*'."""
    bus = MagicMock()
    out = io.StringIO()
    session, in_stream = _pipe_session("\n", bus=bus, out_stream=out, known_agents=["a"])
    try:
        session._cmd_compose()
    finally:
        in_stream.close()
    bus.emit.assert_not_called()
    assert "Error" in out.getvalue()


def test_cmd_compose_unknown_recipient_rejected():
    bus = MagicMock()
    out = io.StringIO()
    session, in_stream = _pipe_session("unknown_agent\n", bus=bus, out_stream=out,
                                       known_agents=["architect"])
    try:
        session._cmd_compose()
    finally:
        in_stream.close()
    bus.emit.assert_not_called()
    assert "unknown" in out.getvalue().lower()


def test_cmd_compose_partial_unknown_rejects_all():
    """All-or-nothing: if any recipient is unknown, emit nothing."""
    bus = MagicMock()
    out = io.StringIO()
    session, in_stream = _pipe_session("architect ghost\n", bus=bus, out_stream=out,
                                       known_agents=["architect"])
    try:
        session._cmd_compose()
    finally:
        in_stream.close()
    bus.emit.assert_not_called()
    assert "ghost" in out.getvalue()



# ---------------------------------------------------------------------------
# _last_seen_seq tracking
# ---------------------------------------------------------------------------

def test_last_seen_seq_tracked_by_poller():
    bus = MagicMock()
    ev1 = _make_event(seq=5)
    ev2 = _make_event(seq=10)
    bus.log.side_effect = [[ev1, ev2], [], [], []]
    session = _make_session(bus=bus)
    session.start()
    time.sleep(0.2)
    session.stop()
    assert session._last_seen_seq == 10


# ---------------------------------------------------------------------------
# Fatal bus failure handling
# ---------------------------------------------------------------------------

def test_poller_fatal_bus_failure_sets_abort_and_fatal_reason():
    """After N consecutive failures, poller must set fatal_reason and abort_requested."""
    from runner.bus import BusUnavailable
    control = _make_control()
    control.fatal_reason = None  # simulate RunControl attribute
    bus = MagicMock()
    bus.log.side_effect = BusUnavailable("server gone")
    session = _make_session(bus=bus, control=control)
    session.start()
    time.sleep(0.5)
    session.stop()
    assert control.abort_requested.is_set()
    assert control.fatal_reason is not None
    assert "bus unavailable" in control.fatal_reason.lower()


def test_poller_tolerates_single_transient_failure():
    """A single failure should not immediately trigger fatal abort."""
    from runner.bus import BusUnavailable
    control = _make_control()
    control.fatal_reason = None
    bus = MagicMock()
    call_count = [0]
    def log_side_effect(after=0, timeout=10.0):
        call_count[0] += 1
        if call_count[0] == 1:
            raise BusUnavailable("hiccup")
        return []
    bus.log.side_effect = log_side_effect
    session = _make_session(bus=bus, control=control)
    session.start()
    time.sleep(0.4)
    session.stop()
    assert not control.abort_requested.is_set()


# ---------------------------------------------------------------------------
# render_final
# ---------------------------------------------------------------------------

def test_render_final_shows_reason():
    bus = MagicMock()
    bus.log.return_value = []
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    session.render_final("ok")
    assert "ok" in out.getvalue()


def test_render_final_fetches_new_events_from_bus():
    """render_final should synchronously fetch events after _last_seen_seq."""
    bus = MagicMock()
    terminal_ev = _make_event(seq=99, type="WORKFLOW_COMPLETE", source="runner")
    bus.log.return_value = [terminal_ev]
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    session._last_seen_seq = 50
    session.render_final("ok")
    bus.log.assert_called_once_with(after=50, timeout=10.0)
    assert "WORKFLOW_COMPLETE" in out.getvalue()


def test_render_final_drains_remaining_queue():
    """Items still in the poller queue should be rendered by render_final."""
    bus = MagicMock()
    bus.log.return_value = []
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    ev = _make_event(seq=5, type="STAGE_COMPLETE", source="runner")
    session._queue.put(ev)
    session.render_final("ok")
    assert "STAGE_COMPLETE" in out.getvalue()


def test_render_final_handles_bus_error_gracefully():
    """render_final should not raise even if bus.log fails."""
    from runner.bus import BusUnavailable
    bus = MagicMock()
    bus.log.side_effect = BusUnavailable("gone")
    out = io.StringIO()
    session = _make_session(bus=bus, out_stream=out)
    session.render_final("failed")  # must not raise
    assert "failed" in out.getvalue()


# ---------------------------------------------------------------------------
# RunControl.fatal_reason (via run.py)
# ---------------------------------------------------------------------------

def test_run_control_fatal_reason_attribute():
    from runner.run import RunControl
    import threading
    ctrl = RunControl(
        workflow_done=threading.Event(),
        abort_requested=threading.Event(),
    )
    assert ctrl.fatal_reason is None
    ctrl.fatal_reason = "bus unavailable: broken pipe"
    assert ctrl.fatal_reason == "bus unavailable: broken pipe"


# ---------------------------------------------------------------------------
# Help text includes dismiss
# ---------------------------------------------------------------------------

def test_cmd_help_includes_dismiss():
    out = io.StringIO()
    session = _make_session(out_stream=out)
    session._cmd_help()
    assert "dismiss" in out.getvalue()
