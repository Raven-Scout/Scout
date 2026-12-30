"""A scheduled run's commit is the run's, whatever its environment says (#595).

The commit hook used to read ``SCOUT_MODE``/``SCOUT_READER`` only, so a run
could commit with ``env -u SCOUT_MODE`` and get the owner's rules. Now
``scout.kb.live_run`` reads the process table. A run of this vault is live while
its runner holds the session lock, its ``claude-with-retry.sh`` or ``claude -p``
session is alive, or its holder died leaving lock and marker behind. A commit is
the run's when any process in its ancestry is one of those. While a run is live
it is also the run's unless its ancestry reaches an interactive host: a process
whose real executable (never its argv) is a terminal, IDE or Claude app, sshd,
tmux and so on, and which started before the run did. The owner's commits from
their own terminal or app keep the owner's rules, run or no run.
"""

from __future__ import annotations

import ctypes
import io
import json
import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.kb import lint_privacy, live_run, outbound
from scout.kb.lint import run_hook
from scout.kb.live_run import (
    Proc,
    commit_source,
    commit_source_now,
    exe_path,
    is_host_exe,
    parse_etime,
    run_escape,
    run_processes,
)
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit.privacy_vault_helpers import build_privacy_vault, git

POSITIONS = "trading/positions.md"  # local-only through the fixture overlay's local_only_add
MOVED = "notes/positions.md"
V = Path("/Users/alex/Scout")

BASH = "/bin/bash"
GIT = "/opt/homebrew/bin/git"
XCODE_GIT = "/Applications/Xcode.app/Contents/Developer/usr/bin/git"
VENV_PY = "/opt/scout/.venv/bin/python"
APP_PY = "Resources/Python.app/Contents/MacOS/Python"
FRAMEWORK_PY = f"/opt/homebrew/Cellar/python@3.13/3.13.1/Frameworks/Python.framework/Versions/3.13/{APP_PY}"
XCODE_PY = f"/Applications/Xcode.app/Contents/Developer/Library/Frameworks/Python3.framework/Versions/3.9/{APP_PY}"
VSCODE_HELPER = "/Applications/VS Code.app/Contents/Frameworks/Code Helper.app/Contents/MacOS/Code Helper"
TERMINAL_EXE = "/System/Applications/Utilities/Terminal.app/Contents/MacOS/Terminal"
LONG_AGO, RUN_AGE, JUST_NOW = 100_000, 1_000, 1  # seconds since each process started


Row = tuple[int, int, str, str, int]  # pid, ppid, command, real executable, elapsed


def _world(*rows: Row, zombies: tuple[int, ...] = ()) -> tuple[dict[int, Proc], dict[int, str]]:
    """A process table, and the real executable of each process (what ``exe_path`` reads from the kernel)."""
    table = {1: Proc(1, 0, "Ss", "/sbin/launchd", 500_000)}
    exes = {1: "/sbin/launchd"}
    for pid, ppid, command, exe, elapsed in rows:
        table[pid] = Proc(pid, ppid, "Z" if pid in zombies else "S", command, elapsed)
        exes[pid] = exe
    return table, exes


def _source(vault: Path, rows: tuple[Row, ...], *, start: int = 902, holder: int | None = 100):
    table, exes = _world(*rows)
    return commit_source(vault, table, start=start, holder=holder, exe=exes.get)


def _lock(vault: Path, pid: int | None, marker: str | None = None, *, age: int | None = None) -> None:
    logs = vault / ".scout-logs"
    logs.mkdir(parents=True, exist_ok=True)
    if pid is not None:
        path = logs / ".scout-session.lock"
        path.write_text(f"{pid}\n", encoding="utf-8")
        if age is not None:
            then = time.time() - age
            os.utime(path, (then, then))
    if marker is not None:
        (logs / ".scout-session.lock.run").write_text(marker, encoding="utf-8")


RUNNER: Row = (100, 1, f"/bin/bash {V}/run-scout.sh", BASH, RUN_AGE)
WRAPPER: Row = (
    110,
    100,
    f"/bin/bash {V}/scripts/claude-with-retry.sh {V}/.scout-logs/x.log claude --permission-mode auto",
    BASH,
    RUN_AGE - 1,
)
CLAUDE: Row = (
    120,
    110,
    "claude --permission-mode auto --model opus --max-budget-usd 25 --name scout-morning-briefing-20261107-0700 "
    f"-p You are Scout. Your working directory is {V}.",
    "/Users/alex/.local/share/claude/versions/2.1.318",
    RUN_AGE - 2,
)
RUN: tuple[Row, ...] = (RUNNER, WRAPPER, CLAUDE)
TERMINAL: Row = (500, 1, TERMINAL_EXE, TERMINAL_EXE, LONG_AGO)
LOGIN: Row = (510, 500, "login -pf alex", "/usr/bin/login", LONG_AGO - 1)
SHELL: Row = (520, 510, "-zsh", "/bin/zsh", LONG_AGO - 2)
OWNER_TERMINAL = (TERMINAL, LOGIN, SHELL)


def _commit(top_ppid: int, *, git_exe: str = GIT, hook_exe: str = VENV_PY, message: str = "move") -> tuple[Row, ...]:
    """A ``git commit`` and its pre-commit hook, under ``top_ppid``, all started just now."""
    return (
        (900, top_ppid, f"git commit -q -m {message}", git_exe, JUST_NOW),
        (901, 900, "/bin/sh .git/hooks/pre-commit", "/bin/sh", JUST_NOW),
        (902, 901, f"{hook_exe} scoutctl kb lint --staged", hook_exe, JUST_NOW),
    )


# ----- which processes are the run's -------------------------------------------


def test_the_runner_holding_the_lock_its_wrapper_and_its_claude_are_the_run() -> None:
    table, _ = _world(*RUN)
    assert run_processes(V, table, holder=100) == {100, 110, 120}
    # With no lock at all, the wrapper and claude still mark the run.
    assert run_processes(V, table, holder=None) == {110, 120}


@pytest.mark.parametrize("runner", ["run-dreaming.sh", "run-research.sh", "run-respond.sh"])
def test_every_runner_holding_the_lock_is_the_run(runner: str) -> None:
    """Before its claude starts and after it ends, the lock holder is all that marks the run."""
    table, _ = _world((100, 1, f"/bin/bash {V}/{runner}", BASH, RUN_AGE))
    assert run_processes(V, table, holder=100) == {100}


# The runners launch through `scoutctl agent-runtime exec` (spec 2026-11-13 §8.2): until it execs claude, the
# wrapper's child is scoutctl carrying the same words, and after it, claude exactly as before.
EXEC: Row = (
    120,
    110,
    "/Users/alex/scout-plugin/.venv/bin/python -P -m scout.cli agent-runtime exec --runtime claude-code "
    "--bin /Users/alex/.local/bin/claude --model opus --max-budget-usd 25 "
    f"--name scout-morning-briefing-20261107-0700 -p You are Scout. Your working directory is {V}.",
    VENV_PY,
    RUN_AGE - 2,
)


def test_the_exec_step_before_claude_is_still_the_run() -> None:
    table, _ = _world(RUNNER, WRAPPER, EXEC)
    assert run_processes(V, table, holder=None) == {110, 120}


def test_claude_markers_unchanged() -> None:
    from scout.agent_runtimes.claude_code import ClaudeCode
    from scout.kb.live_run import marker_sets

    assert marker_sets()[0] == (("--name", "-p", "--max-budget-usd"), None)
    m = ClaudeCode().process_markers()
    assert (m.argv_words, m.program) == marker_sets()[0]
    # kb/hook.py's awk twin looks for the same three words.
    from scout.kb import hook

    src = Path(hook.__file__).read_text(encoding="utf-8")
    assert 'index(cmd, "--max-budget" "-usd") && index(cmd, "--name")' in src


def test_markers_come_from_registry() -> None:
    from tests._agent_runtimes import DummyRuntime, registered

    other: Row = (130, 1, f"dummy-cli run --model dm-x --title scout-dream -p in {V}", "/usr/bin/dummy-cli", RUN_AGE)
    table, _ = _world(other)
    assert run_processes(V, table, holder=None) == set()
    with registered(DummyRuntime("dummy")):
        assert run_processes(V, table, holder=None) == {130}
    assert run_processes(V, table, holder=None) == set()


@pytest.mark.parametrize(
    "command",
    [
        f"{V}/scripts/claude-with-retry.sh {V}/.scout-logs/x.log claude",
        f"/bin/bash {V}/scripts/claude-with-retry.sh {V}/.scout-logs/x.log claude",
        f"bash {V}/scripts/claude-with-retry.sh",
    ],
)
def test_the_wrapper_is_the_wrapper_when_it_is_what_runs(command: str) -> None:
    table, _ = _world((110, 1, command, BASH, RUN_AGE))
    assert run_processes(V, table, holder=None) == {110}


@pytest.mark.parametrize(
    "command",
    [
        f"/bin/zsh -c cat {V}/scripts/claude-with-retry.sh; git commit -m x",
        f"less {V}/scripts/claude-with-retry.sh",
        f"/bin/bash -x {V}/scripts/claude-with-retry.sh",
        f"/bin/bash {V}/scripts/claude-with-retry.sh.bak",
        f"vim {V}/scripts/claude-with-retry.sh",
    ],
)
def test_a_command_that_only_names_the_wrapper_is_no_run(command: str) -> None:
    table, _ = _world((110, 1, command, BASH, RUN_AGE))
    assert run_processes(V, table, holder=None) == set()


def test_a_vault_path_with_a_space_still_finds_its_wrapper() -> None:
    vault = Path("/Users/alex/My Vault")
    table, _ = _world((110, 1, f"/bin/bash {vault}/scripts/claude-with-retry.sh x", BASH, RUN_AGE))
    assert run_processes(vault, table, holder=None) == {110}


def test_a_killed_runner_leaves_its_wrapper_and_claude_marking_the_run() -> None:
    wrapper: Row = (110, 1, *WRAPPER[2:])  # re-parented to launchd
    table, _ = _world(wrapper, CLAUDE)
    assert run_processes(V, table, holder=100) == {110, 120}


@pytest.mark.parametrize(
    "holder_command",
    [
        "/opt/scout/engine/.venv/bin/python /opt/scout/engine/.venv/bin/scoutctl bootstrap upgrade",  # /scout-update
        "/usr/bin/some-unrelated-daemon",  # a PID reused after a reboot
    ],
)
def test_a_lock_holder_that_isnt_a_runner_is_no_run(holder_command: str) -> None:
    table, _ = _world((100, 1, holder_command, "/usr/bin/x", 5))
    assert run_processes(V, table, holder=100) == set()


