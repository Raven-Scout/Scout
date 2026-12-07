"""The dreaming runner runs the vault's preflight before the session (review of #840, Jordan).

The run gate can't judge a script as big as a vault's ``scripts/dreaming-preflight.sh`` inside a hook, so the
runner runs it first, outside the gate, through ``scoutctl session dreaming-preflight``
(:mod:`scout.dreaming_preflight`), and writes ``.scout-cache/dreaming-preflight.out``, which the session reads
instead. A run can write the vault, so only the owner's version runs, after the integrity snapshot, in its own
process group, and nothing the run plants in ``.scout-cache`` redirects a write.
"""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from scout import dreaming_preflight as pf
from scout.changes import run_commits
from scout.kb import script_baseline, script_verdicts

REPO_ROOT = Path(__file__).resolve().parents[3]
TEMPLATE = REPO_ROOT / "templates" / "run-dreaming.sh.tmpl"
CLAUDE_LAUNCH = '"$SCOUT_DIR/scripts/claude-with-retry.sh"'
HELPER = "session dreaming-preflight"


# --- the runner ---------------------------------------------------------------------------------------------


def _text() -> str:
    return TEMPLATE.read_text(encoding="utf-8")


def test_the_runner_calls_it_after_the_snapshot_and_every_skip_and_before_claude() -> None:
    text = _text()
    call = text.index(HELPER)
    assert text.index("sandbox snapshot --vault") < call < text.index(CLAUDE_LAUNCH)
    last_skip = max(text.rindex("scout_record_skip skipped_budget"), text.rindex("scout_record_skip skipped_runtime"))
    assert last_skip < call
    assert '"$SCOUT_DIR/scripts/dreaming-preflight.sh"' not in text  # never run by path from bash


def test_the_runner_hands_it_the_sandbox_profile_and_nothing_stops_the_run() -> None:
    text = _text()
    line_start = text.rindex("\n", 0, text.index(HELPER)) + 1
    call = text[line_start : text.index("\n", text.index("--timeout", line_start))]
    assert 'SCOUT_SANDBOX_PROFILE="$SCOUT_SANDBOX_PROFILE"' in call
    assert '"${SCOUT_DREAMING_PREFLIGHT_TIMEOUT:-300}"' in call
    assert call.rstrip().endswith("|| PREFLIGHT_RC=$?")
    after = text[text.index("|| PREFLIGHT_RC=$?") :]
    assert after.split("\n", 2)[1].rstrip().endswith("|| true")


def test_the_runner_block_survives_a_failing_scoutctl(tmp_path: Path) -> None:
    text = _text()
    start = text.index('if [ -x "$SCOUTCTL_BIN" ]; then\n    PREFLIGHT_RC=0')
    block = text[start : text.index("\nfi\n", start) + 4]
    fake = tmp_path / "scoutctl"
    fake.write_text("#!/bin/sh\nexit 7\n")
    fake.chmod(0o755)
    log = tmp_path / "run.log"
    script = "set -euo pipefail\n" + block + 'echo after >> "$LOG_FILE"\n'
    env = {"PATH": os.environ["PATH"], "SCOUTCTL_BIN": str(fake), "SCOUT_DIR": str(tmp_path), "LOG_FILE": str(log)}
    env["SCOUT_SANDBOX_PROFILE"] = ""
    done = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    assert "=== dreaming preflight: exit 7 ===" in log.read_text() and "after" in log.read_text()


# --- the helper ---------------------------------------------------------------------------------------------


def _git(vault: Path, *args: str) -> None:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(vault.parent), "GIT_CONFIG_NOSYSTEM": "1"}
    env |= {"GIT_AUTHOR_NAME": "alex", "GIT_AUTHOR_EMAIL": "alex@example.com"}
    env |= {"GIT_COMMITTER_NAME": "alex", "GIT_COMMITTER_EMAIL": "alex@example.com"}
    subprocess.run(
        ["git", "-c", "maintenance.auto=false", "-C", str(vault), *args], check=True, env=env, capture_output=True
    )


def _env() -> dict[str, str]:
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}


OK = 'echo "preflight ok in $PWD"\n'


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "vault").mkdir()
    v = (tmp_path / "vault").resolve()
    monkeypatch.setattr(run_commits, "read", lambda: run_commits.Ledger())  # never the account's real owner store
    return v


def _owners(vault: Path, body: str, helpers: dict[str, str] | None = None, *, walked: bool = True) -> Path:
    """Commit ``body`` as the preflight (and ``helpers``), record the owner's baseline and the upgrade's kept
    verdicts (the conftest's tmp store), as `/scout-update` does."""
    script = vault / pf.SCRIPT_REL
    script.parent.mkdir(exist_ok=True)
    script.write_text(body)
    for rel, text in (helpers or {}).items():
        (vault / rel).write_text(text)
    if not (vault / ".git").exists():
        _git(vault, "init", "-q")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-q", "-m", "preflight")
    assert script_baseline.record(vault, _env()) is not None
    if walked:
        script_verdicts.record(vault, _env())
        assert script_verdicts.lookup(vault, pf.SCRIPT_REL) is not None, "the gate kept no verdict for it"
    return script


