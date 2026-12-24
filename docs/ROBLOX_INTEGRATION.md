# Roblox Integration Guide

This document defines the complete **offline-to-Roblox** pipeline for **Character-Pixel** sprite atlases: from deterministic offline Python builds through local Studio staging, cloud Asset ID mapping, and pure Luau runtime execution with zero Python or AI dependency.

---

## 1. End-to-End Workflow

```text
Offline Python Pipeline (Character-Pixel)
  └─ build / validate
       └─ manifest.json + atlas PNG pages (<= 1024x1024)
            │
            ▼
Roblox Exporter (`character-pixel export --target roblox`)
  ├─ <id>.png, <id>_1.png, ...   (0-based page indices, <= 1024x1024)
  ├─ <id>.json                   (pack.py compatible rect/state schema)
  ├─ catalog_mapping.json        (FPS, loop, hold, pivot, events, asset IDs)
  ├─ RectsPreview.luau           (standalone Luau table for isolated preview)
  └─ SHA256SUMS.txt              (deterministic SHA-256 verification)
            │
            ├──► Local Studio Preview (`stage_studio_assets.py` -> `rbxasset://`)
            │
            └──► Cloud Upload (Roblox Creator Hub / Asset Manager -> `rbxassetid://`)
                       │
                       ▼
Pure Luau Runtime (`AtlasAdapter.luau` + `EventTimeline.luau`)
  └─ Zero Python, zero AI, zero external network calls
```

---

## 2. Export Contract (9-State Production Standard)

The Roblox exporter enforces the canonical 9-state contract from [`docs/PROJECT_CONTRACT.md`](PROJECT_CONTRACT.md):

| State | FPS | Loop | Hold Last | Event Cue |
| --- | ---: | :---: | :---: | --- |
| `idle` | 8 | `true` | `false` | — |
| `run` | 10 | `true` | `false` | — |
| `attack` | 12 | `false` | `false` | `hit` @ frame `3` |
| `cast` | 12 | `false` | `false` | `charge` @ frame `2` |
| `ultimate` | 12 | `false` | `false` | `hit` @ frame `3` |
| `hit` | 12 | `false` | `false` | — |
| `defeat` | 10 | `false` | `true` | — |
| `victory` | 8 | `true` | `false` | — |
| `awaken` | 8 | `false` | `false` | `charge` @ frame `2` |

### Strict Guarantees
- **Actor ID == filename stem:** ASCII `snake_case` ID matching `<id>.json`, `<id>.png`, `<id>_1.png`, `<id>_2.png`.
- **0-based page indices:** Mapped cleanly to page keys `"0"`, `"1"`, `"2"`, etc.
- **Dimension cap:** Every atlas page PNG is validated `<= 1024x1024` (with `>=1px` gutter check). Every frame rectangle `[x, y, w, h, page_index]` is validated inside its page bounds.
- **Overwrite protection:** `export` fails closed on non-empty target directories unless `--allow-overwrite` is explicitly passed.
- **Downstream bridge:** Use the fail-closed `character-pixel apl {inspect,plan,verify,apply,rollback}` commands documented in [`docs/APL_BRIDGE.md`](APL_BRIDGE.md) and versioned target profiles in [`docs/PROFILE_MATRIX.md`](PROFILE_MATRIX.md). Never place `catalog_mapping.json` or `manifest.json` inside `assets/original/sprites/`, and never replace a game's `Rects.luau` with `RectsPreview.luau`.
- **Fail-closed on missing states:** Exporting fewer than 9 states fails with an error by default. When explicitly invoked with `--allow-aliases` (e.g., for previewing a 4-state POC bundle), every aliased state is tagged:
  ```json
  {
    "is_alias": true,
    "alias_of": "idle",
    "production_ready": false
  }
  ```
  Aliased states are **never** presented as authored production art.
- **Zero absolute paths:** Exported JSON and `SHA256SUMS.txt` contain only relative filenames and lowercase SHA-256 digests.

---

## 3. Why `catalog_mapping.json` Exists

Downstream packers such as `pack.py` typically compile only frame rects and page keys into runtime Luau rect tables. Character-Pixel emits **`catalog_mapping.json`** alongside `<id>.json` so FPS, `loop`, `hold`, normalized foot pivot `[pivot_x / cell_w, pivot_y / cell_h]`, event cues, alias flags, and cloud `asset_id` placeholders are preserved cleanly as structured metadata.

---

## 4. Local Roblox Studio Staging (macOS & Windows)

Use [`integrations/roblox/stage_studio_assets.py`](../integrations/roblox/stage_studio_assets.py) to stage exported PNG pages into Roblox Studio's local `content` directory with automatic SHA-256 verification.

### macOS
```bash
python3 integrations/roblox/stage_studio_assets.py \
  --bundle-dir outputs/roblox/gate_warden \
  --subdir character_pixel/gate_warden