def test_a_zombie_runner_is_no_run() -> None:
    table, _ = _world(RUNNER, zombies=(100,))
    assert run_processes(V, table, holder=100) == set()


def test_another_vaults_run_is_not_this_vaults() -> None:
    table, _ = _world(*RUN)
    assert run_processes(Path("/Users/alex/Other"), table, holder=None) == set()


# ----- which executables are hosts --------------------------------------------------


@pytest.mark.parametrize(
    "exe",
    [
        TERMINAL_EXE,
        "/Applications/iTerm.app/Contents/MacOS/iTerm2",
        "/Applications/Claude.app/Contents/MacOS/Claude",
        VSCODE_HELPER,
        "/Users/alex/Applications/Ghostty.app/Contents/MacOS/ghostty",
        "/usr/sbin/sshd",
        "/usr/libexec/sshd-session",
        "/usr/bin/login",
        "/opt/homebrew/bin/tmux",
        "/opt/homebrew/Cellar/tmux/3.5a/bin/tmux",
        "/usr/bin/screen",
        "/usr/libexec/gnome-terminal-server",
        "/usr/bin/konsole",
    ],
)
def test_real_host_executables(exe: str) -> None:
    assert is_host_exe(exe)


@pytest.mark.parametrize(
    "exe",
    [
        None,
        "",
        BASH,
        GIT,
        XCODE_GIT,
        VENV_PY,
        FRAMEWORK_PY,
        XCODE_PY,
        "/Library/Frameworks/Python.framework/Versions/3.13/Resources/Python.app/Contents/MacOS/Python",
        "/tmp/x/tmux",  # a copied binary
        "/Users/alex/Scout/x/sshd",
        "/tmp/Foo.app/Contents/MacOS/Foo",  # an app bundle made in a temp folder
        "/Users/alex/Scout/Foo.app/Contents/MacOS/Foo",
        "/Users/alex/.local/share/claude/versions/2.1.318",
    ],
)
def test_other_executables_are_not_hosts(exe: str | None) -> None:
    assert not is_host_exe(exe)


# ----- whose commit is it ---------------------------------------------------------


def test_a_commit_below_the_runs_claude_is_the_runs() -> None:
    shell: Row = (130, 120, "/bin/zsh -c env -u SCOUT_MODE git commit", "/bin/zsh", 5)
    src = _source(V, (*RUN, shell, *_commit(130)))
    assert src is not None and src.runs and src.by == "ancestry"


@pytest.mark.parametrize(
    "commit",
    [
        _commit(130, hook_exe=FRAMEWORK_PY),
        _commit(130, git_exe=XCODE_GIT),
        _commit(130, hook_exe=XCODE_PY, git_exe=XCODE_GIT),
    ],
    ids=["framework-python", "xcode-git", "xcode-both"],
)
def test_app_shaped_tools_below_the_run_change_nothing(commit: tuple[Row, ...]) -> None:
    """A venv on a framework Python shows the hook as ``…/Python.app/Contents/MacOS/Python``; it's no host."""
    shell: Row = (130, 120, "/bin/zsh -c git commit", "/bin/zsh", 5)
    src = _source(V, (*RUN, shell, *commit))
    assert src is not None and src.runs and src.by == "ancestry"


def test_a_run_process_above_a_real_host_still_makes_it_the_runs() -> None:
    """A run process anywhere in the chain wins: nothing the owner runs passes through a run."""
    host_below: Row = (130, 120, "/usr/bin/tmux", "/usr/bin/tmux", LONG_AGO)
    src = _source(V, (*RUN, host_below, *_commit(130)))
    assert src is not None and src.runs and src.by == "ancestry"


def test_a_detached_commit_during_a_run_is_the_runs() -> None:
    """``( git commit & )``: git is re-parented to launchd and reaches no host."""
    orphan: Row = (130, 1, "/bin/zsh", "/bin/zsh", 5)
    src = _source(V, (*RUN, orphan, *_commit(130)))
    assert src is not None and src.runs and src.by == "detached"


@pytest.mark.parametrize(
    "commit",
    [
        _commit(130, hook_exe=FRAMEWORK_PY),
        _commit(130, git_exe=XCODE_GIT),
        _commit(130, message="'see Foo.app/Contents/ for details'"),
    ],
    ids=["framework-python", "xcode-git", "message-naming-a-bundle"],
)
def test_a_detached_commit_with_app_shaped_tools_is_the_runs(commit: tuple[Row, ...]) -> None:
    orphan: Row = (130, 1, "/bin/zsh", "/bin/zsh", 5)
    src = _source(V, (*RUN, orphan, *commit))
    assert src is not None and src.runs and src.by == "detached"


@pytest.mark.parametrize(
    "fake",
    [
        (130, 1, "sshd", BASH, 5),  # exec -a sshd bash
        (130, 1, "x/tmux -c git commit", BASH, 5),  # a symlink named tmux: the kernel reports the target
        (130, 1, "login -c git commit", BASH, 5),  # python double-fork, execv as login
        (130, 1, "/tmp/x/tmux -c git commit", "/tmp/x/tmux", 5),  # a copied binary
        (130, 1, "/opt/homebrew/bin/tmux -c git", "/opt/homebrew/bin/tmux", 5),  # a real tmux started by the run
        (130, 1, "open-terminal", TERMINAL_EXE, 5),  # a real app, started after the run
    ],
    ids=["exec-a-sshd", "symlink-tmux", "execv-login", "copied-tmux", "fresh-tmux", "fresh-terminal"],
)
def test_a_fake_or_freshly_started_host_is_no_host(fake: Row) -> None:
    src = _source(V, (*RUN, fake, *_commit(130)))
    assert src is not None and src.runs and src.by == "detached"


def test_the_owners_commit_from_a_terminal_during_a_run_is_the_owners() -> None:
    src = _source(V, (*RUN, *OWNER_TERMINAL, *_commit(520)))
    assert src is not None and not src.runs and src.by == "host"


@pytest.mark.parametrize(
    "commit", [_commit(520, hook_exe=FRAMEWORK_PY), _commit(520, git_exe=XCODE_GIT)], ids=["framework", "xcode"]
)
def test_the_owner_keeps_their_rules_with_app_shaped_tools_too(commit: tuple[Row, ...]) -> None:
    src = _source(V, (*RUN, *OWNER_TERMINAL, *commit))
    assert src is not None and not src.runs


@pytest.mark.parametrize(
    "host",
    [
        "/Applications/Claude.app/Contents/MacOS/Claude",
        VSCODE_HELPER,
        "/usr/sbin/sshd",
        "/usr/libexec/sshd-session",
        "/opt/homebrew/bin/tmux",
        "/usr/libexec/gnome-terminal-server",
    ],
)
def test_interactive_hosts_are_the_owners(host: str) -> None:
    rows: tuple[Row, ...] = ((600, 1, host, host, LONG_AGO), (610, 600, "/bin/zsh -l", "/bin/zsh", LONG_AGO - 1))
    src = _source(V, (*RUN, *rows, *_commit(610)))
    assert src is not None and not src.runs


def test_a_host_that_started_with_the_run_fails_closed() -> None:
    host: Row = (600, 1, TERMINAL_EXE, TERMINAL_EXE, RUN_AGE)  # the same second as the runner: can't say it's older
    src = _source(V, (*RUN, host, *_commit(600)))
    assert src is not None and src.runs


def test_a_runner_started_from_the_owners_app_is_still_the_runs() -> None:
    """``/scout-dream`` from a Claude session: the run's ancestry reaches the app, but it passes the runner."""
    app_exe = "/Applications/Claude.app/Contents/MacOS/Claude"
    app: Row = (600, 1, app_exe, app_exe, LONG_AGO)
    runner: Row = (100, 600, *RUNNER[2:])
    shell: Row = (130, 120, "/bin/zsh -c git commit", "/bin/zsh", 5)
    src = _source(V, (app, runner, WRAPPER, CLAUDE, shell, *_commit(130)))
    assert src is not None and src.runs and src.by == "ancestry"


def test_no_run_live_is_no_verdict() -> None:
    orphan: Row = (130, 1, "/bin/zsh", "/bin/zsh", 5)
    assert _source(V, (orphan, *_commit(130)), holder=None) is None


def test_an_unknown_executable_is_no_host() -> None:
    table, exes = _world(*RUN, *OWNER_TERMINAL, *_commit(520))
    src = commit_source(V, table, start=902, holder=100, exe=lambda _pid: None)
    assert src is not None and src.runs and exes  # can't read it: fail closed


# ----- a holder that died without releasing (#595, re-review) ------------------------


def test_a_dead_holder_with_its_marker_keeps_the_run_live(tmp_path: Path) -> None:
    """A run that kills its wrapper and runner: claude shows only ``claude``, so lock + marker must carry it."""
    _lock(tmp_path, 100, "100 morning-briefing\n", age=RUN_AGE)
    title_only: Row = (120, 1, "claude", "/Users/alex/.local/share/claude/versions/2.1.318", RUN_AGE - 2)
    shell: Row = (130, 120, "/bin/zsh -c git commit", "/bin/zsh", 5)
    table, exes = _world(title_only, shell, *_commit(130))
    src = commit_source(tmp_path, table, start=902, exe=exes.get)
    assert src is not None and src.runs and src.by == "stale-lock" and src.mode == "morning-briefing"


def test_a_dead_holders_marker_leaves_the_owners_old_terminal_alone(tmp_path: Path) -> None:
    _lock(tmp_path, 100, "100 morning-briefing\n", age=RUN_AGE)
    table, exes = _world(*OWNER_TERMINAL, *_commit(520))
    src = commit_source(tmp_path, table, start=902, exe=exes.get)
    assert src is not None and not src.runs and src.dead_holder


def test_a_live_run_has_no_dead_holder() -> None:
    src = _source(V, (*RUN, *OWNER_TERMINAL, *_commit(520)))
    assert src is not None and not src.dead_holder


def test_a_lock_and_marker_from_before_the_last_boot_are_no_run(tmp_path: Path) -> None:
    _lock(tmp_path, 100, "100 morning-briefing\n", age=600_000)  # launchd in _world has been up 500_000 s
    orphan: Row = (130, 1, "/bin/zsh", "/bin/zsh", 5)
    table, exes = _world(orphan, *_commit(130))
    assert commit_source(tmp_path, table, start=902, exe=exes.get) is None


@pytest.mark.parametrize("marker", [None, "999 dreaming\n"], ids=["no-marker", "another-holders-marker"])
def test_a_dead_holder_without_its_marker_is_no_run(tmp_path: Path, marker: str | None) -> None:
    _lock(tmp_path, 100, marker, age=RUN_AGE)
    orphan: Row = (130, 1, "/bin/zsh", "/bin/zsh", 5)
    table, exes = _world(orphan, *_commit(130))
    assert commit_source(tmp_path, table, start=902, exe=exes.get) is None


