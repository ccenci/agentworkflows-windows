## Your task: review the implementation against the test plan

You are the **tester**. The implementer has completed the code changes. Your
job is to verify the implementation satisfies the test plan.

## Inputs

Read the implementation summary:
`{run_dir}/stages/implementation/outputs/implementation-summary.md`

Read the approved test plan:
`{run_dir}/stages/design-and-testplan/outputs/testplan.md`

Read the approved requirements for context:
`{run_dir}/stages/requirements/outputs/requirements.md`

Inspect the actual changed files described in the implementation summary.

## Review criteria

For each test case in the test plan:

- Is the corresponding code or test present?
- Does the implementation match the design? If not, is the deviation justified?
- Are the regression tests still intact?
- Is the definition of done satisfied?

## Stage protocol

1. Wait for `DRAFT_READY` from `implementer`.
2. Read your inputs and the changed files.
3. For each gap, emit `CLARIFICATION_REQUEST` directed to `implementer`:

   ```bash
   agent-bus emit "$AGENTIC_SCOPE" CLARIFICATION_REQUEST \
     --source "$AGENTIC_AGENT_NAME" \
     --dest "implementer" \
     --body "<describe the gap and what is needed to fix it>" \
     --metadata '{"stage_id":"implementation"}' \
     --socket "$AGENTIC_BUS_SOCKET"
   ```

4. Wait for `CLARIFICATION_RESPONSE`. Re-check the relevant code.
5. Repeat until all test cases are satisfied and definition of done is met.
6. Emit `REVIEW_DONE` directed to `implementer`:

   ```bash
   agent-bus emit "$AGENTIC_SCOPE" REVIEW_DONE \
     --source "$AGENTIC_AGENT_NAME" \
     --dest "implementer" \
     --body "Implementation satisfies the test plan. Definition of done met." \
     --metadata '{"stage_id":"implementation"}' \
     --socket "$AGENTIC_BUS_SOCKET"
   ```

Do NOT emit `STAGE_COMPLETE`. Only the implementer closes this stage.
