# Shared helpers for the APEX PowerShell scripts (Windows PowerShell 5.1 compatible).
# Dot-source:  . (Join-Path $PSScriptRoot 'apex\ApexCommon.ps1')
# Never prints credentials: only `aws sts get-caller-identity` is used for identity,
# and account IDs are masked.

Set-StrictMode -Version 2.0

$script:ApexRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not (Test-Path (Join-Path $script:ApexRoot 'config\project.toml'))) {
    # Dot-sourced from scripts\ (one level up from scripts\apex\)
    $script:ApexRoot = Split-Path -Parent $PSScriptRoot
}
$script:ApexState = Join-Path $script:ApexRoot '.apex'
$script:ApexRun = Join-Path $script:ApexState 'run'
$script:ApexLogs = Join-Path $script:ApexState 'logs'
$script:ApexStateFile = Join-Path $script:ApexRun 'state.json'
$script:ApexResults = New-Object System.Collections.ArrayList

function Get-ApexRoot { return $script:ApexRoot }

function Initialize-ApexDirs {
    foreach ($dir in @($script:ApexState, $script:ApexRun, $script:ApexLogs)) {
        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }
    }
}

function Write-ApexLog([string]$Message) {
    Initialize-ApexDirs
    $line = '{0} {1}' -f (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ'), $Message
    Add-Content -Path (Join-Path $script:ApexLogs 'launcher.log') -Value $line -Encoding UTF8
}

function Write-ApexHeader([string]$Text) {
    Write-Host ''
    Write-Host ('== ' + $Text + ' ') -ForegroundColor Cyan
}

# Status: OK | WARN | FAIL | MISSING | UNHEALTHY | SKIP | INFO
function Write-ApexResult([string]$Status, [string]$Name, [string]$Detail = '') {
    $colors = @{ OK = 'Green'; WARN = 'Yellow'; FAIL = 'Red'; MISSING = 'Red'; UNHEALTHY = 'Red'; SKIP = 'DarkGray'; INFO = 'Gray' }
    $color = $colors[$Status]
    if (-not $color) { $color = 'White' }
    $tag = ('[' + $Status + ']').PadRight(12)
    Write-Host $tag -ForegroundColor $color -NoNewline
    Write-Host ($Name.PadRight(30) + ' ' + $Detail)
    [void]$script:ApexResults.Add([pscustomobject]@{ Status = $Status; Name = $Name; Detail = $Detail })
    Write-ApexLog ('{0} {1} {2}' -f $Status, $Name, $Detail)
}

function Get-ApexFailures {
    return @($script:ApexResults | Where-Object { $_.Status -in @('FAIL', 'MISSING', 'UNHEALTHY') })
}

function Hide-AccountId([string]$Text) {
    return [regex]::Replace($Text, '\b(\d{4})\d{4}(\d{4})\b', '$1****$2')
}

function Find-ApexPython {
    $venv = Join-Path $script:ApexRoot '.venv\Scripts\python.exe'
    if (Test-Path $venv) { return $venv }
    foreach ($candidate in @('python', 'python3')) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -notlike '*WindowsApps*') { return $cmd.Source }
    }
    return $null
}

function Get-PythonVersion([string]$Python) {
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    # PowerShell 5.1 strips embedded double quotes from native arguments: use single quotes only.
    $v = & $Python -c "import sys; print(sys.version_info[0], sys.version_info[1], sep='.')" 2>$null
    $ErrorActionPreference = $old
    if ($LASTEXITCODE -ne 0 -or -not $v) { return $null }
    return [version]("$v".Trim())
}

function Get-ApexConfig([string]$Python) {
    $toml = Join-Path $script:ApexRoot 'config\project.toml'
    $code = "import tomllib,json,sys; print(json.dumps(tomllib.load(open(sys.argv[1],'rb'))))"
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $json = & $Python -c $code $toml 2>$null
    $ErrorActionPreference = $old
    if ($LASTEXITCODE -ne 0) { throw "Could not read config\project.toml with $Python" }
    return ($json -join "`n") | ConvertFrom-Json
}

