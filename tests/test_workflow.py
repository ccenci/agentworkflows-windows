"""Tests for runner workflow loading + schema validation."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from runner.workflow import WorkflowError, load_workflow, normalize_inputs


def write_yaml(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "workflow.yaml"
    p.write_text(textwrap.dedent(body), encoding="utf-8")
    return p


VALID_DOC = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: demo
  description: tiny
inputs:
  - name: target
    required: true
agents:
  - name: a
    role: reviewer
    permission: review_only
    model:
      name: dummy
  - name: b
    role: reviewer
    model:
      name: dummy
stages:
  - id: only
    instructions:
      a: prompts/a.md
      b: prompts/b.md
    completion:
      events:
        - type: STAGE_COMPLETE
          source: [a, b]
artifacts:
  - name: report
    path: artifacts/report.md
"""


def test_load_valid_workflow(tmp_path):
    p = write_yaml(tmp_path, VALID_DOC)
    wf = load_workflow(p)
    assert wf.name == "demo"
    assert {a.name for a in wf.agents} == {"a", "b"}
    assert len(wf.stages) == 1
    assert set(wf.stages[0].agents) == {"a", "b"}


def test_unknown_agent_in_stage_rejected(tmp_path):
    bad = VALID_DOC.replace("b: prompts/b.md", "ghost: prompts/ghost.md")
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_duplicate_agent_names_rejected(tmp_path):
    bad = VALID_DOC.replace(
        "  - name: b\n    role: reviewer\n    model:\n      name: dummy\n",
        "  - name: a\n    role: reviewer\n    model:\n      name: dummy\n",
    )
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_bad_apiversion_rejected(tmp_path):
    bad = VALID_DOC.replace("agentic.ciena.com/v1", "agentic.ciena.com/v999")
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_stage_with_no_agents_rejected(tmp_path):
    bad = VALID_DOC.replace(
        "    instructions:\n      a: prompts/a.md\n      b: prompts/b.md\n",
        "",
    )
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_normalize_inputs_required_missing(tmp_path):
    p = write_yaml(tmp_path, VALID_DOC)
    wf = load_workflow(p)
    with pytest.raises(WorkflowError):
        normalize_inputs(wf, {})


def test_normalize_inputs_supplied(tmp_path):
    p = write_yaml(tmp_path, VALID_DOC)
    wf = load_workflow(p)
    out = normalize_inputs(wf, {"target": "x"})
    assert out == {"target": "x"}
