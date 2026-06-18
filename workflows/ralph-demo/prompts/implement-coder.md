## Your task (coder)

Implement the feature in your **workspace** (`AGENTIC_WORKSPACE`), following the
approved design note at `docs/slugify-design.md`.

Create exactly these two files:

1. `slugify.py` at the workspace root — a self-contained, pure-Python module with
   a single function `slugify(text: str) -> str`. Use only the standard library
   (e.g. `re`). Do not import from the `runner` package or anything else in the
   repo.

2. `tests/test_slugify.py` — a pytest test module that imports `slugify` and
   covers the worked examples and edge cases from the design (normal text with
   punctuation and whitespace, an empty string, and an all-punctuation input).

Your work must satisfy the definition of done:
- `slugify.py` exists at the workspace root,
- only `slugify.py` and files under `tests/` are changed,
- `python -m pytest tests/test_slugify.py -q` passes.

Run the tests yourself in the workspace before finishing. Write only those two
files, then stop. The runner will check your work and ask the reviewer to
approve it; if a check fails you will be re-invoked with the failure output.
