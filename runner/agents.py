"""Agent process management.

Each agent is a long-lived subprocess (Copilot CLI by default) that the
runner pipes a bootstrap prompt into and then leaves running. Agents do
their own AgentBus coordination per the bootstrap prompt.
"""

from __future__ import annotations

import logging
import os
import shlex
import signal
import subprocess
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import IO

from .workflow import AgentSpec, Workflow


LOG = logging.getLogger(__name__)


DEFAULT_COPILOT_COMMAND = [str(Path(__file__).resolve().parent.parent / "scripts" / "llm-agent.sh")]

# One-shot, single-turn invocation used by the Ralph loop (P3+). Unlike
# llm-agent.sh it runs the agent for exactly one turn and exits — the runner
# owns the loop.
DEFAULT_INVOKE_COMMAND = [str(Path(__file__).resolve().parent.parent / "scripts" / "agent-once.sh")]


def agent_log_path(run_dir: Path, name: str, stream: str) -> Path:
    """Return the canonical path for an agent's stdout or stderr log file."""
    return run_dir / "agents" / name / f"{stream}.log"


@dataclass
class AgentProcess:
    spec: AgentSpec
    proc: subprocess.Popen[bytes]
    stdout_log: IO[bytes]
    stderr_log: IO[bytes]
    bootstrap_prompt: str = field(repr=False, default="")

    @property
    def pid(self) -> int:
        return self.proc.pid

    def is_alive(self) -> bool:
        return self.proc.poll() is None


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _load_standard_bootstrap() -> str:
    return resources.files("runner.prompts").joinpath("agent-bootstrap.md").read_text(encoding="utf-8")


BOOTSTRAP_TRANSITION = "\n\n---\n\n## Workflow-specific instructions\n\n"


def render_bootstrap(
    *,
    workflow: Workflow,
    agent: AgentSpec,
    run_id: str,
    scope: str,
    bus_socket: Path,
    events_log: Path,
    extra_prompt: str | None,
) -> str:
    template = _load_standard_bootstrap()
    substitutions = {
        "{agent_name}": agent.name,
        "{agent_role}": agent.role or "(unspecified)",
        "{workflow_name}": workflow.name,
        "{run_id}": run_id,
        "{scope}": scope,
        "{bus_socket}": str(bus_socket),
        "{events_log}": str(events_log),
        "{permission}": agent.permission,
    }
    base = template
    for k, v in substitutions.items():
        base = base.replace(k, v)
    if extra_prompt:
        return base + BOOTSTRAP_TRANSITION + extra_prompt
    return base


