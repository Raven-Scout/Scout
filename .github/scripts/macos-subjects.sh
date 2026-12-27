#!/usr/bin/env bash
# Which subjects a pull request touches: subjects=release eval (or either one,
# or none), to $GITHUB_OUTPUT, for plugin-test's macOS leg.
#
# Some tests are about one tool of ours and are slow on a Mac: scripts/release.sh,
# and the eval harness. A pull request that doesn't touch the tool runs them on
# both Ubuntu legs only; one that does runs them on macOS too. Which test files
# belong to a subject: SUBJECTS in .github/scripts/macos_pr_tests.py, which must
# name the same ones as this file (tests/unit/test_ci_macos_pr_tests.py).
#
# The answer comes from changed-paths.sh, so anything that isn't a pull request
# touches every subject, and a pull request whose diff can't be read fails here.
# "none" is spelled out: the plugin refuses an empty answer.
#
# Env: what changed-paths.sh reads.
set -euo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
# A change to CI's own scripts or to the suite's conftest.py touches both.
both='\.github/scripts/|\.github/workflows/plugin-test\.yml$|plugin/engine/tests/conftest\.py$'

touched=''
subject() {
  local answer
  answer="$(mktemp)"
  GITHUB_OUTPUT="$answer" "$here/changed-paths.sh" "^($both|$2)"
  if grep -qx 'run=true' "$answer"; then touched="${touched:+$touched }$1"; fi
  rm -f "$answer"
}

# The script, the engine modules it runs, the app's release scripts, and its tests.
subject release 'scripts/release\.sh$|apps/macos/scripts/|plugin/engine/scout/scripts/(versioning|changelog|release_notes|release_ci)\.py$|plugin/engine/tests/unit/(test_release_script|release_harness)\.py$'
# The harness with its scenarios and stubs, its launcher, its tests, and the runner scripts it starts.
subject eval 'plugin/engine/tests/eval/|plugin/scripts/eval\.sh$|plugin/engine/tests/unit/test_eval_|plugin/templates/'

echo "subjects=${touched:-none}"
echo "subjects=${touched:-none}" >> "$GITHUB_OUTPUT"
