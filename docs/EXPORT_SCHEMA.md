# Export Schema & Package Contract (CP-05.2 / CP-05.2.1 / CP-05.2.2 / CP-05.2.2-HF1)

This document defines the strict separation between **preview** and **production** export modes, safe atomic managed-overwrite semantics, zero-raw-JPEG runtime packaging, and the distinction between **minimal runtime packages** and **full portable authoring bundles**.

> **Offline-first & public-safe:** All export validation runs locally on CPU with zero network calls, zero external game repo writes, and zero embedded personal paths or timestamps.

---

## 1. Export Modes: `preview` vs `production`

| Property | `--mode preview` | `--mode production` |
| --- | --- | --- |
| Purpose | Fast local review, authoring iteration, CI smoke tests | Strict release-ready verification before downstream handoff |
| Missing/pending skills or phases | Allowed (recorded as warnings/blockers in manifest) | **Fail-closed** — exits non-zero (CLI) / HTTP **422** (UI) |
| Missing/unverified asset files | Allowed as draft snapshot | **Fail-closed** with structured `blocker_codes` |
| Unapproved or placeholder states | Allowed (`production_ready: false`) | **Fail-closed** unless all required checks pass |
| Overwrite existing directory | Refused unless `--allow-overwrite` (HTTP 409 in UI) | Refused unless `--allow-overwrite` (HTTP 409 in UI) |
| `production_ok` field | Present (may be `false`) | `true` only when zero blockers remain; `false` on HTTP 422 / exit != 0 |
| `game_integration_ready` | Always `false` (external game repos are never written) | Always `false` (external game repos are never written) |

### Structured Failure Response (`mode="production"`)

When strict production validation fails, callers receive a structured error payload rather than a misleading success:

- **CLI:** Non-zero exit code with JSON containing `ok: false`, `production_ok: false`, `mode: "production"`, and `blocker_codes: [...]`.
- **UI HTTP API:** HTTP **422 Unprocessable Entity** with JSON body:

```json
{
  "ok": false,
  "production_ok": false,
  "mode": "production",
  "character_id": "<id>",
  "blocker_codes": ["<BLOCKER_CODE>", ...],
  "error": "Production export validation failed."
}
```

Common blocker code categories include (full table in [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md)):
- Missing required character identity or canonical reference assets (`MISSING_BODY_ART`, `PORTFOLIO_INCOMPLETE`)
- Opaque chroma-key background flood leaked into normalized frames or composites (`OPAQUE_KEY_FLOOD`)
- Raw `.jpg`/`.jpeg` animation assets present in a minimal runtime package (`RAW_JPEG_IN_RUNTIME`)
- Incomplete or unvalidated skill definitions / referenced skill assets (`MISSING_SKILL_ART`, `SKILL_BINDING_MISSING`)
- Empty or incomplete full-timeline runtime playback coverage (`SKILL_PLAYBACK_EMPTY`, `SKILL_COVERAGE_INCOMPLETE`, `BODY_FRAME_COVERAGE_INCOMPLETE`, `VFX_FRAME_COVERAGE_INCOMPLETE`, `INVALID_PLAYBACK_TIMING`)
- Missing/invalid contract headers or serialized transform/timing mirrors (`RUNTIME_CONTRACT_MISSING`, `RUNTIME_SCHEMA_UNSUPPORTED`, `PLAYBACK_CONTRACT_UNSUPPORTED`, `BODY_TRANSFORM_MISSING`, `BODY_TRANSFORM_CONFLICT`, `PHASE_VARIANT_CONTRACT_CONFLICT`, `ANCHOR_CONTRACT_CONFLICT`)
- Missing/invalid VFX component metadata, textures, unresolved named anchors, or invalid transform contracts (`MISSING_VFX_ART`, `VFX_ANCHOR_UNRESOLVED`, `INVALID_TRANSFORM_CONTRACT`)
- Authoritative `executable_timing` conflicts or invalid visual event timestamps (`TIMING_CONTRACT_CONFLICT`, `INVALID_EVENT_TIMESTAMP`)
- Missing or incomplete boss phase manifests, transition references, Phase 2 combat clips, or phase ownership violations (`PHASE_CLIPS_INCOMPLETE`, `PHASE_SKILL_CLIP_MISSING`, `PHASE_FALLBACK_TO_PHASE1`, `PHASE_OWNERSHIP_VIOLATION`)
- Dangling authoring/source or unresolved runtime refs in runtime packages (`AUTHORING_REF_IN_RUNTIME`, `RUNTIME_REF_UNRESOLVED`)
- Broken dependency graph entries or mismatched SHA-256 checksums (`CHECKSUM_MISMATCH`)

---

## 2. Safe Atomic Write Policy

To prevent partial outputs, accidental deletion, or corrupted exports:

1. **No silent overwrite:** Exporting to an existing non-empty output directory fails closed (`OVERWRITE_REFUSED` / HTTP `409 Conflict`) unless `allow_overwrite=True` / `--allow-overwrite` is explicitly requested.
2. **Managed export marker:** Even with `--allow-overwrite`, overwriting a non-empty directory is **refused** (`UNMANAGED_OUTPUT_DIR` / HTTP `403 Forbidden`) unless the directory contains a `.character_pixel_managed_export.json` marker matching the target `character_id`.
3. **Protected ancestor & descendant paths:** Output paths targeting filesystem roots, user home, repo root, `projects_root`, project roots, OR any **descendant** of protected project/input source directories are rejected even with `--allow-overwrite` (`UNSAFE_OUTPUT_DIR` / `PROTECTED_DESCENDANT_DIR` / HTTP `403 Forbidden`).
4. **Path confinement:** Output paths and internal archive/manifest entries MUST use relative POSIX paths, reject traversal (`..`), absolute paths, drive letters, and symlinks escaping allowed roots.
5. **Stage-then-commit (atomic swap):** Files are written to a staging location and verified before replacing the final destination, ensuring an interrupted or failed production validation never deletes or truncates a previously valid export.
6. **Zero raw JPEGs & preserved skill/phase bindings in runtime:** Minimal runtime packages materialize **only** normalized transparent RGBA `.png` atlases plus JSON manifests/rects/page slots (`RAW_JPEG_ANIMATION_ASSETS_IN_RUNTIME == 0` in production). Dedicated skill body atlases are preserved under `skills/media/<skill_id>/...` and explicit `phase_body_clips` / `phase_clip_map` entries are retained (zero silent fallback to `phase_1`). See [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md).
7. **Determinism:** Identical inputs produce byte-deterministic manifests and checksum files (`SHA256SUMS.txt`). Timestamps, machine hostnames, and absolute local paths are excluded.

---

## 3. Minimal Runtime Package vs Full Portable Authoring Bundle

| Artifact Type | Command / Route | Intended Consumer | Contents |
| --- | --- | --- | --- |
| **Unified Authoring Export** | `factory export-unified <id> -o <dir> --mode preview\|production` / `POST /api/projects/<id>/export/unified` | Pipelines, QA reviewers, downstream adapters | `schemas/unified_export.schema.json`: `unified_manifest.json`, core identity & animations, `skill_set.json` (`schemas/skill_set.schema.json` with `aliases`) + `skills/`, `component_registry.json` + `effects/`, `phase_manifest.json` + `phases/`, RGBA pixel hashes, dependency graph |
| **Minimal Runtime Package** | `factory export-runtime <id> -o <dir> [--mode preview\|production]` (default: `production`) / `POST /api/projects/<id>/export/runtime` | Game engines & runtime loaders | `schemas/runtime_export.schema.json`: `runtime_manifest.json` (with additive CP-05.2.2/HF1 fields: `playback_contract_version: "1.2.0"`, `timebase_unit: "rational_ms"`, `body_transform(s)` incl. `median_center_x`/`median_foot_y`, `executable_timing(s)`, `design_intent_timing(s)`, `phase_ownership`, `owner_phase_id`, `intentional_scale_factor`, `anchor_definitions`), `RUNTIME_README.md`, **normalized transparent RGBA PNG atlases only** (zero raw JPEGs in production), sanitized JSON manifests/page slots, `asset_graph.json`, `SHA256SUMS.txt` (`package_kind: "minimal_runtime"`; excludes raw source sheets, authoring drafts, review GIFs, and intermediate logs) |
| **Full Portable Bundle (`.zip`)** | `factory bundle export <id> --output <file.zip>` | Cross-machine backup & team handoff (macOS <-> Windows) | Complete authoring project state: canonical ref, raw sheets, configs, jobs, `skills/`, `effects/`, `phases/`, `skill_set.json`, `phase_manifest.json`, `component_registry.json`, `SHA256SUMS.txt` (schema v2, backward-compatible with CP-04 v1.x) |

---

## 4. Decoupled Release Gates

Export commands NEVER conflate technical validity with human sign-off or game integration:

- `technical_export_valid`: Schema, checksums, and asset graph pass offline validation.
- `contract_compatible`: Matches the target profile contract (e.g., `apl_legacy_9state`).
- `owner_approved`: Remains `false` until explicit human visual review approves the character.
- `production_ready`: Fail-closed (`false`) until technical, contract, and owner gates all pass.
- `game_integration_ready`: Always `false` within Character-Pixel (downstream game repositories are read-only / untouched).

See also: [`CONTRACT_VERSION_POLICY.md`](CONTRACT_VERSION_POLICY.md), [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md), [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md), [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md), [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md), [`CP05_UNIFIED_EXPORT_CONTRACT.md`](CP05_UNIFIED_EXPORT_CONTRACT.md), [`PROJECT_PORTABILITY.md`](PROJECT_PORTABILITY.md), [`QUALITY_GATES.md`](QUALITY_GATES.md), and [`APL_IMPORT_CONTRACT.md`](APL_IMPORT_CONTRACT.md).
