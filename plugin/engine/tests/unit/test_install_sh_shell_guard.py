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


@pytest.mark.parametrize("system", ["MINGW64_NT-10.0-26100", "MSYS_NT-10.0-26100", "CYGWIN_NT-10.0-26100"])
def test_bash_on_windows_itself_is_refused_before_the_plugin_is_installed(system: str, tmp_path: Path) -> None:
    called = tmp_path / "claude-was-called"
    for name, body in {"uname": f"echo {system}", "claude": f"touch '{called}'", "uv": "exit 0"}.items():
        (tmp_path / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    result = subprocess.run(
        ["bash", str(INSTALL_SH)],
        text=True,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin"},
        timeout=60,
    )
    assert result.returncode == 1
    assert "WSL 2" in result.stderr and "docs/windows-wsl.md" in result.stderr
    assert not called.exists()
