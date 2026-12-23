# Run from any directory after creating the environment in environment.yml.
$ErrorActionPreference = 'Stop'
Push-Location (Join-Path $PSScriptRoot '..')
try {
    conda run --no-capture-output -n travel-planner travel-planner serve @args
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
