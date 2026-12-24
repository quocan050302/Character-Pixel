# Blocker & Error Code Registry (CP-05.2 / CP-05.2.1 / CP-05.2.2 / CP-05.2.2-HF1)

Canonical reference for strict production validation blockers, safe-export protection codes, and exact **CLI exit code** / **UI HTTP status** mappings across Character-Pixel.

> **Fail-closed parity:** The local Factory UI (`src/character_pixel/preview/server.py`) and CLI (`python -m character_pixel factory ...`) share the same blocker codes and fail-closed semantics. Every export response keeps `game_integration_ready: false` and `production_ready: false` until downstream owner review is complete.

---

## 1. HTTP & CLI Status Mapping Summary

| Category | CLI Exit Code | UI HTTP Status | JSON Error Fields |
| --- | --- | --- | --- |
| Strict `production` validation failed (`production_ok: false`) | `1` | **422** Unprocessable Entity | `ok: false`, `production_ok: false`, `mode: "production"`, `blocker_codes: [...]`, `error` |
| Safe-export overwrite refused (`OVERWRITE_REFUSED`) | `1` / `2` | **409** Conflict | `error`, `code: "OVERWRITE_REFUSED"` |
| Safe-export path / managed-dir / security rejection | `1` / `2` | **403** Forbidden | `error`, `code` |
| Malformed request, invalid ID, invalid mode/grid/options | `2` | **400** Bad Request | `error`, optional `code` |
| Missing project, bundle, or resource | `1` / `2` | **404** Not Found | `error` |

---

## 2. Safe Export & Path Security Codes (HTTP 403 / 409)

| Code | HTTP | Meaning | Required Remediation |
| --- | --- | --- | --- |
| `UNMANAGED_OUTPUT_DIR` | **403** | Refused to overwrite a non-empty directory missing a matching `.character_pixel_managed_export.json` marker for `character_id`. | Export to a new empty directory, or confirm the directory is owned by this character's managed export marker before passing `--allow-overwrite`. |
| `PROTECTED_DESCENDANT_DIR` | **403** | Target export directory is inside (descendant of) a protected project/input/source directory (blocked even with `--allow-overwrite`). | Choose an output directory outside the project's canonical/raw/inputs source tree (e.g. `outputs/<id>_runtime/`). |
| `UNSAFE_OUTPUT_DIR` | **403** | Output path targets a filesystem root, home directory, repo root, `projects_root`, project root (or ancestor), non-directory path, or contains NUL bytes. | Use a dedicated subdirectory under `outputs/` or a clean temp directory. |
| `OVERWRITE_REFUSED` | **409** | Managed export directory already exists and is non-empty, and `allow_overwrite` / `--allow-overwrite` was not supplied. | Pass `--allow-overwrite` (CLI) / `allow_overwrite: true` (UI) or choose a new output directory. |
| `SYMLINK_REJECTED` | **403** | Symlink encountered inside project/bundle/export scan or zip archive. | Replace symlink with a regular file inside the confined directory. |
| `RESERVED_NAME` | **403** | Windows reserved device name (e.g. `CON`, `NUL`, `COM1`, `LPT1`) used in path or identifier. | Rename the segment or ID to a non-reserved ASCII `snake_case` name. |
| `INVALID_PATH` | **403** | Path escapes allowed root, contains `..`, drive letters, backslashes, or reserved Windows device names. | Use normalized relative POSIX paths only. |
| `CASE_COLLISION` | **400** | Duplicate paths differing only by ASCII case (breaks Windows/macOS parity). | Rename conflicting entries to unique lowercase names. |

---

## 3. CP-05.2 / CP-05.2.1 / CP-05.2.2 / HF1 Art Normalization, Precision & Runtime Contract Blockers (HTTP 422 / Exit 1)

