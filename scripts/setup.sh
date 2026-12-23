#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

find_python() {
  local candidate
  for candidate in python3.13 python3.12 python3.11 python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" -c 'import sys; raise SystemExit(0 if (3, 11) <= sys.version_info[:2] < (3, 14) else 1)' >/dev/null 2>&1; then
        echo "$candidate"
        return 0
      fi
    fi
  done
  return 1
}

PYTHON_BIN="$(find_python || true)"
if [ -z "$PYTHON_BIN" ]; then
  echo "ERROR: Python >=3.11,<3.14 is required but was not found on PATH." >&2
  exit 1
fi

echo "Using Python: $("$PYTHON_BIN" --version)"

if [ ! -d ".venv" ]; then
  echo "Creating virtual environment at .venv..."
  "$PYTHON_BIN" -m venv .venv
fi

VENV_PY=".venv/bin/python"
"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r requirements.lock
"$VENV_PY" -m pip install -e ".[dev]" --no-deps

echo "Setup complete. Activate with: source .venv/bin/activate"
