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

See also: [`APL_BRIDGE.md`](APL_BRIDGE.md), [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md), [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md), [`PROFILE_MATRIX.md`](PROFILE_MATRIX.md), and [`QUALITY_GATES.md`](QUALITY_GATES.md).
