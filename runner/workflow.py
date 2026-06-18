"""Workflow YAML loading and validation."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from importlib import resources
from pathlib import Path
from typing import Any

import jsonschema
import yaml


SCHEMA_RESOURCE = ("runner.schemas", "workflow-v1.json")

HUMAN = "human"


class Archetype(str, Enum):
    PRODUCER = "producer"
    REVIEWER = "reviewer"
    RESPONDER = "responder"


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
class Check:
    kind: str
    params: dict[str, Any]


@dataclass(frozen=True)
class TaskSpec:
    agent: str
    archetype: Archetype
    instructions: str | None = None
    artifact: str | None = None
    dod: tuple[Check, ...] = ()
    approvals: tuple[str, ...] = ()
    allowed_paths: tuple[str, ...] = ()
    reviews: str | None = None
    answers: tuple[str, ...] = ()


@dataclass(frozen=True)
class StageSpec:
    id: str
    description: str
    agents: list[str]
    instructions: dict[str, str]
    timeout_seconds: int
    completion_events: list[dict[str, Any]]
    completion_files: list[dict[str, Any]]
    tasks: tuple[TaskSpec, ...] = ()

    @property
    def producer(self) -> TaskSpec | None:
        for t in self.tasks:
            if t.archetype is Archetype.PRODUCER:
                return t
        return None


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
    reprompt_cap: int = 3
    review_round_cap: int = 3
    command_timeout_seconds: int = 600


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


_CHECK_KINDS = {"file", "command", "diff", "contains", "json_schema"}


def _parse_check(sid: str, agent: str, raw: dict[str, Any]) -> Check:
    if not isinstance(raw, dict) or "kind" not in raw:
        raise WorkflowError(f"stage {sid!r} task {agent!r}: each dod check needs a 'kind'")
    kind = raw["kind"]
    if kind not in _CHECK_KINDS:
        raise WorkflowError(
            f"stage {sid!r} task {agent!r}: unknown dod check kind {kind!r} "
            f"(expected one of {sorted(_CHECK_KINDS)})"
        )
    params = {k: v for k, v in raw.items() if k != "kind"}
    return Check(kind=kind, params=params)


def _parse_tasks(
    sid: str, raw_tasks: Any, agent_names: set[str]
) -> tuple[TaskSpec, ...]:
    if not raw_tasks:
        return ()
    tasks: list[TaskSpec] = []
    seen_agents: set[str] = set()
    stage_agents: set[str] = {t["agent"] for t in raw_tasks if isinstance(t, dict) and "agent" in t}
    for t in raw_tasks:
        agent = t["agent"]
        if agent not in agent_names:
            raise WorkflowError(f"stage {sid!r}: unknown agent {agent!r}")
        if agent in seen_agents:
            raise WorkflowError(f"stage {sid!r}: duplicate task agent {agent!r}")
        seen_agents.add(agent)
        try:
            archetype = Archetype(t["type"])
        except ValueError as exc:
            raise WorkflowError(
                f"stage {sid!r} task {agent!r}: unknown archetype {t.get('type')!r}"
            ) from exc

        approvals = tuple(t.get("approvals", []) or ())
        reviews = t.get("reviews")
        if archetype is Archetype.PRODUCER:
            if not t.get("artifact"):
                raise WorkflowError(f"stage {sid!r} task {agent!r}: producer needs an 'artifact'")
            dod = tuple(_parse_check(sid, agent, c) for c in (t.get("dod") or []))
            if not dod:
                raise WorkflowError(f"stage {sid!r} task {agent!r}: producer needs a non-empty 'dod'")
            for ap in approvals:
                if ap == HUMAN:
                    continue
                if ap not in stage_agents:
                    raise WorkflowError(
                        f"stage {sid!r} task {agent!r}: approval {ap!r} is not a task agent in this stage"
                    )
        else:
            dod = ()
        if archetype is Archetype.REVIEWER:
            if not reviews:
                raise WorkflowError(f"stage {sid!r} task {agent!r}: reviewer needs 'reviews'")
            if reviews not in stage_agents:
                raise WorkflowError(
                    f"stage {sid!r} task {agent!r}: reviews {reviews!r} is not a task agent in this stage"
                )

        tasks.append(
            TaskSpec(
                agent=agent,
                archetype=archetype,
                instructions=t.get("instructions"),
                artifact=t.get("artifact"),
                dod=dod,
                approvals=approvals,
                allowed_paths=tuple(t.get("allowed_paths", []) or ()),
                reviews=reviews,
                answers=tuple(t.get("answers", []) or ()),
            )
        )

    producers = [t for t in tasks if t.archetype is Archetype.PRODUCER]
    if len(producers) != 1:
        raise WorkflowError(
            f"stage {sid!r}: exactly one producer task required, found {len(producers)}"
        )
    return tuple(tasks)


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
        reprompt_cap=defaults_raw.get("reprompt_cap", 3),
        review_round_cap=defaults_raw.get("review_round_cap", 3),
        command_timeout_seconds=defaults_raw.get("command_timeout_seconds", 600),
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
        tasks = _parse_tasks(sid, s.get("tasks"), agent_names)
        instructions = dict(s.get("instructions", {}) or {})
        if tasks:
            agents_list = [t.agent for t in tasks]
        else:
            agents_list = list(s["agents"]) if "agents" in s else list(instructions.keys())
        if not agents_list:
            raise WorkflowError(f"stage {sid!r}: no agents defined (provide 'tasks', 'agents', or 'instructions')")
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
                tasks=tasks,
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
