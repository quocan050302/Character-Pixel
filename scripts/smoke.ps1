Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$venvPy = ".\.venv\Scripts\python.exe"
if (Test-Path -Path $venvPy) {
    $py = $venvPy
} else {
    $py = "python"
}

Write-Host "[1/4] doctor"
& $py -m character_pixel doctor
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[2/4] demo"
& $py -m character_pixel demo --output-dir outputs/smoke
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[3/4] validate"
& $py -m character_pixel validate outputs/smoke/manifest.json
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "[4/4] export --target roblox"
& $py -m character_pixel export outputs/smoke/manifest.json --target roblox --output-dir outputs/smoke/roblox --allow-overwrite
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Smoke checks passed. Preview with: $py -m character_pixel preview outputs/smoke --open"
