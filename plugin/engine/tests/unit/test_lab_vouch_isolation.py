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
