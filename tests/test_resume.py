"""Tests for resume support: skipping already-completed stages."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from runner.cli import app
from runner.run import _load_completed_stages, _load_resume_run_id, execute


# ---------------------------------------------------------------------------
# _load_completed_stages
# ---------------------------------------------------------------------------

def _write_status(run_dir: Path, sid: str, *, ok: bool, **extra) -> None:
    d = run_dir / "stages" / sid
    d.mkdir(parents=True, exist_ok=True)
    payload = {"id": sid, "ok": ok, "reason": "ok" if ok else "timeout", **extra}
    (d / "status.json").write_text(json.dumps(payload), encoding="utf-8")


def test_load_completed_stages_returns_only_ok_true(tmp_path):
    _write_status(tmp_path, "s1", ok=True, started_at=100.0, ended_at=200.0)
    _write_status(tmp_path, "s2", ok=False)
    completed = _load_completed_stages(tmp_path, ["s1", "s2", "s3"])
    assert set(completed) == {"s1"}
    assert completed["s1"]["started_at"] == 100.0
    assert completed["s1"]["ended_at"] == 200.0


def test_load_completed_stages_empty_when_no_status(tmp_path):
    assert _load_completed_stages(tmp_path, ["s1", "s2"]) == {}


def test_load_completed_stages_tolerates_malformed_json(tmp_path):
    d = tmp_path / "stages" / "s1"
    d.mkdir(parents=True)
    (d / "status.json").write_text("{not valid json", encoding="utf-8")
    assert _load_completed_stages(tmp_path, ["s1"]) == {}


def test_load_completed_stages_preserves_declaration_order(tmp_path):
    _write_status(tmp_path, "a", ok=True)
    _write_status(tmp_path, "b", ok=True)
    completed = _load_completed_stages(tmp_path, ["b", "a"])
    assert list(completed) == ["b", "a"]


def test_load_resume_run_id_from_summary(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "summary.json").write_text(
        json.dumps({"workflow": "code-update", "run_id": "abc123"}),
        encoding="utf-8",
    )
    assert _load_resume_run_id(run_dir, "code-update") == "abc123"


def test_load_resume_run_id_from_scope_file(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir(parents=True)
    (run_dir / "scope.txt").write_text("code-update.scope42\n", encoding="utf-8")
    assert _load_resume_run_id(run_dir, "code-update") == "scope42"


def test_load_resume_run_id_from_storage(tmp_path):
    run_dir = tmp_path / "run"
    storage = run_dir / "bus" / "storage"
    storage.mkdir(parents=True)
    (storage / "code-update.old1.jsonl").write_text("{}\n", encoding="utf-8")
    (storage / "code-update.new2.jsonl").write_text("{}\n", encoding="utf-8")
    assert _load_resume_run_id(run_dir, "code-update") == "new2"


# ---------------------------------------------------------------------------
# execute() resume behaviour
# ---------------------------------------------------------------------------

TWO_STAGE_WORKFLOW = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: test-resume
agents:
  - name: worker
    role: engineer
    model:
      name: dummy
stages:
  - id: s1
    instructions:
      worker: prompts/worker.md
  - id: s2
    instructions:
      worker: prompts/worker.md
"""


class _FakeBus:
    """Minimal BusClient stand-in: satisfies the AGENT_READY loop and emits."""

    def __init__(self, ready_sources):
        self._seq = 0
        self._ready = list(ready_sources)

    def start_server(self, **_kw):
        return None

    def stop_server(self):
        return None

    def emit(self, _type, *, source, body="", metadata=None, dest=None, interrupt=False):
        self._seq += 1
        return SimpleNamespace(seq=self._seq, type=_type, source=source, body=body,
                               metadata=metadata or {}, dest=dest)

    def wait(self, *, types=None, after=0, timeout=0, **_kw):
        if self._ready:
            self._seq += 1
            return SimpleNamespace(seq=self._seq, source=self._ready.pop(0),
                                   type="AGENT_READY", body="", metadata={}, dest=None)
        return None


