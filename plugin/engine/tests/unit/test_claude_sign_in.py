"""scout.claude_sign_in and `scoutctl auth sign-in | verify | clear --json` (#894).

`claude` is never run for real: a fake CLI written per test stands in for `claude setup-token`
(it insists on a terminal, as the real one's Ink screens do) and for the headless `claude -p`
check. Every token is an obviously fake value, HOME is a per-test temp dir, and the token store
is the 0600 file under it (the conftest's fake `security` covers the Keychain backend).
"""

from __future__ import annotations

import errno
import json
import os
import signal
import stat
import subprocess
import sys
import textwrap
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import claude_auth
from scout import claude_sign_in as si
from scout.cli import app

FAKE = "sk-ant-oat01-FAKE-TEST-TOKEN-0000000000000000"
OLD = "sk-ant-oat01-FAKE-OLD-TOKEN-11111111111111111"
NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
URL = "https://claude.ai/oauth/authorize?code=true&client_id=fake-client&state=fake-state"

runner = CliRunner()

FAKE_CLAUDE = textwrap.dedent(
    """\
    #!{python}
    import os, sys, time
    mode = os.environ.get("FAKE_CLAUDE_MODE", "ok")
    log = os.environ.get("FAKE_CLAUDE_LOG")
    if log:
        with open(log, "a") as f:
            f.write(repr(sys.argv[1:]) + " api_key=" + str("ANTHROPIC_API_KEY" in os.environ)
                    + " token=" + os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", "-") + "\\n")
    if sys.argv[1:2] == ["-p"]:
        verify = os.environ.get("FAKE_VERIFY", "ok")
        if verify == "ok" and os.environ.get("CLAUDE_CODE_OAUTH_TOKEN") == "{token}":
            if "stream-json" in sys.argv:  # what the check asks for: init, then the result
                import json
                servers = [s for s in os.environ.get("FAKE_SERVERS", "").split(",") if s]
                tools = ["mcp__" + s.replace(" ", "_").replace(".", "_") + "__x" for s in servers]
                listed = [{{"name": s, "status": "connected"}} for s in servers]
                print(json.dumps({{"type": "system", "subtype": "init", "tools": tools, "mcp_servers": listed}}))
                print(json.dumps({{"type": "result", "subtype": "success", "is_error": False, "result": "OK"}}))
            else:
                print("OK")
            sys.exit(0)
        if verify == "network":
            print("Error: connect ECONNREFUSED 127.0.0.1:443", file=sys.stderr); sys.exit(1)
        if verify == "weird":
            print("something else went wrong", file=sys.stderr); sys.exit(7)
        print("Invalid authentication credentials", file=sys.stderr); sys.exit(1)
    assert sys.argv[1:] == ["setup-token"], sys.argv
    if not os.isatty(0):
        print("Raw mode is not supported on the current process.stdin", file=sys.stderr); sys.exit(3)
    out = sys.stdout
    if mode == "query":
        # As Ink does it: raw mode first, then the questions (where the cursor is, what the terminal is),
        # then it reads the answers. In raw mode the terminal doesn't echo what is typed into it. Left
        # cooked, it drew Scout's answers on the screen as `^[[1;1R`, now and then between the token's
        # header and the token (#921).
        import select, tty
        tty.setraw(0)
        out.write("\\x1b[6n\\x1b[c"); out.flush()
        answers = b""
        while not (b"R" in answers and b"c" in answers):  # the last byte of each answer
            if not select.select([0], [], [], 20)[0]:
                out.write("\\r\\nOAuth error: no answer to the terminal queries, got " + repr(answers) + "\\r\\n")
                out.flush(); sys.exit(1)
            answers += os.read(0, 64)
    out.write("\\x1b[?25l\\x1b[2mOpening browser to sign in\\u2026\\x1b[22m\\r\\n"); out.flush()
    if mode == "hang":
        time.sleep(60)
    out.write("Browser didn't open? Use the URL below to sign in\\r\\n")
    out.write("\\x1b]8;;{url}\\x07{url}\\x1b]8;;\\x07\\r\\n")
    out.write("Paste code here if prompted > "); out.flush()
    if mode == "code":
        import termios, tty
        line = sys.stdin.readline().strip()
        if line != "FAKE-CODE":
            print("\\r\\nOAuth error: wrong code " + line); sys.exit(1)
    if mode == "declined":
        out.write("\\r\\n\\x1b[31mOAuth error: access denied by the user\\x1b[39m\\r\\n"); sys.exit(1)
    out.write("\\r\\n\\x1b[32m\\u2713\\x1b[39m Long-lived authentication token created\\r\\n")
    if mode == "no_token":
        sys.exit(0)
    out.write("Your OAuth token (valid for 1 year):\\r\\n")
    out.write("\\x1b[33m{token}\\x1b[39m\\r\\n")
    out.write("\\x1b[2mStore this token securely. You won't be able to see it again.\\x1b[22m\\r\\n")
    out.flush()
    if mode == "linger":
        for fd in (0, 1, 2):
            os.close(fd)
        time.sleep(60)
    if mode == "leftover":  # leaves a child in its group writing to the terminal for ever
        child = os.fork()
        if child == 0:
            while True:
                os.write(1, b"."); time.sleep(0.1)
        with open(os.environ["FAKE_CLAUDE_CHILD"], "w") as f:
            f.write(str(child))
    sys.exit(0)
    """
)


@pytest.fixture(autouse=True)
def _file_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    return h


@pytest.fixture
def claude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "bin" / "claude"
    path.parent.mkdir()
    path.write_text(FAKE_CLAUDE.format(python=sys.executable, token=FAKE, url=URL), encoding="utf-8")
    path.chmod(0o755)
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "claude.log"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "fake-api-key-not-real")
    return path


def _store(home: Path) -> claude_auth.FileTokenStore:
    return claude_auth.FileTokenStore(home / ".config" / "scout" / claude_auth.TOKEN_FILENAME)


def _run(store: claude_auth.TokenStore, claude: Path, **kw) -> tuple[si.SignInResult, list[si.SignInEvent]]:
    events: list[si.SignInEvent] = []
    result = si.sign_in(store, claude_bin=str(claude), on_event=events.append, now=NOW, **kw)
    return result, events


# --- reading the screen ------------------------------------------------------------------


