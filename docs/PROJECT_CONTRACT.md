# Character-Pixel Project Contract

This document defines the canonical CLI, animation state, frame geometry, atlas packing, and deterministic manifest contracts for **Character-Pixel**.

Schema reference: [`schemas/manifest.schema.json`](../schemas/manifest.schema.json).

---

## 1. Environment & Portability

- **Python:** `>=3.11,<3.14`
- **Runtime dependencies:** `Pillow>=10.0,<14`, `numpy>=1.26,<3` (CPU-only, cross-platform wheels)
- **Dev dependencies:** `pytest>=8.0,<10`
- **Offline-first:** All commands operate locally with zero network access or API keys.
- **No OS-specific prerequisites:** No CUDA, Homebrew, bash-on-Windows, or native compiler requirement.
- **Setup & smoke scripts:**
  - macOS / POSIX: `scripts/setup.sh`, `scripts/smoke.sh`
  - Windows PowerShell: `scripts/setup.ps1`, `scripts/smoke.ps1` (pure native PowerShell; no global `ExecutionPolicy` changes)

---

## 2. CLI Contract

Entry point: `character-pixel = "character_pixel.cli:main"` (also runnable via `python -m character_pixel`).

| Command | Purpose |
| --- | --- |
| `doctor` | Inspect Python version, dependencies (`Pillow`, `numpy`, `pytest`), writable output directory, and offline readiness. |
| `init` | Scaffold a new character workspace config with ASCII `snake_case` ID, tier, and 9-state defaults. |
| `import-reference` | Import and hash-register a canonical character reference PNG with provenance metadata. |
| `import-sheet` | Import a raw sprite sheet PNG for a character state, verifying background/grid constraints. |
| `build` | Extract, chroma-clean, align, pivot-register, and pack all character states into `1024x1024` atlas pages + deterministic manifest. |
| `validate` | Validate a built manifest and atlas pages against `schemas/manifest.schema.json`, SHA-256 checksums, frame bounds, events, and determinism rules. |
| `preview` | Render animated preview artifacts (e.g., GIF/contact sheets) inside `outputs/` without mutating built atlas pages. |
| `export` | Export validated assets to target engine layouts (e.g., `--target roblox`, fail-closed without `--allow-overwrite`). |
| `apl` | Safe downstream adapter subcommands: `inspect`, `plan`, `verify`, `apply --confirm-sandbox`, `rollback` (see [`docs/APL_BRIDGE.md`](APL_BRIDGE.md)). |
| `demo` | Run a self-contained offline end-to-end sample build into `outputs/` for smoke verification. |

Target profiles (`authoring_highres`, `apl_legacy_9state`, `apl_a85_candidate`) are config-driven under `configs/profiles/` and documented in [`docs/PROFILE_MATRIX.md`](PROFILE_MATRIX.md). Gate fields (`technical_export_valid`, `contract_compatible`, `owner_approved`, `production_ready`) are decoupled and fail-closed.

---

## 3. Canonical 9-State Animation Contract

All full characters implement the following 9 animation states in canonical order:

| State | Frames | FPS | Loop | Hold Last | Event Cue |
| --- | ---: | ---: | :---: | :---: | --- |
| `idle` | 6 | 8 | `true` | `false` | — |
| `run` | 6 | 10 | `true` | `false` | — |
| `attack` | 6 | 12 | `false` | `false` | `hit` @ frame index `3` |
| `cast` | 8 | 12 | `false` | `false` | `charge` @ frame index `2` |
| `ultimate` | 10 | 12 | `false` | `false` | `hit` @ frame index `3` |
| `hit` | 3 | 12 | `false` | `false` | — |
| `defeat` | 6 | 10 | `false` | `true` | — |
| `victory` | 6 | 8 | `true` | `false` | — |
| `awaken` | 12 | 8 | `false` | `false` | `charge` @ frame index `2` |

- Total canonical frames per complete character: **63 frames**.
- Event frame indices are **0-based** integers strictly within `[0, len(frames) - 1]`.
- `defeat` holds its final frame (`hold: true`) after playback completes.
- Explicit aliases (e.g., mapping a missing state or alternate name) are forbidden unless marked explicitly with `is_alias: true` (and `alias_of` when applicable) and never silently mask missing artwork.

---

## 4. Cell, Pivot & Multi-Page Atlas Rules

- **Standard cell size:** `192x192` pixels (`[192, 192]`).
- **Standard foot/ground pivot:** `[96, 184]` (horizontal center, 8 px above bottom edge).
- **Resampling:** Nearest-neighbor only when scaling pixel art; preserve hard alpha and pixel silhouette.
- **Atlas page dimensions:** `1024x1024` pixels maximum per page (multi-page when total frames exceed single-page capacity).
- **Cell capacity:** At `192x192` with safe gutter padding (`>= 1 px`, typically `2–4 px`), frames are packed deterministically left-to-right, top-to-bottom across pages `0, 1, 2, ...` without overlapping rectangles.
- **Frame tuple format:** `[x, y, w, h, page_index]` (5 integers).
  - `x >= 0`, `y >= 0`, `w > 0`, `h > 0`
  - `x + w <= page.width`, `y + h <= page.height`
  - `page_index` references a valid page entry.
- **Format:** Lossless RGBA PNG for all atlas pages.

---

## 5. Deterministic Manifest Rules

Every built manifest MUST validate against `schemas/manifest.schema.json`:

1. **No timestamps:** Do not include `created_at`, `updated_at`, `generated_at`, or build wall-clock strings.
2. **No absolute paths:** All file paths in `pages` and `source_lineage` must be relative POSIX-style paths (forward slashes `/`), never drive letters (`C:\`) or user home paths.
3. **Stable ordering:** Serialize JSON with UTF-8 encoding, `sort_keys=true` (or canonical key order), fixed indentation, and trailing newline (`\n`). Frame arrays preserve strict playback order.
4. **Content integrity:** Every atlas page records its lowercase 64-hex-character `sha256` digest computed from the exact PNG bytes.
5. **ASCII `snake_case` IDs:** Character `id` and state keys match `^[a-z][a-z0-9_]*$`.
6. **Tiers:** `tier` is restricted to `standard`, `elite`, or `boss`.
7. **Provenance & license:** Every manifest includes `source_lineage` and `license` fields.


## CP-03 Standalone Factory Extension

See [`FACTORY_CONTRACT.md`](FACTORY_CONTRACT.md) for the standalone `projects/<character_id>/` factory lifecycle, honest two-mode provider orchestration (`agent_assisted` vs `offline_manual`), and `GAME_INTEGRATION_APPROVED=false` gate.
