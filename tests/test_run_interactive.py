"""Tests for interactive-mode activation and related run.py helpers."""

from __future__ import annotations

import textwrap
import threading
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from runner.run import RunControl, _as_bool


# ---------------------------------------------------------------------------
# _as_bool
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("value,expected", [
    (True,    True),
    (False,   False),
    (1,       True),
    (0,       False),
    ("true",  True),
    ("True",  True),
    ("TRUE",  True),
    ("1",     True),
    ("yes",   True),
    ("on",    True),
    ("false", False),
    ("False", False),
    ("0",     False),
    ("no",    False),
    ("off",   False),
    ("",      False),
    (None,    False),
    ([],      False),
])
def test_as_bool(value, expected):
    assert _as_bool(value) == expected


# ---------------------------------------------------------------------------
# RunControl
# ---------------------------------------------------------------------------

def test_run_control_has_expected_attributes():
    ctrl = RunControl(
        workflow_done=threading.Event(),
        abort_requested=threading.Event(),
    )
    assert not ctrl.workflow_done.is_set()
    assert not ctrl.abort_requested.is_set()
    assert isinstance(ctrl.outcome, dict)


def test_run_control_events_are_settable():
    ctrl = RunControl(
        workflow_done=threading.Event(),
        abort_requested=threading.Event(),
    )
    ctrl.workflow_done.set()
    ctrl.abort_requested.set()
    assert ctrl.workflow_done.is_set()
    assert ctrl.abort_requested.is_set()


# ---------------------------------------------------------------------------
# Interactive mode activation via execute()
# ---------------------------------------------------------------------------

MINIMAL_WORKFLOW = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: test-interactive
agents:
  - name: worker
    role: engineer
    model:
      name: dummy
stages:
  - id: only
    instructions:
      worker: prompts/worker.md
