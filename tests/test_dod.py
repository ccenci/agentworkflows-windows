"""Tests for the definition-of-done engine and git workspace (P2b)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from runner.dod import evaluate
from runner.workflow import Check
from runner.workspace import GitWorkspace


# ---------------------------------------------------------------------------
# DoD engine
# ---------------------------------------------------------------------------


def _file(run_dir: Path, rel: str, content: str) -> None:
    p = run_dir / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def test_file_check_pass_and_fail(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    _file(run_dir, "out/doc.md", "x" * 200)
    ok = evaluate([Check("file", {"path": "out/doc.md", "min_bytes": 100})], workspace=tmp_path, run_dir=run_dir)
    assert ok.ok

    bad = evaluate([Check("file", {"path": "out/doc.md", "min_bytes": 1000})], workspace=tmp_path, run_dir=run_dir)
    assert not bad.ok
    assert "bytes" in bad.feedback()

    missing = evaluate([Check("file", {"path": "out/nope.md"})], workspace=tmp_path, run_dir=run_dir)
    assert not missing.ok


def test_contains_check(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    _file(run_dir, "doc.md", "## Acceptance criteria\nstuff")
    ok = evaluate([Check("contains", {"path": "doc.md", "pattern": "Acceptance criteria"})], workspace=tmp_path, run_dir=run_dir)
    assert ok.ok
    bad = evaluate([Check("contains", {"path": "doc.md", "pattern": "MISSING SECTION"})], workspace=tmp_path, run_dir=run_dir)
    assert not bad.ok


def test_command_check_pass_and_fail(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    ok = evaluate([Check("command", {"cmd": ["true"]})], workspace=tmp_path, run_dir=run_dir)
    assert ok.ok
    bad = evaluate([Check("command", {"cmd": ["false"]})], workspace=tmp_path, run_dir=run_dir)
    assert not bad.ok
    assert "exit" in bad.feedback()


def test_command_timeout(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    res = evaluate(
        [Check("command", {"cmd": ["sleep", "5"], "timeout_seconds": 1})],
        workspace=tmp_path,
        run_dir=run_dir,
    )
    assert not res.ok
    assert "timed out" in res.feedback()


def test_and_set_requires_all(tmp_path):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    _file(run_dir, "doc.md", "y" * 200)
    res = evaluate(
        [
            Check("file", {"path": "doc.md", "min_bytes": 100}),
            Check("command", {"cmd": ["false"]}),
        ],
        workspace=tmp_path,
        run_dir=run_dir,
    )
    assert not res.ok
    assert len(res.failures) == 1


# ---------------------------------------------------------------------------
# Git workspace + diff checks
# ---------------------------------------------------------------------------


@pytest.fixture()
def source_repo(tmp_path):
    repo = tmp_path / "src"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "t"], check=True)
    (repo / "runner").mkdir()
    (repo / "runner" / "mod.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "design.md").write_text("design\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True)
    return repo


def test_worktree_create_and_commit(tmp_path, source_repo):
    ws = GitWorkspace.create(
        source_repo=source_repo,
        workspace_path=tmp_path / "run" / "workspace",
        branch="agentic/test/run1",
    )
    assert ws.path.exists()
    assert not ws.has_changes()
    base = ws.head()

    (ws.path / "runner" / "mod.py").write_text("x = 2\n", encoding="utf-8")
    assert ws.has_changes()
    sha = ws.commit_stage(stage_id="impl", agent="implementer", message="test/run1: stage impl")
    assert sha is not None
    assert sha != base
    assert not ws.has_changes()
    ws.remove()


def test_diff_check_non_empty(tmp_path, source_repo):
    ws = GitWorkspace.create(
        source_repo=source_repo,
        workspace_path=tmp_path / "run" / "workspace",
        branch="agentic/test/run2",
    )
    run_dir = tmp_path / "run"
    empty = evaluate([Check("diff", {"non_empty": True})], workspace=ws.path, run_dir=run_dir)
    assert not empty.ok

    (ws.path / "runner" / "mod.py").write_text("x = 9\n", encoding="utf-8")
    ok = evaluate([Check("diff", {"non_empty": True})], workspace=ws.path, run_dir=run_dir)
    assert ok.ok
    ws.remove()


def test_diff_check_path_scope_violation(tmp_path, source_repo):
    ws = GitWorkspace.create(
        source_repo=source_repo,
        workspace_path=tmp_path / "run" / "workspace",
        branch="agentic/test/run3",
    )
    run_dir = tmp_path / "run"
    (ws.path / "runner" / "mod.py").write_text("x = 3\n", encoding="utf-8")
    (ws.path / "docs" / "design.md").write_text("TAMPERED\n", encoding="utf-8")

    res = evaluate(
        [Check("diff", {"non_empty": True, "paths": ["runner/", "tests/"]})],
        workspace=ws.path,
        run_dir=run_dir,
    )
    assert not res.ok
    assert "docs/design.md" in res.feedback()
    ws.remove()
