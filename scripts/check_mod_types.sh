#!/usr/bin/env bash
# Type-check the cockpit mod against the Claude Code API declarations in
# tests/mod-types/. The engine writes those only into a mod it loads, so CI and
# fresh clones need the committed copy, which must match the CI-pinned version.
set -euo pipefail
cd "$(dirname "$0")/.."
types=tests/mod-types/claude-code.d.ts
have=$(sed -n '1s/^\/\/ Written by Claude Code \([0-9.]*\)\.$/\1/p' "$types")
want=$(sed -n 's/.*"@anthropic-ai\/claude-code": "\([0-9.]*\)".*/\1/p' .github/claude-code/package.json)
if [[ -z "$have" || "$have" != "$want" ]]; then
  echo "check_mod_types: $types is from Claude Code '${have:-?}', CI pins '$want'." >&2
  echo "Copy types/claude-code.d.ts from a $want session's plugin-authoring skill folder." >&2
  exit 1
fi
# Agents run this outside the pre-commit node env, where tsc is not on PATH.
if command -v tsc >/dev/null 2>&1; then
  tsc_cmd=(tsc)
else
  ts_version=$(sed -n 's/.*typescript@\([0-9.]*\).*/\1/p' .pre-commit-config.yaml | head -n 1)
  if [[ -z "$ts_version" ]]; then
    echo "check_mod_types: no tsc on PATH and no typescript pin in .pre-commit-config.yaml." >&2
    exit 1
  fi
  if [[ -x node_modules/.bin/tsc ]]; then
    tsc_cmd=(node_modules/.bin/tsc)
  elif command -v npx >/dev/null 2>&1; then
    tsc_cmd=(npx --yes -p "typescript@$ts_version" tsc)
  elif command -v bunx >/dev/null 2>&1; then
    tsc_cmd=(bunx -p "typescript@$ts_version" tsc)
  else
    echo "check_mod_types: no tsc on PATH and no npx or bunx to fetch typescript@$ts_version." >&2
    echo "Install Node (npx) or Bun, or put tsc $ts_version on PATH." >&2
    exit 1
  fi
fi
"${tsc_cmd[@]}" -p tests/mod-types
