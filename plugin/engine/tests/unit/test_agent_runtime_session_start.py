"""The session-start watch of `scoutctl agent-runtime exec` (scout.agent_runtimes.exec, 2026-12-01).

For a runtime that can tell whether a session has started, exec stays as the CLI's parent and watches each
attempt. By default it only records (review of #875); with the stop turned on, an attempt that starts no
session within the wait is stopped (exit 75) so the retry wrapper's next attempt fits in the run's window.
It never judges an attempt it can't see.

The awake clock is injected wherever a test depends on the wait running out: the real one ticks in whole
seconds, so a "1 s" wait can be over after a fraction of one.
"""

from __future__ import annotations

import os
import re
import signal
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from scout.agent_runtimes import exec as rt_exec
from scout.agent_runtimes.base import Launch, RunRequest
from scout.agent_runtimes.claude_code import ClaudeCode
from tests._agent_runtimes import DummyRuntime

_SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGINT", "SIGHUP") if hasattr(signal, name))
WAIT = 60


@pytest.fixture(autouse=True)
def _keep_the_workers_signals() -> Iterator[None]:
    saved = {sig: signal.getsignal(sig) for sig in _SIGNALS}
    yield
    for sig, handler in saved.items():
        signal.signal(sig, handler)


class Clock:
    """An awake clock the test moves."""

    def __init__(self) -> None:
        self.t = 1000

    def __call__(self) -> tuple[str, int]:
        return "awake", self.t


def _script(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "cli.sh"
    script.write_text("#!/bin/bash\n" + body, encoding="utf-8")
    script.chmod(0o755)
    return script


def _hang(tmp_path: Path) -> tuple[Path, Path, Path]:
    """A CLI that says it is up (``ready`` holds its child's PID) and then hangs until ``release`` exists."""
    ready, release = tmp_path / "ready", tmp_path / "release"
    body = (
        f'sleep 300 &\necho $! > "{ready}.tmp" && mv "{ready}.tmp" "{ready}"\n'
        f'while [ ! -e "{release}" ]; do sleep 0.1; done\nkill "$(cat "{ready}")"\nexit 5\n'
    )
    return _script(tmp_path, body), ready, release


def _gone(pid: int) -> bool:
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def _watch(script: Path, probe: Callable[[float], bool | None], clock: Clock, **kwargs: object) -> int:
    return rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        dict(os.environ),
        timeout_s=None,
        runtime_name="Claude Code",
        grace_s=2,
        poll_s=0.05,
        awake_now=clock,
        start_timeout_s=WAIT,
        session_started=probe,
        **kwargs,  # type: ignore[arg-type]
    )


# -- record-only, the default -------------------------------------------------------------------------------------


def test_an_attempt_that_starts_no_session_is_recorded_and_left_running(
    tmp_path: Path, capfd: pytest.CaptureFixture
) -> None:
    """The default: the log says the attempt would have been stopped, and the attempt runs to its own end."""
    script, ready, release = _hang(tmp_path)
    clock = Clock()

    def never(since: float) -> bool:
        if ready.exists():
            clock.t += WAIT  # the CLI is up and still has no session: let the wait run out
        if clock.t >= 1000 + WAIT * (rt_exec.LATE_WATCH_FACTOR + 1):
            release.touch()
        return False

    code = _watch(script, never, clock)

    assert code == 5
    err = capfd.readouterr().err
    assert err.count(rt_exec.START_WATCH_BANNER) == 1
    assert f"Claude Code started no session in {WAIT} s of awake time — would have stopped this attempt" in err
    assert "record-only" in err and rt_exec.START_TIMEOUT_BANNER not in err


