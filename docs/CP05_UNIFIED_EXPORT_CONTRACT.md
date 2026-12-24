# CP-05 Unified Export Contract

Unified export (`src/character_pixel/factory/unified_export.py`, `schemas/unified_export.schema.json`) packages a character's core identity, animations, skills, VFX components, and boss phases into a single deterministic directory while preserving legacy 9-state exports unchanged.

## 1. Function & Overwrite Safety

`export_unified_package(projects_root, character_id, output_dir, *, build_rev=None, allow_overwrite=False, mode="preview")`
`export_minimal_runtime_package(projects_root, character_id, output_dir, *, mode="production", allow_overwrite=False, build_rev=None)`
- Fails closed (HTTP 409 in UI / error in CLI) when `output_dir` already exists and `allow_overwrite=False`.
- Strict `mode="production"` fails closed (HTTP **422** with `production_ok: false` + `blocker_codes` in UI, non-zero exit in CLI) on incomplete or unvalidated packages. See [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md).
- Writes byte-deterministic JSON using relative POSIX paths only (zero absolute paths, zero timestamps).
- Safe atomic write policy prevents deleting or truncating an existing valid export on failed validation.

## 2. Package Contents

- Core character identity & animation metadata
- `skill_set.json` + referenced `skills/<skill_id>/<rev>/`
- `component_registry.json` + referenced `effects/<effect_id>/<rev>/`
- `phase_manifest.json` + referenced `phases/<phase_id>/<rev>/`
- Decoded RGBA pixel hashes and validated asset dependency graph

## 3. Decoupled Release Gates

Unified export ALWAYS preserves decoupled gates:
- `game_integration_ready`: `false` (downstream game repos are never modified by this tool)
- `production_ready`: `false` (fail-closed until explicit human/owner sign-off)
- Legacy 9-state `generic` and `roblox` exports remain 100% intact.

## 4. Portable v2 Bundles

`factory/portable.py` extends portable `.zip` bundles to include `skills/`, `effects/`, `phases/`, `skill_set.json`, `phase_manifest.json`, and `component_registry.json`, while remaining 100% backward-compatible with CP-04 bundles.
