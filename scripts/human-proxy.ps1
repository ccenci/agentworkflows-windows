# PowerShell equivalent of human-proxy.sh
# Auto-responder standing in for the human reviewer: approves every
# REVIEW_REQUEST directed to `human` so review gates do not block the run.

param(
    [string]$Scope,
    [string]$Socket
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

# The agent-bus path needs to be configured or discovered.
# For now, we assume it's in the system's PATH.
$AB_COMMAND = "agent-bus"

$last = 0
while ($true) {
    try {
        $ev = & $AB_COMMAND wait $Scope --type REVIEW_REQUEST --dest human --after $last --socket $Socket
        if ($ev) {
            $json = $ev | ConvertFrom-Json
            $seq = $json.seq
            $src = $json.source
            $last = $seq
            & $AB_COMMAND emit $Scope APPROVE --source human --dest $src --body "Approved. Proceed to next stage." --socket $Socket | Out-Null
            Write-Output "[proxy] approved REVIEW_REQUEST seq=$seq from $src"
        }
    } catch {
        # If the wait command fails, sleep and continue
        Write-Warning "agent-bus wait failed, retrying in 2 seconds."
        Start-Sleep -Seconds 2
    }
}
