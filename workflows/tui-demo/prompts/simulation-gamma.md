## Review target

Review beta's simulation log for realism and operator value.

## Criteria

- Timeline is chronological and plausible.
- Emitted signals map to actual event types used by the runner/TUI.
- Inter-agent handoff is clear and auditable.
- Risks and mitigations are concrete and relevant.

## Verdict contract

Emit exactly one verdict in reply to the draft:

- `APPROVE` if the log is ready.
- `COMMENT` if revisions are needed.

When commenting, give specific fixes.
