# APL Import Contract (Public-Safe Adapter Reference)

This document defines the **public-safe, offline adapter contract** between **Character-Pixel** and downstream Anime-Pixel-Legend (APL) compatible consumers, derived from the read-only schema snapshot **`QA-a8-polish @ 3a35d4b`**.

> **Privacy & IP notice:** This public repository contains **zero** private APL source code, **zero** private game screenshots, and **zero** proprietary sprite PNGs. Downstream game repositories are never written to by Character-Pixel (`game_integration_ready: false`).

---

## 1. Contract Baseline Reference

- **Reference snapshot:** `QA-a8-polish @ 3a35d4b` (read-only contract snapshot)
- **Target profile:** `apl_legacy_9state` (`configs/profiles/apl_legacy_9state.json`)
- **Adapter CLI:** `character-pixel apl {inspect,plan,verify,apply,rollback}` (see [`APL_BRIDGE.md`](APL_BRIDGE.md))
- **Sandbox safety:** `apl apply` and `apl rollback` operate **only** on explicitly marked sandbox directories containing `.character_pixel_sandbox.json` with `--confirm-sandbox`.

---

## 2. Canonical 9-State Legacy Layout

For `apl_legacy_9state` compatibility, core character animations map strictly to the 9-row canonical order:

| Row | State | Frames | FPS | Loop | Hold | Grid |
| --- | --- | --- | --- | --- | --- | --- |
| 0 | `idle` | 6 | 8 | `true` | `false` | `2x3` |
| 1 | `run` | 6 | 10 | `true` | `false` | `2x3` |
| 2 | `attack` | 6 | 12 | `false` | `false` | `2x3` |
| 3 | `cast` | 8 | 12 | `false` | `false` | `2x4` |
| 4 | `ultimate` | 10 | 12 | `false` | `false` | `2x5` |
| 5 | `hit` | 3 | 12 | `false` | `false` | `1x3` |
| 6 | `defeat` | 6 | 10 | `false` | `true` | `2x3` |
| 7 | `victory` | 6 | 8 | `true` | `false` | `2x3` |
| 8 | `awaken` | 12 | 8 | `false` | `false` | `3x4` |

Total core frames: **63 frames** per character, packed into deterministic RGBA atlas pages with nearest-neighbor pixel fidelity and bottom-center pivot convention.

---

## 3. Minimal Runtime Import Mapping

A downstream importer consumes Character-Pixel's **minimal runtime package** (`factory export-runtime --mode production`) or **unified export** (`factory export-unified --mode production`) without needing authoring drafts or raw AI sheets:

| Character-Pixel Field | Downstream Mapping Role |
| --- | --- |
| `character_id` | Stable ASCII `snake_case` entity/sprite key |
| `canonical_rev` | Immutable revision identifier for canonical identity lock |
| Atlas PNG pages + rect coords | Spritesheet textures & `ImageRectOffset` / `ImageRectSize` bindings |
| `skill_set.json` / `skills/` | Skill slot descriptors, trigger timing, animation & VFX refs |
| `component_registry.json` / `effects/` | Separable VFX & projectile component descriptors |
| `phase_manifest.json` / `phases/` | Multi-phase boss appearance & transition descriptors |
| `SHA256SUMS.txt` | Integrity verification before downstream ingest |

### Legacy 9-State vs CP-05.2.2 Runtime Contract Delta

| Dimension | Legacy 9-State (`apl_legacy_9state`) | CP-05.2.2 Minimal Runtime Extension |
| --- | --- | --- |
| Animation scope | Fixed 9 rows / 63 core frames (`idle`..`awaken`) | Legacy 9-state preserved unchanged **plus** dedicated skill body clips (`skills/media/<skill_id>/...`), independent VFX/projectile/impact/telegraph atlases (`effects/`), and per-phase boss clips (`phases/<phase_id>/...`) |
| Phase ownership | Single base form | Explicit `phase_id` + `order` + package-local namespace ownership; zero silent fallback from `phase_2+` to `phase_1` or base manifest |
| Body scale & pivot | Uniform cell size per character (e.g., `160x160`, `256x256`) | Non-destructive `body_transform` metadata (`uniform_scale`, `landmark_bbox`, `logical_pivot`, `foot_baseline_y`, `facing`) calibrating different native sheet sizes without mutating PNG pixels |
| Timing model | Single-track frame count + FPS | Authoritative `executable_timing` (exact rational `[k/fps, (k+1)/fps)` intervals, `layer_timings`, composite duration, visual-only event timestamps) separated from non-authoritative `design_intent_timing` |
| VFX anchoring | Single-layer baked effects | Named anchors (`ground`, `body_center`, `hand_weapon`, optional `weapon_tip`/`projectile_origin`) with explicit coordinate space (`native`/`logical`/`normalized`), facing mirror, independent VFX scale, and deterministic `behind`/`body`/`front` z-order |

