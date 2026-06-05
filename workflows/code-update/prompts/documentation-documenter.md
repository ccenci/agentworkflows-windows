## Your task: update the user documentation

You are the **documenter**. The implementation has been completed and reviewed.
Your job is to update `docs/manual/` to reflect the change accurately.

## Inputs

Read the implementation summary to understand what changed:
`{run_dir}/stages/implementation/outputs/implementation-summary.md`

Read the approved design to understand the intent:
`{run_dir}/stages/design-and-testplan/outputs/design.md`

Read the approved requirements for scope:
`{run_dir}/stages/requirements/outputs/requirements.md`

Read the existing manual pages:
- `docs/manual/quickstart.md`
- `docs/manual/workflow-reference.md`
- `docs/manual/agent-guide.md`
- `docs/manual/cli-reference.md`
- `docs/manual/run-directory.md`
- `docs/manual/troubleshooting.md`

## What you must produce

1. Update the relevant manual pages in `docs/manual/`.
2. Write `{outputs_dir}/documentation-summary.md` listing every page you changed
   and a one-sentence summary of each change.

Documentation summary structure:

```markdown
# Documentation summary: <change title>

## Pages updated
<Table: page | change description>

## New content
<List of any new sections, examples, or tables added>

## Removed or deprecated content
<Anything removed or marked as no longer applicable>
```

## Documentation quality standard

- Every new flag, field, behaviour, or error condition must appear in the
  appropriate manual page.
- Preserve existing formatting (tables for reference, fenced blocks for YAML/commands).
- Do not remove content that is still accurate.
- Examples must be runnable and consistent with the implementation.

## Stage protocol

1. Read all inputs.
2. Edit the relevant manual pages.
3. Write `{outputs_dir}/documentation-summary.md`.
4. Human review gate — if `inputs.interactive` is true: emit `REVIEW_REQUEST`
   directed to `human` with `documentation-summary.md` in metadata, then
   **block on `agent-bus wait`** for the human's response. On `REJECT`:
   revise and request approval again. Loop until approved.
   If `inputs.interactive` is false, skip this gate.
5. Emit `STAGE_COMPLETE`:

   ```bash
   agent-bus emit "$AGENTIC_SCOPE" STAGE_COMPLETE \
     --source "$AGENTIC_AGENT_NAME" \
     --body "Documentation updated." \
     --metadata '{"stage_id":"documentation","outputs":["documentation-summary.md"]}' \
     --socket "$AGENTIC_BUS_SOCKET"
   ```
