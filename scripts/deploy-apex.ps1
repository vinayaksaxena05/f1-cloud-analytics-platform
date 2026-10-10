<#
.SYNOPSIS
  Deploy or update the platform only when required, with a plan and explicit confirmation.

.DESCRIPTION
  1. Read-only preflight (identity, plan state, cost guard, template validation, name collisions).
  2. Read-only plan: CloudFormation change sets for the EXISTING stacks are created, described and
     deleted (scripts\deploy.py --plan), plus Lambda-code, S3-notification and budget drift.
  3. Nothing to change -> stops (healthy stacks are never re-created).
  4. Otherwise prints the plan and asks for confirmation:
       - Lambda code only / additive changes: type DEPLOY
       - any resource replacement or removal: refused unless -AllowReplacement, then type the stack name
  5. Runs scripts\deploy.py (reuses the same stacks and resource names), then a read-only check.
  Never runs a data rebuild, never deletes buckets, tables or stacks. The cost guard refuses
  billable resource types before any API call.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File .\scripts\deploy-apex.ps1 -PlanOnly
  powershell -ExecutionPolicy Bypass -File .\scripts\deploy-apex.ps1
#>
[CmdletBinding()]
param(
    [switch]$PlanOnly,
    [switch]$AllowReplacement
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'apex\ApexCommon.ps1')
$Root = Get-ApexRoot
Set-Location $Root
Write-ApexLog "deploy-apex.ps1 start planOnly=$PlanOnly"

$python = Find-ApexPython
if (-not $python) { Write-ApexResult 'FAIL' 'Python' 'not found'; exit 1 }
$config = Get-ApexConfig $python

Write-ApexHeader 'AWS identity and region'
$identity = Test-AwsIdentity
if (-not $identity.Ok) { Write-ApexResult 'FAIL' 'AWS authentication' $identity.Error; exit 1 }
Write-ApexResult 'OK' 'AWS authentication' ("account {0}, principal {1}" -f $identity.Account, $identity.Principal)
Write-ApexResult 'INFO' 'Target region' ("{0} (from config\project.toml; unchanged)" -f $config.aws.region)

Write-ApexHeader 'Preflight (read-only)'
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
$preflight = & $python (Join-Path $Root 'scripts\preflight.py') 2>$null
$preflightCode = $LASTEXITCODE
$ErrorActionPreference = $old
$preflight | Where-Object { $_ -match '^\[(PASS|WARN|FAIL)\]' } | ForEach-Object {
    $m = [regex]::Match($_, '^\[(\w+)\] ([^:]+): (.*)$')
    $status = @{ PASS = 'OK'; WARN = 'WARN'; FAIL = 'FAIL' }[$m.Groups[1].Value]
    Write-ApexResult $status $m.Groups[2].Value $m.Groups[3].Value
}
if ($preflightCode -ne 0) { Write-Host '  Preflight failed: nothing will be deployed.' -ForegroundColor Red; exit 1 }

Write-ApexHeader 'Deployment plan (read-only change sets)'
$old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
$planJson = & $python (Join-Path $Root 'scripts\deploy.py') --plan --json --skip-preflight 2>$null
$planCode = $LASTEXITCODE
$ErrorActionPreference = $old
if ($planCode -ne 0) { Write-ApexResult 'FAIL' 'Plan' 'deploy.py --plan failed (see .apex\logs, rerun with python scripts\deploy.py --plan)'; exit 1 }
$plan = ($planJson -join "`n") | ConvertFrom-Json

$changes = @($plan.stack_changes)
if ($changes.Count -eq 0) { Write-ApexResult 'OK' 'CloudFormation stacks' 'no changes (existing stacks reused as-is)' }
foreach ($c in $changes) {
    $risk = if ($c.action -in @('Remove', 'CreateStack') -or $c.replacement -in @('True', 'Conditional')) { 'WARN' } else { 'INFO' }
    Write-ApexResult $risk ("{0}" -f $c.stack) ("{0} {1} ({2}) replacement={3}" -f $c.action, $c.resource, $c.type, $c.replacement)
}
if ($plan.lambda_code_change) { Write-ApexResult 'INFO' 'Lambda code' ("update -> {0}" -f $plan.lambda_code_change.to) }
else { Write-ApexResult 'OK' 'Lambda code' 'deployed package matches the repository' }
Write-ApexResult $(if ($plan.bucket_notification -eq 'present') { 'OK' } else { 'INFO' }) 'S3 -> Lambda notification' $plan.bucket_notification
Write-ApexResult $(if ($plan.credit_budget -eq 'present') { 'OK' } else { 'INFO' }) 'Credit-usage budget' $plan.credit_budget
Write-ApexResult 'INFO' 'Data' 'no data rebuild is part of a deployment (re-ingest is a separate, explicit step)'

if (-not $plan.has_changes) {
    Write-Host ''
    Write-Host '  Nothing to deploy: the existing stacks are healthy and match the repository.' -ForegroundColor Green
    exit 0
}
if ($PlanOnly) { Write-Host ''; Write-Host '  Plan only: no changes were applied.' -ForegroundColor Yellow; exit 0 }

$risky = @($plan.risky)
Write-Host ''
if ($risky.Count -gt 0) {
    Write-Host ("  {0} change(s) REPLACE or REMOVE resources:" -f $risky.Count) -ForegroundColor Red
    $risky | ForEach-Object { Write-Host ("    {0}: {1} {2} replacement={3}" -f $_.stack, $_.action, $_.resource, $_.replacement) -ForegroundColor Red }
    if (-not $AllowReplacement) {
        Write-Host '  Refusing. Replacements can recreate resources and lose state. Re-run with -AllowReplacement after review.' -ForegroundColor Red
        exit 1
    }
    $stacksTouched = ($risky | ForEach-Object { $_.stack } | Sort-Object -Unique) -join ','
    $answer = Read-Host ("  Type the affected stack name(s) exactly ({0}) to proceed" -f $stacksTouched)
    if ($answer -ne $stacksTouched) { Write-Host '  Not confirmed. Nothing deployed.' -ForegroundColor Yellow; exit 1 }
} else {
    Write-Host '  The cost guard has verified every resource type is on the zero-cost allowlist.' -ForegroundColor DarkGray
    $answer = Read-Host '  Apply these changes to the EXISTING stacks? Type DEPLOY to continue'
    if ($answer -ne 'DEPLOY') { Write-Host '  Not confirmed. Nothing deployed.' -ForegroundColor Yellow; exit 1 }
}

Write-ApexHeader 'Deploying'
Write-ApexLog 'deploy confirmed by user'
& $python (Join-Path $Root 'scripts\deploy.py') --skip-preflight
if ($LASTEXITCODE -ne 0) { Write-ApexResult 'FAIL' 'Deployment' 'deploy.py failed - see output above and docs\evidence\deployment-log.md'; exit 1 }
Write-ApexResult 'OK' 'Deployment' 'applied; evidence appended to docs\evidence\deployment-log.md'

Write-ApexHeader 'Post-deployment check (read-only)'
& (Join-Path $PSScriptRoot 'check-apex.ps1')
exit $LASTEXITCODE
