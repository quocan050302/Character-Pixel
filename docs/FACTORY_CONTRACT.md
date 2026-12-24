# CP-03 Standalone Factory Contract

## 1. Scope & Non-Goals
- **Scope:** Standalone Character Generation Factory inside `Character-Pixel` (`projects/<character_id>/` lifecycle from reference input to canonical lock, animation planning, honest job orchestration, QC/targeted repair, batch/resume, build, and export).
- **Non-Goals:** No edits to any external game repository (including `Anime-Pixel-Legend`), no edits to existing `assets/` or `tests/golden/` fixtures, and no edits to `src/character_pixel/integrations/apl/*`.
- **Gate status:** `GAME_INTEGRATION_APPROVED=false` (fail-closed; factory exports never imply live game integration approval).

## 2. Non-Negotiable Rules
1. **Approved artwork immutability:** Original uploaded references (`inputs/reference.png`) and approved canonical/state revisions are immutable. Crops and repairs write new revisions; changing a canonical revision marks downstream states `STALE`.
2. **Honest automation:** Two explicit modes:
   - `agent_assisted`: writes deterministic job request JSON (`WAITING_FOR_AGENT`) with exact Antigravity dispatch instructions. Standalone Python **never** claims `is_available()=True` and **never** fakes AI generation.
   - `offline_manual`: verifies manually supplied sheets and SHA-256 hashes, then builds offline.
3. **Cross-platform determinism:** Works natively on Windows PowerShell and macOS bash (Python `>=3.11,<3.14`). Relative POSIX paths only in manifests/JSON configs; no timestamps, hostnames, or absolute user paths in canonical outputs.
4. **IP & privacy gate:** Repository is `PUBLIC` with `HOLD_OWNER_IP=true` on private external IP. Only synthetic/generic fixtures in tests and docs. Zero secrets, tokens, or local home paths.
5. **Decoupled quality gates:** `technical_pass`, `visual_reviewer_pass`, `owner_approved`, `export_compatible`, and `game_integration_ready` (always `false`) are tracked independently and never collapsed into one auto-pass flag.

## 3. Project Layout Contract
```text
projects/<character_id>/
  project.json
  inputs/reference.png
  canonical/<rev>/
  identity.json
  animation_plan.json
  raw/<state>/<rev>/
  reviews/
  builds/<rev>/
```
- `character_id` must be ASCII `snake_case`, safe against path traversal, symlinks, Windows reserved names, and case collisions.
- Outputs from `factory export` remain inside this repository's `outputs/` or project `builds/<rev>/` directory.