"""


def _write_workflow(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "workflow.yaml"
    p.write_text(textwrap.dedent(body), encoding="utf-8")
    return p


def test_interactive_resolved_from_cli_flag_overrides_missing_input(tmp_path):
    """--interactive flag should make interactive_enabled=True and inputs['interactive']=True."""
    from runner.run import _as_bool, RunControl
    import runner.run as run_module

    # We'll intercept the inputs normalization to inspect the resolved value
    resolved_inputs: dict = {}

    original_normalize = run_module.normalize_inputs

    def capturing_normalize(wf, raw):
        result = original_normalize(wf, raw)
        return result

    # Patch at the execute level by inspecting via patched BusClient
    # Simple approach: use the TTY check as a sentinel — it only runs when interactive_enabled=True
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    # The TTY check will reject interactive mode in test (no TTY),
    # but we can verify it was reached — meaning interactive_enabled=True was computed.
    with patch("sys.stdin") as mock_stdin, patch("sys.stdout") as mock_stdout:
        mock_stdin.isatty.return_value = False
        mock_stdout.isatty.return_value = False

        from runner.run import execute
        result = execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=True,  # CLI flag set
        )

    # TTY check fires → result.ok=False with the TTY reason
    assert not result.ok
    assert "TTY" in result.reason


def test_interactive_not_enabled_by_default_no_tty_check(tmp_path):
    """Without --interactive and no input, no TTY check occurs."""
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    # Patch bus to avoid real process
    with patch("runner.run.BusClient") as MockBus, \
         patch("runner.run.AgentManager") as MockMgr:
        mock_bus = MagicMock()
        MockBus.return_value = mock_bus
        mock_mgr = MagicMock()
        MockMgr.return_value = mock_mgr
        mock_bus.start_server.return_value = None
        mock_bus.emit.return_value = SimpleNamespace(seq=1)
        mock_bus.wait.return_value = None  # timeout → agents never ready → TimeoutError

        from runner.run import execute
        result = execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=False,
        )

    # No TTY error — the run fails for a different reason (timeout or similar)
    assert "TTY" not in (result.reason or "")


def test_interactive_resolved_from_workflow_input(tmp_path):
    """interactive=true in workflow inputs should activate interactive mode."""
    import yaml as _yaml
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    # Write inputs file with interactive=true
    inputs_path = tmp_path / "inputs.yaml"
    inputs_path.write_text(_yaml.dump({"interactive": True}), encoding="utf-8")

    with patch("sys.stdin") as mock_stdin, patch("sys.stdout") as mock_stdout:
        mock_stdin.isatty.return_value = False
        mock_stdout.isatty.return_value = False

        from runner.run import execute
        result = execute(
            workflow_path=wf_path,
            inputs_path=inputs_path,
            run_dir=run_dir,
            interactive=False,  # CLI flag NOT set
        )

    # TTY check fires → means interactive_enabled was True
    assert not result.ok
    assert "TTY" in result.reason


def test_interactive_false_in_inputs_can_be_overridden_by_cli_flag(tmp_path):
    """--interactive CLI flag wins even when input says interactive: false."""
    import yaml as _yaml
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    inputs_path = tmp_path / "inputs.yaml"
    inputs_path.write_text(_yaml.dump({"interactive": False}), encoding="utf-8")

    with patch("sys.stdin") as mock_stdin, patch("sys.stdout") as mock_stdout:
        mock_stdin.isatty.return_value = False
        mock_stdout.isatty.return_value = False

        from runner.run import execute
        result = execute(
            workflow_path=wf_path,
            inputs_path=inputs_path,
            run_dir=run_dir,
            interactive=True,  # CLI flag overrides
        )

    assert "TTY" in result.reason  # reached the TTY check → interactive_enabled=True


def test_tty_check_fails_non_tty_stdin(tmp_path):
    """Interactive mode with non-TTY stdin returns a clear error before starting agents."""
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    with patch("sys.stdin") as mock_stdin, patch("sys.stdout") as mock_stdout:
        mock_stdin.isatty.return_value = False
        mock_stdout.isatty.return_value = True

        from runner.run import execute
        result = execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=True,
        )

    assert not result.ok
    assert "TTY" in result.reason
    assert "interactive" in result.reason.lower()


def test_tty_check_fails_non_tty_stdout(tmp_path):
    """Interactive mode with non-TTY stdout returns a clear error."""
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    with patch("sys.stdin") as mock_stdin, patch("sys.stdout") as mock_stdout:
        mock_stdin.isatty.return_value = True
        mock_stdout.isatty.return_value = False

        from runner.run import execute
        result = execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=True,
        )

    assert not result.ok
    assert "TTY" in result.reason


def test_human_not_in_agent_ready_quorum(tmp_path):
    """The AGENT_READY quorum is built only from declared workflow agents — never 'human'."""
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)

    from runner.workflow import load_workflow
    wf = load_workflow(wf_path)
    agent_names = {a.name for a in wf.agents}

    assert "human" not in agent_names
    assert "worker" in agent_names


def test_normalized_inputs_include_resolved_interactive_value(tmp_path):
    """inputs['interactive'] reflects the resolved value so agents see it consistently."""
    import json
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    with patch("sys.stdin") as mock_stdin, patch("sys.stdout") as mock_stdout:
        mock_stdin.isatty.return_value = False
        mock_stdout.isatty.return_value = False

        from runner.run import execute
        result = execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=True,
        )

    normalized = json.loads((run_dir / "inputs.normalized.json").read_text())
    assert normalized.get("interactive") is True


def test_non_interactive_run_normalized_inputs_have_interactive_false(tmp_path):
    """In non-interactive mode, inputs['interactive'] is False."""
    import json
    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    run_dir = tmp_path / "run"

    with patch("runner.run.BusClient") as MockBus, \
         patch("runner.run.AgentManager") as MockMgr:
        mock_bus = MagicMock()
        MockBus.return_value = mock_bus
        MockMgr.return_value = MagicMock()
        mock_bus.start_server.return_value = None
        mock_bus.emit.return_value = SimpleNamespace(seq=1)
        mock_bus.wait.return_value = None

        from runner.run import execute
        execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=False,
        )

    normalized = json.loads((run_dir / "inputs.normalized.json").read_text())
    assert normalized.get("interactive") is False


# ---------------------------------------------------------------------------
# StageRunner cooperative abort
# ---------------------------------------------------------------------------

def test_stage_runner_aborts_when_abort_requested(tmp_path):
    """StageRunner.run() returns failed result when control.abort_requested is set."""
    from unittest.mock import MagicMock
    from runner.stages import StageRunner
    from runner.workflow import load_workflow

    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    wf = load_workflow(wf_path)
    stage = wf.stages[0]

    bus = MagicMock()
    bus.emit.return_value = SimpleNamespace(seq=1)
    # wait returns None repeatedly (no events)
    bus.wait.return_value = None

    control = RunControl(
        workflow_done=threading.Event(),
        abort_requested=threading.Event(),
    )
    control.abort_requested.set()  # abort BEFORE run starts

    runner = StageRunner(run_dir=tmp_path, bus=bus)

    # Need a prompt file to exist for render_instructions
    prompt_dir = tmp_path / "prompts"
    prompt_dir.mkdir()
    (prompt_dir / "worker.md").write_text("Do something.", encoding="utf-8")
    (wf_path.parent / "prompts").mkdir(exist_ok=True)
    (wf_path.parent / "prompts" / "worker.md").write_text("Do something.", encoding="utf-8")

    result, _ = runner.run(
        workflow=wf,
        stage=stage,
        inputs={},
        cursor_after=0,
        wait_slice_seconds=1.0,
        control=control,
    )

    assert not result.ok
    assert "aborted" in result.reason.lower()


def test_stage_runner_aborts_after_wait_when_abort_requested(tmp_path):
    """Abort is also checked after each wait() returns."""
    from runner.stages import StageRunner
    from runner.workflow import load_workflow

    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    (wf_path.parent / "prompts").mkdir(exist_ok=True)
    (wf_path.parent / "prompts" / "worker.md").write_text("Do something.", encoding="utf-8")
    wf = load_workflow(wf_path)
    stage = wf.stages[0]

    control = RunControl(
        workflow_done=threading.Event(),
        abort_requested=threading.Event(),
    )

    call_count = [0]

    def wait_side_effect(**kwargs):
        call_count[0] += 1
        if call_count[0] >= 2:
            control.abort_requested.set()
        return None

    bus = MagicMock()
    bus.emit.return_value = SimpleNamespace(seq=1)
    bus.wait.side_effect = wait_side_effect

    runner = StageRunner(run_dir=tmp_path, bus=bus)
    result, _ = runner.run(
        workflow=wf,
        stage=stage,
        inputs={},
        cursor_after=0,
        wait_slice_seconds=0.01,
        control=control,
    )

    assert not result.ok
    assert "aborted" in result.reason.lower()



# ---------------------------------------------------------------------------
# Interactive mode: no AGENT_READY timeout
# ---------------------------------------------------------------------------

def test_interactive_mode_does_not_fail_on_agent_ready_timeout(tmp_path):
    """In interactive mode the AGENT_READY gate must not timeout;
    only abort ends it when agents never become ready."""
    from runner.run import execute

    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    (wf_path.parent / "prompts").mkdir(exist_ok=True)
    (wf_path.parent / "prompts" / "worker.md").write_text("Do something.", encoding="utf-8")
    run_dir = tmp_path / "run"

    # InteractiveSession is a local import inside _orchestrate; patch at source module.
    # sys.stdin/stdout must report isatty()=True to pass the TTY pre-check.
    captured_control: list = [None]

    with patch("runner.run.BusClient") as MockBus, \
         patch("runner.run.AgentManager") as MockMgr, \
         patch("runner.interactive.InteractiveSession") as MockSession, \
         patch("sys.stdin") as mock_stdin, \
         patch("sys.stdout") as mock_stdout:

        mock_stdin.isatty.return_value = True
        mock_stdout.isatty.return_value = True

        mock_bus = MagicMock()
        MockBus.return_value = mock_bus
        mock_bus.start_server.return_value = None
        ev_ready = SimpleNamespace(seq=1)
        mock_bus.emit.return_value = ev_ready

        mock_mgr = MagicMock()
        MockMgr.return_value = mock_mgr
        mock_mgr.agents.return_value = {}

        # bus.wait always returns None — agents never send AGENT_READY
        mock_bus.wait.return_value = None

        mock_session = MagicMock()

        def _make_session(*args, **kwargs):
            captured_control[0] = kwargs.get("control")
            return mock_session

        MockSession.side_effect = _make_session

        def _session_run():
            # Simulate the human quitting — signal abort so _orchestrate() exits
            if captured_control[0] is not None:
                captured_control[0].abort_requested.set()

        mock_session.run.side_effect = _session_run

        result = execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=True,
        )

    # Must not fail with a TimeoutError even though agents never reported ready
    assert "TimeoutError" not in (result.reason or "")


def test_interactive_mode_stage_run_uses_deadline_disabled(tmp_path):
    """In interactive mode, StageRunner.run must receive deadline_enabled=False."""
    from runner.run import execute
    from runner.stages import StageRunner

    wf_path = _write_workflow(tmp_path, MINIMAL_WORKFLOW)
    (wf_path.parent / "prompts").mkdir(exist_ok=True)
    (wf_path.parent / "prompts" / "worker.md").write_text("Do something.", encoding="utf-8")
    run_dir = tmp_path / "run2"

    stage_run_kwargs: list[dict] = []

    def capturing_run(self, **kwargs):
        stage_run_kwargs.append(dict(kwargs))
        # Return a successful result so _orchestrate() exits cleanly
        from types import SimpleNamespace as NS
        return NS(ok=True, reason="ok", events_seen=[]), kwargs.get("cursor_after", 0) + 1

    with patch("runner.run.BusClient") as MockBus, \
         patch("runner.run.AgentManager") as MockMgr, \
         patch("runner.interactive.InteractiveSession") as MockSession, \
         patch("sys.stdin") as mock_stdin, \
         patch("sys.stdout") as mock_stdout, \
         patch.object(StageRunner, "run", capturing_run):

        mock_stdin.isatty.return_value = True
        mock_stdout.isatty.return_value = True

        mock_bus = MagicMock()
        MockBus.return_value = mock_bus
        mock_bus.start_server.return_value = None
        ev = SimpleNamespace(seq=1)
        mock_bus.emit.return_value = ev

        mock_mgr = MagicMock()
        MockMgr.return_value = mock_mgr
        mock_mgr.agents.return_value = {}
        mock_mgr.liveness_failures.return_value = []

        ready_ev = SimpleNamespace(
            seq=2, type="AGENT_READY", source="worker",
            dest=None, body="", interrupt=False, metadata={}, timestamp=""
        )
        call_count = [0]

        def wait_side_effect(**kwargs):
            call_count[0] += 1
            # Return AGENT_READY on the first call so the ready gate is satisfied
            if call_count[0] == 1:
                return ready_ev
            return None

        mock_bus.wait.side_effect = wait_side_effect

        mock_session = MagicMock()
        MockSession.return_value = mock_session
        mock_session.run.return_value = None

        execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            interactive=True,
        )

    # At least one StageRunner.run call must have deadline_enabled=False
    deadline_values = [kw.get("deadline_enabled") for kw in stage_run_kwargs]
    assert False in deadline_values, f"Expected deadline_enabled=False, got {stage_run_kwargs}"


# ---------------------------------------------------------------------------
# TP-027.8/TP-027.9: Real threaded interactive console path for human approver
# ---------------------------------------------------------------------------
# These tests drive a real InteractiveSession (REPL path, non-TTY) via OS pipes
# while running _orchestrate_tasks() on a worker thread, exactly as execute()
# does in interactive mode. They verify:
#   TP-027.8: DRAFT_READY surfaced in console; APPROVE via REPL closes the loop
#             with preserved in_reply_to correlation.
#   TP-027.9: COMMENT via REPL triggers re-draft; APPROVE on new DRAFT_READY
#             converges; both verdicts carry correct in_reply_to.

import io
import json
import os
import select
import shutil
import time


TASK_WORKFLOW_HUMAN = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: hw-interactive
agents:
  - name: po
    model: {name: dummy}
stages:
  - id: req
    tasks:
      - agent: po
        type: producer
        artifact: stages/req/outputs/req.md
        approvals: [human]
        dod:
          - kind: file
            path: stages/req/outputs/req.md
            min_bytes: 5
"""