def test_a_session_that_starts_after_the_wait_is_recorded_as_late(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    """After "would have stopped" the watch goes on for a while: a late start is the false alarm to count."""
    script, ready, release = _hang(tmp_path)
    clock = Clock()
    calls = 0

    def late(since: float) -> bool:
        nonlocal calls
        if not ready.exists():
            return False
        calls += 1
        clock.t += WAIT // 2 + 1
        if calls >= 4:
            release.touch()
            return True
        return False

    assert _watch(script, late, clock) == 5

    err = capfd.readouterr().err
    assert "would have stopped this attempt" in err
    assert re.search(r"=== Scout session start: Claude Code wrote a transcript within \d+ s of awake time, after", err)


def test_a_session_that_starts_in_time_is_timed_and_then_nothing_polls(
    tmp_path: Path, capfd: pytest.CaptureFixture
) -> None:
    script, ready, release = _hang(tmp_path)
    clock = Clock()
    asked: list[float] = []

    def started(since: float) -> bool:
        asked.append(since)
        if len(asked) == 1:
            clock.t += 7
            return False
        release.touch()
        return True

    assert _watch(script, started, clock, stop_unstarted=True) == 5

    err = capfd.readouterr().err
    assert "=== Scout session start: Claude Code wrote a transcript within 7 s of awake time ===" in err
    assert rt_exec.START_WATCH_BANNER not in err
    # Asked until the answer is yes: after it exec blocks in a plain wait, with no polling for the rest of the
    # session. Each time it asks about transcripts from just before the launch on.
    assert len(asked) == 2 and asked[0] == asked[1] and abs(asked[0] - time.time()) < 60


def test_an_attempt_that_cannot_be_judged_is_never_stopped(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    """A don't-know at the end of the wait stands the watch down, even with the stop on."""
    script, ready, release = _hang(tmp_path)
    clock = Clock()

    def unknown(since: float) -> None:
        if ready.exists():
            clock.t += WAIT
        if clock.t >= 1000 + 2 * WAIT:
            release.touch()

    assert _watch(script, unknown, clock, stop_unstarted=True) == 5

    err = capfd.readouterr().err
    assert "can't tell whether Claude Code started a session" in err and "not watching this attempt" in err
    assert rt_exec.START_TIMEOUT_BANNER not in err and "would have stopped" not in err


def test_time_asleep_doesnt_count_towards_the_wait(tmp_path: Path) -> None:
    """The awake clock stands still (the host slept): the wait never runs out, whatever the wall clock says."""
    script = _script(tmp_path, "sleep 1\nexit 5\n")
    wall = iter(range(0, 10**9, 3600))

    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        dict(os.environ),
        timeout_s=None,
        runtime_name="Q",
        awake_now=Clock(),
        wall_now=lambda: float(next(wall)),
        poll_s=0.05,
        start_timeout_s=WAIT,
        session_started=lambda since: False,
        stop_unstarted=True,
    )

    assert code == 5


# -- the stop, when it is turned on ---------------------------------------------------------------------------------


def test_with_the_stop_on_a_cli_that_starts_no_session_is_stopped(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    script, ready, _ = _hang(tmp_path)
    clock = Clock()

    def never(since: float) -> bool:
        if ready.exists():
            clock.t += WAIT
        return False

    t0 = time.monotonic()
    code = _watch(script, never, clock, stop_unstarted=True)

    assert code == rt_exec.START_TIMEOUT_EXIT == 75
    assert time.monotonic() - t0 < 30
    err = capfd.readouterr().err
    assert err.startswith(f"{rt_exec.START_TIMEOUT_BANNER}Claude Code started no session in {WAIT} s of awake time")
    assert "SCOUT_SESSION_START_TIMEOUT_S" in err
    assert _gone(int(ready.read_text())), "the CLI's own child outlived the stop"


def test_an_attempt_that_ends_by_itself_keeps_its_exit_code(tmp_path: Path) -> None:
    script = _script(tmp_path, "exit 1\n")

    assert _watch(script, lambda since: False, Clock(), stop_unstarted=True) == 1


def test_the_run_timeout_still_ends_a_run_whose_session_started(tmp_path: Path, capfd: pytest.CaptureFixture) -> None:
    """Both limits on: the watch is over once a session exists, and the run timeout is the one that fires."""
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
        stop_unstarted=True,
    )

    assert code == rt_exec.TIMEOUT_EXIT
    assert "=== Scout run timeout: " in capfd.readouterr().err


# -- signals --------------------------------------------------------------------------------------------------------


def test_a_signal_during_the_watch_reaches_the_cli(tmp_path: Path) -> None:
    """No run timeout, the watch still on: SIGTERM to exec is passed to the CLI, whose exit code comes back."""
    ready = tmp_path / "ready"
    script = _script(tmp_path, f'trap "exit 9" TERM\ntouch "{ready}"\nsleep 300 &\nwait\n')
    sent: list[bool] = []

    def probe(since: float) -> bool:
        if ready.exists() and not sent:
            sent.append(True)
            os.kill(os.getpid(), signal.SIGTERM)
        return False

    assert _watch(script, probe, Clock()) == 9


def test_a_run_started_ignoring_sighup_still_ignores_it(tmp_path: Path) -> None:
    """nohup: exec must not turn an ignored SIGHUP into one it forwards to the CLI (review of #875)."""
    ready = tmp_path / "ready"
    script = _script(tmp_path, f'touch "{ready}"\nsleep 1\nexit 5\n')
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    sent: list[bool] = []

    def probe(since: float) -> bool:
        if ready.exists() and not sent:
            sent.append(True)
            os.kill(os.getpid(), signal.SIGHUP)
        return False

    assert _watch(script, probe, Clock()) == 5
    assert sent and signal.getsignal(signal.SIGHUP) == signal.SIG_IGN


# -- the switches -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "config", "expected"),
    [
        (None, None, 300),
        ("", None, 300),
        ("45", None, 45),
        ("0", None, None),
        # Any spelling of zero is off, never a zero-length wait that fires on the first poll.
        ("00", None, None),
        ("000", 900, None),
        ("off", None, None),
        ("OFF", 900, None),
        ("soon", None, 300),
        ("-5", None, 300),
        ("1.5", None, 300),
        ("²", None, 300),
        # scout-config.yaml, which a run can write: off or longer, never shorter.
        # Off as limits._off reads it: off, 0, none, false.
        (None, "off", None),
        (None, False, None),
        (None, 0, None),
        (None, "0", None),
        (None, "none", None),
        (None, 900, 900),
        (None, "900", 900),
        (None, 30, 300),
        (None, True, 300),
        (None, "soon", 300),
        ("45", 900, 45),
    ],
)
def test_the_wait_comes_from_the_runner_then_the_config(raw: str | None, config: object, expected: int | None) -> None:
    env = {} if raw is None else {rt_exec.START_TIMEOUT_ENV: raw}

    assert rt_exec.start_timeout_from(env, config) == expected