# Run the AWS CLI. Returns @{ Ok; Json; Text; Error; ExitCode }. stderr never reaches the console.
function Invoke-Aws {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$Arguments)
    $errFile = [System.IO.Path]::GetTempFileName()
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    try {
        $out = & aws @Arguments --output json 2> $errFile
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $old
    }
    $errText = ''
    if (Test-Path $errFile) {
        $errText = ((Get-Content $errFile -ErrorAction SilentlyContinue) -join ' ').Trim()
        Remove-Item $errFile -ErrorAction SilentlyContinue
    }
    $text = ($out -join "`n")
    $json = $null
    if ($code -eq 0 -and $text.Trim()) {
        try { $json = $text | ConvertFrom-Json } catch { $json = $null }
    }
    # PowerShell 5.1 wraps native stderr in an ErrorRecord ("At ...ps1:93 char:16 ..."); keep only
    # the AWS CLI's own message, e.g. "An error occurred (AccessDenied) when calling ...".
    $patterns = @(
        'An error occurred \([^)]+\)[^:]*:?[^.]*',
        'aws: \[ERROR\]: .*?(?=\s{2,}|$)',
        'Unable to locate credentials[^.]*',
        'Could not connect to the endpoint URL[^"]*"[^"]*"',
        'The config profile \([^)]*\) could not be found',
        'Error when retrieving token from sso[^.]*'
    )
    foreach ($pattern in $patterns) {
        $m = [regex]::Match($errText, $pattern)
        if ($m.Success) { $errText = $m.Value.Trim(); break }
    }
    if ($errText -match 'NativeCommandError' -and $errText.Length -gt 160) { $errText = 'AWS CLI call failed (see aws CLI output)' }
    return @{ Ok = ($code -eq 0); Json = $json; Text = $text; Error = (Hide-AccountId $errText); ExitCode = $code }
}

function Get-AwsErrorCode([string]$ErrorText) {
    $m = [regex]::Match($ErrorText, '\(([^)]+)\)')
    if ($m.Success) { return $m.Groups[1].Value }
    if ($ErrorText -match 'Unable to locate credentials') { return 'NoCredentials' }
    if ($ErrorText -match 'Could not connect') { return 'EndpointUnreachable' }
    return 'Error'
}

# Returns @{ Ok; Account; Principal; Error } without printing secrets.
function Test-AwsIdentity {
    if (-not (Get-Command aws -ErrorAction SilentlyContinue)) {
        return @{ Ok = $false; Error = 'AWS CLI not found on PATH' }
    }
    $r = Invoke-Aws sts get-caller-identity
    if (-not $r.Ok) { return @{ Ok = $false; Error = $r.Error } }
    $principal = ($r.Json.Arn -split ':')[-1]
    return @{ Ok = $true; AccountRaw = $r.Json.Account; Account = (Hide-AccountId $r.Json.Account); Principal = $principal }
}

function Get-AwsCliRegion {
    if ($env:AWS_REGION) { return $env:AWS_REGION }
    if ($env:AWS_DEFAULT_REGION) { return $env:AWS_DEFAULT_REGION }
    $old = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
    $region = & aws configure get region 2>$null
    $ErrorActionPreference = $old
    return ("$region").Trim()
}

