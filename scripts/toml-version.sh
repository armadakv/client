#!/usr/bin/env bash
# Usage: toml-version.sh FILE          prints the first top-level `version = "..."`
#        toml-version.sh FILE VERSION  rewrites it
set -euo pipefail
file="${1:?file is required}"
if [[ $# -ge 2 ]]; then
  tmp="$(mktemp)"
  awk -v v="$2" '!done && /^version = "/ { print "version = \"" v "\""; done=1; next } { print }' "${file}" > "${tmp}"
  cat "${tmp}" > "${file}"
  rm -f "${tmp}"
else
  awk -F'"' '/^version = "/ { print $2; exit }' "${file}"
fi
