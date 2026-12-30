#!/usr/bin/env bash
# The one check to run before a push: a few minutes, on what the change touches.
#
#   tools/check.sh            check the change against origin/main
#   tools/check.sh <base>     check it against another commit or branch
#
# It runs the changed test files and the ones that name the changed modules
# (tools/pick_tests.py), the documentation checks, ruff on the changed Python files and
# the pyright gate. CI runs the full suite.
#
# With JOBPILOT_CHECK_HOST set to an ssh host that has uv, the files git knows (tracked, or
# new and not ignored) are copied there into a new directory, checked with 8 workers, and
# the directory is removed. Without it, everything runs here with 2 workers.
#   JOBPILOT_CHECK_WORKERS   number of pytest workers
#   JOBPILOT_CHECK_LIMIT     most test files to run (changed test files always run)
#   JOBPILOT_CHECK_DIR       parent directory on the host (default .cache/jobpilot-check)
set -uo pipefail
cd "$(dirname "$0")/.."
unset PYTHONPATH VIRTUAL_ENV

# Runs in the copy as well: standard input holds the test files, a line "--", then the
# Python files for ruff.
run_checks() {
  local workers=$1 line failed=0 types tests=() python=() target=tests
  while IFS= read -r line; do
    if [ "$line" = "--" ]; then target=python
    elif [ -z "$line" ]; then continue
    elif [ "$target" = tests ]; then tests+=("$line")
    else python+=("$line"); fi
  done
  if [ "$target" != python ]; then echo "check: the file list was cut short"; return 1; fi
  uv sync --frozen -q || return 1

  types="$(mktemp)"
  bash tools/pyright_gate.sh >"$types" 2>&1 &
  local pyright=$!

  echo "== docs"
  uv run python tools/check_docs.py || failed=1
  uv run python tools/gen_reference.py --check || failed=1
  echo "== ruff (${#python[@]} changed files)"
  if [ ${#python[@]} -gt 0 ]; then uv run ruff check "${python[@]}" || failed=1; fi
  echo "== tests (${#tests[@]} files, $workers workers)"
  if [ ${#tests[@]} -gt 0 ]; then
    printf '   %s\n' "${tests[@]}"
    run_tests "$workers" "${tests[@]}" || failed=1
  else
    echo "   none: no test file names what changed"
  fi
  wait "$pyright" || failed=1
  echo "== types"
  cat "$types"
  rm -f "$types"
  return $failed
}

# Tests marked "serial" depend on short delays in a page, so they run alone afterwards.
run_tests() {
  local workers=$1 failed=0 log status ran=0
  shift
  log="$(mktemp)"
  uv run pytest -q -rs -p no:cacheprovider -n "$workers" -m "not serial" "$@" 2>&1 | tee "$log"
  status=${PIPESTATUS[0]}
  grep -qE '[0-9]+ passed' "$log" && ran=1
  [ "$status" -eq 0 ] || [ "$status" -eq 5 ] || failed=1
  if grep -qE 'pytest\.mark\.serial' "$@"; then
    uv run pytest -q -rs -p no:cacheprovider -m serial "$@" 2>&1 | tee "$log"
    status=${PIPESTATUS[0]}
    grep -qE '[0-9]+ passed' "$log" && ran=1
    [ "$status" -eq 0 ] || failed=1
  fi
  rm -f "$log"
  if [ $ran -eq 0 ]; then echo "check: test files were picked but no test passed"; failed=1; fi
  return $failed
}

if [ "${1:-}" = "--run" ]; then
  run_checks "$2"
  exit
fi

base="$(git merge-base HEAD "${1:-origin/main}")" || exit 1
known() { git -c core.quotePath=false "$@"; }
changed="$({ known diff --name-only --no-renames "$base"
             known ls-files --others --exclude-standard; } | sort -u)"
if [ -z "$changed" ]; then
  echo "check: nothing changed since $(git rev-parse --short "$base"), nothing was checked"
  exit 1
fi
present="$(while IFS= read -r path; do if [ -f "$path" ]; then echo "$path"; fi; done <<<"$changed")"

host="${JOBPILOT_CHECK_HOST:-}"
if [ -n "$host" ]; then workers=8 limit=16; else workers=2 limit=5; fi
workers="${JOBPILOT_CHECK_WORKERS:-$workers}" limit="${JOBPILOT_CHECK_LIMIT:-$limit}"

tests="$(uv run --no-project python tools/pick_tests.py --limit "$limit" <<<"$changed")" || exit 1
lists="$(printf '%s\n--\n%s\n' "$tests" "$(grep '\.py$' <<<"$present")")"
if grep -q '^frontend/' <<<"$changed"; then
  echo "note: frontend files changed, and this does not check them. Run in frontend/:"
  echo "      npm run check -- --fail-on-warnings && npm run test"
fi

if [ -z "$host" ]; then
  run_checks "$workers" <<<"$lists"
  status=$?
else
  parent="${JOBPILOT_CHECK_DIR:-.cache/jobpilot-check}"
  copy="$(ssh "$host" "mkdir -p '$parent' && mktemp -d '$parent/run.XXXXXX'")" || exit 1
  [ -n "$copy" ] || exit 1
  known ls-files --cached --others --exclude-standard |
    while IFS= read -r path; do if [ -e "$path" ]; then echo "$path"; fi; done |
    rsync -az --files-from=- --exclude='.env' --exclude='.git' --exclude='.venv' \
      --exclude='node_modules' --exclude='__pycache__' --exclude='/data' \
      --exclude='frontend/build' ./ "$host:$copy/" &&
    ssh "$host" "cd '$copy' && export PATH=\"\$HOME/.local/bin:\$PATH\" && bash tools/check.sh --run $workers" <<<"$lists"
  status=$?
  ssh "$host" "rm -rf -- '$copy'"
fi

if [ $status -eq 0 ]; then echo "check: passed in ${SECONDS}s"
else echo "check: FAILED in ${SECONDS}s"; fi
exit $status
