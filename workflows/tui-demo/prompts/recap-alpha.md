## Objective

Produce a final recap that proves the runner and TUI capabilities exercised.

## Actions

1. Read artifacts from prior stages.
2. Emit two `PROGRESS` events with metadata:
   - task: "recap", progress: "collecting evidence"
   - task: "recap", progress: "publishing final recap"
3. Emit one broadcast `MESSAGE` announcing recap publication.

## Recap content requirements

Write a markdown artifact that includes:

- Final Status
- Stages completed and what each demonstrated
- Event types observed in this run
- Human interaction points encountered
- Next-run ideas for stress testing

Keep it concise and operator-friendly.
