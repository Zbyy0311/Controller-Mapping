[CmdletBinding()]
param(
    [ValidateSet('Verify', 'Prepare')]
    [string]$Mode = 'Verify'
)

$ErrorActionPreference = 'Stop'
$python = Get-Command py -ErrorAction SilentlyContinue
if ($python) {
    & $python.Source -3 (Join-Path $PSScriptRoot '..\..\scripts\prepare-native-tools.py') --mode $Mode --scope sdk
} else {
    $python = Get-Command python -ErrorAction Stop
    & $python.Source (Join-Path $PSScriptRoot '..\..\scripts\prepare-native-tools.py') --mode $Mode --scope sdk
}
if ($LASTEXITCODE -ne 0) { throw "Native SDK $Mode failed ($LASTEXITCODE)" }
