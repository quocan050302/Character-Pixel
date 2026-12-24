# Next Agent Handoff

## Current Status

- Branch: `master`
- Tested payload commit (CP-05.2.2 merge: exact `Fraction` rational timebase & source-frame coverage closing index-7 drops, strict Boss phase namespace/order/state ownership, non-destructive `body_transform` & stable logical viewport, authoritative `executable_timing` vs `design_intent_timing`, named VFX anchor resolver with `--render-anchor-overlays` and zero center fallback, UI/docs/CI sync): `1c70d3a`
- Milestone: `CP05_2_2_PRECISION_OWNERSHIP_SCALE_ANCHOR_TIMING`
- Test status on payload commit: **222 passed, 2 skipped** (Windows symlink privilege), **0 failed**
- Sample & E2E verification: CP-05.2.2 **4/4** strict `production_ok=True` (`RAW_JPEG=0`, `opaque_key_ratio_max=0.0`), isolated runtime-only verification **12/12 skills**, **9/9 Boss phase variants**, **31/31 layers**, **16/16 body variants & 15/15 VFX instances full source-frame coverage (0 missing indices, incl. index 7 restored on `gate_shockwave`, `lantern_flare`, `regent_dominion`)**, **266/266 logical timeline samples**, **489 encoded GIF frames**, **48 events**, `252/252` core native RGBA crop hashes preserved, `4/4` portable roundtrip OK, `9/9` `SHA256SUMS.txt` verified in local gitignored outputs.
- `PRODUCTION_GAME_INTEGRATION_APPROVED=false`
- `GAME_INTEGRATION_APPROVED=false`
- Owner visual acceptance: **PENDING** (`owner_approved=false`, `visual_reviewer_pass=false`)
- CI Roblox Studio status: `WINDOWS_STUDIO_NOT_RUN`
- New CP-03 capabilities:
  - Standalone Character Generation Factory (`src/character_pixel/factory/*`): `init`, `status`, `plan`, `generate`, `import-result`, `review`, `repair`, `build`, `export`, `batch`, `resume`, `migrate`, `rollback`
  - Honest two-mode provider contract (`agent_assisted` `WAITING_FOR_AGENT` vs `offline_manual`, `is_available()=False` in standalone Python)
  - Revision-scoped deterministic `job_id`s, cross-revision attempt tracking, `DUPLICATE_JOB_ID_COLLISION` fail-closed protection, and rollback safety
  - 7-view local dark-studio Factory UI (`src/character_pixel/preview/`): Library, New Character, Canonical Review, Animation Factory, Animation Review, Build/Export, Batch Queue

## Exact Re-Verification Commands

### macOS

```bash
./scripts/smoke.sh
.venv/bin/pytest
.venv/bin/python scripts/ui_smoke.py
.venv/bin/python -m character_pixel factory init ci_smoke_hero --projects-root outputs/factory_smoke --tier standard --profile apl_legacy_9state
.venv/bin/python -m character_pixel factory plan ci_smoke_hero --projects-root outputs/factory_smoke
.venv/bin/python -m character_pixel factory status ci_smoke_hero --projects-root outputs/factory_smoke
.venv/bin/python -m character_pixel factory batch --projects-root outputs/factory_smoke --batch-dir outputs/factory_smoke/batch --characters ci_smoke_hero
.venv/bin/python -m character_pixel factory resume --projects-root outputs/factory_smoke --batch-dir outputs/factory_smoke/batch
.venv/bin/python -m character_pixel demo --output-dir outputs/demo
.venv/bin/python -m character_pixel validate outputs/demo/manifest.json
.venv/bin/python -m character_pixel export outputs/demo/manifest.json --target roblox --output-dir outputs/demo/roblox
```

### Windows PowerShell