class AgentManager:
    def __init__(self, run_dir: Path, copilot_command: list[str] | None = None, invoke_command: list[str] | None = None) -> None:
        self.run_dir = run_dir
        self.copilot_command = copilot_command or DEFAULT_COPILOT_COMMAND
        self.invoke_command = invoke_command or DEFAULT_INVOKE_COMMAND
        self._agents: dict[str, AgentProcess] = {}
        self._registry: dict[str, dict[str, str]] = {}
        self._bootstrap: dict[str, str] = {}
        self._bootstrapped: set[str] = set()

    def agents(self) -> dict[str, AgentProcess]:
        return dict(self._agents)

    # -- Ralph-loop invocation model (runner owns the loop) ------------------

    def register_all(
        self,
        *,
        workflow: Workflow,
        run_id: str,
        scope: str,
        bus_socket: Path,
        events_log: Path,
        workspace: Path | None = None,
    ) -> None:
        """Prepare per-agent environment + bootstrap without starting a process.

        Agents are later run one turn at a time via invoke_once(). The bootstrap
        is written for audit and prepended on the agent's first turn by the
        caller (the stage machine assembles the per-task prompt)."""
        for spec in workflow.agents:
            extra = None
            if spec.bootstrap_prompt_file:
                extra_path = (workflow.source_path.parent / spec.bootstrap_prompt_file).resolve()
                extra = _read_text(extra_path)
            prompt = render_bootstrap(
                workflow=workflow,
                agent=spec,
                run_id=run_id,
                scope=scope,
                bus_socket=bus_socket,
                events_log=events_log,
                extra_prompt=extra,
            )
            agent_dir = self.run_dir / "agents" / spec.name
            agent_dir.mkdir(parents=True, exist_ok=True)
            (agent_dir / "bootstrap.md").write_text(prompt, encoding="utf-8")

            env = self._build_env(spec)
            env["AGENTIC_SCOPE"] = scope
            env["AGENTIC_BUS_SOCKET"] = str(bus_socket)
            env["AGENTIC_RUN_ID"] = run_id
            env["AGENTIC_RUN_DIR"] = str(self.run_dir)
            if workspace is not None:
                env["AGENTIC_WORKSPACE"] = str(workspace)
            self._registry[spec.name] = env
            self._bootstrap[spec.name] = prompt

    def invoke_once(self, name: str, prompt: str) -> int:
        """Run one agent turn with the given prompt, blocking until it exits.

        Returns the process return code. The agent's persistent Copilot session
        is reused across calls (memory continuity, RL-013), but correctness comes
        from the runner's structural checks — never the agent self-deciding done."""
        env = self._registry.get(name)
        if env is None:
            raise KeyError(f"agent {name!r} not registered; call register_all() first")
        agent_dir = self.run_dir / "agents" / name
        agent_dir.mkdir(parents=True, exist_ok=True)
        # Prepend the bootstrap (identity, scope, emit contract) on the first turn.
        # The persistent session keeps it in context for later turns.
        if name not in self._bootstrapped and self._bootstrap.get(name):
            prompt = self._bootstrap[name] + BOOTSTRAP_TRANSITION + prompt
            self._bootstrapped.add(name)
        cmd = list(self.invoke_command)
        LOG.info("invoking agent %s for one turn", name)
        with open(agent_log_path(self.run_dir, name, "stdout"), "ab") as out, \
                open(agent_log_path(self.run_dir, name, "stderr"), "ab") as err:
            proc = subprocess.Popen(  # noqa: S603
                cmd,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                env=env,
                cwd=env.get("AGENTIC_WORKSPACE", str(self.run_dir)),
                start_new_session=True,
            )
            try:
                assert proc.stdin is not None
                proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.flush()
                proc.stdin.close()
            except BrokenPipeError:
                LOG.warning("agent %s closed stdin before prompt finished", name)
            return proc.wait()

    def start_all(
        self,
        *,
        workflow: Workflow,
        run_id: str,
        scope: str,
        bus_socket: Path,
        events_log: Path,
        dry_run: bool = False,
    ) -> None:
        for spec in workflow.agents:
            extra = None
            if spec.bootstrap_prompt_file:
                extra_path = (workflow.source_path.parent / spec.bootstrap_prompt_file).resolve()
                extra = _read_text(extra_path)
            prompt = render_bootstrap(
                workflow=workflow,
                agent=spec,
                run_id=run_id,
                scope=scope,
                bus_socket=bus_socket,
                events_log=events_log,
                extra_prompt=extra,
            )

            agent_dir = self.run_dir / "agents" / spec.name
            agent_dir.mkdir(parents=True, exist_ok=True)
            (agent_dir / "bootstrap.md").write_text(prompt, encoding="utf-8")

            cmd = list(spec.command) if spec.command else list(self.copilot_command)
            env = self._build_env(spec)
            env["AGENTIC_SCOPE"] = scope
            env["AGENTIC_BUS_SOCKET"] = str(bus_socket)
            env["AGENTIC_RUN_ID"] = run_id
            env["AGENTIC_RUN_DIR"] = str(self.run_dir)

            if dry_run:
                LOG.info("[dry-run] would start agent %s: %s", spec.name, " ".join(shlex.quote(c) for c in cmd))
                continue

            stdout_log = open(agent_log_path(self.run_dir, spec.name, "stdout"), "ab")
            stderr_log = open(agent_log_path(self.run_dir, spec.name, "stderr"), "ab")
            LOG.info("starting agent %s: %s", spec.name, " ".join(shlex.quote(c) for c in cmd))
            proc = subprocess.Popen(  # noqa: S603
                cmd,
                stdin=subprocess.PIPE,
                stdout=stdout_log,
                stderr=stderr_log,
                env=env,
                cwd=str(self.run_dir),
                start_new_session=True,
            )
            try:
                assert proc.stdin is not None
                proc.stdin.write(prompt.encode("utf-8"))
                proc.stdin.flush()
                proc.stdin.close()
            except BrokenPipeError:
                LOG.warning("agent %s closed stdin before bootstrap finished", spec.name)
            (agent_dir / "pid").write_text(str(proc.pid), encoding="utf-8")
            self._agents[spec.name] = AgentProcess(
                spec=spec,
                proc=proc,
                stdout_log=stdout_log,
                stderr_log=stderr_log,
                bootstrap_prompt=prompt,
            )

    def _build_env(self, spec: AgentSpec) -> dict[str, str]:
        env = os.environ.copy()
        model = spec.model
        env["COPILOT_MODEL"] = model["name"]
        if "provider_base_url" in model:
            env["COPILOT_PROVIDER_BASE_URL"] = model["provider_base_url"]
            api_key_env = model.get("api_key_env", "COPILOT_PROVIDER_API_KEY")
            if api_key_env in os.environ:
                env["COPILOT_PROVIDER_API_KEY"] = os.environ[api_key_env]
        else:
            env.pop("COPILOT_PROVIDER_BASE_URL", None)
            env.pop("COPILOT_PROVIDER_API_KEY", None)
        if model.get("offline", False):
            env["COPILOT_OFFLINE"] = "true"
        else:
            env.pop("COPILOT_OFFLINE", None)
        for k, v in (spec.env or {}).items():
            env[k] = v
        env["AGENTIC_AGENT_NAME"] = spec.name
        env["AGENTIC_AGENT_PERMISSION"] = spec.permission
        return env
    def shutdown(self, *, grace_seconds: int = 10) -> None:
        for name, ap in list(self._agents.items()):
            if not ap.is_alive():
                continue
            LOG.info("terminating agent %s (pid=%d)", name, ap.pid)
            try:
                os.killpg(os.getpgid(ap.pid), signal.SIGTERM)
            except ProcessLookupError:
                pass
        for name, ap in list(self._agents.items()):
            try:
                ap.proc.wait(timeout=max(grace_seconds, 1))
            except subprocess.TimeoutExpired:
                LOG.warning("agent %s did not exit; sending SIGKILL", name)
                try:
                    os.killpg(os.getpgid(ap.pid), signal.SIGKILL)
                except ProcessLookupError:
                    pass
            try:
                ap.stdout_log.close()
                ap.stderr_log.close()
            except Exception:
                pass

    def liveness_failures(self) -> list[str]:
        return [name for name, ap in self._agents.items() if not ap.is_alive()]