### Why Roblox Runtime Requires Zero Python

Character-Pixel's Python tooling is **strictly an offline build, normalization, packing, and verification pipeline** executed at authoring/CI time:

- The exported minimal runtime package contains **only static transparent RGBA `.png` atlas pages and deterministic JSON metadata** (`runtime_manifest.json`, rects, page slots, `body_transform`, `executable_timing`, named anchor coordinates, `SHA256SUMS.txt`).
- A Roblox/Luau client consumes those uploaded PNG assets and JSON descriptors natively via `ImageLabel` / `ImageRectOffset` / `ImageRectSize` and rational elapsed-time playback math — **no Python interpreter, no Pillow, no NumPy, and no external server calls are ever needed in Roblox**.

---

## 4. Mapping File Contract

Downstream binding metadata is supplied externally via a JSON mapping file (never hardcoded to private repo paths):

```json
{
  "character_id": "<snake_case_id>",
  "content_id": "<downstream_content_id>",
  "ast_art_id": "<downstream_asset_id>",
  "sprite_key": "<sprite_key>",
  "entity_id": "<entity_id>",
  "filename_stem": "<filename_stem>",
  "owner_approved": false,
  "production_ready": false
}
```

---

## 5. Fail-Closed Guarantees

1. **No private leaks:** Importer contracts and tests use synthetic fixtures (`tests/fixtures/apl_contract_synthetic/`) exclusively.
2. **Production strictness:** A package exported with `--mode production` must pass all schema, asset existence, dependency, and checksum checks with zero blockers (`production_ok: true`).
3. **Human approval decoupled:** Technical pass never sets `owner_approved: true` or `game_integration_ready: true` automatically.
4. **No external writes:** Character-Pixel outputs stay inside its own `outputs/` directory or explicitly specified temp/sandbox path.
5. **Reversible sandbox apply:** Every `apl apply` writes a pre-apply receipt so `apl rollback` restores exact prior SHA-256 hashes.

See also: [`CONTRACT_VERSION_POLICY.md`](CONTRACT_VERSION_POLICY.md), [`APL_BRIDGE.md`](APL_BRIDGE.md), [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md), [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md), [`PROFILE_MATRIX.md`](PROFILE_MATRIX.md), and [`QUALITY_GATES.md`](QUALITY_GATES.md).

---

## 6. Exact HF1 Consumer Integration Spec (In-Game Integration NOT Yet Executed)

> **Status note:** This section specifies the exact serialized contract derived from the read-only APL QA contract snapshot **`QA-a8-polish @ 3a35d4b`**. **In-game Roblox Studio / live APL integration has NOT yet been executed** (`game_integration_ready: false`).

### 6.1 0-Based JSON to Luau 1-Based Boundary Mapping

| Concept | Character-Pixel JSON (0-based) | Luau / Roblox Table (1-based) |
| --- | --- | --- |
| Frame index `k` (`0 <= k < frame_count`) | `k` | `k + 1` |
| Atlas page index | `page` (`0, 1, 2, ...`) | `page + 1` (or keyed map `pages[page]`) |
| Frame active interval | `[k * 1000 / fps_q, (k + 1) * 1000 / fps_q)` ms | `idx0 = math.floor((t_ms * fps_num) / (1000 * fps_den))` -> `tableIndex = idx0 + 1` |
| `ImageRectOffset` | `[x, y]` (px, top-left origin) | `Vector2.new(rect[1], rect[2])` |
| `ImageRectSize` | `[w, h]` (px) | `Vector2.new(rect[3], rect[4])` |
| Event `frame` | `0..body_frame_count - 1` | `ev.frame + 1` |

### 6.2 Rational Timebase, Coordinates, Pivot, Facing & Atlas Slots

- **Rational timebase:** Parse `*_rational` strings (`"num/den"`) into integer pairs `(num, den)` with `den > 0`. Reject `"nan"`, `"inf"`, `den == 0`, and any numeric-vs-rational mismatch beyond tolerance. Compute elapsed playback in exact milliseconds (or scaled integer ticks using `lcm` of denominators) without epsilon-nudged float `floor`.
- **Coordinates & pivot (`1.2.0`):** Root `[0, 0]` is the character's planted foot baseline (`logical_pivot` in `body_transforms["skill:<variant_key>"]`). Top-left of the scaled logical body sprite is `[-logical_pivot[1], -logical_pivot[2]]` (Luau 1-based indexing) with size `logical_size = [lw, lh]`. Apply `uniform_scale` **once** (never re-scale VFX by body scale). Validate `logical_pivot == [round(median_center_x * uniform_scale), round(median_foot_y * uniform_scale)]` using the explicit native-space `median_center_x` / `median_foot_y` landmarks — do **not** infer `logical_pivot` from `landmark_bbox` edge medians.
- **Facing:** Native facing is declared per `body_transform.facing` (`right`, `left`, `front`, `back`). When mirroring horizontally (`left <-> right`), mirror both the sprite rect and local horizontal offsets (`eff_lpx = lw - lpx`, `eff_loc_dx = -loc_dx`).
- **Multipage atlas slots:** Look up each frame's `page` in `runtime_manifest.page_slots` (sorted deterministically by `(slot, path)`) to map each PNG atlas page to its uploaded Roblox `rbxassetid://...`. Never assume all frames fit on page `0`.
- **Phase variant lookup (`skill_id@phase_id`):** Resolve phase-scoped boss/character skills via `executable_timings[skill_id .. "@" .. phase_id]` and `body_transforms["skill:" .. skill_id .. "@" .. phase_id]`. Non-phase skills use `skill_id` / `"skill:" .. skill_id`. **Never** fall back from `phase_2+` to `phase_1` or `character/manifest.json`.
- **Visual-only events (server authority preserved):** Every event in `executable_timings[key].events` carries `category: "visual_only"` and `authoritative_damage: false`. Client playback triggers VFX/SFX/hitstop cues only; authoritative damage, hit validation, cooldowns, and phase transitions remain strictly server-side.

