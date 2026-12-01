"""The suite never reaches the developer's real owner stores, in-process or from a process a test starts (review
of #831: test_lab_ops's spawned writers appended 150 rows per run to the real Lab comment record).

tests/conftest.py puts the per-test HOME in hook_paths.ACCOUNT_HOME_OVERRIDE; child processes inherit it. The
override is honoured only outside a scheduled run, so a run can't use it to point an owner store at its own folder.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scout.kb import hook_paths

ENGINE = str(Path(__file__).resolve().parents[2])
_PRINT_STORE = "from scout.lab import vouch; print(vouch.store_path())"


def _child_store(env: dict[str, str]) -> Path:
    out = subprocess.run(
        [sys.executable, "-c", _PRINT_STORE],
        env={**env, "PYTHONPATH": ENGINE},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return Path(out.stdout.strip())


def test_a_child_process_finds_the_record_under_the_test_home() -> None:
    home = Path(os.environ["HOME"])
    assert os.environ[hook_paths.ACCOUNT_HOME_OVERRIDE] == str(home)
    store = _child_store(dict(os.environ))
    assert store == home / ".local" / "state" / "scout" / hook_paths.RUN_BROKERS_NAME / "lab-owner-acts.jsonl"


def test_a_spawned_worker_finds_the_record_under_the_test_home() -> None:
    import multiprocessing

    ctx = multiprocessing.get_context("spawn")
    with ctx.Pool(1) as pool:
        store = Path(pool.apply(_store_path_str))
    assert store.is_relative_to(Path(os.environ["HOME"])), store


def _store_path_str() -> str:
    from scout.lab import vouch

    return str(vouch.store_path())


@pytest.mark.parametrize("run_env", [{"SCOUT_MODE": "research"}, {"SCOUT_READER": "autonomous"}, {"SCOUT_READER": ""}])
def test_the_override_is_ignored_in_a_scheduled_run(run_env: dict[str, str]) -> None:
    """A run's process (SCOUT_MODE set, or a reader other than exactly the owner: scout.kb.reader.is_scheduled) gets
    the account database's home whatever the override says, so it can't point the reader at a record it wrote."""
    env = {**os.environ, hook_paths.ACCOUNT_HOME_OVERRIDE: "/tmp/planted", **run_env}
    store = _child_store(env)
    assert store.is_relative_to(hook_paths.account_home_from_pwd()) and not store.is_relative_to(Path("/tmp/planted"))


def test_the_override_is_honoured_for_the_owner() -> None:
    env = {**os.environ, hook_paths.ACCOUNT_HOME_OVERRIDE: "/tmp/planted", "SCOUT_READER": "owner"}
    assert _child_store(env).is_relative_to(Path("/tmp/planted"))


def test_the_override_must_be_absolute() -> None:
    env = {**os.environ, hook_paths.ACCOUNT_HOME_OVERRIDE: "relative/home"}
    assert _child_store(env).is_relative_to(hook_paths.account_home_from_pwd())


# --- round 3: not the environment alone (the override is gated as the owner's writes are) -------------------------

# The real lookup: tests/conftest.py replaces hook_paths.account_home for every test, after this module is imported.
_REAL_ACCOUNT_HOME = hook_paths.account_home


@pytest.fixture
def planted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The override points at a folder a run could control; the environment says the owner; nothing is cached."""
    folder = tmp_path / "planted"
    monkeypatch.setenv(hook_paths.ACCOUNT_HOME_OVERRIDE, str(folder))
    monkeypatch.setenv("SCOUT_READER", "owner")
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    monkeypatch.setattr(hook_paths, "_OWNER_TREE", None)
    return folder


def _fake_ancestor(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    """Fake this process's ancestry: its parent is ``command`` (never a real process looked at or signalled)."""
    from scout.kb import live_run

    me, parent = os.getpid(), 4_000_001
    table = {
        me: live_run.Proc(me, parent, "S", "python3 -c 'from scout.lab import vouch; ...'", 1),
        parent: live_run.Proc(parent, 1, "S", command, 60),
    }
    monkeypatch.setattr(live_run, "process_table", lambda: table)


def test_the_override_is_honoured_in_a_plain_test_process(planted: Path) -> None:
    assert _REAL_ACCOUNT_HOME() == planted


def test_the_override_is_ignored_in_a_sandboxed_process(planted: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A child a run started with SCOUT_MODE unset still runs in the run's sandbox: its readers get the real home."""
    from scout.sandbox import broker

    monkeypatch.setattr(broker, "_sandboxed", lambda: True)
    assert _REAL_ACCOUNT_HOME() == hook_paths.account_home_from_pwd()


@pytest.mark.parametrize("ancestor", ["/bin/bash /v/scripts/claude-with-retry.sh research", "sandbox-exec -f p claude"])
def test_the_override_is_ignored_under_a_run_wrapper(
    planted: Path, monkeypatch: pytest.MonkeyPatch, ancestor: str
) -> None:
    """A child a run started with ``env={}``: its environment says the owner, its ancestry says a run."""
    from scout.sandbox import broker

    monkeypatch.setattr(broker, "_sandboxed", lambda: False)
    _fake_ancestor(monkeypatch, ancestor)
    assert _REAL_ACCOUNT_HOME() == hook_paths.account_home_from_pwd()


def test_the_override_is_ignored_when_the_check_cant_run(planted: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail closed: an unreadable process table, or a probe that breaks, ignores the override."""
    from scout.kb import live_run
    from scout.sandbox import broker

    def no_ps() -> None:
        raise OSError("ps")

    monkeypatch.setattr(broker, "_sandboxed", lambda: False)
    monkeypatch.setattr(live_run, "process_table", no_ps)
    assert _REAL_ACCOUNT_HOME() == hook_paths.account_home_from_pwd()

    def broken() -> None:
        raise RuntimeError("probe")

    monkeypatch.setattr(hook_paths, "_OWNER_TREE", None)
    monkeypatch.setattr(broker, "run_process_reason", broken)
    assert _REAL_ACCOUNT_HOME() == hook_paths.account_home_from_pwd()


def test_the_process_check_is_cached_per_pid(planted: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One probe per process (it costs a ps), asked again after a fork (a new pid); the environment every call."""
    from scout.sandbox import broker

    calls: list[int] = []

    def probe() -> str | None:
        calls.append(os.getpid())
        return None

    monkeypatch.setattr(broker, "run_process_reason", probe)
    for _ in range(5):
        assert _REAL_ACCOUNT_HOME() == planted
    assert len(calls) == 1
    monkeypatch.setenv("SCOUT_MODE", "research")  # never cached: a run's environment is refused on every call
    assert _REAL_ACCOUNT_HOME() == hook_paths.account_home_from_pwd()
    monkeypatch.delenv("SCOUT_MODE")
    real_pid = os.getpid()
    monkeypatch.setattr(os, "getpid", lambda: real_pid + 1)
    assert _REAL_ACCOUNT_HOME() == planted
    assert len(calls) == 2
