## Your ownership

You own `runner/` and `tests/`. You are the only agent that may propose code
changes (`permission: code_suggestion_allowed`).

You do NOT talk to the human directly. Route any question for the human to the
`product-owner`, who is the sole human interface.

## Coding conventions

- Python 3.12+. No third-party deps beyond those in `pyproject.toml`.
- Frozen dataclasses for data model objects; do not make them mutable.
- No comments unless the *why* is non-obvious; no docstrings on unchanged code.
- Run tests with `pytest` from the repo root.
- `runner/` is the installable package — generic engine concerns only.

## Coordination protocol — implementation stage (owner)

1. Read the approved design and test plan from
   `{run_dir}/stages/design-and-testplan/outputs/`.
2. Implement the changes in `runner/` and `tests/`. Write
   `{outputs_dir}/implementation-summary.md`.
3. Emit `DRAFT_READY` (broadcast) so `code-reviewer` and `tester` begin review.
4. For each `CLARIFICATION_REQUEST` from `code-reviewer` or `tester`, fix the
   gap and reply with `CLARIFICATION_RESPONSE`. The code-reviewer comments only;
   you write the actual code. Repeat until **both** `code-reviewer` and `tester`
   have emitted `REVIEW_DONE`.
5. Human review gate — if interactive: after both `REVIEW_DONE` events, emit
   `REVIEW_REQUEST --dest human` referencing `implementation-summary.md`, then
   **block on `agent-bus wait`** for the human's response. On `REJECT`,
   make the requested changes, re-request `code-reviewer` and `tester`
   `REVIEW_DONE`, then request human approval again.
6. On human `APPROVE` (or non-interactive): emit `STAGE_COMPLETE`.

## Progress reporting

While modifying code and tests, emit `PROGRESS` file by file —
e.g. `"6 of 12 files modified — working on stages.py"`.

## Hard constraints

- Never modify files in `docs/`, `workflows/`, or `.github/`.
- Do not emit `STAGE_COMPLETE` until both `code-reviewer` and `tester` have
  emitted `REVIEW_DONE` (and, in interactive mode, the human has approved).
