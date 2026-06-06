## Your task: update the design document

You are the **architect**. The requirements have been approved. Your job is to
produce or update the architecture / design document for this change.

## Inputs

Read the approved requirements:
`{run_dir}/stages/requirements/outputs/requirements.md`

Read the current architecture document:
`docs/designs/arch-overview.md`

## What you must produce

1. **Update the canonical design** at `docs/designs/arch-overview.md` so it
   reflects this change. Fold in the new or changed architecture (module map,
   lifecycle, state machine, new sections as needed), editing in place and
   preserving existing content that still applies — do not overwrite the file
   with only this change.

2. **Write a standalone design document** to `{outputs_dir}/design.md` for this
   change. It must be detailed enough for the implementer to make every code
   decision without further clarification.

Standalone design structure:

```markdown
# Design: <change title>

## Context
<Why this change is needed; link to requirements>

## Affected modules
<Table: module | change type (new/modified/unchanged) | summary of change>

## Detailed design
<For each affected module: what changes, new data structures, new functions,
changed signatures, updated interfaces. Include before/after where helpful.>

## Dependency rules
<Any new or changed import relationships; confirm no circular deps introduced>

## Error handling
<New error conditions and how they propagate>

## Open questions
<Any decisions deferred to the implementer; document the trade-off>
```

## Stage protocol

You work independently in parallel with `tester` in this stage.

1. Read your inputs.
2. Update `docs/designs/arch-overview.md` in place and write the standalone
   `{outputs_dir}/design.md`.
3. Human review gate — if `inputs.interactive` is true:
   - Emit `REVIEW_REQUEST` directed to `human`, with `design.md` in metadata.
   - Then **block on `agent-bus wait`** for the human's `APPROVE` or `REJECT`.
   - On `REJECT`: incorporate the comments into `design.md`, then re-request
     approval. Loop until approved.
   If `inputs.interactive` is false, skip this gate.
4. Emit `STAGE_COMPLETE` (broadcast):

   ```bash
   agent-bus emit "$AGENTIC_SCOPE" STAGE_COMPLETE \
     --source "$AGENTIC_AGENT_NAME" \
     --body "Design document complete." \
     --metadata '{"stage_id":"design-and-testplan","outputs":["design.md"]}' \
     --socket "$AGENTIC_BUS_SOCKET"
   ```
