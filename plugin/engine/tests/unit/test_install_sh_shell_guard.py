"""install.sh stops with a clear message when a non-Bash shell runs it (#1103).

The README's one-liner pipes the installer into a shell; on Linux `sh` is often dash, which
used to die on Bash-only syntax partway through instead of saying what to do.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[4]
INSTALL_SH = REPO / "install.sh"


@pytest.mark.skipif(shutil.which("dash") is None, reason="dash is not installed")
def test_dash_reports_bash_invocation_before_parsing_bash_syntax() -> None:
    result = subprocess.run(["dash", str(INSTALL_SH)], text=True, capture_output=True, cwd=REPO)
    assert result.returncode == 1
    assert "run this installer with bash:" in result.stderr
    assert "Syntax error" not in result.stderr
