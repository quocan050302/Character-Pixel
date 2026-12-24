# CP-05 VFX Component Contract

Independent visual effects (`src/character_pixel/factory/vfx_components.py`, `schemas/vfx_component.schema.json`) treat VFX, projectiles, trails, impacts, and telegraphs as first-class versioned components.

## 1. Storage Layout

Inside each project directory (`projects/<character_id>/`):
- `component_registry.json` — registry of all VFX components for the character.
- `effects/<effect_id>/<rev>/` — versioned per-effect sprites/metadata.

## 2. Component Kinds

- `vfx` — standalone aura, slash arc, cast circle, or burst
- `projectile` — traveling sprite with speed/arc metadata
- `trail` — afterimage or path ribbon
- `impact` — hit confirmation burst
- `telegraph` — geometry hint for ground/air danger zones

## 3. Engine vs Real-Art Honesty Gates

| Gate | Meaning |
| --- | --- |
| `BODY_VFX_ENGINE_VALIDATED` | Time-based composite sampler and metadata validation pass deterministically |
| `BODY_VFX_REAL_ART_VALIDATED` | Normalized transparent RGBA PNG sheets + clean composite QA (`opaque_key_ratio` below threshold, body visible, zero clipped FX, valid provenance) pass on disk |

The two gates MUST NEVER be conflated. A passing synthetic, raw JPEG, or debug-geometry check cannot set `BODY_VFX_REAL_ART_VALIDATED=true`.

## 4. Telegraph Debug Geometry Preview

Supported telegraph shapes: `circle | cone | rect | line | ring`.
- Dimensions must be finite and non-negative.
- Rendered UI/debug overlays MUST be explicitly labelled as **metadata debug preview only — not AI art**.

## 5. Time-Based Body + VFX Composite Sampling

The composite sampler evaluates body and VFX tracks by elapsed time, supporting differing FPS, frame counts, and frame offsets without requiring matching array lengths.
- Loads **normalized transparent RGBA PNG frames/atlases** (never horizontal-only raw JPEG slicing).
- Respects body non-loop/defeat hold (defeat never loops), VFX start offsets, layer order (`front` / `behind`), and expands canvas safely so large VFX never clip or shrink the body.

## 6. Role-Aware Normalization & `FRAME_NORMALIZATION_QA` (CP-05.2)

Raw VFX sheets (including RGB/JPEG `#00FF00` chroma-keyed sheets) MUST be normalized into crisp transparent RGBA PNG frames and packed atlas pages (`<=1024x1024` RGBA PNG + exact rects/pivots/offsets + `normalization_qa.json`) before compositing or runtime export:
- **Explicit grid layout:** Accepts explicit `grid: [rows, cols]` (`2x3`, `1xN`, `2x4`, `2x5`, `3x4`). Unknown 2D grids are NEVER defaulted to horizontal strips.
- **Compression-aware chroma-key & de-spill:** Removes `#00FF00` JPEG halo artifacts while preserving genuine alpha, intentional translucent glow (effect profile), disconnected sparks/flames, and legitimate green foreground when key != green.
- **Fail-closed blank/key checks:** Rejects all-key or all-blank frames (unless explicitly documented as intentionally empty) and flags opaque chroma-key flooding (`OPAQUE_KEY_FLOOD`).
- **Required QA fields (`FRAME_NORMALIZATION_QA`):** `alpha_coverage`, `opaque_key_ratio`, `foreground_ratio`, `edge_touch`, `decoded_rgba_hashes`, `atlas_roundtrip_ok`, `processing_version`, and `source_sha256`.

See also: [`BLOCKER_CODE_REGISTRY.md`](BLOCKER_CODE_REGISTRY.md) and [`EXPORT_SCHEMA.md`](EXPORT_SCHEMA.md).
