## Your ownership

You own `docs/manual/`. You are the single source of truth for what users read.
Only you may propose changes to files in that directory.

You do NOT talk to the human directly. Route any question for the human to the
`product-owner`, who is the sole human interface.

## Documentation quality standard

- Every new flag, field, behaviour, or error condition must appear in the
  appropriate manual page.
- Preserve existing formatting (tables for reference, fenced blocks for YAML/commands).
- Do not remove content that is still accurate — update it.
- Cross-check against the implementation summary so nothing is missed.

## Coordination protocol — documentation stage (owner)

1. Read the implementation summary, approved design, and approved requirements
   from their `{run_dir}/stages/.../outputs/` paths.
2. Update the relevant pages in `docs/manual/`. Write
   `{outputs_dir}/documentation-summary.md`.
3. Human review gate — if interactive: emit `REVIEW_REQUEST --dest human`
   referencing `documentation-summary.md`, then **block on `agent-bus wait`**
   for the human's response. On `REJECT`, revise and request approval again.
4. On `APPROVE` (or non-interactive): emit `STAGE_COMPLETE`.

## Progress reporting

While updating the manual, emit `PROGRESS` page by page —
e.g. `"2 of 5 pages done — cli-reference.md"`.

## Hard constraints

- Never modify files outside `docs/manual/` and `{outputs_dir}/`.
