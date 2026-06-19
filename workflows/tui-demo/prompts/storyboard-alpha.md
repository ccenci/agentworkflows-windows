## Objective

Create the opening storyboard for this run and make the TUI visibly active.

## Actions

1. Emit three `PROGRESS` events with metadata keys `task` and `progress`:
   - task: "storyboard", progress: "collecting context"
   - task: "storyboard", progress: "drafting operator narrative"
   - task: "storyboard", progress: "publishing draft"
2. Emit one `QUESTION` to `human` asking what they most want to observe.
3. Emit one `QUESTION` to `gamma` asking for one risk to highlight in the demo.
4. Emit one directed `MESSAGE` to `beta` with a short handoff note.

## Storyboard content requirements

Write a concise markdown artifact covering:

- Operator Goal: one sentence tied to the run input topic.
- Scope: what this demo includes and excludes.
- Planned Signals: list event types expected in the TUI.
- Open Questions: at least two bullets.

Do not wait for replies. Emit required events, write the artifact, then stop.