| Blocker Code | Section | Meaning |
| --- | --- | --- |
| `RUNTIME_CONTRACT_MISSING` | `runtime` / `consumer` | Missing `runtime_manifest.json`, missing/empty `executable_timings`, unreadable package archive, or duplicate/malformed JSON keys. |
| `RUNTIME_SCHEMA_UNSUPPORTED` | `runtime` / `consumer` | `schema_version` not equal to `"1.0.0"` or `package_kind` not equal to `"minimal_runtime"`. |
| `PLAYBACK_CONTRACT_UNSUPPORTED` | `runtime` / `consumer` | `playback_contract_version` not equal to `"1.1.0"` or `timebase_unit` not equal to `"rational_ms"`. |
| `BODY_TRANSFORM_MISSING` | `transform` / `consumer` | `runtime_manifest.body_transforms` is missing/empty or lacks required `skill:<variant_key>` / required fields (`native_size`, `logical_size`, `landmark_bbox`, `uniform_scale`, `logical_pivot`, `foot_baseline_y`, `facing`). |
| `BODY_TRANSFORM_CONFLICT` | `transform` / `consumer` | Invalid `body_transform` value (bool-as-int, non-finite/non-positive scale, `logical_size` mismatch) or conflicting secondary mirror in `skills/skill_set.json` / `phases/phase_manifest.json`. |
| `PHASE_VARIANT_CONTRACT_CONFLICT` | `phase` / `consumer` | Phase-scoped variant (`skill_id@phase_id`) references an unknown phase, mismatched `owner_phase_id`, or cross-phase clip belonging to another phase. |
| `ANCHOR_CONTRACT_CONFLICT` | `anchor` / `consumer` | Conflicting explicit anchor definitions across layer/skill/body scopes, invalid `coordinate_space`/offset, or coordinate-required anchor (`hand_weapon`, `weapon_tip`, `projectile_origin`) missing explicit coordinates. |
| `INVALID_PLAYBACK_TIMING` | `timeline` / `runtime` | Invalid playback timing (`fps <= 0`, `NaN`/`Inf`, negative offset/time, or sample count exceeding `MAX_TIMELINE_SAMPLES = 4096`). |
| `BODY_FRAME_COVERAGE_INCOMPLETE` | `timeline` / `runtime` | One or more required body source frame indices were omitted or unexpected during exact rational timeline sampling (even if total sample count matched by duplicates). |
| `VFX_FRAME_COVERAGE_INCOMPLETE` | `timeline` / `vfx` / `runtime` | One or more distinct VFX layer instances omitted required source frame indices or reported unexpected indices. |
| `PHASE_OWNERSHIP_VIOLATION` | `phase` / `runtime` | Boss phase clip violates explicit `phase_id`, `order`, `owner_phase_id`, or package-local `phases/<phase_id>/...` namespace ownership (rejected even when SHA-256 checksums match). |
| `TIMING_CONTRACT_CONFLICT` | `timeline` / `skill` | Contradicting authoritative `executable_timing` metadata vs actual normalized clips (no silent `max()` patching). |
| `INVALID_EVENT_TIMESTAMP` | `timeline` / `skill` | Visual event marker timestamp is negative, non-finite, or outside the executable clip duration. |
| `VFX_ANCHOR_UNRESOLVED` | `anchor` / `vfx` | Named VFX anchor is unknown, uses an unsupported coordinate space, or lacks required coordinates (no silent canvas-center fallback). |
| `INVALID_TRANSFORM_CONTRACT` | `transform` / `vfx` | Non-finite, zero, or negative `uniform_scale` / VFX scale, malformed pivot, or invalid `body_transform` metadata. |
| `SKILL_PLAYBACK_EMPTY` | `runtime` / `skill` | Runtime verification checked zero composites (`composites_checked == 0`) while expecting skills (`skills_expected > 0`), preventing `12/0` fail-open passes. |
| `SKILL_BINDING_MISSING` | `skill` / `runtime` | Skill lacks both a valid body clip and dedicated `animation_ref`, or declares `uses_vfx` without executable `vfx_layers` (unless marked `body_only_skill: true` / `vfx_applicable: false` / `vfx_not_applicable: true`). |
| `SKILL_COVERAGE_INCOMPLETE` | `runtime` / `skill` | Rendered skills, phase variants, or timeline samples are less than expected counts in the runtime playback coverage ledger. |
| `PHASE_SKILL_CLIP_MISSING` | `phase` / `skill` | Non-base boss phase skill lacks both an explicit `phase_body_clips[phase_id]` / `phase_clip_map[phase_id]` entry and its own normalized phase combat clip. |
| `PHASE_FALLBACK_TO_PHASE1` | `phase` / `skill` | Non-base boss phase skill attempted to silently fall back to `phase_1` or base `character/manifest.json`. |
| `RUNTIME_REF_UNRESOLVED` | `runtime` | Runtime manifest, skill, VFX layer, or phase entry references an asset path that cannot be resolved inside the extracted minimal runtime package. |
| `OPAQUE_KEY_FLOOD` | `vfx` / `phase` / `composite` | Normalized sprite frame or composite still contains excessive opaque chroma-key pixels (e.g. raw `#00FF00` background leaked into runtime). |
| `RAW_JPEG_IN_RUNTIME` | `runtime` | Minimal runtime package contains raw `.jpg`/`.jpeg` animation assets instead of normalized transparent RGBA `.png` atlases (`RAW_JPEG_ANIMATION_ASSETS_IN_RUNTIME == 0` required in production). |
| `CORRUPT_RUNTIME_IMAGE` | `runtime` | Image file inside a runtime package is truncated, corrupted, or unreadable by Pillow (distinct from `RAW_JPEG_IN_RUNTIME`, which counts non-PNG formats). |
| `PHASE_CLIPS_INCOMPLETE` | `phase` | Boss phase lacks required normalized Phase 2 combat clips (`idle`, `attack`, `cast`, `ultimate`, `hit`, `defeat` minimum) or normalized appearance/transition RGBA sheets. |
| `PORTFOLIO_INCOMPLETE` | `character` / `export` | Production export does not satisfy the full required character animation/skill portfolio (e.g., a 4-state synthetic fixture cannot pass a 9-state full portfolio check). |
| `AUTHORING_REF_IN_RUNTIME` | `runtime` | Runtime manifest or graph retains dangling authoring/source paths instead of package-internal normalized PNG atlas paths. |
| `STALE_NORMALIZATION_QA` | `vfx` / `phase` | Normalized RGBA sheets or `normalization_qa.json` are missing or out-of-date relative to the source sheet SHA-256 or `PROCESSING_VERSION = "cp052_norm_v1"`. |
| `VFX_NOT_NORMALIZED` | `vfx` | VFX component sheet has not been normalized to transparent RGBA PNG frames/atlas (`factory vfx normalize`). |
| `VFX_QA_FAILED` | `vfx` | Normalized VFX frame/atlas failed QA (e.g. `opaque_key_ratio > MAX_OPAQUE_KEY_RATIO = 0.02`, roundtrip mismatch). |
| `VFX_CLIPPED` | `vfx` / `composite` | VFX sprite or offset exceeds safe composite bounds or clips foreground pixels. |
| `AMBIGUOUS_GRID_LAYOUT` | `vfx` / `phase` | 2D sheet layout is ambiguous and lacks an explicit `grid` (`ROWSxCOLS`) or `boxes` argument. |
| `KEY_COLOR_CONFLICT` | `vfx` / `phase` | Legitimate foreground pixels conflict with the declared chroma-key color. |
| `EMPTY_FRAME_REJECTED` | `vfx` / `phase` | Extracted frame is all-key or all-blank without explicit `allow_empty_frames=True`. |

