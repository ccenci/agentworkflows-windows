"""Workflow YAML loading and validation."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import yaml


SCHEMA_RESOURCE = ("runner.schemas", "workflow-v1.json")


@dataclass(frozen=True)
class AgentSpec:
    name: str
    role: str
    permission: str
    model: dict[str, Any]
    command: list[str] | None
    bootstrap_prompt_file: str | None
    env: dict[str, str]


@dataclass(frozen=True)
class StageSpec:
    id: str
    description: str
    agents: list[str]
    instructions: dict[str, str]
    timeout_seconds: int
    completion_events: list[dict[str, Any]]
    completion_files: list[dict[str, Any]]


@dataclass(frozen=True)
class ArtifactSpec:
    name: str
    path: str
    description: str
    required: bool


@dataclass(frozen=True)
class WorkflowDefaults:
    stage_timeout_seconds: int = 600
    agent_ready_timeout_seconds: int = 60
    shutdown_grace_seconds: int = 10


@dataclass(frozen=True)
class Workflow:
    name: str
    description: str
    version: str
    inputs: list[dict[str, Any]]
    agents: list[AgentSpec]
    stages: list[StageSpec]
    artifacts: list[ArtifactSpec]
    defaults: WorkflowDefaults
    source_path: Path
    raw: dict[str, Any] = field(repr=False)

    def agent(self, name: str) -> AgentSpec:
        for a in self.agents:
            if a.name == name:
                return a
        raise KeyError(name)


class WorkflowError(Exception):
    """Raised when a workflow document is invalid."""


def _load_schema() -> dict[str, Any]:
    pkg, name = SCHEMA_RESOURCE
    with resources.files(pkg).joinpath(name).open("r", encoding="utf-8") as fh:
        return json.load(fh)


def load_workflow(path: str | Path) -> Workflow:
    p = Path(path).resolve()
    with p.open("r", encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    if not isinstance(doc, dict):
        raise WorkflowError(f"{p}: workflow must be a YAML mapping")

    schema = _load_schema()
    try:
        jsonschema.validate(instance=doc, schema=schema)
    except jsonschema.ValidationError as exc:
        raise WorkflowError(f"{p}: schema validation failed: {exc.message}") from exc

    defaults_raw = doc.get("defaults", {}) or {}
    defaults = WorkflowDefaults(
        stage_timeout_seconds=defaults_raw.get("stage_timeout_seconds", 600),
        agent_ready_timeout_seconds=defaults_raw.get("agent_ready_timeout_seconds", 60),
        shutdown_grace_seconds=defaults_raw.get("shutdown_grace_seconds", 10),
    )

    agents = [
        AgentSpec(
            name=a["name"],
            role=a.get("role", ""),
            permission=a.get("permission", "review_only"),
            model=a["model"],
            command=a.get("command"),
            bootstrap_prompt_file=a.get("bootstrap_prompt_file"),
            env=a.get("env", {}) or {},
        )
        for a in doc["agents"]
    ]
    agent_names = {a.name for a in agents}
    if len(agent_names) != len(agents):
        raise WorkflowError("duplicate agent names")

    stages_raw = doc["stages"]
    stages: list[StageSpec] = []
    seen_stage_ids: set[str] = set()
    for s in stages_raw:
        sid = s["id"]
        if sid in seen_stage_ids:
            raise WorkflowError(f"duplicate stage id: {sid}")
        seen_stage_ids.add(sid)
        instructions = dict(s.get("instructions", {}) or {})
        agents_list = list(s["agents"]) if "agents" in s else list(instructions.keys())
        if not agents_list:
            raise WorkflowError(f"stage {sid!r}: no agents defined (provide 'agents' or 'instructions')")
        for an in agents_list:
            if an not in agent_names:
                raise WorkflowError(f"stage {sid!r}: unknown agent {an!r}")
        completion = s.get("completion", {}) or {}
        stages.append(
            StageSpec(
                id=sid,
                description=s.get("description", ""),
                agents=agents_list,
                instructions=instructions,
                timeout_seconds=int(
                    s.get("timeout_seconds", defaults.stage_timeout_seconds)
                ),
                completion_events=list(completion.get("events", []) or []),
                completion_files=list(completion.get("files", []) or []),
            )
        )

    artifacts = [
        ArtifactSpec(
            name=a["name"],
            path=a["path"],
            description=a.get("description", ""),
            required=a.get("required", True),
        )
        for a in doc.get("artifacts", []) or []
    ]

    meta = doc["metadata"]
    return Workflow(
        name=meta["name"],
        description=meta.get("description", ""),
        version=meta.get("version", "0.0.0"),
        inputs=list(doc.get("inputs", []) or []),
        agents=agents,
        stages=stages,
        artifacts=artifacts,
        defaults=defaults,
        source_path=p,
        raw=doc,
    )


def normalize_inputs(workflow: Workflow, supplied: dict[str, Any] | None) -> dict[str, Any]:
    supplied = supplied or {}
    out: dict[str, Any] = {}
    for spec in workflow.inputs:
        name = spec["name"]
        if name in supplied:
            out[name] = supplied[name]
        elif "default" in spec:
            out[name] = spec["default"]
        elif spec.get("required"):
            raise WorkflowError(f"missing required input: {name}")
    for name in supplied:
        out.setdefault(name, supplied[name])
    return out
