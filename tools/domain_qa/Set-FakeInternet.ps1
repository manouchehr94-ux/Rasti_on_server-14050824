<#
.SYNOPSIS
  Choose the SIMULATED DNS / HTTPS scenario of the running local preview (see Start-DomainPreview.ps1). Changes only a small JSON file in your
  TEMP folder; sends nothing anywhere. The preview never queries real DNS: every result it shows is labelled as simulated.
.PARAMETER Action
  status | reset
  TXT ownership record scenarios (one is active at a time):
    txt-missing      no TXT record exists (also: txt-off)
    txt-on           the TXT record exists with the right value (also: txt-correct)
    txt-wrong        a TXT record exists but its value is wrong
    txt-pending      the record is published but not visible yet (propagation in progress)
    txt-unavailable  the DNS resolver cannot be reached
  Routing and HTTPS (simulated): routing-on | tls-on | all-on
#>
[CmdletBinding()]
param(
    [ValidateSet("status", "txt-on", "txt-correct", "txt-off", "txt-missing", "txt-wrong", "txt-pending", "txt-unavailable", "routing-on", "tls-on", "all-on", "reset")]
    [string]$Action = "status",
    [string]$PreviewRoot = (Join-Path $env:LOCALAPPDATA "RastiSiDomainPreview")
)
$ErrorActionPreference = "Stop"
$pythonFile = Join-Path $PreviewRoot "python-path.txt"
$srcFile = Join-Path $PreviewRoot "src-path.txt"
if (-not (Test-Path -LiteralPath $pythonFile) -or -not (Test-Path -LiteralPath $srcFile)) {
    throw "The preview has not been prepared yet: run Start-DomainPreview.ps1 first."
}
$python = (Get-Content -LiteralPath $pythonFile -Raw).Trim()
$tool = Join-Path (Get-Content -LiteralPath $srcFile -Raw).Trim() "tools\domain_qa\fake_infra_server.py"
$stateFileMarker = Join-Path $PreviewRoot "fake-infra-state-path.txt"
if (-not (Test-Path -LiteralPath $stateFileMarker)) {
    throw "Missing isolated Fake DNS state marker ($stateFileMarker). Refusing to fall back to global TEMP state; re-run the preview launcher."
}
$statePath = (Get-Content -LiteralPath $stateFileMarker -Raw).Trim()
if (-not $statePath) {
    throw "Empty isolated Fake DNS state marker ($stateFileMarker). Refusing to fall back to global TEMP state."
}
$rootFull = [System.IO.Path]::GetFullPath($PreviewRoot)
$stateFull = [System.IO.Path]::GetFullPath($statePath)
if (-not $stateFull.StartsWith($rootFull.TrimEnd("\") + "\", [System.StringComparison]::OrdinalIgnoreCase)) {
    throw "Invalid Fake DNS state path ($stateFull): must reside inside PreviewRoot ($rootFull). Refusing to fall back."
}
$stateParent = Split-Path -Parent $stateFull
if (-not (Test-Path -LiteralPath $stateParent)) {
    throw "Fake DNS state directory does not exist ($stateParent). Re-run the preview launcher."
}
$env:RASTISI_FAKE_INFRA_STATE = $stateFull

function Invoke-Fake([string[]]$Arguments) {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try { & $python $tool @Arguments 2>&1 | Out-Host } finally { $ErrorActionPreference = $previous }
}

switch ($Action) {
    "status"     { Invoke-Fake @("status") }
    "txt-on"          { Invoke-Fake @("set", "txt", "correct") }
    "txt-correct"     { Invoke-Fake @("set", "txt", "correct") }
    "txt-off"         { Invoke-Fake @("set", "txt", "missing") }
    "txt-missing"     { Invoke-Fake @("set", "txt", "missing") }
    "txt-wrong"       { Invoke-Fake @("set", "txt", "wrong") }
    "txt-pending"     { Invoke-Fake @("set", "txt", "pending") }
    "txt-unavailable" { Invoke-Fake @("set", "txt", "unavailable") }
    "routing-on" { Invoke-Fake @("set", "routing", "on") }
    "tls-on"     { Invoke-Fake @("set", "tls", "on") }
    "all-on"     { Invoke-Fake @("set", "txt", "correct"); Invoke-Fake @("set", "routing", "on"); Invoke-Fake @("set", "tls", "on") }
    "reset"      { Invoke-Fake @("reset") }
}
