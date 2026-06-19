## Objective

Publish a review-gate artifact. The runner will handle the human approval gate.

## Actions

1. Read prior stage artifacts (storyboard and simulation log).
2. Emit one `PROGRESS` event with:
   - task: "review-gate"
   - progress: "preparing human gate"
3. Write the review-gate artifact and stop; do not emit a separate human approval request.

## Review-gate content requirements

Write a markdown artifact with:

- Scope reviewed
- Key evidence from earlier artifacts
- Verdict: one line beginning with `Verdict:`
- Follow-ups (if any)

The runner will request human approval after your artifact passes the DoD.
Do not wait on bus events. Emit the progress event, write the artifact, and stop.
