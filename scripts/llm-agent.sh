#!/usr/bin/env bash
# Generic LLM agent wrapper for the agentic runner.
#
# Reads the standard bootstrap prompt on stdin (closed by the runner after
# write), joins AgentBus, then loops on STAGE_INSTRUCTION events. Each
# stage instruction triggers a non-interactive `copilot -p "<prompt>"`
# invocation with the combined bootstrap + stage instruction.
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

emit() {
  agent-bus emit "$AGENTIC_SCOPE" "$1" \
    --source "$AGENTIC_AGENT_NAME" \
    --socket "$AGENTIC_BUS_SOCKET" "${@:2}"
}

emit AGENT_READY --body "ready" >/dev/null

LAST_SEQ=0
while true; do
  if ! RAW=$(agent-bus wait "$AGENTIC_SCOPE" \
        --type STAGE_INSTRUCTION \
        --type WORKFLOW_COMPLETE \
        --type WORKFLOW_ABORT \
        --dest "$AGENTIC_AGENT_NAME" \
        --after "$LAST_SEQ" \
        --socket "$AGENTIC_BUS_SOCKET" \
        --timeout 1800); then
    echo "agent ${AGENTIC_AGENT_NAME}: wait timeout" >&2
    exit 0
  fi

  TYPE=$(echo "$RAW" | python3 -c 'import sys,json; print(json.load(sys.stdin)["type"])')
  SEQ=$(echo "$RAW" | python3 -c 'import sys,json; print(json.load(sys.stdin)["seq"])')
  LAST_SEQ=$SEQ

  if [[ "$TYPE" == "WORKFLOW_COMPLETE" || "$TYPE" == "WORKFLOW_ABORT" ]]; then
    exit 0
  fi

  STAGE_ID=$(echo "$RAW" | python3 -c 'import sys,json; d=json.load(sys.stdin); print((d.get("metadata") or {}).get("stage_id",""))')
  OUTPUTS=$(echo "$RAW" | python3 -c 'import sys,json; d=json.load(sys.stdin); print((d.get("metadata") or {}).get("outputs_dir",""))')
  BODY_FILE=$(mktemp)
  echo "$RAW" | python3 -c 'import sys,json; sys.stdout.write(json.load(sys.stdin).get("body") or "")' > "$BODY_FILE"

  STAGE_DIR="${AGENTIC_RUN_DIR}/stages/${STAGE_ID}"
  mkdir -p "$STAGE_DIR" "$OUTPUTS"

  PROMPT_FILE="$STAGE_DIR/${AGENTIC_AGENT_NAME}.prompt.md"
  {
    cat "$BOOTSTRAP_FILE"
    echo
    echo "---"
    echo
    echo "## Current stage instruction (stage \`${STAGE_ID}\`)"
    echo
    cat "$BODY_FILE"
    echo
    echo "---"
    echo
    echo "Run the work autonomously. Do not ask follow-up questions."
    echo "Outputs directory for this stage: ${OUTPUTS}"
    echo "Run directory: ${AGENTIC_RUN_DIR}"
  } > "$PROMPT_FILE"
  rm -f "$BODY_FILE"

  COPILOT_LOG="$STAGE_DIR/${AGENTIC_AGENT_NAME}.copilot.log"
  set +e
  copilot \
    --no-color \
    --allow-all-tools \
    --allow-all-paths \
    --add-dir "$AGENTIC_RUN_DIR" \
    -p "$(cat "$PROMPT_FILE")" \
    > "$COPILOT_LOG" 2>&1
  RC=$?
  set -e

  if [[ $RC -ne 0 ]]; then
    emit STAGE_FAILED \
      --body "copilot failed rc=${RC} for stage ${STAGE_ID}" \
      --metadata "{\"stage_id\":\"${STAGE_ID}\",\"rc\":${RC},\"log\":\"${COPILOT_LOG}\"}" \
      >/dev/null
    continue
  fi

  emit STAGE_COMPLETE \
    --body "${STAGE_ID} done" \
    --metadata "{\"stage_id\":\"${STAGE_ID}\",\"log\":\"${COPILOT_LOG}\"}" \
    >/dev/null
done
