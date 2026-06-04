"""Run orchestrator: ties workflow + bus + agents + stages together."""

from __future__ import annotations

import json
import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .agents import AgentManager
from .bus import BusClient
from .stages import StageRunner
from .workflow import Workflow, load_workflow, normalize_inputs


LOG = logging.getLogger(__name__)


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


def execute(
    *,
    workflow_path: Path,
    inputs_path: Path | None,
    run_dir: Path,
    dry_run: bool = False,
) -> RunResult:
    workflow = load_workflow(workflow_path)
    inputs = normalize_inputs(workflow, _load_inputs_file(inputs_path))

    run_dir = run_dir.resolve()
    _ensure_run_dir(run_dir)
    run_id = uuid.uuid4().hex[:12]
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

    bus = BusClient(scope=scope, socket_path=bus_socket)
    agent_mgr = AgentManager(run_dir=run_dir)
    result = RunResult(ok=False, run_id=run_id, reason="not started")

    stage_order = _stage_order(workflow)
    stage_by_id = {s.id: s for s in workflow.stages}
    cursor_after = 0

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

        bus.start_server(log_path=run_dir / "bus" / "server.log", storage_dir=bus_storage)

        ev = bus.emit(
            "WORKFLOW_START",
            source="runner",
            body=f"Workflow {workflow.name} starting.",
            metadata={"workflow": workflow.name, "run_id": run_id, "agents": [a.name for a in workflow.agents]},
        )
        cursor_after = ev.seq

        agent_mgr.start_all(
            workflow=workflow,
            run_id=run_id,
            scope=scope,
            bus_socket=bus_socket,
            events_log=events_log,
        )

        # Wait for AGENT_READY from every agent.
        ready_deadline = time.monotonic() + max(workflow.defaults.agent_ready_timeout_seconds, 1)
        ready: set[str] = set()
        expected = {a.name for a in workflow.agents}
        while ready != expected:
            remaining = ready_deadline - time.monotonic()
            if remaining <= 0:
                missing = expected - ready
                raise TimeoutError(f"agents did not report ready: {sorted(missing)}")
            event = bus.wait(types=["AGENT_READY"], after=cursor_after, timeout=min(remaining, 30.0))
            if event is None:
                # Liveness check on agents.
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
            started_at = time.time()
            outcome, cursor_after = stage_runner.run(
                workflow=workflow,
                stage=stage,
                inputs=inputs,
                cursor_after=cursor_after,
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
        cursor_after = ev.seq
        result.ok = True
        result.reason = "ok"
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
