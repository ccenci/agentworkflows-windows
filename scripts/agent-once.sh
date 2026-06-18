#!/usr/bin/env bash
# One-shot agent invocation for the Ralph-loop runner.
#
# The RUNNER owns the loop: it builds a prompt, runs this script for exactly ONE
# Copilot turn, then checks the bus for the required emission and re-invokes if
# needed. This script does NOT wait or poll the bus — it runs one turn and exits.
#
# The prompt is read from stdin. A stable per-agent Copilot session id is reused
# across invocations for memory continuity.
#
# Required env (set by the runner): AGENTIC_AGENT_NAME, AGENTIC_RUN_DIR.
# Optional: AGENTIC_WORKSPACE (defaults to AGENTIC_RUN_DIR).
set -euo pipefail

: "${AGENTIC_AGENT_NAME:?missing AGENTIC_AGENT_NAME}"
: "${AGENTIC_RUN_DIR:?missing AGENTIC_RUN_DIR}"

AGENT_DIR="${AGENTIC_RUN_DIR}/agents/${AGENTIC_AGENT_NAME}"
mkdir -p "$AGENT_DIR"

SID_FILE="$AGENT_DIR/session-id"
if [[ ! -f "$SID_FILE" ]]; then
  python3 -c 'import uuid; print(uuid.uuid4())' > "$SID_FILE"
fi
SESSION_ID="$(cat "$SID_FILE")"

WORKSPACE="${AGENTIC_WORKSPACE:-$AGENTIC_RUN_DIR}"
PROMPT="$(cat -)"

copilot \
  --no-color \
  --allow-all-tools \
  --allow-all-paths \
  --add-dir "$WORKSPACE" \
  --add-dir "$AGENTIC_RUN_DIR" \
  --session-id "$SESSION_ID" \
  -p "$PROMPT" \
  >> "$AGENT_DIR/copilot.log" 2>&1
