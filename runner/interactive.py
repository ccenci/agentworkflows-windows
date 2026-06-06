"""Interactive human-participation UI for workflow runs.

Provides a mail-reader style terminal interface for a human to join the
AgentBus conversation: watch live bus traffic, manage an inbox of
human-directed messages, reply to them, and compose new outbound messages.

Architecture
------------
- **Event poller** (daemon thread): calls bus.log() every poll_interval
  seconds with its own cursor and enqueues events for the main thread.
- **Main-thread REPL**: drains the queue, renders events, handles stdin
  commands via select()-based polling.

This module imports only bus.py and the standard library; it must not
import run.py, stages.py, or agents.py (no circular deps).

NOTE: The select()-based stdin polling targets POSIX/Linux only.
      Windows is out of scope for this iteration.
"""

from __future__ import annotations

import logging
import os
import queue
import re
import select
import sys
import threading
from dataclasses import dataclass, field
from typing import Any, Iterable, TextIO

from .bus import BusClient, BusUnavailable, Event


LOG = logging.getLogger(__name__)

_ANSI_RESET = "\033[0m"
_TYPE_COLORS: dict[str, str] = {
    "QUESTION":          "\033[33m",   # yellow
    "REVIEW_REQUEST":    "\033[34m",   # blue
    "APPROVE":           "\033[32m",   # green
    "REJECT":            "\033[31m",   # red
    "STAGE_FAILED":      "\033[31m",
    "WORKFLOW_ABORT":    "\033[31m",
    "WORKFLOW_COMPLETE": "\033[32m",
    "STAGE_COMPLETE":    "\033[32m",
    "STAGE_INSTRUCTION": "\033[36m",   # cyan
    "PROGRESS":          "\033[90m",   # bright black / grey, de-emphasised status
}
_HUMAN_COLOR = "\033[35m"              # magenta for human-directed traffic
_DEFAULT_COLOR = "\033[37m"            # light grey

# Consecutive bus.log() failures before the poller treats it as fatal.
_POLLER_FATAL_THRESHOLD = 3


@dataclass
class InboxItem:
    seq: int
    type: str
    source: str
    body: str | None
    metadata: dict[str, Any]
    timestamp: str = ""
    handled: bool = False