pytestmark_bus = pytest.mark.skipif(
    shutil.which("agent-bus") is None, reason="agent-bus CLI not installed"
)


class _ConsoleTester:
    """Drives a real InteractiveSession REPL through OS pipes.

    The session writes to out_w_fd (test reads via _read_until_pattern).
    The test writes to in_w (session reads via its in_stream).

    Output is accumulated in a background thread using raw os.read on the
    write-end's matching read-fd, avoiding Python TextIOWrapper buffering
    artefacts on the read side.
    """

    def __init__(self):
        self.in_r_fd, self.in_w_fd = os.pipe()
        self.out_r_fd, self.out_w_fd = os.pipe()

        # Session receives these as in_stream / out_stream
        self.in_r = os.fdopen(self.in_r_fd, "r", buffering=1)
        self.out_w = os.fdopen(self.out_w_fd, "w", buffering=1)

        # Test writes to in_w; reads from out_r_fd via raw os.read (no Python buffer)
        self.in_w = os.fdopen(self.in_w_fd, "w", buffering=1)

        self._output = ""
        self._output_lock = threading.Lock()
        self._output_cond = threading.Condition(self._output_lock)
        self._reader = threading.Thread(target=self._read_output, daemon=True, name="pipe-reader")
        self._reader.start()

    def _read_output(self):
        while True:
            try:
                r, _, _ = select.select([self.out_r_fd], [], [], 1.0)
                if r:
                    chunk = os.read(self.out_r_fd, 4096)
                    if not chunk:
                        break
                    text = chunk.decode("utf-8", errors="replace")
                    with self._output_cond:
                        self._output += text
                        self._output_cond.notify_all()
            except OSError:
                break

    def wait_for(self, pattern: str, timeout: float = 10.0) -> bool:
        """Block until pattern appears in accumulated output or timeout."""
        deadline = time.monotonic() + timeout
        with self._output_cond:
            while pattern not in self._output:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._output_cond.wait(timeout=min(remaining, 0.5))
            return True

    def send(self, text: str, delay_after: float = 0.0) -> None:
        """Write text to session input pipe."""
        self.in_w.write(text)
        self.in_w.flush()
        if delay_after:
            time.sleep(delay_after)

    def close_all(self):
        for f in (self.in_w, self.out_w):
            try:
                f.close()
            except OSError:
                pass
        for fd in (self.out_r_fd,):
            try:
                os.close(fd)
            except OSError:
                pass