```powershell
.\scripts\smoke.ps1
.\.venv\Scripts\pytest.exe
.\.venv\Scripts\python.exe scripts/ui_smoke.py
.\.venv\Scripts\python.exe -m character_pixel factory init ci_smoke_hero --projects-root outputs/factory_smoke --tier standard --profile apl_legacy_9state
.\.venv\Scripts\python.exe -m character_pixel factory plan ci_smoke_hero --projects-root outputs/factory_smoke
.\.venv\Scripts\python.exe -m character_pixel factory status ci_smoke_hero --projects-root outputs/factory_smoke
.\.venv\Scripts\python.exe -m character_pixel factory batch --projects-root outputs/factory_smoke --batch-dir outputs/factory_smoke/batch --characters ci_smoke_hero
.\.venv\Scripts\python.exe -m character_pixel factory resume --projects-root outputs/factory_smoke --batch-dir outputs/factory_smoke/batch
.\.venv\Scripts\python.exe -m character_pixel demo --output-dir outputs/demo
.\.venv\Scripts\python.exe -m character_pixel validate outputs/demo/manifest.json
.\.venv\Scripts\python.exe -m character_pixel export outputs/demo/manifest.json --target roblox --output-dir outputs/demo/roblox
```

### Local Factory UI

```bash
character-pixel preview --projects-root projects --host 127.0.0.1 --port 8765
```

## Recommended Next Actions

1. Review all 3 characters' contact sheets, GIFs, and QC notes in the private review bundle or local preview UI (`http://127.0.0.1:8765`).
2. Decide on owner visual sign-off and any optional art re-authoring (e.g., separate VFX layers flagged `ART_REAUTHOR_VFX_REQUIRED`, `obsidian_regent/defeat` facing direction, `obsidian_regent/awaken` frames 1-2 crown crest).
3. Keep `PRODUCTION_GAME_INTEGRATION_APPROVED=false` and `GAME_INTEGRATION_APPROVED=false` until owner visual acceptance and manual Roblox Studio verification pass.
4. See `docs/FACTORY_CONTRACT.md`, `docs/FACTORY_WORKFLOW.md`, `docs/GENERATION_PROVIDER.md`, `docs/IDENTITY_LOCK.md`, `docs/ANIMATION_PROFILE.md`, `docs/BATCH_RESUME.md`, and `docs/ANTIGRAVITY_FACTORY_SKILL.md` for full CP-03 contracts.

## CP-04 Commands (worker queue, portable bundles, resume)

### Windows PowerShell

```powershell
.\.venv\Scripts\python.exe -m character_pixel factory worker doctor --json
.\.venv\Scripts\python.exe -m character_pixel factory worker status --projects-root projects --json
.\.venv\Scripts\python.exe -m character_pixel factory worker reconcile --projects-root projects --json
.\.venv\Scripts\python.exe -m character_pixel factory bundle export <id> --projects-root projects -o <id>.zip
.\.venv\Scripts\python.exe -m character_pixel factory bundle verify <id>.zip
.\.venv\Scripts\python.exe -m character_pixel factory bundle import <id>.zip --projects-root <target-projects-root>
.\.venv\Scripts\python.exe -m character_pixel factory resume --projects-root projects --batch-dir <batch-dir>
```

### macOS

```bash
.venv/bin/python -m character_pixel factory worker doctor --json
.venv/bin/python -m character_pixel factory worker status --projects-root projects --json
.venv/bin/python -m character_pixel factory bundle export <id> --projects-root projects -o <id>.zip
.venv/bin/python -m character_pixel factory bundle verify <id>.zip
.venv/bin/python -m character_pixel factory resume --projects-root projects --batch-dir <batch-dir>
```

Gates remain: PRODUCTION_GAME_INTEGRATION_APPROVED=false, GAME_INTEGRATION_APPROVED=false, owner visual acceptance PENDING, WINDOWS_STUDIO_NOT_RUN. Confirm exact flags with `factory worker --help` / `factory bundle --help` and `docs/CP04_AUTOMATION_CONTRACT.md` / `docs/PROJECT_PORTABILITY.md`.

## CP-05 Commands (skills, VFX components, boss phases, unified export)

```bash
character-pixel factory skill propose <id> --projects-root projects --tier boss --role striker --element moonlight
character-pixel factory skill list <id> --projects-root projects
character-pixel factory skill validate <id> --projects-root projects
character-pixel factory vfx list <id> --projects-root projects
character-pixel factory vfx validate <id> --projects-root projects
character-pixel factory phase list <id> --projects-root projects
character-pixel factory phase validate <id> --projects-root projects
character-pixel factory export-unified <id> --projects-root projects -o outputs/<id>_unified
character-pixel factory bundle export <id> --projects-root projects -o <id>_v2.zip
character-pixel factory bundle verify <id>_v2.zip
```

