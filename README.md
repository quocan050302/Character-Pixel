# Character-Pixel

Deterministic, offline-first 2D pixel-art sprite pipeline for Roblox and generic 2D engines.
Takes raw chroma-keyed sprite sheets and produces validated, nearest-neighbor normalized frames,
packed atlas pages, SHA-256 manifests, animated GIF/contact-sheet previews, a local browser preview
UI, and Roblox/generic export bundles.

## Target Profiles & Downstream Bridge

- **Versioned profiles** ([`docs/PROFILE_MATRIX.md`](docs/PROFILE_MATRIX.md)): `authoring_highres`,
  `apl_legacy_9state` (63 frames, exact 9-row order), and `apl_a85_candidate` (`48/64/80/160` px
  candidates, `BLOCKED_RUNTIME_CONTRACT`).
- **Safe downstream adapter** ([`docs/APL_BRIDGE.md`](docs/APL_BRIDGE.md)):
  `character-pixel apl {inspect,plan,verify,apply,rollback}` (read-only plan/verify, sandbox-only
  atomic apply with rollback).
- **Decoupled gates** ([`docs/QUALITY_GATES.md`](docs/QUALITY_GATES.md)): `technical_export_valid`,
  `contract_compatible`, `owner_approved`, and `production_ready` (fail-closed).
- **Standalone Character Factory (CP-03/CP-04)** ([`docs/FACTORY_CONTRACT.md`](docs/FACTORY_CONTRACT.md), [`docs/CP04_AUTOMATION_CONTRACT.md`](docs/CP04_AUTOMATION_CONTRACT.md)):
  `character-pixel factory {init,status,plan,generate,import-result,review,repair,build,export,batch,resume,migrate,rollback}`
  plus CP-04 automated worker protocol (`factory worker {doctor,status,claim,complete,fail,reconcile,drain}`),
  role presets (`tank_shield`, `melee`, `ranged_archer`, `mage`, `floating_support`, `boss`),
  enhanced visual/temporal QC, body/VFX layer metadata, portable `.zip` project bundles
  (`factory bundle {export,verify,import}` — see [`docs/PROJECT_PORTABILITY.md`](docs/PROJECT_PORTABILITY.md)),
  and a 10-view local dark-studio UI with capability banner (`AI_EXECUTOR_CONNECTED` / `WAITING_FOR_EXECUTOR`), worker lease/reconcile controls, layer mode toggle, Skill Designer (`view-skills`), VFX & Projectile Workspace (`view-vfx`), and Boss Phase Manager (`view-phases`).