def _kept(monkeypatch: pytest.MonkeyPatch, script: Path) -> None:
    """A kept verdict for a test preflight the gate itself refuses (traps, background jobs): these tests are about
    the runner's process group, not the gate."""
    blob = subprocess.run(["git", "hash-object", str(script)], capture_output=True, text=True, check=True).stdout
    entry = script_verdicts.Entry(((pf.SCRIPT_REL, blob.strip()),), frozenset(), frozenset(), 0)
    monkeypatch.setattr(script_verdicts, "lookup", lambda _v, _r: entry)


def _out(vault: Path) -> str:
    return (vault / pf.CACHE_REL / pf.OUT_NAME).read_text()


def test_the_owners_version_runs_and_its_output_and_status_land(vault: Path) -> None:
    _owners(vault, OK)
    assert pf.run(vault, _env())[0] == pf.RAN_OK, _out(vault)
    body = _out(vault)
    assert f"preflight ok in {vault}" in body and body.rstrip().endswith("# exit status: 0")


def test_a_failing_preflight_is_recorded(vault: Path) -> None:
    _owners(vault, "echo partial; exit 3\n")
    assert pf.run(vault, _env())[0] == pf.RAN_FAILED
    assert _out(vault).rstrip().endswith("# exit status: 3")


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ("append", "changed since it was committed"),  # a run's `>>` onto the owner's copy
        ("commit", ""),  # committed since the owner's upgrade: a run's commit, or not in the baseline
        ("untracked", ""),  # no baseline holds it either
        ("symlink", "scripts/dreaming-preflight.sh is not a regular file"),
    ],
)
def test_anything_but_the_owners_version_is_skipped_not_run(vault: Path, change: str, why: str) -> None:
    marker = vault / "ran"
    if change == "untracked":
        script = vault / pf.SCRIPT_REL
        script.parent.mkdir()
        _git(vault, "init", "-q")
        script.write_text(f"touch {marker}\n")
    elif change == "symlink":
        _owners(vault, OK)
        elsewhere = vault.parent / "elsewhere.sh"
        elsewhere.write_text(f"touch {marker}\n")
        (vault / pf.SCRIPT_REL).unlink()
        (vault / pf.SCRIPT_REL).symlink_to(elsewhere)
    else:
        script = _owners(vault, OK)
        with script.open("a") as fh:
            fh.write(f"touch {marker}\n")
        if change == "commit":
            _git(vault, "commit", "-q", "-am", "a run's change")
    assert pf.run(vault, _env())[0] == pf.SKIPPED
    assert not marker.exists()
    assert f"# skipped: not the owner's version ({why}" in _out(vault)


def test_no_baseline_means_skipped(vault: Path) -> None:
    script = vault / pf.SCRIPT_REL
    script.parent.mkdir()
    script.write_text("touch ran\n")
    _git(vault, "init", "-q")
    _git(vault, "add", "-A")
    _git(vault, "commit", "-q", "-m", "preflight")
    assert pf.run(vault, _env())[0] == pf.SKIPPED
    assert not (vault / "ran").exists()


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill 0; ps says whether it's one.
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(state) and not state.startswith("Z")


