#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

modules=(
  "go"
  "go/plugin/arprom"
  "go/plugin/arzap"
  "go/plugin/arlogrus"
  "go/plugin/arotel"
)

for module in "${modules[@]}"; do
  echo "==> testing ${module}"
  (
    cd "${ROOT_DIR}/${module}"
    GOWORK=off go test ./...
  )
done
