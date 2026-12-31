"""claude-with-retry.sh keeps the interactive login fresh beside a sandboxed run (#893).

A fake `scoutctl` stands in for the engine: `sandbox exec` runs the attempt, and `auth keep-login` notes its start and
its stop. No real login is touched.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests._run_failure import SH_RUN_FAILURE
from tests.integration.test_claude_with_retry_prerun_refresh import FAKE, Rig, _script, home

__all__ = ["home"]

VIEW = '{"scout_linux_view": 1}'  # started through `scoutctl sandbox exec`, on every system


def _engine(rig: Rig, *, refresh_rc: int = 0) -> Path:
    return _script(
        rig.root / "bin" / "scoutctl",
        SH_RUN_FAILURE + f'order="{rig.order}"\n'
        'case "$1 $2" in\n'
        f'  "auth refresh-login") echo "a line"; exit {refresh_rc} ;;\n'
        '  "auth keep-login") shift 2; trap \'echo "keeper stopped" >> "$order"; exit 0\' TERM\n'
        '    echo "keeper $*" >> "$order"; while :; do sleep 0.05; done ;;\n'
        '  "sandbox exec") shift 5; exec "$@" ;;\n'
        "esac\n"
        "exit 0\n",
    )


def _claude(rig: Rig, *, wait_for_keeper: bool, rc: int = 0) -> Path:
    wait = f'until grep -q "^keeper --" "{rig.order}" 2>/dev/null; do sleep 0.05; done\n' if wait_for_keeper else ""
    return _script(rig.root / "bin" / "claude", f'{wait}echo "claude" >> "{rig.order}"\necho done\nexit {rc}\n')


@pytest.mark.parametrize("rc", [0, 1])
def test_the_keeper_runs_beside_the_run_and_stops_with_it(tmp_path: Path, home: Path, rc: int) -> None:
    rig = Rig(tmp_path)
    claude = _claude(rig, wait_for_keeper=True, rc=rc)
    res = rig.run(claude, SCOUTCTL_BIN=str(_engine(rig)), SCOUT_SANDBOX_PROFILE=VIEW)
    assert res.returncode == rc, res.stderr
    started, ran, stopped = rig.calls()
    assert started.startswith("keeper --parent ") and started.endswith(f" --claude-bin {claude}")
    assert (ran, stopped) == ("claude", "keeper stopped")


@pytest.mark.parametrize(
    ("env", "refresh_rc"),
    [
        ({"SCOUT_SANDBOX_PROFILE": ""}, 0),  # the run can renew its login itself
        ({"CLAUDE_CODE_OAUTH_TOKEN": FAKE}, 0),
        ({"SCOUT_PRERUN_REFRESH": "0"}, 0),
        ({"SCOUT_AGENT_RUNTIME": "codex"}, 0),
        ({}, 5),  # Claude rejected the login: there is nothing to keep
    ],
)
def test_no_keeper_when_there_is_nothing_to_keep(tmp_path: Path, home: Path, env: dict, refresh_rc: int) -> None:
    rig = Rig(tmp_path)
    claude = _claude(rig, wait_for_keeper=False)
    env = {"SCOUT_SANDBOX_PROFILE": VIEW, **env}
    res = rig.run(claude, SCOUTCTL_BIN=str(_engine(rig, refresh_rc=refresh_rc)), **env)
    assert res.returncode == 0, res.stderr
    assert rig.calls() == ["claude"]


def test_an_engine_without_the_command_changes_nothing(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    engine = _script(
        tmp_path / "bin" / "scoutctl",
        'case "$1 $2" in\n  "auth refresh-login") echo ok; exit 0 ;;\n'
        '  "auth keep-login") echo "No such command" >&2; exit 2 ;;\n'
        '  "sandbox exec") shift 5; exec "$@" ;;\nesac\nexit 0\n',
    )
    res = rig.run(_claude(rig, wait_for_keeper=False), SCOUTCTL_BIN=str(engine), SCOUT_SANDBOX_PROFILE=VIEW)
    assert res.returncode == 0, res.stderr
    assert rig.calls() == ["claude"]
    assert "No such command" not in rig.text()


EXPIRED = "Failed to authenticate. API Error: 401 OAuth access token has expired."
BANNER = "=== Authentication failure (HTTP 401/403)"


def _expiring(rig: Rig, *, times: int = 1) -> Path:
    count = rig.root / "count"
    return _script(
        rig.root / "bin" / "claude",
        f'echo claude >> "{rig.order}"; echo x >> "{count}"\n'
        f'if [ "$(wc -l < "{count}")" -le {times} ]; then echo "{EXPIRED}"; exit 1; fi\necho done\n',
    )


def _logging_engine(rig: Rig, refresh_rc: int = 0) -> Path:
    engine = _engine(rig)
    body = engine.read_text(encoding="utf-8")
    old = '"auth refresh-login") echo "a line"; exit 0 ;;'
    assert old in body
    new = f'"auth refresh-login") echo refresh >> "$order"; echo "a line"; exit {refresh_rc} ;;'
    engine.write_text(body.replace(old, new), encoding="utf-8")
    return engine


def _steps(rig: Rig) -> list[str]:
    return [c for c in rig.calls() if not c.startswith("keeper")]


def test_a_token_that_ended_while_the_mac_slept_is_renewed_and_the_run_goes_on(tmp_path: Path, home: Path) -> None:
    """The runner's refresh was good before the sleep; the keeper's first check was still to come."""
    rig = Rig(tmp_path)
    res = rig.run(
        _expiring(rig),
        SCOUTCTL_BIN=str(_logging_engine(rig)),
        SCOUT_SANDBOX_PROFILE=VIEW,
        SCOUT_RETRY_MAX="2",
        SCOUT_LOGIN_REFRESH="ok",
    )
    assert res.returncode == 0, res.stderr
    assert _steps(rig) == ["claude", "refresh", "claude"]
    assert BANNER not in rig.text() and "Desktop notification sent." not in rig.text()


def test_a_second_expiry_tells_the_owner(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    res = rig.run(
        _expiring(rig, times=9),
        SCOUTCTL_BIN=str(_logging_engine(rig)),
        SCOUT_SANDBOX_PROFILE=VIEW,
        SCOUT_RETRY_MAX="4",
        SCOUT_LOGIN_REFRESH="ok",
    )
    assert res.returncode == 1
    assert _steps(rig) == ["claude", "refresh", "claude"]
    assert BANNER in rig.text()


def test_an_expired_token_on_a_login_that_has_ended_tells_the_owner(tmp_path: Path, home: Path) -> None:
    rig = Rig(tmp_path)
    res = rig.run(
        _expiring(rig),
        SCOUTCTL_BIN=str(_logging_engine(rig, 5)),
        SCOUT_SANDBOX_PROFILE=VIEW,
        SCOUT_RETRY_MAX="2",
        SCOUT_LOGIN_REFRESH="ok",
    )
    assert res.returncode == 1
    assert _steps(rig) == ["claude", "refresh"]
    assert BANNER in rig.text()


@pytest.mark.parametrize(
    "env",
    [
        {"SCOUT_SANDBOX_PROFILE": ""},  # the CLI could renew it itself, so the login has ended
        {"CLAUDE_CODE_OAUTH_TOKEN": FAKE},
        {"SCOUT_PRERUN_REFRESH": "0"},
        {"SCOUT_RETRY_MAX": "1"},
    ],
)
def test_an_expired_token_nothing_here_can_renew_tells_the_owner(tmp_path: Path, home: Path, env: dict) -> None:
    rig = Rig(tmp_path)
    env = {"SCOUT_SANDBOX_PROFILE": VIEW, "SCOUT_RETRY_MAX": "2", "SCOUT_LOGIN_REFRESH": "ok", **env}
    res = rig.run(_expiring(rig), SCOUTCTL_BIN=str(_logging_engine(rig)), **env)
    assert res.returncode == 1
    assert _steps(rig) == ["claude"]
    assert BANNER in rig.text()