# Read-only checks of the deployed platform. Writes results; returns a summary hashtable.
function Test-ApexResources($Config, [string]$Account, [switch]$Detailed) {
    $region = $Config.aws.region
    $season = $Config.project.season
    $bucket = $Config.resources.bucket.Replace('{account_id}', $Account).Replace('{region}', $region)
    $bucketShown = Hide-AccountId $bucket
    $summary = @{ Healthy = $true }

    foreach ($prop in $Config.stacks.PSObject.Properties) {
        $r = Invoke-Aws cloudformation describe-stacks --region $region --stack-name $prop.Value
        if (-not $r.Ok) {
            Write-ApexResult 'MISSING' ("stack " + $prop.Value) (Get-AwsErrorCode $r.Error); $summary.Healthy = $false; continue
        }
        $status = $r.Json.Stacks[0].StackStatus
        if ($status -match '_COMPLETE$' -and $status -notmatch 'ROLLBACK|DELETE') {
            Write-ApexResult 'OK' ("stack " + $prop.Value) $status
        } else {
            Write-ApexResult 'UNHEALTHY' ("stack " + $prop.Value) $status; $summary.Healthy = $false
        }
    }

    $r = Invoke-Aws s3api head-bucket --region $region --bucket $bucket --expected-bucket-owner $Account
    if ($r.Ok) {
        # The CLI auto-paginates and drops KeyCount from merged pages, so count Contents.
        $list = Invoke-Aws s3api list-objects-v2 --region $region --bucket $bucket --prefix "curated/$season/race_results/" --query 'length(Contents || `[]`)'
        $count = -1
        if ($list.Ok) { $n = 0; if ([int]::TryParse($list.Text.Trim(), [ref]$n)) { $count = $n } }
        if ($count -ge 1) { Write-ApexResult 'OK' 'S3 data lake' "$bucketShown ($count race_results partitions)" }
        elseif ($count -eq 0) { Write-ApexResult 'WARN' 'S3 data lake' "$bucketShown reachable but no curated race_results objects" }
        else { Write-ApexResult 'FAIL' 'S3 data lake' ("list denied: " + (Get-AwsErrorCode $list.Error)); $summary.Healthy = $false }
        $summary.CuratedRaces = $count
    } else {
        $code = Get-AwsErrorCode $r.Error
        $state = if ($code -match '404|NotFound|NoSuchBucket') { 'MISSING' } else { 'FAIL' }
        Write-ApexResult $state 'S3 data lake' "$bucketShown ($code)"; $summary.Healthy = $false
    }

    $r = Invoke-Aws lambda get-function-configuration --region $region --function-name $Config.resources.etl_function
    if ($r.Ok) {
        $fn = $r.Json
        $detail = '{0} {1} {2}MB/{3}s state={4} update={5}' -f $fn.Runtime, $fn.Architectures[0], $fn.MemorySize, $fn.Timeout, $fn.State, $fn.LastUpdateStatus
        if ($fn.State -eq 'Active' -and $fn.LastUpdateStatus -eq 'Successful') { Write-ApexResult 'OK' 'Lambda ETL function' $detail }
        else { Write-ApexResult 'UNHEALTHY' 'Lambda ETL function' $detail; $summary.Healthy = $false }
    } else {
        Write-ApexResult 'MISSING' 'Lambda ETL function' (Get-AwsErrorCode $r.Error); $summary.Healthy = $false
    }

    $r = Invoke-Aws dynamodb describe-table --region $region --table-name $Config.resources.status_table
    if ($r.Ok) {
        $t = $r.Json.Table
        $state = if ($t.TableStatus -eq 'ACTIVE') { 'OK' } else { 'UNHEALTHY' }
        Write-ApexResult $state 'DynamoDB status table' ('{0} {1} RCU/WCU {2}/{3}' -f $t.TableName, $t.TableStatus, $t.ProvisionedThroughput.ReadCapacityUnits, $t.ProvisionedThroughput.WriteCapacityUnits)
        if ($state -ne 'OK') { $summary.Healthy = $false }
    } else {
        Write-ApexResult 'MISSING' 'DynamoDB status table' (Get-AwsErrorCode $r.Error); $summary.Healthy = $false
    }

    $r = Invoke-Aws sqs get-queue-url --region $region --queue-name $Config.resources.dlq
    if ($r.Ok) {
        $attrs = Invoke-Aws sqs get-queue-attributes --region $region --queue-url $r.Json.QueueUrl --attribute-names ApproximateNumberOfMessages
        $depth = if ($attrs.Ok) { [int]$attrs.Json.Attributes.ApproximateNumberOfMessages } else { -1 }
        if ($depth -eq 0) { Write-ApexResult 'OK' 'Failure queue (DLQ)' "$($Config.resources.dlq) depth 0" }
        elseif ($depth -gt 0) { Write-ApexResult 'WARN' 'Failure queue (DLQ)' "$depth message(s) waiting - replay with scripts\replay_dlq.py" }
        else { Write-ApexResult 'FAIL' 'Failure queue (DLQ)' (Get-AwsErrorCode $attrs.Error) }
        $summary.DlqDepth = $depth
    } else {
        Write-ApexResult 'MISSING' 'Failure queue (DLQ)' (Get-AwsErrorCode $r.Error); $summary.Healthy = $false
    }

    $r = Invoke-Aws cloudwatch describe-alarms --region $region --alarm-name-prefix $Config.project.name
    if ($r.Ok) {
        $alarms = @($r.Json.MetricAlarms)
        $firing = @($alarms | Where-Object { $_.StateValue -eq 'ALARM' })
        if ($alarms.Count -eq 0) { Write-ApexResult 'MISSING' 'CloudWatch alarms' 'none found'; $summary.Healthy = $false }
        elseif ($firing.Count -gt 0) { Write-ApexResult 'WARN' 'CloudWatch alarms' ("{0} of {1} in ALARM: {2}" -f $firing.Count, $alarms.Count, (($firing | ForEach-Object { $_.AlarmName }) -join ', ')) }
        else { Write-ApexResult 'OK' 'CloudWatch alarms' ("{0} alarms, all OK/insufficient-data" -f $alarms.Count) }
        if ($Detailed) {
            foreach ($a in $alarms) { Write-ApexResult 'INFO' ('  ' + $a.AlarmName) $a.StateValue }
        }
    } else {
        Write-ApexResult 'FAIL' 'CloudWatch alarms' (Get-AwsErrorCode $r.Error)
    }

    $summary.Bucket = $bucket
    return $summary
}

