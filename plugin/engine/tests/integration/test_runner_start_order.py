"""The runners start in a cheap-first order: lock, gates, sign-in check, then the pre-session hooks (#922).

Renders each runner with its real ``scripts/scout-lock.sh`` and ``scripts/run-outcome.sh``, stub hooks that
record that they ran, a stub ``claude-with-retry.sh`` (records what the session was handed) and a ``scoutctl``
that sends ``run-start`` to the real engine and answers the other gates itself. The sign-in check is the real
one: it calls a fake ``claude`` that answers OK or says the login was rejected. A fake ``security`` keeps the
real Keychain out of it; HOME is a per-test temp dir (conftest).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scout import __version__, layout, run_start, run_steps
from tests._gate_probe import runner_state_env

REPO_ROOT = Path(__file__).resolve().parents[3]  # …/plugin
TEMPLATES = REPO_ROOT / "templates"
RUNNERS = [
    ("run-scout.sh.tmpl", "morning-briefing"),
    ("run-dreaming.sh.tmpl", "dreaming-nightly"),
    ("run-research.sh.tmpl", "research"),
    ("run-respond.sh.tmpl", "respond"),
]
RUN_TIMEOUT_S = 120  # a ceiling for a hang, not a speed check
REJECTED = "Invalid authentication credentials"


def _kind(name: str) -> str:
    return name.removeprefix("run-").removesuffix(".sh.tmpl")


def _exec(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _render(tmpl: Path, scout_dir: Path, scoutctl: Path, claude: Path) -> str:
    text = tmpl.read_text(encoding="utf-8")
    for placeholder, value in {
        "{{SCOUT_DIR}}": str(scout_dir),
        "{{CLAUDE_BIN}}": str(claude),
        "{{SCOUTCTL_BIN}}": str(scoutctl),
        "{{INSTANCE_NAME_LOWER}}": "scout",
        "{{INSTANCE_NAME}}": "Scout",
        "{{MAX_BUDGET}}": "25",
        "{{USER_NAME}}": "Alex",
        "{{USER_SLACK_ID}}": "U0123456789",
    }.items():
        text = text.replace(placeholder, value)
    assert "{{" not in text
    return text


class Rig:
    def __init__(self, tmp_path: Path, name: str, *, login: str = "ok") -> None:
        self.root = tmp_path
        self.name = name
        self.vault = tmp_path / "Scout"
        (self.vault / ".scout-logs").mkdir(parents=True)
        (self.vault / "scout" / "brain").mkdir(parents=True)  # a layout v2 vault: the engine finds the hooks there
        self.ran = tmp_path / "hooks-ran"
        self.session_env = tmp_path / "session.env"
        self.claude = _exec(
            tmp_path / "bin" / "claude",
            "#!/bin/bash\n" + ('echo "OK"\nexit 0\n' if login == "ok" else f'echo "{REJECTED}"\nexit 1\n'),
        )
        self.scoutctl = _exec(
            tmp_path / "bin" / "scoutctl",
            "#!/bin/bash\n"
            'if [ "$1" = run-start ]; then\n'
            '  [ "${SCOUT_TEST_OLD_ENGINE:-}" = 1 ] && { echo "No such command \'run-start\'." >&2; exit 2; }\n'
            '  [ -n "${SCOUT_TEST_RUN_START_EXIT:-}" ] && exit "$SCOUT_TEST_RUN_START_EXIT"\n'
            f'  exec "{sys.executable}" -P -m scout.cli "$@"\n'
            "fi\n"
            'if [ "$1" = model ] && [ "$2" = resolve ]; then echo opus; exit 0; fi\n'
            'if [ "$1" = agent-runtime ] && [ "$2" = resolve ]; then echo claude-code; exit 0; fi\n'
            'if [ "$1" = agent-runtime ] && [ "$2" = check ]; then exit 2; fi\n'
            '[ "$1" = run-queue ] && exit 3\n'
            "exit 0\n",
        )
        fake = tmp_path / "fakebin"
        _exec(fake / "security", "#!/bin/bash\nexit 44\n")  # no stored token, and never the real Keychain
        for n in ("osascript", "notify-send"):
            _exec(fake / n, "#!/bin/bash\ncat > /dev/null\n")
        self.path = f"{fake}{os.pathsep}{os.environ['PATH']}"
        self.script = _exec(
            self.vault / name.removesuffix(".tmpl"), _render(TEMPLATES / name, self.vault, self.scoutctl, self.claude)
        )
        for helper in ("scout-lock.sh", "run-outcome.sh"):
            _exec(
                self.vault / "scout" / "scripts" / helper,
                _render(TEMPLATES / "scripts" / f"{helper}.tmpl", self.vault, self.scoutctl, self.claude),
            )
        lock = self.vault / ".scout-logs" / ".scout-session.lock"
        for hook in run_start.HOOKS:
            # Each hook says it ran, and whether the session lock was held while it did.
            _exec(
                self.vault / hook.path,
                "#!/bin/bash\n"
                f'echo "{hook.name} $* lock=$([ -s "{lock}" ] && echo held || echo free)" >> "{self.ran}"\n',
            )
        _exec(
            self.vault / "scout" / "scripts" / "claude-with-retry.sh",
            "#!/bin/bash\n"
            f'printf "login=%s hooks=%s timeouts=%s\\n" "${{SCOUT_LOGIN_REFRESH-unset}}" '
            f'"${{SCOUT_PRE_SESSION_HOOKS-unset}}" "${{SCOUT_HOOK_TIMEOUTS-unset}}" > "{self.session_env}"\n'
            "exit 0\n",
        )
        self.budget(ok=True)

    def budget(self, *, ok: bool) -> None:
        _exec(
            self.vault / "scout" / "scripts" / "budget-check.sh",
            "#!/bin/bash\n" + ("exit 0\n" if ok else "echo over\nexit 1\n"),
        )

    def run(self, slot: str, **extra: str) -> subprocess.CompletedProcess[str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_") and k != "CLAUDE_CODE_OAUTH_TOKEN"}
        env.update(PATH=self.path, SCOUT_RUN_SANDBOX="off", SCOUT_LOCK_WAIT_SECS="0", SCOUT_FORCE_MODE=slot, **extra)
        env.update(runner_state_env(self.root))  # the login refresh's lock stays out of the real owner store
        return subprocess.run([str(self.script)], env=env, capture_output=True, text=True, timeout=RUN_TIMEOUT_S)

    def hooks_ran(self) -> list[str]:
        return self.ran.read_text(encoding="utf-8").splitlines() if self.ran.exists() else []

    def ledger(self) -> list[dict]:
        path = self.vault / ".scout-logs" / "run-outcomes.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]

    def log(self) -> str:
        return "".join(p.read_text(encoding="utf-8") for p in (self.vault / ".scout-logs").glob("*.log"))

    def starts(self) -> list[str]:
        return [r["step"] for r in run_steps.read(self.vault) if r["event"] == "start"]


def _ran_names(rig: Rig) -> list[str]:
    return [line.split()[0] for line in rig.hooks_ran()]


@pytest.mark.parametrize(
    "engine",
    [{}, {"SCOUT_TEST_OLD_ENGINE": "1"}, {"SCOUT_TEST_RUN_START_EXIT": "1"}],
    ids=["engine", "old_engine", "engine_crashed"],
)
@pytest.mark.parametrize(("name", "slot"), RUNNERS)
def test_a_budget_skipped_run_starts_no_hook_but_makes_todays_file(
    tmp_path: Path, name: str, slot: str, engine: dict[str, str]
) -> None:
    """No sign-in check and no pre-session hook, but today's action-items file, with the lock held: every run that
    got the lock made it before #922, and no session or app surface should see a missing list. When
    `run-start materialize` crashes, the runner runs the script itself, as when the engine has no `run-start`."""
    rig = Rig(tmp_path, name)
    rig.budget(ok=False)

    # A run started from inside another run's session inherits that run's brain stamp (#930).
    result = rig.run(slot, **engine, SCOUT_BRAIN_SHA256="0" * 64, SCOUT_BRAIN_BYTES="1", SCOUT_PLUGIN_VERSION="0.0.1")

    assert result.returncode == 0, result.stderr
    assert _ran_names(rig) == ["materialize_daily_file"]
    assert all(line.endswith("lock=held") for line in rig.hooks_ran())
    assert not rig.session_env.exists()
    (row,) = rig.ledger()
    assert row["outcome"] == "skipped_budget"
    assert not {"brain_sha256", "brain_bytes", "plugin_version"} & set(row)  # no session, so no brain was read
    starts = rig.starts()
    assert "sign_in_check" not in starts
    assert set(run_start.HOOK_NAMES) & set(starts) == {"materialize_daily_file"}
    assert starts.index("budget_check") < starts.index("materialize_daily_file")


@pytest.mark.parametrize(("name", "slot"), RUNNERS)
def test_a_rejected_login_starts_no_hook_but_makes_todays_file(tmp_path: Path, name: str, slot: str) -> None:
    rig = Rig(tmp_path, name, login="rejected")

    result = rig.run(slot)

    assert result.returncode == 0, result.stderr
    assert _ran_names(rig) == ["materialize_daily_file"]
    assert all(line.endswith("lock=held") for line in rig.hooks_ran())
    starts = rig.starts()
    assert set(run_start.HOOK_NAMES) & set(starts) == {"materialize_daily_file"}
    assert starts.index("sign_in_check") < starts.index("materialize_daily_file")
    # The session still starts, so the wrapper's auth alert and failure class work as before, and it is told the
    # check's outcome instead of refreshing the login a second time.
    assert rig.session_env.read_text(encoding="utf-8") == "login=rejected hooks=skipped_sign_in timeouts=\n"
    (row,) = rig.ledger()
    assert row["pre_session_hooks"] == "skipped_sign_in"
    assert "hook_timeouts" not in row
    assert "pre-session hooks were not started, but for today's action-items file" in rig.log()


@pytest.mark.parametrize(("name", "slot"), RUNNERS)
def test_the_start_order(tmp_path: Path, name: str, slot: str) -> None:
    """Lock first (the hooks write what the holder's session reads), then the gates, the sign-in check, the hooks
    and the session."""
    rig = Rig(tmp_path, name)
    brain = f"# {name}: the brain\n".encode()
    (rig.vault / layout.brain_path(run_start.BRAIN_FILES[_kind(name)].removesuffix(".md"))).write_bytes(brain)

    result = rig.run(slot, SCOUT_BRAIN_SHA256="0" * 64, SCOUT_BRAIN_BYTES="1")  # inherited from another run: dropped

    assert result.returncode == 0, result.stderr
    starts = rig.starts()
    want_hooks = list(run_start.RUNNER_HOOKS[_kind(name)])
    order = ["lock", "lease", "budget_check", "gate_probe", "model_resolve", "sign_in_check", *want_hooks, "session"]
    assert [s for s in starts if s in order] == order, starts
    # Every hook ran while this run held the session lock, with the run's own hook mode.
    mode = run_start.hook_mode(_kind(name), slot)
    ran = rig.hooks_ran()
    assert [line.split()[0] for line in ran] == want_hooks
    assert all(line.endswith("lock=held") for line in ran)
    if "kb_pre_filter" in want_hooks:
        assert ran[0] == f"kb_pre_filter {mode} lock=held"
    assert rig.session_env.read_text(encoding="utf-8") == "login=ok hooks=ran timeouts=\n"
    (row,) = rig.ledger()
    assert row["outcome"] == "ok" and "hook_timeouts" not in row and "pre_session_hooks" not in row
    # Which brain the session was given, and the plugin version (#930).
    assert (row["brain_sha256"], row["brain_bytes"]) == (hashlib.sha256(brain).hexdigest(), len(brain))
    assert row["plugin_version"] == __version__


def test_a_hook_past_its_budget_is_stopped_and_the_run_goes_on(tmp_path: Path) -> None:
    rig = Rig(tmp_path, "run-scout.sh.tmpl")
    pids = tmp_path / "pids"
    _exec(
        rig.vault / "scout" / "scripts" / "cc-session-cache.sh",
        f'#!/bin/bash\nsleep 300 &\necho "$! $$" > "{pids}"\nwait\n',
    )
    (rig.vault / "scout-config.yaml").write_text(
        "run_start:\n  hook_timeouts_s:\n    cc_session_cache: 1\n", encoding="utf-8"
    )
    bystander = subprocess.Popen(["sleep", "300"], start_new_session=True)
    try:
        started = time.monotonic()
        result = rig.run("morning-briefing")
        assert result.returncode == 0, result.stderr
        assert time.monotonic() - started < 60
        # The hook and the child it left are gone; nothing outside its group was touched.
        child, leader = (int(p) for p in pids.read_text(encoding="utf-8").split())
        for pid in (child, leader):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                pytest.fail(f"pid {pid} outlived its hook's budget")
        assert bystander.poll() is None
    finally:
        bystander.kill()
        bystander.wait()
    # The hooks after it still ran, and so did the session, told which hook timed out.
    assert [line.split()[0] for line in rig.hooks_ran()] == [
        "kb_pre_filter",
        "pre_session_data",
        "materialize_daily_file",
    ]
    assert rig.session_env.read_text(encoding="utf-8") == "login=ok hooks=ran timeouts=cc_session_cache\n"
    (row,) = rig.ledger()
    assert row["outcome"] == "ok" and row["hook_timeouts"] == ["cc_session_cache"]
    ends = {r["step"]: r for r in run_steps.read(rig.vault) if r["event"] == "end"}
    assert ends["cc_session_cache"]["status"] == "timed_out" and ends["cc_session_cache"]["timeout_s"] == 1
    assert "cc_session_cache ran past its 1 s budget" in rig.log()


@pytest.mark.parametrize(("name", "slot"), RUNNERS)
def test_an_engine_without_run_start_runs_the_hooks_untimed(tmp_path: Path, name: str, slot: str) -> None:
    rig = Rig(tmp_path, name)

    result = rig.run(slot, SCOUT_TEST_OLD_ENGINE="1")

    assert result.returncode == 0, result.stderr
    assert [line.split()[0] for line in rig.hooks_ran()] == list(run_start.RUNNER_HOOKS[_kind(name)])
    # No check was made here: the wrapper refreshes the login itself.
    assert rig.session_env.read_text(encoding="utf-8") == "login=unset hooks=ran timeouts=\n"
    assert "running them untimed" in rig.log()
    starts = rig.starts()
    assert starts.index(run_start.RUNNER_HOOKS[_kind(name)][0]) < starts.index("session")


@pytest.mark.parametrize("code", [129, 130, 143])
@pytest.mark.parametrize(("name", "slot"), RUNNERS)
def test_a_run_stopped_during_the_start_ends_there(tmp_path: Path, name: str, slot: str, code: int) -> None:
    """A HUP, a Ctrl-C (a run started by hand) or a TERM: the engine stops the hook in its own group and exits
    128 + the signal, and the runner ends there instead of running the hooks again untimed."""
    rig = Rig(tmp_path, name)

    result = rig.run(slot, SCOUT_TEST_RUN_START_EXIT=str(code))

    assert result.returncode == code, result.stderr
    assert rig.hooks_ran() == []
    assert not rig.session_env.exists()
    assert f"stopped by signal {code - 128}" in rig.log()
    assert "running them untimed" not in rig.log()
    # The schedule tick reads this end to tell a run a signal killed from one that finished (#919).
    (end,) = [r for r in run_steps.read(rig.vault) if r["step"] == "run" and r["event"] == "end"]
    assert (end["status"], end["exit_code"]) == ("failed", code)


@pytest.mark.parametrize("code", [1, 134, 137, 139])
@pytest.mark.parametrize(("name", "slot"), RUNNERS)
def test_a_failed_start_step_runs_the_hooks_untimed(tmp_path: Path, name: str, slot: str, code: int) -> None:
    """An engine bug (exit 1) or a crash (SIGABRT, a kill for memory, SIGSEGV) isn't an old engine or a stopped
    run: the session still starts, never without its hooks. They run untimed, as before #922, and the ledger
    says the start step failed."""
    rig = Rig(tmp_path, name)

    result = rig.run(slot, SCOUT_TEST_RUN_START_EXIT=str(code))

    assert result.returncode == 0, result.stderr
    assert _ran_names(rig) == list(run_start.RUNNER_HOOKS[_kind(name)])
    assert all(line.endswith("lock=held") for line in rig.hooks_ran())
    assert rig.session_env.read_text(encoding="utf-8") == "login=unset hooks=failed timeouts=\n"
    (row,) = rig.ledger()
    assert row["pre_session_hooks"] == "failed"
    log = rig.log()
    assert f"`scoutctl run-start` failed (exit {code})" in log and "running them untimed instead" in log
    assert "stopped by signal" not in log
    starts = rig.starts()
    assert starts.index(run_start.RUNNER_HOOKS[_kind(name)][-1]) < starts.index("session")


def test_ctrl_c_during_a_hook_ends_the_run_and_stops_the_hook(tmp_path: Path) -> None:
    """A real SIGINT to the runner's process group, as Ctrl-C sends it: the hook, in a group of its own, gets none,
    so the engine stops it and exits 130, and the runner ends there.

    The runner starts with SIGINT at its default, as in a terminal: under `&` or nohup this test's own SIGINT may be
    ignored, and a shell never un-ignores one it started with."""
    rig = Rig(tmp_path, "run-scout.sh.tmpl")
    pid_file = tmp_path / "hook.pid"
    _exec(rig.vault / "scout" / "hooks" / "kb-pre-filter.sh", f'#!/bin/bash\necho $$ > "{pid_file}"\nexec sleep 300\n')
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_") and k != "CLAUDE_CODE_OAUTH_TOKEN"}
    env.update(PATH=rig.path, SCOUT_RUN_SANDBOX="off", SCOUT_LOCK_WAIT_SECS="0", SCOUT_FORCE_MODE="morning-briefing")
    env.update(runner_state_env(tmp_path))
    runner = subprocess.Popen(
        [str(rig.script)],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    hook_pid = 0
    hook_gone = False
    try:
        deadline = time.monotonic() + RUN_TIMEOUT_S
        while not (pid_file.exists() and pid_file.read_text(encoding="utf-8").strip()):
            assert runner.poll() is None, runner.stderr.read() if runner.stderr else ""
            assert time.monotonic() < deadline, "the hook never started"
            time.sleep(0.05)
        hook_pid = int(pid_file.read_text(encoding="utf-8"))
        os.killpg(runner.pid, signal.SIGINT)
        returncode = runner.wait(timeout=RUN_TIMEOUT_S)
    finally:
        if runner.poll() is None:
            os.killpg(runner.pid, signal.SIGKILL)
            runner.wait()
        hook_gone = _gone_or_killed(hook_pid)
    # The engine exits 130. A bash with "wait and cooperative exit" for command substitution then exits 130
    # itself; macOS's /bin/bash 3.2 saw the SIGINT too and ends with it once the engine is done. Either way the
    # run ends here.
    assert returncode in (130, -signal.SIGINT), returncode
    assert hook_gone, "the hook outlived the stopped run"
    assert not rig.session_env.exists()
    assert "running them untimed" not in rig.log()
    assert _ran_names(rig) == []  # the stub hooks after it never started
    ends = {r["step"]: r for r in run_steps.read(rig.vault) if r["event"] == "end"}
    assert ends["kb_pre_filter"]["status"] != "ok"


def _gone_or_killed(pgid: int, after: float = 10.0) -> bool:
    """Whether the stand-in hook's group (its own: run_hook starts it so) ended within ``after`` seconds. One
    still there is KILLed, so a failing test leaves nothing running."""
    if pgid <= 1:
        return True
    deadline = time.monotonic() + after
    while time.monotonic() < deadline:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pgid, signal.SIGKILL)
    return False


def test_an_inherited_sign_in_result_never_reaches_the_wrapper(tmp_path: Path) -> None:
    """Only this run's own check may stand in for the wrapper's: not one in whatever started the runner."""
    rig = Rig(tmp_path, "run-dreaming.sh.tmpl")

    result = rig.run(
        "dreaming-nightly",
        SCOUT_TEST_OLD_ENGINE="1",
        SCOUT_LOGIN_REFRESH="ok",
        SCOUT_PRE_SESSION_HOOKS="skipped_sign_in",
        SCOUT_HOOK_TIMEOUTS="kb_pre_filter",
    )

    assert result.returncode == 0, result.stderr
    assert rig.session_env.read_text(encoding="utf-8") == "login=unset hooks=ran timeouts=\n"
    (row,) = rig.ledger()
    assert "pre_session_hooks" not in row and "hook_timeouts" not in row


@pytest.mark.parametrize(("name", "_slot"), RUNNERS)
def test_no_runner_starts_a_hook_itself(name: str, _slot: str) -> None:
    """Static: the hooks are started only through scout_prepare_session, after the budget gate."""
    text = (TEMPLATES / name).read_text(encoding="utf-8")
    for hook in run_start.HOOKS:
        assert hook.path.rsplit("/", 1)[-1] not in text, f"{name} still starts {hook.path}"
    lock = text.index("scout_step lock scout_lock_acquire")
    budget = text.index('BUDGET_CHECK="$SCOUT_DIR/scout/scripts/budget-check.sh"')
    gates = text.index("gates probe --cached")
    model = text.index("model resolve --slot")
    prepare = text.index("\nscout_prepare_session\n")
    session = text.index('"$SCOUT_DIR/scout/scripts/claude-with-retry.sh"')
    assert lock < budget < gates < model < prepare < session
    assert text.count("scout_prepare_session") == 1
