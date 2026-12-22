#!/usr/bin/env bash
# Scout agent-behaviour eval harness (docs/superpowers/specs/2026-10-12-eval-harness-design.md).
# A maintainer tool: it runs from a repo checkout with the engine venv at
# plugin/engine/.venv (uv venv && uv pip install -e ".[dev]").
#
#   plugin/scripts/eval.sh build <dest> [--scenario NAME] [--today YYYY-MM-DD]
#   plugin/scripts/eval.sh kb-gate [--max-growth BYTES] [--opus] [--report PATH]   # the KB-writing release gate:
#       ONE consolidation session on your Claude login; exit 0 pass, 1 fail, 2 unscored,
#       3 void (it finished but did nothing; the report's "void" lists the denied calls: rerun). Never in CI.
#   plugin/scripts/eval.sh kb-score <vault> [--max-growth BYTES]   # re-score a kept run; starts no session
#   plugin/scripts/eval.sh validate [SCENARIO …] [--keep DIR]   # build and score each scenario untouched; no session
#   plugin/scripts/eval.sh run|compare|compare-models …   # see --help
#   plugin/scripts/eval.sh baseline record [SCENARIO …] [--many] [--replace]   # sessions on your Claude login:
#       writes plugin/engine/tests/eval/baselines/v<MAJOR>.<MINOR>.json. Never in CI.
#   plugin/scripts/eval.sh baseline compare [--from X --to Y] | list   # starts no session
# The scenarios, --brain-file and re-baselining: plugin/engine/tests/eval/README.md.
set -euo pipefail

ENGINE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../engine" && pwd)"
PLUGIN_ROOT="$(cd "$ENGINE/.." && pwd)"
PYTHON_BIN="${SCOUT_EVAL_PYTHON:-}"
if [ -z "$PYTHON_BIN" ]; then
    if [ -x "$PLUGIN_ROOT/.venv/bin/python" ]; then
        PYTHON_BIN="$PLUGIN_ROOT/.venv/bin/python"
    elif [ -x "$ENGINE/.venv/bin/python" ]; then
        PYTHON_BIN="$ENGINE/.venv/bin/python"
    fi
fi
if [ -z "$PYTHON_BIN" ] || [ ! -x "$PYTHON_BIN" ]; then
    echo "eval.sh: no engine venv found — run scripts/install-venv.sh (or set SCOUT_EVAL_PYTHON)" >&2
    exit 2
fi

PYTHONPATH="$ENGINE${PYTHONPATH:+:$PYTHONPATH}" exec "$PYTHON_BIN" -m tests.eval.harness "$@"
