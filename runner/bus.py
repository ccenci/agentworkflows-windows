"""AgentBus client wrapper used by the runner.

Wraps the `agent-bus` CLI as a subprocess so the runner stays loosely coupled
from the AgentBus Python API and can target any installed version.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator


LOG = logging.getLogger(__name__)


def _as_int_list(value: Iterable[int] | int | None) -> list[int]:
    if value is None:
        return []
    if isinstance(value, int):
        return [value]
    return list(value)


def _socket_alive(path: Path, timeout: float = 0.5) -> bool:
    """Return True if a Unix socket at `path` accepts a connection."""
    import socket as _socket

    s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(str(path))
        return True
    except OSError:
        return False
    finally:
        s.close()


@dataclass(frozen=True)
class Event:
    seq: int
    timestamp: str
    type: str
    source: str
    dest: str | None
    body: str | None
    interrupt: bool
    metadata: dict[str, Any]
    scope: str
    in_reply_to: int | None = None
    idempotency_key: str | None = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Event":
        metadata = d.get("metadata") or {}
        in_reply_to = d.get("in_reply_to", metadata.get("reply_to_seq"))
        if in_reply_to is not None:
            in_reply_to = int(in_reply_to)
        return cls(
            seq=int(d.get("seq", 0)),
            timestamp=str(d.get("timestamp", "")),
            type=str(d.get("type", "")),
            source=str(d.get("source", "")),
            dest=d.get("dest"),
            body=d.get("body"),
            interrupt=bool(d.get("interrupt", False)),
            metadata=metadata,
            scope=str(d.get("scope", "")),
            in_reply_to=in_reply_to,
            idempotency_key=d.get("idempotency_key"),
        )


class BusUnavailable(RuntimeError):
    """Raised when the bus server cannot be reached."""


class BusClient:
    """Thin wrapper around the `agent-bus` CLI."""

    def __init__(self, scope: str, socket_path: Path, *, cli: str = "agent-bus") -> None:
        self.scope = scope
        self.socket_path = Path(socket_path)
        self.cli = cli
        self._server_proc: subprocess.Popen[bytes] | None = None

    def start_server(self, *, log_path: Path, storage_dir: Path | None = None) -> None:
        if self._server_proc is not None:
            return
        self.socket_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)

        # A reused run directory can leave a stale socket file from a previous
        # run. If it is not connectable it is dead — remove it so (a) we wait for
        # OUR freshly launched server rather than returning on the stale file,
        # and (b) the new server can bind. A live socket means another server is
        # already using this run directory; refuse rather than clobber it.
        if self.socket_path.exists():
            if _socket_alive(self.socket_path):
                raise BusUnavailable(
                    f"a live agent-bus server is already listening at {self.socket_path}; "
                    f"is another run using this run directory?"
                )
            self.socket_path.unlink()

        cmd = [
            self.cli, "serve",
            "--workspace", str(self.socket_path.parent),
            "--socket", str(self.socket_path),
        ]
        if storage_dir is not None:
            storage_dir.mkdir(parents=True, exist_ok=True)
            cmd += ["--storage", str(storage_dir)]
        LOG.info("starting agent-bus server: %s", " ".join(cmd))
        self._server_proc = subprocess.Popen(  # noqa: S603
            cmd,
            stdout=open(log_path, "ab"),
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        # Wait until the server is actually connectable — not merely until the
        # socket file exists. The server only binds after initializing storage,
        # and a dead socket file would otherwise let us return prematurely.
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self._server_proc.poll() is not None:
                raise BusUnavailable(
                    f"agent-bus server exited with code {self._server_proc.returncode}; "
                    f"see {log_path}"
                )
            if self.socket_path.exists() and _socket_alive(self.socket_path):
                return
            time.sleep(0.1)
        raise BusUnavailable(
            f"agent-bus server did not become reachable at {self.socket_path}; see {log_path}"
        )

    def stop_server(self) -> None:
        if self._server_proc is None:
            return
        proc = self._server_proc
        self._server_proc = None
        if proc.poll() is not None:
            return
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except ProcessLookupError:
                pass

    def _run(self, args: list[str], *, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        cmd = [self.cli, *args, "--socket", str(self.socket_path)]
        return subprocess.run(  # noqa: S603
            cmd,
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def emit(
        self,
        event_type: str,
        *,
        source: str,
        dest: str | None = None,
        body: str | None = None,
        metadata: dict[str, Any] | None = None,
        interrupt: bool = False,
        in_reply_to: int | None = None,
        idempotency_key: str | None = None,
    ) -> Event:
        args = ["emit", self.scope, event_type, "--source", source]
        payload_meta = dict(metadata or {})
        if in_reply_to is not None:
            payload_meta.setdefault("reply_to_seq", in_reply_to)
        if dest:
            args += ["--dest", dest]
        if body is not None:
            args += ["--body", body]
        if payload_meta:
            args += ["--metadata", json.dumps(payload_meta)]
        if interrupt:
            args += ["--interrupt"]
        if idempotency_key is not None:
            args += ["--idempotency-key", idempotency_key]
        cp = self._run(args)
        if cp.returncode != 0:
            raise BusUnavailable(f"emit failed: rc={cp.returncode} stderr={cp.stderr.strip()}")
        line = cp.stdout.strip().splitlines()[-1] if cp.stdout.strip() else "{}"
        data = json.loads(line)
        data.setdefault("scope", self.scope)
        return Event.from_dict(data)

    def wait(
        self,
        *,
        types: Iterable[str] | None = None,
        source: str | None = None,
        dest: str | None = None,
        after: int = 0,
        in_reply_to: Iterable[int] | int | None = None,
        timeout: float | None = None,
    ) -> Event | None:
        """Block for one matching event. Returns None on timeout."""
        reply_filters = _as_int_list(in_reply_to)
        if reply_filters:
            deadline = None if timeout is None else (time.monotonic() + timeout)
            while True:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if remaining is not None and remaining <= 0.05:
                    return None
                poll_timeout = 0.25 if remaining is None else max(0.05, min(0.25, remaining))
                try:
                    events = self.log(
                        after=after,
                        types=types,
                        source=source,
                        dest=dest,
                        in_reply_to=reply_filters,
                        timeout=poll_timeout,
                    )
                except subprocess.TimeoutExpired:
                    return None
                if events:
                    return events[0]
                time.sleep(0.05)

        args = ["wait", self.scope, "--after", str(after)]
        for t in types or []:
            args += ["--type", t]
        if source:
            args += ["--source", source]
        if dest:
            args += ["--dest", dest]
        if timeout is not None:
            args += ["--timeout", str(timeout)]
        # subprocess timeout is a hard upper bound; add some slack
        sp_timeout = (timeout + 5.0) if timeout is not None else None
        try:
            cp = self._run(args, timeout=sp_timeout)
        except subprocess.TimeoutExpired:
            return None
        if cp.returncode == 1:
            return None
        if cp.returncode != 0:
            raise BusUnavailable(f"wait failed: rc={cp.returncode} stderr={cp.stderr.strip()}")
        line = cp.stdout.strip().splitlines()[-1] if cp.stdout.strip() else "{}"
        data = json.loads(line)
        data.setdefault("scope", self.scope)
        return Event.from_dict(data)

    def log(
        self,
        *,
        after: int = 0,
        types: Iterable[str] | None = None,
        source: str | None = None,
        dest: str | None = None,
        in_reply_to: Iterable[int] | int | None = None,
        timeout: float | None = 10.0,
    ) -> list[Event]:
        args = ["log", self.scope, "--after", str(after)]
        for t in types or []:
            args += ["--type", t]
        if source:
            args += ["--source", source]
        if dest:
            args += ["--dest", dest]
        reply_filters = _as_int_list(in_reply_to)
        cp = self._run(args, timeout=timeout)
        if cp.returncode != 0:
            raise BusUnavailable(f"log failed: rc={cp.returncode} stderr={cp.stderr.strip()}")
        events: list[Event] = []
        for line in cp.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            d.setdefault("scope", self.scope)
            events.append(Event.from_dict(d))
        if reply_filters:
            allowed_replies = set(reply_filters)
            events = [ev for ev in events if ev.in_reply_to in allowed_replies]
        return events

    def find_reply(
        self,
        *,
        source: str,
        types: Iterable[str],
        in_reply_to: int,
        after: int = 0,
    ) -> Event | None:
        """Return the latest event from `source` of one of `types` replying to
        `in_reply_to`, or None. Used for structural exit checks (RL-006)."""
        allowed = set(types)
        matches = self.log(
            after=after,
            types=list(allowed),
            source=source,
            in_reply_to=in_reply_to,
        )
        for ev in reversed(matches):
            if ev.type in allowed and ev.source == source and ev.in_reply_to == in_reply_to:
                return ev
        return None

    def tail(
        self,
        *,
        after: int | None = None,
        types: Iterable[str] | None = None,
        source: str | None = None,
        dest: str | None = None,
        in_reply_to: Iterable[int] | int | None = None,
    ) -> Iterator[Event]:
        """Stream matching events as they arrive until the scope completes or the
        generator is closed. Wraps `agent-bus tail`."""
        args = [self.cli, "tail", self.scope]
        for t in types or []:
            args += ["--type", t]
        if source:
            args += ["--source", source]
        if dest:
            args += ["--dest", dest]
        for r in _as_int_list(in_reply_to):
            args += ["--in-reply-to", str(r)]
        if after is not None:
            args += ["--after", str(after)]
        args += ["--socket", str(self.socket_path)]
        proc = subprocess.Popen(  # noqa: S603
            args,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                d.setdefault("scope", self.scope)
                yield Event.from_dict(d)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