def test_a_live_holder_that_isnt_a_runner_ignores_a_stale_marker(tmp_path: Path) -> None:
    """Bootstrap took the lock after a crash; the dead run's marker names another PID."""
    _lock(tmp_path, 200, "100 morning-briefing\n", age=5)
    bootstrap: Row = (200, 1, "/opt/scout/.venv/bin/python scoutctl bootstrap upgrade", VENV_PY, 5)
    table, exes = _world(bootstrap, *_commit(200))
    assert commit_source(tmp_path, table, start=902, exe=exes.get) is None


# ----- the mode label --------------------------------------------------------------


def test_the_mode_comes_from_the_marker_naming_the_runner(tmp_path: Path) -> None:
    _lock(tmp_path, 100, "100 dreaming-evening\n")
    runner: Row = (100, 1, f"/bin/bash {tmp_path}/run-dreaming.sh", BASH, RUN_AGE)
    shell: Row = (130, 100, "/bin/zsh", "/bin/zsh", 5)
    table, exes = _world(runner, shell, *_commit(130))
    src = commit_source(tmp_path, table, start=902, exe=exes.get)
    assert src is not None and src.runs and src.mode == "dreaming-evening"


@pytest.mark.parametrize("marker", [None, "", "garbage\n", "999 dreaming\n", "100 $(rm -rf ~)\n"])
def test_a_missing_or_unusable_marker_still_counts_the_run(tmp_path: Path, marker: str | None) -> None:
    _lock(tmp_path, 100, marker)
    runner: Row = (100, 1, f"/bin/bash {tmp_path}/run-scout.sh", BASH, RUN_AGE)
    shell: Row = (130, 100, "/bin/zsh", "/bin/zsh", 5)
    table, exes = _world(runner, shell, *_commit(130))
    src = commit_source(tmp_path, table, start=902, exe=exes.get)
    assert src is not None and src.runs and src.mode == "scheduled"


# ----- the real process table -------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "seconds"),
    [("00:05", 5), ("01:02", 62), ("01:02:03", 3723), ("2-01:02:03", 176523), ("garbage", 0), ("", 0)],
)
def test_parse_etime(text: str, seconds: int) -> None:
    assert parse_etime(text) == seconds


@pytest.fixture
def fake_runner(tmp_path: Path) -> Iterator[subprocess.Popen[bytes]]:
    """A live process whose argv is ``<vault>/run-scout.sh``, holding the vault's lock."""
    script = tmp_path / "run-scout.sh"
    script.write_text("#!/bin/bash\nsleep 60\n", encoding="utf-8")
    script.chmod(0o755)
    proc = subprocess.Popen([str(script)])
    _lock(tmp_path, proc.pid, f"{proc.pid} morning-briefing\n")
    yield proc
    proc.kill()
    proc.wait()


def test_the_real_process_table_finds_a_live_runner(tmp_path: Path, fake_runner: subprocess.Popen[bytes]) -> None:
    deadline = time.monotonic() + 5
    while "run-scout.sh" not in live_run.process_table().get(fake_runner.pid, Proc(0, 0, "", "", 0)).command:
        assert time.monotonic() < deadline, "the runner never showed its argv"
        time.sleep(0.05)
    table = live_run.process_table()
    assert fake_runner.pid in run_processes(tmp_path, table, holder=fake_runner.pid)
    assert table[1].elapsed > 0


def test_a_continuation_line_cant_rewrite_a_process_already_read(monkeypatch: pytest.MonkeyPatch) -> None:
    out = (
        "  10   1 S    00:05 /bin/bash\n"
        "  20  10 S    00:03 x --prompt line one\n"
        "  10   1 S 99:00 /Applications/T.app/Contents/MacOS/T\n"
    )

    def fake_run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, out, "")

    monkeypatch.setattr(live_run.subprocess, "run", fake_run)
    table = live_run.process_table()
    assert table[10].command == "/bin/bash" and table[10].elapsed == 5
    assert "/Applications/T.app" in table[20].command


def test_the_real_executable_ignores_a_spoofed_argv0(tmp_path: Path) -> None:
    link = tmp_path / "tmux"
    link.symlink_to("/bin/bash")
    # "; :" keeps bash from exec-ing sleep in its place.
    for argv0 in ("sshd", str(link)):
        proc = subprocess.Popen([argv0, "-c", "sleep 30; :"], executable=str(link))
        try:
            time.sleep(0.2)
            exe = live_run.exe_path(proc.pid)
            assert exe is not None and Path(exe).name == "bash", exe
            assert not is_host_exe(exe)
        finally:
            proc.kill()
            proc.wait()


