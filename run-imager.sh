#!/usr/bin/env bash
# ==============================================================================
# gWorker Imager — Quick Launcher (Runs from Source using System PySide6 or uv)
# ==============================================================================
set -Eeuo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
IMAGER_DIR="${REPO_DIR}/imager"

# 1. If system Python already has PySide6 (e.g. `sudo pacman -S pyside6`), run directly
if python3 -c "import PySide6" >/dev/null 2>&1; then
    PYTHONPATH="${IMAGER_DIR}" exec python3 -m gworker_imager "$@"
fi

# 2. Otherwise bootstrap an isolated venv in build/imager-venv using uv (or python -m venv)
VENV_DIR="${REPO_DIR}/build/imager-venv"
if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
    echo "[INFO] Setting up isolated PySide6 environment in ${VENV_DIR}..."
    mkdir -p "${REPO_DIR}/build"
    if command -v uv >/dev/null 2>&1; then
        uv venv "$VENV_DIR"
        uv pip install --python "${VENV_DIR}/bin/python" PySide6
    else
        python3 -m venv "$VENV_DIR"
        "${VENV_DIR}/bin/pip" install --upgrade pip PySide6
    fi
fi

PYTHONPATH="${IMAGER_DIR}" exec "${VENV_DIR}/bin/python" -m gworker_imager "$@"