def test_find_token_reads_the_success_screen_through_escapes() -> None:
    raw = (
        "\x1b[2K\x1b[1G✓ Long-lived authentication token created\r\n"
        f"Your OAuth token (valid for 1 year):\r\n\x1b[33m{FAKE}\x1b[39m\r\n"
    )
    assert si.find_token(raw) == FAKE


def test_find_token_takes_the_last_redraw() -> None:
    other = "sk-ant-oat01-FAKE-EARLIER-DRAW-22222222222222"
    assert si.find_token(f"{other}\r\nYour OAuth token (valid for 1 year):\r\n{FAKE}\r\n") == FAKE


def test_find_token_falls_back_to_the_line_after_the_header() -> None:
    novel = "xq-new-shape-FAKE-TOKEN-" + "3" * 70
    assert si.find_token(f"Your OAuth token (valid for 1 year):\r\n\r\n{novel}\r\nStore this token securely.") == novel


def test_find_token_none_when_nothing_after_the_header_is_a_token() -> None:
    assert si.find_token("Your OAuth token (valid for 1 year):\r\nnot a token\r\n\r\n") is None


def test_find_token_none_without_a_token() -> None:
    assert si.find_token("Opening browser to sign in…\r\nOAuth error: access denied\r\n") is None


def test_find_sign_in_url_only_trusts_claude_hosts() -> None:
    assert si.find_sign_in_url(f"\x1b]8;;{URL}\x07{URL}\x1b]8;;\x07") == URL
    assert si.find_sign_in_url("https://evil.example/oauth/authorize?x=1") is None
    assert si.find_sign_in_url("https://claude.ai/settings") is None


# Addresses whose text ends in a trusted host but whose real host is someone else's (review of #901).
LOOKALIKE_URLS = [
    "https://evil.example#.claude.ai/oauth/authorize",
    "https://evil.example?.claude.ai/oauth/authorize",
    "https://evil.example\\.claude.ai/oauth/authorize",
    "https://evil.example%2f.claude.ai/oauth/authorize",
    "https://claude.ai@evil.example/oauth/authorize",
    "https://claude.ai.evil.example/oauth/authorize",
    "http://claude.ai/oauth/authorize",
    "https://user:pw@claude.ai/oauth/authorize",
    "https://:pw@claude.ai/oauth/authorize",
    "https://@claude.ai/oauth/authorize",
    "https://claude.ai:notaport/oauth/authorize",
]


@pytest.mark.parametrize("url", LOOKALIKE_URLS)
def test_lookalike_sign_in_addresses_are_refused(url: str) -> None:
    assert not si.is_sign_in_url(url)
    assert si.find_sign_in_url(f"Browser didn't open? Use the URL below to sign in\r\n{url}\r\n") is None


def test_an_address_that_doesnt_parse_is_refused() -> None:
    assert not si.is_sign_in_url("https://[claude.ai/oauth")


def test_real_sign_in_hosts_pass() -> None:
    for url in (URL, "https://console.anthropic.com/oauth/authorize?x=1", "https://claude.com:443/oauth/x"):
        assert si.is_sign_in_url(url), url


def test_find_token_refuses_a_token_cut_by_a_wrap() -> None:
    long = "sk-ant-oat01-FAKE-" + "7" * 60
    raw = f"Your OAuth token (valid for 1 year):\r\n{long[:40]}\r\n{long[40:]}\r\nStore this token securely."
    assert si.find_token(raw) is None
    assert si.find_token(f"{long[:40]}\r\n{long[40:]}\r\n") is None


def test_find_token_keeps_a_redraw_from_gluing_text_on() -> None:
    raw = f"Your OAuth token (valid for 1 year):\r\n\x1b[33m{FAKE}\x1b[39m\x1b[2K\x1b[1AStore this token securely."
    assert si.find_token(raw) == FAKE
    glued_without_break = f"Your OAuth token (valid for 1 year):\r\n{FAKE}\x1b[2K\x1b[1AStore\r\n"
    assert si.find_token(glued_without_break) == FAKE


def test_find_token_fallback_needs_a_token_shape() -> None:
    for text in ("CLAUDE_CODE_OAUTH_TOKEN", "export CLAUDE_CODE_OAUTH_TOKEN=", "short-but-tokenish-123"):
        assert si.find_token(f"Your OAuth token (valid for 1 year):\r\n{text}\r\n") is None, text


def test_find_token_without_a_header_refuses_two_different_tokens() -> None:
    other = "sk-ant-oat01-FAKE-OTHER-TOKEN-4444444444444444"
    assert si.find_token(f"{FAKE}\r\nsomething\r\n{other}\r\n") is None
    assert si.find_token(f"{FAKE}\r\nredrawn\r\n{FAKE}\r\n") == FAKE


def test_redact_removes_tokens_and_named_secrets() -> None:
    assert si.redact(f"bad {FAKE} here") == "bad <token> here"
    assert si.redact("odd-secret-value", "odd-secret-value") == "<token>"


def test_last_error_line_is_redacted() -> None:
    assert si.last_error_line(f"OAuth error: rejected {FAKE}\r\n") == "OAuth error: rejected <token>"


# --- the whole flow on a real pseudo-terminal ------------------------------------------------


def test_sign_in_runs_on_a_terminal_verifies_then_stores(home: Path, claude: Path, tmp_path: Path) -> None:
    store = _store(home)
    result, events = _run(store, claude)
    assert result.ok and result.reason == "ok", result.message
    assert store.read() == FAKE
    assert result.status.mode == "token" and result.status.created_at == NOW
    kinds = [e.kind for e in events]
    assert kinds[0] == "started" and "code_prompt" in kinds and kinds[-1] == "verifying"
    assert any(e.url == URL for e in events)
    # The check ran with the new token and without the other Anthropic credential.
    log = (tmp_path / "claude.log").read_text(encoding="utf-8").splitlines()
    assert log[0].startswith("['setup-token'] api_key=False token=-")
    assert log[1].startswith("['-p', 'Reply with the single word OK.'") and log[1].endswith(
        f"api_key=False token={FAKE}"
    )
    assert FAKE not in json.dumps([result.to_dict(), *[e.to_dict() for e in events]])


