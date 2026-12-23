Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

function Find-SupportedPython {
    $candidates = @(
        @{ Cmd = "py"; Args = @("-3.13") },
        @{ Cmd = "py"; Args = @("-3.12") },
        @{ Cmd = "py"; Args = @("-3.11") },
        @{ Cmd = "python"; Args = @() }
    )

    foreach ($candidate in $candidates) {
        if (Get-Command $candidate.Cmd -ErrorAction SilentlyContinue) {
            try {
                & $candidate.Cmd @($candidate.Args + @("-c", "import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else 1)")) *> $null
                if ($LASTEXITCODE -eq 0) {
                    return $candidate
                }
            } catch {
                continue
            }
        }
    }

    return $null
}

$py = Find-SupportedPython
if ($null -eq $py) {
    Write-Error "Python >=3.11,<3.14 is required but was not found (checked py -3.13/-3.12/-3.11 and python)."
    exit 1
}

$ver = & $py.Cmd @($py.Args + @("--version"))
Write-Host "Using Python: $ver"

if (-not (Test-Path -Path ".venv")) {
    Write-Host "Creating virtual environment at .venv..."
    & $py.Cmd @($py.Args + @("-m", "venv", ".venv"))
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
}

$venvPy = ".\.venv\Scripts\python.exe"
if (-not (Test-Path -Path $venvPy)) {
    Write-Error "Expected virtual environment interpreter not found at $venvPy"
    exit 1
}

& $venvPy -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $venvPy -m pip install -r requirements.lock
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

& $venvPy -m pip install -e ".[dev]" --no-deps
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host "Setup complete. Run smoke check with: .\scripts\smoke.ps1"
