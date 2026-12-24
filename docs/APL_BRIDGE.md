# APL Bridge Adapter Contract (Public-Safe)

This document defines the **public-safe** adapter contract between **Character-Pixel** and an
external Roblox game project workspace (e.g., Anime-Pixel-Legend / APL).

> **Zero game repo writes (Governance Rule #4):** Character-Pixel NEVER copies private APL source
> code, UI-lock screenshots, secrets, or local home paths into this repository. All dry-run and
> staging operations stay inside `outputs/` unless an explicit sandbox directory containing
> `.character_pixel_sandbox.json` (`{"sandbox": true}`) is passed.

## Contract Summary (Aligned with R0 Baseline)

- **Legacy 9-state order (63 frames total):** `idle` (6f@8, loop), `run` (6f@10, loop),
  `attack` (6f@12), `cast` (8f@12), `ultimate` (10f@12), `hit` (3f@12), `defeat` (6f@10),
  `victory` (6f@8, loop), `awaken` (12f@8).
- **Stem & layout rules:** `id == stem`, files under `assets/original/sprites/`, unique stems
  across all `.png`/`.wav` assets, actor anchor `(0, 0)`, `ResampleMode.Pixelated`.
- **Packer safety guard:** `assets/original/key/` side-effect mutations are detected and rolled
  back automatically during sandbox apply.

## CLI Reference (`character-pixel apl`)

1. **Inspect (read-only):**
   ```bash
   character-pixel apl inspect --game-root <APL_COPY> [--ref <sha>] [--json]
   ```
2. **Plan (read-only on target; deterministic staging):**
   ```bash
   character-pixel apl plan \
     --bundle <manifest.json> \
     --game-root <APL_COPY> \
     --profile <apl_legacy_9state|apl_a85_candidate|authoring_highres> \
     --mapping <mapping.json> \
     --output-dir <dir> \
     [--ref <sha>] [--allow-overwrite] [--allow-delete] [--allow-aliases] [--production-ready] [--json]
   ```
   Produces deterministic `plan.json`, additive `patches/rects_patch.luau` and
   `patches/catalog_patch.json`, and staged `<stem>.json` + `<stem>[_N].png` files.
3. **Verify (read-only):**
   ```bash
   character-pixel apl verify --plan <plan.json> --game-root <APL_COPY> [--json]
   ```
   Checks plan digest, staged file hashes, target SHA, prerequisites, and preimages.
4. **Sandbox Apply (idempotent, auto-rollback on failure):**
   ```bash
   character-pixel apl apply \
     --plan <plan.json> \
     --sandbox-root <APL_COPY> \
     --confirm-sandbox \
     [--run-packer] [--receipt-dir <dir>] [--json]
   ```
   Requires `.character_pixel_sandbox.json` with `{"sandbox": true}` and refuses live/self repos.
   Backups are stored outside the sandbox.
5. **Rollback (idempotent):**
   ```bash
   character-pixel apl rollback --receipt <receipt.json> --sandbox-root <APL_COPY> [--json]
   ```
   Verifies post-hashes and restores exact pre-apply file hashes.

## Security & Privacy Rules

- Reject absolute paths, drive-letter prefixes, and `..` traversal in all manifest/bridge entries.
- Reject case-insensitive duplicate keys (e.g., `idle` and `Idle`) for Windows/macOS parity.
- Keep `PRODUCTION_GAME_INTEGRATION_APPROVED=false` until owner visual acceptance is complete.
