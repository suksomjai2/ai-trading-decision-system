# Read-only health check for the AITrading paper system on the VPS (H1CON F1 V2). Changes nothing:
# no restart, no MT5 action, no file writes, no secrets printed. Run any time:
#   powershell -ExecutionPolicy Bypass -File "$env:USERPROFILE\AITrading-Upgrade-Worktree\tools\Check-AITrading.ps1"
param([string]$Project = "$env:USERPROFILE\AITrading-Upgrade-Worktree")
$ErrorActionPreference = 'Continue'
function Line($k, $v, $ok = $true) { Write-Host ("{0,-26}: {1}" -f $k, $v) -ForegroundColor $(if ($ok) { 'Green' } else { 'Yellow' }) }

Write-Host "=== AITrading check $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') (read only) ===" -ForegroundColor Cyan
try {
    $h = Invoke-RestMethod 'http://127.0.0.1:8000/health' -TimeoutSec 3
    Line 'Server' "$($h.status) $($h.mode) | main $($h.policy) | shadow $($h.shadow_policy) | release $($h.release)" ($h.status -eq 'OK')
    if ($h.feed) {
        $f = $h.feed
        $acc = if ($f.last_accept_utc) { [DateTimeOffset]::FromUnixTimeSeconds([long]$f.last_accept_utc).ToLocalTime().ToString('dd/MM HH:mm:ss') } else { '-' }
        $rej = if ($f.last_reject_utc) { [DateTimeOffset]::FromUnixTimeSeconds([long]$f.last_reject_utc).ToLocalTime().ToString('dd/MM HH:mm:ss') } else { '-' }
        Line 'Quotes accepted/rejected' "$($f.accepted) / $($f.rejected) | last accepted $acc | last rejected $rej $($f.last_reject_reason)" ($f.rejected -eq 0 -or $f.last_accept_utc -gt $f.last_reject_utc)
        Line 'Quote age at receipt' "$($f.last_quote_age_seconds) s (negative = VPS clock behind broker)" ($f.last_quote_age_seconds -ge -2)
        if ($f.sender) { Line 'EA' "$($f.sender.ea_version) age $($f.sender.age_seconds) s $($f.sender.warning)" (-not $f.sender.warning) }
        else { Line 'EA' '2.10 or older (no status block) - optional update to 2.11 in mt5\AI_DataSender.mq5' $true }
    }
} catch { Line 'Server' 'NOT REACHABLE on 127.0.0.1:8000 (task AITrading-ReadOnly-Server)' $false }

$latest = Join-Path $Project 'runtime\latest.json'
if (Test-Path -LiteralPath $latest) {
    $age = ((Get-Date) - (Get-Item -LiteralPath $latest).LastWriteTime).TotalSeconds
    Line 'latest.json written' ("{0:N0} s ago (stays old while the market is closed)" -f $age) ($age -lt 180)
}
$task = Get-ScheduledTask -TaskName 'AITrading-ReadOnly-Server' -ErrorAction SilentlyContinue
if ($task) { Line 'Server task' $task.State ($task.State -eq 'Running') }

$out = (& w32tm /stripchart /computer:time.windows.com /samples:1 /dataonly 2>&1) -join ' '
if ($out -match '([+-]\d+\.\d+)s') { $off = [double]$Matches[1]; Line 'VPS clock offset' "$off s vs time.windows.com" ([math]::Abs($off) -lt 2) }
else { Line 'VPS clock offset' 'could not measure (w32tm)' $false }

$terms = @(Get-CimInstance Win32_Process -Filter "Name='terminal64.exe'" -ErrorAction SilentlyContinue)
Line 'MT5 terminals running' "$($terms.Count) (listed only, never touched)" ($terms.Count -gt 0)
foreach ($t in $terms) { Write-Host "    $($t.ExecutablePath)" }
Write-Host 'PAPER_ONLY / READ_ONLY: nothing was changed by this check.' -ForegroundColor Cyan
