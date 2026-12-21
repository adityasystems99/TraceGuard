# READ-ONLY production readiness gate (Windows wrapper for scripts/prod_readiness.py).
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts\prod-readiness.ps1 `
#     -Context NAME -ExpectServer https://... [-ExpectClusterUid UID] [-Namespace NS] `
#     [-Values PATH] [-Release NAME] [-SkipNetwork]
# Exit codes: 0 = passed, 1 = blocked, 2 = the checker (or this wrapper) failed.
[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter()][string]$Context = "",
    [Parameter()][Alias("ExpectedServer")][string]$ExpectServer = "",
    [Parameter()][string]$ExpectClusterUid = "",
    [Parameter()][string]$Namespace = "",
    [Parameter()][string]$Values = "",
    [Parameter()][string]$Release = "",
    [Parameter()][switch]$SkipNetwork,
    # Anything else (positional values, GNU-style --expect-server) is refused, not guessed at.
    [Parameter(ValueFromRemainingArguments = $true)][string[]]$Unexpected
)

if ($Unexpected) {
    Write-Host "Unknown arguments: $($Unexpected -join ' ')"
    Write-Host "Use named parameters: -Context NAME -ExpectServer URL [-ExpectClusterUid UID]"
    Write-Host "  [-Namespace NS] [-Values PATH] [-Release NAME] [-SkipNetwork]"
    exit 2
}

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Host "No project virtualenv at $python."
    Write-Host "Create it from the repo root in Git Bash with 'make venv'"
    Write-Host "(= uv venv --python 3.12 .venv; uv pip sync requirements.lock --index-strategy unsafe-best-match)."
    exit 2
}

# Point the checker at helm/kubectl: PATH first, then %USERPROFILE%\bin.
function Find-Tool([string]$name) {
    # Applications only: a kubectl.ps1 shim or an alias cannot be started by Python.
    $cmd = Get-Command $name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if ($null -ne $cmd) { return $cmd.Source }
    $candidate = Join-Path $env:USERPROFILE "bin\$name.exe"
    if (Test-Path $candidate) { return $candidate }
    return $null
}
if (-not $env:TG_HELM) {
    $helm = Find-Tool "helm"
    if ($null -ne $helm) { $env:TG_HELM = $helm }
}
if (-not $env:TG_KUBECTL) {
    $kubectl = Find-Tool "kubectl"
    if ($null -ne $kubectl) { $env:TG_KUBECTL = $kubectl }
}

# Windows PowerShell 5.1 drops empty-string arguments, so add only the ones that are set.
$argsList = @((Join-Path $root "scripts\prod_readiness.py"))
if ($Context) { $argsList += @("--context", $Context) }
if ($ExpectServer) { $argsList += @("--expect-server", $ExpectServer) }
if ($ExpectClusterUid) { $argsList += @("--expect-cluster-uid", $ExpectClusterUid) }
if ($Namespace) { $argsList += @("--namespace", $Namespace) }
if ($Values) { $argsList += @("--values", $Values) }
if ($Release) { $argsList += @("--release", $Release) }
if ($SkipNetwork) { $argsList += "--skip-network" }

& $python @argsList
exit $LASTEXITCODE