- **CP-05 / CP-05.1 / CP-05.2 / CP-05.2.1 / CP-05.2.2 Unified Skill, VFX, Boss Phase & Strict Export:**
  `factory skill {propose,add,list,normalize,validate}`, `factory vfx {add,list,normalize,validate,compose}`,
  `factory phase {add,list,normalize,validate}`, `factory export-unified --mode preview|production`,
  `factory export-runtime --mode preview|production`, `factory verify-runtime <runtime_zip_or_dir>`, and `factory render-runtime-previews <runtime_zip_or_dir> -o <dir> [--render-anchor-overlays]` — plus Portable v2 (`2.0.0`) bundles backward-compatible with CP-04 `1.x`.
  Minimal runtime packages emit **normalized transparent RGBA PNG atlases only** (zero raw JPEGs in production), use an exact rational timebase (`rational_ms`) with per-source/per-instance frame coverage, enforce strict boss phase ownership (zero silent Phase 1 fallback), carry non-destructive `body_transform` scale/pivot/foot calibration and named VFX anchor resolution (`ground`/`body_center`/`hand_weapon`), enforce `.character_pixel_managed_export.json` on overwrites, and protect project/input descendant paths (`UNMANAGED_OUTPUT_DIR` / `PROTECTED_DESCENDANT_DIR` -> HTTP 403; `OVERWRITE_REFUSED` -> HTTP 409).
  Strict `mode="production"` fails closed (non-zero CLI / HTTP 422 UI with `production_ok: false` + `blocker_codes`) on incomplete packages (`BODY_FRAME_COVERAGE_INCOMPLETE`, `VFX_FRAME_COVERAGE_INCOMPLETE`, `INVALID_PLAYBACK_TIMING`, `PHASE_OWNERSHIP_VIOLATION`, `TIMING_CONTRACT_CONFLICT`, `INVALID_EVENT_TIMESTAMP`, `VFX_ANCHOR_UNRESOLVED`, `INVALID_TRANSFORM_CONTRACT`, `SKILL_PLAYBACK_EMPTY`, `SKILL_BINDING_MISSING`, `SKILL_COVERAGE_INCOMPLETE`, `PHASE_SKILL_CLIP_MISSING`, `PHASE_FALLBACK_TO_PHASE1`, `RUNTIME_REF_UNRESOLVED`, `OPAQUE_KEY_FLOOD`, `RAW_JPEG_IN_RUNTIME`, `PHASE_CLIPS_INCOMPLETE`, `PORTFOLIO_INCOMPLETE`).
  `game_integration_ready` is always `false`. See [`docs/TIMELINE_CONTRACT.md`](docs/TIMELINE_CONTRACT.md), [`docs/VFX_ANCHOR_CONTRACT.md`](docs/VFX_ANCHOR_CONTRACT.md), [`docs/RUNTIME_PLAYBACK_GATE.md`](docs/RUNTIME_PLAYBACK_GATE.md), [`docs/EXPORT_SCHEMA.md`](docs/EXPORT_SCHEMA.md), [`docs/BLOCKER_CODE_REGISTRY.md`](docs/BLOCKER_CODE_REGISTRY.md), and [`docs/APL_IMPORT_CONTRACT.md`](docs/APL_IMPORT_CONTRACT.md).

## Two Modes

- **Offline Mode (default, no AI/network/Studio required):** Runs `doctor`, `demo`, `build`,
  `validate`, `preview`, `export`, and `pytest` purely from committed raw PNGs and JSON configs.
- **AI-Assisted Mode (optional):** Uses an external image-generation workflow or the optional
  `generate2dsprite` skill to create new raw chroma-keyed sprite sheets (`#00FF00`) before importing
  them with `import-sheet`. Offline CLI usage does **not** require installing any AI skill.

## Sample Asset: Gate Warden

The repository ships the complete **Gate Warden** (`elite`) sample fixture:
**9 states / 63 real frames / 3 atlas pages** (`gate_warden.png`, `gate_warden_1.png`,
`gate_warden_2.png`) at `192x192` cell size with pivot `(96, 184)`.

| State | Grid | Frames | FPS | Loop | Event |
| --- | --- | --- | --- | --- | --- |
| `idle` | `2x3` | 6 | 8 | yes | — |
| `run` | `2x3` | 6 | 10 | yes | — |
| `attack` | `2x3` | 6 | 12 | no | `3:hit` |
| `cast` | `2x4` | 8 | 12 | no | `2:charge` |
| `ultimate` | `2x5` | 10 | 12 | no | `3:hit` |
| `hit` | `1x3` | 3 | 12 | no | — |
| `defeat` | `2x3` | 6 | 10 | no | — |
| `victory` | `2x3` | 6 | 8 | yes | — |
| `awaken` | `3x4` | 12 | 8 | no | `2:charge` |

## 5-Minute Quickstart (macOS)

```bash
git clone https://github.com/quocan050302/Character-Pixel.git
cd Character-Pixel
./scripts/setup.sh
```

Or create the virtual environment manually:

```bash
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.lock
.venv/bin/python -m pip install -e ".[dev]" --no-deps
```

Run the offline workflow:

