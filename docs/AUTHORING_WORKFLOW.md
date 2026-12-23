# Authoring Workflow

Two authoring paths are supported. Offline CLI commands do **not** require any AI skill.

## Standard 9-State Contract

A full character bundle contains these 9 states (modeled on Gate Warden):

`idle`, `run`, `attack`, `cast`, `ultimate`, `hit`, `defeat`, `victory`, `awaken`.

## Offline Workflow (Bring Your Own Sheets)

1. Scaffold a workspace:
   ```bash
   .venv/bin/python -m character_pixel init my_hero --tier standard --cell 192x192 --pivot 96,184
   ```
2. Register the canonical reference PNG:
   ```bash
   .venv/bin/python -m character_pixel import-reference configs/my_hero.json path/to/canonical.png --canonical
   ```
3. Import each raw chroma-keyed (`#00FF00`) sprite sheet:
   ```bash
   .venv/bin/python -m character_pixel import-sheet configs/my_hero.json --state idle path/to/idle.png --grid 2x3 --frames 6 --fps 8 --loop
   ```
4. Build, validate, preview, and export:
   ```bash
   .venv/bin/python -m character_pixel build configs/my_hero.json -o outputs/my_hero
   .venv/bin/python -m character_pixel validate outputs/my_hero/manifest.json
   .venv/bin/python -m character_pixel preview outputs/my_hero --open
   .venv/bin/python -m character_pixel export outputs/my_hero/manifest.json --target roblox -o outputs/my_hero/roblox
   ```

## Optional AI-Assisted Workflow

When generating new raw sheets from prompts, keep AI generation cleanly separated from the
deterministic post-processing pipeline:

- Optional skill path: `~/.gemini/config/skills/generate2dsprite` (macOS) or
  `%USERPROFILE%\.gemini\config\skills\generate2dsprite` (Windows).
- Generate sheets on a flat `#00FF00` background with consistent facing direction and body width.
- Record raw file SHA-256 hashes, model, grid, and origin in an AI lineage JSON file (see
  `assets/raw/gate_warden_ai_lineage.json`).
- Note: AI generation is nondeterministic; deterministic reproducibility applies to offline
  post-processing from committed raw PNG inputs.