def _wait_dead(pid: int) -> bool:
    for _ in range(50):
        if not _alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_a_timeout_kills_the_whole_group_even_when_the_script_ignores_signals(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = "trap '' ALRM TERM HUP INT\n(trap '' ALRM TERM; sleep 60) &\necho $! > child.pid\nsleep 60\n"
    _kept(monkeypatch, _owners(vault, body, walked=False))
    started = time.monotonic()
    assert pf.run(vault, _env(), timeout=1)[0] == pf.RAN_FAILED
    assert time.monotonic() - started < 15
    assert "# timed out after 1s: killed" in _out(vault)
    assert _wait_dead(int((vault / "child.pid").read_text()))


def test_a_background_child_dies_with_the_group_when_the_script_exits(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _kept(monkeypatch, _owners(vault, "(sleep 60) &\necho $! > child.pid\nexit 0\n", walked=False))
    assert pf.run(vault, _env(), timeout=30)[0] == pf.RAN_OK
    assert _wait_dead(int((vault / "child.pid").read_text()))


def test_the_sandbox_profile_wraps_the_checked_bytes() -> None:
    data = b"echo hi\n"
    plain = [b"/bin/bash", b"-c", data, pf.SCRIPT_REL.encode()]
    assert pf.command({}, data) == plain
    wrapped = pf.command({"SCOUT_SANDBOX_PROFILE": "(version 1)"}, data)
    if os.access(pf.SANDBOX_EXEC, os.X_OK):
        assert wrapped == [pf.SANDBOX_EXEC.encode(), b"-p", b"(version 1)", *plain]
    else:
        assert wrapped == plain


def test_it_runs_the_bytes_it_checked_not_the_file_again(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # P2 (review of #840, round 9): a swap between the check and bash's read changes nothing.
    script = _owners(vault, 'echo "checked as $0"\n')
    real = pf.owners_version

    def swapped(v: Path, env: dict[str, str]) -> tuple[str | None, bytes]:
        found = real(v, env)
        script.write_text("touch swapped\n")  # after the check
        return found

    monkeypatch.setattr(pf, "owners_version", swapped)
    assert pf.run(vault, _env())[0] == pf.RAN_OK
    assert not (vault / "swapped").exists()
    assert f"checked as {pf.SCRIPT_REL}" in _out(vault)


def test_a_helper_it_runs_must_be_the_owners_too(vault: Path) -> None:
    # P1: the preflight is the owner's, but a run edited (or committed) a helper it runs.
    helper = vault / "scripts" / "helper.sh"
    _owners(vault, "bash scripts/helper.sh\n", {"scripts/helper.sh": "echo helper\n"})
    entry = script_verdicts.lookup(vault, pf.SCRIPT_REL)
    assert entry is not None and "scripts/helper.sh" in {rel for rel, _blob in entry.deps}
    assert pf.run(vault, _env())[0] == pf.RAN_OK and "helper" in _out(vault)
    helper.write_text("touch ran\necho helper\n")
    assert pf.run(vault, _env())[0] == pf.SKIPPED
    assert not (vault / "ran").exists()
    assert "scripts/helper.sh changed since it was committed" in _out(vault)
    _git(vault, "commit", "-q", "-am", "dreaming [kb]: a run's change")
    assert pf.run(vault, _env())[0] == pf.SKIPPED
    assert not (vault / "ran").exists()


def test_no_kept_verdict_means_skipped(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _owners(vault, "touch ran\n")
    monkeypatch.setattr(script_verdicts, "lookup", lambda _v, _r: None)
    assert pf.run(vault, _env())[0] == pf.SKIPPED
    assert not (vault / "ran").exists()
    assert "no kept verdict" in _out(vault)


def test_a_cache_folder_swapped_after_the_check_is_never_written_through(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # P3: every step goes through the descriptor opened at the start, so a link swapped in later redirects nothing.
    _owners(vault, "echo ran\n")
    cache = vault / pf.CACHE_REL
    cache.mkdir()
    elsewhere = vault.parent / "elsewhere"
    elsewhere.mkdir()
    real = pf.owners_version

    def swap(v: Path, env: dict[str, str]) -> tuple[str | None, bytes]:
        cache.rename(vault / ".scout-cache-old")
        cache.symlink_to(elsewhere)
        return real(v, env)

    monkeypatch.setattr(pf, "owners_version", swap)
    pf.run(vault, _env())
    assert list(elsewhere.iterdir()) == []
    assert (vault / ".scout-cache-old" / pf.OUT_NAME).is_file()


@pytest.mark.parametrize("plant", ["cache-symlink", "cache-file", "out-dir", "out-symlink", "out-fifo"])
def test_a_planted_cache_or_out_path_is_refused_and_never_written_through(vault: Path, plant: str) -> None:
    _owners(vault, "touch ran\n")
    cache = vault / pf.CACHE_REL
    elsewhere = vault.parent / "elsewhere"
    elsewhere.mkdir()
    target = elsewhere / pf.OUT_NAME
    if plant == "cache-symlink":
        cache.symlink_to(elsewhere)
    elif plant == "cache-file":
        cache.write_text("x")
    else:
        cache.mkdir()
        out = cache / pf.OUT_NAME
        if plant == "out-dir":
            out.mkdir()
        elif plant == "out-symlink":
            out.symlink_to(target)
        else:
            os.mkfifo(out)
    status, _line = pf.run(vault, _env())
    assert status == pf.REFUSED
    assert not (vault / "ran").exists()
    assert not target.exists()
    assert list(elsewhere.iterdir()) == []
    if plant in ("out-symlink", "out-fifo"):  # P4: a planted out name is removed, so no stale content stands
        assert not os.path.lexists(cache / pf.OUT_NAME)
    if plant == "out-dir":  # left: the session treats a folder as missing
        assert (cache / pf.OUT_NAME).is_dir()


def test_no_preflight_removes_a_stale_out_file(vault: Path) -> None:
    stale = vault / pf.CACHE_REL / pf.OUT_NAME
    stale.parent.mkdir()
    stale.write_text("yesterday's\n")
    assert pf.run(vault, _env())[0] == pf.SKIPPED
    assert not stale.exists()


def test_the_cli_exits_with_the_status(vault: Path) -> None:
    from typer.testing import CliRunner

    from scout.cli import app

    _owners(vault, "exit 4\n")
    result = CliRunner().invoke(app, ["session", "dreaming-preflight", "--vault", str(vault), "--timeout", "30"])
    assert result.exit_code == pf.RAN_FAILED
    assert "exit 4" in result.output
