#!/usr/bin/env bash
# Record the README's replay: one real Scout run, played back with `scoutctl replay`.
#
#   docs/demo/record-replay.sh [RESULT_DIR]
#
# Without an argument it runs the eval harness's replay-demo scenario once: a real Claude Code
# session (a morning consolidation) against the invented demo vault, with every connector
# stubbed. That spends model usage on your own Claude login (about $1); the harness prints its
# plan and waits for Enter first. With RESULT_DIR (a .eval-results/replay-demo-… directory) it
# reuses that run and starts no session.
#
# It then writes
#   docs/demo/replay/replay-demo.jsonl   the run's replay events (what the run did, nothing added)
#   docs/assets/scout-replay.svg         the same events as a looping animated SVG
# and test_replay_demo.py checks both: the events name no real person or org, and the SVG is
# exactly what the renderer makes from the events. `scoutctl replay play` shows a recording's text only
# when it is this demo, known by its sha256 (DEMO_SHA256 in plugin/engine/scout/replay/saved.py), so a
# new recording needs its new hash there: the script prints it.
#
# Read the events before committing them: the replay shows whatever the run did, including what
# it got wrong. Never retake a run just to make the replay look better.
#
# This script runs no release step (never release.sh, release-app.sh or release-plugin.sh).
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ENGINE="$REPO/plugin/engine"
PY="${SCOUT_PYTHON:-$ENGINE/.venv/bin/python}"
[[ -x "$PY" ]] || { echo "needs the engine virtualenv at $PY (uv venv && uv pip install -e '.[dev]' in plugin/engine), or set SCOUT_PYTHON" >&2; exit 1; }

if [[ $# -gt 0 ]]; then
  RESULT="$(cd "$1" && pwd)"
else
  "$REPO/plugin/scripts/eval.sh" run replay-demo --reps 1
  RESULT="$(ls -dt "$REPO"/.eval-results/replay-demo-* | head -1)"
fi
[[ -f "$RESULT/stream.jsonl" && -d "$RESULT/vault" ]] || { echo "$RESULT is not an eval result directory" >&2; exit 1; }

EVENTS="$REPO/docs/demo/replay/replay-demo.jsonl"
SVG="$REPO/docs/assets/scout-replay.svg"
cd "$ENGINE"
PYTHONPATH="$ENGINE" "$PY" -m scout replay record --eval-result "$RESULT" -o "$EVENTS" --force
PYTHONPATH="$ENGINE" "$PY" -c 'import sys; from pathlib import Path; from scout.replay.events import read_events
from scout.replay.render import to_svg
Path(sys.argv[2]).write_text(to_svg(read_events(Path(sys.argv[1]))), encoding="utf-8")' "$EVENTS" "$SVG"
echo "DEMO_SHA256 = \"$(shasum -a 256 "$EVENTS" | cut -d" " -f1)\""
