"""A test that changes how the process takes a stop signal doesn't change it for the tests after it.

`scoutctl progress watch` and `repo lease keepalive` ignore SIGHUP for the rest of their process. Run in a test's own
process they left it ignored, and a later test in the same worker that waits for SIGHUP to stop `scoutctl try` hung.
"""

from __future__ import annotations

import signal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli, run_progress
from tests import _stop_signals


def test_a_command_that_ignores_hang_ups_leaves_no_handler_behind(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(run_progress, "watch", lambda vault, **kw: "gone")
    before = {sig: signal.getsignal(sig) for sig in _stop_signals.STOP_SIGNALS}
    argv = ["progress", "watch", "--vault", str(tmp_path), "--runner-pid", "42", "--log", "/v/x.log"]
    with _stop_signals.restored():
        assert CliRunner().invoke(cli.app, argv).exit_code == 0
        assert signal.getsignal(signal.SIGHUP) is signal.SIG_IGN
    assert {sig: signal.getsignal(sig) for sig in _stop_signals.STOP_SIGNALS} == before


def test_every_test_gets_its_stop_signals_restored(request: pytest.FixtureRequest) -> None:
    assert "_stop_signals_restored" in request.fixturenames
