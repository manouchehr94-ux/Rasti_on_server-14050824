[CmdletBinding()]
param(
    [string] $Archive = "$env:LOCALAPPDATA\RastiSi\release-artifacts\local-review-20261202-085537-30e1dea9\rastisi-174fc61665cd.tar.gz",
    [string] $Target = "174fc61665cd441d15bead71a391a6da5e5cb0c5",
    [string] $Source = "df0d550979b200f5d83e05917a4b7c68593835e9",
    [string] $ExpectedSha256 = "7a611ce7d843d7f88df4100af8acef9dc7dcae3f58fb1e4de59913a6a57761ae"
)
$ErrorActionPreference = 'Stop'
$Repo = 'manouchehr94-ux/Rasti_on_server-14050824'

function Invoke-Gh {
    & gh @args
    if ($LASTEXITCODE -ne 0) { throw "GitHub CLI failed with exit code $LASTEXITCODE." }
}

if ($Target -cnotmatch '^[a-f0-9]{40}$' -or $Source -cnotmatch '^[a-f0-9]{40}$' -or
    $ExpectedSha256 -cnotmatch '^[a-f0-9]{64}$') { throw 'Invalid commit or SHA256.' }
$File = Get-Item -LiteralPath $Archive
if ($File.Name -cne "rastisi-$($Target.Substring(0,12)).tar.gz" -or
    (Get-FileHash -LiteralPath $File.FullName -Algorithm SHA256).Hash -ine $ExpectedSha256) {
    throw 'Archive name or SHA256 does not match the approved package.'
}
if ((Invoke-Gh api "repos/$Repo" --jq .private) -ne 'true') { throw 'A private repository is required.' }
# Verify the test-only workflow is installed before uploading any bytes.
Invoke-Gh workflow view offline-artifact-ci.yml --repo $Repo --ref main | Out-Null
$Tag = "offline-ci-$($Target.Substring(0,12))-$($ExpectedSha256.Substring(0,12))"
# List draft releases directly. GitHub's "release by tag" endpoint can omit drafts.
$Lookup = ".[] | select(.tag_name == `"$Tag`")"
$Release = Invoke-Gh api --paginate "repos/$Repo/releases?per_page=100" --jq $Lookup
if (-not $Release) {
    Invoke-Gh release create $Tag --repo $Repo --target $Target --draft --title "Offline artifact CI $Tag" --notes 'CI input only. Keep unpublished.' | Out-Null
    $Release = Invoke-Gh api --paginate "repos/$Repo/releases?per_page=100" --jq $Lookup
}
$Metadata = $Release | ConvertFrom-Json
if ($Metadata.draft -ne $true -or $Metadata.target_commitish -cne $Target) { throw 'Expected a private draft for the exact target.' }
$Asset = $Metadata.assets | Where-Object name -CEQ $File.Name
if (-not $Asset) {
    Invoke-Gh release upload $Tag $File.FullName --repo $Repo
    $Metadata = (Invoke-Gh api "repos/$Repo/releases/$($Metadata.id)") | ConvertFrom-Json
    $Asset = $Metadata.assets | Where-Object name -CEQ $File.Name
}
if (-not $Asset.id -or $Asset.size -ne $File.Length) { throw 'Uploaded asset is missing or has the wrong size.' }
Invoke-Gh workflow run offline-artifact-ci.yml --repo $Repo --ref main -f "asset_id=$($Asset.id)" -f "sha=$Target" -f "from_sha=$Source" -f "artifact_sha256=$ExpectedSha256"
Write-Output "Artifact CI submitted. Follow: https://github.com/$Repo/actions/workflows/offline-artifact-ci.yml"