---

## 4. Core Production Validation Blockers (HTTP 422 / Exit 1)

| Blocker Code | Section | Meaning |
| --- | --- | --- |
| `MISSING_BODY_ART` | `character` | Build manifest lacks atlas pages, states, or frames, or referenced atlas PNG is missing. |
| `UNREADABLE_BODY_ART` | `character` | Atlas PNG or state metadata could not be decoded cleanly. |
| `MISSING_SKILL_ART` / `MISSING_ART` | `skill` | Required skill animation or linked asset is missing on disk. |
| `MISSING_VFX_ART` / `MISSING_SHEET_FILE` | `vfx` | Registered VFX component lacks normalized transparent RGBA sheet or required frame file. |
| `MISSING_PHASE_ART` / `MISSING_REF_FILE` | `phase` | Boss phase lacks required appearance or transition reference file. |
| `CHECKSUM_MISMATCH` / `SHA256_MISMATCH` | `all` | Recorded SHA-256 digest does not match actual bytes on disk. |
| `STALE_CANONICAL_HASH` / `STALE_CANONICAL_REVISION` | `all` | Skill, VFX, phase, or job references an outdated canonical identity revision. |
| `MISSING_SKILL_REF` / `DANGLING_SKILL_REF` | `phase` / `graph` | Phase references a `skill_id` absent from `skill_set.json`. |
| `MISSING_VFX_REF` / `MISSING_EFFECT_REF` / `DANGLING_VFX_REF` | `skill` / `phase` / `graph` | Skill or phase references an `effect_id` absent from `component_registry.json`. |
| `MISSING_PHASE_REF` / `DANGLING_PHASE_REF` | `skill` / `phase` / `graph` | Reference points to an unknown `phase_id`. |
| `PHASE_CYCLE` / `UNREACHABLE_PHASE` | `phase` | Boss phase graph contains a cycle or disconnected unreachable phase. |
| `SKILL_CYCLE` / `SKILL_DEPENDENCY_CONFLICT` | `skill` | Skill prerequisite graph contains a cycle or conflicting dependency. |
| `INVALID_EVENT_INDEX` / `INVALID_EVENT_MARKER` / `EVENT_CROSSING_MISMATCH` | `character` / `skill` | Animation event marker index/timestamp is invalid or out of range. |
| `STRICT_PRODUCTION_MODE_UNSUPPORTED` | `ui_fallback` | Underlying exporter does not accept `mode="production"`. |
| `FALLBACK_EXPORTER_NOT_PRODUCTION_VERIFIED` | `ui_fallback` | Core factory module could not be imported; UI fallback refuses to claim production pass. |

