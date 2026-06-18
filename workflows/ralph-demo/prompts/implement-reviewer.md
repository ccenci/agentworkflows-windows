## Your task (reviewer)

Review the coder's implementation in the workspace: `slugify.py` and
`tests/test_slugify.py`. Check that:

- `slugify` implements the approved design's rules correctly,
- it is self-contained and uses only the standard library,
- the test covers the documented examples and edge cases,
- the change is confined to `slugify.py` and `tests/`.

You may run `python -m pytest tests/test_slugify.py -q` in the workspace to
confirm. If acceptable, emit `APPROVE`. Otherwise emit `COMMENT` with specific,
actionable feedback. Emit exactly one verdict in reply to the draft seq the
runner gave you, then stop. (You are review_only — do not edit files.)
