# PowerShell equivalent of llm-agent.sh

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$AGENT_NAME = $env:AGENTIC_AGENT_NAME
if (-not $AGENT_NAME) {
    throw "missing AGENTIC_AGENT_NAME"
}

$RUN_DIR = $env:AGENTIC_RUN_DIR
if (-not $RUN_DIR) {
    throw "missing AGENTIC_RUN_DIR"
}

$BUS_SCOPE = "run-$(Split-Path -Leaf $RUN_DIR)"
$AGENT_DIR = Join-Path $RUN_DIR "agents" | Join-Path -ChildPath $AGENT_NAME
if (-not (Test-Path $AGENT_DIR)) {
    New-Item -ItemType Directory -Path $AGENT_DIR | Out-Null
}

$SID_FILE = Join-Path $AGENT_DIR "session-id"
if (-not (Test-Path $SID_FILE)) {
    [guid]::NewGuid().ToString() | Out-File -FilePath $SID_FILE -Encoding utf8
}
$SESSION_ID = Get-Content $SID_FILE

$LOG_FILE = Join-Path $AGENT_DIR "agent.log"
$COPILOT_LOG_FILE = Join-Path $AGENT_DIR "copilot.log"
$AB_COMMAND = "agent-bus" # Assumes agent-bus is in PATH

function Log {
    param([string]$Message)
    $timestamp = (Get-Date).ToUniversalTime().ToString("u")
    "[$timestamp] $Message" | Add-Content -Path $LOG_FILE
}

function Emit-Agent-Thought {
    param([string]$Thought)
    Log "Emitting AGENT_THOUGHT: $Thought"
    & $AB_COMMAND emit $BUS_SCOPE AGENT_THOUGHT --source $AGENT_NAME --body $Thought | Out-Null
}

function Invoke-Copilot {
    param([string]$Prompt)
    $timestamp = (Get-Date).ToUniversalTime().ToString("u")
    $header = "PROMPT @ $timestamp"
    $footer = "END PROMPT"
    "-$header`n$Prompt`n-$footer`n" | Add-Content -Path $COPILOT_LOG_FILE
    
    $copilotArgs = @(
        "--no-color",
        "--allow-all-tools",
        "--allow-all-paths",
        "--add-dir", $env:AGENTIC_RUN_DIR,
        "--session-id", $SESSION_ID,
        "-p", $Prompt
    )
    
    $output = & "copilot" $copilotArgs 2>&1
    
    $timestamp_out = (Get-Date).ToUniversalTime().ToString("u")
    $header_out = "OUTPUT @ $timestamp_out"
    $footer_out = "END OUTPUT"
    "-$header_out`n$output`n-$footer_out`n" | Add-Content -Path $COPILOT_LOG_FILE
    
    return $output
}

Log "Agent started. bus=$BUS_SCOPE"
Emit-Agent-Thought "LLM agent started."

$last = 0
while ($true) {
    Log "Waiting for message..."
    $ev = & $AB_COMMAND wait $BUS_SCOPE --dest $AGENT_NAME --after $last -t 60
    if (-not $ev) {
        continue
    }
    
    $json = $ev | ConvertFrom-Json
    $last = $json.seq
    $prompt = $json.body
    
    Log "Invoking copilot (seq=$last)"
    $output = Invoke-Copilot -Prompt $prompt
    
    $response_body = $output | ConvertTo-Json -Compress
    Log "Emitting AGENT_RESPONSE (seq=$last)"
    & $AB_COMMAND emit $BUS_SCOPE AGENT_RESPONSE --source $AGENT_NAME --body $response_body | Out-Null
}