def _run_execute_with_fake_agents(wf_path, run_dir, artifact_path, invoke_fn):
    """Call execute() with mocked AgentManager using real bus and pipe streams.

    Returns (result, console_tester). The caller must call console_tester.close_all()
    and join the execute thread before inspecting results.
    """
    from runner.run import execute

    console = _ConsoleTester()
    result_container: dict = {}
    execute_error: list = []

    def run_execute():
        try:
            with patch("runner.run.AgentManager") as MockMgr:
                mgr = MagicMock()
                MockMgr.return_value = mgr
                mgr.register_all.return_value = None
                mgr.shutdown.return_value = None
                mgr.liveness_failures.return_value = []
                mgr.invoke_once.side_effect = invoke_fn
                result_container["result"] = execute(
                    workflow_path=wf_path,
                    inputs_path=None,
                    run_dir=run_dir,
                    interactive=True,
                    in_stream=console.in_r,
                    out_stream=console.out_w,
                )
        except Exception as exc:
            execute_error.append(exc)
        finally:
            try:
                console.out_w.close()
            except OSError:
                pass

    exec_thread = threading.Thread(target=run_execute, daemon=False, name="execute")
    exec_thread.start()
    return result_container, execute_error, console, exec_thread


def _read_events_log(run_dir) -> list[dict]:
    """Read events from the agent-bus storage JSONL file for this run."""
    storage_dir = run_dir / "bus" / "storage"
    jsonl_files = list(storage_dir.glob("*.jsonl"))
    assert jsonl_files, f"No events JSONL found in {storage_dir}"
    events = []
    for f in jsonl_files:
        events.extend(json.loads(line) for line in f.read_text().splitlines() if line.strip())
    return events


