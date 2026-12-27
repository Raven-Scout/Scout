#!/usr/bin/env bash
# Build a demo vault full of invented data, for screenshots, recordings and looking around the app.
#
#   docs/demo/build-demo-vault.sh [DEST]      (default: a new temporary directory)
#
# It is small and complete enough to click through: three people, four projects, two recurring
# meetings and a kickoff with their notes, a day of action items, and one source conflict recorded
# the way Scout records one (a [contradicted] note and a review-queue entry). Dates are relative to
# the day you build it. plugin/engine/tests/eval/harness/demo.py builds it from the eval fixture
# ("Alex Example", example-org, made-up tickets) plus the notes in docs/demo/vault/.
#
# Every proper noun in docs/demo/vault/ must appear in the eval allowlist
# (plugin/engine/tests/unit/test_demo_vault_scrub.py), so a real name can't reach a public
# screenshot, and the engine must read the built vault without errors
# (plugin/engine/tests/unit/test_demo_vault_reads.py).
#
# The build schedules nothing and touches nothing outside DEST. Absolute paths that the install
# writes into the runners and brain files are rewritten to /Users/alex, so they can't leak the
# builder's home directory into a screenshot. That also means the demo vault is for looking at,
# not for running.
#
# To open it in the app, use a Debug build (bundle id com.scout.Scout.dev, separate from
# the installed Scout.app's settings):
#
#   defaults write com.scout.Scout.dev scoutDataDir "$DEST"
#   # ...and afterwards:
#   defaults delete com.scout.Scout.dev scoutDataDir
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${SCOUT_PYTHON:-}"
for venv in "$REPO/plugin/engine/.venv" "$REPO/plugin/.venv"; do
  [[ -n "$PY" || ! -x "$venv/bin/python" ]] || PY="$venv/bin/python"
done
[[ -x "$PY" ]] || { echo "needs the engine virtualenv (uv venv && uv pip install -e '.[dev]' in plugin/engine), or set SCOUT_PYTHON" >&2; exit 1; }

if [[ $# -gt 0 ]]; then
  DEST="$1"
  if [[ -e "$DEST" && -n "$(ls -A "$DEST" 2>/dev/null)" ]]; then
    echo "$DEST is not empty. Pick a new directory, or remove it first." >&2
    exit 1
  fi
  mkdir -p "$DEST"
else
  DEST="$(mktemp -d "${TMPDIR:-/tmp}/scout-demo.XXXXXX")"
fi
DEST="$(cd "$DEST" && pwd -P)"

cd "$REPO/plugin/engine"
"$PY" -m tests.eval.harness.demo "$DEST" >/dev/null

if grep -rIl --exclude-dir=.git -e "$HOME" "$DEST" >/dev/null 2>&1; then
  echo "warning: $HOME still appears in the demo vault; keep those files out of screenshots" >&2
fi
echo "$DEST"
