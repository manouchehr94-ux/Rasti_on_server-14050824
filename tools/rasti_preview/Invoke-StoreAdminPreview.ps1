<#
.SYNOPSIS
    Hard-isolated dual Store Admin UI preview manager (main vs development) for Windows PowerShell.

.DESCRIPTION
    Mission 01 (A01..A07 + F01..F08):
    - Runs unmodified `main` and `development` side-by-side on ports 8101 and 8102 without
      copying files into `main`, mutating `main` Git history, or polluting Python imports.
    - Enforces disjoint state directories, reparse-point/junction rejection on paths and
      ancestors, Git root/origin identity verification, mandatory preview marker before Reset,
      exclusive action lock, and strict PID + CreationDate + ExecutablePath + CommandLine
      verification before Stop/Reset/Sync.
    - Reuses a shared Python venv when `main` and `development` requirements match, or creates
      separate venvs automatically when they diverge; installs pinned Playwright from
      `tools/qa/requirements-management-browser.txt`.
    - Sets an ephemeral local owner password via stdin (never in CommandLine, logs, or files)
      for real manual login via `http://rastisi.localhost:<port>/login/`.
#>

[CmdletBinding()]
param(
    [ValidateSet("Start", "Stop", "Restart", "Status", "Capture", "Reset", "Sync", "PrintVenv")]
    [string]$Action = "Status",

    [string]$WorkspaceRoot = "",
    [string]$MainDir = "",
    [string]$DevDir = "",
    [string]$PreviewMainDir = "",
    [string]$PreviewDevDir = "",
    [string]$ReportsDir = "",
    [string]$ScreenshotsDir = "",
    [string]$ToolsDir = "",

    [int]$MainPort = 8101,
    [int]$DevPort = 8102,

    [string]$ExpectedMainBranch = "main",
    [string]$ExpectedDevBranch = "ui/store-admin-redesign",
    [string]$ExpectedRemoteSubstring = "",
    [string]$BrowserPath = "",
    [string]$OwnerPassword = "",
    [string]$SyncBranch = "main",

    [ValidateSet("Both", "Main", "Development")]
    [string]$ResetTarget = "Both",

    [switch]$ConfirmReset,
    [switch]$SkipBrowserInstall,
    [switch]$ForceRecreateVenv
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$PREVIEW_MARKER_FILENAME = ".rastisi-store-admin-preview-root"
$PREVIEW_MARKER_VALUE = "rastisi-store-admin-preview-v1"
$VENV_MARKER_FILENAME = ".rastisi-store-admin-venv"
$VENV_MARKER_VALUE = "rastisi-store-admin-venv-v1"
$PREVIEW_OWNER_EMAIL = "preview-store-owner@example.invalid"

function Normalize-FullPath {
    param([Parameter(Mandatory = $true)][string]$PathValue)
    if ([string]::IsNullOrWhiteSpace($PathValue)) {
        throw "Path value cannot be empty."
    }
    $full = [System.IO.Path]::GetFullPath($PathValue.Trim())
    $root = [System.IO.Path]::GetPathRoot($full)
    if ($full.Length -gt $root.Length) {
        $full = $full.TrimEnd("\", "/")
    }
    return $full
}

function Test-PathsOverlap {
    param(
        [Parameter(Mandatory = $true)][string]$PathA,
        [Parameter(Mandatory = $true)][string]$PathB
    )
    $a = (Normalize-FullPath $PathA).ToLowerInvariant()
    $b = (Normalize-FullPath $PathB).ToLowerInvariant()
    if ($a -eq $b) { return $true }
    $aSlash = if ($a.EndsWith("\")) { $a } else { "$a\" }
    $bSlash = if ($b.EndsWith("\")) { $b } else { "$b\" }
    return ($a.StartsWith($bSlash) -or $b.StartsWith($aSlash))
}

function Assert-NotSystemRoot {
    param([Parameter(Mandatory = $true)][string]$PathValue, [string]$Label = "Path")
    $full = Normalize-FullPath $PathValue
    $root = [System.IO.Path]::GetPathRoot($full)
    if ($full.TrimEnd("\").Equals($root.TrimEnd("\"), [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "$Label cannot be a drive root: $full"
    }
    $forbidden = @(
        $env:SystemRoot,
        $env:ProgramFiles,
        ${env:ProgramFiles(x86)},
        $env:ProgramData
    ) | Where-Object { -not [string]::IsNullOrWhiteSpace($_) }
    foreach ($f in $forbidden) {
        if (Test-PathsOverlap -PathA $full -PathB $f) {
            throw "$Label overlaps protected Windows system directory ($f): $full"
        }
    }
}

function Assert-NoReparsePointOrAncestor {
    param([Parameter(Mandatory = $true)][string]$PathValue, [string]$Label = "Path")
    $full = Normalize-FullPath $PathValue
    $root = [System.IO.Path]::GetPathRoot($full)
    $cursor = $full
    while (-not [string]::IsNullOrWhiteSpace($cursor)) {
        if ([System.IO.Directory]::Exists($cursor) -or [System.IO.File]::Exists($cursor)) {
            $attrs = [System.IO.File]::GetAttributes($cursor)
            if (($attrs -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "$Label contains a symlink/junction/reparse point at '$cursor' (target: $full). Refusing to proceed."
            }
        }
        if ($cursor.TrimEnd("\").Equals($root.TrimEnd("\"), [System.StringComparison]::OrdinalIgnoreCase)) {
            break
        }
        $parent = [System.IO.Path]::GetDirectoryName($cursor)
        if ([string]::IsNullOrWhiteSpace($parent) -or $parent -eq $cursor) {
            break
        }
        $cursor = $parent
    }
}

function Assert-NoReparsePointInTree {
    param([Parameter(Mandatory = $true)][string]$RootDir, [string]$Label = "Directory")
    $full = Normalize-FullPath $RootDir
    if (-not [System.IO.Directory]::Exists($full)) { return }
    $stack = New-Object System.Collections.Stack
    $stack.Push([System.IO.DirectoryInfo]::new($full))
    while ($stack.Count -gt 0) {
        $dirInfo = [System.IO.DirectoryInfo]$stack.Pop()
        if (($dirInfo.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "$Label contains a symlink/junction/reparse point at '$($dirInfo.FullName)'. Refusing destructive operation."
        }
        foreach ($f in $dirInfo.GetFiles()) {
            if (($f.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "$Label contains a symlink/reparse point file at '$($f.FullName)'. Refusing destructive operation."
            }
        }
        foreach ($sub in $dirInfo.GetDirectories()) {
            if (($sub.Attributes -band [System.IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "$Label contains a symlink/junction/reparse point at '$($sub.FullName)'. Refusing destructive operation."
            }
            $stack.Push($sub)
        }
    }
}

function Quote-ProcessArg {
    param([Parameter(Mandatory = $true)][AllowEmptyString()][string]$Arg)
    if ($Arg.Length -eq 0) { return '""' }
    if ($Arg -notmatch '[\s"]') { return $Arg }
    $sb = New-Object System.Text.StringBuilder
    [void]$sb.Append('"')
    $backslashes = 0
    for ($i = 0; $i -lt $Arg.Length; $i++) {
        $ch = $Arg[$i]
        if ($ch -eq '\') {
            $backslashes++
        } elseif ($ch -eq '"') {
            [void]$sb.Append('\', ($backslashes * 2) + 1)
            [void]$sb.Append('"')
            $backslashes = 0
        } else {
            if ($backslashes -gt 0) {
                [void]$sb.Append('\', $backslashes)
                $backslashes = 0
            }
            [void]$sb.Append($ch)
        }
    }
    if ($backslashes -gt 0) {
        [void]$sb.Append('\', $backslashes * 2)
    }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Format-ProcessArgumentString {
    param([Parameter(Mandatory = $true)][string[]]$Arguments)
    return (($Arguments | ForEach-Object { Quote-ProcessArg $_ }) -join " ")
}

function Invoke-ExternalCapture {
    param(
        [Parameter(Mandatory = $true)][string]$FilePath,
        [Parameter(Mandatory = $true)][string[]]$Arguments,
        [string]$WorkingDirectory = "",
        [string]$StdinText = $null
    )
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $FilePath
    $psi.Arguments = Format-ProcessArgumentString -Arguments $Arguments
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $psi.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    $psi.EnvironmentVariables["PYTHONUTF8"] = "1"
    $psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"
    if ($null -ne $StdinText) {
        $psi.RedirectStandardInput = $true
    }
    if (-not [string]::IsNullOrWhiteSpace($WorkingDirectory)) {
        $psi.WorkingDirectory = $WorkingDirectory
    }
    $proc = New-Object System.Diagnostics.Process
    $proc.StartInfo = $psi
    [void]$proc.Start()
    if ($null -ne $StdinText) {
        $proc.StandardInput.Write($StdinText)
        $proc.StandardInput.Flush()
        $proc.StandardInput.Close()
    }
    $stdoutTask = $proc.StandardOutput.ReadToEndAsync()
    $stderrTask = $proc.StandardError.ReadToEndAsync()
    $proc.WaitForExit()
    return [pscustomobject]@{
        ExitCode = $proc.ExitCode
        StdOut   = $stdoutTask.Result
        StdErr   = $stderrTask.Result
    }
}

function Get-FileSha256Hex {
    param([Parameter(Mandatory = $true)][string]$FilePath)
    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) {
        throw "Required file not found for hashing: $FilePath"
    }
    return (Get-FileHash -LiteralPath $FilePath -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Get-StringSha256Hex {
    param([Parameter(Mandatory = $true)][string]$Text)
    $sha = [System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($Text)
        $hash = $sha.ComputeHash($bytes)
        return ([System.BitConverter]::ToString($hash).Replace("-", "")).ToLowerInvariant()
    } finally {
        $sha.Dispose()
    }
}

function Normalize-GitOrigin {
    param([Parameter(Mandatory = $true)][string]$OriginUrl)
    $u = $OriginUrl.Trim().ToLowerInvariant()
    if ($u.EndsWith(".git")) {
        $u = $u.Substring(0, $u.Length - 4)
    }
    $u = $u.TrimEnd("/")
    return $u
}

function Assert-ValidRepoCheckout {
    param(
        [Parameter(Mandatory = $true)][string]$RepoDir,
        [Parameter(Mandatory = $true)][string]$Label
    )
    $full = Normalize-FullPath $RepoDir
    Assert-NotSystemRoot -PathValue $full -Label $Label
    Assert-NoReparsePointOrAncestor -PathValue $full -Label $Label
    if (-not (Test-Path -LiteralPath $full -PathType Container)) {
        throw "$Label directory does not exist: $full"
    }
    foreach ($rel in @("manage.py", "shop_core\settings.py", "apps\dashboard\views.py", "requirements.txt")) {
        $p = Join-Path $full $rel
        if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
            throw "$Label is missing expected RastiSi file '$rel': $full"
        }
    }
    $topRes = Invoke-ExternalCapture -FilePath "git" -Arguments @("-C", $full, "rev-parse", "--show-toplevel")
    if ($topRes.ExitCode -ne 0) {
        throw "$Label is not a valid Git checkout: $($topRes.StdErr.Trim())"
    }
    $gitRoot = Normalize-FullPath ($topRes.StdOut.Trim())
    if (-not $gitRoot.Equals($full, [System.StringComparison]::OrdinalIgnoreCase)) {
        throw "$Label must be the exact Git root. Expected '$gitRoot', got '$full'."
    }
    $branchRes = Invoke-ExternalCapture -FilePath "git" -Arguments @("-C", $full, "rev-parse", "--abbrev-ref", "HEAD")
    if ($branchRes.ExitCode -ne 0) {
        throw "Cannot determine Git branch for ${Label}: $($branchRes.StdErr.Trim())"
    }
    $shaRes = Invoke-ExternalCapture -FilePath "git" -Arguments @("-C", $full, "rev-parse", "HEAD")
    if ($shaRes.ExitCode -ne 0) {
        throw "Cannot determine Git SHA for ${Label}: $($shaRes.StdErr.Trim())"
    }
    $originRes = Invoke-ExternalCapture -FilePath "git" -Arguments @("-C", $full, "remote", "get-url", "origin")
    if ($originRes.ExitCode -ne 0 -or [string]::IsNullOrWhiteSpace($originRes.StdOut)) {
        throw "$Label has no valid 'origin' remote configured."
    }
    $originRaw = $originRes.StdOut.Trim()
    if (-not [string]::IsNullOrWhiteSpace($ExpectedRemoteSubstring)) {
        if ($originRaw.IndexOf($ExpectedRemoteSubstring, [System.StringComparison]::OrdinalIgnoreCase) -lt 0) {
            throw "$Label origin '$originRaw' does not match ExpectedRemoteSubstring '$ExpectedRemoteSubstring'."
        }
    }
    return [pscustomobject]@{
        Path             = $full
        Branch           = $branchRes.StdOut.Trim()
        Sha              = $shaRes.StdOut.Trim()
        OriginRaw        = $originRaw
        OriginNormalized = Normalize-GitOrigin $originRaw
    }
}

function Assert-SafePreviewStateDir {
    param(
        [Parameter(Mandatory = $true)][string]$StateDir,
        [Parameter(Mandatory = $true)][string]$Label,
        [switch]$CreateIfMissing,
        [switch]$RequireExistingMarker
    )
    $full = Normalize-FullPath $StateDir
    Assert-NotSystemRoot -PathValue $full -Label $Label
    Assert-NoReparsePointOrAncestor -PathValue $full -Label $Label
    $markerPath = Join-Path $full $PREVIEW_MARKER_FILENAME

    if (-not (Test-Path -LiteralPath $full -PathType Container)) {
        if ($RequireExistingMarker) {
            throw "$Label does not exist and has no verified preview marker: $full"
        }
        if ($CreateIfMissing) {
            [void](New-Item -ItemType Directory -Path $full -Force)
            Set-Content -LiteralPath $markerPath -Value $PREVIEW_MARKER_VALUE -Encoding UTF8 -NoNewline
        }
        return $full
    }

    if (Test-Path -LiteralPath $markerPath -PathType Leaf) {
        $markerVal = (Get-Content -LiteralPath $markerPath -Raw -Encoding UTF8).Trim()
        if ($markerVal -ne $PREVIEW_MARKER_VALUE) {
            throw "$Label has invalid preview marker content ('$markerVal') at $markerPath. Refusing to proceed."
        }
        return $full
    }

    if ($RequireExistingMarker) {
        throw "$Label is missing required preview marker ($PREVIEW_MARKER_FILENAME). Refusing destructive action on unverified directory: $full"
    }

    $entries = @(Get-ChildItem -LiteralPath $full -Force -ErrorAction Stop)
    if ($entries.Count -gt 0) {
        throw "$Label is non-empty and missing preview marker ($PREVIEW_MARKER_FILENAME). Refusing to adopt directory with unknown data: $full"
    }
    if ($CreateIfMissing) {
        Set-Content -LiteralPath $markerPath -Value $PREVIEW_MARKER_VALUE -Encoding UTF8 -NoNewline
    }
    return $full
}

function Acquire-ActionLock {
    param([Parameter(Mandatory = $true)][string]$ToolsDirPath)
    Assert-NoReparsePointOrAncestor -PathValue $ToolsDirPath -Label "ToolsDir"
    if (-not (Test-Path -LiteralPath $ToolsDirPath -PathType Container)) {
        [void](New-Item -ItemType Directory -Path $ToolsDirPath -Force)
    }
    $lockPath = Join-Path $ToolsDirPath "preview-action.lock"
    try {
        $stream = [System.IO.File]::Open(
            $lockPath,
            [System.IO.FileMode]::OpenOrCreate,
            [System.IO.FileAccess]::ReadWrite,
            [System.IO.FileShare]::None
        )
        $info = "pid=$PID action=$Action started_utc=$([DateTime]::UtcNow.ToString('o'))"
        $bytes = [System.Text.Encoding]::UTF8.GetBytes($info)
        $stream.SetLength(0)
        $stream.Write($bytes, 0, $bytes.Length)
        $stream.Flush()
        return $stream
    } catch {
        throw "Another Store Admin preview action is already running (lock held: $lockPath). Wait for it to finish and retry."
    }
}

function Release-ActionLock {
    param($LockStream)
    if ($null -ne $LockStream) {
        try { $LockStream.Close() } catch {}
        try { $LockStream.Dispose() } catch {}
    }
}

function Find-BasePython {
    $candidates = @(
        @{ Exe = "py"; Args = @("-3.12", "-c", "import sys; print(sys.executable); print(f'{sys.version_info.major}.{sys.version_info.minor}')") },
        @{ Exe = "py"; Args = @("-3", "-c", "import sys; print(sys.executable); print(f'{sys.version_info.major}.{sys.version_info.minor}')") },
        @{ Exe = "python"; Args = @("-c", "import sys; print(sys.executable); print(f'{sys.version_info.major}.{sys.version_info.minor}')") }
    )
    foreach ($c in $candidates) {
        try {
            $res = Invoke-ExternalCapture -FilePath $c.Exe -Arguments $c.Args
            if ($res.ExitCode -eq 0) {
                $lines = @($res.StdOut.Trim() -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
                if ($lines.Count -ge 2 -and (Test-Path -LiteralPath $lines[0] -PathType Leaf)) {
                    return [pscustomobject]@{
                        Executable = Normalize-FullPath $lines[0]
                        MajorMinor = $lines[1].Trim()
                    }
                }
            }
        } catch {}
    }
    throw "Python 3.12+ was not found in PATH or via py launcher."
}

function Ensure-Venv {
    param(
        [Parameter(Mandatory = $true)][string]$VenvDir,
        [Parameter(Mandatory = $true)][string]$BasePythonExe,
        [Parameter(Mandatory = $true)][string[]]$RequirementsFiles,
        [switch]$InstallPlaywrightBrowsers,
        [switch]$Recreate
    )
    $fullVenv = Normalize-FullPath $VenvDir
    Assert-NotSystemRoot -PathValue $fullVenv -Label "VenvDir"
    Assert-NoReparsePointOrAncestor -PathValue $fullVenv -Label "VenvDir"

    $stampPath = Join-Path $fullVenv ".deps-stamp.json"
    $venvPython = Join-Path $fullVenv "Scripts\python.exe"
    $reqHashes = @{}
    foreach ($rf in $RequirementsFiles) {
        $reqHashes[$rf] = Get-FileSha256Hex $rf
    }
    $combinedHash = Get-StringSha256Hex (($reqHashes.GetEnumerator() | Sort-Object Name | ForEach-Object { "$($_.Name)=$($_.Value)" }) -join "|")

    $venvMarkerPath = Join-Path $fullVenv $VENV_MARKER_FILENAME
    if ($Recreate -and (Test-Path -LiteralPath $fullVenv -PathType Container)) {
        Assert-NoReparsePointInTree -RootDir $fullVenv -Label "VenvDir"
        if (-not (Test-Path -LiteralPath $venvMarkerPath -PathType Leaf)) {
            throw "Refusing -ForceRecreateVenv on directory without verified marker ($VENV_MARKER_FILENAME): $fullVenv"
        }
        $vm = (Get-Content -LiteralPath $venvMarkerPath -Raw -Encoding UTF8).Trim()
        if ($vm -ne $VENV_MARKER_VALUE) {
            throw "Refusing -ForceRecreateVenv on directory with invalid marker ('$vm'): $fullVenv"
        }
        Remove-Item -LiteralPath $fullVenv -Recurse -Force
    }

    $needsCreate = -not (Test-Path -LiteralPath $venvPython -PathType Leaf)
    if ($needsCreate) {
        if ((Test-Path -LiteralPath $fullVenv -PathType Container) -and (@(Get-ChildItem -LiteralPath $fullVenv -Force).Count -gt 0)) {
            throw "Refusing to create venv inside non-empty unknown directory: $fullVenv"
        }
        Write-Host "[VENV] Creating virtual environment: $fullVenv"
        $res = Invoke-ExternalCapture -FilePath $BasePythonExe -Arguments @("-m", "venv", $fullVenv)
        if ($res.ExitCode -ne 0) {
            throw "Failed to create venv at ${fullVenv}: $($res.StdErr)"
        }
        Set-Content -LiteralPath $venvMarkerPath -Value $VENV_MARKER_VALUE -Encoding UTF8 -NoNewline
    } elseif (-not (Test-Path -LiteralPath $venvMarkerPath -PathType Leaf)) {
        if (Test-Path -LiteralPath $stampPath -PathType Leaf) {
            Set-Content -LiteralPath $venvMarkerPath -Value $VENV_MARKER_VALUE -Encoding UTF8 -NoNewline
        }
    }

    $needsInstall = $true
    if ((-not $needsCreate) -and (Test-Path -LiteralPath $stampPath -PathType Leaf)) {
        try {
            $stamp = Get-Content -LiteralPath $stampPath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($stamp.combined_hash -eq $combinedHash) {
                $needsInstall = $false
            }
        } catch {}
    }

    if ($needsInstall) {
        Write-Host "[VENV] Installing pinned requirements into $fullVenv ..."
        $pipUpgrade = Invoke-ExternalCapture -FilePath $venvPython -Arguments @("-m", "pip", "install", "--upgrade", "pip")
        if ($pipUpgrade.ExitCode -ne 0) {
            throw "pip upgrade failed in ${fullVenv}: $($pipUpgrade.StdErr)"
        }
        foreach ($rf in $RequirementsFiles) {
            $pipRes = Invoke-ExternalCapture -FilePath $venvPython -Arguments @("-m", "pip", "install", "-r", $rf)
            if ($pipRes.ExitCode -ne 0) {
                throw "pip install -r '$rf' failed in ${fullVenv}: $($pipRes.StdErr)"
            }
        }
        if ($InstallPlaywrightBrowsers -and (-not $SkipBrowserInstall)) {
            Write-Host "[VENV] Ensuring Playwright Chromium binary is installed..."
            $pwRes = Invoke-ExternalCapture -FilePath $venvPython -Arguments @("-m", "playwright", "install", "chromium")
            if ($pwRes.ExitCode -ne 0) {
                Write-Warning "playwright install chromium returned exit code $($pwRes.ExitCode). You can pass -BrowserPath to an existing Edge/Chrome binary."
            }
        }
        $stampObj = @{
            combined_hash      = $combinedHash
            requirements_files = $RequirementsFiles
            updated_at_utc     = [DateTime]::UtcNow.ToString("o")
        }
        Set-Content -LiteralPath $stampPath -Value ($stampObj | ConvertTo-Json -Depth 4) -Encoding UTF8
    }

    return $venvPython
}

function Resolve-PreviewVenvs {
    param(
        [Parameter(Mandatory = $true)][string]$MainRepoPath,
        [Parameter(Mandatory = $true)][string]$DevRepoPath,
        [Parameter(Mandatory = $true)][string]$ToolsDirPath,
        [switch]$EnsureInstalled
    )
    $basePy = Find-BasePython
    $mainReq = Join-Path $MainRepoPath "requirements.txt"
    $devReq = Join-Path $DevRepoPath "requirements.txt"
    $browserReq = Join-Path $DevRepoPath "tools\qa\requirements-management-browser.txt"

    $mainReqHash = Get-FileSha256Hex $mainReq
    $devReqHash = Get-FileSha256Hex $devReq
    $browserReqHash = Get-FileSha256Hex $browserReq
    $pyTag = "py$($basePy.MajorMinor.Replace('.', ''))"

    if ($mainReqHash -eq $devReqHash) {
        $sharedKey = (Get-StringSha256Hex "$($basePy.MajorMinor)|$mainReqHash|$browserReqHash").Substring(0, 16)
        $sharedDir = Join-Path $ToolsDirPath "venv-shared-$pyTag-$sharedKey"
        $sharedPy = Join-Path $sharedDir "Scripts\python.exe"
        if ($EnsureInstalled) {
            $sharedPy = Ensure-Venv -VenvDir $sharedDir -BasePythonExe $basePy.Executable `
                -RequirementsFiles @($devReq, $browserReq) -InstallPlaywrightBrowsers -Recreate:$ForceRecreateVenv
        }
        return [pscustomobject]@{
            Mode         = "shared"
            MainPython   = $sharedPy
            DevPython    = $sharedPy
            AuditPython  = $sharedPy
            MainVenvDir  = $sharedDir
            DevVenvDir   = $sharedDir
            PythonMinor  = $basePy.MajorMinor
            ReqsMatch    = $true
        }
    } else {
        $mainKey = (Get-StringSha256Hex "$($basePy.MajorMinor)|$mainReqHash").Substring(0, 16)
        $devKey = (Get-StringSha256Hex "$($basePy.MajorMinor)|$devReqHash|$browserReqHash").Substring(0, 16)
        $mainVenvDir = Join-Path $ToolsDirPath "venv-main-$pyTag-$mainKey"
        $devVenvDir = Join-Path $ToolsDirPath "venv-dev-$pyTag-$devKey"
        $mainPy = Join-Path $mainVenvDir "Scripts\python.exe"
        $devPy = Join-Path $devVenvDir "Scripts\python.exe"
        if ($EnsureInstalled) {
            $mainPy = Ensure-Venv -VenvDir $mainVenvDir -BasePythonExe $basePy.Executable `
                -RequirementsFiles @($mainReq) -Recreate:$ForceRecreateVenv
            $devPy = Ensure-Venv -VenvDir $devVenvDir -BasePythonExe $basePy.Executable `
                -RequirementsFiles @($devReq, $browserReq) -InstallPlaywrightBrowsers -Recreate:$ForceRecreateVenv
        }
        return [pscustomobject]@{
            Mode         = "split"
            MainPython   = $mainPy
            DevPython    = $devPy
            AuditPython  = $devPy
            MainVenvDir  = $mainVenvDir
            DevVenvDir   = $devVenvDir
            PythonMinor  = $basePy.MajorMinor
            ReqsMatch    = $false
        }
    }
}

function Test-PortOpen {
    param([Parameter(Mandatory = $true)][int]$Port)
    $client = New-Object System.Net.Sockets.TcpClient
    try {
        $async = $client.BeginConnect("127.0.0.1", $Port, $null, $null)
        $ok = $async.AsyncWaitHandle.WaitOne(400, $false)
        if (-not $ok) { return $false }
        $client.EndConnect($async)
        return $true
    } catch {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Get-PreviewMeta {
    param([Parameter(Mandatory = $true)][int]$Port)
    try {
        $uri = "http://127.0.0.1:$Port/__preview_meta__/"
        $resp = Invoke-RestMethod -Uri $uri -Method Get -TimeoutSec 5 -ErrorAction Stop
        return $resp
    } catch {
        return $null
    }
}

function Get-ProcessIdentityRecord {
    param([Parameter(Mandatory = $true)][int]$ProcessId)
    try {
        $p = Get-CimInstance -ClassName Win32_Process -Filter "ProcessId = $ProcessId" -ErrorAction Stop
        if ($null -eq $p) {
            return [pscustomobject]@{ Found = $false; Error = $null; Process = $null }
        }
        $creationIso = ""
        if ($null -ne $p.CreationDate) {
            $creationIso = ([DateTime]$p.CreationDate).ToUniversalTime().ToString("o")
        }
        return [pscustomobject]@{
            Found   = $true
            Error   = $null
            Process = [pscustomobject]@{
                ProcessId       = [int]$p.ProcessId
                ParentProcessId = if ($null -ne $p.ParentProcessId) { [int]$p.ParentProcessId } else { 0 }
                CreationDate    = $creationIso
                ExecutablePath  = if ($p.ExecutablePath) { Normalize-FullPath $p.ExecutablePath } else { "" }
                CommandLine     = if ($p.CommandLine) { [string]$p.CommandLine } else { "" }
            }
        }
    } catch {
        return [pscustomobject]@{ Found = $false; Error = $_.Exception.Message; Process = $null }
    }
}

function Test-IsDescendantProcess {
    param(
        [Parameter(Mandatory = $true)][int]$ChildPid,
        [Parameter(Mandatory = $true)][int]$AncestorPid,
        [int]$MaxDepth = 4
    )
    if ($ChildPid -eq $AncestorPid) { return $true }
    $cur = $ChildPid
    for ($depth = 0; $depth -lt $MaxDepth; $depth++) {
        $q = Get-ProcessIdentityRecord -ProcessId $cur
        if (-not $q.Found -or $null -eq $q.Process) { return $false }
        $ppid = [int]$q.Process.ParentProcessId
        if ($ppid -le 0) { return $false }
        if ($ppid -eq $AncestorPid) { return $true }
        $cur = $ppid
    }
    return $false
}

function Get-InstanceProcessState {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][string]$StateDir,
        [Parameter(Mandatory = $true)][string]$ExpectedScriptPath
    )
    $pidFile = Join-Path $StateDir "pid.json"
    if (-not (Test-Path -LiteralPath $pidFile -PathType Leaf)) {
        return [pscustomobject]@{ Status = "Stopped"; Reason = "No pid.json"; Pid = $null; Record = $null }
    }
    try {
        $rec = Get-Content -LiteralPath $pidFile -Raw -Encoding UTF8 | ConvertFrom-Json
    } catch {
        return [pscustomobject]@{ Status = "Unknown"; Reason = "Corrupted pid.json: $($_.Exception.Message)"; Pid = $null; Record = $null }
    }

    if ($null -eq $rec.pid -or [int]$rec.pid -le 0) {
        return [pscustomobject]@{ Status = "Unknown"; Reason = "Invalid PID in pid.json"; Pid = $null; Record = $rec }
    }
    $targetPid = [int]$rec.pid
    $query = Get-ProcessIdentityRecord -ProcessId $targetPid
    if ($null -ne $query.Error) {
        return [pscustomobject]@{ Status = "Unknown"; Reason = "CIM process lookup failed: $($query.Error)"; Pid = $targetPid; Record = $rec }
    }
    if (-not $query.Found) {
        return [pscustomobject]@{ Status = "Stopped"; Reason = "PID $targetPid not running"; Pid = $targetPid; Record = $rec }
    }

    # F04 + G02: Role, CreationDate, ExecutablePath, script_path, and state_dir are ALL mandatory and must match inputs!
    foreach ($reqField in @("role", "creation_date", "executable_path", "script_path", "state_dir")) {
        if ([string]::IsNullOrWhiteSpace([string]$rec.$reqField)) {
            return [pscustomobject]@{
                Status = "Unknown"
                Reason = "pid.json missing mandatory identity field '$reqField' while PID $targetPid is alive"
                Pid    = $targetPid
                Record = $rec
            }
        }
    }

    $live = $query.Process
    $expectedExe = Normalize-FullPath ([string]$rec.executable_path)
    $expectedScript = Normalize-FullPath ([string]$rec.script_path)
    $expectedState = Normalize-FullPath ([string]$rec.state_dir)
    $callerScript = Normalize-FullPath $ExpectedScriptPath
    $callerState = Normalize-FullPath $StateDir

    if ([string]$rec.role -ne $Role) {
        return [pscustomobject]@{
            Status = "Unknown"
            Reason = "pid.json role mismatch ('$($rec.role)' != '$Role')"
            Pid    = $targetPid
            Record = $rec
        }
    }
    if (-not $expectedScript.Equals($callerScript, [System.StringComparison]::OrdinalIgnoreCase)) {
        return [pscustomobject]@{
            Status = "Unknown"
            Reason = "pid.json script_path mismatch ('$expectedScript' != '$callerScript')"
            Pid    = $targetPid
            Record = $rec
        }
    }
    if (-not $expectedState.Equals($callerState, [System.StringComparison]::OrdinalIgnoreCase)) {
        return [pscustomobject]@{
            Status = "Unknown"
            Reason = "pid.json state_dir mismatch ('$expectedState' != '$callerState')"
            Pid    = $targetPid
            Record = $rec
        }
    }

    if ($live.CreationDate -ne [string]$rec.creation_date) {
        return [pscustomobject]@{
            Status = "Stopped"
            Reason = "PID $targetPid was recycled (CreationDate mismatch)"
            Pid    = $targetPid
            Record = $rec
        }
    }
    if (-not $live.ExecutablePath.Equals($expectedExe, [System.StringComparison]::OrdinalIgnoreCase)) {
        return [pscustomobject]@{
            Status = "Unknown"
            Reason = "PID $targetPid ExecutablePath mismatch ($($live.ExecutablePath) != $expectedExe)"
            Pid    = $targetPid
            Record = $rec
        }
    }
    $cmd = $live.CommandLine
    if (($cmd.IndexOf($expectedScript, [System.StringComparison]::OrdinalIgnoreCase) -lt 0) -or
        ($cmd.IndexOf($expectedState, [System.StringComparison]::OrdinalIgnoreCase) -lt 0)) {
        return [pscustomobject]@{
            Status = "Unknown"
            Reason = "PID $targetPid CommandLine does not match expected preview script and state_dir"
            Pid    = $targetPid
            Record = $rec
        }
    }

    return [pscustomobject]@{
        Status = "Running"
        Reason = "Verified PID $targetPid"
        Pid    = $targetPid
        Record = $rec
    }
}

function Stop-PreviewInstance {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][string]$StateDir,
        [Parameter(Mandatory = $true)][string]$ExpectedScriptPath
    )
    $state = Get-InstanceProcessState -Role $Role -StateDir $StateDir -ExpectedScriptPath $ExpectedScriptPath
    if ($state.Status -eq "Unknown") {
        throw "[$Role] Process status is UNKNOWN ($($state.Reason)). Refusing to kill unverified process."
    }
    $pidFile = Join-Path $StateDir "pid.json"
    if ($state.Status -eq "Stopped") {
        if (Test-Path -LiteralPath $pidFile -PathType Leaf) {
            Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
        }
        Write-Host "[$Role] Already stopped ($($state.Reason))."
        return
    }
    Write-Host "[$Role] Stopping verified PID $($state.Pid)..."
    Stop-Process -Id $state.Pid -Force -ErrorAction Stop
    for ($i = 0; $i -lt 30; $i++) {
        $check = Get-ProcessIdentityRecord -ProcessId $state.Pid
        if (-not $check.Found) { break }
        Start-Sleep -Milliseconds 200
    }
    $finalCheck = Get-ProcessIdentityRecord -ProcessId $state.Pid
    if ($finalCheck.Found) {
        throw "[$Role] Failed to terminate PID $($state.Pid)."
    }
    # G02: If a Windows venv stub launcher PID differed from the real server PID and is still alive, stop it safely too
    if ($null -ne $state.Record -and $null -ne $state.Record.PSObject.Properties["launcher_pid"]) {
        $lpid = [int]$state.Record.launcher_pid
        $lcre = [string]$state.Record.launcher_creation_date
        if ($lpid -gt 0 -and $lpid -ne $state.Pid -and -not [string]::IsNullOrWhiteSpace($lcre)) {
            $lq = Get-ProcessIdentityRecord -ProcessId $lpid
            if ($lq.Found -and $lq.Process.CreationDate -eq $lcre) {
                try { Stop-Process -Id $lpid -Force -ErrorAction SilentlyContinue } catch {}
            }
        }
    }
    if (Test-Path -LiteralPath $pidFile -PathType Leaf) {
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    }
    Write-Host "[$Role] Stopped cleanly."
}

function New-EphemeralPassword {
    $chars = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz23456789!@#$%^&*"
    $bytes = New-Object byte[] 20
    $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try {
        $rng.GetBytes($bytes)
    } finally {
        $rng.Dispose()
    }
    $sb = New-Object System.Text.StringBuilder
    for ($i = 0; $i -lt $bytes.Length; $i++) {
        [void]$sb.Append($chars[$bytes[$i] % $chars.Length])
    }
    return "Rs!" + $sb.ToString()
}

function Set-PreviewOwnerPassword {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][string]$PythonExe,
        [Parameter(Mandatory = $true)][string]$PreviewScript,
        [Parameter(Mandatory = $true)][string]$CodeDir,
        [Parameter(Mandatory = $true)][string]$StateDir,
        [Parameter(Mandatory = $true)][string]$PeerStateDir,
        [Parameter(Mandatory = $true)][int]$Port,
        [Parameter(Mandatory = $true)][string]$Password
    )
    $res = Invoke-ExternalCapture -FilePath $PythonExe -Arguments @(
        $PreviewScript,
        "--role", $Role,
        "--code-dir", $CodeDir,
        "--state-dir", $StateDir,
        "--peer-state-dir", $PeerStateDir,
        "--port", "$Port",
        "--mode", "set-owner-password"
    ) -StdinText ($Password + "`n")
    if ($res.ExitCode -ne 0) {
        throw "[$Role] Failed to set local owner password: $($res.StdErr.Trim())"
    }
}

function Start-PreviewInstance {
    param(
        [Parameter(Mandatory = $true)][string]$Role,
        [Parameter(Mandatory = $true)][string]$PythonExe,
        [Parameter(Mandatory = $true)][string]$PreviewScript,
        [Parameter(Mandatory = $true)][string]$CodeDir,
        [Parameter(Mandatory = $true)][string]$StateDir,
        [Parameter(Mandatory = $true)][string]$PeerStateDir,
        [Parameter(Mandatory = $true)][int]$Port
    )
    $state = Get-InstanceProcessState -Role $Role -StateDir $StateDir -ExpectedScriptPath $PreviewScript
    if ($state.Status -eq "Unknown") {
        throw "[$Role] Cannot start because existing process status is UNKNOWN: $($state.Reason)"
    }

    if (Test-PortOpen -Port $Port) {
        $meta = Get-PreviewMeta -Port $Port
        if ($null -ne $meta -and
            $meta.marker -eq $PREVIEW_MARKER_VALUE -and
            $meta.role -eq $Role -and
            $state.Status -eq "Running" -and
            [int]$meta.pid -eq [int]$state.Pid -and
            (Normalize-FullPath ([string]$meta.state_dir)).Equals($StateDir, [System.StringComparison]::OrdinalIgnoreCase) -and
            (Normalize-FullPath ([string]$meta.code_dir)).Equals($CodeDir, [System.StringComparison]::OrdinalIgnoreCase)) {
            Write-Host "[$Role] Already running and verified on port $Port (PID $($meta.pid), SHA $($meta.git.version_label))."
            return $meta
        }
        throw "[$Role] Port $Port is already occupied by an unrelated process or mismatched preview instance. Refusing to continue."
    }

    $logsDir = Join-Path $StateDir "logs"
    if (-not (Test-Path -LiteralPath $logsDir -PathType Container)) {
        [void](New-Item -ItemType Directory -Path $logsDir -Force)
    }
    $stdoutLog = Join-Path $logsDir "server.stdout.log"
    $stderrLog = Join-Path $logsDir "server.stderr.log"

    $argList = @(
        $PreviewScript,
        "--role", $Role,
        "--code-dir", $CodeDir,
        "--state-dir", $StateDir,
        "--peer-state-dir", $PeerStateDir,
        "--port", "$Port",
        "--mode", "serve"
    )
    $argString = Format-ProcessArgumentString -Arguments $argList
    Write-Host "[$Role] Starting isolated preview server on 127.0.0.1:$Port ..."

    $proc = Start-Process -FilePath $PythonExe -ArgumentList $argString -WorkingDirectory $CodeDir `
        -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog -WindowStyle Hidden -PassThru

    $identity = $null
    for ($i = 0; $i -lt 20; $i++) {
        $q = Get-ProcessIdentityRecord -ProcessId $proc.Id
        if ($q.Found -and -not [string]::IsNullOrWhiteSpace($q.Process.CreationDate) -and -not [string]::IsNullOrWhiteSpace($q.Process.ExecutablePath)) {
            $identity = $q.Process
            break
        }
        if ($proc.HasExited) { break }
        Start-Sleep -Milliseconds 150
    }
    if ($null -eq $identity) {
        $errTail = if (Test-Path -LiteralPath $stderrLog) { (Get-Content -LiteralPath $stderrLog -Tail 30) -join "`n" } else { "" }
        throw "[$Role] Process failed to initialize or exited prematurely. Stderr:`n$errTail"
    }

    $meta = $null
    for ($i = 0; $i -lt 120; $i++) {
        if ($proc.HasExited) {
            $errTail = if (Test-Path -LiteralPath $stderrLog) { (Get-Content -LiteralPath $stderrLog -Tail 40) -join "`n" } else { "" }
            throw "[$Role] Server exited during startup (exit code $($proc.ExitCode)). Stderr:`n$errTail"
        }
        $candidate = Get-PreviewMeta -Port $Port
        if ($null -ne $candidate) {
            $meta = $candidate
            break
        }
        Start-Sleep -Milliseconds 500
    }

    if ($null -eq $meta) {
        try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch {}
        throw "[$Role] Timed out waiting for http://127.0.0.1:$Port/__preview_meta__/"
    }

    # F04 + G02: Verify metadata AND resolve real server PID (handles Windows venv launcher -> child Python PID)
    $metaState = Normalize-FullPath ([string]$meta.state_dir)
    $metaCode = Normalize-FullPath ([string]$meta.code_dir)
    $metaPid = [int]$meta.pid
    $pidMatchesDirectly = ($metaPid -eq [int]$proc.Id)
    $pidIsVerifiedChild = $false
    if (-not $pidMatchesDirectly) {
        $pidIsVerifiedChild = Test-IsDescendantProcess -ChildPid $metaPid -AncestorPid ([int]$proc.Id)
    }

    $serverQuery = Get-ProcessIdentityRecord -ProcessId $metaPid
    $serverIdentity = if ($serverQuery.Found) { $serverQuery.Process } else { $null }
    $serverCmdValid = (
        $null -ne $serverIdentity -and
        (-not [string]::IsNullOrWhiteSpace($serverIdentity.CreationDate)) -and
        (-not [string]::IsNullOrWhiteSpace($serverIdentity.ExecutablePath)) -and
        ($serverIdentity.CommandLine.IndexOf($PreviewScript, [System.StringComparison]::OrdinalIgnoreCase) -ge 0) -and
        ($serverIdentity.CommandLine.IndexOf($StateDir, [System.StringComparison]::OrdinalIgnoreCase) -ge 0)
    )

    if ($meta.marker -ne $PREVIEW_MARKER_VALUE -or
        $meta.role -ne $Role -or
        (-not ($pidMatchesDirectly -or $pidIsVerifiedChild)) -or
        (-not $serverCmdValid) -or
        (-not $metaState.Equals($StateDir, [System.StringComparison]::OrdinalIgnoreCase)) -or
        (-not $metaCode.Equals($CodeDir, [System.StringComparison]::OrdinalIgnoreCase)) -or
        (-not [bool]$meta.outbound_socket_guard_active)) {
        if ($pidIsVerifiedChild -and $metaPid -gt 0) {
            try { Stop-Process -Id $metaPid -Force -ErrorAction SilentlyContinue } catch {}
        }
        try { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue } catch {}
        throw "[$Role] Post-start metadata/process verification failed on port $Port (meta.pid=$metaPid, launcher.pid=$($proc.Id))."
    }

    $pidObj = @{
        role                   = $Role
        pid                    = $serverIdentity.ProcessId
        creation_date          = $serverIdentity.CreationDate
        executable_path        = $serverIdentity.ExecutablePath
        launcher_pid           = $proc.Id
        launcher_creation_date = $identity.CreationDate
        script_path            = $PreviewScript
        state_dir              = $StateDir
        code_dir               = $CodeDir
        port                   = $Port
        started_at_utc         = [DateTime]::UtcNow.ToString("o")
    }
    Set-Content -LiteralPath (Join-Path $StateDir "pid.json") -Value ($pidObj | ConvertTo-Json -Depth 4) -Encoding UTF8

    Write-Host "[$Role] Ready: $($meta.admin_url) | SHA=$($meta.git.version_label) | Guard=$($meta.outbound_guard_scope)"
    return $meta
}

# --- Resolve and validate all workspace paths (F04 + G04) ---
if ([string]::IsNullOrWhiteSpace($WorkspaceRoot)) {
    # Script lives at <WorkspaceRoot>\development\tools\rasti_preview\Invoke-StoreAdminPreview.ps1
    $derivedDevDir = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
    $WorkspaceRoot = Split-Path $derivedDevDir -Parent
}
$WorkspaceRoot = Normalize-FullPath $WorkspaceRoot
if ([string]::IsNullOrWhiteSpace($MainDir))        { $MainDir        = Join-Path $WorkspaceRoot "repository" }
if ([string]::IsNullOrWhiteSpace($DevDir))         { $DevDir         = Join-Path $WorkspaceRoot "development" }
if ([string]::IsNullOrWhiteSpace($PreviewMainDir)) { $PreviewMainDir = Join-Path $WorkspaceRoot "preview-main" }
if ([string]::IsNullOrWhiteSpace($PreviewDevDir))  { $PreviewDevDir  = Join-Path $WorkspaceRoot "preview-development" }
if ([string]::IsNullOrWhiteSpace($ReportsDir))     { $ReportsDir     = Join-Path $WorkspaceRoot "reports" }
if ([string]::IsNullOrWhiteSpace($ScreenshotsDir)) { $ScreenshotsDir = Join-Path $WorkspaceRoot "screenshots" }
if ([string]::IsNullOrWhiteSpace($ToolsDir))       { $ToolsDir       = Join-Path $WorkspaceRoot "tools" }

$MainDir        = Normalize-FullPath $MainDir
$DevDir         = Normalize-FullPath $DevDir
$PreviewMainDir = Normalize-FullPath $PreviewMainDir
$PreviewDevDir  = Normalize-FullPath $PreviewDevDir
$ReportsDir     = Normalize-FullPath $ReportsDir
$ScreenshotsDir = Normalize-FullPath $ScreenshotsDir
$ToolsDir       = Normalize-FullPath $ToolsDir

if ($MainPort -eq $DevPort -or $MainPort -lt 1024 -or $DevPort -lt 1024) {
    throw "MainPort ($MainPort) and DevPort ($DevPort) must be distinct unprivileged ports (>= 1024)."
}

# Disjoint path enforcement (F04)
$namedPaths = @(
    @{ Name = "MainDir";        Path = $MainDir },
    @{ Name = "DevDir";         Path = $DevDir },
    @{ Name = "PreviewMainDir"; Path = $PreviewMainDir },
    @{ Name = "PreviewDevDir";  Path = $PreviewDevDir },
    @{ Name = "ReportsDir";     Path = $ReportsDir },
    @{ Name = "ScreenshotsDir"; Path = $ScreenshotsDir },
    @{ Name = "ToolsDir";       Path = $ToolsDir }
)
foreach ($np in $namedPaths) {
    Assert-NotSystemRoot -PathValue $np.Path -Label $np.Name
    Assert-NoReparsePointOrAncestor -PathValue $np.Path -Label $np.Name
}
for ($i = 0; $i -lt $namedPaths.Count; $i++) {
    for ($j = $i + 1; $j -lt $namedPaths.Count; $j++) {
        if (Test-PathsOverlap -PathA $namedPaths[$i].Path -PathB $namedPaths[$j].Path) {
            throw "Directory overlap forbidden: $($namedPaths[$i].Name) ('$($namedPaths[$i].Path)') overlaps $($namedPaths[$j].Name) ('$($namedPaths[$j].Path)')."
        }
    }
}

$mainRepo = Assert-ValidRepoCheckout -RepoDir $MainDir -Label "MainDir"
$devRepo  = Assert-ValidRepoCheckout -RepoDir $DevDir  -Label "DevDir"
if ($mainRepo.OriginNormalized -ne $devRepo.OriginNormalized) {
    throw "MainDir origin ('$($mainRepo.OriginRaw)') and DevDir origin ('$($devRepo.OriginRaw)') do not match."
}
if (-not [string]::IsNullOrWhiteSpace($ExpectedMainBranch) -and $mainRepo.Branch -ne $ExpectedMainBranch) {
    throw "MainDir branch mismatch: expected '$ExpectedMainBranch', got '$($mainRepo.Branch)' ($MainDir)."
}
if (-not [string]::IsNullOrWhiteSpace($ExpectedDevBranch) -and $devRepo.Branch -ne $ExpectedDevBranch) {
    throw "DevDir branch mismatch: expected '$ExpectedDevBranch', got '$($devRepo.Branch)' ($DevDir)."
}

$previewScript = Join-Path $DevDir "tools\rasti_preview\store_admin_preview.py"
$auditScript   = Join-Path $DevDir "tools\rasti_preview\store_admin_audit.py"
foreach ($s in @($previewScript, $auditScript)) {
    if (-not (Test-Path -LiteralPath $s -PathType Leaf)) {
        throw "Required preview script missing in DevDir: $s"
    }
}

if ($Action -eq "PrintVenv") {
    $venvs = Resolve-PreviewVenvs -MainRepoPath $MainDir -DevRepoPath $DevDir -ToolsDirPath $ToolsDir
    $out = @{
        mode          = $venvs.Mode
        python_minor  = $venvs.PythonMinor
        reqs_match    = $venvs.ReqsMatch
        main_python   = $venvs.MainPython
        dev_python    = $venvs.DevPython
        audit_python  = $venvs.AuditPython
        main_venv_dir = $venvs.MainVenvDir
        dev_venv_dir  = $venvs.DevVenvDir
    }
    Write-Output ($out | ConvertTo-Json -Depth 4)
    exit 0
}

if ($Action -eq "Status") {
    $mainState = Get-InstanceProcessState -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
    $devState  = Get-InstanceProcessState -Role "development" -StateDir $PreviewDevDir -ExpectedScriptPath $previewScript
    $mainMeta  = Get-PreviewMeta -Port $MainPort
    $devMeta   = Get-PreviewMeta -Port $DevPort
    $venvs     = Resolve-PreviewVenvs -MainRepoPath $MainDir -DevRepoPath $DevDir -ToolsDirPath $ToolsDir

    $summary = @{
        venv = @{
            mode         = $venvs.Mode
            main_python  = $venvs.MainPython
            dev_python   = $venvs.DevPython
            audit_python = $venvs.AuditPython
        }
        main = @{
            process_status = $mainState.Status
            process_reason = $mainState.Reason
            port           = $MainPort
            port_open      = (Test-PortOpen -Port $MainPort)
            meta           = $mainMeta
        }
        development = @{
            process_status = $devState.Status
            process_reason = $devState.Reason
            port           = $DevPort
            port_open      = (Test-PortOpen -Port $DevPort)
            meta           = $devMeta
        }
    }
    Write-Output ($summary | ConvertTo-Json -Depth 6)
    exit 0
}

# All mutating/lifecycle actions acquire the exclusive action lock (F04)
$lockStream = Acquire-ActionLock -ToolsDirPath $ToolsDir
try {
    switch ($Action) {
        "Start" {
            [void](Assert-SafePreviewStateDir -StateDir $PreviewMainDir -Label "PreviewMainDir" -CreateIfMissing)
            [void](Assert-SafePreviewStateDir -StateDir $PreviewDevDir  -Label "PreviewDevDir"  -CreateIfMissing)
            $venvs = Resolve-PreviewVenvs -MainRepoPath $MainDir -DevRepoPath $DevDir -ToolsDirPath $ToolsDir -EnsureInstalled

            $mainMeta = Start-PreviewInstance -Role "main" -PythonExe $venvs.MainPython -PreviewScript $previewScript `
                -CodeDir $MainDir -StateDir $PreviewMainDir -PeerStateDir $PreviewDevDir -Port $MainPort
            try {
                $devMeta = Start-PreviewInstance -Role "development" -PythonExe $venvs.DevPython -PreviewScript $previewScript `
                    -CodeDir $DevDir -StateDir $PreviewDevDir -PeerStateDir $PreviewMainDir -Port $DevPort
            } catch {
                $devErr = $_.Exception.Message
                $rollbackStatus = "rolled back and stopped cleanly"
                try {
                    Stop-PreviewInstance -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
                } catch {
                    $rollbackStatus = "ROLLBACK FAILED ($($_.Exception.Message)); main may still be running"
                }
                throw "Failed to start 'development' after 'main' started. Main instance status: $rollbackStatus. Root error: $devErr"
            }

            # F06: Configure ephemeral local owner password via stdin (never logged or saved to disk)
            $effectivePwd = if (-not [string]::IsNullOrWhiteSpace($OwnerPassword)) { $OwnerPassword } else { New-EphemeralPassword }
            Set-PreviewOwnerPassword -Role "main" -PythonExe $venvs.MainPython -PreviewScript $previewScript `
                -CodeDir $MainDir -StateDir $PreviewMainDir -PeerStateDir $PreviewDevDir -Port $MainPort -Password $effectivePwd
            Set-PreviewOwnerPassword -Role "development" -PythonExe $venvs.DevPython -PreviewScript $previewScript `
                -CodeDir $DevDir -StateDir $PreviewDevDir -PeerStateDir $PreviewMainDir -Port $DevPort -Password $effectivePwd

            Write-Host ""
            Write-Host "=== RastiSi Store Admin Dual Preview Ready ==="
            Write-Host "MAIN        : $($mainMeta.admin_url) (SHA: $($mainMeta.git.version_label))"
            Write-Host "MAIN Login  : $($mainMeta.central_login_url)"
            Write-Host "DEVELOPMENT : $($devMeta.admin_url) (SHA: $($devMeta.git.version_label))"
            Write-Host "DEV Login   : $($devMeta.central_login_url)"
            Write-Host "Owner Email : $PREVIEW_OWNER_EMAIL"
            Write-Host "Owner Pass  : $effectivePwd  (ephemeral; console-only, not written to disk/logs)"
            Write-Host "Venv Mode   : $($venvs.Mode) | Main=$($venvs.MainPython) | Dev=$($venvs.DevPython)"
        }

        "Stop" {
            Stop-PreviewInstance -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
            Stop-PreviewInstance -Role "development" -StateDir $PreviewDevDir -ExpectedScriptPath $previewScript
        }

        "Restart" {
            Stop-PreviewInstance -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
            Stop-PreviewInstance -Role "development" -StateDir $PreviewDevDir -ExpectedScriptPath $previewScript

            [void](Assert-SafePreviewStateDir -StateDir $PreviewMainDir -Label "PreviewMainDir" -CreateIfMissing)
            [void](Assert-SafePreviewStateDir -StateDir $PreviewDevDir  -Label "PreviewDevDir"  -CreateIfMissing)
            $venvs = Resolve-PreviewVenvs -MainRepoPath $MainDir -DevRepoPath $DevDir -ToolsDirPath $ToolsDir -EnsureInstalled

            $mainMeta = Start-PreviewInstance -Role "main" -PythonExe $venvs.MainPython -PreviewScript $previewScript `
                -CodeDir $MainDir -StateDir $PreviewMainDir -PeerStateDir $PreviewDevDir -Port $MainPort
            try {
                $devMeta = Start-PreviewInstance -Role "development" -PythonExe $venvs.DevPython -PreviewScript $previewScript `
                    -CodeDir $DevDir -StateDir $PreviewDevDir -PeerStateDir $PreviewMainDir -Port $DevPort
            } catch {
                $devErr = $_.Exception.Message
                $rollbackStatus = "rolled back and stopped cleanly"
                try {
                    Stop-PreviewInstance -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
                } catch {
                    $rollbackStatus = "ROLLBACK FAILED ($($_.Exception.Message)); main may still be running"
                }
                throw "Failed to start 'development' after 'main' started. Main instance status: $rollbackStatus. Root error: $devErr"
            }

            $effectivePwd = if (-not [string]::IsNullOrWhiteSpace($OwnerPassword)) { $OwnerPassword } else { New-EphemeralPassword }
            Set-PreviewOwnerPassword -Role "main" -PythonExe $venvs.MainPython -PreviewScript $previewScript `
                -CodeDir $MainDir -StateDir $PreviewMainDir -PeerStateDir $PreviewDevDir -Port $MainPort -Password $effectivePwd
            Set-PreviewOwnerPassword -Role "development" -PythonExe $venvs.DevPython -PreviewScript $previewScript `
                -CodeDir $DevDir -StateDir $PreviewDevDir -PeerStateDir $PreviewMainDir -Port $DevPort -Password $effectivePwd

            Write-Host ""
            Write-Host "=== RastiSi Store Admin Dual Preview Restarted ==="
            Write-Host "MAIN        : $($mainMeta.admin_url) (SHA: $($mainMeta.git.version_label))"
            Write-Host "DEVELOPMENT : $($devMeta.admin_url) (SHA: $($devMeta.git.version_label))"
            Write-Host "Owner Email : $PREVIEW_OWNER_EMAIL"
            Write-Host "Owner Pass  : $effectivePwd  (ephemeral; console-only, not written to disk/logs)"
        }

        "Capture" {
            $mainState = Get-InstanceProcessState -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
            $devState  = Get-InstanceProcessState -Role "development" -StateDir $PreviewDevDir -ExpectedScriptPath $previewScript
            if ($mainState.Status -ne "Running" -or $devState.Status -ne "Running") {
                throw "Both preview instances must be Running and verified before Capture (Main=$($mainState.Status), Dev=$($devState.Status))."
            }
            $venvs = Resolve-PreviewVenvs -MainRepoPath $MainDir -DevRepoPath $DevDir -ToolsDirPath $ToolsDir
            foreach ($p in @($venvs.MainPython, $venvs.DevPython, $venvs.AuditPython)) {
                if (-not (Test-Path -LiteralPath $p -PathType Leaf)) {
                    throw "Required venv python not found: $p. Run -Action Start first."
                }
            }
            $auditArgs = @(
                $auditScript,
                "--main-port", "$MainPort",
                "--dev-port", "$DevPort",
                "--main-python", $venvs.MainPython,
                "--dev-python", $venvs.DevPython,
                "--reports-root", $ReportsDir,
                "--screenshots-root", $ScreenshotsDir
            )
            if (-not [string]::IsNullOrWhiteSpace($BrowserPath)) {
                $auditArgs += @("--browser", (Normalize-FullPath $BrowserPath))
            }
            $res = Invoke-ExternalCapture -FilePath $venvs.AuditPython -Arguments $auditArgs -WorkingDirectory $DevDir
            if (-not [string]::IsNullOrWhiteSpace($res.StdOut)) {
                Write-Output $res.StdOut.Trim()
            }
            if (-not [string]::IsNullOrWhiteSpace($res.StdErr)) {
                Write-Warning $res.StdErr.Trim()
            }
            if ($res.ExitCode -ne 0) {
                throw "Capture/Audit failed with exit code $($res.ExitCode). Inspect report.json and index.html."
            }
        }

        "Reset" {
            if (-not $ConfirmReset) {
                throw "Reset requires explicit -ConfirmReset flag. No data was modified."
            }
            $mainState = Get-InstanceProcessState -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
            $devState  = Get-InstanceProcessState -Role "development" -StateDir $PreviewDevDir -ExpectedScriptPath $previewScript
            if ($mainState.Status -ne "Stopped" -or $devState.Status -ne "Stopped") {
                throw "Refusing Reset while any instance is Running or Unknown (Main=$($mainState.Status), Dev=$($devState.Status)). Run -Action Stop first."
            }
            if ((Test-PortOpen -Port $MainPort) -or (Test-PortOpen -Port $DevPort)) {
                throw "Refusing Reset while preview port ($MainPort or $DevPort) is still open."
            }

            $targets = @()
            if ($ResetTarget -in @("Both", "Main")) {
                $targets += @{ Role = "main"; Dir = $PreviewMainDir }
            }
            if ($ResetTarget -in @("Both", "Development")) {
                $targets += @{ Role = "development"; Dir = $PreviewDevDir }
            }
            foreach ($t in $targets) {
                # F04 + G01: Valid marker + full recursive child reparse-point check mandatory before Reset
                [void](Assert-SafePreviewStateDir -StateDir $t.Dir -Label "PreviewDir($($t.Role))" -RequireExistingMarker)
                Assert-NoReparsePointInTree -RootDir $t.Dir -Label "PreviewDir($($t.Role))"

                $backupsRoot = Join-Path $t.Dir "backups"
                $archivesRoot = Join-Path $backupsRoot "reset-archives"
                if (-not (Test-Path -LiteralPath $archivesRoot -PathType Container)) {
                    [void](New-Item -ItemType Directory -Path $archivesRoot -Force)
                }
                $stamp = [DateTime]::UtcNow.ToString("yyyyMMdd-HHmmss-fff")
                $randTag = ([System.Guid]::NewGuid().ToString("N")).Substring(0, 8)
                $archiveDir = Join-Path $archivesRoot "reset-$stamp-$randTag"
                [void](New-Item -ItemType Directory -Path $archiveDir -Force)

                $movedItems = @()
                Get-ChildItem -LiteralPath $t.Dir -Force | Where-Object {
                    $_.Name -ne $PREVIEW_MARKER_FILENAME -and $_.Name -ne "backups"
                } | ForEach-Object {
                    $dest = Join-Path $archiveDir $_.Name
                    Move-Item -LiteralPath $_.FullName -Destination $dest -Force
                    $movedItems += $_.Name
                }
                $archiveMeta = @{
                    role            = $t.Role
                    archived_at_utc = [DateTime]::UtcNow.ToString("o")
                    source_dir      = $t.Dir
                    archived_items  = $movedItems
                }
                Set-Content -LiteralPath (Join-Path $archiveDir "archive-meta.json") -Value ($archiveMeta | ConvertTo-Json -Depth 4) -Encoding UTF8
                Write-Host "[$($t.Role)] Preview state archived to '$archiveDir' (DB + Media + prior backups preserved)."
            }
        }

        "Sync" {
            $mainState = Get-InstanceProcessState -Role "main" -StateDir $PreviewMainDir -ExpectedScriptPath $previewScript
            $devState  = Get-InstanceProcessState -Role "development" -StateDir $PreviewDevDir -ExpectedScriptPath $previewScript
            if ($mainState.Status -ne "Stopped" -or $devState.Status -ne "Stopped") {
                throw "Refusing Sync while any instance is Running or Unknown (Main=$($mainState.Status), Dev=$($devState.Status)). Run -Action Stop first."
            }
            $statusRes = Invoke-ExternalCapture -FilePath "git" -Arguments @("-C", $MainDir, "status", "--porcelain")
            if ($statusRes.ExitCode -ne 0 -or -not [string]::IsNullOrWhiteSpace($statusRes.StdOut)) {
                throw "MainDir has local changes or unreadable git status. Refusing fast-forward sync."
            }
            Write-Host "[Sync] Fetching origin into MainDir ($MainDir)..."
            $fetchRes = Invoke-ExternalCapture -FilePath "git" -Arguments @("-C", $MainDir, "fetch", "--prune", "origin")
            if ($fetchRes.ExitCode -ne 0) {
                throw "git fetch failed: $($fetchRes.StdErr)"
            }
            if ($mainRepo.Branch -eq $SyncBranch) {
                $pullRes = Invoke-ExternalCapture -FilePath "git" -Arguments @("-C", $MainDir, "pull", "--ff-only", "origin", $SyncBranch)
                if ($pullRes.ExitCode -ne 0) {
                    throw "git pull --ff-only origin $SyncBranch failed: $($pullRes.StdErr)"
                }
                Write-Host "[Sync] MainDir fast-forwarded on branch '$SyncBranch'."
            } else {
                Write-Host "[Sync] MainDir is on '$($mainRepo.Branch)' (not '$SyncBranch'); fetched origin only without switching branches."
            }
        }
    }
} finally {
    Release-ActionLock -LockStream $lockStream
}
