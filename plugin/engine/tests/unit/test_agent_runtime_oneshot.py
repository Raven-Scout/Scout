"""``oneshot.run_group``: one short call to an agent CLI outside a run, in a process group of its own (#904 review).

Every CLI here is a shell stand-in; nothing real starts.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from scout.agent_runtimes import oneshot

ENV = {"PATH": "/usr/bin:/bin"}
# The CLI waits for its child to have written its pid before it goes on, so the group isn't killed first.
_WAIT = "while [ ! -s {0} ]; do sleep 0.01; done"


def _script(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "cli"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def _gone(pid: int, within_s: float = 5.0) -> bool:
    """Whether ``pid`` is gone (killed, and reaped by whoever its parent is now)."""
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_it_returns_the_exit_code_and_the_output(tmp_path: Path) -> None:
    cli = _script(tmp_path, "echo out; echo err >&2; [ -t 0 ] && echo tty; pwd; exit 3")
    res = oneshot.run_group([str(cli)], env=ENV, cwd=tmp_path, timeout_s=10)
    assert res.returncode == 3
    assert res.output.splitlines() == ["out", "err", str(tmp_path.resolve())]  # stdin is closed, never a tty


def test_a_child_left_holding_stdout_doesnt_hold_the_call(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    cli = _script(tmp_path, f"sh -c 'echo $$ > {pid_file}; exec sleep 60' &\n{_WAIT.format(pid_file)}\necho done")
    t0 = time.monotonic()
    res = oneshot.run_group([str(cli)], env=ENV, cwd=tmp_path, timeout_s=30)
    assert res == oneshot.Result(0, "done\n") and time.monotonic() - t0 < 10
    assert _gone(int(pid_file.read_text()))  # the whole group is killed after the CLI exits


def test_a_hanging_cli_and_its_children_are_killed_at_the_timeout(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    cli = _script(
        tmp_path,
        f"sh -c 'echo $$ > {pid_file}; exec sleep 600' &\n{_WAIT.format(pid_file)}\necho waiting\nexec sleep 600",
    )
    t0 = time.monotonic()
    res = oneshot.run_group([str(cli)], env=ENV, cwd=tmp_path, timeout_s=3)
    assert res.returncode is None and res.output == "waiting\n"
    assert time.monotonic() - t0 < 60  # the 3 s timeout, not the CLI's 600 s (about 3 s on a dev Mac)
    assert _gone(int(pid_file.read_text()))


def test_only_the_tail_of_a_long_output_is_kept(tmp_path: Path) -> None:
    cli = _script(tmp_path, "head -c 200000 /dev/zero | tr '\\0' a; echo; echo last")
    res = oneshot.run_group([str(cli)], env=ENV, cwd=tmp_path, timeout_s=10)
    assert len(res.output.encode()) == oneshot.OUTPUT_TAIL and res.output.endswith("a\nlast\n")


def test_a_cli_that_cant_start_raises(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        oneshot.run_group([str(tmp_path / "nope")], env=ENV, cwd=tmp_path, timeout_s=1)


def test_its_environment_is_only_the_one_given(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_SECRET", "x")
    cli = _script(tmp_path, "env")
    res = oneshot.run_group([str(cli)], env={"PATH": "/usr/bin:/bin", "HOME": "/h"}, cwd=tmp_path, timeout_s=10)
    names = {line.split("=", 1)[0] for line in res.output.splitlines()}
    assert "SOME_SECRET" not in names and "HOME" in names
