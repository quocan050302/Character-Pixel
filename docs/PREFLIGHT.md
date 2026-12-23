# Preflight Report — Character-Pixel

## 1. Repository State

- **Target Repository**: `Character-Pixel` (public, default branch `master`, initial un-committed workspace).
- **Read-Only Reference Repository**: `Anime-Pixel-Legend` (not modified).
  - `HEAD` (`master`): `f26a43e1879b5b817b090623c589c70b47c5189f`
  - `origin/QA`: `8602f14acba61121b08572429cf8337bc3515d0b`
  - `QA-a8-polish`: `3a35d4b5b5a86fed590d9f61f078ca4d09d985b6`
  - `assets/ui/reference/SHA256SUMS.txt`: **5/5 OK** (`01_battle_hud.png` through `05_awakening.png`). These files are **excluded** from this public repo.

## 2. Upstream Skill Reference

- **Name**: `agent-sprite-forge-codex-skill`
- **Commit SHA**: `fe324af8600bb13c1855394de2e5aec2c50179c9`
- **License**: MIT (`jay6697117`)
- **Requirements**: `numpy>=1.26`, `Pillow>=10.0`
- Attributed in `THIRD_PARTY_NOTICES.md`; upstream private/unneeded files are not vendored.

## 3. POC-03 Baseline Verification

- **Archive Integrity**: `APL-SPRITE-FORGE-POC-03-REVIEW.zip` (`48` entries) verified **`47/47 OK, 0 FAIL`** against `APL-SPRITE-FORGE-POC-03-REVIEW/SHA256SUMS.txt`.
- **Authored Frames**: `21/21` frames present across 4 states (`idle: 6`, `attack: 6`, `hit: 3`, `defeat: 6`), plus `1024×1024` atlas PNG and animation JSON.
- **Defeat Scale Fix**: POC-02 `defeat` was scaled to `0.4040` due to vertical bounding box height (`349px` vs `308px`). POC-03 locked `defeat` to canonical scale **`0.4578`** (matching `idle-01`), with `0` semi-transparent pixels, `edge_touch = False`, and foot baseline locked to `y = 184`.
- **Known Runtime Bug (`attack2x` hit cue miss)**: In Roblox Studio live validation at `2x` speed (`24 fps`), exact-frame equality (`f == 3`) missed triggering the client hit-banner on 1 run (`hitSyncTriggered = false`). Production playback must use threshold crossing (`f >= hitFrameIndex and not triggered`).
- **Contract Gap**: The APL production `pack.py` / `BattleReel.luau` contract requires **9 states (63 frames)**. Only 4 states (21 frames) exist in POC-03; the remaining 5 states (`run`, `cast`, `ultimate`, `victory`, `awaken` = 42 frames) are marked `RECONSTRUCT` in `manifests/source_inventory.json`.

## 4. Authorized Assets Copied

- `31` files copied and hashed in `manifests/source_inventory.json`:
  - `1` reference (`assets/references/gate_warden.png`)
  - `3` canonical sprites (`gate_warden.png`, `shrine_guard.png`, `obsidian_regent.png`)
  - `4` raw sheets (`idle`, `attack`, `hit`, `defeat`)
  - `1` golden atlas PNG + `1` golden animation JSON + `21` golden frames under `assets/fixtures/gate_warden_poc03_golden/`
