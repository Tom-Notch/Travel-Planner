# Run from any directory after installing the web dependencies.
$ErrorActionPreference = 'Stop'
Push-Location (Join-Path $PSScriptRoot '../web')
try {
    npm.cmd run dev -- @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
