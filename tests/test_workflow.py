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


# ---------------------------------------------------------------------------
# Ralph-loop task model (RL-002, RL-012, RL-016, RL-017)
# ---------------------------------------------------------------------------

TASK_DOC = """\
apiVersion: agentic.ciena.com/v1
kind: Workflow
metadata:
  name: demo
agents:
  - name: po
    model:
      name: dummy
  - name: arch
    model:
      name: dummy
  - name: qa
    model:
      name: dummy
stages:
  - id: requirements
    tasks:
      - agent: po
        type: producer
        artifact: stages/requirements/outputs/requirements.md
        instructions: prompts/po.md
        approvals: [arch, qa]
        dod:
          - kind: file
            path: stages/requirements/outputs/requirements.md
            min_bytes: 100
      - agent: arch
        type: reviewer
        reviews: po
        instructions: prompts/arch.md
      - agent: qa
        type: responder
        answers: [QUESTION]
        instructions: prompts/qa.md
"""


def test_load_task_based_stage(tmp_path):
    from runner.workflow import Archetype

    p = write_yaml(tmp_path, TASK_DOC)
    wf = load_workflow(p)
    stage = wf.stages[0]
    assert [t.agent for t in stage.tasks] == ["po", "arch", "qa"]
    assert stage.agents == ["po", "arch", "qa"]
    prod = stage.producer
    assert prod is not None
    assert prod.archetype is Archetype.PRODUCER
    assert prod.approvals == ("arch", "qa")
    assert len(prod.dod) == 1
    assert prod.dod[0].kind == "file"
    assert prod.dod[0].params["min_bytes"] == 100


def test_two_producers_rejected(tmp_path):
    bad = TASK_DOC.replace(
        "      - agent: arch\n        type: reviewer\n        reviews: po\n",
        "      - agent: arch\n        type: producer\n        artifact: x.md\n        dod:\n          - kind: file\n            path: x.md\n",
    )
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_zero_producers_rejected(tmp_path):
    bad = TASK_DOC.replace(
        "      - agent: po\n        type: producer\n        artifact: stages/requirements/outputs/requirements.md\n        instructions: prompts/po.md\n        approvals: [arch, qa]\n        dod:\n          - kind: file\n            path: stages/requirements/outputs/requirements.md\n            min_bytes: 100\n",
        "      - agent: po\n        type: responder\n        answers: [QUESTION]\n",
    )
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_producer_without_dod_rejected(tmp_path):
    bad = TASK_DOC.replace(
        "        dod:\n          - kind: file\n            path: stages/requirements/outputs/requirements.md\n            min_bytes: 100\n",
        "",
    )
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_reviewer_without_reviews_rejected(tmp_path):
    bad = TASK_DOC.replace("        reviews: po\n", "")
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_approval_referencing_non_task_agent_rejected(tmp_path):
    bad = TASK_DOC.replace("approvals: [arch, qa]", "approvals: [arch, ghost]")
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_unknown_archetype_rejected(tmp_path):
    bad = TASK_DOC.replace("type: responder", "type: wizard")
    p = write_yaml(tmp_path, bad)
    with pytest.raises(WorkflowError):
        load_workflow(p)


def test_bound_defaults_present(tmp_path):
    p = write_yaml(tmp_path, TASK_DOC)
    wf = load_workflow(p)
    assert wf.defaults.reprompt_cap == 3
    assert wf.defaults.review_round_cap == 3
    assert wf.defaults.command_timeout_seconds == 600