```bash
.venv/bin/python -m character_pixel doctor
.venv/bin/python -m character_pixel demo --output-dir outputs/demo
.venv/bin/python -m character_pixel validate outputs/demo/manifest.json
.venv/bin/python -m character_pixel preview outputs/demo --open
.venv/bin/python -m character_pixel export outputs/demo/manifest.json --target roblox --output-dir outputs/demo/roblox
.venv/bin/pytest
```

## 5-Minute Quickstart (Windows PowerShell)

All Windows commands below are native PowerShell (no Bash syntax, no global ExecutionPolicy change):

```powershell
git clone https://github.com/quocan050302/Character-Pixel.git
Set-Location Character-Pixel
.\scripts\setup.ps1
```

Or create the virtual environment manually (if you prefer not to run the script):

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.lock
.\.venv\Scripts\python.exe -m pip install -e ".[dev]" --no-deps
```

Run the offline workflow:

```powershell
.\.venv\Scripts\python.exe -m character_pixel doctor
.\.venv\Scripts\python.exe -m character_pixel demo --output-dir outputs/demo
.\.venv\Scripts\python.exe -m character_pixel validate outputs/demo/manifest.json
.\.venv\Scripts\python.exe -m character_pixel preview outputs/demo --open
.\.venv\Scripts\python.exe -m character_pixel export outputs/demo/manifest.json --target roblox --output-dir outputs/demo/roblox
.\.venv\Scripts\pytest.exe
```

## Cross-OS Real-Art Re-Export & Verification Helper (`scripts/hf1_reexport_and_verify.py`)

Run on Windows or macOS holding the private character projects (`shrine_guard`, `gate_warden`, `obsidian_regent`, `lantern_archer`). Supports both `.zip` (`<cid>_runtime.zip`, `runtime/<cid>_runtime.zip`) and directory (`<cid>_runtime/`, `<cid>/`) baseline layouts for raw PNG + decoded RGBA SHA-256 verification, and executes a **true portable roundtrip** (import into a clean Unicode/spaces temp root, re-export runtime from the restored project, verify + consume + compare PNG/RGBA/semantic parity):

```powershell
# Windows PowerShell
.\.venv\Scripts\python.exe scripts/hf1_reexport_and_verify.py `
  --projects-root projects `
  --out-dir outputs/CHARACTER-PIXEL-05.2.2-HF1-REAL-ART-FINAL `
  --baseline-dir outputs/CHARACTER-PIXEL-05.2.2/runtime
```

```bash
# macOS
./.venv/bin/python scripts/hf1_reexport_and_verify.py \
  --projects-root projects \
  --out-dir outputs/CHARACTER-PIXEL-05.2.2-HF1-REAL-ART-FINAL \
  --baseline-dir outputs/CHARACTER-PIXEL-05.2.2/runtime
```

Flags: `--projects-root` (required), `--out-dir`, `--baseline-dir` (optional, ZIP or dir), `--characters <id...>`, `--mode {production,preview}`.

## Requirements

- Python `>=3.11,<3.14`
- Pinned dependencies in `requirements.lock` (Pillow, NumPy, pytest for dev)
- Optional: Roblox Studio (manual desktop testing only; CI marks Studio as `WINDOWS_STUDIO_NOT_RUN`)

## Documentation Map

- [Windows Handoff](docs/WINDOWS_HANDOFF.md) — step-by-step morning checklist for Windows
- [macOS Setup](docs/MACOS_SETUP.md) — macOS setup and smoke verification
- [Architecture](docs/ARCHITECTURE.md) — pipeline stages and repository layout
- [CLI Reference](docs/CLI.md) — every subcommand and flag
- [Authoring Workflow](docs/AUTHORING_WORKFLOW.md) — creating a new character (Offline & AI-Assisted)
- [Quality Gates](docs/QUALITY_GATES.md) — validation checks and release gates
- [Troubleshooting](docs/TROUBLESHOOTING.md) — common errors and fixes
- [Current State](CURRENT_STATE.json) and [Next Agent Handoff](NEXT_AGENT.md)