```

If Studio is installed in a non-default location:
```bash
export ROBLOX_STUDIO_CONTENT_DIR="/Applications/RobloxStudio.app/Contents/Resources/content"
python3 integrations/roblox/stage_studio_assets.py --bundle-dir outputs/roblox/gate_warden
```

### Windows (PowerShell)
```powershell
.\.venv\Scripts\python.exe integrations\roblox\stage_studio_assets.py `
  --bundle-dir outputs\roblox\gate_warden `
  --subdir character_pixel/gate_warden
```

Or specify the Studio version's `content` folder explicitly via `--studio-content-dir` or `$env:ROBLOX_STUDIO_CONTENT_DIR`.

> **Manual Verification Status:** Automated CI and macOS environments cannot launch Windows Roblox Studio. Windows Studio visual verification requires a manual check on a Windows machine and is recorded as **`WINDOWS_STUDIO_NOT_RUN`** in CI.

Use `--dry-run` to preview destination paths and generated `rbxasset://` URIs without copying files.

---

## 5. Cloud Upload & Asset ID Mapping

1. Upload each exported PNG page (`<id>.png`, `<id>_1.png`, ...) via Roblox Studio Asset Manager or Creator Hub.
2. Record the returned `rbxassetid://<numeric_id>` values in your project's asset registry (or populate the `asset_id` field for each page in `catalog_mapping.json`).
3. Pass the `{ ["0"] = "rbxassetid://...", ["1"] = "rbxassetid://..." }` map into `AtlasAdapter.new(imageObject, pageAssets)`.
4. Call `adapter:preload()` during screen/round initialization to prefetch all atlas pages via `ContentProvider:PreloadAsync`.

---

## 6. Pure Luau Runtime & POC-03 Bug Fix

### `AtlasAdapter.luau`
- Locks `Enum.ResamplerMode.Pixelated` on every construction and `applyFrame` call.
- Switches `Image` automatically when `rect.pageKey` changes across multi-page atlases.
- Logs a structured warning once per missing page key and falls back gracefully without crashing.

### `EventTimeline.luau` — Threshold Event Crossing
POC-03 identified a playback bug where checking exact frame equality (`f == 3`) missed the `attack` hit cue when playing at `2x` speed (stepping directly from frame `2` to frame `4`).

`EventTimeline.luau` replaces exact equality with **threshold crossing**:
```luau
if prevFrame < ev.frame and clampedCurr >= ev.frame then
    -- fire exactly once per (sequenceId, loopIteration, eventIdx)
end
```
Verified behaviors:
- **Exact-once firing** per clip instance/sequence (and per loop iteration for looping clips).
- **Frame skipping & large `dt` overshoot** past the entire clip still fire every crossed event in ascending frame order.
- **Pause / resume** preserves elapsed progress without re-firing events.
- **Duplicate / stale `sequenceId` rejection** guards against out-of-order replays.
- **`defeat` final-frame clamp** (`hold = true`) pins playback on the last frame until the next `play`.

### `PreviewHarness.client.luau` & `MockCombatServer.server.luau`
- `PreviewHarness.client.luau` renders `1x` and `2x` sprites using the same normalized pivot anchor (`[96/192, 184/192]`) on a shared ground baseline so foot alignment is immediately visible.
- All preview combat callbacks and server messages are explicitly prefixed with `[MOCK]`.
- `MockCombatServer.server.luau` computes damage strictly on the server and rejects stale or rate-limited sequence IDs, never trusting client animation events.
