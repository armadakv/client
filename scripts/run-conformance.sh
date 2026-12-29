#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

(
  cd "${ROOT_DIR}/go"
  GOWORK=off go test ./... -run '^TestCoreConformance$'
)

(
  cd "${ROOT_DIR}/java"
  ./gradlew :armada-java-core:test --tests 'io.armadakv.core.impl.CoreConformanceTest'
)

# The Python suite runs in python/.venv; scripts/check-python.sh creates it, this only (re)installs.
(
  cd "${ROOT_DIR}/python"
  [[ -x .venv/bin/python ]] || "${PYTHON:-python3}" -m venv .venv
  .venv/bin/python -m pip install --quiet --disable-pip-version-check -e ".[dev]"
  .venv/bin/python -m pytest tests/test_conformance.py
)

(
  cd "${ROOT_DIR}/rust"
  cargo test --test conformance
)