@pytest.mark.parametrize(
    ("env", "stops"),
    [
        ({}, False),
        ({"SCOUT_SESSION_START_ACTION": "stop"}, False),  # a wrapper that wouldn't retry exit 75
        ({"SCOUT_START_TIMEOUT_RETRIED": "1"}, False),
        ({"SCOUT_SESSION_START_ACTION": "record", "SCOUT_START_TIMEOUT_RETRIED": "1"}, False),
        ({"SCOUT_SESSION_START_ACTION": "stop", "SCOUT_START_TIMEOUT_RETRIED": "1"}, True),
    ],
)
def test_the_stop_needs_the_runners_word_and_a_wrapper_that_retries_it(env: dict[str, str], stops: bool) -> None:
    assert rt_exec.stops_unstarted(env) is stops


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


def _old(path: Path, now: float) -> None:
    os.utime(path, (now - 3600, now - 3600))


def test_claude_code_reads_a_session_start_from_the_vaults_transcripts(tmp_path: Path, claude_home: Path) -> None:
    vault = tmp_path / "Scout"
    vault.mkdir()
    adapter = ClaudeCode()
    now = time.time()

    assert adapter.session_started(vault, now) is None, "no transcript folder yet: nothing can be told"

    folder = _transcripts(claude_home, vault)
    earlier = folder / "earlier.jsonl"
    earlier.write_text("{}\n", encoding="utf-8")
    _old(earlier, now)
    assert adapter.session_started(vault, now) is False

    (folder / "this-run.jsonl").write_text("{}\n", encoding="utf-8")
    assert adapter.session_started(vault, now - 2) is True


