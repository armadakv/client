#!/usr/bin/env bash
# Usage: prepare-release.sh X.Y.Z (release) | prepare-release.sh --next X.Y.Z (next development version)
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CORE=github.com/armadakv/client/go

next=false
if [[ "${1:-}" == "--next" ]]; then next=true; shift; fi
VERSION="${1:-}"
VERSION="${VERSION#v}"
if [[ ! "${VERSION}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo "usage: $0 [--next] X.Y.Z" >&2
  exit 2
fi

set_java_version() {
  sed -i.bak "s/^version=.*/version=$1/" "${ROOT_DIR}/java/gradle.properties"
  rm -f "${ROOT_DIR}/java/gradle.properties.bak"
}

# python/pyproject.toml and rust/Cargo.toml: the first `version = "..."` line is the package version.
set_toml_version() {
  "${ROOT_DIR}/scripts/toml-version.sh" "$1" "$2"
}

set_python_version() { set_toml_version "${ROOT_DIR}/python/pyproject.toml" "$1"; }

set_rust_version() {
  set_toml_version "${ROOT_DIR}/rust/Cargo.toml" "$1"
  # keep the lockfile entry of the crate itself in step
  (cd "${ROOT_DIR}/rust" && cargo update --offline --workspace >/dev/null 2>&1 || true)
}

if ${next}; then
  set_java_version "${VERSION}-SNAPSHOT"
  set_python_version "${VERSION}.dev0"
  set_rust_version "${VERSION}-dev"
  echo "java: ${VERSION}-SNAPSHOT, python: ${VERSION}.dev0, rust: ${VERSION}-dev"
  exit 0
fi

set_java_version "${VERSION}"
set_python_version "${VERSION}"
set_rust_version "${VERSION}"
echo "java: ${VERSION}, python: ${VERSION}, rust: ${VERSION}"
while read -r dir module; do
  [[ "${module}" == "${CORE}" ]] && continue
  if grep -qE "^\s*${CORE} v" "${ROOT_DIR}/${dir}/go.mod"; then
    (cd "${ROOT_DIR}/${dir}" && go mod edit -require="${CORE}@v${VERSION}" && go mod tidy)
    echo "${module}: requires ${CORE} v${VERSION}"
  fi
done < <("${ROOT_DIR}/scripts/go-modules.sh")
