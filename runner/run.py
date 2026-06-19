"""Run orchestrator: ties workflow + bus + agents + stages together."""

from __future__ import annotations

import functools
import json
import logging
import shutil
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .agents import AgentManager
from .bus import BusClient
from .stages import StageRunner, TaskStageRunner
from .workflow import HUMAN, Archetype, Workflow, load_workflow, normalize_inputs
from .workspace import GitWorkspace


LOG = logging.getLogger(__name__)


def _load_resume_run_id(run_dir: Path, workflow_name: str) -> str | None:
    summary_path = run_dir / "summary.json"
    if summary_path.exists():
        try:
            data = json.loads(summary_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            data = None
        if isinstance(data, dict):
            if data.get("workflow") == workflow_name and isinstance(data.get("run_id"), str):
                return data["run_id"]

    scope_path = run_dir / "scope.txt"
    if scope_path.exists():
        try:
            scope = scope_path.read_text(encoding="utf-8").strip()
        except OSError:
            scope = ""
        prefix = f"{workflow_name}."
        if scope.startswith(prefix):
            rid = scope[len(prefix):]
            if rid:
                return rid

    storage = run_dir / "bus" / "storage"
    if storage.exists():
        prefix = f"{workflow_name}."
        matches = sorted(storage.glob(f"{workflow_name}.*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
        for p in matches:
            name = p.name
            if not (name.startswith(prefix) and name.endswith(".jsonl")):
                continue
            rid = name[len(prefix):-len(".jsonl")]
            if rid:
                return rid
    return None


def _git_toplevel(start: Path) -> Path | None:
    import subprocess

    cp = subprocess.run(  # noqa: S603
        ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
        check=False,
        capture_output=True,
        text=True,
    )
    if cp.returncode != 0:
        return None
    return Path(cp.stdout.strip())


def _is_task_based(workflow: Workflow) -> bool:
    return bool(workflow.stages) and all(s.tasks for s in workflow.stages)


def _has_human_approver(workflow: Workflow) -> bool:
    return any(
        ap == HUMAN
        for s in workflow.stages
        for t in s.tasks
        if t.archetype is Archetype.PRODUCER
        for ap in t.approvals
    )


def _needs_workspace(workflow: Workflow) -> bool:
    return any(
        c.kind in {"diff", "command"}
        for s in workflow.stages
        for t in s.tasks
        for c in t.dod
    )


def _as_bool(v: Any) -> bool:
    """Strictly parse a value as a boolean (never treats 'false' as truthy)."""
    if isinstance(v, bool):
        return v
    if isinstance(v, int):
        return v != 0
    if isinstance(v, str):
        return v.strip().lower() in {"true", "1", "yes", "on"}
    return False


def _default_log_reader(run_dir: Path, name: str, stream: str, *, tail: int = 500) -> list[str]:
    """Read the tail of an agent's log file (stdout.log, stderr.log, or copilot.log)."""
    from .agents import agent_log_path

    log_file = agent_log_path(run_dir, name, stream)
    if not log_file.exists():
        return []

    try:
        lines = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[-tail:] if lines else []
    except OSError:
        return []


@dataclass
class RunControl:
    workflow_done: threading.Event
    abort_requested: threading.Event
    outcome: dict = field(default_factory=dict)
    fatal_reason: str | None = None


@dataclass
class StageOutcome:
    id: str
    ok: bool
    reason: str
    started_at: float
    ended_at: float
    events: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RunResult:
    ok: bool
    run_id: str
    reason: str
    stages: list[StageOutcome] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)


def _ensure_run_dir(run_dir: Path) -> None:
    for sub in ("inputs", "prompts", "bus", "agents", "stages", "artifacts"):
        (run_dir / sub).mkdir(parents=True, exist_ok=True)


def _load_inputs_file(path: Path | None) -> dict[str, Any]:
    if path is None:
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: inputs file must be a YAML mapping")
    return data


def _stage_order(workflow: Workflow) -> list[str]:
    return [s.id for s in workflow.stages]


def _load_completed_stages(run_dir: Path, stage_ids: list[str]) -> dict[str, dict[str, Any]]:
    """Return {stage_id: status} for stages whose status.json reports ok == True.

    Used by resume to skip stages that already finished successfully in a prior
    run attempt against the same run directory.
    """
    completed: dict[str, dict[str, Any]] = {}
    for sid in stage_ids:
        status_path = run_dir / "stages" / sid / "status.json"
        if not status_path.exists():
            continue
        try:
            data = json.loads(status_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if isinstance(data, dict) and data.get("ok") is True:
            completed[sid] = data
    return completed


def execute(
    *,
    workflow_path: Path,
    inputs_path: Path | None,
    run_dir: Path,
    dry_run: bool = False,
    interactive: bool = False,
    resume: bool = False,
    in_stream=None,
    out_stream=None,
) -> RunResult:
    workflow = load_workflow(workflow_path)
    inputs = normalize_inputs(workflow, _load_inputs_file(inputs_path))

    # Resolve interactive mode: CLI flag OR workflow input (strict parse).
    input_interactive = _as_bool(inputs.get("interactive", False))
    interactive_enabled = interactive or input_interactive
    inputs["interactive"] = interactive_enabled  # agent-visible resolved value

    run_dir = run_dir.resolve()
    _ensure_run_dir(run_dir)
    resumed_run_id = _load_resume_run_id(run_dir, workflow.name) if resume else None
    run_id = resumed_run_id or uuid.uuid4().hex[:12]
    scope = f"{workflow.name}.{run_id}"
    bus_socket = run_dir / "bus" / "bus.sock"
    events_log = run_dir / "bus" / "events.jsonl"
    bus_storage = run_dir / "bus" / "storage"

    # Persist resolved workflow + inputs for audit.
    shutil.copyfile(workflow_path, run_dir / "workflow.yaml")
    if inputs_path is not None:
        dest = run_dir / "inputs.yaml"
        if inputs_path.resolve() != dest.resolve():
            shutil.copyfile(inputs_path, dest)
    (run_dir / "inputs.normalized.json").write_text(
        json.dumps(inputs, indent=2, sort_keys=True), encoding="utf-8"
    )
    (run_dir / "scope.txt").write_text(scope + "\n", encoding="utf-8")

    bus = BusClient(scope=scope, socket_path=bus_socket)
    agent_mgr = AgentManager(run_dir=run_dir)
    result = RunResult(ok=False, run_id=run_id, reason="not started")
    control = RunControl(
        workflow_done=threading.Event(),
        abort_requested=threading.Event(),
    )

    stage_order = _stage_order(workflow)
    stage_by_id = {s.id: s for s in workflow.stages}
    completed_stages = _load_completed_stages(run_dir, stage_order) if resume else {}
    if resume:
        if completed_stages:
            LOG.info(
                "resume: skipping %d already-completed stage(s): %s",
                len(completed_stages),
                ", ".join(sid for sid in stage_order if sid in completed_stages),
            )
        else:
            LOG.info("resume: no completed stages found in %s; running from the start", run_dir)

    def _orchestrate() -> None:
        """Orchestration pipeline. Modifies result in place. Raises on failure."""
        nonlocal result
        cursor_after = 0
        wait_slice = 1.0 if interactive_enabled else 30.0

        ev = bus.emit(
            "WORKFLOW_START",
            source="runner",
            body=f"Workflow {workflow.name} starting.",
            metadata={"workflow": workflow.name, "run_id": run_id, "agents": [a.name for a in workflow.agents]},
        )
        cursor_after = ev.seq

        if interactive_enabled:
            ev = bus.emit("JOINING", source="human", body="Human participant joined.")
            cursor_after = max(cursor_after, ev.seq)

        agent_mgr.start_all(
            workflow=workflow,
            run_id=run_id,
            scope=scope,
            bus_socket=bus_socket,
            events_log=events_log,
        )

        # Wait for AGENT_READY from every declared agent (human is not declared).
        ready_deadline = time.monotonic() + max(workflow.defaults.agent_ready_timeout_seconds, 1)
        ready: set[str] = set()
        expected = {a.name for a in workflow.agents}
        while ready != expected:
            if control.abort_requested.is_set():
                raise RuntimeError("human aborted the run")
            remaining = ready_deadline - time.monotonic()
            if remaining <= 0:
                missing = expected - ready
                raise TimeoutError(f"agents did not report ready: {sorted(missing)}")
            event = bus.wait(types=["AGENT_READY"], after=cursor_after, timeout=min(remaining, wait_slice))
            if control.abort_requested.is_set():
                raise RuntimeError("human aborted the run")
            if event is None:
                dead = agent_mgr.liveness_failures()
                if dead:
                    raise RuntimeError(f"agents exited before ready: {dead}")
                continue
            cursor_after = max(cursor_after, event.seq)
            if event.source in expected:
                ready.add(event.source)
                LOG.info("agent %s ready", event.source)

        stage_runner = StageRunner(run_dir=run_dir, bus=bus)
        for sid in stage_order:
            stage = stage_by_id[sid]
            if sid in completed_stages:
                prior = completed_stages[sid]
                LOG.info("stage %s: already complete — skipping (resume)", sid)
                result.stages.append(
                    StageOutcome(
                        id=sid,
                        ok=True,
                        reason=prior.get("reason", "ok"),
                        started_at=float(prior.get("started_at", 0.0) or 0.0),
                        ended_at=float(prior.get("ended_at", 0.0) or 0.0),
                    )
                )
                continue
            started_at = time.time()
            outcome, cursor_after = stage_runner.run(
                workflow=workflow,
                stage=stage,
                inputs=inputs,
                cursor_after=cursor_after,
                wait_slice_seconds=wait_slice,
                control=control,
                deadline_enabled=not interactive_enabled,
            )
            ended_at = time.time()
            stage_outcome = StageOutcome(
                id=sid,
                ok=outcome.ok,
                reason=outcome.reason,
                started_at=started_at,
                ended_at=ended_at,
                events=outcome.events_seen,
            )
            result.stages.append(stage_outcome)
            (run_dir / "stages" / sid / "status.json").write_text(
                json.dumps(
                    {
                        "id": sid,
                        "ok": outcome.ok,
                        "reason": outcome.reason,
                        "started_at": started_at,
                        "ended_at": ended_at,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            if not outcome.ok:
                raise RuntimeError(f"stage {sid} failed: {outcome.reason}")

        # Final artifacts check.
        for art in workflow.artifacts:
            p = (run_dir / art.path).resolve()
            present = p.exists()
            result.artifacts.append({"name": art.name, "path": str(p), "present": present})
            if art.required and not present:
                raise RuntimeError(f"required artifact missing: {art.name} at {art.path}")

        ev = bus.emit(
            "WORKFLOW_COMPLETE",
            source="runner",
            body=f"Workflow {workflow.name} complete.",
            metadata={"run_id": run_id},
        )
        cursor_after = max(cursor_after, ev.seq)
        result.ok = True
        result.reason = "ok"

    def _orchestrate_tasks() -> None:
        """Ralph-loop orchestration for task-based workflows (RL-001..RL-019)."""
        nonlocal result
        bus.emit(
            "WORKFLOW_START",
            source="runner",
            body=f"Workflow {workflow.name} starting.",
            metadata={"workflow": workflow.name, "run_id": run_id, "agents": [a.name for a in workflow.agents]},
        )

        workspace: GitWorkspace | None = None
        if _needs_workspace(workflow):
            repo_root = _git_toplevel(Path.cwd())
            if repo_root is None:
                raise RuntimeError("workspace required (diff/command checks) but not inside a git repository")
            workspace = GitWorkspace.create(
                source_repo=repo_root,
                workspace_path=run_dir / "workspace",
                branch=f"agentic/{workflow.name}/{run_id}",
            )

        ws_path = workspace.path if workspace else None
        agent_mgr.register_all(
            workflow=workflow,
            run_id=run_id,
            scope=scope,
            bus_socket=bus_socket,
            events_log=events_log,
            workspace=ws_path,
        )

        stage_runner = TaskStageRunner(
            run_dir=run_dir,
            bus=bus,
            invoke=agent_mgr.invoke_once,
            defaults=workflow.defaults,
            workspace=ws_path,
            interactive=interactive_enabled,
            is_aborted=control.abort_requested.is_set,
            wait_slice_seconds=1.0 if interactive_enabled else 30.0,
        )

        for stage in workflow.stages:
            if stage.id in completed_stages:
                prior = completed_stages[stage.id]
                LOG.info("stage %s: already complete — skipping (resume)", stage.id)
                result.stages.append(
                    StageOutcome(
                        id=stage.id,
                        ok=True,
                        reason=prior.get("reason", "ok"),
                        started_at=float(prior.get("started_at", 0.0) or 0.0),
                        ended_at=float(prior.get("ended_at", 0.0) or 0.0),
                    )
                )
                continue

            started_at = time.time()
            outcome = stage_runner.run(workflow=workflow, stage=stage, inputs=inputs)
            ended_at = time.time()
            commit_sha = None
            if outcome.ok and workspace is not None:
                producer = stage.producer
                commit_sha = workspace.commit_stage(
                    stage_id=stage.id,
                    agent=producer.agent if producer else "runner",
                    message=f"{workflow.name}/{run_id}: stage {stage.id}"
                    + (f" by {producer.agent}" if producer else ""),
                )
            result.stages.append(
                StageOutcome(id=stage.id, ok=outcome.ok, reason=outcome.reason, started_at=started_at, ended_at=ended_at)
            )
            (run_dir / "stages" / stage.id / "status.json").write_text(
                json.dumps(
                    {
                        "id": stage.id,
                        "ok": outcome.ok,
                        "reason": outcome.reason,
                        "started_at": started_at,
                        "ended_at": ended_at,
                        "commit": commit_sha,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            if not outcome.ok:
                raise RuntimeError(f"stage {stage.id} failed: {outcome.reason}")

        for art in workflow.artifacts:
            p = (run_dir / art.path).resolve()
            present = p.exists()
            result.artifacts.append({"name": art.name, "path": str(p), "present": present})
            if art.required and not present:
                raise RuntimeError(f"required artifact missing: {art.name} at {art.path}")

        bus.emit("WORKFLOW_COMPLETE", source="runner", body=f"Workflow {workflow.name} complete.", metadata={"run_id": run_id})
        result.ok = True
        result.reason = "ok"

    def _worker_main(orchestrate) -> None:
        try:
            orchestrate()
        except BaseException as exc:  # noqa: BLE001 — recorded; re-raised on main thread
            # If abort was triggered by a poller-detected bus failure, label it from fatal_reason.
            if control.abort_requested.is_set() and control.fatal_reason:
                control.outcome["error"] = RuntimeError(control.fatal_reason)
            else:
                control.outcome["error"] = exc
        finally:
            control.workflow_done.set()

    def _run_interactive(orchestrate, in_stream=None, out_stream=None) -> None:
        from .interactive import InteractiveSession
        nonlocal session
        session = InteractiveSession(
            bus=bus,
            control=control,
            run_id=run_id,
            known_agents=[a.name for a in workflow.agents],
            log_reader=functools.partial(_default_log_reader, run_dir),
            in_stream=in_stream,
            out_stream=out_stream,
        )
        session.start()
        worker = threading.Thread(target=_worker_main, args=(orchestrate,), daemon=False, name="orchestration")
        worker.start()
        # Redirect console logging to file during interactive TUI to keep display clean
        console_handlers = [h for h in logging.root.handlers if isinstance(h, logging.StreamHandler)]
        removed_handlers = []
        file_handler = None
        try:
            # Remove console handlers and add file handler
            for h in console_handlers:
                logging.root.removeHandler(h)
                removed_handlers.append(h)
            log_path = run_dir / "runner.log"
            file_handler = logging.FileHandler(log_path)
            file_handler.setFormatter(logging.Formatter(
                "%(asctime)s [%(name)s] %(levelname)s %(message)s"
            ))
            logging.root.addHandler(file_handler)
            session.run()       # main-thread TUI; returns on workflow_done or quit
        finally:
            # Restore console handlers and remove file handler
            if file_handler is not None:
                logging.root.removeHandler(file_handler)
                file_handler.close()
            for h in removed_handlers:
                logging.root.addHandler(h)
        session.stop()          # join poller before server teardown
        worker.join()           # wait for orchestration to finish (≤1 s abort latency)
        if "error" in control.outcome:
            raise control.outcome["error"]

    session: Any = None
    try:
        if dry_run:
            LOG.info("[dry-run] resolved workflow=%s scope=%s run_dir=%s", workflow.name, scope, run_dir)
            agent_mgr.start_all(
                workflow=workflow,
                run_id=run_id,
                scope=scope,
                bus_socket=bus_socket,
                events_log=events_log,
                dry_run=True,
            )
            result.ok = True
            result.reason = "dry-run"
            return result

        # TTY pre-check: interactive mode requires a real terminal.
        # Skipped when explicit in_stream/out_stream are provided (test seam).
        if interactive_enabled and in_stream is None and out_stream is None:
            if not (sys.stdin.isatty() and sys.stdout.isatty()):
                result.reason = "interactive mode requires a TTY on stdin and stdout"
                return result

        # Fast-fail: a human approver requires interactive mode.
        if _has_human_approver(workflow) and not interactive_enabled:
            result.reason = (
                "a human approver requires --interactive; "
                "this workflow declares 'human' in a producer's approvals but the run is non-interactive"
            )
            return result

        bus.start_server(log_path=run_dir / "bus" / "server.log", storage_dir=bus_storage)

        if _is_task_based(workflow):
            if interactive_enabled:
                _run_interactive(_orchestrate_tasks, in_stream=in_stream, out_stream=out_stream)
            else:
                _orchestrate_tasks()
        elif not interactive_enabled:
            _orchestrate()
        else:
            _run_interactive(_orchestrate, in_stream=in_stream, out_stream=out_stream)

        return result

    except Exception as exc:
        LOG.exception("workflow aborted: %s", exc)
        result.ok = False
        result.reason = f"{type(exc).__name__}: {exc}"
        try:
            bus.emit(
                "WORKFLOW_ABORT",
                source="runner",
                body=f"Aborting: {exc}",
                metadata={"run_id": run_id},
                interrupt=True,
            )
        except Exception:
            LOG.warning("failed to emit WORKFLOW_ABORT", exc_info=True)
        return result

    finally:
        agent_mgr.shutdown(grace_seconds=workflow.defaults.shutdown_grace_seconds)
        if session is not None:
            try:
                session.render_final(result.reason)
            except Exception:
                LOG.debug("render_final failed", exc_info=True)
        bus.stop_server()
        _write_summaries(run_dir, workflow, result)


def _write_summaries(run_dir: Path, workflow: Workflow, result: RunResult) -> None:
    summary = {
        "workflow": workflow.name,
        "version": workflow.version,
        "run_id": result.run_id,
        "ok": result.ok,
        "reason": result.reason,
        "stages": [
            {
                "id": s.id,
                "ok": s.ok,
                "reason": s.reason,
                "duration_seconds": round(s.ended_at - s.started_at, 3),
            }
            for s in result.stages
        ],
        "artifacts": result.artifacts,
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    lines = [
        f"# Workflow `{workflow.name}` — run `{result.run_id}`",
        "",
        f"- result: **{'ok' if result.ok else 'failed'}**",
        f"- reason: {result.reason}",
        "",
        "## Stages",
        "",
    ]
    if not result.stages:
        lines.append("_(no stages executed)_")
    for s in result.stages:
        status = "ok" if s.ok else "failed"
        lines.append(f"- `{s.id}` — {status} — {s.reason} ({round(s.ended_at - s.started_at, 1)}s)")
    if result.artifacts:
        lines += ["", "## Artifacts", ""]
        for a in result.artifacts:
            mark = "x" if a["present"] else " "
            lines.append(f"- [{mark}] {a['name']} -> `{a['path']}`")
    (run_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
