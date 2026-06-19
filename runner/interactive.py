"""Interactive human-participation UI for workflow runs.

Provides:
- A full-screen urwid TUI (when stdout is a real TTY) with:
    Bus view  — scrollable event table; ENTER=detail, r=reply, c=compose
    Agent view — per-agent status table; ENTER=log tail

Architecture
------------
- **Event poller** (daemon thread): calls bus.log() every poll_interval
  seconds with its own cursor and enqueues events for the main thread.
- **TUI driver** (main thread): urwid MainLoop with 0.1 s alarm to drain
  the event queue and refresh the display.

This module imports only bus.py and the standard library; urwid is imported
lazily inside _run_tui().  It must not import run.py, stages.py, or agents.py.
"""

from __future__ import annotations

import enum
import logging
import os
import queue
import re
import select
import shutil
import sys
import textwrap
import threading
from dataclasses import dataclass, field
from typing import Any, Iterable, TextIO

from .bus import BusClient, BusUnavailable, Event


LOG = logging.getLogger(__name__)

_ANSI_RESET = "\033[0m"
_TYPE_COLORS: dict[str, str] = {
    "QUESTION":          "\033[33m",   # yellow
    "REVIEW_REQUEST":    "\033[34m",   # blue
    "DRAFT_READY":       "\033[34m",   # blue (review request for task stages)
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

# Bus event table column widths.
_COL_SEQ = 6
_COL_TS = 8
_COL_FROM = 12
_COL_TO = 12
_COL_TYPE = 20
_GUTTER = 1


class View(enum.Enum):
    BUS = "bus"
    AGENT = "agent"


class Mode(enum.Enum):
    LIST = "list"
    DETAIL = "detail"
    REPLY = "reply"
    COMPOSE = "compose"


class AgentMode(enum.Enum):
    LIST = "list"
    LOG_TAIL = "log_tail"


@dataclass
class AgentStatus:
    name: str
    ready: bool = False
    last_event_type: str = ""
    last_event_ts: str = ""
    last_progress: str | None = None


@dataclass
class ComposeState:
    orig: Any = None          # InboxItem | None  (None = new-message compose)
    dest: list[str] | None = None   # None = broadcast
    type: str = ""
    body_lines: list[str] = field(default_factory=list)
    current_input: str = ""
    interrupt: bool = False
    # Multi-step compose: tracks which field is being filled
    step: str = "body"        # "dest" | "type" | "body"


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
        session.run()            – main-thread TUI; blocks until workflow done or human quits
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
        agents_order: list[str] | None = None,
        liveness_provider: Any = None,
        log_reader: Any = None,
        run_dir: Any = None,
        in_stream: TextIO | None = None,
        out_stream: TextIO | None = None,
        poll_interval: float = 0.25,
        max_display_lines: int = 1000,
    ) -> None:
        self.bus = bus
        self.control = control
        self.run_id = run_id
        self._known_agents: set[str] = set(known_agents)
        self.agents_order: list[str] = agents_order if agents_order is not None else list(known_agents)
        self.liveness_provider = liveness_provider
        self.log_reader = log_reader
        self.run_dir = run_dir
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
        self._last_seen_seq_lock = threading.Lock()
        self._pending_drafts: dict[int, tuple[str, str]] = {}  # seq → (type, body)
        self._use_color: bool = self.out_stream.isatty() if hasattr(self.out_stream, "isatty") else False

        # TUI-specific state (initialised here so render_final can call _render_event safely)
        self._rows: list[Event] = []          # all events received, in order
        self._view: View = View.BUS
        self._mode: Mode = Mode.LIST
        self._agent_mode: AgentMode = AgentMode.LIST
        self._selected: int = 0
        self._agent_selected: int = 0
        self._log_stream: str = "stdout"
        self._log_scroll: int = 0
        self._log_stream_cycle: list[str] = ["stdout", "stderr", "copilot"]
        self._compose: ComposeState | None = None
        self._agent_statuses: dict[str, AgentStatus] = {
            n: AgentStatus(name=n) for n in self.agents_order
        }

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
        """Main-thread UI. Requires a TTY and runs the urwid TUI."""
        is_tty = (
            hasattr(self.out_stream, "isatty") and self.out_stream.isatty()
            and hasattr(self.in_stream, "isatty") and self.in_stream.isatty()
        )
        if not is_tty:
            raise RuntimeError("interactive session requires TTY stdin/stdout")
        self._run_tui()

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
                with self._last_seen_seq_lock:
                    self._last_seen_seq = max(self._last_seen_seq, ev.seq)
            except queue.Empty:
                break
        # Synchronous fetch for events the poller had not yet polled (e.g. terminal event).
        try:
            events = self.bus.log(after=self._last_seen_seq, timeout=10.0)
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
                events = self.bus.log(after=cursor, timeout=10.0)
                consecutive_failures = 0
                for ev in events:
                    cursor = max(cursor, ev.seq)
                    with self._last_seen_seq_lock:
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
            # Wrap body text to fit within terminal width, with indentation for continuation lines
            try:
                term_width = shutil.get_terminal_size((80, 24)).columns
            except Exception:
                term_width = 80
            indent = "  "
            wrapped = self._wrap_text(body_text, term_width - len(indent))
            for line in wrapped:
                self._write_line(f"{indent}{line}")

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

        default_type = draft_type or {"REVIEW_REQUEST": "APPROVE", "DRAFT_READY": "APPROVE", "QUESTION": "ANSWER"}.get(orig.type, "ANSWER")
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

        if self._emit_human(reply_type, dest=dest, body=body, metadata=metadata,
                            in_reply_to=orig.seq):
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
        interrupt: bool = False,
        in_reply_to: int | None = None,
    ) -> bool:
        try:
            self.bus.emit(event_type, source="human", dest=dest, body=body,
                          metadata=metadata, interrupt=interrupt,
                          in_reply_to=in_reply_to)
            return True
        except BusUnavailable as exc:
            self._write_line(f"Error: failed to send event: {exc}")
            return False

    # ------------------------------------------------------------------
    # Output helpers (REPL)
    # ------------------------------------------------------------------

    def _write(self, text: str) -> None:
        self.out_stream.write(text)
        self.out_stream.flush()

    def _write_line(self, text: str) -> None:
        self.out_stream.write(text + "\n")
        self.out_stream.flush()

    def _wrap_text(self, text: str, width: int) -> list[str]:
        """Wrap text to fit within the given width, breaking on word boundaries."""
        if width < 10:
            width = 10
        # Replace newlines with spaces for wrapping, but preserve intentional line breaks
        lines = []
        for paragraph in text.split('\n'):
            if not paragraph.strip():
                lines.append("")
            else:
                wrapped = textwrap.fill(paragraph, width=width)
                lines.extend(wrapped.split('\n'))
        return lines

    # ==================================================================
    # urwid TUI
    # ==================================================================

    def _run_tui(self) -> None:
        """Full-screen urwid TUI.  Raises if urwid is unavailable."""
        import urwid  # lazy — only imported when TTY is available

        palette = [
            ("header",   "white",          "dark blue",  "bold"),
            ("footer",   "light gray",     "dark blue"),
            ("selected", "black",          "light gray"),
            ("human",    "light magenta",  "default"),
            ("complete", "light green",    "default"),
            ("failed",   "light red",      "default"),
            ("question", "yellow",         "default"),
            ("review",   "light blue",     "default"),
            ("progress", "dark gray",      "default"),
            ("normal",   "light gray",     "default"),
            ("col_hdr",  "white,bold",     "default"),
        ]

        self._tui_header_widget = urwid.Text("", wrap="clip")
        self._tui_col_hdr_widget = urwid.Text("", wrap="clip")
        header_pile = urwid.Pile([
            urwid.AttrMap(self._tui_header_widget, "header"),
            urwid.AttrMap(self._tui_col_hdr_widget, "col_hdr"),
        ])

        self._tui_walker = urwid.SimpleFocusListWalker([urwid.Text("  (no events yet)")])
        self._tui_listbox = urwid.ListBox(self._tui_walker)

        self._tui_footer_widget = urwid.Text("", wrap="clip")
        footer = urwid.AttrMap(self._tui_footer_widget, "footer")

        self._tui_frame = urwid.Frame(
            self._tui_listbox,
            header=header_pile,
            footer=footer,
        )

        self._tui_loop = urwid.MainLoop(
            self._tui_frame,
            palette=palette,
            unhandled_input=self._tui_input,
        )
        self._tui_loop.set_alarm_in(0.1, self._tui_tick)
        self._tui_loop.run()

    def _tui_tick(self, loop: Any, _data: Any) -> None:
        """Periodic alarm: drain queue, update agent statuses, rebuild display."""
        self._tui_drain_events()
        self._tui_rebuild(loop)
        loop.set_alarm_in(0.1, self._tui_tick)

    def _tui_drain_events(self) -> None:
        """Drain the event queue into _rows and update state."""
        while True:
            try:
                ev = self._queue.get_nowait()
            except queue.Empty:
                break
            self._rows.append(ev)
            with self._last_seen_seq_lock:
                self._last_seen_seq = max(self._last_seen_seq, ev.seq)
            # Inbox
            if ev.dest == "human" and ev.seq not in self._seen_seqs:
                self._seen_seqs.add(ev.seq)
                self._inbox.append(InboxItem(
                    seq=ev.seq, type=ev.type, source=ev.source,
                    body=ev.body, metadata=ev.metadata, timestamp=ev.timestamp,
                ))
            # Agent status tracking
            src = ev.source or ""
            if src in self._agent_statuses:
                st = self._agent_statuses[src]
                st.last_event_type = ev.type
                st.last_event_ts = ev.timestamp
                if ev.type == "AGENT_READY":
                    st.ready = True
                if ev.type == "PROGRESS":
                    st.last_progress = (ev.body or "").splitlines()[0][:60]

        # Check for workflow done
        if self.control.workflow_done.is_set():
            try:
                import urwid
                raise urwid.ExitMainLoop()
            except Exception:
                pass

    def _tui_rebuild(self, loop: Any) -> None:
        """Rebuild all TUI widgets from current state."""
        import urwid
        try:
            cols, rows = loop.screen.get_cols_rows()
        except Exception:
            cols, rows = 80, 24

        # Header
        self._tui_header_widget.set_text(self._tui_header_text())
        self._tui_col_hdr_widget.set_text(self._tui_col_header_text(cols))

        # Body
        body_height = max(1, rows - 3)  # 2 header lines + 1 footer
        lines = self._tui_compute_lines(body_height, cols)
        new_widgets = [urwid.Text(l, wrap="clip") for l in lines] or [urwid.Text("  (no events yet)")]
        self._tui_walker[:] = new_widgets

        # Footer
        self._tui_footer_widget.set_text(self._tui_footer_text())

    def _tui_header_text(self) -> str:
        view_label = "[BUS]" if self._view == View.BUS else "[AGENT]"
        mode_label = ""
        if self._view == View.BUS:
            if self._mode == Mode.LIST:
                mode_label = " \u2191\u2193=nav  ENTER=detail  r=reply  c=compose  a=agents  q=quit"
            elif self._mode == Mode.DETAIL:
                mode_label = " r=reply  c=compose  Esc/q=back  a=agents"
            elif self._mode in (Mode.REPLY, Mode.COMPOSE):
                mode_label = " ENTER=add-line  blank=send  :cancel=abort  :interrupt=toggle"
        else:
            if self._agent_mode == AgentMode.LIST:
                mode_label = " \u2191\u2193=nav  ENTER=log  b=bus  q=quit"
            else:
                mode_label = " \u2191\u2193=scroll  t=cycle logs  Esc/q=back"
        return f"Agent Workflow  {view_label}{mode_label}"

    def _tui_col_header_text(self, width: int) -> str:
        if self._view == View.AGENT:
            return f"  {'NAME':<14} {'ALIVE':<6} {'READY':<6} {'LAST-TYPE':<22} {'LAST-TS':<9} STATUS"
        if self._mode in (Mode.REPLY, Mode.COMPOSE):
            return ""
        bw = self._body_col_width(width)
        return (
            f"  {'SEQ':>{_COL_SEQ}}"
            f" {'TIME':<{_COL_TS}}"
            f" {'FROM':<{_COL_FROM}}"
            f" {'TO':<{_COL_TO}}"
            f" {'TYPE':<{_COL_TYPE}}"
            f" {'BODY':<{bw}}"
        )

    def _tui_footer_text(self) -> str:
        pending = sum(1 for i in self._inbox if not i.handled)
        inbox_hint = f"  inbox:{pending}" if pending else ""
        if self._compose is not None:
            cs = self._compose
            interrupt_flag = " [INTERRUPT]" if cs.interrupt else ""
            return f" Composing → {cs.type or '?'} → {cs.dest or '*'}{interrupt_flag}  :cancel=abort  :interrupt=toggle"
        return f" run:{self.run_id}{inbox_hint}  workflow:{'done' if self.control.workflow_done.is_set() else 'running'}"

    def _body_col_width(self, width: int) -> int:
        fixed = _COL_SEQ + _COL_TS + _COL_FROM + _COL_TO + _COL_TYPE + 5 * _GUTTER + 2 + 1
        return max(10, width - fixed)

    def _tui_compute_lines(self, height: int, width: int) -> list[str]:
        if self._view == View.AGENT:
            if self._agent_mode == AgentMode.LOG_TAIL:
                return self._tui_log_tail_lines(height, width)
            return self._tui_agent_lines(height, width)
        # BUS view
        if self._mode == Mode.DETAIL:
            return self._tui_detail_lines(height, width)
        if self._mode in (Mode.REPLY, Mode.COMPOSE):
            return self._tui_split_lines(height, width)
        return self._tui_list_lines(height, width)

    # ------------------------------------------------------------------
    # BUS view renderers
    # ------------------------------------------------------------------

    def _tui_list_lines(self, height: int, width: int) -> list[str]:
        bw = self._body_col_width(width)
        lines: list[str] = []
        total = len(self._rows)
        # Keep selection in bounds
        if total > 0:
            self._selected = max(0, min(self._selected, total - 1))
        start = max(0, self._selected - height + 1)
        for idx in range(start, min(start + height, total)):
            ev = self._rows[idx]
            marker = ">" if idx == self._selected else " "
            ts = _format_timestamp(ev.timestamp)
            body_text = (ev.body or "").replace("\n", " ")
            # Graceful truncation: show ellipsis if text exceeds column width
            if len(body_text) > bw:
                body_preview = body_text[:max(3, bw - 3)] + "..."
            else:
                body_preview = body_text
            line = (
                f"{marker} {ev.seq:>{_COL_SEQ}}"
                f" {ts:<{_COL_TS}}"
                f" {(ev.source or '')[:_COL_FROM]:<{_COL_FROM}}"
                f" {(ev.dest or '*')[:_COL_TO]:<{_COL_TO}}"
                f" {ev.type[:_COL_TYPE]:<{_COL_TYPE}}"
                f" {body_preview}"
            )
            lines.append(line)
        return lines

    def _tui_detail_lines(self, height: int, width: int) -> list[str]:
        if not self._rows or self._selected >= len(self._rows):
            return ["  (no event selected)"]
        ev = self._rows[self._selected]
        ts = _format_timestamp(ev.timestamp)
        lines = [
            f"  seq:       {ev.seq}",
            f"  time:      {ts}",
            f"  type:      {ev.type}",
            f"  source:    {ev.source or '(none)'}",
            f"  dest:      {ev.dest or '(broadcast)'}",
            f"  interrupt: {ev.interrupt}",
        ]
        if ev.metadata:
            meta_str = str(ev.metadata)
            # Wrap metadata if it's long
            if len(meta_str) > width - 15:
                wrapped_meta = self._wrap_text(meta_str, width - 15)
                lines.append(f"  metadata:  {wrapped_meta[0]}")
                for mline in wrapped_meta[1:]:
                    lines.append(f"             {mline}")
            else:
                lines.append(f"  metadata:  {meta_str}")
        lines.append("")
        body = ev.body or "(empty)"
        # Wrap body text to fit within the detail view width
        body_width = width - 4
        wrapped_body = self._wrap_text(body, body_width)
        for bline in wrapped_body:
            lines.append(f"  {bline}")
        return lines[:height]

    def _tui_split_lines(self, height: int, width: int) -> list[str]:
        top_h = max(2, height // 2 - 1)
        sep = [f"  {'─' * (width - 4)}"]
        bot_h = height - top_h - len(sep)

        if self._compose and self._compose.orig is not None:
            # Reply: show original event in top pane
            orig_ev = next((e for e in self._rows if e.seq == self._compose.orig.seq), None)
            if orig_ev:
                saved_sel = self._selected
                self._selected = self._rows.index(orig_ev)
                top = self._tui_detail_lines(top_h, width)
                self._selected = saved_sel
            else:
                top = [f"  (original seq={self._compose.orig.seq} not found)"]
        else:
            top = ["  New message compose"]
        top = (top + [""] * top_h)[:top_h]
        bot = self._tui_compose_pane_lines(bot_h, width)
        return top + sep + bot

    def _tui_compose_pane_lines(self, height: int, width: int) -> list[str]:
        cs = self._compose
        if cs is None:
            return []
        interrupt_flag = "ON" if cs.interrupt else "OFF"
        header_line = (
            f"  TO: {', '.join(cs.dest) if cs.dest else '*'}  "
            f"TYPE: {cs.type or '?'}  interrupt:{interrupt_flag}"
        )
        lines = [header_line, ""]
        if cs.step == "dest":
            lines.append("  Enter recipients. Use '*' for broadcast.")
        elif cs.step == "type":
            lines.append("  Enter message type. Blank line keeps the current type.")
        for bl in cs.body_lines:
            lines.append(f"  {bl}")
        lines.append(f"  > {cs.current_input}\u2588")  # cursor block
        if cs.step == "dest":
            lines.append("  (Enter = set recipients  :cancel = abort  :interrupt = toggle)")
        elif cs.step == "type":
            lines.append("  (Enter = accept type  :cancel = abort  :interrupt = toggle)")
        else:
            lines.append("  (blank line = send  :cancel = abort  :interrupt = toggle)")
        return (lines + [""] * height)[:height]

    # ------------------------------------------------------------------
    # AGENT view renderers
    # ------------------------------------------------------------------

    def _tui_agent_lines(self, height: int, width: int) -> list[str]:
        total = len(self.agents_order)
        if total > 0:
            self._agent_selected = max(0, min(self._agent_selected, total - 1))

        # Sample liveness
        liveness: dict[str, bool | None] = {}
        if self.liveness_provider:
            try:
                liveness = self.liveness_provider()
            except Exception:
                pass

        lines: list[str] = []
        for idx, name in enumerate(self.agents_order):
            if len(lines) >= height:
                break
            st = self._agent_statuses.get(name, AgentStatus(name=name))
            alive_val = liveness.get(name)
            alive_str = "yes" if alive_val is True else ("no" if alive_val is False else "?")
            ready_str = "yes" if st.ready else "no"
            ts_str = _format_timestamp(st.last_event_ts) if st.last_event_ts else "--:--:--"
            status_str = (st.last_progress or st.last_event_type or "")[:30]
            marker = ">" if idx == self._agent_selected else " "
            lines.append(
                f"{marker} {name[:14]:<14} {alive_str:<6} {ready_str:<6}"
                f" {st.last_event_type[:22]:<22} {ts_str:<9} {status_str}"
            )
        return lines or ["  (no agents declared)"]

    def _tui_log_tail_lines(self, height: int, width: int) -> list[str]:
        if not self.agents_order:
            return ["  (no agents)"]
        if self._agent_selected >= len(self.agents_order):
            self._agent_selected = 0
        name = self.agents_order[self._agent_selected]
        if self.log_reader:
            try:
                all_lines = self.log_reader(name, self._log_stream)
            except Exception:
                all_lines = []
        else:
            all_lines = []
        if not all_lines:
            return [f"  (no {self._log_stream} log yet for {name})"]
        # apply scroll; negative scroll = from end
        total = len(all_lines)
        start = max(0, total - height - self._log_scroll)
        visible = all_lines[start: start + height]
        header = [f"  --- {name} / {self._log_stream} (lines {start+1}-{start+len(visible)}/{total}) ---"]
        return (header + [f"  {l}" for l in visible])[:height]

    # ------------------------------------------------------------------
    # TUI key handling
    # ------------------------------------------------------------------

    def _tui_input(self, key: str) -> None:
        """urwid unhandled_input callback."""
        import urwid

        # Workflow already done — any key exits
        if self.control.workflow_done.is_set():
            raise urwid.ExitMainLoop()

        # If in compose mode, route all input there first
        if self._compose is not None:
            self._tui_compose_key(key)
            return

        # Global view switches (only when not composing)
        if key == "b":
            self._view = View.BUS
            self._mode = Mode.LIST
            return
        if key == "a":
            self._view = View.AGENT
            self._agent_mode = AgentMode.LIST
            return

        if self._view == View.BUS:
            self._tui_bus_key(key)
        else:
            self._tui_agent_key(key)

    def _tui_bus_key(self, key: str) -> None:
        import urwid
        if self._mode == Mode.LIST:
            if key in ("up", "k"):
                self._selected = max(0, self._selected - 1)
            elif key in ("down", "j"):
                self._selected = min(max(0, len(self._rows) - 1), self._selected + 1)
            elif key in ("enter", " ") and self._rows:
                self._mode = Mode.DETAIL
            elif key == "r":
                self._tui_start_reply()
            elif key == "c":
                self._tui_start_compose()
            elif key in ("q", "Q"):
                self._quit_tui()
        elif self._mode == Mode.DETAIL:
            if key in ("q", "Q", "esc"):
                self._mode = Mode.LIST
            elif key == "r":
                self._tui_start_reply()
            elif key == "c":
                self._tui_start_compose()
        # REPLY / COMPOSE handled by compose key handler above

    def _tui_agent_key(self, key: str) -> None:
        import urwid
        if self._agent_mode == AgentMode.LIST:
            if key in ("up", "k"):
                self._agent_selected = max(0, self._agent_selected - 1)
            elif key in ("down", "j"):
                self._agent_selected = min(
                    max(0, len(self.agents_order) - 1), self._agent_selected + 1
                )
            elif key in ("enter", "l") and self.agents_order:
                self._agent_mode = AgentMode.LOG_TAIL
                self._log_scroll = 0
            elif key == "t":
                idx = self._log_stream_cycle.index(self._log_stream)
                self._log_stream = self._log_stream_cycle[(idx + 1) % len(self._log_stream_cycle)]
            elif key in ("q", "Q"):
                self._quit_tui()
        elif self._agent_mode == AgentMode.LOG_TAIL:
            if key in ("up", "k"):
                self._log_scroll += 1
            elif key in ("down", "j"):
                self._log_scroll = max(0, self._log_scroll - 1)
            elif key == "t":
                idx = self._log_stream_cycle.index(self._log_stream)
                self._log_stream = self._log_stream_cycle[(idx + 1) % len(self._log_stream_cycle)]
                self._log_scroll = 0
            elif key in ("q", "Q", "esc"):
                self._agent_mode = AgentMode.LIST

    def _tui_compose_key(self, key: str) -> None:
        """Handle a key while compose mode is active."""
        import urwid
        cs = self._compose
        if cs is None:
            return

        if key == "enter":
            line = cs.current_input
            cs.current_input = ""
            if line == ":cancel":
                self._compose = None
                self._mode = Mode.LIST if self._view == View.BUS else self._mode
                return
            if line == ":interrupt":
                cs.interrupt = not cs.interrupt
                return
            if line == "" and cs.step == "body":
                # Blank line = submit
                self._tui_submit_compose()
                return
            if cs.step == "dest":
                self._tui_compose_set_dest(line)
            elif cs.step == "type":
                cs.type = line.strip() or cs.type
                cs.step = "body"
            else:
                cs.body_lines.append(line)
        elif key == "backspace":
            cs.current_input = cs.current_input[:-1]
        elif key == "esc":
            self._compose = None
            self._mode = Mode.LIST
        elif isinstance(key, str) and len(key) == 1:
            cs.current_input += key

    def _tui_compose_set_dest(self, raw: str) -> None:
        cs = self._compose
        if cs is None:
            return
        raw = raw.strip()
        if raw == "*":
            cs.dest = None
            cs.step = "type"
        elif raw:
            names = [n.strip() for n in re.split(r"[,\s]+", raw) if n.strip()]
            unknown = [n for n in names if n not in self._known_agents]
            if unknown:
                # put error in body_lines as a visual notice, stay on dest step
                cs.body_lines.insert(0, f"[unknown: {', '.join(unknown)}]")
                return
            cs.dest = names
            cs.step = "type"
        # else blank → stay on dest step

    def _tui_start_reply(self) -> None:
        """Enter REPLY mode for the currently selected inbox-matched or any event."""
        pending = [i for i in self._inbox if not i.handled]
        if not pending:
            return
        # Try to pick the inbox item matching the selected row
        orig = pending[0]
        if self._rows and self._selected < len(self._rows):
            sel_seq = self._rows[self._selected].seq
            for item in pending:
                if item.seq == sel_seq:
                    orig = item
                    break
        if not orig.source:
            return
        default_type = {"REVIEW_REQUEST": "APPROVE", "DRAFT_READY": "APPROVE", "QUESTION": "ANSWER"}.get(orig.type, "ANSWER")
        self._compose = ComposeState(
            orig=orig, dest=[orig.source], type=default_type, step="type"
        )
        # Restore draft if available
        if orig.seq in self._pending_drafts:
            draft_type, draft_body = self._pending_drafts[orig.seq]
            self._compose.type = draft_type
            self._compose.body_lines = draft_body.splitlines()
            self._compose.step = "body"
        self._mode = Mode.REPLY

    def _tui_start_compose(self) -> None:
        """Enter COMPOSE (new message) mode."""
        self._compose = ComposeState(step="dest")
        self._mode = Mode.COMPOSE

    def _tui_submit_compose(self) -> None:
        """Submit the current compose buffer to the bus."""
        cs = self._compose
        if cs is None:
            return
        body = "\n".join(cs.body_lines)
        meta: dict[str, Any] | None = None
        if cs.orig is not None:
            meta = {
                "reply_to_seq": cs.orig.seq,
                "original_source": cs.orig.source,
                "original_type": cs.orig.type,
            }
            if "stage_id" in cs.orig.metadata:
                meta["stage_id"] = cs.orig.metadata["stage_id"]

        if cs.dest is None:
            # broadcast
            ok = self._emit_human(cs.type, dest=None, body=body, metadata=meta,
                                  interrupt=cs.interrupt,
                                  in_reply_to=cs.orig.seq if cs.orig is not None else None)
        else:
            ok = all(
                self._emit_human(cs.type, dest=d, body=body, metadata=meta,
                                 interrupt=cs.interrupt,
                                 in_reply_to=cs.orig.seq if cs.orig is not None else None)
                for d in cs.dest
            )

        if ok:
            if cs.orig is not None:
                cs.orig.handled = True
                self._pending_drafts.pop(cs.orig.seq, None)
                # Return to detail view of the original event
                for i, ev in enumerate(self._rows):
                    if ev.seq == cs.orig.seq:
                        self._selected = i
                        break
                self._mode = Mode.DETAIL
            else:
                self._mode = Mode.LIST
            self._compose = None
        else:
            if cs.orig is not None:
                self._pending_drafts[cs.orig.seq] = (cs.type, "\n".join(cs.body_lines))

    def _quit_tui(self) -> None:
        import urwid
        self.control.abort_requested.set()
        raise urwid.ExitMainLoop()


def _format_timestamp(ts: str) -> str:
    try:
        from datetime import datetime
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%H:%M:%S")
    except (ValueError, AttributeError, ImportError):
        return ts[:8] if ts else "??:??:??"
