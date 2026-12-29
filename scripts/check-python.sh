#!/usr/bin/env bash
# Lints, type-checks and tests the Python SDK in a virtualenv (python/.venv).
# The black-box suite runs only with ARMADA_BLACKBOX=1 (needs Docker).

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_DIR="${ROOT_DIR}/python"
VENV_DIR="${PYTHON_DIR}/.venv"
PYTHON="${PYTHON:-python3}"

if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  "${PYTHON}" -m venv "${VENV_DIR}"
fi
"${VENV_DIR}/bin/python" -m pip install --quiet --disable-pip-version-check -e "${PYTHON_DIR}[dev]"

cd "${PYTHON_DIR}"

echo "==> checking generated protobuf sources"
"${ROOT_DIR}/scripts/check-python-proto.sh"

echo "==> ruff"
"${VENV_DIR}/bin/ruff" check src tests
"${VENV_DIR}/bin/ruff" format --check src tests

echo "==> mypy"
"${VENV_DIR}/bin/mypy"

echo "==> pytest"
"${VENV_DIR}/bin/python" -m pytest tests
