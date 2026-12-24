# Next Agent Handoff

## Current Status

- Branch: `master`
- Tested payload commit (merged R1+R2, R3, R6+R7 prior to closeout docs update): `e8c3d4d`
- Sample asset: **Gate Warden** (`elite`) — **9 states / 63 real frames / 3 atlas pages**
  (`gate_warden.png`, `gate_warden_1.png`, `gate_warden_2.png`); Ultimate 0..7 flagged
  `vfx_separation_required=true` / `qc_status=WARN`
- `PRODUCTION_GAME_INTEGRATION_APPROVED=false` (all owner/production/APL write gates remain `false`)
- Owner visual acceptance: **pending** for the 42 new frames (`run`, `cast`, `ultimate`, `victory`,
  `awaken`) and separate VFX authoring for Ultimate 0..7
- CI Roblox Studio status: `WINDOWS_STUDIO_NOT_RUN`
- New capabilities: versioned profiles (`docs/PROFILE_MATRIX.md`), safe downstream bridge
  (`docs/APL_BRIDGE.md`, `character-pixel apl {inspect,plan,verify,apply,rollback}`),
  `requirements.lock` unified CI + cross-OS RGBA comparator (`scripts/compare_cross_os.py`).

## Exact Re-Verification Commands

### macOS

```bash
./scripts/smoke.sh
.venv/bin/pytest
.venv/bin/python -m character_pixel demo --output-dir outputs/demo
.venv/bin/python -m character_pixel validate outputs/demo/manifest.json
.venv/bin/python -m character_pixel export outputs/demo/manifest.json --target roblox --output-dir outputs/demo/roblox
```

### Windows PowerShell

```powershell
.\scripts\smoke.ps1
.\.venv\Scripts\pytest.exe
.\.venv\Scripts\python.exe -m character_pixel demo --output-dir outputs/demo
.\.venv\Scripts\python.exe -m character_pixel validate outputs/demo/manifest.json
.\.venv\Scripts\python.exe -m character_pixel export outputs/demo/manifest.json --target roblox --output-dir outputs/demo/roblox
```

## Recommended Next Actions

1. On Windows, run `docs/WINDOWS_HANDOFF.md` end-to-end and verify `outputs/demo/` contains
   `manifest.json`, `gate_warden.png`, `gate_warden_1.png`, and `gate_warden_2.png`.
2. Inspect all 9 states in the local preview UI (`http://127.0.0.1:8765`) for owner visual
   acceptance of the 42 new frames.
3. Optionally perform manual Roblox Studio verification using `outputs/demo/roblox/` and
   `docs/ROBLOX_INTEGRATION.md`.
4. Only flip `PRODUCTION_GAME_INTEGRATION_APPROVED` after owner sign-off and Studio verification.
