"""A stand-in ``scoutctl`` that answers ``run-failure`` with this checkout's engine.

The retry wrapper and the outcome recorder ask the engine why a run failed (#937), so a test that drives either needs
an engine for that one command, and a stand-in for everything else.
"""

from __future__ import annotations

import sys
from pathlib import Path

# For the top of a stand-in written in Python (after its ``import os, sys``) or in bash.
PY_RUN_FAILURE = f"""if sys.argv[1:2] == ["run-failure"]:
    os.execv({sys.executable!r}, [{sys.executable!r}, "-m", "scout.cli", *sys.argv[1:]])
"""
SH_RUN_FAILURE = f"""if [ "$1" = "run-failure" ]; then exec "{sys.executable}" -m scout.cli "$@"; fi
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