See `docs/EXPORT_SCHEMA.md`, `docs/APL_IMPORT_CONTRACT.md`, `docs/CP05_WORKER_EXECUTION_CONTRACT.md`, `docs/CP05_SKILL_CONTRACT.md`, `docs/CP05_VFX_COMPONENT_CONTRACT.md`, `docs/CP05_BOSS_PHASE_CONTRACT.md`, and `docs/CP05_UNIFIED_EXPORT_CONTRACT.md` for full CP-05/CP-05.1 contracts. Gates remain closed (`GAME_INTEGRATION_APPROVED=false`, `PRODUCTION_GAME_INTEGRATION_APPROVED=false`, `owner_visual_acceptance=PENDING`, `windows_studio_ci=WINDOWS_STUDIO_NOT_RUN`).

## CP-05.1 Commands (strict two-mode export & minimal runtime package)

```bash
character-pixel factory export-unified <id> --projects-root projects -o outputs/<id>_unified --mode preview
character-pixel factory export-unified <id> --projects-root projects -o outputs/<id>_unified_prod --mode production
character-pixel factory export-runtime <id> --projects-root projects -o outputs/<id>_runtime --mode production
```

## CP-05.2 Commands (RGBA VFX/phase normalization & runtime-only playback verify)

### macOS

```bash
.venv/bin/python -m character_pixel factory vfx normalize <id> --projects-root projects --effect-id <effect_id> --grid 2x3 --json
.venv/bin/python -m character_pixel factory phase normalize <id> --projects-root projects --phase-id phase_2 --sheet-kind all --json
.venv/bin/python -m character_pixel factory export-runtime <id> --projects-root projects -o outputs/<id>_runtime --mode production --json
.venv/bin/python -m character_pixel factory verify-runtime outputs/<id>_runtime --max-opaque-key-ratio 0.02 --json
```

### Windows PowerShell

```powershell
.\.venv\Scripts\python.exe -m character_pixel factory vfx normalize <id> --projects-root projects --effect-id <effect_id> --grid 2x3 --json
.\.venv\Scripts\python.exe -m character_pixel factory phase normalize <id> --projects-root projects --phase-id phase_2 --sheet-kind all --json
.\.venv\Scripts\python.exe -m character_pixel factory export-runtime <id> --projects-root projects -o outputs/<id>_runtime --mode production --json
.\.venv\Scripts\python.exe -m character_pixel factory verify-runtime outputs/<id>_runtime --max-opaque-key-ratio 0.02 --json
```

See `docs/RUNTIME_PLAYBACK_GATE.md` and `docs/BLOCKER_CODE_REGISTRY.md` for all strict production (`422`) and safe-export (`403`/`409`) codes. Safe overwrites require `.character_pixel_managed_export.json` matching `character_id` plus `--allow-overwrite`.

## CP-05.2.1 Commands (dedicated skill body normalize, full-timeline verify & runtime previews)

### macOS

```bash
.venv/bin/python -m character_pixel factory skill normalize <id> --projects-root projects --skill-id <sid> --source <rel> --grid 2x3 --json
.venv/bin/python -m character_pixel factory verify-runtime outputs/<id>_runtime.zip --max-opaque-key-ratio 0.02 --json
.venv/bin/python -m character_pixel factory render-runtime-previews outputs/<id>_runtime.zip -o outputs/<id>_previews --json
```

### Windows PowerShell

```powershell
.\.venv\Scripts\python.exe -m character_pixel factory skill normalize <id> --projects-root projects --skill-id <sid> --source <rel> --grid 2x3 --json
.\.venv\Scripts\python.exe -m character_pixel factory verify-runtime outputs/<id>_runtime.zip --max-opaque-key-ratio 0.02 --json
.\.venv\Scripts\python.exe -m character_pixel factory render-runtime-previews outputs/<id>_runtime.zip -o outputs/<id>_previews --json
```
