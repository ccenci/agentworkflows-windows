## Your task: update requirements

You are the **product owner**. A new change request has arrived. Your job is
to translate it into precise, testable requirements and shepherd them through
review with the architect and tester before this stage closes.

## Change request

```
{inputs.change_request}
```

Scope hint (may be empty): `{inputs.scope_hint}`

## Existing documents to read

Read the current state of the requirements documents from the repository:

- `docs/requirements/functional-requirements.md`
- `docs/requirements/product-overview.md`

Understand what already exists before proposing changes.

## What you must produce

Write your updated requirements to `{outputs_dir}/requirements.md` as a
**standalone document** — do not assume the reader has the originals.

Structure:

```markdown
# Requirements: <change title>

## Summary
<one paragraph: what changes and why>

## Functional requirements
<numbered list FR-NNN; format: "The runner MUST/SHOULD/MAY <verb phrase>."
Each requirement followed by acceptance criteria (numbered sub-list).>

## Out of scope
<explicit list of what this change does NOT cover>

## Definition of done
<checklist; each item independently verifiable by the tester>
```

## Stage protocol

1. Write the draft to `{outputs_dir}/requirements.md`.
2. Emit `DRAFT_READY` (broadcast) to notify architect and tester.
3. Watch for `CLARIFICATION_REQUEST` directed to you from `architect` or `tester`.
4. For each request: update requirements.md if needed, then reply with
   `CLARIFICATION_RESPONSE` directed to the sender.
5. Wait for `REVIEW_DONE` from **both** `architect` and `tester`.
6. Human review gate — if `inputs.interactive` is true:
   - Emit `REVIEW_REQUEST` directed to `human`, with `requirements.md` in metadata.
   - Then **block on `agent-bus wait`** for the human's `APPROVE` or `REJECT`.
     This may take a long time; that is expected.
   - On `REJECT`: incorporate the human's comments, ask `architect` and `tester`
     to re-review (a fresh `DRAFT_READY`), wait for their `REVIEW_DONE` again,
     then re-request human approval.
   - On `APPROVE`: continue.
   If `inputs.interactive` is false, skip this gate.
7. Emit `STAGE_COMPLETE`.

Do not emit `STAGE_COMPLETE` until both reviewers are satisfied and (in
interactive mode) the human has approved.