### 6.3 Sample Serialized Variant Entry (JSON)

```json
{
  "schema_version": "1.0.0",
  "playback_contract_version": "1.2.0",
  "timebase_unit": "rational_ms",
  "package_kind": "minimal_runtime",
  "executable_timings": {
    "slash@phase_2": {
      "schema_version": "1.2.0",
      "authoritative": true,
      "timebase_unit": "rational_ms",
      "body_clip_ref": "phases/phase_2/combat_clips/attack/atlas.json",
      "body_frame_count": 6,
      "body_fps": 12.0,
      "body_fps_rational": "12/1",
      "body_duration_ms": 500.0,
      "body_duration_ms_rational": "500/1",
      "body_loop": false,
      "body_hold_last_frame": false,
      "composite_duration_ms": 500.0,
      "composite_duration_ms_rational": "500/1",
      "layer_timings": [],
      "events": [
        {
          "name": "slash_vfx",
          "frame": 2,
          "time_ms": 166.666667,
          "time_ms_rational": "500/3",
          "category": "visual_only",
          "authoritative_damage": false
        }
      ]
    }
  }
}
```

### 6.4 Luau Import Pseudocode (Reference Only)

```lua
-- Reference pseudocode: consumes serialized JSON only; zero Python required in Roblox.
local function parseRational(s)
    local numStr, denStr = string.match(s, "^([+-]?%d+)/([+-]?%d+)$")
    assert(numStr and denStr, "Malformed rational: " .. tostring(s))
    local num, den = tonumber(numStr), tonumber(denStr)
    assert(den > 0, "Invalid denominator in rational: " .. tostring(s))
    return num, den
end

local function sampleFrameIndex1Based(tMs, frameCount, fpsRational, isLoop, holdLast)
    local fn, fd = parseRational(fpsRational)
    local idx0 = math.floor((tMs * fn) / (1000 * fd))
    if idx0 < 0 then return nil end
    if isLoop then
        return (idx0 % frameCount) + 1
    elseif idx0 < frameCount then
        return idx0 + 1
    elseif holdLast then
        return frameCount
    end
    return nil
end

local function lookupVariant(manifest, skillId, phaseId)
    local key = phaseId and (skillId .. "@" .. phaseId) or skillId
    local timing = manifest.executable_timings[key]
    local transform = manifest.body_transforms["skill:" .. key]
    assert(timing and transform, "Missing strict contract for variant: " .. key)
    return timing, transform
end
```

### 6.5 4-Step APL Agent Handoff Checklist

1. **Verify package & checksums:** Run `python -m character_pixel.integrations.apl.runtime_consumer <runtime_zip_or_dir> --json` and confirm exit `0`, `ok: true`, `blocker_codes: []`, and `SHA256SUMS.txt` parity before uploading any PNGs.
2. **Upload PNG atlas pages & bind slots:** Upload each unique RGBA PNG listed in `runtime_manifest.page_slots` to Roblox and record its `slot -> rbxassetid://...` table without resizing or re-compressing pixel geometry.
3. **Wire strict read-only contract loader:** Parse `schema_version == "1.0.0"`, `playback_contract_version == "1.2.0"`, and `timebase_unit == "rational_ms"`; validate `logical_pivot == [round(median_center_x * uniform_scale), round(median_foot_y * uniform_scale)]`; fail closed on missing `executable_timings[variant_key]`, missing `body_transforms["skill:" .. variant_key]`, or any non-base phase fallback. Keep all combat damage server-authoritative.
4. **Capture Studio verification evidence:** Test `0.5x`, `1x`, `2x`, `4x`, large `dt` jumps, replay reset, multipage swaps, phase transitions, and defeat hold in Roblox Studio with real screenshots before flipping any downstream approval flag.
