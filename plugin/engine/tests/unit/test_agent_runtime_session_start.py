"""The session-start wait of `scoutctl agent-runtime exec` (scout.agent_runtimes.exec, 2026-12-01).

A CLI that hangs before it starts a session is stopped after ``SCOUT_SESSION_START_TIMEOUT_S`` of awake
time (exit 75), so the retry wrapper's next attempt still fits in the run's window. It never stops an
attempt it can't judge.
"""

from __future__ import annotations

import os
import re
import signal
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.agent_runtimes import exec as rt_exec
from scout.agent_runtimes.base import Launch, RunRequest
from scout.agent_runtimes.claude_code import ClaudeCode
from tests._agent_runtimes import DummyRuntime

_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name))


@pytest.fixture(autouse=True)
def _keep_the_workers_signals() -> Iterator[None]:
    saved = {sig: signal.getsignal(sig) for sig in _SIGNALS}
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


def _script(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "cli.sh"
    script.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return script


def _gone(pid: int) -> bool:
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def test_a_cli_that_hangs_without_starting_a_session_is_stopped(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    pidfile = tmp_path / "child.pid"
    script = _script(tmp_path, f"sleep 300 &\necho $! > {pidfile}\nwait\n")
    asked: list[float] = []

    def never(since: float) -> bool:
        asked.append(since)
        return False

    t0 = time.monotonic()
    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        dict(os.environ),
        timeout_s=None,
        runtime_name="Claude Code",
        grace_s=2,
        poll_s=0.2,
        start_timeout_s=1,
        session_started=never,
    )

    assert code == rt_exec.START_TIMEOUT_EXIT == 75
    assert time.monotonic() - t0 < 30
    err = capfd.readouterr().err
    assert err.startswith(rt_exec.START_TIMEOUT_BANNER + "Claude Code started no session in 1 s of awake time")
    assert "SCOUT_SESSION_START_TIMEOUT_S" in err
    # The check looks for a transcript from just before the launch on.
    assert asked and abs(asked[0] - time.time()) < 60
    assert _gone(int(pidfile.read_text())), "the CLI's own child outlived the stop"


@pytest.mark.parametrize("answer", [True, None], ids=["a-session-started", "cannot-tell"])
def test_a_started_or_unknowable_session_is_left_alone(tmp_path: Path, answer: bool | None) -> None:
    """Asked once, at the deadline; after a yes or a don't-know the attempt runs to its own end."""
    script = _script(tmp_path, "sleep 3\nexit 5\n")
    asked: list[float] = []

    def probe(since: float) -> bool | None:
        asked.append(since)
        return answer

    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        dict(os.environ),
        timeout_s=None,
        runtime_name="Q",
        poll_s=0.1,
        start_timeout_s=1,
        session_started=probe,
    )

    assert code == 5
    assert len(asked) == 1


def test_an_attempt_that_ends_before_the_wait_is_never_asked_about(tmp_path: Path) -> None:
    script = _script(tmp_path, "exit 1\n")

    def probe(since: float) -> bool:
        raise AssertionError("not asked")

    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        dict(os.environ),
        timeout_s=None,
        runtime_name="Q",
        start_timeout_s=60,
        session_started=probe,
    )

    assert code == 1


def test_time_asleep_doesnt_count_towards_the_wait(tmp_path: Path) -> None:
    """The awake clock stands still (the host slept): the wait never runs out, whatever the wall clock says."""
    script = _script(tmp_path, "sleep 1\nexit 5\n")
    wall = iter(range(0, 10**9, 3600))

    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        dict(os.environ),
        timeout_s=None,
        runtime_name="Q",
        awake_now=lambda: ("awake", 1000),
        wall_now=lambda: float(next(wall)),
        poll_s=0.05,
        start_timeout_s=60,
        session_started=lambda since: False,
    )

    assert code == 5


def test_the_run_timeout_still_ends_a_run_whose_session_started(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    """Both limits on: the start wait stands down once a session exists, and the run timeout is the one that fires."""
    script = _script(tmp_path, "sleep 30\n")
    env = {**os.environ, "SCOUT_RUN_AWAKE_STARTED": "awake 1000"}
    ticks = iter(range(1000, 10**6, 20))

    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        env,
        timeout_s=120,
        runtime_name="Q",
        awake_now=lambda: ("awake", next(ticks)),
        poll_s=0.05,
        grace_s=2,
        start_timeout_s=30,
        session_started=lambda since: True,
    )

    assert code == rt_exec.TIMEOUT_EXIT
    assert "=== Scout run timeout: " in capfd.readouterr().err


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, 300),
        ("", 300),
        ("45", 45),
        ("0", None),
        ("off", None),
        ("OFF", None),
        ("soon", 300),
        ("-5", 300),
        ("1.5", 300),
        ("²", 300),
    ],
)
def test_the_wait_comes_from_the_runners_environment(raw: str | None, expected: int | None) -> None:
    env = {} if raw is None else {rt_exec.START_TIMEOUT_ENV: raw}

    assert rt_exec.start_timeout_from(env) == expected


