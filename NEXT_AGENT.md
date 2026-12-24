# Next Agent Handoff

## Current Status

- Branch: `master`
- Baseline commit (CP-05.2.2 audited): `c1c6734ba71bcf5e675604f2bc81b7fd0a3cb395` (tested code parent `1c70d3aee821d4edb1b61dad4054d48143d60d44`)
- Tested payload commit (CP-05.2.2-HF1 runtime contract integrity, strict schema/version allowlist, single authoritative `runtime_manifest.executable_timings`/`body_transforms`, phase-scoped Boss mirrors, independent serialized JSON+PNG consumer `runtime_consumer.py` with 0 factory imports, atomic staging reopen-verify, HTTP 422 parity, permanent N01..N07 + Red-Team regressions, 5-job Cross-OS CI): `e2cb038e2e6c78fe7b29529214287371a709d7d0`
- Milestone: `CP05_2_2_HF1_RUNTIME_CONTRACT_INTEGRITY`
- Contract versions: `schema_version="1.0.0"`, `playback_contract_version="1.1.0"`, `timebase_unit="rational_ms"`
- Test status on payload commit `e2cb038e2e6c78fe7b29529214287371a709d7d0`: **263 passed, 0 failed, 0 skipped** (local macOS Python 3.13 + all 4 CI jobs: Win 3.11, Win 3.12, macOS 3.11, macOS 3.12)
- Cross-OS CI Run: **5/5 PASS** (`https://github.com/quocan050302/Character-Pixel/actions/runs/51589738493`, attempt 3, `CROSS_OS_PASS jobs=4 warnings=0`, comparator artifact `17770918688`)
- Red-Team Adversarial Verification: **18/18** (`POS`, `N01..N07`, `A01..A04c`) — **0 false passes, 0 false negatives** across Factory Verifier + Independent Consumer (dir + ZIP + CLI + HTTP 422).
- Real Private Windows Archives Status: The 4 private Windows CP-05.2.2 authoring projects (`shrine_guard`, `gate_warden`, `obsidian_regent`, `lantern_archer`) were gitignored on Windows and are **not present** in this public repo or on the macOS host where HF1 ran. Consequently `ACTUAL_RUNTIME_PASS=0/4`, `INDEPENDENT_CONSUMER_PASS=0/4`, `ACTUAL_PORTABLE_ROUNDTRIP_PASS=0/4`, `PRIVATE_PROJECT_REMOTE_SYNC_VALIDATED=false`, `FACTORY_TECHNICAL_CLOSED=false`, `FINAL_STATUS=PARTIAL_READY_WITH_BLOCKERS`. No fake/empty ZIPs were created; 46/46 tracked repo PNGs remain untouched (`git diff --stat assets/` empty, 0 AI calls).
- Gates: `PRODUCTION_GAME_INTEGRATION_APPROVED=false`, `GAME_INTEGRATION_READY=false`, `GAME_INTEGRATION_APPROVED=false`, `OWNER_VISUAL_ACCEPTANCE=false` (`PENDING`), `OWNER_ACCEPTED=false`, `LIVE_UNATTENDED_CROSS_OS_AI_VALIDATED=false`, `WINDOWS_STUDIO_NOT_RUN`.
- Recommended next action on the Windows machine holding the 4 private projects:
  ```powershell
  git pull origin master
  .\.venv\Scripts\python.exe scripts/hf1_reexport_and_verify.py --projects-root projects --out-dir outputs/CHARACTER-PIXEL-05.2.2-HF1 --baseline-dir outputs/CHARACTER-PIXEL-05.2.2/runtime
  ```
- Independent consumer CLI (JSON+PNG only, 0 factory imports):
  ```bash
  .venv/bin/python -m character_pixel.integrations.apl.runtime_consumer outputs/<id>_runtime.zip --json
  ```
- Proposed next task after owner re-exports the 4 private archives and completes visual review (NOT started in HF1): `APL-CHARACTER-01 — CHARACTER-PIXEL RUNTIME ADAPTER & GAME INTEGRATION` (see `docs/APL_IMPORT_CONTRACT.md` & `docs/CONTRACT_VERSION_POLICY.md`).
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
