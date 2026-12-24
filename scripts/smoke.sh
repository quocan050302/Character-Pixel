#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

if [ -x ".venv/bin/python" ]; then
  PY=".venv/bin/python"
else
  PY="python3"
fi

echo "[1/4] doctor"
"$PY" -m character_pixel doctor

echo "[2/4] demo"
"$PY" -m character_pixel demo --output-dir outputs/smoke

echo "[3/4] validate"
"$PY" -m character_pixel validate outputs/smoke/manifest.json

echo "[4/4] export --target roblox"
"$PY" -m character_pixel export outputs/smoke/manifest.json --target roblox --output-dir outputs/smoke/roblox --allow-overwrite

echo "Smoke checks passed. Preview with: $PY -m character_pixel preview outputs/smoke --open"