# -- what Claude Code's adapter can tell --------------------------------------------------------------------------


@pytest.fixture
def claude_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return home


def _transcripts(home: Path, vault: Path) -> Path:
    folder = home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(vault))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def test_claude_code_reads_a_session_start_from_the_vaults_transcripts(tmp_path: Path, claude_home: Path) -> None:
    vault = tmp_path / "Scout"
    vault.mkdir()
    adapter = ClaudeCode()
    now = time.time()

    assert adapter.session_started(vault, now) is None, "no transcript folder yet: nothing can be told"

    folder = _transcripts(claude_home, vault)
    earlier = folder / "earlier.jsonl"
    earlier.write_text("{}\n", encoding="utf-8")
    os.utime(earlier, (now - 3600, now - 3600))
    assert adapter.session_started(vault, now) is False

    (folder / "this-run.jsonl").write_text("{}\n", encoding="utf-8")
    assert adapter.session_started(vault, now - 2) is True


def test_exec_watches_only_what_it_can_judge(tmp_path: Path, claude_home: Path) -> None:
    vault = tmp_path / "Scout"
    vault.mkdir()

    assert rt_exec.start_probe(DummyRuntime(), vault) is None, "an adapter without session_started"
    assert rt_exec.start_probe(ClaudeCode(), vault) is None, "no transcript folder for this vault yet"

    _transcripts(claude_home, vault)
    probe = rt_exec.start_probe(ClaudeCode(), vault)
    assert probe is not None and probe(time.time()) is False


def test_a_probe_that_raises_is_a_dont_know(tmp_path: Path) -> None:
    class Broken(DummyRuntime):
        def session_started(self, vault: Path, since: float) -> bool:
            raise OSError("unreadable")

    assert rt_exec.start_probe(Broken(), tmp_path) is None


def _request(vault: Path, binary: Path) -> RunRequest:
    return rt_exec.build_request(
        vault=vault, model="sonnet", budget_cap="2.50", run_name="scout-x-1", prompt="go", binary=binary, env={}
    )


def test_claude_code_execs_as_before_when_nothing_can_be_watched(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vault with no transcript folder, or the wait turned off: the wrapper's child is the CLI itself."""
    vault = tmp_path / "Scout"
    vault.mkdir()
    binary = _script(tmp_path, "exit 0\n")
    execd: list[str] = []

    def fake_exec(launch: Launch, env: dict[str, str]) -> None:
        execd.append(launch.argv[0])
        raise RuntimeError("execd")

    monkeypatch.setattr(rt_exec, "exec_launch", fake_exec)
    monkeypatch.setattr(rt_exec, "run_with_timeout", lambda *a, **k: pytest.fail("stayed as the parent"))

    with pytest.raises(RuntimeError, match="execd"):
        rt_exec.run(ClaudeCode(), _request(vault, binary), env={"HOME": str(claude_home)})
    _transcripts(claude_home, vault)
    with pytest.raises(RuntimeError, match="execd"):
        rt_exec.run(
            ClaudeCode(), _request(vault, binary), env={"HOME": str(claude_home), rt_exec.START_TIMEOUT_ENV: "off"}
        )
    assert execd == [str(binary), str(binary)]


def test_claude_code_runs_under_the_wait_once_the_vault_has_transcripts(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "Scout"
    vault.mkdir()
    _transcripts(claude_home, vault)
    binary = _script(tmp_path, "exit 0\n")
    seen: dict[str, object] = {}

    def fake_run(launch: Launch, env: dict[str, str], **kwargs: object) -> int:
        seen.update(kwargs, argv0=launch.argv[0])
        return 0

    monkeypatch.setattr(rt_exec, "run_with_timeout", fake_run)

    code = rt_exec.run(
        ClaudeCode(), _request(vault, binary), env={"HOME": str(claude_home), rt_exec.START_TIMEOUT_ENV: "45"}
    )

    assert code == 0
    assert seen["timeout_s"] is None and seen["start_timeout_s"] == 45 and callable(seen["session_started"])
    assert seen["argv0"] == str(binary)