@pytestmark_bus
def test_interactive_console_approve_draft_ready(tmp_path):
    """TP-027.8: Real InteractiveSession surfaces DRAFT_READY in console; human APPROVE
    via REPL closes the review loop with preserved in_reply_to correlation."""
    wf_path = _write_workflow(tmp_path, TASK_WORKFLOW_HUMAN)
    run_dir = tmp_path / "run"
    artifact = run_dir / "stages" / "req" / "outputs" / "req.md"

    def fake_invoke(agent, prompt):
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("Requirements content.", encoding="utf-8")
        return 0

    result_container, execute_error, console, exec_thread = _run_execute_with_fake_agents(
        wf_path, run_dir, artifact, fake_invoke
    )

    try:
        # Wait for DRAFT_READY inbox notification to appear in console output.
        assert console.wait_for("[inbox]", timeout=15.0), (
            "DRAFT_READY not surfaced in console.\n" + console._output
        )

        # Send: reply 0 → wait for prompt → accept APPROVE default → wait → end body
        console.send("reply 0\n", delay_after=0.5)
        assert console.wait_for("Reply type", timeout=5.0), "Reply type prompt not seen"
        console.send("\n", delay_after=0.5)     # accept APPROVE default
        assert console.wait_for("Body (blank", timeout=5.0), "Body prompt not seen"
        console.send("\n", delay_after=0.5)     # blank line → end body
    finally:
        exec_thread.join(timeout=20.0)
        console.close_all()

    assert not execute_error, f"execute raised: {execute_error[0]}"
    result = result_container.get("result")
    assert result is not None, "execute did not return"
    assert result.ok, result.reason

    events = _read_events_log(run_dir)
    drafts = [e for e in events if e.get("type") == "DRAFT_READY" and e.get("dest") == "human"]
    approves = [e for e in events if e.get("type") == "APPROVE" and e.get("source") == "human"]
    assert drafts, "No DRAFT_READY to human in bus log"
    assert approves, "No APPROVE from human in bus log"
    # Correlation: APPROVE.in_reply_to must match the DRAFT_READY seq.
    assert approves[0].get("in_reply_to") == drafts[0]["seq"], (
        f"APPROVE in_reply_to={approves[0].get('in_reply_to')} != "
        f"DRAFT_READY seq={drafts[0]['seq']}"
    )