class InteractiveSession:
    """Main entry point for the interactive human participation feature.

    Call sequence (owned by execute() in run.py):
        session.start()          – launch the background event-poller thread
        session.run()            – main-thread REPL; blocks until workflow done or human quits
        session.stop()           – signal + join the poller; call before bus.stop_server()
        session.render_final(r)  – final synchronous drain + outcome print; call after terminal
                                   event is emitted, before bus.stop_server()
    """

    def __init__(
        self,
        *,
        bus: BusClient,
        control: Any,  # RunControl (duck-typed; defined in run.py to avoid circular import)
        run_id: str,
        known_agents: Iterable[str] = (),
        in_stream: TextIO | None = None,
        out_stream: TextIO | None = None,
        poll_interval: float = 0.25,
        max_display_lines: int = 1000,
    ) -> None:
        self.bus = bus
        self.control = control
        self.run_id = run_id
        self._known_agents: set[str] = set(known_agents)
        self.in_stream: TextIO = in_stream or sys.stdin
        self.out_stream: TextIO = out_stream or sys.stdout
        self.poll_interval = poll_interval
        self.max_display_lines = max_display_lines

        self._queue: queue.Queue[Event] = queue.Queue()
        self._stop = threading.Event()
        self._poller: threading.Thread | None = None

        self._inbox: list[InboxItem] = []
        self._seen_seqs: set[int] = set()
        self._last_seen_seq: int = 0
        self._pending_drafts: dict[int, tuple[str, str]] = {}  # seq → (type, body)
        self._use_color: bool = self.out_stream.isatty() if hasattr(self.out_stream, "isatty") else False

    # ------------------------------------------------------------------
    # Public lifecycle API
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Launch the background event-poller thread. The UI is live after this returns."""
        self._poller = threading.Thread(
            target=self._poll_loop, daemon=True, name="event-poller"
        )
        self._poller.start()

    def run(self) -> None:
        """Main-thread REPL. Returns when the workflow finishes or the human quits."""
        self._write_line("=== Interactive mode active. Type 'help' for commands. ===")
        while not self.control.workflow_done.is_set():
            self._drain_queue_and_render()
            try:
                r, _, _ = select.select([self.in_stream], [], [], self.poll_interval)
            except (OSError, ValueError):
                self._quit()
                break
            if r:
                try:
                    line = self.in_stream.readline()
                except OSError:
                    self._quit()
                    break
                if line == "":  # EOF / Ctrl-D
                    self._quit()
                    break
                self._dispatch(line.strip())
        self._drain_queue_and_render()
        self._write_line("=== Workflow ended. ===")

    def stop(self) -> None:
        """Signal and join the poller thread. Call before bus.stop_server()."""
        self._stop.set()
        if self._poller is not None:
            self._poller.join(timeout=5.0)
            self._poller = None

    def render_final(self, reason: str) -> None:
        """Final synchronous drain after terminal event; call before bus.stop_server().

        Drains any remaining queue items, fetches any events the poller had not
        yet seen (including the terminal WORKFLOW_COMPLETE or WORKFLOW_ABORT
        emitted after the poller stopped), and prints the run outcome.
        """
        # Drain anything still queued by the poller.
        while True:
            try:
                ev = self._queue.get_nowait()
                self._render_event(ev)
                self._last_seen_seq = max(self._last_seen_seq, ev.seq)
            except queue.Empty:
                break
        # Synchronous fetch for events the poller had not yet polled (e.g. terminal event).
        try:
            events = self.bus.log(after=self._last_seen_seq)
            for ev in events:
                self._render_event(ev)
        except Exception as exc:
            LOG.debug("render_final: bus.log failed: %s", exc)
        self._write_line(f"=== Run outcome: {reason} ===")

    # ------------------------------------------------------------------
    # Background poller
    # ------------------------------------------------------------------

    def _poll_loop(self) -> None:
        cursor = 0
        consecutive_failures = 0
        while not self._stop.is_set():
            try:
                events = self.bus.log(after=cursor)
                consecutive_failures = 0
                for ev in events:
                    cursor = max(cursor, ev.seq)
                    self._last_seen_seq = max(self._last_seen_seq, ev.seq)
                    self._queue.put(ev)
            except Exception as exc:
                consecutive_failures += 1
                LOG.debug("event-poller: bus.log failed (%d): %s", consecutive_failures, exc)
                if consecutive_failures >= _POLLER_FATAL_THRESHOLD:
                    self.control.fatal_reason = f"bus unavailable: {exc}"
                    self.control.abort_requested.set()
                    return
            self._stop.wait(self.poll_interval)

    # ------------------------------------------------------------------
    # Queue draining and event rendering
    # ------------------------------------------------------------------

    def _drain_queue_and_render(self, redraw: str | None = None) -> None:
        """Drain queued events, render them, update inbox. Redraw prompt if given."""
        while True:
            try:
                ev = self._queue.get_nowait()
            except queue.Empty:
                break
            self._render_event(ev)
            if ev.dest == "human" and ev.seq not in self._seen_seqs:
                self._seen_seqs.add(ev.seq)
                self._inbox.append(
                    InboxItem(
                        seq=ev.seq,
                        type=ev.type,
                        source=ev.source,
                        body=ev.body,
                        metadata=ev.metadata,
                        timestamp=ev.timestamp,
                    )
                )
                self._write_line(
                    f"  [inbox] New message from {ev.source} ({ev.type}) — type 'inbox' to list"
                )
        if redraw is not None:
            self._write(redraw)

    def _render_event(self, ev: Event) -> None:
        ts = _format_timestamp(ev.timestamp)
        dest_str = f"→ {ev.dest}" if ev.dest else "→ *"
        header = f"[{ts}] {ev.type:<22} {ev.source} {dest_str}"
        body_text = ev.body or ""
        if self._use_color:
            color = _HUMAN_COLOR if ev.dest == "human" else _TYPE_COLORS.get(ev.type, _DEFAULT_COLOR)
            self._write_line(f"{color}{header}{_ANSI_RESET}")
        else:
            self._write_line(header)
        if body_text:
            self._write_line(f"  {body_text}")

    # ------------------------------------------------------------------
    # Command dispatcher
    # ------------------------------------------------------------------

    def _dispatch(self, cmd: str) -> None:
        if not cmd:
            return
        parts = cmd.split(None, 1)
        verb = parts[0].lower()
        arg = parts[1] if len(parts) > 1 else ""

        if verb in ("inbox", "i"):
            self._cmd_inbox()
        elif verb in ("read", "r"):
            self._cmd_read(arg)
        elif verb == "reply":
            self._cmd_reply(arg)
        elif verb in ("dismiss", "d"):
            self._cmd_dismiss(arg)
        elif verb in ("compose", "c"):
            self._cmd_compose()
        elif verb in ("help", "?"):
            self._cmd_help()
        elif verb in ("quit", "q"):
            self._quit()
        else:
            self._write_line(f"Unknown command '{verb}'. Type 'help' for commands.")

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    def _cmd_inbox(self) -> None:
        pending = [item for item in self._inbox if not item.handled]
        if not pending:
            self._write_line("Inbox: no pending messages.")
            return
        self._write_line(f"Inbox ({len(pending)} pending):")
        for i, item in enumerate(pending):
            ts = _format_timestamp(item.timestamp) if item.timestamp else "??:??:??"
            body_preview = (item.body or "")[:60].replace("\n", " ")
            self._write_line(f"  [{i}] seq={item.seq} {ts} {item.type} from {item.source}: {body_preview}")

    def _cmd_read(self, arg: str) -> None:
        pending = [item for item in self._inbox if not item.handled]
        try:
            n = int(arg)
            item = pending[n]
        except (ValueError, IndexError):
            count = len(pending)
            self._write_line(f"Usage: read <n>  (0..{count - 1} for {count} pending items)")
            return
        self._write_line(f"--- Message [{n}] ---")
        self._write_line(f"seq:    {item.seq}")
        self._write_line(f"type:   {item.type}")
        self._write_line(f"source: {item.source}")
        self._write_line(f"body:   {item.body or '(empty)'}")
        if item.metadata:
            self._write_line(f"meta:   {item.metadata}")
        self._write_line("--- End ---")

    def _cmd_dismiss(self, arg: str) -> None:
        """Dismiss a pending inbox item (local-only, no bus event emitted)."""
        pending = [item for item in self._inbox if not item.handled]
        try:
            n = int(arg)
            item = pending[n]
        except (ValueError, IndexError):
            count = len(pending)
            self._write_line(f"Usage: dismiss <n>  (0..{count - 1} for {count} pending items)")
            return
        item.handled = True
        self._write_line(f"Message [{n}] (seq={item.seq}) dismissed.")

    def _cmd_reply(self, arg: str) -> None:
        pending = [item for item in self._inbox if not item.handled]
        try:
            n = int(arg)
            orig = pending[n]
        except (ValueError, IndexError):
            count = len(pending)
            self._write_line(f"Usage: reply <n>  (0..{count - 1} for {count} pending items)")
            return

        # AC7: validate that source is usable — do not allow broadcast or misdirection.
        if not orig.source or not orig.source.strip():
            self._write_line(f"Error: message [{n}] has no usable source; cannot reply.")
            return

        self._write_line(f"Replying to seq {orig.seq} from {orig.source} ({orig.type}).")

        # Offer preserved draft if available.
        draft_type: str | None = None
        draft_body: str | None = None
        if orig.seq in self._pending_drafts:
            draft_type, draft_body = self._pending_drafts[orig.seq]
            self._write_line(f"  (preserved draft — type={draft_type}, body: {draft_body[:60]!r})")

        default_type = draft_type or {"REVIEW_REQUEST": "APPROVE", "QUESTION": "ANSWER"}.get(orig.type, "ANSWER")
        reply_type_raw = self._prompt(f"Reply type [{default_type}]: ")
        if reply_type_raw is None:
            return
        reply_type = reply_type_raw.strip() or default_type

        if not self._validate_event_type(reply_type):
            return

        body = self._collect_body(draft=draft_body)
        if body is None:
            return

        # Destination is fixed to the original sender — not user-editable (AC3).
        dest = orig.source

        metadata: dict[str, Any] = {
            "reply_to_seq": orig.seq,
            "original_source": orig.source,
            "original_type": orig.type,
        }
        if "stage_id" in orig.metadata:
            metadata["stage_id"] = orig.metadata["stage_id"]

        if self._emit_human(reply_type, dest=dest, body=body, metadata=metadata):
            orig.handled = True
            self._pending_drafts.pop(orig.seq, None)
            self._write_line(f"Reply sent. Message [{n}] marked handled.")
        else:
            # AC9: preserve draft so the user can retry without retyping.
            self._pending_drafts[orig.seq] = (reply_type, body)
            self._write_line(
                f"Reply was not sent. Message [{n}] remains pending."
                f" Draft preserved — retry with 'reply {n}'."
            )

    def _cmd_compose(self) -> None:
        dest_raw = self._prompt("Recipients (comma/space-separated names, or '*' for broadcast): ")
        if dest_raw is None:
            return
        dest_stripped = dest_raw.strip()

        if dest_stripped == "*":
            recipients: list[str] | None = None  # explicit broadcast
        elif not dest_stripped:
            # Empty input is not broadcast; it is a validation error (FR-025 AC6).
            self._write_line("Error: no recipients specified. Enter agent names or '*' for broadcast.")
            return
        else:
            # Parse, deduplicate, and validate.
            raw_names = [n.strip() for n in re.split(r"[,\s]+", dest_stripped) if n.strip()]
            seen: set[str] = set()
            unique_names: list[str] = []
            for name in raw_names:
                if name not in seen:
                    seen.add(name)
                    unique_names.append(name)

            if not unique_names:
                self._write_line("Error: no recipients specified. Enter agent names or '*' for broadcast.")
                return

            # Validate every name against the known agent roster.
            unknown = [n for n in unique_names if n not in self._known_agents]
            if unknown:
                self._write_line(f"Error: unknown recipients: {', '.join(unknown)}. No events emitted.")
                return

            recipients = unique_names

        event_type_raw = self._prompt("Event type: ")
        if event_type_raw is None:
            return
        event_type = event_type_raw.strip()

        if not self._validate_event_type(event_type):
            return

        body = self._collect_body()
        if body is None:
            return

        if recipients is None:
            # Single broadcast event.
            if self._emit_human(event_type, dest=None, body=body, metadata=None):
                self._write_line("  -> broadcast sent")
        else:
            # One directed event per unique recipient (AC4).
            for recipient in recipients:
                if self._emit_human(event_type, dest=recipient, body=body, metadata=None):
                    self._write_line(f"  -> sent to {recipient}")
                else:
                    self._write_line(f"  -> failed to send to {recipient}")

    def _cmd_help(self) -> None:
        self._write_line("Commands:")
        self._write_line("  inbox / i         — List pending inbox messages")
        self._write_line("  read N / r N      — View full message details for pending item N")
        self._write_line("  reply N           — Reply to pending item N")
        self._write_line("  dismiss N / d N   — Dismiss pending item N (local only, no bus event)")
        self._write_line("  compose / c       — Compose and send a new message")
        self._write_line("  help / ?          — Show this help")
        self._write_line("  quit / q          — Abort the run and exit")

    def _quit(self) -> None:
        self.control.abort_requested.set()
        self._write_line("Quitting... run will abort.")

    # ------------------------------------------------------------------
    # Input helpers
    # ------------------------------------------------------------------

    def _collect_body(self, draft: str | None = None) -> str | None:
        """Prompt for a (possibly multi-line) body, terminated by a blank line.

        If ``draft`` is provided, a preserved previous body is available and the
        user may type ':use' to reuse it without retyping.
        """
        if draft is not None:
            self._write_line(f"  Previous draft: {draft[:60]!r}")
            self._write_line("Body (blank line to finish, ':cancel' to abort, ':use' to reuse draft):")
        else:
            self._write_line("Body (blank line to finish, ':cancel' to abort):")
        body_lines: list[str] = []
        while True:
            line = self._prompt("> ")
            if line is None:
                return None
            if line == ":use" and draft is not None:
                return draft
            if line == "":
                break
            body_lines.append(line)
        return "\n".join(body_lines)

    def _prompt(self, label: str) -> str | None:
        """Prompt for a single line. Returns None if cancelled, aborted, or workflow ended."""
        self._write(label)
        while True:
            if self.control.workflow_done.is_set():
                self._write_line("")
                return None
            try:
                r, _, _ = select.select([self.in_stream], [], [], self.poll_interval)
            except (OSError, ValueError):
                return None
            self._drain_queue_and_render(redraw=label)
            if r:
                try:
                    line = self.in_stream.readline()
                except OSError:
                    return None
                if line == "" or line.strip() == ":cancel":
                    return None
                return line.rstrip("\n")

    # ------------------------------------------------------------------
    # Emit and validation
    # ------------------------------------------------------------------

    def _validate_event_type(self, event_type: str) -> bool:
        if not event_type or not event_type.strip():
            self._write_line("Error: event type must be non-empty.")
            return False
        return True

    def _emit_human(
        self,
        event_type: str,
        *,
        dest: str | None,
        body: str,
        metadata: dict[str, Any] | None,
    ) -> bool:
        try:
            self.bus.emit(event_type, source="human", dest=dest, body=body, metadata=metadata)
            return True
        except BusUnavailable as exc:
            self._write_line(f"Error: failed to send event: {exc}")
            return False

    # ------------------------------------------------------------------
    # Output helpers
    # ------------------------------------------------------------------

    def _write(self, text: str) -> None:
        self.out_stream.write(text)
        self.out_stream.flush()

    def _write_line(self, text: str) -> None:
        self.out_stream.write(text + "\n")
        self.out_stream.flush()


def _format_timestamp(ts: str) -> str:
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%H:%M:%S")
    except (ValueError, AttributeError, ImportError):
        return ts[:8] if ts else "??:??:??"