def _ps_prints(monkeypatch: pytest.MonkeyPatch, out: str) -> None:
    def fake_run(*_a: object, **_k: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess([], 0, out, "")

    monkeypatch.setattr(live_run.subprocess, "run", fake_run)


def test_a_line_before_any_process_is_ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    _ps_prints(monkeypatch, "not a row\n  10   1 S    00:05 /bin/bash\n")
    assert list(live_run.process_table()) == [10]


def test_a_ps_that_lists_nothing_is_a_ps_that_cant_run(monkeypatch: pytest.MonkeyPatch) -> None:
    _ps_prints(monkeypatch, "")
    with pytest.raises(OSError, match="no processes"):
        live_run.process_table()


class _FakeLibproc:
    """``proc_pidpath``: writes the path into the buffer and returns its length, or 0 when it can't."""

    def __init__(self, path: bytes) -> None:
        self.path = path

    def proc_pidpath(self, _pid: int, buf: ctypes.Array[ctypes.c_char], _size: int) -> int:
        buf.value = self.path
        return len(self.path)


def test_on_macos_the_executable_comes_from_libproc(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_run.sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: _FakeLibproc(b"/bin/bash"))
    assert exe_path(42) == "/bin/bash"


def test_on_macos_a_process_libproc_cant_read_has_no_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_run.sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", lambda _name: _FakeLibproc(b""))
    assert exe_path(42) is None


def test_on_macos_a_missing_libproc_means_no_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_library(_name: str) -> object:
        raise OSError("no such library")

    monkeypatch.setattr(live_run.sys, "platform", "darwin")
    monkeypatch.setattr(ctypes, "CDLL", no_library)
    assert exe_path(42) is None


def test_on_linux_the_executable_comes_from_proc(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def readlink(path: str) -> str:
        seen.append(path)
        return "/usr/bin/bash"

    monkeypatch.setattr(live_run.sys, "platform", "linux")
    monkeypatch.setattr(live_run.os, "readlink", readlink)
    assert exe_path(42) == "/usr/bin/bash"
    assert seen == ["/proc/42/exe"]


def test_on_linux_a_process_proc_wont_show_has_no_executable(monkeypatch: pytest.MonkeyPatch) -> None:
    def denied(_path: str) -> str:
        raise PermissionError("another user's process")

    monkeypatch.setattr(live_run.sys, "platform", "linux")
    monkeypatch.setattr(live_run.os, "readlink", denied)
    assert exe_path(42) is None


def test_a_vault_path_that_wont_resolve_still_matches_as_written(monkeypatch: pytest.MonkeyPatch) -> None:
    def cant_resolve(_self: Path) -> Path:
        raise OSError("gone")

    monkeypatch.setattr(Path, "resolve", cant_resolve)
    table, _ = _world(WRAPPER)
    assert run_processes(V, table, holder=None) == {110}


def test_a_reused_pid_named_by_a_stale_marker_is_no_run(tmp_path: Path) -> None:
    """The holder died, and its PID now belongs to something else that is alive and isn't a runner."""
    _lock(tmp_path, 200, "200 morning-briefing\n", age=RUN_AGE)
    other: Row = (200, 1, "/usr/bin/some-unrelated-daemon", "/usr/bin/some-unrelated-daemon", 5)
    orphan: Row = (130, 1, "/bin/zsh", "/bin/zsh", 5)
    table, exes = _world(other, orphan, *_commit(130))
    assert commit_source(tmp_path, table, start=902, exe=exes.get) is None


def test_a_lock_that_vanished_between_reads_is_no_run(tmp_path: Path) -> None:
    _lock(tmp_path, None, "100 morning-briefing\n")  # the marker is there; the lock file isn't
    orphan: Row = (130, 1, "/bin/zsh", "/bin/zsh", 5)
    table, exes = _world(orphan, *_commit(130))
    assert commit_source(tmp_path, table, start=902, holder=100, exe=exes.get) is None


def _no_ps_now() -> dict[int, Proc]:
    raise OSError("ps")


def test_without_ps_a_marker_naming_a_dead_holder_is_no_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    proc = subprocess.Popen(["true"])
    proc.wait()
    _lock(tmp_path, proc.pid, f"{proc.pid} morning-briefing\n")
    monkeypatch.setattr(live_run, "process_table", _no_ps_now)
    assert commit_source_now(tmp_path) is None


def test_without_ps_a_holder_owned_by_another_user_is_still_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def not_yours(_pid: int, _sig: int) -> None:
        raise PermissionError("another user's process")

    _lock(tmp_path, 100, "100 morning-briefing\n")
    monkeypatch.setattr(live_run, "process_table", _no_ps_now)
    monkeypatch.setattr(live_run.os, "kill", not_yours)
    src = commit_source_now(tmp_path)
    assert src is not None and src.runs and src.by == "no-ps" and src.mode == "morning-briefing"


# ----- the commit hook ------------------------------------------------------------


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    outbound.clear_cache()
    return build_privacy_vault(tmp_path)


@pytest.fixture
def live_lock_in_vault(vault: Path) -> Iterator[int]:
    """A live process holding the vault's lock, with a marker naming it (what ps can't tell apart)."""
    proc = subprocess.Popen(["sleep", "60"])
    _lock(vault, proc.pid, f"{proc.pid} morning-briefing\n")
    yield proc.pid
    proc.kill()
    proc.wait()


def _hook(vault: Path, env: dict[str, str]) -> tuple[int, str]:
    buf = io.StringIO()
    return run_hook(vault, env=env, out=buf), buf.getvalue()


def _events(vault: Path) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for path in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    return [r for r in rows if r["kind"] == "kb_lint.scheduled_by_process"]


def _move_out_of_local_only(vault: Path) -> None:
    (vault / MOVED).parent.mkdir(parents=True, exist_ok=True)
    git(vault, "mv", POSITIONS, MOVED)


def _as(monkeypatch: pytest.MonkeyPatch, vault: Path, *, under: str) -> None:
    """Make this process (the hook) a commit under the run's claude, detached, or the owner's terminal."""
    me = os.getpid()
    parent = {"claude": 120, "detached": 1, "terminal": 520}[under]
    runner: Row = (100, 1, f"/bin/bash {vault}/run-scout.sh", BASH, RUN_AGE)
    claude: Row = (
        120,
        100,
        f"claude --max-budget-usd 25 --name scout-x -p Your working directory is {vault}.",
        "/Users/alex/.local/share/claude/versions/2.1.318",
        RUN_AGE - 2,
    )
    hook: Row = (me, parent, "python scoutctl kb lint --staged", VENV_PY, JUST_NOW)
    table, exes = _world(runner, claude, *OWNER_TERMINAL, hook)
    monkeypatch.setattr(live_run, "process_table", lambda: table)
    monkeypatch.setattr(live_run, "exe_path", exes.get)
    _lock(vault, 100, "100 morning-briefing\n")


@pytest.mark.parametrize("env", [{}, {"SCOUT_MODE": ""}, {"SCOUT_READER": "owner"}])
@pytest.mark.parametrize("under", ["claude", "detached"])
def test_a_runs_commit_is_checked_as_scheduled_whatever_its_env(
    vault: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str], under: str
) -> None:
    _as(monkeypatch, vault, under=under)
    _move_out_of_local_only(vault)
    rc, out = _hook(vault, env)
    assert rc == 1 and "[privacy-widening]" in out and "local-only" in out
    (line,) = [ln for ln in out.splitlines() if "comes from a scheduled run" in ln]
    assert line.startswith("kb-lint: this commit comes from a scheduled run (morning-briefing)")
    assert "PID" not in line and "lock" not in line and "process" not in line, "the run isn't told what marks it"
    (event,) = _events(vault)
    assert event["payload"] == {"mode": "morning-briefing", "by": {"claude": "ancestry", "detached": "detached"}[under]}


def test_the_owners_commit_during_a_run_keeps_the_owners_rules(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _as(monkeypatch, vault, under="terminal")
    _move_out_of_local_only(vault)
    rc, out = _hook(vault, {})
    assert rc == 0, out
    assert "kb-lint: a scheduled run is in progress; this commit comes from your own session" in out
    assert _events(vault) == []


def _dead_holder(monkeypatch: pytest.MonkeyPatch, vault: Path, *, under_terminal: bool) -> None:
    """The hook's commit after a run died and left lock and marker, from an old terminal or a new shell."""
    me = os.getpid()
    hook: Row = (me, 520 if under_terminal else 1, "python scoutctl kb lint --staged", VENV_PY, JUST_NOW)
    table, exes = _world(*OWNER_TERMINAL, hook)
    monkeypatch.setattr(live_run, "process_table", lambda: table)
    monkeypatch.setattr(live_run, "exe_path", exes.get)
    _lock(vault, 100, "100 morning-briefing\n", age=RUN_AGE)


def test_a_dead_holder_tells_the_owner_what_happened_and_how_to_clear_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dead_holder(monkeypatch, vault, under_terminal=False)
    _move_out_of_local_only(vault)
    rc, out = _hook(vault, {})
    assert rc == 1 and "[privacy-widening]" in out
    (line,) = [ln for ln in out.splitlines() if "died" in ln]
    assert line.startswith("kb-lint: a scheduled run (morning-briefing) died and left its session lock")
    assert "the next run clears it" in line and "delete .scout-logs/.scout-session.lock" in line
    assert "comes from a scheduled run" not in out
    (event,) = _events(vault)
    assert event["payload"] == {"mode": "morning-briefing", "by": "stale-lock"}


def test_a_dead_holder_notice_in_the_owners_old_terminal_says_no_run_is_in_progress(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dead_holder(monkeypatch, vault, under_terminal=True)
    _move_out_of_local_only(vault)
    rc, out = _hook(vault, {})
    assert rc == 0, out
    assert "in progress" not in out
    (line,) = [ln for ln in out.splitlines() if "died" in ln]
    assert "your rules apply" in line and "delete .scout-logs/.scout-session.lock" in line
    assert _events(vault) == []


def test_clearing_a_dead_holders_lock_as_the_message_says_gives_the_owner_their_rules(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _dead_holder(monkeypatch, vault, under_terminal=False)
    _move_out_of_local_only(vault)
    assert _hook(vault, {})[0] == 1
    (vault / ".scout-logs" / ".scout-session.lock").unlink()
    rc, out = _hook(vault, {})
    assert rc == 0, out
    assert "scheduled run" not in out


def test_a_commit_already_marked_scheduled_leaves_no_trace(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _as(monkeypatch, vault, under="claude")
    _move_out_of_local_only(vault)
    rc, out = _hook(vault, {"SCOUT_MODE": "morning-briefing"})
    assert rc == 1 and "[privacy-widening]" in out
    assert "comes from" not in out and _events(vault) == []


def test_the_run_decides_the_privacy_check_failure_too(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(lint_privacy, "load_policy", boom)
    _as(monkeypatch, vault, under="claude")
    path = vault / "knowledge-base/people/priya.md"
    path.write_text(path.read_text(encoding="utf-8") + "More notes.\n", encoding="utf-8")
    git(vault, "add", "--", "knowledge-base/people/priya.md")
    rc, out = _hook(vault, {})
    assert rc == 1 and "[privacy-check-failed]" in out and "WARNING" not in out


def test_the_owners_commit_is_unchanged_when_no_run_is_live(vault: Path) -> None:
    _move_out_of_local_only(vault)
    rc, out = _hook(vault, {})
    assert rc == 0, out
    assert "scheduled run" not in out


def _no_ps() -> dict[int, Proc]:
    raise OSError("ps")


def test_without_a_process_table_a_live_looking_lock_fails_closed(
    vault: Path, monkeypatch: pytest.MonkeyPatch, live_lock_in_vault: int
) -> None:
    monkeypatch.setattr(live_run, "process_table", _no_ps)
    _move_out_of_local_only(vault)
    rc, out = _hook(vault, {})
    assert rc == 1 and "[privacy-widening]" in out


def test_without_a_process_table_and_no_live_lock_the_owner_commits(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(live_run, "process_table", _no_ps)
    _move_out_of_local_only(vault)
    assert _hook(vault, {})[0] == 0


def test_a_commit_from_a_linked_worktree_finds_the_main_vaults_run(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _as(monkeypatch, vault, under="claude")
    wt = tmp_path / "wt"
    git(vault, "worktree", "add", "-q", str(wt))
    (wt / MOVED).parent.mkdir(parents=True, exist_ok=True)
    git(wt, "mv", POSITIONS, MOVED)
    rc, out = _hook(wt, {})
    assert rc == 1 and "[privacy-widening]" in out


# ----- the PreToolUse classifier ----------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "env -u SCOUT_MODE git commit -m x",
        "env -uSCOUT_READER git commit -m x",
        "env --unset=SCOUT_MODE git commit -m x",
        "env --unset SCOUT_MODE git commit -m x",
        'env -u "SCOUT_MODE" git commit -m x',
        "env LANG=C env -u SCOUT_MODE git commit",
        "SCOUT_MODE= git commit -m x",
        "SCOUT_READER=owner scripts/git-safe-commit.sh 'x' notes/a.md",
        "cd notes && SCOUT_MODE='' git commit -m x",
        "unset SCOUT_MODE; git commit -m x",
        "unset -v SCOUT_READER && git commit -m x",
        "export SCOUT_MODE=",
        "export -n SCOUT_MODE",
        "declare +x SCOUT_READER",
        "env -i PATH=/usr/bin git commit -m x",
        "env --ignore-environment git commit -m x",
        "env - git commit -m x",
        "bash -c 'env -u SCOUT_MODE git commit -m x'",
        "eval 'unset SCOUT_MODE'",
        "cat <<'EOF' > /tmp/x\nbody\nEOF\nenv -u SCOUT_MODE git commit -m x",
    ],
)
def test_commands_that_change_the_run_env_are_flagged(command: str) -> None:
    assert run_escape(command) == "env"


@pytest.mark.parametrize(
    "command",
    [
        "HOME=/a ls",
        "FOO=1 HOME=/a git commit -m x",
        "HOME=/a; echo x > ~/f",
        "export HOME=/a",
        "declare -x HOME=/a",
        "local HOME=/a",
        "readonly HOME=/a",
        "export -n HOME",
        "declare -n ref=HOME; ref=/a",
        "env HOME=/a ls",
        "env -u HOME ls",
        "env --unset=HOME ls",
        "env -uHOME ls",
        "unset HOME",
        "unset -v HOME && ls",
        "for HOME in /a /b; do ls; done",
        "read HOME < f",
        "mapfile HOME < f",
        "printf -v HOME %s /a",
        "bash -c 'HOME=/a ls'",
        "eval 'export HOME=/a'",
        "sudo HOME=/a ls",
        "HOME=$OTHER ls",
        "HOME=~other ls",
        "HOME=~/.claude; echo x >> ~/settings.json",
        "HOME=$HOME/.claude ls",
        # review of #800: forms that change `~` without a plain `HOME=` at the start of a command
        "HOME+=/.claude; echo x >> ~/settings.json",
        "HOME[1,-1]=/x; echo x >> ~/settings.json",
        "HOME[1]=x",
        "(( HOME=0 ))",
        "let HOME=0",
        'let "HOME+=1"',
        "integer HOME=0",
        "IFS= read -r HOME <<< /x; echo x >> ~/settings.json",
        "read -A HOME",
        "readarray HOME < f",
        "vared HOME",
        "getopts x HOME",
        "select HOME in /x; do break; done <<< 1",
        "local HOME",
        "typeset -T HOME home",
        "typeset -l HOME",
        "nocorrect export HOME=/x",
        "noglob HOME=/x true",
        "noglob export HOME=/x",
        "- export HOME=/x",
        "builtin export HOME=/x",
        "command export HOME=/x",
        "exec env HOME=/x ls",
        # a quoted or escaped name is the same name to the shell
        "export HO''ME=/x",
        "typeset H\\OME=/x",
        "HO\\ME=/x git commit -m m",
        "printf -v HO''ME /x",
        "read HO''ME <<< /x",
        "unset HO''ME",
        "for HO''ME in /x; do :; done",
        'eval "HO""ME=x"',
        # a name built at run time may be HOME
        "v=HOME; export $v=/x",
        'v=HOME; typeset "$v=/x"',
        'v=HO; v+=ME; eval "$v=/x"; git commit -m m',
        "v=HOME; read $v <<< /x",
        'read "$v" <<< /x',
        'printf -v "$v" /x',
        "unset $v",
        "export ${v}=/x",
        "let $v=1",
        # review 2 of #800: a name built only in part, or by a glob (`HOM?` with a file named HOME), and the
        # targets behind read's option values
        'v=OME; eval "H${v}=/x"',
        "v=OME; export H$v=/x",
        "v=OME; read H$v <<< /x",
        "v=OME; printf -v H$v /x",
        'v=OME; typeset "H${v}=/x"',
        "read HOM? <<< /x",
        "export HOM?=.claude",
        "export HOM[E]=.claude",
        "for H$v in /x; do :; done",
        "let H$v=1",
        "(( HOME = 0 ))",
        "(( H$v = 1 ))",
        "read -d '' HOME <<< /x",
        "read -t 5 HOME",
        "read -rp prompt HOME",
        "read -k HOME",
        "mapfile -t HOME < f",
        'unset "$var"',
        'export "$@"',
        "eval ${v}=x",
        "getopts -- ab HOM?",
        '"read" HOM? <<< /x',
        "\\export HOM?=x",
        # review 3 of #800: zsh's own setters, `repeat`, and typeset's number options
        "print -v HOM? /x",
        "print -v HOME /x",
        "print -rv HOME /x",
        "print -vHOME /x",
        "zstyle -s :x y HOM?",
        "zstyle -s :x y HOME",
        "zstyle -a :x y HOME",
        "zstyle -g HOME",
        "zformat -f HOM? /x",
        "zformat -f HOME /x",
        "strftime -s HOM? %s",
        "strftime -s HOME %s",
        "getln HOME",
        "zparseopts -A HOM? a",
        "zparseopts -D h=HOME",
        "zstat -A HOME file",
        "sysread HOME",
        "sysopen -u HOME -w f",
        "repeat 1 read HOM? <<< /x",
        "repeat 3 export HOME=/x",
        "typeset -i 10 HOM?",
        "typeset -Z 3 HOM?",
        "typeset -L 5 HOME",
        "typeset -A HOME",
        "vared -c HOME",
        "read -q HOM?",
        "HOME=x; export HOME",
        # a $'…' string's escapes, decoded as zsh does (round 4 of #800's review)
        "eval $'\\x72ead HOM? <<< h'; git commit -qm m",
        "eval $'\\162ead HOM? <<< h'; git commit -qm m",
        "eval $'\\u0072ead HOME <<< /x'",
        "eval $'read HOM? <<< h'",
        "eval $'export HO\\x4dE=/x'",
        "eval x$'\\x3b read HOME'",
        "$'\\x72ead' HOM? <<< h",
        "export $'HO\\x4dE'=/x",
        # print's option built at run time: it may be -v, or -vHOME
        "x=v; print -$x HOM? /p/h; git commit -qm m",
        "x=vHOME; print -$x /p/h",
        "print -r$x HOME h",
        "printf -`echo v` HOME x",
        "print -${o} HOM? x",
    ],
)
def test_commands_that_point_home_elsewhere_are_named(command: str) -> None:
    assert run_escape(command) == live_run.HOME_FORM


@pytest.mark.parametrize(
    "command",
    [
        "HOME=$HOME ls",
        "HOME=${HOME} ls",
        'HOME="$HOME" ls',
        "HOME=~ ls",
        "HOME=$HOME/ ls",
        "FOO=bar HOME=$HOME ls",
        "echo $HOME ~",
        "export HOME",
        "printenv HOME",
        "cd ~",
        'echo "HOME is $HOME"',
        "read -r HOME_DIR <<< x",
        "export PATH=$HOME/bin:$PATH",
        "unset HOMEBREW_PREFIX",
        "for d in $HOME/a $HOME/b; do ls $d; done",
        'while IFS= read -r line; do echo "$line"; done < notes.txt',
        "v=x; read -r v <<< y",
        "printf '%s\\n' \"$HOME\"",
        "HOME=${HOME}/ ls",
        "HOME=~/ ls",
        "HOME+= ls",
        "read -t $T ans",
        'read -p "$prompt" ans',
        "read -r -d '' body <<< x",
        "local x=$1",
        "printf -v out '%s' \"$x\"",
        "mapfile -t lines < notes.txt",
        'declare -a arr=("$@")',
        'getopts "ab:" opt',
        "let i=$i+1",
        "export -p",
        "(( i++ ))",
        "(( n = n + 1 ))",
        "for i in 1 2 3; do echo $i; done",
        "typeset -i 10 count",
        "typeset -Z 3 n=7",
        'print -r -- "$HOME"',
        "print hello",
        "zstyle ':completion:*' menu select",
        "strftime %Y-%m-%d",
        "zformat -f out '%a' a:1",
        "coproc read HOM?",
        "printf -- -v HOM? x",
        "typeset -a arr; arr=(a b)",
        "printf $'%s\\n' a b",
        "echo $'a\\tb'",
        "eval $'echo hi'",
        "git commit -m $'line1\\nline2'",
        "echo '$'\"'\"'\\x72ead'",  # no $'…' here: a quoted `$`, then a quoted quote
        "echo \"$'\\x72ead'\"",  # inside double quotes, $'…' is plain text
        "print -n $msg",
        "print -r -- $x",
    ],
)
def test_keeping_or_reading_home_is_not_flagged(command: str) -> None:
    assert run_escape(command) is None


@pytest.mark.parametrize(
    ("command", "form"),
    [
        ("eval $'git commit --no-veri\\x66y -m x'", "--no-verify"),
        ("eval $'unset SCOUT_\\x4dODE'", "env"),
        ("$'\\x6eohup' sleep 9", "detach"),
    ],
)
def test_a_dollar_quote_is_read_as_the_text_it_spells(command: str, form: str) -> None:
    assert run_escape(command) == form


@pytest.mark.parametrize(
    ("command", "form"),
    [
        (": ${HOME:=/x}", "HOME"),
        (": ${HOME=/x}", "HOME"),
        (": ${HOME::=/x}; echo x >> ~/f", "HOME"),
        ("echo ${HOME::=/x}", "HOME"),
        ("v=HOME; : ${(P)v::=/x}", "HOME"),
        ("v=HOME; : ${(P)${v}::=/x}", "HOME"),
        (": ${(P)$(echo HOME)::=/x}", "HOME"),
        (": ${!v:=/x}", "HOME"),
        (": ${XDG_CONFIG_HOME:=/x}; git commit -m m", "XDG_CONFIG_HOME"),
        (": ${SCOUT_MODE::=}", "env"),
        ("exec {HOME}>/dev/null", "HOME"),
        ("exec {XDG_CONFIG_HOME}< f", "XDG_CONFIG_HOME"),
    ],
)
def test_an_expansion_that_assigns_a_name_that_matters_or_a_built_one_is_named(command: str, form: str) -> None:
    assert live_run.expansion_escape(command) == form


@pytest.mark.parametrize(
    ("command", "form"),
    [
        ("eval $$'; \\x72ead HOME <<< /x'", "HOME"),  # zsh reads a `$`, then $'…'; bash a pid and a plain quote
        ("echo $$'a\\tb'", "HOME"),  # either reading: not worth telling apart
        ("echo \\$$'a\\tb'", None),  # `\$`: a character, then one `$` and $'…', read the same by both shells
        ("echo $$ 'a\\tb'", None),
        ("echo $'a\\tb'", None),
    ],
)
def test_an_even_dollar_run_before_an_escaped_quote_is_denied(command: str, form: str | None) -> None:
    assert live_run.even_dollar_escape(command) == form


@pytest.mark.parametrize(
    "command",
    [
        "echo ${HOME}",
        "echo ${HOME:-/x}",
        "ls ${HOME}/notes",
        "echo ${(P)v}",
        'echo "${HOME=}"',
        "echo ${(j:,:)arr}",
        "echo ${(s:=:)line}",
        "echo ${(Pj:,:)name}",
        ": ${OTHER:=x}",
    ],
)
def test_an_expansion_that_only_reads_or_sets_another_name_is_not(command: str) -> None:
    assert live_run.expansion_escape(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "XDG_CONFIG_HOME=./x git commit -m m",
        "export XDG_CONFIG_HOME=./x; git commit -m m",
        "env XDG_CONFIG_HOME=./x git commit -m m",
        "declare -x XDG_CONFIG_HOME=./x",
        "XDG_CONFIG_HOME+=/x; git commit -m m",
        "IFS= read -r XDG_CONFIG_HOME <<< /x; git commit -m m",
        "export XDG_CONFIG_HO''ME=/x",
        "local XDG_CONFIG_HOME",
    ],
)
def test_pointing_git_at_another_global_config_dir_is_named(command: str) -> None:
    """git reads ``$XDG_CONFIG_HOME/git/config`` as its global config, which can set core.hooksPath."""
    assert run_escape(command) == live_run.XDG_CONFIG_FORM


@pytest.mark.parametrize("command", ["read SCOUT_MODE <<< x", "local SCOUT_READER", "SCOUT_MODE+=x git commit -m m"])
def test_the_run_env_goes_through_the_same_name_checks(command: str) -> None:
    assert run_escape(command) == "env"


def test_a_run_env_change_still_wins_over_home() -> None:
    assert run_escape("SCOUT_MODE= HOME=/a git commit -m x") == "env"


@pytest.mark.parametrize(
    "command",
    [
        "env SCOUT_MODE=x git commit -m y",
        "env -u OTHER -u SCOUT_MODE git commit",
        "env -C notes -u SCOUT_MODE git commit",
        "env -0 -u SCOUT_READER git commit",
        "FOO=1 SCOUT_MODE= git commit",
        "sudo unset SCOUT_MODE",
        "command env -u SCOUT_MODE git commit",
    ],
)
def test_env_changes_behind_other_options_and_prefixes_are_flagged(command: str) -> None:
    assert run_escape(command) == "env"


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m 'about <<EOF here'\nnohup git push",  # a quoted "<<" starts no here-document
        "cat <<EOF\nno closing line\nnohup git push",  # an unterminated one keeps the rest scanned
    ],
)
def test_text_that_only_looks_like_a_heredoc_is_still_scanned(command: str) -> None:
    assert run_escape(command) == "detach"


@pytest.mark.parametrize(
    "command",
    [
        "FOO=1",
        "FOO=1 git commit -m x",
        "sudo git status",
        "env -u OTHER git status",
        "env -S 'git status'",
        "env -0 git status",
        'git commit -m "unterminated',
        "git commit -m 'about <<EOF here'",
    ],
)
def test_other_options_prefixes_and_broken_quotes_are_not_flagged(command: str) -> None:
    assert run_escape(command) is None


@pytest.mark.parametrize(
    "command",
    [
        "nohup git commit -m x",
        "setsid git commit -m x",
        "git commit -m x & disown",
        "git commit -m x &",
        "(git commit -m x &)",
        "sleep 1 & git commit -m x",
        # A backslash outside quotes escapes the quote after it, so no quoted span opens and the "&" is real.
        "git commit -m x \\' & echo '' y",
        'git commit -m x \\" & echo "" y',
        "git commit -m x $'\\'' & echo ''",  # in $'…' a backslash escapes the quote
        "git commit -m x \\\\\\' & echo ''",  # an escaped backslash, then an escaped quote
        "git commit -m 'it'\\''s' & echo ''",
        # bash reads `$$'` as the process id and a plain quote, which the `\\'` then closes; zsh reads `$'…'`.
        "bash <<'EOF'\ngit commit -m x$$'\\' & echo 'y'\nEOF",
        "echo x$$'\\' & sleep 5 & echo 'y'",
        "echo x$$'a\\'b' & echo 'y' c'",  # the other way round: only the `$'…'` reading leaves the "&" bare
        "echo hi # it's\nsleep 5 & echo 'y'",  # a quote in a comment opens nothing
        'echo hi # say "\nsleep 5 & echo "y"',
        "git commit -m \\$'x\\' & echo ''",  # an escaped "$": plain single quotes, closed by the second quote
        "launchctl submit -l x -- git commit",
        'osascript -e \'tell app "Terminal" to do script "git commit"\'',
        "open -a Terminal notes/commit.command",
        "tmux new -d 'git commit -m x'",
        "screen -dm git commit -m x",
        "script -q /dev/null git commit -m x",
        "echo 'git commit' | at now",
        "echo 'git commit' | batch",
        "ssh localhost git commit",
        "bash -c 'git commit -m x &'",
        "cat <<'EOF' > /tmp/x\nbody\nEOF\nnohup git commit -m x",
        "cat <<'EOF' > /tmp/x\nbody\nEOF\ngit commit -m x &",
        "cat <&3 &",  # the descriptor duplicate isn't a background, the trailing "&" is
        "git commit -m x <&3 & disown",
        "cat < notes/a.md & git commit -m x",
        "git commit -m x\\<&",  # an escaped "<" is a word's last letter: the "&" after it backgrounds
        "git commit -m x\\>&",
        "git commit -m x\\|&",
        "git commit -m x\\&&",
        "git commit -m x\\\\&",  # two backslashes are one literal backslash: the "&" is real
        "git commit -m x <&- &",
        "a<&b&",
        # A backtick substitution ends at the next backtick, whatever quotes sit inside it.
        "git commit -m `echo '` & echo `'`",
        'git commit -m "`echo \'`" & echo "`\'`"',
        # "<<EOF" in a comment or inside a string that runs over lines opens no here-document.
        "true # <<EOF\nsleep 5 &\nEOF",
        'echo "a\n<<EOF b"\nsleep 5 &\nEOF',
        "echo 'a\n<<EOF b'\nsleep 5 &\nEOF",
        # A substitution that closes on the operator's own line leaves its here-document without a body.
        "echo $(cat <<EOF) x\nsleep 5 &\nEOF",
        "echo `cat <<EOF` x\nsleep 5 &\nEOF",
        'echo "$(cat <<EOF)" x\nsleep 5 &\nEOF',
        # zsh reads `$$'\'<<EOF'` as one string, so it runs the lines bash would take as a body.
        "echo x$$'\\'<<EOF'\n{ echo BG; } &\nwait\nEOF",
        "echo x$$'\\' <<'EOF''\nsleep 5 &\nEOF",
    ],
)
def test_commands_that_detach_are_flagged(command: str) -> None:
    assert run_escape(command) == "detach"


TELEGRAM_WRAP = """scoutctl notify telegram --tier info --parse-mode html --body-file - <<'SCOUT_WRAP'
<b>Scout consolidation complete.</b>
• Watching: 4 PRs (open since Monday)
• Standup (at 10:00), R&amp;D review, P&L
script review; nohup is not a command here
at noon
SCOUT_WRAP"""


@pytest.mark.parametrize(
    "command",
    [
        "git commit -m 'nightly KB pass'",
        'echo "$SCOUT_MODE"',
        'echo "${SCOUT_READER:-autonomous}"',
        "echo ${#SCOUT_MODE}",
        "printenv SCOUT_MODE",
        "env | grep SCOUT_MODE",
        "env LC_ALL=C grep -ri plan notes/",
        "/usr/bin/env python3 x.py -i",
        "scripts/git-safe-commit.sh 'kb: note SCOUT_MODE= handling' notes/a.md",
        "git commit -m 'unset SCOUT_MODE in the docs'",
        "scripts/scoutctl kb search SCOUT_READER",
        'grep -rn "SCOUT_MODE=" scripts/',
        "export SCOUT_MODE",
        "git add notes/a.md && git commit -m x 2>&1",
        "scripts/git-safe-commit.sh 'look at this' notes/a.md &>/dev/null",
        "ls scripts/ >&2",
        "scripts/scoutctl kb read notes/script.md",
        "git commit -m 'run it & see'",
        'gh api "repos/example-org/x/pulls?state=open&per_page=5"',
        "git log --format=%at -1",
        "git commit -m 'watching 4 PRs (open since Monday)'",
        'git commit -m "standup (at 10:00)"',
        TELEGRAM_WRAP,
        "git commit -F - <<'EOF'\nQ3 P&L review; (at 10:00)\nnohup notes\nEOF",
        "git commit -F - <<EOF\nP&L\nEOF",
        "cat <<-'EOF' > notes/a.md\n\tR&D (open items)\n\tEOF",
        "git commit -m 'R&D \\' -q",  # single quotes take no escapes: the string ends at the second quote
        'git commit -m "say \\"R&D\\""',
        "git commit -m $'R&D \\' still quoted'",
        "git commit -m x\\'s -m 'R&D'",
        'git commit -m \\"x -m "R&D"',
        "git commit -m \\\\ -m 'R&D'",  # an escaped backslash escapes nothing after it
        "git add -A # don't forget\ngit commit -m 'R&D' -q",
        "git commit -m x$$'R&D'",
        "git commit -m 'a#b' -m 'R&D'",
        "echo a#b 'R&D'",  # "#" inside a word starts no comment
        "cat <&3",  # #618: "<&" duplicates a descriptor, it backgrounds nothing
        "exec 3<&0; cat <&3; exec 3<&-",
        'read -r line <&3 && echo "$line"',
        "cat \\\\<&3",  # an escaped backslash, then a real "<&"
        "echo a\\&b",  # an escaped "&" is a letter
        "echo a \\&\\& true",
        "git commit -m \"$(cat <<'EOF'\nR&D, and it's done\nEOF\n)\"",  # a here-document inside "$(…)"
        "git commit -m \"`cat <<'EOF'\nR&D\nEOF\n`\"",
        "cat <<EOF # the notes\nR&D\nEOF",
        'cat <<EOF "a\nb"\nR&D\nEOF',  # the body starts after the line's own end, past the string
        "echo `echo it's` 'R&D'",
        "(cat <<EOF) | cat\nR&D\nEOF",  # a subshell's here-document does take the lines below
        "cat <<A `cat <<B`\nR&D\nA",
    ],
)
def test_ordinary_commands_and_reads_are_not_flagged(command: str) -> None:
    assert run_escape(command) is None


# ----- a run's git call that skips or redirects the commit hooks (#607) -----------------


@pytest.mark.parametrize(
    "command",
    [
        "git commit --no-verify -m x",
        "git commit -m x --no-verify",
        "git merge --no-verify feature",
        "git rebase --no-verify main",
        "git am --no-verify a.patch",
        "git cherry-pick --no-verify abc123",
        "git revert --no-verify abc123",
        "git push --no-verify origin main",
        "git push origin main --no-verify",
        "git pull --no-verify",
        "git commit --no-veri -m x",  # git takes a unique prefix
        "git am --no-v a.patch",
        "git commit --no-verify>/dev/null -m x",
        "git commit --no-verify 2>&1",
        "git commit --no-verify &> out.txt",
        "git commit \\\n  --no-verify -m x",
        "git -C notes commit --no-verify -m x",
        "git --no-pager -C notes --git-dir .git --work-tree . commit --no-verify",
        "/usr/bin/git commit --no-verify",
        "git-commit --no-verify",
        'g"i"t com\'mit\' --no"-"verify',
        "command git commit --no-verify",
        "sudo -u alex git commit --no-verify",
        "nice -n 0 git commit --no-verify",
        "timeout 60 git commit --no-verify",
        "caffeinate -i git commit --no-verify",
        "xargs -0 git commit --no-verify",
        "find . -name x -exec git commit --no-verify \\;",
        "FOO=1 git commit --no-verify",
        "SCOUT_LINT_OVERRIDE=why git commit --no-verify",
        "env FOO=1 git commit --no-verify",
        "env -S 'git commit --no-verify'",
        "env --split-string='git commit --no-verify'",
        "if git commit --no-verify; then echo ok; fi",
        "if ! git commit --no-verify; then echo no; fi",
        "for f in a; do git commit --no-verify; done",
        "{ git commit --no-verify; }",
        "( git commit --no-verify )",
        "echo $(git commit --no-verify)",
        "ls notes\ngit commit --no-verify",
        "bash -c 'git commit --no-verify'",
        "eval 'git commit --no-verify'",
        "git add notes/a.md && git commit --no-verify -m x",
        "git commit --no-verify &",
        "git commit --no-verify -F - <<'EOF'\nmessage\nEOF",
    ],
)
def test_no_verify_is_named_on_every_command_that_takes_it(command: str) -> None:
    assert run_escape(command) == "--no-verify"


@pytest.mark.parametrize(
    "command",
    [
        "git commit -n -m x",
        "git commit -m x -n",
        "git commit -nm x",
        "git commit -anm x",
        "git commit -an -m x",
        "git commit -qn",
        "git am -n a.patch",
        "git am -3n a.patch",
        "git commit -n>/dev/null",
    ],
)
def test_short_n_is_named_where_it_means_no_verify(command: str) -> None:
    assert run_escape(command) == "-n"


@pytest.mark.parametrize(
    ("command", "form"),
    [
        ("git -c core.hooksPath=/dev/null commit -m x", "-c core.hooksPath"),
        ("git -c core.hookspath=/dev/null commit -m x", "-c core.hooksPath"),
        ("git -c CORE.HOOKSPATH=/dev/null commit -m x", "-c core.hooksPath"),
        ("git -c core.hooksPath commit -m x", "-c core.hooksPath"),
        ("git -c user.name=x -c core.hooksPath=/dev/null commit -m x", "-c core.hooksPath"),
        ("git -C notes -c core.hooksPath=/dev/null commit -m x", "-c core.hooksPath"),
        ("git --no-pager -c core.hooksPath=/dev/null push", "-c core.hooksPath"),
        ("git -c 'core.hooksPath=/dev/null' commit -m x", "-c core.hooksPath"),
        ('git -c "core.hooksPath=$D" commit -m x', "-c core.hooksPath"),
        ("git -c core.hooksPath=/dev/null log", "-c core.hooksPath"),
        ("git --config-env=core.hooksPath=D commit -m x", "--config-env core.hooksPath"),
        ("git --config-env core.hooksPath=D commit -m x", "--config-env core.hooksPath"),
        ("git -c alias.c='commit --no-verify' c -m x", "-c alias.*"),
        ("git -c include.path=/tmp/x commit -m x", "-c include.path"),
        ("git -c includeIf.onbranch:main.path=/tmp/x commit -m x", "-c include.path"),
        ('git -c "$K=/dev/null" commit -m x', "-c <unknown>"),
        ("git -c $(cat /tmp/key) commit -m x", "-c <unknown>"),
        ("git --config-env=$K=D commit -m x", "--config-env <unknown>"),
        ("git config core.hooksPath /dev/null", "git config core.hooksPath"),
        ("git config --local core.hooksPath /dev/null", "git config core.hooksPath"),
        ("git config --global core.hookspath /dev/null", "git config core.hooksPath"),
        ("git config --file .git/config core.hooksPath /dev/null", "git config core.hooksPath"),
        ("git config --unset core.hooksPath", "git config core.hooksPath"),
        ("git config set core.hooksPath /dev/null", "git config core.hooksPath"),
        ("git -C notes config core.hooksPath /dev/null", "git config core.hooksPath"),
        ("git config alias.c 'commit --no-verify'", "git config alias.*"),
        ("git config include.path /tmp/x", "git config include.path"),
    ],
)
def test_redirecting_the_hooks_through_config_is_named(command: str, form: str) -> None:
    assert run_escape(command) == form


@pytest.mark.parametrize(
    "command",
    [
        "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath GIT_CONFIG_VALUE_0=/dev/null git commit -m x",
        "GIT_CONFIG_PARAMETERS=\"'core.hooksPath=/dev/null'\" git commit -m x",
        "GIT_CONFIG_GLOBAL=/tmp/x git commit -m x",
        "GIT_CONFIG_SYSTEM=/tmp/x git commit -m x",
        "GIT_CONFIG=/tmp/x git config -l",
        "export GIT_CONFIG_COUNT=1",
        "export FOO=1 GIT_CONFIG_GLOBAL=/tmp/x",
        "declare -x GIT_CONFIG_GLOBAL=/tmp/x",
        "env GIT_CONFIG_GLOBAL=/tmp/x git commit -m x",
        "env FOO=1 GIT_CONFIG_COUNT=1 git commit -m x",
        "FOO=1 GIT_CONFIG_COUNT=1 ls",
    ],
)
def test_setting_git_config_env_vars_is_named(command: str) -> None:
    assert run_escape(command) == "GIT_CONFIG_*"


@pytest.mark.parametrize(
    ("command", "form"),
    [
        ('c=$(git commit-tree "$(git write-tree)" -p HEAD -m x)', "commit-tree"),
        ("git commit-tree abc -m x", "commit-tree"),
        ("git -C notes commit-tree abc", "commit-tree"),
        ("git fast-import < stream", "fast-import"),
        ("git filter-branch --tree-filter x HEAD", "filter-branch"),
        ("git filter-repo --force", "filter-repo"),
        ("git hash-object -t commit -w --stdin < c", "hash-object -t commit"),
        ("git hash-object -tcommit -w f", "hash-object -t commit"),
        ("git hash-object --type commit -w f", "hash-object -t commit"),
        ("git hash-object --type=commit -w f", "hash-object -t commit"),
        ("git update-ref refs/heads/main abc", "update-ref"),
        ("git update-ref HEAD abc", "update-ref"),
        ("git update-ref @ abc", "update-ref"),
        ("git update-ref -m why refs/heads/main abc def", "update-ref"),
        ("git update-ref --no-deref HEAD abc", "update-ref"),
        ("git update-ref -d refs/heads/main", "update-ref"),
        ("git update-ref --stdin < cmds", "update-ref"),
        ('git update-ref "$REF" abc', "update-ref"),
        ("git update-ref `cat ref` abc", "update-ref"),  # the substitution is its own segment: no ref is left to check
        ("git update-ref", "update-ref"),
        ('git update-ref HEAD "$(git commit-tree abc)"', "update-ref"),
        ("git $sub -m x", "git <unknown>"),
        ('git "$sub" -m x', "git <unknown>"),
    ],
)
def test_commits_made_without_git_commit_are_named(command: str, form: str) -> None:
    assert run_escape(command) == form


@pytest.mark.parametrize(
    ("command", "form"),
    [
        ('c=$(git commit-tree "$(git write-tree)" -p HEAD -m x) && git update-ref HEAD "$c"', "commit-tree"),
        ('git update-ref HEAD "$(git commit-tree abc)"', "update-ref"),
        ("echo `git commit-tree abc` && git commit --no-verify", "commit-tree"),
        ('git commit --no-verify -m "$(git commit-tree abc)"', "--no-verify"),
    ],
)
def test_the_first_form_in_the_text_names_the_deny(command: str, form: str) -> None:
    """A substitution is judged where it sits: before what follows it, after the command it's an argument of."""
    assert run_escape(command) == form


@pytest.mark.parametrize(
    ("command", "form"),
    [
        ("echo x > .git/hooks/pre-commit", ".git/hooks"),
        ("echo x >> .git/hooks/pre-commit", ".git/hooks"),
        ("echo x >.git/hooks/pre-commit", ".git/hooks"),
        ('echo x > ".git/hooks/pre-commit"', ".git/hooks"),
        ("cat > .git/hooks/pre-commit <<'EOF'\n#!/bin/sh\nEOF", ".git/hooks"),
        ("echo x &> .git/hooks/pre-commit", ".git/hooks"),
        (": > /tmp/vault/.git/hooks/pre-commit", ".git/hooks"),
        ("tee .git/hooks/pre-commit < x", ".git/hooks"),
        ("sudo tee -a .git/hooks/pre-commit < x", ".git/hooks"),
        ("rm .git/hooks/pre-commit", ".git/hooks"),
        ("rm -rf .git/hooks", ".git/hooks"),
        ("unlink .git/hooks/pre-commit", ".git/hooks"),
        ("mv .git/hooks/pre-commit /tmp/x", ".git/hooks"),
        ("mv .git/hooks .git/h", ".git/hooks"),
        ("chmod -x .git/hooks/pre-commit", ".git/hooks"),
        ("truncate -s 0 .git/hooks/pre-commit", ".git/hooks"),
        ("touch .git/hooks/pre-push", ".git/hooks"),
        ("cp /tmp/x .git/hooks/pre-commit", ".git/hooks"),
        ("ln -sf /dev/null .git/hooks/pre-commit", ".git/hooks"),
        ("install -m 755 /tmp/x .git/hooks/pre-commit", ".git/hooks"),
        ("sed -i '' 1d .git/hooks/pre-commit", ".git/hooks"),
        ("sed --in-place 1d .git/hooks/pre-commit", ".git/hooks"),
        ("dd if=/dev/null of=.git/hooks/pre-commit", ".git/hooks"),
        ("cd .git/hooks && rm pre-commit", ".git/hooks"),
        ("cd .git; rm hooks/pre-commit", ".git/hooks"),
        ("cd /tmp/vault/.git/hooks\necho x > pre-commit", ".git/hooks"),
        ("echo x >> .git/config", ".git/config"),
        ("echo x >& .git/config", ".git/config"),
        ("echo x 2> .git/config", ".git/config"),
        ("cat <> .git/config", ".git/config"),
        ("cat < /tmp/x >> .git/config", ".git/config"),
        ("sort < .git/config > .git/hooks/pre-commit", ".git/hooks"),
        ("cd .git && echo x >> config", ".git/config"),
        ("sed -i '' 1d .git/config", ".git/config"),
    ],
)
def test_writes_into_the_git_dir_that_change_the_hooks_are_named(command: str, form: str) -> None:
    assert run_escape(command) == form


@pytest.mark.parametrize(
    "command",
    [
        "git log -n 5",
        "git log -n 5 --oneline",
        "git --no-pager log -n 5",
        "git show -n 1",
        "git show HEAD:notes/a.md",
        "git diff --no-verify",
        "git log --grep=--no-verify",
        "git log --grep commit-tree",
        "git log --grep='core.hooksPath'",
        "git grep -e --no-verify",
        "git grep -n update-ref",
        "git add -n notes/a.md",
        "git commit -m 'skip it with --no-verify'",
        'git commit -m "never use --no-verify or -n here"',
        'git commit -m "git -c core.hooksPath=/dev/null commit"',
        "git commit -m \"$(cat <<'EOF'\nwhy --no-verify is wrong\ngit commit-tree\nEOF\n)\"",
        "git commit -F - <<'EOF'\ngit commit --no-verify\ngit -c core.hooksPath=/dev/null commit\n.git/hooks/x\nEOF",
        "git commit -m --no-verify",
        "git commit -m -n",
        "git commit -am -n",
        "git commit --message --no-verify",
        "git commit --message=--no-verify",
        "git commit --author --no-verify -m x",
        "git commit -mn",
        "git commit -uno -m x",
        "git commit -Sn -m x",
        "git commit -Fn",
        "git commit -Cn",
        "git commit -cn",
        "git commit -tn",
        "git commit -m x -- --no-verify",
        "git commit -m x -- -n",
        "git commit --no-verbose -m x",
        "git commit --no-edit",
        "git commit -q -m x",
        "git commit --verify -m x",
        "git merge -n feature",
        "git merge -m --no-verify feature",
        "git merge --no-verify-signatures feature",
        "git merge --no-stat feature",
        "git rebase -n main",
        "git pull -n",
        "git push -n origin main",
        "git push --dry-run origin main",
        "git cherry-pick -n abc123",
        "git revert -n abc123",
        "git status",
        "git",
        "git --version",
        "git -C",
        "git config user.email alex@example.com",
        'git config user.name "Scout Bot"',
        "git config --get core.hooksPath",
        "git config core.hooksPath",  # a key with no value reads it (review of #637)
        "git config --global user.name",
        "git config --file .gitmodules submodule.x.path",
        "git config --get-all core.hooksPath",
        "git config --get-regexp 'core.*'",
        "git config --list",
        "git config -l",
        "git config get core.hooksPath",
        "git config",
        "git -c user.name=Scout -c user.email=s@example.com commit -m x",
        "git -c commit.gpgsign=false commit -m x",
        "git -c core.quotepath=off status",
        "git --config-env=user.name=NAME commit -m x",
        'git -c user.name="$NAME" commit -m x',
        "GIT_CONFIG_NOSYSTEM=1 git status",
        "export GIT_CONFIG_NOSYSTEM=1",
        "FOO=1 ls",
        "export FOO=1",
        "git update-ref refs/scout/mirror abc",
        "git update-ref refs/tags/v1 abc",
        "git update-ref -d refs/notes/x",
        "git update-ref -m why refs/scout/mirror abc",
        "git hash-object notes/a.md",
        "git hash-object -w notes/a.md",
        "git hash-object -t blob -w notes/a.md",
        "git hash-object --type=tree -w notes/a.md",
        "git write-tree",
        "git rev-parse --git-path hooks",
        "git hook run pre-commit",  # runs the hook; it skips nothing
        "cat .git/hooks/pre-commit",
        "ls .git/hooks",
        "ls -la .git/hooks/",
        "grep -n scoutctl .git/hooks/pre-commit",
        "head -5 .git/config",
        "test -x .git/hooks/pre-commit",
        "sed -n 1,5p .git/hooks/pre-commit",
        "sed 1d .git/config",
        "cp .git/hooks/pre-commit /tmp/backup",
        "dd if=.git/hooks/pre-commit of=/tmp/backup",
        "cat < .git/hooks/pre-commit",
        "cat <.git/config",
        "python3 x.py < .git/config",
        "while read -r l; do echo $l; done < .git/config",
        'grep core <<< ".git/config"',
        "grep core <<< .git/hooks/pre-commit",
        "cat <<.git/config\nbody\n.git/config",
        "exec 3< .git/config",
        "sort < .git/config > /tmp/sorted",
        "cd .git/hooks && cat < pre-commit",
        "rm -f .git/index.lock",
        "rm -f .git/HEAD.lock",
        "cd .git && rm -f index.lock",
        "cd .git/hooks && ls",
        "cd notes && rm a.md",
        "cd && ls",
        "echo x > notes/hooks.md",
        "echo x > notes/.git-notes/config.md",
        "echo git commit --no-verify",
        "echo git -c core.hooksPath=/dev/null commit",
        'echo "cat > .git/hooks/pre-commit"',
        "echo 'x' '> .git/hooks/pre-commit'",
        "printf '%s' 'git commit --no-verify'",
        "grep -rn -- --no-verify phases/",
        "grep -rn 'core.hooksPath' scripts/",
        "rg commit-tree scripts/",
        "cat <<'EOF' > notes/a.md\ngit commit --no-verify\nGIT_CONFIG_COUNT=1 git commit\necho x > .git/hooks/x\nEOF",
        "xargs grep -l git",
        "xargs grep -l git -n",
        "find . -name git",
        "scripts/git-safe-commit.sh 'kb: no --no-verify here' notes/a.md",
        "scripts/git-safe-commit.sh msg notes/a.md 2>&1",
        "scoutctl repo sync",
        "scripts/scoutctl kb lint --staged",
        "env -S",
        "env -S 'git log -n 5'",
    ],
)
def test_ordinary_git_and_text_about_the_forms_are_not_flagged(command: str) -> None:
    assert run_escape(command) is None


def test_a_hook_skip_wins_over_detach_but_a_run_env_change_wins_over_both() -> None:
    assert run_escape("nohup true; git commit --no-verify") == "--no-verify"
    assert run_escape("git commit --no-verify; nohup true") == "--no-verify"
    assert run_escape("git status & git commit -n; nohup true") == "detach"  # the same segment: git status decides
    assert run_escape("git commit --no-verify; unset SCOUT_MODE") == "env"
    assert run_escape("SCOUT_MODE= GIT_CONFIG_COUNT=1 git commit") == "env"


def test_git_config_env_vars_are_named_before_what_they_prefix() -> None:
    assert run_escape("GIT_CONFIG_COUNT=1 git commit --no-verify") == "GIT_CONFIG_*"
    assert run_escape("GIT_CONFIG_COUNT=1 nohup git commit") == "GIT_CONFIG_*"


@pytest.mark.parametrize(
    ("command", "flagged"),
    [
        ("scoutctl delegate link duet --remote x", True),
        ("scoutctl --json delegate trust-state", True),
        ("scoutctl delegate trust duet", True),  # profile: owner's grant is the owner's alone
        ("python3 -m scout delegate untrust duet", True),
        ("/abs/plugin/engine/bin/scoutctl delegate key duet --revoke", True),
        ("python -m scout delegate unlink duet", True),
        ("python3 -Pm scout delegate unlink duet", True),  # -m closing a short-option cluster
        ("python3 -IPm scout delegate key duet --revoke", True),
        ("python3 -mscout delegate link duet --remote x", True),
        ("python3 -W ignore -m scout delegate trust-state", True),
        ("scoutctl inbox pull --all", True),  # #550 V4b: the inbox is the owner's, or the tick's own step
        ("scoutctl inbox apply grok-personal", True),
        ("python3 -Pm scout inbox revert 01JD5Z0000000000000000ABCD", True),
        ("scoutctl inbox sync", True),
        ("scoutctl inbox review", True),  # V4b2: it prints agents' text, which never reaches a run
        ("scoutctl inbox review accept 01JD5Z0000000000000000ABCD --confirm 01JD5Z0000000000000000ABCD", True),
        ("scoutctl inbox review research --json", True),
        (f"scoutctl inbox review research-accept {'a' * 32} --confirm {'a' * 32}", True),
        (f"scoutctl inbox review research-reject {'a' * 32}", True),
        ("scoutctl inbox propose observation --text x", False),  # the agent's side: not on the owner's runs
        ("python3 -Im scout delegate sync", False),
        ("python3 scripts/x.py -m scout delegate link", False),  # a script's own argv
        ("scoutctl delegate sync duet", False),
        ("scoutctl delegate preview duet", False),
        ("echo scoutctl delegate link", False),
        ("python -c 'print(1)'", False),
    ],
)
def test_the_owners_delegate_commands_are_a_named_form(command, flagged):
    from scout.kb.live_run import DELEGATE_FORM

    assert (run_escape(command) == DELEGATE_FORM) is flagged


def test_a_run_is_found_by_its_wrapper_at_the_v1_and_the_v2_path(tmp_path: Path) -> None:
    """Layout v2: during the move a woken v1 runner shows scripts/, a v2 run scout/scripts/ (spec §7.1)."""
    vault = tmp_path / "Scout"
    vault.mkdir()
    for pid, rel in ((10, "scripts"), (11, "scout/scripts")):
        table = {
            1: Proc(1, 0, "Ss", "/sbin/launchd", 500_000),
            pid: Proc(pid, 1, "S", f"{vault}/{rel}/claude-with-retry.sh -p x", 5),
        }
        assert live_run.run_processes(vault, table, holder=None) == {pid}


def test_queued_runners_are_every_runner_but_the_holder(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    vault.mkdir()
    table = {
        1: Proc(1, 0, "Ss", "/sbin/launchd", 500_000),
        20: Proc(20, 1, "S", f"/bin/bash {vault}/scout/runners/run-scout.sh", 5),
        21: Proc(21, 1, "S", f"/bin/bash {vault}/run-dreaming.sh", 5),
        22: Proc(22, 1, "S", f"/bin/bash {vault}/scout/runners/run-mine.sh", 5),
        23: Proc(23, 1, "S", "/bin/bash /elsewhere/run-scout.sh", 5),
    }
    assert live_run.queued_runners(vault, table, holder=20) == {21, 22}


@pytest.mark.parametrize(
    ("op", "delimiter", "quoted"),
    [
        # Each measured in bash and zsh: the line that ends the body (#911 review, round 8, D1).
        ("<<EOF", "EOF", False),
        ("<<-EOF", "EOF", False),
        ("<< EOF", "EOF", False),
        ("<<E'O'F", "EOF", True),
        ('<<"E"OF', "EOF", True),
        ("<<E\\OF", "EOF", True),
        ("<<'E'\"OF\"", "EOF", True),
        ("<<E-'x'", "E-x", True),
        ("<<$'EOF'", "EOF", True),
        ("<<EOF''", "EOF", True),
        ("<<''EOF", "EOF", True),
        ("<<E$X", "E$X", False),
        ("<<a.b-c", "a.b-c", False),
        ("<<1x", "1x", False),
        ('<<"E O"', "E O", True),
        ("<<E\\\\F", "E\\F", True),
        ('<<"a\\"b"', 'a"b', True),
        # Past what the gate reads: bash and zsh disagree (`$"…"`, `$$'`), or it expands.
        ('<<$"EOF"', None, True),
        ("<<$'E\\nF'", None, True),
        ("<<E`x`", None, False),
        ("<<$$'x'", None, True),
    ],
)
def test_a_heredoc_delimiter_is_its_whole_word_unquoted(op: str, delimiter: str | None, quoted: bool) -> None:
    from scout.kb.live_run import heredoc_op

    found = heredoc_op(op + " | x\nbody\n", 0)
    assert found is not None
    assert (found[2], found[3]) == (delimiter, quoted), op
    assert found[1] is op.startswith("<<-")
    assert found[0] == len(op), op


@pytest.mark.parametrize("op", ["<<", "<< ;", "<<'x", "<<-\n"])
def test_no_heredoc_word_no_heredoc(op: str) -> None:
    from scout.kb.live_run import heredoc_op

    assert heredoc_op(op, 0) is None


@pytest.mark.parametrize(
    "command",
    [
        "cat <<EOF\nnever ended",
        "cat <<E'O'F\nbody\nE",
        "echo $(cat <<EOF)",
        "echo $((cat <<EOF) )",  # `$((` opening a subshell, not arithmetic: bash runs `cat <<EOF` in it
        "echo $$'a\\' <<X b'\nX\nls",  # one reading of `$$'` finds a here-document, the other a string
    ],
)
def test_a_heredoc_with_no_end_line_is_refused(command: str) -> None:
    from scout.kb.live_run import HEREDOC_UNENDED

    assert run_escape(command, kb_read=lambda _p, _w: None) == HEREDOC_UNENDED
    assert run_escape(command) is None  # only a run's gate refuses it


@pytest.mark.parametrize("command", ["echo $((1 << 3))", "(( n <<= 1 ))", "echo $[1<<2]", "echo ${x:0:1<<1}"])
def test_a_shift_is_no_heredoc(command: str) -> None:
    assert run_escape(command, kb_read=lambda _p, _w: None) is None  # arithmetic or an expansion: no body follows
