<#
.SYNOPSIS
  Stop the APEX API and frontend started by scripts\run-apex.ps1 - and nothing else.

.DESCRIPTION
  Reads .apex\run\state.json and stops a process only if its PID, start time and image
  name still match what the launcher recorded (so a reused PID is never killed).
#>
[CmdletBinding()]
param([switch]$Quiet)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'apex\ApexCommon.ps1')

$state = Read-ApexState
if (-not $state) {
    if (-not $Quiet) { Write-Host '  APEX is not running (no launcher state found).' }
    exit 0
}
function Get-ChildPids([int]$ParentId) {
    $children = @(Get-CimInstance Win32_Process -Filter "ParentProcessId=$ParentId" -ErrorAction SilentlyContinue)
    $ids = @()
    foreach ($c in $children) { $ids += Get-ChildPids $c.ProcessId; $ids += [int]$c.ProcessId }
    return $ids
}

foreach ($role in @('web', 'api')) {
    $entry = $state.$role
    $proc = Get-TrackedProcess $entry
    if ($proc) {
        # A venv python.exe on Windows is a redirector that runs the real interpreter as a child,
        # so stop the tracked process's whole tree (children first) - never anything outside it.
        foreach ($childId in (Get-ChildPids $proc.Id)) { Stop-Process -Id $childId -Force -ErrorAction SilentlyContinue }
        Stop-Process -Id $proc.Id -Force
        $proc.WaitForExit(10000) | Out-Null
        if (-not $Quiet) { Write-ApexResult 'OK' "Stopped $role" ("pid {0} ({1})" -f $entry.pid, $entry.name) }
        Write-ApexLog "stopped $role pid=$($entry.pid)"
    } elseif ($entry) {
        if (-not $Quiet) { Write-ApexResult 'SKIP' "$role" ("pid {0} no longer running (or PID reused) - left alone" -f $entry.pid) }
    }
}
Remove-Item (Join-Path (Get-ApexRoot) '.apex\run\state.json') -ErrorAction SilentlyContinue
if (-not $Quiet) { Write-Host '  APEX stopped.' -ForegroundColor Green }
exit 0
