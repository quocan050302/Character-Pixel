# Character-Pixel Roblox Integration Kit

This directory contains **100% original, standalone Luau modules and a cross-platform staging helper** for previewing and running exported Character-Pixel sprite atlases inside Roblox Studio.

Zero game-specific dependencies, zero Python/AI dependencies at runtime, and zero copied private code.

## Contents

| File | Type | Purpose |
| --- | --- | --- |
| `AtlasAdapter.luau` | ModuleScript | Applies `{ x, y, w, h, pageKey }` rects with `Enum.ResamplerMode.Pixelated`, handles page switching, missing-page fallback, and `ContentProvider:PreloadAsync`. |
| `EventTimeline.luau` | ModuleScript | Threshold-crossing animation event dispatcher fixing POC-03's `f == 3` miss bug at `2x` speed; handles large `dt` overshoot, pause/resume, duplicate/stale `sequenceId` rejection, and `defeat` final-frame clamp (`hold = true`). |
| `PreviewHarness.client.luau` | LocalScript | Isolated Studio preview runner comparing `1x` & `2x` scales on a common ground baseline with unified normalized pivot `[96/192, 184/192]`, explicit `[MOCK]` labels, and deterministic self-checks. |
| `MockCombatServer.server.luau` | Script | Standalone `[MOCK]` server-authoritative combat emitter demonstrating that damage is computed strictly on the server, never from client animation frames. |
| `stage_studio_assets.py` | Python CLI | Cross-platform (macOS + Windows) helper that copies exported PNG atlases into a local Roblox Studio `content` directory with SHA-256 verification and prints `rbxasset://` URIs. |

## Quick Start (Isolated Studio Preview)

1. Export a Character-Pixel bundle for Roblox:
   ```bash
   character-pixel export --bundle outputs/demo/gate_warden --target roblox --out outputs/roblox/gate_warden
   ```
   *(If fewer than 9 states exist in a POC/preview bundle, pass `--allow-aliases` — aliased states are explicitly marked `is_alias: true` and `production_ready: false`.)*

2. Stage the exported PNG pages into your local Roblox Studio `content` folder:
   ```bash
   # Auto-detect Studio content dir (or pass --studio-content-dir / set ROBLOX_STUDIO_CONTENT_DIR)
   python integrations/roblox/stage_studio_assets.py \
     --bundle-dir outputs/roblox/gate_warden \
     --subdir character_pixel/gate_warden
   ```

3. In Roblox Studio, create a folder `ReplicatedStorage.CharacterPixelPreview` and insert:
   - `AtlasAdapter.luau` (ModuleScript)
   - `EventTimeline.luau` (ModuleScript)
   - `outputs/roblox/gate_warden/RectsPreview.luau` (ModuleScript)
   Insert `PreviewHarness.client.luau` under `StarterPlayerScripts` and optionally `MockCombatServer.server.luau` under `ServerScriptService`.

4. Update `PAGE_ASSETS` in `PreviewHarness.client.luau` if you use custom paths or cloud `rbxassetid://` IDs, then press **Play**.

See [`docs/ROBLOX_INTEGRATION.md`](../../docs/ROBLOX_INTEGRATION.md) for the complete offline-to-cloud workflow, schema contracts, and Windows manual verification notes (`WINDOWS_STUDIO_NOT_RUN` in CI).