def test_a_new_transcript_under_another_folder_is_a_dont_know(tmp_path: Path, claude_home: Path) -> None:
    """The vault's path may be spelled differently from the folder Claude Code picked: nothing new in the
    vault's folder proves nothing while another folder has a new transcript."""
    vault = tmp_path / "Scout"
    vault.mkdir()
    now = time.time()
    _old(_transcripts(claude_home, vault), now)
    other = _transcripts(claude_home, tmp_path / "Elsewhere")
    stale = other / "stale.jsonl"
    stale.write_text("{}\n", encoding="utf-8")
    _old(stale, now)
    _old(other, now)
    adapter = ClaudeCode()

    assert adapter.session_started(vault, now - 2) is False, "an old transcript elsewhere changes nothing"

    (other / "new.jsonl").write_text("{}\n", encoding="utf-8")
    assert adapter.session_started(vault, now - 2) is None


def test_a_folder_that_cannot_be_read_is_a_dont_know(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "Scout"
    vault.mkdir()
    _transcripts(claude_home, vault)

    def refuse(path: object) -> None:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr("scout.agent_runtimes.claude_code.os.scandir", refuse)

    assert ClaudeCode().session_started(vault, time.time()) is None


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


def test_a_transcript_that_appears_during_the_wait_ends_the_watch(
    tmp_path: Path, claude_home: Path, capfd: pytest.CaptureFixture
) -> None:
    """The real adapter against a CLI that writes its transcript and carries on: never stopped, stop on or not."""
    vault = tmp_path / "Scout"
    vault.mkdir()
    folder = _transcripts(claude_home, vault)
    release = tmp_path / "release"
    script = _script(
        tmp_path, f'echo "{{}}" > "{folder}/this-run.jsonl"\nwhile [ ! -e "{release}" ]; do sleep 0.1; done\nexit 5\n'
    )
    real = rt_exec.start_probe(ClaudeCode(), vault)
    assert real is not None
    clock = Clock()

    def probe(since: float) -> bool | None:
        answer = real(since)
        if answer:
            release.touch()
        else:
            clock.t += 1
        return answer

    assert _watch(script, probe, clock, stop_unstarted=True) == 5

    err = capfd.readouterr().err
    assert "=== Scout session start: Claude Code wrote a transcript within " in err
    assert rt_exec.START_TIMEOUT_BANNER not in err


def _request(vault: Path, binary: Path) -> RunRequest:
    return rt_exec.build_request(
        vault=vault, model="sonnet", budget_cap="2.50", run_name="scout-x-1", prompt="go", binary=binary, env={}
    )


def test_claude_code_execs_as_before_when_nothing_can_be_watched(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A vault with no transcript folder, or the watch turned off (environment or config): the wrapper's child
    is the CLI itself."""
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
    (vault / "scout-config.yaml").write_text(
        "budget:\n  per_runtime:\n    claude-code:\n      session_start_seconds: off\n", encoding="utf-8"
    )
    with pytest.raises(RuntimeError, match="execd"):
        rt_exec.run(ClaudeCode(), _request(vault, binary), env={"HOME": str(claude_home)})
    assert execd == [str(binary)] * 3


@pytest.mark.parametrize(
    ("extra", "stops"),
    [
        ({}, False),
        ({"SCOUT_SESSION_START_ACTION": "stop"}, False),
        ({"SCOUT_SESSION_START_ACTION": "stop", "SCOUT_START_TIMEOUT_RETRIED": "1"}, True),
    ],
    ids=["record-only-by-default", "an-older-wrapper-is-never-stopped-under", "the-stop-turned-on"],
)
def test_claude_code_runs_under_the_watch_once_the_vault_has_transcripts(
    tmp_path: Path, claude_home: Path, monkeypatch: pytest.MonkeyPatch, extra: dict[str, str], stops: bool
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
    env = {"HOME": str(claude_home), rt_exec.START_TIMEOUT_ENV: "45", **extra}

    code = rt_exec.run(ClaudeCode(), _request(vault, binary), env=env)

    assert code == 0
    assert seen["timeout_s"] is None and seen["start_timeout_s"] == 45 and callable(seen["session_started"])
    assert seen["stop_unstarted"] is stops
    assert seen["argv0"] == str(binary)
