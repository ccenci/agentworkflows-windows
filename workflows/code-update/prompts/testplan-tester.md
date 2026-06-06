## Your task: update the acceptance test plan

You are the **tester**. The requirements have been approved. Your job is to
produce or update the acceptance test plan for this change.

## Inputs

Read the approved requirements:
`{run_dir}/stages/requirements/outputs/requirements.md`

Read the current test plan for context:
`docs/testplans/acceptance-test-plan.md`

Also read the current test suite structure:
`tests/` (directory listing and test file names)

## What you must produce

1. **Update the canonical test plan** at
   `docs/testplans/acceptance-test-plan.md` so it reflects this change. Fold in
   new acceptance test suites (e.g. `ATP-NNN`), update the requirement
   traceability matrix, and edit in place — preserve existing content that still
   applies; do not overwrite the file with only this change.

2. **Write a standalone test plan** to `{outputs_dir}/testplan.md` for this
   change. It must map every acceptance criterion in the requirements to one or
   more test cases.

Standalone test-plan structure:

```markdown
# Test plan: <change title>

## Quality gates
<Table: priority P0/P1/P2 | gate description>

## Test cases
<Table per FR: FR-ID | test case ID | description | input | expected output |
pass/fail criterion | automated (yes/no)>

## Regression tests
<List of existing tests that must continue to pass; confirm no behaviour change>

## Definition of done
<Checklist: every item must be true before implementation is considered complete>
```

## Stage protocol

You work independently in parallel with `architect` in this stage.

1. Read your inputs.
2. Update `docs/testplans/acceptance-test-plan.md` in place and write the
   standalone `{outputs_dir}/testplan.md`.
3. Human review gate — if `inputs.interactive` is true:
   - Emit `REVIEW_REQUEST` directed to `human`, with `testplan.md` in metadata.
   - Then **block on `agent-bus wait`** for the human's `APPROVE` or `REJECT`.
   - On `REJECT`: incorporate the comments into `testplan.md`, then re-request
     approval. Loop until approved.
   If `inputs.interactive` is false, skip this gate.
4. Emit `STAGE_COMPLETE` (broadcast):

   ```bash
   agent-bus emit "$AGENTIC_SCOPE" STAGE_COMPLETE \
     --source "$AGENTIC_AGENT_NAME" \
     --body "Test plan complete." \
     --metadata '{"stage_id":"design-and-testplan","outputs":["testplan.md"]}' \
     --socket "$AGENTIC_BUS_SOCKET"
   ```
