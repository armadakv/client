#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if ! command -v cargo >/dev/null 2>&1 && [[ -f "${HOME}/.cargo/env" ]]; then
  # shellcheck disable=SC1091
  . "${HOME}/.cargo/env"
fi

if ! command -v cargo >/dev/null 2>&1; then
  echo "cargo is required to check the Rust SDK (install it with https://rustup.rs)" >&2
  exit 1
fi

cd "${ROOT_DIR}/rust"

echo "==> formatting rust"
cargo fmt --all -- --check

echo "==> linting rust"
cargo clippy --all-targets -- -D warnings

# The black-box suites (tests/blackbox.rs) skip themselves unless ARMADA_BLACKBOX=1 is set; they need Docker
# and honour ARMADA_IMAGE and ARMADA_IMAGE_PLATFORM like the Go and Java suites.
echo "==> testing rust"
cargo test --all-targets
cargo test --doc