---

## 5. Related Contracts

- [`CONTRACT_VERSION_POLICY.md`](CONTRACT_VERSION_POLICY.md) — Strict version allowlist, authority rules, secondary mirror consistency, and legacy preview-only policy
- [`TIMELINE_CONTRACT.md`](TIMELINE_CONTRACT.md) — Exact rational `rational_ms` timebase, source-frame coverage, `executable_timing` vs `design_intent_timing`
- [`VFX_ANCHOR_CONTRACT.md`](VFX_ANCHOR_CONTRACT.md) — Non-destructive `body_transform`, landmark calibration, named anchor coordinate spaces, and z-order
- [`RUNTIME_PLAYBACK_GATE.md`](RUNTIME_PLAYBACK_GATE.md) — Full-timeline multi-layer runtime verification, coverage ledger, and zero Phase 1 fallback
- [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md) — Export modes, managed export marker, minimal runtime vs portable v2 bundle
- [`CP05_VFX_COMPONENT_CONTRACT.md`](CP05_VFX_COMPONENT_CONTRACT.md) — Role-aware normalization and `FRAME_NORMALIZATION_QA`
- [`CP05_BOSS_PHASE_CONTRACT.md`](CP05_BOSS_PHASE_CONTRACT.md) — Boss Phase 2 clip requirements and `PHASE_RUNTIME_VERIFIED`
- [`CLI.md`](CLI.md) — Exact CLI flags for `factory skill normalize`, `factory vfx normalize`, `factory phase normalize`, `factory verify-runtime`, and `factory render-runtime-previews`
