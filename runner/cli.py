"""Runner CLI."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Annotated

import typer

from .run import execute
from .workflow import WorkflowError, load_workflow


app = typer.Typer(name="runner", help="Agentic workflow runner.", no_args_is_help=True)


@app.command()
def run(
    workflow_path: Annotated[Path, typer.Argument(help="Path to workflow.yaml.")],
    input: Annotated[
        Path | None, typer.Option("--input", "-i", help="Path to inputs YAML.")
    ] = None,
    run_dir: Annotated[
        Path, typer.Option("--run-dir", "-r", help="Run directory (created if missing).")
    ] = Path("./run"),
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Validate and render, don't execute.")] = False,
    interactive: Annotated[
        bool, typer.Option("--interactive", help="Join the bus as 'human' and open the interactive mail-reader UI.")
    ] = False,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume",
            help="Reuse an existing run directory, skipping stages that already completed (status.json ok).",
        ),
    ] = False,
    log_level: Annotated[str, typer.Option("--log-level", help="Log verbosity.")] = "info",
) -> None:
    """Execute a workflow."""
    logging.basicConfig(
        level=getattr(logging, log_level.upper(), logging.INFO),
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
    )
    result = execute(
        workflow_path=workflow_path,
        inputs_path=input,
        run_dir=run_dir,
        dry_run=dry_run,
        interactive=interactive,
        resume=resume,
    )
    if result.ok:
        typer.echo(f"OK: run {result.run_id}")
        raise typer.Exit(code=0)
    typer.echo(f"FAILED: {result.reason}", err=True)
    raise typer.Exit(code=1)


@app.command()
def validate(
    workflow_path: Annotated[Path, typer.Argument(help="Path to workflow.yaml.")],
) -> None:
    """Validate a workflow YAML against the schema."""
    try:
        wf = load_workflow(workflow_path)
    except WorkflowError as exc:
        typer.echo(f"INVALID: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(f"OK: workflow={wf.name} agents={len(wf.agents)} stages={len(wf.stages)}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
