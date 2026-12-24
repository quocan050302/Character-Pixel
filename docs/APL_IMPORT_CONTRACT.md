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

See also: [`APL_BRIDGE.md`](APL_BRIDGE.md), [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md), [`PROFILE_MATRIX.md`](PROFILE_MATRIX.md), and [`QUALITY_GATES.md`](QUALITY_GATES.md).
