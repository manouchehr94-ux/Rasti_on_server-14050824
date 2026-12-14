[CmdletBinding()]
param(
    [string]$RepoPath = (Join-Path $env:LOCALAPPDATA "RastiSi-HTML-Integration"),
    [string]$BundlePath = "",
    [string]$Branch = "gemini/package-b-verified-backup-sets",
    [string]$ExpectedBase = "",
    [string]$ExpectedHead = "",
    [string]$ExpectedBundleSha256 = "",
    [string]$ExpectedRemoteSlug = "manouchehr94-ux/Rasti_on_server-14050824",
    [switch]$ConfirmPush
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

function Invoke-Git {
    param(
        [Parameter(Mandatory = $true)]
        [string[]]$GitArgs,
        [switch]$AllowNonZero
    )
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $output = & git -C $RepoPath -c gc.auto=0 -c maintenance.auto=false @GitArgs 2>&1
        $code = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevPref
    }
    $textLines = @()
    foreach ($item in $output) {
        if ($item -is [System.Management.Automation.ErrorRecord]) {
            $textLines += $item.Exception.Message
        } else {
            $textLines += [string]$item
        }
    }
    if (-not $AllowNonZero -and $code -ne 0) {
        $joined = ($textLines -join [Environment]::NewLine)
        throw ("git " + ($GitArgs -join " ") + " failed with exit code " + $code + ":`n" + $joined)
    }
    return [PSCustomObject]@{
        ExitCode = $code
        Lines    = $textLines
    }
}

function Test-OriginUrlMatchesSlug {
    param(
        [Parameter(Mandatory = $true)]
        [string]$RemoteUrl,
        [Parameter(Mandatory = $true)]
        [string]$ExpectedSlug
    )
    $trimmed = $RemoteUrl.Trim()
    $escapedSlug = [Regex]::Escape($ExpectedSlug)
    $patterns = @(
        ("^https://github\.com/" + $escapedSlug + "(\.git)?/?$"),
        ("^ssh://git@github\.com/" + $escapedSlug + "(\.git)?/?$"),
        ("^git@github\.com:" + $escapedSlug + "(\.git)?$")
    )
    foreach ($pat in $patterns) {
        if ($trimmed -imatch $pat) {
            return $true
        }
    }
    return $false
}

function Resolve-ExpectedBundleHash {
    param(
        [Parameter(Mandatory = $true)]
        [string]$BundleFullPath,
        [string]$ExplicitHash
    )
    if ($ExplicitHash -and $ExplicitHash.Trim().Length -gt 0) {
        return $ExplicitHash.Trim().ToLowerInvariant()
    }
    $sumsPath = Join-Path (Split-Path -Parent $BundleFullPath) "SHA256SUMS.txt"
    if (-not (Test-Path -LiteralPath $sumsPath -PathType Leaf)) {
        return ""
    }
    $bundleName = Split-Path -Leaf $BundleFullPath
    foreach ($line in (Get-Content -LiteralPath $sumsPath -Encoding ASCII)) {
        if ($line -match "^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$") {
            $hashVal = $Matches[1].ToLowerInvariant()
            $fileVal = $Matches[2].Trim()
            if ($fileVal -eq $bundleName -or (Split-Path -Leaf $fileVal) -eq $bundleName) {
                return $hashVal
            }
        }
    }
    throw "Bundle filename '$bundleName' not found in $sumsPath."
}

if (-not (Test-Path -LiteralPath $RepoPath -PathType Container)) {
    throw "Repository path not found: $RepoPath"
}
if (-not $BundlePath -or -not (Test-Path -LiteralPath $BundlePath -PathType Leaf)) {
    throw "Bundle file not found: $BundlePath"
}
if (-not $ExpectedBase -or $ExpectedBase -notmatch "^[0-9a-f]{40}$") {
    throw "ExpectedBase must be a valid 40-hex commit SHA."
}
if (-not $ExpectedHead -or $ExpectedHead -notmatch "^[0-9a-f]{40}$") {
    throw "ExpectedHead must be a valid 40-hex commit SHA."
}

$BundleFull = (Resolve-Path -LiteralPath $BundlePath).Path

Write-Host "[1/7] Verifying git remote origin belongs to $ExpectedRemoteSlug ..."
$originUrl = ((Invoke-Git @("remote", "get-url", "origin")).Lines -join "").Trim()
if (-not (Test-OriginUrlMatchesSlug -RemoteUrl $originUrl -ExpectedSlug $ExpectedRemoteSlug)) {
    throw "Refusing to proceed: origin URL '$originUrl' does not belong to '$ExpectedRemoteSlug'."
}
Write-Host "  origin: $originUrl"

