#!/usr/bin/env bash
# Fails when pyright reports more than the agreed ceiling of errors or warnings on backend/.
# The debt is backend/applier and the calls of its untyped functions; anything above is new.
# Keep the two numbers in sync with CONTRIBUTING.md.
set -uo pipefail
cd "$(dirname "$0")/.."
CEILING_ERRORS=28
CEILING_WARNINGS=0

output="$(uv run pyright backend/ 2>&1)"
summary="$(grep -E '[0-9]+ errors?, [0-9]+ warnings?' <<<"$output" | tail -n 1)"
if [ -z "$summary" ]; then
  echo "$output"
  echo "pyright gate: no summary line in the output, so nothing was checked"
  exit 1
fi
errors="$(grep -oE '[0-9]+ errors?' <<<"$summary" | grep -oE '[0-9]+')"
warnings="$(grep -oE '[0-9]+ warnings?' <<<"$summary" | grep -oE '[0-9]+')"
echo "pyright gate: $errors errors, $warnings warnings (ceiling $CEILING_ERRORS / $CEILING_WARNINGS)"
if [ "$errors" -gt "$CEILING_ERRORS" ] || [ "$warnings" -gt "$CEILING_WARNINGS" ]; then
  echo "$output"
  echo "pyright gate: above the ceiling. Fix the new type issues before merging."
  exit 1
fi
