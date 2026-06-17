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
from typing import Any, Iterable


LOG = logging.getLogger(__name__)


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

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Event":
        return cls(
            seq=int(d.get("seq", 0)),
            timestamp=str(d.get("timestamp", "")),
            type=str(d.get("type", "")),
            source=str(d.get("source", "")),
            dest=d.get("dest"),
            body=d.get("body"),
            interrupt=bool(d.get("interrupt", False)),
            metadata=d.get("metadata") or {},
            scope=str(d.get("scope", "")),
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
        # wait for socket to appear
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self.socket_path.exists():
                return
            if self._server_proc.poll() is not None:
                raise BusUnavailable(
                    f"agent-bus server exited with code {self._server_proc.returncode}"
                )
            time.sleep(0.1)
        raise BusUnavailable(f"agent-bus socket did not appear at {self.socket_path}")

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
    ) -> Event:
        args = ["emit", self.scope, event_type, "--source", source]
        if dest:
            args += ["--dest", dest]
        if body is not None:
            args += ["--body", body]
        if metadata is not None:
            args += ["--metadata", json.dumps(metadata)]
        if interrupt:
            args += ["--interrupt"]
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
        timeout: float | None = None,
    ) -> Event | None:
        """Block for one matching event. Returns None on timeout."""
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

    def log(self, *, after: int = 0, timeout: float | None = 10.0) -> list[Event]:
        cp = self._run(["log", self.scope, "--after", str(after)], timeout=timeout)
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
        return events
