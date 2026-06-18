"""Git workspace management for code-producing runs (RL-018).

The runner operates on a dedicated git worktree checked out on a per-run branch
so the user's working tree is never touched. Each approved stage produces exactly
one commit; the commit SHA pins that stage's deliverable as the baseline the next
stage measures against. The branch is never pushed.
"""

from __future__ import annotations

import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path


LOG = logging.getLogger(__name__)


class WorkspaceError(RuntimeError):
    """Raised when a git workspace operation fails."""


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    cp = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],
        check=False,
        capture_output=True,
        text=True,
    )
    if check and cp.returncode != 0:
        raise WorkspaceError(
            f"git {' '.join(args)} failed (rc={cp.returncode}): {cp.stderr.strip()}"
        )
    return cp


@dataclass
class GitWorkspace:
    """A per-run git worktree on a dedicated branch."""

    source_repo: Path
    path: Path
    branch: str

    @classmethod
    def create(cls, *, source_repo: Path, workspace_path: Path, branch: str) -> "GitWorkspace":
        source_repo = source_repo.resolve()
        workspace_path = workspace_path.resolve()
        if (workspace_path / ".git").exists():
            cp = _git(workspace_path, "rev-parse", "--abbrev-ref", "HEAD", check=False)
            current_branch = cp.stdout.strip() if cp.returncode == 0 else ""
            if current_branch != branch:
                raise WorkspaceError(
                    f"existing workspace at {workspace_path} is on branch {current_branch!r}, expected {branch!r}"
                )
            LOG.info("reusing existing git worktree at %s on branch %s", workspace_path, branch)
            return cls(source_repo=source_repo, path=workspace_path, branch=branch)

        # Base the worktree on the current HEAD of the source repo.
        head = _git(source_repo, "rev-parse", "HEAD").stdout.strip()
        branch_ref = f"refs/heads/{branch}"
        branch_exists = _git(source_repo, "show-ref", "--verify", "--quiet", branch_ref, check=False).returncode == 0
        if branch_exists:
            _git(source_repo, "worktree", "add", str(workspace_path), branch, check=True)
            LOG.info("created git worktree at %s on existing branch %s", workspace_path, branch)
        else:
            _git(
                source_repo,
                "worktree",
                "add",
                "-b",
                branch,
                str(workspace_path),
                head,
                check=True,
            )
            LOG.info("created git worktree at %s on branch %s (base %s)", workspace_path, branch, head[:12])
        return cls(source_repo=source_repo, path=workspace_path, branch=branch)

    def head(self) -> str:
        return _git(self.path, "rev-parse", "HEAD").stdout.strip()

    def has_changes(self) -> bool:
        return bool(_git(self.path, "status", "--porcelain", "-uall").stdout.strip())

    def commit_stage(self, *, stage_id: str, agent: str, message: str) -> str | None:
        """Stage all changes and create one commit. Returns the SHA, or None if
        there was nothing to commit."""
        if not self.has_changes():
            LOG.info("stage %s: no workspace changes to commit", stage_id)
            return None
        _git(self.path, "add", "-A")
        _git(
            self.path,
            "-c",
            "user.name=agentic-runner",
            "-c",
            "user.email=agentic-runner@localhost",
            "commit",
            "-m",
            message,
            check=True,
        )
        sha = self.head()
        LOG.info("stage %s committed by %s -> %s", stage_id, agent, sha[:12])
        return sha

    def remove(self) -> None:
        """Unregister and delete the worktree directory (cleanup/tests only). The
        branch itself persists in the source repo. Normal run teardown does NOT
        call this — the worktree is left for the human to inspect (RL-018.6).
        Best-effort; never raises."""
        try:
            _git(self.source_repo, "worktree", "remove", "--force", str(self.path), check=False)
        except Exception:  # noqa: BLE001
            LOG.debug("worktree remove failed (left in place)", exc_info=True)
