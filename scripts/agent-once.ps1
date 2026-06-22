# PowerShell equivalent of agent-once.sh
# One-shot agent invocation for the Ralph-loop runner.

param(
    [string]$Prompt
)

# The RUNNER owns the loop: it builds a prompt, runs this script for exactly ONE
# Copilot turn, then checks the bus for the required emission and re-invokes if
# needed. This script does NOT wait or poll the bus — it runs one turn and exits.
#
# The prompt is read from stdin. A stable per-agent Copilot session id is reused
# across invocations for memory continuity.
#
# Required env (set by the runner): AGENTIC_AGENT_NAME, AGENTIC_RUN_DIR.
# Optional: AGENTIC_WORKSPACE (defaults to AGENTIC_RUN_DIR).

# Equivalent of set -euo pipefail
$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# Check for required environment variables
if (-not $env:AGENTIC_AGENT_NAME) {
    throw "missing AGENTIC_AGENT_NAME"
}
if (-not $env:AGENTIC_RUN_DIR) {
    throw "missing AGENTIC_RUN_DIR"
}

$AGENT_DIR = Join-Path $env:AGENTIC_RUN_DIR "agents" | Join-Path -ChildPath $env:AGENTIC_AGENT_NAME
if (-not (Test-Path $AGENT_DIR)) {
    New-Item -ItemType Directory -Path $AGENT_DIR | Out-Null
}

$SID_FILE = Join-Path $AGENT_DIR "session-id"
if (-not (Test-Path $SID_FILE)) {
    [guid]::NewGuid().ToString() | Out-File -FilePath $SID_FILE -Encoding utf8
}
$SESSION_ID = Get-Content $SID_FILE

$WORKSPACE = if ($env:AGENTIC_WORKSPACE) { $env:AGENTIC_WORKSPACE } else { $env:AGENTIC_RUN_DIR }
$PROMPT_CONTENT = if ($PSBoundParameters.ContainsKey('Prompt')) { $Prompt } else { $input | Out-String }

copilot --no-color --allow-all-tools --allow-all-paths --add-dir "$WORKSPACE" --add-dir "$env:AGENTIC_RUN_DIR" --session-id "$SESSION_ID" -p "$PROMPT_CONTENT" *>> (Join-Path $AGENT_DIR "copilot.log")