@pytestmark_bus
def test_interactive_console_comment_then_approve(tmp_path):
    """TP-027.9: Human COMMENT triggers re-draft; APPROVE on new DRAFT_READY converges.
    Verifies in_reply_to correlation for both verdicts."""
    wf_path = _write_workflow(tmp_path, TASK_WORKFLOW_HUMAN)
    run_dir = tmp_path / "run"
    artifact = run_dir / "stages" / "req" / "outputs" / "req.md"
    invoke_count = [0]

    def fake_invoke(agent, prompt):
        invoke_count[0] += 1
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text(f"Draft {invoke_count[0]}.", encoding="utf-8")
        return 0

    result_container, execute_error, console, exec_thread = _run_execute_with_fake_agents(
        wf_path, run_dir, artifact, fake_invoke
    )

    try:
        # Round 1: COMMENT
        assert console.wait_for("[inbox]", timeout=15.0), (
            "First DRAFT_READY not surfaced.\n" + console._output
        )
        # Track how much output we've seen so far, for second round detection.
        with console._output_cond:
            seen_before_round2 = len(console._output)

        console.send("reply 0\n", delay_after=0.5)
        assert console.wait_for("Reply type", timeout=5.0), "Reply type prompt not seen (R1)"
        console.send("COMMENT\n", delay_after=0.5)
        assert console.wait_for("Body (blank", timeout=5.0), "Body prompt not seen (R1)"
        console.send("needs more detail\n", delay_after=0.5)
        console.send("\n", delay_after=0.5)         # end body

        # Round 2: wait for a SECOND [inbox] notification (re-draft)
        def second_inbox_seen() -> bool:
            with console._output_cond:
                return console._output.count("[inbox]") >= 2

        deadline = time.monotonic() + 15.0
        while not second_inbox_seen() and time.monotonic() < deadline:
            with console._output_cond:
                console._output_cond.wait(timeout=0.5)
        assert second_inbox_seen(), (
            "Second DRAFT_READY not surfaced after COMMENT.\n" + console._output
        )

        console.send("reply 0\n", delay_after=0.5)
        assert console.wait_for("Reply type", timeout=5.0), "Reply type prompt not seen (R2)"
        console.send("\n", delay_after=0.5)         # accept APPROVE default
        assert console.wait_for("Body (blank", timeout=5.0), "Body prompt not seen (R2)"
        console.send("\n", delay_after=0.5)         # end body
    finally:
        exec_thread.join(timeout=20.0)
        console.close_all()

    assert not execute_error, f"execute raised: {execute_error[0]}"
    result = result_container.get("result")
    assert result is not None, "execute did not return"
    assert result.ok, result.reason
    assert invoke_count[0] == 2, f"Expected 2 producer invocations, got {invoke_count[0]}"

    events = _read_events_log(run_dir)
    drafts = [e for e in events if e.get("type") == "DRAFT_READY" and e.get("dest") == "human"]
    human_verdicts = [
        e for e in events if e.get("source") == "human" and e.get("type") in ("APPROVE", "COMMENT")
    ]
    assert len(drafts) == 2, f"Expected 2 DRAFT_READY events, got {len(drafts)}"
    assert len(human_verdicts) == 2, f"Expected 2 human verdicts, got {len(human_verdicts)}"
    # First verdict: COMMENT in reply to first draft.
    assert human_verdicts[0]["type"] == "COMMENT"
    assert human_verdicts[0].get("in_reply_to") == drafts[0]["seq"]
    # Second verdict: APPROVE in reply to second draft.
    assert human_verdicts[1]["type"] == "APPROVE"
    assert human_verdicts[1].get("in_reply_to") == drafts[1]["seq"]
