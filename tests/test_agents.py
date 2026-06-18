"""Tests for render_bootstrap() in runner.agents."""

from __future__ import annotations

from pathlib import Path

import pytest

from runner.agents import BOOTSTRAP_TRANSITION, render_bootstrap
from runner.workflow import AgentSpec, Workflow, WorkflowDefaults


def _make_workflow(tmp_path: Path) -> Workflow:
    dummy_yaml = tmp_path / "workflow.yaml"
    dummy_yaml.write_text("", encoding="utf-8")
    return Workflow(
        name="test-workflow",
        description="test",
        version="v1",
        inputs=[],
        agents=[],
        stages=[],
        artifacts=[],
        defaults=WorkflowDefaults(),
        source_path=dummy_yaml,
        raw={},
    )


def _make_agent(permission: str = "review_only", name: str = "test-agent") -> AgentSpec:
    return AgentSpec(
        name=name,
        role="Test role",
        permission=permission,
        model={"name": "dummy"},
        command=None,
        bootstrap_prompt_file=None,
        env={},
    )


def _render(tmp_path: Path, extra_prompt: str | None = None) -> str:
    return render_bootstrap(
        workflow=_make_workflow(tmp_path),
        agent=_make_agent(),
        run_id="abc123",
        scope="test-workflow.abc123",
        bus_socket=Path("/fake/bus.sock"),
        events_log=Path("/fake/events.jsonl"),
        extra_prompt=extra_prompt,
    )


def test_render_bootstrap_substitutes_fields(tmp_path):
    result = _render(tmp_path)
    assert "test-agent" in result
    assert "test-workflow" in result
    assert "abc123" in result
    assert "test-workflow.abc123" in result
    assert "/fake/bus.sock" in result
    assert "/fake/events.jsonl" in result
    assert "review_only" in result
    assert "{agent_name}" not in result
    assert "{workflow_name}" not in result
    assert "{run_id}" not in result
    assert "{scope}" not in result
    assert "{bus_socket}" not in result
    assert "{events_log}" not in result
    assert "{permission}" not in result


def test_render_bootstrap_self_contained_without_extra(tmp_path):
    result = _render(tmp_path, extra_prompt=None)
    assert "agent-bus emit" in result
    assert "The runner drives the loop" in result
    assert "APPROVE" in result
    assert "COMMENT" in result
    assert "ANSWER" in result
    assert "STAGE_FAILED" in result
    assert "WORKFLOW_COMPLETE" in result
    assert "Secrets" in result or "secrets" in result or "API keys" in result


def test_render_bootstrap_emit_only_contract(tmp_path):
    result = _render(tmp_path, extra_prompt=None)
    # The agent must NOT be told to own a wait loop anymore.
    assert "agent-bus wait" not in result
    assert "AGENT_READY" not in result
    assert "never poll" in result.lower() or "not" in result.lower()


def test_render_bootstrap_orders_runner_before_workflow(tmp_path):
    result = _render(tmp_path, extra_prompt="WORKFLOW_SENTINEL")
    runner_pos = result.find("agent-bus emit")
    sentinel_pos = result.find("WORKFLOW_SENTINEL")
    assert runner_pos != -1
    assert sentinel_pos != -1
    assert runner_pos < sentinel_pos


def test_render_bootstrap_inserts_transition_heading(tmp_path):
    result = _render(tmp_path, extra_prompt="WORKFLOW_SENTINEL")
    assert result.count(BOOTSTRAP_TRANSITION) == 1
    transition_pos = result.find(BOOTSTRAP_TRANSITION)
    sentinel_pos = result.find("WORKFLOW_SENTINEL")
    assert transition_pos + len(BOOTSTRAP_TRANSITION) == sentinel_pos


def test_render_bootstrap_no_separator_without_extra(tmp_path):
    result = _render(tmp_path, extra_prompt=None)
    assert BOOTSTRAP_TRANSITION not in result
    assert "## Workflow-specific instructions" not in result


_AGENT_GUIDE = Path(__file__).parent.parent / "docs" / "manual" / "agent-guide.md"
_RUNNER_SECTION_HEADING = "## Runner-provided vs workflow-provided instructions"


def _agent_guide_runner_section() -> str:
    text = _AGENT_GUIDE.read_text(encoding="utf-8")
    start = text.find(_RUNNER_SECTION_HEADING)
    assert start != -1, f"{_RUNNER_SECTION_HEADING!r} not found in agent-guide.md"
    next_section = text.find("\n## ", start + 1)
    return text[start:next_section] if next_section != -1 else text[start:]


def test_agent_guide_runner_section_has_startup_sequence_note():
    section = _agent_guide_runner_section()
    assert "startup sequence" in section.lower() or "AGENT_READY" in section


def test_agent_guide_runner_section_names_agent_ready_before_bus_wait():
    section = _agent_guide_runner_section()
    assert "AGENT_READY" in section
    agent_ready_pos = section.find("AGENT_READY")
    bus_pos = section.find("agent-bus wait")
    assert agent_ready_pos < bus_pos or bus_pos == -1


def test_render_bootstrap_includes_emit_only_runner_section(tmp_path):
    agent_name = "architect"
    result = render_bootstrap(
        workflow=_make_workflow(tmp_path),
        agent=_make_agent(name=agent_name),
        run_id="abc123",
        scope="test-workflow.abc123",
        bus_socket=Path("/fake/bus.sock"),
        events_log=Path("/fake/events.jsonl"),
        extra_prompt="WORKFLOW_SENTINEL_XYZ",
    )
    # Runner-provided contract appears before the workflow-specific section.
    assert "The runner drives the loop" in result
    assert result.find("The runner drives the loop") < result.find(BOOTSTRAP_TRANSITION)
    assert result.find("The runner drives the loop") < result.find("WORKFLOW_SENTINEL_XYZ")
    assert f"--source '{agent_name}'" in result
    assert "{agent_name}" not in result