# ---- process tracking (only processes this launcher started) -----------------------------
function Read-ApexState {
    if (-not (Test-Path $script:ApexStateFile)) { return $null }
    try { return Get-Content $script:ApexStateFile -Raw | ConvertFrom-Json } catch { return $null }
}

function Save-ApexState($State) {
    Initialize-ApexDirs
    $State | ConvertTo-Json -Depth 5 | Set-Content -Path $script:ApexStateFile -Encoding UTF8
}

# Return the live Process only if PID, start time and image name all match what we recorded.
function Get-TrackedProcess($Entry) {
    if (-not $Entry) { return $null }
    $p = Get-Process -Id $Entry.pid -ErrorAction SilentlyContinue
    if (-not $p) { return $null }
    try { $started = $p.StartTime.ToUniversalTime().ToString('o') } catch { return $null }
    if ($started -ne $Entry.started -or $p.ProcessName -ne $Entry.name) { return $null }
    return $p
}

function Test-HttpOk([string]$Url, [int]$TimeoutSec = 3) {
    try {
        $resp = Invoke-WebRequest -Uri $Url -UseBasicParsing -TimeoutSec $TimeoutSec
        return ($resp.StatusCode -eq 200)
    } catch { return $false }
}

function Get-PortOwner([int]$Port) {
    $lines = netstat -ano -p TCP | Select-String -Pattern ("127.0.0.1:{0}\s+\S+\s+LISTENING\s+(\d+)" -f $Port)
    if ($lines) { return [int]$lines[0].Matches[0].Groups[1].Value }
    $lines = netstat -ano -p TCP | Select-String -Pattern ("0.0.0.0:{0}\s+\S+\s+LISTENING\s+(\d+)" -f $Port)
    if ($lines) { return [int]$lines[0].Matches[0].Groups[1].Value }
    return $null
}
