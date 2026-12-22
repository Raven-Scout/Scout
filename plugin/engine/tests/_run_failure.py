"""A stand-in ``scoutctl`` that answers ``run-failure`` with this checkout's engine.

The retry wrapper and the outcome recorder ask the engine why a run failed (#937), so a test that drives either needs
an engine for that one command, and a stand-in for everything else.

The engine keeps the verdict in the owner's state folder, which a run's processes find from the account database, never
from ``$HOME`` or the test override (``hook_paths.account_home``). So each stand-in names the test's own folder in
``$SCOUT_STATE_DIR`` first, the one ``run_failure.store_path()`` gives in the test: without it a test that drives the
wrapper would write the developer's real store.
"""

from __future__ import annotations

import sys
from pathlib import Path

# For the top of a stand-in written in Python (after its ``import os, sys``), or in bash.
PY_STATE_DIR = """os.environ.setdefault("SCOUT_STATE_DIR", os.path.join(os.environ["HOME"], ".local/state/scout"))
"""
SH_STATE_DIR = """export SCOUT_STATE_DIR="${SCOUT_STATE_DIR:-$HOME/.local/state/scout}"
"""
SH_RUN_FAILURE = f"""{SH_STATE_DIR}if [ "$1" = "run-failure" ]; then exec "{sys.executable}" -m scout.cli "$@"; fi
"""


def engine_scoutctl(path: Path, body: str = "") -> Path:
    """``path``, a bash ``scoutctl``: ``run-failure`` by the engine, then ``body``; ``auth refresh-login`` is a
    command this engine doesn't have, and anything else does nothing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "#!/bin/bash\n" + SH_RUN_FAILURE + body + 'if [ "$1 $2" = "auth refresh-login" ]; then exit 2; fi\nexit 0\n',
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path
