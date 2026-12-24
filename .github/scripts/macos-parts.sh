#!/usr/bin/env bash
# Which parts of the engine's suite plugin-test's macOS leg runs, each as a job
# of its own: parts=["rest","gate"] or parts=["all"], to $GITHUB_OUTPUT.
#
# Two jobs wherever macOS runs the whole suite; the two parts together are every
# test (plugin/engine/tests/_suite_parts.py). One job, `all`, only on a pull
# request that isn't a release's, where macOS runs a subset
# (.github/scripts/macos_pr_tests.py) and a second job would only hold another
# scarce runner. Anything else, whatever the event, gets both parts: a release
# trusts main's push run because nothing in it can be skipped
# (plugin/engine/tests/unit/test_release_script.py).
set -euo pipefail

parts='["rest","gate"]'
if [ "${GITHUB_EVENT_NAME:-}" = pull_request ]; then
  case "${GITHUB_HEAD_REF:-}" in
    release/*) ;;
    *) parts='["all"]' ;;
  esac
fi
echo "parts=$parts" >> "$GITHUB_OUTPUT"
