param(
    [string]$ConfigPath = "config.yaml",
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location $projectRoot

# Only for current process, no global terminal changes.
chcp 65001 > $null
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$OutputEncoding = [Console]::OutputEncoding
$env:PYTHONUTF8 = "1"
$env:PYTHONIOENCODING = "utf-8"

$exeCandidates = @(
    (Join-Path $projectRoot "..\.venv\Scripts\batchsub.exe"),
    (Join-Path $projectRoot ".\.venv\Scripts\batchsub.exe")
)
$exePath = $exeCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $exePath) {
    throw "batchsub.exe not found. Please run: pip install -e ."
}

if ([System.IO.Path]::IsPathRooted($ConfigPath)) {
    $resolvedConfig = $ConfigPath
}
else {
    $resolvedConfig = Join-Path $projectRoot $ConfigPath
}

if (-not (Test-Path $resolvedConfig)) {
    throw "Config file not found: $resolvedConfig"
}

if ($DryRun) {
    Write-Host "DryRun mode, GUI will not start."
    Write-Host "EXE: $exePath"
    Write-Host "CONFIG: $resolvedConfig"
    exit 0
}

& $exePath gui --config $resolvedConfig
exit $LASTEXITCODE

