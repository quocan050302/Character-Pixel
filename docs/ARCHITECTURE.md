# Architecture

Character-Pixel is a deterministic, offline-first sprite pipeline structured as a Python package
under `src/character_pixel/`.

## Pipeline Stages

1. **Workspace & Registry (`registry.py`)**
   Scaffolds a character config and imports/hash-registers reference images and raw sheets.
2. **Configuration (`config.py`)**
   Loads character build JSON (`configs/gate_warden.json`), validates hex chroma-key colors,
   cell dimensions, pivots, and state definitions.
3. **Extraction & Normalization (`pipeline.py`)**
   Slices raw grid sprite sheets (`ROWSxCOLS`), removes the chroma-key background (`#00FF00`),
   enforces nearest-neighbor pixel alignment, and centers frames on the ground pivot (`96,184` in
   `192x192` cells).
4. **Atlas Packing & Manifest Generation (`pipeline.py`)**
   Packs normalized frames into deterministic atlas pages (`gate_warden.png`, `gate_warden_1.png`,
   `gate_warden_2.png`) and writes `manifest.json` conforming to `schemas/manifest.schema.json`.
5. **Validation (`pipeline.py`)**
   Checks schema compliance, SHA-256 checksums, geometry, semi-alpha pixels, and residual chroma.
6. **Preview (`pipeline.py`, `preview/server.py`)**
   Generates static GIFs and contact sheets, and serves an interactive browser preview at
   `http://127.0.0.1:8765`.
7. **Exporters (`exporters/`)**
   Exports validated bundles to `generic` or `roblox` layouts.

## Key Directories

- `src/character_pixel/` — core package, CLI, preview server, exporters
- `configs/` — character build configs and prompt catalogs
- `assets/canonical/` — canonical reference PNGs
- `assets/raw/` — committed raw sprite sheets and AI lineage JSON (`gate_warden_ai_lineage.json`)
- `schemas/` — JSON schema (`manifest.schema.json`)
- `scripts/` — cross-platform setup and smoke scripts (`setup.sh`, `setup.ps1`, `smoke.sh`, `smoke.ps1`)
- `tests/` — pytest suite
- `docs/` — guides, contracts, provenance, and handoff docs