Write-Host "[2/7] Verifying bundle SHA-256 checksum..."
$requiredHash = Resolve-ExpectedBundleHash -BundleFullPath $BundleFull -ExplicitHash $ExpectedBundleSha256
if (-not $requiredHash) {
    throw "No ExpectedBundleSha256 provided and no SHA256SUMS.txt found alongside $BundleFull."
}
$actualHash = (Get-FileHash -LiteralPath $BundleFull -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualHash -ne $requiredHash) {
    throw "Bundle SHA-256 mismatch! Expected $requiredHash, got $actualHash."
}
Write-Host "  SHA-256 verified: $actualHash"

Write-Host "[3/7] Checking working tree cleanliness..."
$dirty = (Invoke-Git @("status", "--porcelain")).Lines
if ($dirty.Count -gt 0 -and (($dirty -join "").Trim().Length -gt 0)) {
    throw ("Working tree is not clean. Commit or stash changes first:`n" + ($dirty -join "`n"))
}

Write-Host "[4/7] Verifying bundle integrity: $BundleFull"
$verifyOut = (Invoke-Git @("bundle", "verify", $BundleFull)).Lines
$verifyOut | ForEach-Object { Write-Host "  $_" }

Write-Host "[5/7] Fetching remote branch $Branch (read-only) and verifying remote HEAD..."
Invoke-Git @("fetch", "origin", $Branch) | Out-Null
$remoteHead = ((Invoke-Git @("rev-parse", "origin/$Branch")).Lines -join "").Trim()
if ($remoteHead -ne $ExpectedBase -and $remoteHead -ne $ExpectedHead) {
    throw "Remote origin/$Branch is at $remoteHead, expected base $ExpectedBase (or already pushed $ExpectedHead)."
}

$tempRef = "refs/tmp/rastisi-push-verify"
try {
    Write-Host "[6/7] Fetching bundle into temporary ref and verifying ancestry (git merge-base --is-ancestor)..."
    Invoke-Git @("fetch", $BundleFull, ("HEAD:" + $tempRef)) | Out-Null
    $bundleHead = ((Invoke-Git @("rev-parse", $tempRef)).Lines -join "").Trim()
    if ($bundleHead -ne $ExpectedHead) {
        throw "Bundle HEAD $bundleHead does not match expected $ExpectedHead."
    }

    $baseAnc = Invoke-Git @("merge-base", "--is-ancestor", $ExpectedBase, $tempRef) -AllowNonZero
    if ($baseAnc.ExitCode -ne 0) {
        throw "Ancestry check failed: ExpectedBase $ExpectedBase is NOT an ancestor of bundle HEAD $bundleHead."
    }
    $remoteAnc = Invoke-Git @("merge-base", "--is-ancestor", ("origin/" + $Branch), $tempRef) -AllowNonZero
    if ($remoteAnc.ExitCode -ne 0) {
        throw "Fast-forward check failed: origin/$Branch ($remoteHead) is NOT an ancestor of bundle HEAD $bundleHead."
    }

    Write-Host "[7/7] Verified ancestry and fast-forward eligibility ($ExpectedBase -> $ExpectedHead)."
    if (-not $ConfirmPush) {
        Write-Host "DRY-RUN MODE (zero local HEAD/branch/index/working-tree mutation):"
        $dryOut = (Invoke-Git @("push", "--dry-run", "origin", ($tempRef + ":refs/heads/" + $Branch))).Lines
        $dryOut | ForEach-Object { Write-Host "  $_" }
        Write-Host "Dry-run succeeded with zero local modifications. Re-run with -ConfirmPush to apply and push."
        exit 0
    }

    Write-Host "Applying fast-forward merge locally on $Branch and pushing to origin/$Branch (no force push)..."
    Invoke-Git @("checkout", $Branch) | Out-Null
    $localHead = ((Invoke-Git @("rev-parse", "HEAD")).Lines -join "").Trim()
    if ($localHead -eq $ExpectedHead) {
        Write-Host "Local $Branch is already at target HEAD $ExpectedHead."
    } elseif ($localHead -eq $ExpectedBase) {
        $localAnc = Invoke-Git @("merge-base", "--is-ancestor", "HEAD", $tempRef) -AllowNonZero
        if ($localAnc.ExitCode -ne 0) {
            throw "Local HEAD $localHead is not an ancestor of $tempRef."
        }
        Invoke-Git @("merge", "--ff-only", $tempRef) | Out-Null
    } else {
        throw "Local $Branch HEAD is $localHead; expected $ExpectedBase or $ExpectedHead."
    }

    $newHead = ((Invoke-Git @("rev-parse", "HEAD")).Lines -join "").Trim()
    if ($newHead -ne $ExpectedHead) {
        throw "Post-merge HEAD $newHead does not match expected $ExpectedHead."
    }

    $pushOut = (Invoke-Git @("push", "origin", $Branch)).Lines
    $pushOut | ForEach-Object { Write-Host "  $_" }
    Write-Host "SUCCESS: Pushed $newHead to origin/$Branch."
} finally {
    Invoke-Git @("update-ref", "-d", $tempRef) -AllowNonZero | Out-Null
}
