#!/usr/bin/env bash
# The one check to run before a push: a few minutes, on what the change touches.
#
#   tools/check.sh            check the change against origin/main
#   tools/check.sh <base>     check it against another commit or branch
#
# It runs the changed test files, then the ones that name the changed modules
# (tools/pick_tests.py), and starts no more tests when the time is up; it says how many are
# left to CI, which runs the full suite. It also runs the documentation checks, the pyright
# gate, and ruff on the changed Python files, where only additional problems fail.
#
# With JOBPILOT_CHECK_HOST set to an ssh host that has uv, the files git knows (tracked, or
# new and not ignored) are copied there into a new directory, checked with 8 workers, and
# the directory is removed. Without it, everything runs here with 2 workers.
#   JOBPILOT_CHECK_WORKERS   number of pytest workers
#   JOBPILOT_CHECK_SECONDS   when to stop starting tests (default 90)
#   JOBPILOT_CHECK_DIR       parent directory on the host (default .cache/jobpilot-check)
set -uo pipefail
cd "$(dirname "$0")/.."
unset PYTHONPATH VIRTUAL_ENV

# Runs in the copy as well. Standard input holds the test files and a last line "--".
run_checks() {
  local workers=$1 seconds=$2 line failed=0 others tests=()
  while IFS= read -r line && [ "$line" != "--" ]; do
    if [ -n "$line" ]; then tests+=("$line"); fi
  done
  if [ "$line" != "--" ]; then echo "check: the file list was cut short"; return 1; fi
  uv sync --frozen -q || return 1

  others="$(mktemp)"
  run_others >"$others" 2>&1 &
  local pid=$!

  echo "== tests (${#tests[@]} files, $workers workers)"
  if [ ${#tests[@]} -gt 0 ]; then
    printf '   %s\n' "${tests[@]}"
    run_tests "$workers" "$seconds" "${tests[@]}" || failed=1
  else
    echo "   none: no test file names what changed"
  fi
  if [ $failed -ne 0 ] && [ "$(uptime | sed -E 's/.*load averages?: *([0-9]+).*/\1/')" -ge "$(getconf _NPROCESSORS_ONLN)" ]; then
    echo "note: this machine is busy ($(uptime | sed 's/.*load/load/')): a test that depends on"
    echo "      timing can fail for that reason. Run it again alone, or let CI decide."
  fi
  wait "$pid" || failed=1
  cat "$others"
  rm -f "$others"
  return $failed
}

run_others() {
  local failed=0
  echo "== docs"
  { uv run python tools/check_docs.py && uv run python tools/gen_reference.py --check &&
    echo "ok"; } || failed=1
  echo "== types"
  bash tools/pyright_gate.sh || failed=1
  return $failed
}

# Ruff has old findings in many files: a changed file may not have more than it had.
run_ruff() {
  local path before after failed=0
  echo "== ruff"
  while IFS= read -r path; do
    [ -n "$path" ] || continue
    after="$(uv run ruff check -q --output-format concise "$path")"
    if [ $? -gt 1 ]; then echo "ruff could not check $path"; failed=1; continue; fi
    [ -n "$after" ] || continue
    before="$(git show "$base:$path" 2>/dev/null |
      uv run ruff check -q --output-format concise --stdin-filename "$path" -)"
    if [ "$(grep -c . <<<"$after")" -gt "$(grep -c . <<<"$before")" ]; then
      echo "$after"
      failed=1
    fi
  done <<<"$1"
  [ $failed -eq 0 ] && echo "ok"
  return $failed
}

# Tests marked "serial" depend on short delays in a page, so they run alone afterwards.
run_tests() {
  local workers=$1 deadline=$(($(date +%s) + $2)) failed=0 log status ran=0
  shift 2
  log="$(mktemp)"
  JOBPILOT_TEST_DEADLINE=$deadline \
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
  run_checks "$2" "$3"
  exit
fi

known() { git -c core.quotePath=false "$@"; }

# In a function, so that bash has read the whole script before an edit can change it.
main() {
  base="$(git merge-base HEAD "${1:-origin/main}")" || exit 1
  changed="$({ known diff --name-only --no-renames "$base"
               known ls-files --others --exclude-standard; } | sort -u)"
  if [ -z "$changed" ]; then
    echo "check: nothing changed since $(git rev-parse --short "$base"), nothing was checked"
    exit 1
  fi
  present="$(while IFS= read -r path; do if [ -f "$path" ]; then echo "$path"; fi; done <<<"$changed")"

  host="${JOBPILOT_CHECK_HOST:-}"
  if [ -n "$host" ]; then workers=8; else workers=2; fi
  workers="${JOBPILOT_CHECK_WORKERS:-$workers}" seconds="${JOBPILOT_CHECK_SECONDS:-90}"

  tests="$(uv run --no-project python tools/pick_tests.py <<<"$changed")" || exit 1
  lists="$(printf '%s\n--' "$tests")"
  if grep -q '^frontend/' <<<"$changed"; then
    echo "note: frontend files changed, and this does not check them. Run in frontend/:"
    echo "      npm run check -- --fail-on-warnings && npm run test"
  fi

  style=0
  run_ruff "$(grep '\.py$' <<<"$present")" || style=1

  if [ -z "$host" ]; then
    run_checks "$workers" "$seconds" <<<"$lists"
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
      # The copy removes itself, so that an interrupted check leaves nothing behind.
      ssh "$host" "cd '$copy' && export PATH=\"\$HOME/.local/bin:\$PATH\" && bash tools/check.sh --run $workers $seconds
        status=\$?; cd && rm -rf -- '$copy'; exit \$status" <<<"$lists"
    status=$?
  fi
  [ $style -eq 0 ] || { echo "check: ruff found new problems, listed above"; status=1; }

  if [ $status -eq 0 ]; then echo "check: what ran passed, in ${SECONDS}s (tests left to CI are counted above)"
  else echo "check: FAILED in ${SECONDS}s"; fi
  exit $status
}

main "$@"