def _write_workflow(tmp_path: Path) -> Path:
    p = tmp_path / "workflow.yaml"
    p.write_text(textwrap.dedent(TWO_STAGE_WORKFLOW), encoding="utf-8")
    return p


def _run_with_fakes(tmp_path, *, resume):
    """Run execute() with a fake bus, mocked agents, and a patched StageRunner.

    Returns (result, stages_run) where stages_run is the list of stage ids the
    StageRunner was actually asked to run.
    """
    wf_path = _write_workflow(tmp_path)
    run_dir = tmp_path / "run"

    stages_run: list[str] = []

    def _fake_stage_run(*, workflow, stage, inputs, cursor_after, wait_slice_seconds, control, deadline_enabled=True):
        # Mirror the real StageRunner.run, which creates the stage outputs dir.
        (run_dir / "stages" / stage.id / "outputs").mkdir(parents=True, exist_ok=True)
        stages_run.append(stage.id)
        return SimpleNamespace(ok=True, reason="ok", events_seen=[]), cursor_after + 1

    fake_bus = _FakeBus(ready_sources=["worker"])
    fake_mgr = MagicMock()
    fake_mgr.liveness_failures.return_value = []

    with patch("runner.run.BusClient", return_value=fake_bus), \
         patch("runner.run.AgentManager", return_value=fake_mgr), \
         patch("runner.run.StageRunner", return_value=SimpleNamespace(run=_fake_stage_run)):
        result = execute(
            workflow_path=wf_path,
            inputs_path=None,
            run_dir=run_dir,
            resume=resume,
        )
    return result, stages_run, run_dir


def test_resume_skips_completed_stage(tmp_path):
    run_dir = tmp_path / "run"
    _write_status(run_dir, "s1", ok=True, started_at=100.0, ended_at=250.0)

    result, stages_run, _ = _run_with_fakes(tmp_path, resume=True)

    assert result.ok
    assert stages_run == ["s2"]                     # s1 skipped, only s2 dispatched
    assert [s.id for s in result.stages] == ["s1", "s2"]
    s1 = next(s for s in result.stages if s.id == "s1")
    assert s1.ok and s1.started_at == 100.0 and s1.ended_at == 250.0


def test_no_resume_runs_all_stages(tmp_path):
    run_dir = tmp_path / "run"
    _write_status(run_dir, "s1", ok=True, started_at=100.0, ended_at=250.0)

    result, stages_run, _ = _run_with_fakes(tmp_path, resume=False)

    assert result.ok
    assert stages_run == ["s1", "s2"]               # status.json ignored without --resume


def test_resume_with_no_completed_stages_runs_all(tmp_path):
    result, stages_run, _ = _run_with_fakes(tmp_path, resume=True)
    assert result.ok
    assert stages_run == ["s1", "s2"]


# ---------------------------------------------------------------------------
# CLI wiring
# ---------------------------------------------------------------------------

def test_cli_run_forwards_resume_flag(tmp_path):
    wf_path = tmp_path / "workflow.yaml"
    wf_path.write_text("unused", encoding="utf-8")

    with patch("runner.cli.execute") as mock_execute:
        mock_execute.return_value = SimpleNamespace(ok=True, run_id="abc123", reason="ok")
        res = CliRunner().invoke(
            app, ["run", str(wf_path), "--run-dir", str(tmp_path / "run"), "--resume"]
        )

    assert res.exit_code == 0
    assert mock_execute.call_args.kwargs["resume"] is True


def test_cli_run_resume_defaults_false(tmp_path):
    wf_path = tmp_path / "workflow.yaml"
    wf_path.write_text("unused", encoding="utf-8")

    with patch("runner.cli.execute") as mock_execute:
        mock_execute.return_value = SimpleNamespace(ok=True, run_id="abc123", reason="ok")
        res = CliRunner().invoke(
            app, ["run", str(wf_path), "--run-dir", str(tmp_path / "run")]
        )

    assert res.exit_code == 0
    assert mock_execute.call_args.kwargs["resume"] is False
