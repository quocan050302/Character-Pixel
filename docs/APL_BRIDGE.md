# APL Bridge Adapter Contract (Public-Safe)

This document defines the **public-safe** adapter contract between **Character-Pixel** and an
external Roblox game project workspace (e.g., Anime-Pixel-Legend / APL).

> **Zero game repo writes (Governance Rule #4):** Character-Pixel NEVER copies private APL source
> code, UI-lock screenshots, secrets, or local home paths into this repository. All dry-run and
> staging operations stay inside `outputs/` unless an explicit target sandbox directory is passed.

## Lifecycle Flow

1. **Plan (dry-run):** Inspect an exported Roblox bundle (`outputs/<name>/roblox/`) and produce a
   deterministic JSON staging plan listing target asset paths, frame counts, and SHA-256 digests.
2. **Verify:** Validate manifest schema, atlas page dimensions, decoded RGBA pixel integrity, and
   state-name compatibility against the selected profile (see [`PROFILE_MATRIX.md`](PROFILE_MATRIX.md)).
3. **Sandbox Apply:** Copy staged outputs into an isolated sandbox directory (never directly into a
   production game repository) and write a rollback receipt.
4. **Rollback:** Restore the sandbox directory to its pre-apply state using the rollback receipt.

## Public-Safe CLI Contract

Exact subcommand flags are synchronized with `character_pixel.cli` and the bridge module. Typical
offline dry-run verification against the synthetic demo bundle:

```powershell
# Windows PowerShell
.\.venv\Scripts\python.exe -m character_pixel demo --output-dir outputs/smoke
.\.venv\Scripts\python.exe -m character_pixel validate outputs/smoke/manifest.json
.\.venv\Scripts\python.exe -m character_pixel export outputs/smoke/manifest.json --target roblox --output-dir outputs/smoke/roblox
```

```bash
# macOS / Linux
.venv/bin/python -m character_pixel demo --output-dir outputs/smoke
.venv/bin/python -m character_pixel validate outputs/smoke/manifest.json
.venv/bin/python -m character_pixel export outputs/smoke/manifest.json --target roblox --output-dir outputs/smoke/roblox
```

## Security & Privacy Rules

- Reject absolute paths, drive-letter prefixes, and `..` traversal in all manifest/bridge entries.
- Reject case-insensitive duplicate keys (e.g., `idle` and `Idle`) for Windows/macOS parity.
- Keep `PRODUCTION_GAME_INTEGRATION_APPROVED=false` until owner visual acceptance is complete.
