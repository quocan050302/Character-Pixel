# Next Agent Handoff

## Current Status

- Branch: `master`
- Tested payload commit (CP-05 merge: skill/VFX/boss-phase/unified-export/worker core + unified UI/contracts/docs/CI): `610965e`
- Milestone: `CP05_UNIFIED_SKILL_VFX_BOSS_FACTORY`
- Test status on payload commit: **146 passed, 2 skipped** (Windows symlink privilege), **0 failed**
- Sample & E2E verification: **4 characters / 252 core frames / 36 GIFs / 4 contact sheets / real effect-only VFX sheets / boss phase transitions / unified exports / portable v2 bundles** verified through the merged factory engine (`shrine_guard` standard 160x160, `gate_warden` elite 192x192, `obsidian_regent` boss 256x256, `lantern_archer` ranged_archer 160x160)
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

See `docs/CP05_WORKER_EXECUTION_CONTRACT.md`, `docs/CP05_SKILL_CONTRACT.md`, `docs/CP05_VFX_COMPONENT_CONTRACT.md`, `docs/CP05_BOSS_PHASE_CONTRACT.md`, and `docs/CP05_UNIFIED_EXPORT_CONTRACT.md` for full CP-05 contracts. Gates remain closed (`GAME_INTEGRATION_APPROVED=false`, `PRODUCTION_GAME_INTEGRATION_APPROVED=false`, `owner_visual_acceptance=PENDING`, `windows_studio_ci=WINDOWS_STUDIO_NOT_RUN`).
