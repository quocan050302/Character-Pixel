# Troubleshooting

## Python version error
`doctor` or setup scripts require Python `>=3.11,<3.14`.
- **macOS:** Check available versions with `which python3.11 python3.12 python3.13`.
- **Windows:** Check with `py -0p` and run `py -3.11 -m venv .venv`.

## PowerShell blocks `.\scripts\setup.ps1` or `.\scripts\smoke.ps1`
Do **not** weaken the global `ExecutionPolicy`. Run the direct Python commands from
`docs/WINDOWS_HANDOFF.md` instead:
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" --no-deps
```

## Preview server port already in use
Port `8765` is the default. Start on another port:
```bash
.venv/bin/python -m character_pixel preview outputs/demo --port 8766 --open
```

## `validate` reports semi-alpha or residual chroma pixels
- Confirm the raw sheet uses a flat `#00FF00` background (or pass `--key-color` matching the sheet).
- Avoid JPEG compression or anti-aliased scaling before calling `import-sheet`.
- For inspection only, pass `--no-strict-pixel` to see the rest of the validation report.

## `manifest.json` not found
Pass either the path to `manifest.json` or the bundle directory containing it (for example
`outputs/demo` or `outputs/demo/manifest.json`).

## Roblox Studio tests not run in CI
CI runs headless Python checks only (`WINDOWS_STUDIO_NOT_RUN`). Manual desktop testing is
documented in `docs/WINDOWS_HANDOFF.md` and `docs/ROBLOX_INTEGRATION.md`.
