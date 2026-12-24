# Windows Handoff Guide

Step-by-step PowerShell checklist for picking up **Character-Pixel** on Windows.
No Bash commands or global `ExecutionPolicy` weakening are required.

## 1. Clone `master` and Verify State

```powershell
git clone https://github.com/quocan050302/Character-Pixel.git
Set-Location Character-Pixel
git branch --show-current
git rev-parse --short HEAD
git status -sb
```

Expected branch: `master`, clean working tree.

## 2. Verify Gate Warden Raw Checksums

Compare the canonical reference SHA-256 against `assets/raw/gate_warden_ai_lineage.json`:

```powershell
(Get-FileHash -Algorithm SHA256 .\assets\canonical\gate_warden.png).Hash.ToLower()
```

Expected: `6dead80cc78e5a8d11929674a12733a8054daa0630a5eb643f4ebe276969ae94`.

## 3. Setup Environment and Run Smoke Check

```powershell
.\scripts\setup.ps1
.\scripts\smoke.ps1
```

If PowerShell blocks running local scripts without changing global policy, run the Python commands directly:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" --no-deps
.\.venv\Scripts\python.exe -m character_pixel doctor
.\.venv\Scripts\python.exe -m character_pixel demo --output-dir outputs/smoke
.\.venv\Scripts\python.exe -m character_pixel validate outputs/smoke/manifest.json
.\.venv\Scripts\python.exe -m character_pixel export outputs/smoke/manifest.json --target roblox --output-dir outputs/smoke/roblox --allow-overwrite
```

## 4. Run the Full Offline Demo

```powershell
.\.venv\Scripts\python.exe -m character_pixel demo --output-dir outputs/demo
```

Expected key outputs in `outputs/demo/`:

- `manifest.json` — schema-validated sprite manifest (9 states, 63 frames, 3 pages)
- `gate_warden.png`, `gate_warden_1.png`, `gate_warden_2.png` — packed atlas pages
- Static preview artifacts (animated GIFs and contact sheets)

## 5. Launch the Local Preview UI

```powershell
.\.venv\Scripts\python.exe -m character_pixel preview outputs/demo --host 127.0.0.1 --port 8765 --open
```

Open `http://127.0.0.1:8765` if your browser does not launch automatically. Press `Ctrl+C` to stop.

## 6. Run Tests

```powershell
.\.venv\Scripts\pytest.exe
```

## 7. Optional: AI-Assisted Mode (`generate2dsprite` Skill)

The offline CLI does **not** require installing any AI skill. Only install `generate2dsprite` if you
plan to generate new raw chroma-keyed sprite sheets:

- **macOS skill path:** `~/.gemini/config/skills/generate2dsprite`
- **Windows skill path:** `%USERPROFILE%\.gemini\config\skills\generate2dsprite`

After generating a raw sheet (`#00FF00` background), register it with:

```powershell
.\.venv\Scripts\python.exe -m character_pixel import-sheet configs/<id>.json --state <state> <path-to-sheet.png> --grid 2x3 --frames 6 --fps 10
```

## 8. Optional: Windows Roblox Studio Manual Test

CI does **not** run Roblox Studio (`WINDOWS_STUDIO_NOT_RUN`). For manual desktop verification:

1. Use the exported bundle in `outputs/demo/roblox/`.
2. Follow `docs/ROBLOX_INTEGRATION.md` for uploading atlas PNGs and binding `SpriteSheet` /
   `ImageRectOffset` / `ImageRectSize`.
3. Do not promote Gate Warden into production game assets until owner visual acceptance is complete
   (`PRODUCTION_GAME_INTEGRATION_APPROVED=false`).

## 9. Troubleshooting

- **`py` not found:** Install Python 3.11, 3.12, or 3.13 from python.org and check "Add python.exe to PATH".
- **Script execution disabled:** Use the manual `py -3.11 -m venv .venv` commands above instead of changing global `ExecutionPolicy`.
- **Port 8765 in use:** Pass `--port 8766` to `character_pixel preview`.
- **More fixes:** See `docs/TROUBLESHOOTING.md`.


## CP-03 Factory Verification (Windows PowerShell)

```powershell
.\.venv\Scripts\python.exe -m character_pixel factory init ci_smoke_hero --projects-root outputs\factory_smoke\projects --tier standard --profile apl_legacy_9state --json
.\.venv\Scripts\python.exe -m character_pixel factory plan ci_smoke_hero --projects-root outputs\factory_smoke\projects --profile apl_legacy_9state --json
.\.venv\Scripts\python.exe -m character_pixel factory status ci_smoke_hero --projects-root outputs\factory_smoke\projects --json
```

See [`FACTORY_WORKFLOW.md`](FACTORY_WORKFLOW.md) and [`BATCH_RESUME.md`](BATCH_RESUME.md).

## CP-04 Worker & Portable Bundle Verification (Windows PowerShell)

```powershell
.\.venv\Scripts\python.exe -m character_pixel factory worker doctor --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory worker status --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory bundle export ci_smoke_hero --projects-root outputs\factory_smoke\projects --output "outputs\portable test\ci_smoke_hero.zip" --json
.\.venv\Scripts\python.exe -m character_pixel factory bundle verify "outputs\portable test\ci_smoke_hero.zip" --json
.\.venv\Scripts\python.exe -m character_pixel factory bundle import "outputs\portable test\ci_smoke_hero.zip" --projects-root "outputs\imported projects" --json
```

See [`CP04_AUTOMATION_CONTRACT.md`](CP04_AUTOMATION_CONTRACT.md) and [`PROJECT_PORTABILITY.md`](PROJECT_PORTABILITY.md).

## CP-05 / CP-05.2 / CP-05.2.1 / CP-05.2.2 Unified Skill, VFX, Boss Phase & Export Verification (Windows PowerShell)

```powershell
.\.venv\Scripts\python.exe -m character_pixel factory skill propose ci_smoke_hero --projects-root outputs\factory_smoke\projects --tier boss --role boss --element shadow --weapon greatsword --overwrite --json
# Optional dedicated skill body sheet normalization (e.g. custom melee sheet):
# .\.venv\Scripts\python.exe -m character_pixel factory skill normalize <char_id> --skill-id <sid> --source <rel> --grid 2x3 --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory skill validate ci_smoke_hero --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory vfx normalize ci_smoke_hero --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory vfx validate ci_smoke_hero --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory phase normalize ci_smoke_hero --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory phase validate ci_smoke_hero --projects-root outputs\factory_smoke\projects --json
.\.venv\Scripts\python.exe -m character_pixel factory export-unified ci_smoke_hero --projects-root outputs\factory_smoke\projects -o outputs\factory_smoke\unified --mode preview --allow-overwrite --json
.\.venv\Scripts\python.exe -m character_pixel factory export-runtime ci_smoke_hero --projects-root outputs\factory_smoke\projects -o outputs\factory_smoke\runtime --mode preview --allow-overwrite --json
.\.venv\Scripts\python.exe -m character_pixel factory verify-runtime outputs\factory_smoke\runtime --json
.\.venv\Scripts\python.exe -m character_pixel factory render-runtime-previews outputs\factory_smoke\runtime -o outputs\factory_smoke\runtime_previews --render-anchor-overlays --json
```

See [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md), [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`CP05_WORKER_EXECUTION_CONTRACT.md`](CP05_WORKER_EXECUTION_CONTRACT.md), [`CP05_UNIFIED_EXPORT_CONTRACT.md`](CP05_UNIFIED_EXPORT_CONTRACT.md), [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md), and [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md).
