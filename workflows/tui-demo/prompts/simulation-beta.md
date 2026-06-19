## Objective

Produce a simulation log that demonstrates mid-run activity and handoffs.

## Actions

1. Read the storyboard artifact from the previous stage.
2. Emit two `PROGRESS` events with metadata:
   - task: "simulation", progress: "building timeline"
   - task: "simulation", progress: "emitting handoff"
3. Emit one directed `MESSAGE` to `gamma` describing what should be reviewed.
4. Emit one `QUESTION` to `human` asking whether to prioritize reliability or observability in this run.

## Simulation log content requirements

Write a markdown artifact with these sections:

- Timeline
- Signals emitted (include PROGRESS, MESSAGE, QUESTION)
- Inter-agent message emitted
- Risks and mitigations

Do not wait for responses. Emit events, write the artifact, and stop.
