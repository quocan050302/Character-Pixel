# Asset Provenance & Rights Matrix

## 1. Licensing Separation

- **Engine Code**: Original `Character-Pixel` software is licensed under the MIT License (`Copyright (c) 2026 quocan050302`, see `LICENSE`).
- **Third-Party Tooling**: `agent-sprite-forge-codex-skill` is MIT-licensed (`Copyright (c) 2026 jay6697117`, commit `fe324af8600bb13c1855394de2e5aec2c50179c9`). See `THIRD_PARTY_NOTICES.md`.
- **Artwork**: Owner-provided Anime-Pixel-Legend POC-01/02/03 sprites and references remain subject to owner rights and are **not** automatically relicensed under MIT for unrestricted commercial redistribution.

## 2. Public Repository Inventory Status

| Path / Pattern | Status | Category | Public Repo Allowed | Notes |
| --- | --- | --- | --- | --- |
| `assets/references/gate_warden.png` | `KEEP` | `poc01_reference` | Yes (authorized fixture) | POC-01 reference concept |
| `assets/canonical/{gate_warden,shrine_guard,obsidian_regent}.png` | `KEEP` | `poc01_canonical` | Yes (authorized fixture) | POC-01 canonical sprites |
| `assets/raw/gate_warden_{idle,attack,hit,defeat}.png` | `KEEP` | `poc03_raw` | Yes (authorized fixture) | POC-02/03 raw sheets (4 states) |
| `assets/fixtures/gate_warden_poc03_golden/**` | `KEEP` | `poc03_golden` | Yes (authorized fixture) | 21 frames + atlas PNG + animation JSON |
| `assets/raw/gate_warden_{run,cast,ultimate,victory,awaken}.png` | `KEEP` | `ai_generated_raw` | Yes (authorized fixture) | Raw sheets authored for remaining 5 states |
| `src/**/*.luau` | `EXCLUDE` | `private_game_source` | **No** | Private Anime-Pixel-Legend Luau source |
| `assets/ui/reference/*` | `EXCLUDE` | `ui_lock_screenshots` | **No** | Owner UI lock screenshots (verified 5/5 SHA256 OK in APL) |
| `outputs/.../poc03_preview.rbxlx` / `*.rbxlx.lock` | `EXCLUDE` | `roblox_place_file` | **No** | Local Roblox Studio preview place and lock files |
| `.DS_Store`, `__pycache__`, `.venv`, `.env` | `EXCLUDE` | `local_caches_secrets` | **No** | Local caches, virtual environments, secrets |

Exact SHA-256 digests and byte sizes for all 49 asset files are recorded in `manifests/source_inventory.json`.
