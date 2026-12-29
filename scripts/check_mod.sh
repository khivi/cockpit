#!/usr/bin/env bash
# Validate and test the cockpit mod. Without `claude` this passes locally and
# fails in CI, where a skipped check would read as green.
set -euo pipefail
cd "$(dirname "$0")/.."
if ! command -v claude >/dev/null 2>&1; then
  if [[ -n "${CI:-}" ]]; then
    echo "check_mod: claude not on PATH" >&2
    exit 1
  fi
  echo "check_mod: claude not on PATH; skipped" >&2
  exit 0
fi
claude plugin validate cockpit/mod
claude plugin test cockpit/mod