def test_sign_in_types_a_code_from_the_page(home: Path, claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "code")
    r, w = os.pipe()
    os.write(w, b"\n\n  FAKE-CODE  \n")  # blank lines are skipped
    try:
        result, _ = _run(_store(home), claude, code_fd=r)
    finally:
        os.close(r)
        os.close(w)
    assert result.ok, result.message


@pytest.mark.parametrize(
    ("mode", "verify", "reason"),
    [
        ("declined", "ok", "cli_failed"),
        ("no_token", "ok", "no_token"),
        ("ok", "reject", "verify_rejected"),
        ("ok", "network", "verify_failed"),
    ],
)
def test_a_failed_sign_in_keeps_the_previous_token(
    home: Path, claude: Path, monkeypatch: pytest.MonkeyPatch, mode: str, verify: str, reason: str
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    monkeypatch.setenv("FAKE_VERIFY", verify)
    store = _store(home)
    claude_auth.save_token(store, OLD, now=NOW)
    result, _ = _run(store, claude)
    assert not result.ok and result.reason == reason, result.message
    assert store.read() == OLD
    assert FAKE not in json.dumps(result.to_dict())


def test_declined_names_the_clis_error(home: Path, claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "declined")
    result, _ = _run(_store(home), claude)
    assert "access denied by the user" in result.message


def test_sign_in_gives_up_on_the_time_limit_and_stops_the_cli(
    home: Path, claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "hang")
    result, _ = _run(_store(home), claude, timeout=1.5)
    assert not result.ok and result.reason == "timed_out"


def test_terminal_queries_are_answered(home: Path, claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "query")
    result, _ = _run(_store(home), claude)
    assert result.ok, result.message


def test_a_closed_code_pipe_is_left_alone(home: Path, claude: Path) -> None:
    r, w = os.pipe()
    os.close(w)
    try:
        result, _ = _run(_store(home), claude, code_fd=r)
    finally:
        os.close(r)
    assert result.ok, result.message


def test_a_cli_that_prints_its_token_and_lingers_is_ended_once_quiet(
    claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "linger")
    # A short quiet spell, so the run ends in about half a second; the CLI lingers for 60 s, the time limit is
    # 60 s, and the bound sits halfway (dozens of times the run, however loaded the machine).
    monkeypatch.setattr(si, "_SETTLED_SECONDS", 0.3)
    started = time.monotonic()
    code, raw = si.run_setup_token_on_pty(str(claude), on_event=lambda _e: None, timeout=60)
    assert code == 0 and si.find_token(raw) == FAKE
    assert time.monotonic() - started < 30  # ended once quiet, not at the time limit


def _gone(pid: int, within: float = 5.0) -> bool:
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_a_child_left_writing_to_the_terminal_neither_holds_the_run_nor_outlives_it(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "leftover")
    monkeypatch.setenv("FAKE_CLAUDE_CHILD", str(tmp_path / "child.pid"))
    monkeypatch.setattr(si, "_DRAIN_SECONDS", 0.3)  # the child writes for ever: the drain runs to its end
    started = time.monotonic()
    code, raw = si.run_setup_token_on_pty(str(claude), on_event=lambda _e: None)  # the 15-minute limit
    assert time.monotonic() - started < 30  # the drain's end, not the limit's
    assert code == 0 and si.find_token(raw) == FAKE
    child = int((tmp_path / "child.pid").read_text(encoding="utf-8"))
    assert _gone(child), "the child the CLI left behind outlived the sign-in"


def test_the_drain_stops_at_its_limit_even_while_output_keeps_coming() -> None:
    import pty
    import threading

    master, slave = pty.openpty()
    stop = threading.Event()

    def chatter() -> None:
        while not stop.is_set():
            os.write(slave, b".")
            time.sleep(0.05)

    writer = threading.Thread(target=chatter, daemon=True)
    writer.start()
    # On a clock that moves 0.1 s per reading, not the wall clock: the drain reads it once per chunk, so one that
    # stops at `until` reads it at most 6 times however slow the machine is; one that ran on to the 2 s
    # _DRAIN_SECONDS would read it 20 times. The writer is still going when it stops.
    readings: list[float] = []

    def clock() -> float:
        readings.append(0.1 * (len(readings) + 1))
        return readings[-1]

    try:
        si._drain(master, si._Screen(), lambda _e: None, until=0.6, clock=clock)
        assert writer.is_alive()
        assert 1 <= len(readings) <= 6, readings
    finally:
        stop.set()
        writer.join()
        os.close(slave)
        os.close(master)


def test_a_cancel_while_the_cli_runs_stops_it(claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "hang")

    def on_event(ev: si.SignInEvent) -> None:
        raise si.Cancelled

    with pytest.raises(si.Cancelled):
        si.run_setup_token_on_pty(str(claude), on_event=on_event)


def test_what_the_cli_drew_just_before_exiting_is_still_read() -> None:
    """The CLI prints its last lines and exits at once: the loop may see it gone before it sees them
    (the no_token case failed on a macOS runner that way). Scout holds the CLI side open, so they wait."""
    import pty

    master, slave = pty.openpty()
    try:
        os.write(slave, f"Long-lived authentication token created\r\nYour OAuth token:\r\n{FAKE}\r\n".encode())
        screen = si._Screen()
        si._drain(master, screen, lambda _e: None, until=time.monotonic() + si._DRAIN_SECONDS)
    finally:
        os.close(slave)
        os.close(master)
    assert si._SUCCESS_LINE in screen.raw and si.find_token(screen.raw) == FAKE


@pytest.mark.parametrize("mode", ["ok", "no_token"])
def test_a_cli_that_prints_and_exits_at_once_loses_nothing(
    claude: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", mode)
    for _ in range(5):
        code, raw = si.run_setup_token_on_pty(str(claude), on_event=lambda _e: None)
        assert code == 0 and si._SUCCESS_LINE in si.strip_ansi(raw)


def test_stop_kills_a_cli_that_ignores_sigterm() -> None:

    done = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    done.wait()
    assert si._end(done, si._ExitWatch(done.pid)) == 0  # already reaped: its group is left alone
    stubborn = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import signal, sys, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "print('ready', flush=True)\ntime.sleep(60)",
        ],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    assert stubborn.stdout is not None and stubborn.stdout.readline() == b"ready\n"
    watch = si._ExitWatch(stubborn.pid)
    try:
        si._end(stubborn, watch)
    finally:
        watch.close()
    assert stubborn.returncode == -signal.SIGKILL
    stubborn.stdout.close()


def test_end_kills_what_an_exited_cli_left_in_its_group() -> None:
    """The CLI has exited but isn't reaped yet (a cancel during the drain): its group still goes."""
    leader = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import os, time\nchild = os.fork()\nif child == 0:\n    time.sleep(60)\n    os._exit(0)\n"
            "print(child, flush=True)",
        ],
        stdout=subprocess.PIPE,
        start_new_session=True,
    )
    assert leader.stdout is not None
    child = int(leader.stdout.readline())
    watch = si._ExitWatch(leader.pid)
    try:
        end = time.monotonic() + 5
        while not watch.exited() and time.monotonic() < end:
            time.sleep(0.02)
        assert watch.exited() and leader.returncode is None  # exited, not reaped
        assert si._end(leader, watch) == 0
    finally:
        watch.close()
        leader.stdout.close()
    assert _gone(child)


