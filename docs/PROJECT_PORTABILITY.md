# Portable Project Bundle Specification (CP-04)

Portable project bundles allow moving a complete Character-Pixel character project cleanly between Windows and macOS workstations (including paths containing spaces or Unicode characters) with zero absolute local paths and zero secrets.

## 1. Bundle Format

A portable bundle is a deterministic `.zip` archive containing relative POSIX paths only:
- `bundle_manifest.json` — schema version (`1.0.0`), `character_id`, file count, format identifier.
- `SHA256SUMS.txt` — sorted `<sha256>  <relative/posix/path>` checksums for every payload file.
- Project payload files: `project.json`, `identity.json`, `animation_plan.json`, original reference, crops, canonical revisions, journals, sanitized receipts, raw sheets, frame lineage, normalized frames, layers, atlas pages, manifests/exports, QC reports, and previews (excluding `.env`, `.tmp`, `__pycache__`, secrets, and personal home paths).

## 2. Fail-Closed Import & Verify Rules

Both CLI (`factory bundle import` / `verify`) and Factory UI (`POST /api/projects/bundle/import`) validate the entire archive **before** writing any files:
- Reject path traversal (`..`), leading `/`, backslashes (`\`), and drive letters (`C:`).
- Reject NTFS Alternate Data Streams (any `:` in entry names).
- Reject Windows reserved device names (`CON`, `PRN`, `AUX`, `NUL`, `COM1..COM9`, `LPT1..LPT9`).
- Reject symlink zip entries (`S_IFLNK`).
- Reject case-insensitive path collisions (cross-OS Windows/macOS safety).
- Reject oversized archives, oversized individual entries, or excessive entry counts.
- Reject missing `project.json` or `SHA256SUMS.txt`, malformed checksum lines, or any SHA-256 mismatch.
- Reject overwriting an existing project unless explicitly approved (`--overwrite` / `"overwrite": true`).

## 3. CLI & UI Usage

- CLI:
  - `python -m character_pixel factory bundle export <project_dir_or_id> ...`
  - `python -m character_pixel factory bundle verify <bundle.zip> ...`
  - `python -m character_pixel factory bundle import <bundle.zip> ...`
- Factory UI (`view-export` — Build / Export):
  - `POST /api/projects/<id>/bundle/export` — writes `<projects_root>/_bundles/<id>.portable.zip` and returns `sha256`, `size_bytes`, and `bundle_file`.
  - `POST /api/projects/bundle/import` — accepts `bundle_path` (confined relative path) or `bundle_zip` (base64 `.zip` upload) plus optional `overwrite: bool`.

## 4. CI Verification

GitHub Actions (`.github/workflows/ci.yml`) step `[11/11]` verifies `factory worker doctor` + portable bundle export -> `verify` -> clean-dir `import` into a directory **with spaces in the path** -> `status` (verify-only; full offline rebuild & decoded-RGBA equality roundtrip is verified in the factory/acceptance test suite) on both `windows-latest` and `macos-latest`.

## 5. Portable v2 (CP-05)

Portable bundles now support schema `2.0.0` (while remaining 100% backward-compatible with CP-04 `1.x` bundles). When present, bundles automatically emit `2.0.0` and include:
- `skill_set.json` and `skills/<skill_id>/<rev>/skill.json`
- `component_registry.json` and `effects/<effect_id>/<rev>/`
- `phase_manifest.json` and `phases/<phase_id>/<rev>/phase.json`

CI step `[12/12]` verifies `skill propose/validate` -> `vfx validate` -> `phase validate` -> `export-unified` -> `bundle export/verify` on both Windows and macOS.
