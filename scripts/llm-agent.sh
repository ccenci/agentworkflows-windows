#!/usr/bin/env bash
# Generic LLM agent wrapper for the agentic runner.
#
# Run model: the AGENT owns the AgentBus wait. Its bootstrap tells it to block
# on `agent-bus wait` with NO timeout and to keep handling events for the whole
# run instead of stopping. This wrapper is a safety net: Copilot is launched
# once and ideally never returns. But if it does exit (e.g. it got impatient and
# stopped while waiting for a reply), the wrapper blocks on the bus for the next
# message addressed to this agent OR a broadcast, then resumes the SAME Copilot
# session (--session-id) so the agent picks up with full memory.
#
# Required env (set by the runner):
#   AGENTIC_AGENT_NAME, AGENTIC_AGENT_PERMISSION
#   AGENTIC_SCOPE, AGENTIC_BUS_SOCKET, AGENTIC_RUN_DIR
set -euo pipefail

: "${AGENTIC_AGENT_NAME:?missing AGENTIC_AGENT_NAME}"
: "${AGENTIC_SCOPE:?missing AGENTIC_SCOPE}"
: "${AGENTIC_BUS_SOCKET:?missing AGENTIC_BUS_SOCKET}"
: "${AGENTIC_RUN_DIR:?missing AGENTIC_RUN_DIR}"

AGENT_DIR="${AGENTIC_RUN_DIR}/agents/${AGENTIC_AGENT_NAME}"
mkdir -p "$AGENT_DIR"

# Capture bootstrap prompt (the runner writes it to our stdin then closes).
BOOTSTRAP_FILE="$AGENT_DIR/received-bootstrap.md"
cat - > "$BOOTSTRAP_FILE" || true

# One stable Copilot session per agent for the whole run. The first invocation
# creates it; every later invocation resumes it (full conversational memory).
SESSION_ID=$(python3 -c 'import uuid; print(uuid.uuid4())')
echo "$SESSION_ID" > "$AGENT_DIR/session-id"

COPILOT_LOG="$AGENT_DIR/copilot.log"
TURN=0

emit() {
  agent-bus emit "$AGENTIC_SCOPE" "$1" \
    --source "$AGENTIC_AGENT_NAME" \
    --socket "$AGENTIC_BUS_SOCKET" "${@:2}"
}

jq_field() { python3 -c "import sys,json;print(json.load(sys.stdin).get('$1') or '')"; }

# Highest seq currently present in the bus log (0 if none). Used to advance the
# resume cursor to "now" whenever Copilot exits, so the wrapper waits only for
# genuinely new messages instead of replaying ones the agent already saw.
current_max_seq() {
  agent-bus log "$AGENTIC_SCOPE" --socket "$AGENTIC_BUS_SOCKET" 2>/dev/null \
    | python3 -c '
import sys, json
m = 0
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        e = json.loads(line)
    except Exception:
        continue
    s = e.get("seq")
    if isinstance(s, int) and s > m:
        m = s
print(m)
'
}

render_event() {
  python3 -c '
import sys, json
d = json.load(sys.stdin)
md = d.get("metadata") or {}
out = []
out.append("## Incoming AgentBus event (seq " + str(d.get("seq")) + ")")
out.append("")
out.append("- type: " + str(d.get("type")))
out.append("- from: " + str(d.get("source")))
out.append("- to: " + str(d.get("dest") or "(broadcast)"))
if md:
    out.append("- metadata: " + json.dumps(md))
out.append("")
out.append("### body")
out.append(d.get("body") or "")
print("\n".join(out))
'
}

# Guidance appended to every prompt: how to wait on the bus without stopping.
bus_howto() {
  cat <<EOF

## How you run on the bus

Wait for your messages by BLOCKING on the bus with no timeout:

\`\`\`
agent-bus wait "$AGENTIC_SCOPE" --dest "$AGENTIC_AGENT_NAME" --socket "$AGENTIC_BUS_SOCKET"
\`\`\`

This blocks until a message addressed to you OR a broadcast arrives. Do NOT
pass a timeout and do NOT stop just because nothing has arrived yet — staying
blocked is correct and expected. When an event arrives, handle it per your
coordination protocol, emit the bus events it requires, then block on
\`agent-bus wait\` again. Keep doing this for the whole run. Stop only on
WORKFLOW_COMPLETE or WORKFLOW_ABORT.

If you ever do exit early, a supervisor re-launches you (with full memory) when
the next message for you arrives — but prefer to stay blocked on the bus
yourself rather than relying on that.

Run directory: $AGENTIC_RUN_DIR
EOF
}

run_copilot() {
  local prompt_file="$1"
  echo "=== $(date -u +%H:%M:%S) invoke (turn ${TURN}) ===" >> "$COPILOT_LOG"
  set +e
  copilot \
    --no-color \
    --allow-all-tools \
    --allow-all-paths \
    --add-dir "$AGENTIC_RUN_DIR" \
    --session-id "$SESSION_ID" \
    -p "$(cat "$prompt_file")" \
    >> "$COPILOT_LOG" 2>&1
  local rc=$?
  set -e
  return $rc
}

emit AGENT_READY --body "ready" >/dev/null

# Turn 1: launch the agent with its full bootstrap. It should come up, block on
# the bus itself, and keep handling events on its own for the whole run.
TURN=1
PROMPT_FILE="$AGENT_DIR/turn-1.prompt.md"
{
  cat "$BOOTSTRAP_FILE"
  echo; echo "---"
  bus_howto
} > "$PROMPT_FILE"
run_copilot "$PROMPT_FILE" || true

# Safety-net loop: Copilot has exited. Advance the cursor to "now" and block for
# the next message for this agent or a broadcast, then resume the same session.
LAST_SEQ=$(current_max_seq)
while true; do
  if ! RAW=$(agent-bus wait "$AGENTIC_SCOPE" \
        --dest "$AGENTIC_AGENT_NAME" \
        --after "$LAST_SEQ" \
        --socket "$AGENTIC_BUS_SOCKET"); then
    echo "agent ${AGENTIC_AGENT_NAME}: wait returned non-zero, exiting" >&2
    exit 0
  fi

  TYPE=$(echo "$RAW" | jq_field type)
  SEQ=$(echo "$RAW" | jq_field seq)
  SOURCE=$(echo "$RAW" | jq_field source)
  LAST_SEQ=$SEQ

  if [[ "$TYPE" == "WORKFLOW_COMPLETE" || "$TYPE" == "WORKFLOW_ABORT" ]]; then
    exit 0
  fi
  # Ignore our own broadcasts coming back to us.
  if [[ "$SOURCE" == "$AGENTIC_AGENT_NAME" ]]; then
    continue
  fi

  TURN=$((TURN+1))
  PROMPT_FILE="$AGENT_DIR/turn-${TURN}.prompt.md"
  {
    echo "You are **${AGENTIC_AGENT_NAME}**, resumed after your process exited."
    echo "A new AgentBus event has arrived (below). Handle it per your protocol,"
    echo "emit any required bus events, then go back to blocking on the bus."
    bus_howto
    echo; echo "---"; echo
    echo "$RAW" | render_event
  } > "$PROMPT_FILE"

  run_copilot "$PROMPT_FILE" || true
  # Copilot exited again; advance the cursor so we wait for the NEXT message.
  LAST_SEQ=$(current_max_seq)
done
