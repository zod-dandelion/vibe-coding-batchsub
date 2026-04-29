param(
    [Parameter(Mandatory = $true)]
    [string]$Source,

    [Parameter(Mandatory = $true)]
    [string]$TempDestination,

    [Parameter(Mandatory = $true)]
    [string]$FinalDestination
)

$ErrorActionPreference = 'Stop'

if ([IO.Path]::GetExtension($TempDestination).ToLowerInvariant() -ne '.zip') {
    throw "TempDestination must end with .zip: $TempDestination"
}

Remove-Item -LiteralPath $TempDestination -Force -ErrorAction SilentlyContinue
Compress-Archive -Path $Source -DestinationPath $TempDestination -Force

for ($i = 0; $i -lt 8; $i++) {
    try {
        if (Test-Path -LiteralPath $FinalDestination) {
            Remove-Item -LiteralPath $FinalDestination -Force -ErrorAction Stop
        }

        Move-Item -LiteralPath $TempDestination -Destination $FinalDestination -Force -ErrorAction Stop
        exit 0
    } catch {
        Start-Sleep -Milliseconds 500
    }
}

throw "Failed to place archive: $FinalDestination"