def test_a_cli_reaped_elsewhere_never_gets_its_old_group_signalled(monkeypatch: pytest.MonkeyPatch) -> None:
    """SIGCHLD set to SIG_IGN, or another waiter: its group id may be someone else's by now."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    os.waitpid(proc.pid, 0)  # reaped behind Popen's back
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(si.os, "killpg", lambda pid, sig: killed.append((pid, sig)))
    watch = si._ExitWatch(proc.pid)
    try:
        assert watch.exited() and watch.reaped_elsewhere
        assert si._end(proc, watch) == 0
    finally:
        watch.close()
    assert killed == []


def test_a_cli_that_exits_normally_is_not_reaped_elsewhere() -> None:
    proc = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    watch = si._ExitWatch(proc.pid)
    try:
        end = time.monotonic() + 5
        while not watch.exited() and time.monotonic() < end:
            time.sleep(0.02)
        assert watch.exited() and not watch.reaped_elsewhere
        assert si._end(proc, watch) == 0
    finally:
        watch.close()


def test_a_cancel_while_the_cli_starts_waits_until_scout_can_stop_it(
    claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "hang")
    real_popen = subprocess.Popen
    started: list[subprocess.Popen[bytes]] = []

    def popen(*a: object, **kw: object) -> subprocess.Popen[bytes]:
        proc = real_popen(*a, **kw)  # type: ignore[call-overload]
        started.append(proc)
        os.kill(os.getpid(), signal.SIGTERM)  # the Cancel lands between the fork and the watch
        return proc

    monkeypatch.setattr(si.subprocess, "Popen", popen)
    with pytest.raises(si.Cancelled), si.cancel_on_signals():
        si.run_setup_token_on_pty(str(claude), on_event=lambda _e: None)
    [proc] = started
    assert proc.returncode is not None  # stopped and reaped, not left running


def test_a_cancel_outside_the_hold_still_cancels_at_once() -> None:
    with pytest.raises(si.Cancelled), si.cancel_on_signals():
        with si._cancel_held():
            pass
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)
    assert not si._GATE.holding and not si._GATE.held


def test_a_cli_that_cant_be_reaped_is_its_own_failure(home: Path) -> None:
    with pytest.raises(si.CliStuck):
        si._ended(None)
    assert si._ended(0) == 0

    def stuck(*_a: object, **_k: object) -> tuple[int | None, str]:
        raise si.CliStuck

    result = si.sign_in(_store(home), claude_bin="claude", on_event=lambda _e: None, setup=stuck, now=NOW)
    assert result.reason == "cli_stuck" and "minutes" not in result.message


@pytest.mark.parametrize(
    ("err", "words"),
    [
        (errno.EACCES, "wasn't allowed"),
        (errno.EPERM, "wasn't allowed"),
        (errno.EROFS, "can't write to"),
        (errno.ENOSPC, "is full"),
        (errno.ENOTDIR, "is in the way of the sign-in lock"),
        (errno.EEXIST, "is in the way of the sign-in lock"),
        (errno.EIO, "Try again."),
    ],
)
def test_a_lock_error_is_worded_by_what_went_wrong(err: int, words: str) -> None:
    path = Path("/home/someone/.config/scout") / si.LOCK_FILENAME
    message = si._lock_error_message(path, OSError(err, os.strerror(err)))
    assert words in message and str(path) in message
    if err not in (errno.ENOTDIR, errno.EEXIST):
        assert "in the way" not in message
    assert "owns" not in message  # EPERM is often a locked file or a privacy setting, not ownership


def test_a_folder_in_the_way_of_the_lock_is_the_one_named(tmp_path: Path) -> None:
    blocker = tmp_path / "cfg"
    blocker.write_text("a file where the folder goes", encoding="utf-8")
    with si.sign_in_lock(blocker / "inner" / si.LOCK_FILENAME) as refusal:
        assert refusal is not None and refusal.reason == "lock_failed"
        assert f"Something at {blocker} is in the way" in refusal.message
        assert str(blocker / "inner" / si.LOCK_FILENAME) in refusal.message


def test_a_link_to_nothing_in_the_way_of_the_lock_is_the_one_named(tmp_path: Path) -> None:
    link = tmp_path / "cfg"
    link.symlink_to(tmp_path / "nowhere")
    with si.sign_in_lock(link / si.LOCK_FILENAME) as refusal:
        assert refusal is not None and refusal.reason == "lock_failed"
        assert f"Something at {link} is in the way" in refusal.message
    assert not (tmp_path / "nowhere").exists()


def test_a_cli_started_without_an_exit_watch_is_still_stopped(
    claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """select.kqueue() can fail (EMFILE, ENOMEM) after the CLI has started: it must not keep running."""
    stand_in = tmp_path / "bin" / "sleepy-claude"
    stand_in.write_text("#!/bin/sh\nexec sleep 30\n", encoding="utf-8")
    stand_in.chmod(0o755)
    real_popen = subprocess.Popen
    started: list[subprocess.Popen[bytes]] = []

    def popen(*a: object, **kw: object) -> subprocess.Popen[bytes]:
        proc = real_popen(*a, **kw)  # type: ignore[call-overload]
        started.append(proc)
        return proc

    def no_watch(_pid: int) -> si._ExitWatch:
        raise OSError(errno.EMFILE, "Too many open files")

    monkeypatch.setattr(si.subprocess, "Popen", popen)
    monkeypatch.setattr(si, "_ExitWatch", no_watch)
    with pytest.raises(OSError):
        si.run_setup_token_on_pty(str(stand_in), on_event=lambda _e: None)
    [proc] = started
    assert proc.returncode == -signal.SIGKILL


def test_a_signal_held_while_the_start_failed_doesnt_cancel_later(monkeypatch: pytest.MonkeyPatch) -> None:
    with si.cancel_on_signals():
        with pytest.raises(OSError), si._cancel_held():
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(0.2)
            raise OSError(errno.ENOENT, "no such CLI")
        with si._cancel_held():  # a later start is not cancelled by the stale signal
            pass
    with si.cancel_on_signals():
        pass
    assert not si._GATE.held and not si._GATE.holding


def test_a_cli_that_cant_be_reaped_is_ended_once(claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "ok")
    ends: list[int] = []

    def end(proc: subprocess.Popen[bytes], watch: si._ExitWatch) -> int | None:
        ends.append(proc.pid)
        proc.wait()
        return None  # as if it couldn't be reaped

    monkeypatch.setattr(si, "_end", end)
    with pytest.raises(si.CliStuck):
        si.run_setup_token_on_pty(str(claude), on_event=lambda _e: None)
    assert len(ends) == 1


def test_sign_in_without_claude(home: Path, tmp_path: Path) -> None:
    result, _ = _run(_store(home), tmp_path / "no-such-claude")
    assert not result.ok and result.reason == "no_claude"
    assert result.status.mode == "login"


def test_a_cancel_mid_sign_in_changes_nothing(home: Path) -> None:
    def setup(*_a, **_k):
        raise si.Cancelled

    store = _store(home)
    claude_auth.save_token(store, OLD, now=NOW)
    events: list[si.SignInEvent] = []
    result = si.sign_in(store, claude_bin="claude", on_event=events.append, setup=setup, now=NOW)
    assert result.reason == "cancelled" and store.read() == OLD


def test_a_cancel_during_the_check_changes_nothing(home: Path) -> None:
    def verify(*_a, **_k):
        raise si.Cancelled

    store = _store(home)
    result = si.sign_in(
        store,
        claude_bin="claude",
        on_event=lambda _e: None,
        setup=lambda *_a, **_k: (0, f"Your OAuth token (valid for 1 year):\r\n{FAKE}\r\n"),
        verify=verify,
        now=NOW,
    )
    assert result.reason == "cancelled" and store.read() is None


def test_a_stop_signal_during_the_store_doesnt_undo_or_misreport_it(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_save = claude_auth.save_token

    def save_then_signal(store: claude_auth.TokenStore, token: str, **kw: object) -> None:
        os.kill(os.getpid(), signal.SIGTERM)  # the app closed the sheet just as the check passed
        real_save(store, token, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(claude_auth, "save_token", save_then_signal)
    store = _store(home)
    with si.cancel_on_signals():
        result = si.sign_in(
            store,
            claude_bin="claude",
            on_event=lambda _e: None,
            setup=lambda *_a, **_k: (0, f"Your OAuth token (valid for 1 year):\r\n{FAKE}\r\n"),
            verify=lambda *_a, **_k: si.VerifyResult(True, "ok", "fine"),
            now=NOW,
        )
    assert result.ok and result.reason == "ok"
    assert store.read() == FAKE


def test_a_second_stop_signal_still_gets_a_done_result(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_status = claude_auth.status

    def status_then_signal(*a: object, **kw: object) -> claude_auth.AuthStatus:
        os.kill(os.getpid(), signal.SIGTERM)  # a second Cancel while the result is being built
        return real_status(*a, **kw)  # type: ignore[arg-type]

    def setup(*_a: object, **_k: object) -> tuple[int, str]:
        os.kill(os.getpid(), signal.SIGTERM)
        raise AssertionError("the signal should have cancelled")

    monkeypatch.setattr(claude_auth, "status", status_then_signal)
    store = _store(home)
    claude_auth.save_token(store, OLD, now=NOW)
    with si.cancel_on_signals():
        result = si.sign_in(store, claude_bin="claude", on_event=lambda _e: None, setup=setup, now=NOW)
        json.dumps(result.to_dict())  # the done line, still inside the handler's reach
    assert result.reason == "cancelled" and store.read() == OLD


def test_the_sign_in_lock_admits_one_holder(tmp_path: Path) -> None:
    path = tmp_path / "cfg" / si.LOCK_FILENAME
    with si.sign_in_lock(path) as first:
        assert first is None
        with si.sign_in_lock(path) as second:
            assert second is not None and second.reason == "busy"
    with si.sign_in_lock(path) as again:
        assert again is None


@pytest.mark.parametrize("dangling", [False, True])
def test_a_planted_link_at_the_lock_is_refused(tmp_path: Path, dangling: bool) -> None:
    target = tmp_path / "elsewhere"
    if not dangling:
        target.write_text("keep", encoding="utf-8")
    path = tmp_path / "cfg" / si.LOCK_FILENAME
    path.parent.mkdir()
    path.symlink_to(target)
    with si.sign_in_lock(path) as refusal:
        assert refusal is not None and refusal.reason == "lock_failed"
        assert str(path) in refusal.message and "a symlink, not a plain file" in refusal.message
        assert "write through" not in refusal.message
    if dangling:  # O_CREAT through the link would have made the target
        assert not target.exists()
    else:
        assert target.read_text(encoding="utf-8") == "keep"


def test_the_lock_folder_is_made_private(tmp_path: Path) -> None:
    path = tmp_path / "cfg" / si.LOCK_FILENAME
    with si.sign_in_lock(path) as refusal:
        assert refusal is None
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


def test_a_lock_that_cant_be_made_is_reported(tmp_path: Path) -> None:
    blocker = tmp_path / "cfg"
    blocker.write_text("a file where the folder goes", encoding="utf-8")
    with si.sign_in_lock(blocker / si.LOCK_FILENAME) as refusal:
        assert refusal is not None and refusal.reason == "lock_failed"
        assert str(blocker / si.LOCK_FILENAME) in refusal.message


def test_no_core_dumps_while_signing_in() -> None:
    import resource

    before = resource.getrlimit(resource.RLIMIT_CORE)
    with si.no_core_dumps():
        assert resource.getrlimit(resource.RLIMIT_CORE)[0] == 0
    assert resource.getrlimit(resource.RLIMIT_CORE) == before


def test_a_refused_store_is_reported(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a, **_k):
        raise OSError("refused")

    monkeypatch.setattr(claude_auth, "save_token", refuse)
    result = si.sign_in(
        _store(home),
        claude_bin="claude",
        on_event=lambda _e: None,
        setup=lambda *_a, **_k: (0, f"{FAKE}\r\n"),
        verify=lambda *_a, **_k: si.VerifyResult(True, "ok", "fine"),
        now=NOW,
    )
    assert result.reason == "store_failed"


def test_cancel_on_signals_turns_sigterm_into_cancelled() -> None:
    with pytest.raises(si.Cancelled), si.cancel_on_signals():
        os.kill(os.getpid(), signal.SIGTERM)
    assert signal.getsignal(signal.SIGTERM) is not None


# --- the headless check --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("verify", "token", "ok", "reason"),
    [
        ("ok", FAKE, True, "ok"),
        ("reject", FAKE, False, "rejected"),
        ("network", FAKE, False, "network"),
        ("weird", FAKE, False, "failed"),
        ("ok", None, False, "rejected"),
    ],
)
def test_verify_token_reasons(
    claude: Path, monkeypatch: pytest.MonkeyPatch, verify: str, token: str | None, ok: bool, reason: str
) -> None:
    monkeypatch.setenv("FAKE_VERIFY", verify)
    result = si.verify_token(token, claude_bin=str(claude))
    assert (result.ok, result.reason) == (ok, reason)
    assert FAKE not in result.message


def test_verify_token_argv_has_no_tools_servers_or_saved_session() -> None:
    argv = si.verify_argv("claude")
    for flag in ("--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands"):
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert "--bare" not in argv  # --bare never reads an OAuth sign-in
    assert argv[argv.index("--model") + 1] == "haiku"
    assert argv[argv.index("--output-format") + 1] == "stream-json" and "--verbose" in argv
    # Counting claude.ai connectors needs them loadable: --strict-mcp-config hides them too.
    counting = si.verify_argv("claude", count_connectors=True)
    assert "--strict-mcp-config" not in counting
    assert [a for a in argv if a != "--strict-mcp-config"] == counting


def _stream(
    *,
    servers: tuple[str, ...] = (),
    tools: tuple[str, ...] = (),
    text: str = "",
    result: str = "OK",
    is_error: bool = False,
) -> str:
    rows: list[dict] = [
        {
            "type": "system",
            "subtype": "init",
            "tools": list(tools),
            "mcp_servers": [{"name": n, "status": "needs-auth"} for n in servers],
        },
    ]
    if text:
        rows.append({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})
    rows.append({"type": "result", "subtype": "success", "is_error": is_error, "result": result})
    return "\n".join(json.dumps(r) for r in rows) + "\n"


def _answering(stdout: str, code: int = 0, seen: list[list[str]] | None = None):
    def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess[str]:
        if seen is not None:
            seen.append(argv)
        return subprocess.CompletedProcess(argv, code, stdout, "")

    return run


def test_the_token_check_counts_the_claude_ai_connectors_it_is_offered() -> None:
    seen: list[list[str]] = []
    out = _stream(
        servers=("claude.ai Granola", "claude.ai Slack", "local-server"),
        tools=("mcp__claude_ai_Granola__list", "mcp__claude_ai_Slack__read", "mcp__claude_ai_Slack__send", "Read"),
    )
    result = si.verify_token(FAKE, claude_bin="claude", run=_answering(out, seen=seen))
    assert result.ok and result.connectors == si.ClaudeAIConnectors(servers=2, tools=3)
    assert result.connectors.loaded and "loads your claude.ai connectors (2 offered)" in result.connectors.describe()
    assert result.to_dict()["claude_ai_connectors"] == {"loaded": True, "servers": 2, "tools": 3}
    assert "--strict-mcp-config" not in seen[0]


def test_a_token_offered_no_claude_ai_connectors_says_so() -> None:
    result = si.verify_token(FAKE, claude_bin="claude", run=_answering(_stream()))
    assert result.ok and result.connectors == si.ClaudeAIConnectors(servers=0, tools=0)
    assert not result.connectors.loaded
    assert "none of your claude.ai connectors" in result.connectors.describe()


def test_the_login_check_counts_nothing_and_keeps_strict_mcp() -> None:
    seen: list[list[str]] = []
    out = _stream(servers=("claude.ai Granola",))
    result = si.verify_token(None, claude_bin="claude", run=_answering(out, seen=seen))
    assert result.ok and result.connectors is None
    assert result.to_dict()["claude_ai_connectors"] is None
    assert "--strict-mcp-config" in seen[0]


def test_a_stream_json_sign_in_failure_is_read_from_its_messages() -> None:
    out = _stream(text="Not logged in · Please run /login", result="Not logged in · Please run /login", is_error=True)
    result = si.verify_token(FAKE, claude_bin="claude", run=_answering(out, code=1))
    assert (result.ok, result.reason) == (False, "rejected")
    assert result.message == "Not logged in · Please run /login" and result.connectors is None


def test_an_error_result_fails_the_check_even_with_exit_0() -> None:
    result = si.verify_token(FAKE, claude_bin="claude", run=_answering(_stream(result="odd", is_error=True)))
    assert (result.ok, result.reason) == (False, "failed")
    assert result.message == "claude -p exited 0: odd"


def test_read_call_output_tolerates_odd_rows() -> None:
    odd = "\n".join(
        [
            json.dumps({"type": "system", "subtype": "init", "mcp_servers": "x", "tools": None}),
            json.dumps([1, 2]),
            json.dumps({"type": "assistant", "message": "not a dict"}),
            json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": ""}, "x"]}}),
            json.dumps({"type": "result", "is_error": False, "result": 3}),
            json.dumps({"type": "user", "message": {"content": "a row of another kind says nothing"}}),
            "plain text line",
            "",
        ]
    )
    out = si.read_call_output(odd, "stderr line")
    assert out.connectors == si.ClaudeAIConnectors(servers=0, tools=0)
    assert out.lines == ["[1, 2]", "plain text line", "stderr line"] and out.result_error is False


REROUTING_ENV = {
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "CLAUDE_CODE_USE_VERTEX": "1",
    "CLAUDE_CODE_USE_FOUNDRY": "1",
    "CLAUDE_CODE_SKIP_BEDROCK_AUTH": "1",
    "ANTHROPIC_BASE_URL": "https://proxy.invalid",
    "ANTHROPIC_BEDROCK_BASE_URL": "https://proxy.invalid",
    "ANTHROPIC_CUSTOM_HEADERS": "X-Fake: 1",
    "ANTHROPIC_API_KEY": "fake-api-key-not-real",
    "ANTHROPIC_AUTH_TOKEN": "fake-auth-token-not-real",
    "AWS_BEARER_TOKEN_BEDROCK": "fake-bedrock-not-real",
    "CLOUD_ML_REGION": "us-east5",
    "NODE_OPTIONS": "--require /nonexistent/fake.js",
    "NODE_EXTRA_CA_CERTS": "/nonexistent/fake-ca.pem",
    "NODE_TLS_REJECT_UNAUTHORIZED": "0",
    "SSL_CERT_FILE": "/nonexistent/fake-ca.pem",
    "ssl_cert_dir": "/nonexistent/fake-certs",
    "CLAUDE_CODE_SIMPLE": "1",
    "CLAUDE_CODE_PLUGIN_DIRS": "/nonexistent/fake-plugins",
    "CLAUDE_CODE_CLIENT_CERT": "/nonexistent/fake-cert.pem",
    "CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR": "9",
}

# Kept: without them a network that only reaches claude.ai through a proxy can't sign in at all, and
# with every trust variable above dropped a CONNECT proxy only sees TLS.
PROXY_ENV = {
    "HTTPS_PROXY": "http://proxy.invalid:8080",
    "https_proxy": "http://proxy.invalid:8080",
    "HTTP_PROXY": "http://proxy.invalid:8080",
    "ALL_PROXY": "socks5://proxy.invalid:1080",
    "NO_PROXY": "localhost",
}


def test_the_check_and_the_sign_in_drop_every_rerouting_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    for k, v in (REROUTING_ENV | PROXY_ENV).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv(claude_auth.ENV_VAR, OLD)
    monkeypatch.setenv("SCOUT_FAKE_KEEP", "kept")
    seen: dict[str, str] = {}

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        seen.update(kw["env"])  # type: ignore[arg-type]
        return subprocess.CompletedProcess(argv, 0, "OK", "")

    assert si.verify_token(FAKE, claude_bin="claude", run=run).ok
    assert seen[claude_auth.ENV_VAR] == FAKE
    assert seen["SCOUT_FAKE_KEEP"] == "kept" and "PATH" in seen
    for env in (seen, si._pty_env()):
        leaked = sorted(k for k in REROUTING_ENV if k in env)
        assert leaked == [], leaked
        assert {k: env.get(k) for k in PROXY_ENV} == PROXY_ENV
    assert claude_auth.ENV_VAR not in si._pty_env()


def test_the_check_with_a_token_gets_an_empty_private_config_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usual = tmp_path / "usual-config"
    usual.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(usual))
    seen: list[tuple[str, int, list[str]]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        folder = Path(kw["env"]["CLAUDE_CONFIG_DIR"])  # type: ignore[index]
        seen.append((str(folder), stat.S_IMODE(folder.stat().st_mode), sorted(os.listdir(folder))))
        (folder / "written-by-the-check.json").write_text("{}", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "OK", "")

    assert si.verify_token(FAKE, claude_bin="claude", run=run).ok
    [(folder, mode, contents)] = seen
    assert folder != str(usual) and mode == 0o700 and contents == []
    assert not Path(folder).exists()  # removed afterwards
    assert os.listdir(usual) == []


def test_the_check_of_the_login_keeps_the_usual_config_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "usual-config"))
    seen: dict[str, str] = {}

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        seen.update(kw["env"])  # type: ignore[arg-type]
        return subprocess.CompletedProcess(argv, 0, "OK", "")

    assert si.verify_token(None, claude_bin="claude", run=run).ok
    assert seen["CLAUDE_CONFIG_DIR"] == str(tmp_path / "usual-config")


def test_verify_token_timeout_and_missing_cli(tmp_path: Path) -> None:

    def slow(*_a, **_k):
        raise subprocess.TimeoutExpired("claude", 1)

    assert si.verify_token(FAKE, claude_bin="claude", run=slow).reason == "timed_out"
    assert si.verify_token(FAKE, claude_bin=str(tmp_path / "none")).reason == "no_claude"


# --- the CLI -------------------------------------------------------------------------------


def test_cli_sign_in_json_streams_events_and_never_the_token(home: Path, claude: Path) -> None:
    res = runner.invoke(app, ["auth", "sign-in", "--json", "--claude-bin", str(claude)])
    assert res.exit_code == 0, res.output
    assert FAKE not in res.output
    docs = [json.loads(line) for line in res.output.splitlines() if line.strip()]
    assert all(d["schema_version"] == si.SCHEMA_VERSION for d in docs)
    assert docs[0]["event"] == "started" and docs[-1]["event"] == "done" and docs[-1]["ok"] is True
    assert docs[-1]["status"]["mode"] == "token"
    assert _store(home).read() == FAKE


def test_cli_sign_in_exit_codes(home: Path, claude: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FAKE_CLAUDE_MODE", "declined")
    assert runner.invoke(app, ["auth", "sign-in", "--json", "--claude-bin", str(claude)]).exit_code == 1
    missing = runner.invoke(app, ["auth", "sign-in", "--json", "--claude-bin", str(tmp_path / "none")])
    assert missing.exit_code == 2
    assert json.loads(missing.output.splitlines()[-1])["reason"] == "no_claude"


def test_cli_verify_json_uses_the_stored_token(home: Path, claude: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    claude_auth.save_token(_store(home), FAKE, now=NOW)
    res = runner.invoke(app, ["auth", "verify", "--json", "--claude-bin", str(claude)])
    assert res.exit_code == 0, res.output
    doc = json.loads(res.output)
    assert doc["ok"] is True and doc["mode"] == "token" and doc["schema_version"] == si.SCHEMA_VERSION
    assert FAKE not in res.output
    monkeypatch.setenv("FAKE_VERIFY", "reject")
    res = runner.invoke(app, ["auth", "verify", "--json", "--claude-bin", str(claude)])
    assert res.exit_code == 1 and json.loads(res.output)["reason"] == "rejected"


def test_cli_verify_json_without_a_token_checks_the_login(home: Path, claude: Path) -> None:
    res = runner.invoke(app, ["auth", "verify", "--json", "--claude-bin", str(claude)])
    doc = json.loads(res.output)
    assert doc["mode"] == "login" and doc["ok"] is False and res.exit_code == 1


def test_cli_verify_says_whether_the_token_loads_claude_ai_connectors(
    home: Path, claude: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    claude_auth.save_token(_store(home), FAKE, now=NOW)
    doc = json.loads(runner.invoke(app, ["auth", "verify", "--json", "--claude-bin", str(claude)]).output)
    assert doc["claude_ai_connectors"] == {"loaded": False, "servers": 0, "tools": 0}
    res = runner.invoke(app, ["auth", "verify", "--claude-bin", str(claude)])
    assert res.exit_code == 0 and "none of your claude.ai connectors" in res.output
    monkeypatch.setenv("FAKE_SERVERS", "claude.ai Granola")
    res = runner.invoke(app, ["auth", "verify", "--claude-bin", str(claude)])
    assert "loads your claude.ai connectors (1 offered)" in res.output


def test_cli_verify_of_the_login_says_it_didnt_count(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(si, "verify_token", lambda token, **_k: si.VerifyResult(True, "ok", "fine"))
    res = runner.invoke(app, ["auth", "verify", "--claude-bin", "claude"])
    assert res.exit_code == 0 and "claude.ai connectors: not counted" in res.output


def test_cli_sign_in_text_warns_first_and_reports_the_connectors(home: Path, claude: Path) -> None:
    res = runner.invoke(app, ["auth", "sign-in", "--claude-bin", str(claude)])
    assert res.exit_code == 0, res.output
    assert res.output.startswith(claude_auth.CONNECTORS_WARNING)
    assert "none of your claude.ai connectors" in res.output.split(claude_auth.CONNECTORS_WARNING, 1)[1]
    json_out = runner.invoke(app, ["auth", "sign-in", "--json", "--claude-bin", str(claude)]).output
    assert claude_auth.CONNECTORS_WARNING not in json_out  # the app shows its own


def test_cli_clear_json(home: Path) -> None:
    claude_auth.save_token(_store(home), FAKE, now=NOW)
    first = json.loads(runner.invoke(app, ["auth", "clear", "--json"]).output)
    assert first["removed"] is True and first["status"]["mode"] == "login"
    again = json.loads(runner.invoke(app, ["auth", "clear", "--json"]).output)
    assert again["removed"] is False


def test_cli_clear_json_reports_a_refused_removal(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_store: claude_auth.TokenStore) -> bool:
        raise OSError("the keychain is locked")

    monkeypatch.setattr(claude_auth.FileTokenStore, "delete", refuse)
    result = runner.invoke(app, ["auth", "clear", "--json"])
    assert result.exit_code == 2
    doc = json.loads(result.output)
    assert doc["removed"] is False and doc["error"] == "the keychain is locked"
    assert doc["schema_version"] == si.SCHEMA_VERSION


def test_cli_sign_in_and_clear_wait_for_a_sign_in_under_way(home: Path, claude: Path) -> None:
    store = _store(home)
    claude_auth.save_token(store, OLD, now=NOW)
    with si.sign_in_lock(si.lock_path(claude_auth.default_store())) as refusal:
        assert refusal is None
        signing = runner.invoke(app, ["auth", "sign-in", "--json", "--claude-bin", str(claude)], input="")
        assert signing.exit_code == 1
        assert json.loads(signing.output.strip().splitlines()[-1])["reason"] == "busy"
        clearing = runner.invoke(app, ["auth", "clear", "--json"])
        assert clearing.exit_code == 2
        doc = json.loads(clearing.output)
        assert doc["busy"] is True and doc["removed"] is False
        pasting = runner.invoke(app, ["auth", "setup-token", "--stdin"], input=FAKE + "\n")
        assert pasting.exit_code == 2 and si.BUSY_MESSAGE in pasting.output
    assert store.read() == OLD


def test_cli_setup_token_reports_a_lock_it_cant_use(home: Path) -> None:
    lock = si.lock_path(claude_auth.default_store())
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.symlink_to(home / "elsewhere")
    result = runner.invoke(app, ["auth", "setup-token", "--stdin"], input=FAKE + "\n")
    assert result.exit_code == 2 and "a symlink, not a plain file" in result.output
    clearing = runner.invoke(app, ["auth", "clear", "--json"])
    assert clearing.exit_code == 2
    doc = json.loads(clearing.output)
    assert doc["lock_failed"] is True and "busy" not in doc and str(lock) in doc["error"]
    assert not (home / "elsewhere").exists()


def test_cli_clear_json_reports_a_record_it_couldnt_remove(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    claude_auth.save_token(_store(home), FAKE, now=NOW)
    real_unlink = Path.unlink

    def unlink(self: Path, *a: object, **kw: object) -> None:
        if self.name == claude_auth.META_FILENAME:
            raise PermissionError(13, "Permission denied")
        real_unlink(self, *a, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "unlink", unlink)
    result = runner.invoke(app, ["auth", "clear", "--json"])
    assert result.exit_code == 0
    doc = json.loads(result.output)
    assert doc["removed"] is True and doc["status"]["mode"] == "login"
    assert "token was removed" in doc["error"]


def test_tracebacks_never_show_local_variables() -> None:
    assert app.pretty_exceptions_show_locals is False


def test_cli_status_json_is_versioned(home: Path) -> None:
    doc = json.loads(runner.invoke(app, ["auth", "status", "--json"]).output)
    assert doc["schema_version"] == claude_auth.STATUS_SCHEMA_VERSION and doc["mode"] == "login"


def test_only_the_token_check_caps_mcp_server_start() -> None:
    """The token check runs without --strict-mcp-config, so a server an administrator manages could start in it."""
    from scout import claude_sign_in

    assert claude_sign_in._check_env("t", config_dir="/c")["MCP_TIMEOUT"] == claude_sign_in.VERIFY_MCP_TIMEOUT_MS
    assert claude_sign_in._check_env(None).get("MCP_TIMEOUT") == os.environ.get("MCP_TIMEOUT")
