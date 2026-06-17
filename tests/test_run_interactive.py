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
