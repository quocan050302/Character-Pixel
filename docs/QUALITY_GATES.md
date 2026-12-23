# Quality Gates

Every bundle built by **Character-Pixel** passes through automated and manual gates before it can
be promoted to a production game.

## Automated Gates (`character_pixel validate`)

1. **Schema Check:** `manifest.json` validates against `schemas/manifest.schema.json`.
2. **Checksum Integrity:** SHA-256 hashes recorded in the manifest match the packed atlas PNGs.
3. **Geometry & Packing:** Every frame fits within its declared cell size (default `192x192`) and
   ground pivot (default `96,184`), with zero overlapping rects across atlas pages.
4. **Strict Pixel QC (enabled by default):**
   - `total_semi_alpha_pixels == 0` (binary alpha only; bypass only with `--no-strict-pixel` during
     debugging)
   - `total_residual_chroma_pixels == 0` for the declared `--key-color` (default `#00FF00`)

## Test Suite Gate

- Run `pytest` on both macOS and Windows.
- Smoke scripts (`./scripts/smoke.sh` and `.\scripts\smoke.ps1`) must exit `0`.

## Manual / Release Gates

- **Owner Visual Acceptance:** Required for newly generated frames before production approval.
  For Gate Warden, the 42 new frames (`run`, `cast`, `ultimate`, `victory`, `awaken`) are pending
  owner visual review.
- **Roblox Studio Verification:** Manual desktop test required (`WINDOWS_STUDIO_NOT_RUN` in CI).
- **Production Integration Gate:** `PRODUCTION_GAME_INTEGRATION_APPROVED=false` until both owner
  visual acceptance and manual Studio verification are signed off.
