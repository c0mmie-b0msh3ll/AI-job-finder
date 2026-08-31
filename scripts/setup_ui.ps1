param([switch]$SkipBuild)

$ErrorActionPreference = "Stop"
$workspace = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$ui = Join-Path $workspace "ui"
$nodeVersion = (& node --version).TrimStart("v")
if ([version]$nodeVersion -lt [version]"22.13.0") {
    throw "FreshApply UI requires Node 22.13 or newer; found $nodeVersion."
}

Push-Location $ui
try {
    npm ci --no-audit --no-fund
    if (-not $SkipBuild) { npm run build }
} finally {
    Pop-Location
}

Write-Host "FreshApply UI is ready. Run: freshapply ui --config config.json"
