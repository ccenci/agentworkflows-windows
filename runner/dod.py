"""Definition-of-done (DoD) check engine for producer tasks (RL-017).

Each check is deterministic and machine-checkable. Document-style checks
(`file`, `contains`, `json_schema`) resolve paths relative to the run directory;
workspace checks (`diff`, `command`) operate on the git worktree. Failures carry
truncated captured output that the runner folds into the producer's re-prompt.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import jsonschema

from .workflow import Check


_MAX_OUTPUT = 4000


def _truncate(text: str, limit: int = _MAX_OUTPUT) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n... (truncated, {len(text) - limit} more chars)"


@dataclass(frozen=True)
class CheckResult:
    kind: str
    ok: bool
    detail: str = ""


@dataclass(frozen=True)
class DodResult:
    ok: bool
    results: list[CheckResult] = field(default_factory=list)

    @property
    def failures(self) -> list[CheckResult]:
        return [r for r in self.results if not r.ok]

    def feedback(self) -> str:
        """Human-readable summary of failed checks for a re-prompt."""
        lines: list[str] = []
        for r in self.failures:
            lines.append(f"- check `{r.kind}` FAILED: {r.detail}" if r.detail else f"- check `{r.kind}` FAILED")
        return "\n".join(lines)


def evaluate(
    checks: Sequence[Check],
    *,
    workspace: Path,
    run_dir: Path,
    command_timeout_seconds: int = 600,
) -> DodResult:
    results = [
        _run_check(c, workspace=workspace, run_dir=run_dir, command_timeout_seconds=command_timeout_seconds)
        for c in checks
    ]
    return DodResult(ok=all(r.ok for r in results), results=results)


def _run_check(
    check: Check, *, workspace: Path, run_dir: Path, command_timeout_seconds: int
) -> CheckResult:
    handler = _HANDLERS.get(check.kind)
    if handler is None:
        return CheckResult(check.kind, False, f"unknown check kind {check.kind!r}")
    return handler(check.params, workspace, run_dir, command_timeout_seconds)


def _resolve_root(params: dict[str, Any], workspace: Path, run_dir: Path) -> Path:
    return workspace if params.get("root") == "workspace" else run_dir


def _check_file(params: dict[str, Any], workspace: Path, run_dir: Path, _t: int) -> CheckResult:
    rel = params.get("path")
    if not rel:
        return CheckResult("file", False, "missing 'path'")
    p = (_resolve_root(params, workspace, run_dir) / rel).resolve()
    if not p.exists():
        return CheckResult("file", False, f"{rel} does not exist")
    size = p.stat().st_size
    min_bytes = int(params.get("min_bytes", 0))
    if size < min_bytes:
        return CheckResult("file", False, f"{rel} is {size} bytes, need >= {min_bytes}")
    return CheckResult("file", True)


def _check_contains(params: dict[str, Any], workspace: Path, run_dir: Path, _t: int) -> CheckResult:
    rel = params.get("path")
    pattern = params.get("pattern")
    if not rel or pattern is None:
        return CheckResult("contains", False, "missing 'path' or 'pattern'")
    p = (_resolve_root(params, workspace, run_dir) / rel).resolve()
    if not p.exists():
        return CheckResult("contains", False, f"{rel} does not exist")
    text = p.read_text(encoding="utf-8", errors="replace")
    if re.search(pattern, text):
        return CheckResult("contains", True)
    return CheckResult("contains", False, f"{rel} does not match /{pattern}/")


def _check_json_schema(params: dict[str, Any], workspace: Path, run_dir: Path, _t: int) -> CheckResult:
    rel = params.get("path")
    if not rel:
        return CheckResult("json_schema", False, "missing 'path'")
    p = (run_dir / rel).resolve()
    if not p.exists():
        return CheckResult("json_schema", False, f"{rel} does not exist")
    schema = params.get("schema")
    if schema is None and params.get("schema_file"):
        schema_path = (run_dir / params["schema_file"]).resolve()
        if not schema_path.exists():
            return CheckResult("json_schema", False, f"schema_file {params['schema_file']} does not exist")
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
    if schema is None:
        return CheckResult("json_schema", False, "missing 'schema' or 'schema_file'")
    try:
        instance = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        return CheckResult("json_schema", False, f"{rel} is not valid JSON: {exc}")
    try:
        jsonschema.validate(instance=instance, schema=schema)
    except jsonschema.ValidationError as exc:
        return CheckResult("json_schema", False, _truncate(str(exc.message)))
    return CheckResult("json_schema", True)


def _changed_paths(workspace: Path) -> list[str]:
    # Stage everything first so new untracked files are visible to `git diff --staged`.
    subprocess.run(["git", "-C", str(workspace), "add", "-A"], check=False, capture_output=True)  # noqa: S603
    cp = subprocess.run(  # noqa: S603
        ["git", "-C", str(workspace), "diff", "--staged", "--name-only", "HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    paths: list[str] = []
    for line in cp.stdout.splitlines():
        path = line.strip()
        if path:
            paths.append(path)
    return paths


def _check_diff(params: dict[str, Any], workspace: Path, run_dir: Path, _t: int) -> CheckResult:
    changed = _changed_paths(workspace)
    if params.get("non_empty", True) and not changed:
        return CheckResult("diff", False, "no changes detected in the workspace")
    allowed = params.get("paths") or []
    if allowed:
        offenders = [c for c in changed if not any(c == a or c.startswith(a) for a in allowed)]
        if offenders:
            return CheckResult(
                "diff",
                False,
                f"changes outside allowed paths {allowed}: {sorted(offenders)}",
            )
    return CheckResult("diff", True)


def _check_command(params: dict[str, Any], workspace: Path, run_dir: Path, command_timeout_seconds: int) -> CheckResult:
    cmd = params.get("cmd")
    if not cmd:
        return CheckResult("command", False, "missing 'cmd'")
    timeout = int(params.get("timeout_seconds", command_timeout_seconds))
    shell = isinstance(cmd, str)
    try:
        cp = subprocess.run(  # noqa: S603
            cmd,
            cwd=str(workspace),
            check=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            shell=shell,
        )
    except subprocess.TimeoutExpired:
        return CheckResult("command", False, f"command timed out after {timeout}s")
    if cp.returncode != 0:
        output = _truncate((cp.stdout or "") + "\n" + (cp.stderr or ""))
        return CheckResult("command", False, f"exit {cp.returncode}\n{output}")
    return CheckResult("command", True)


_HANDLERS = {
    "file": _check_file,
    "contains": _check_contains,
    "json_schema": _check_json_schema,
    "diff": _check_diff,
    "command": _check_command,
}
