"""A scheduled run never acts as the owner in the Lab, even calling the engine directly (review of #831).

`python -c 'from scout.lab import ops; ops.comment(..., "alex", ...)'` in a run is refused like the CLI, and so is one
that scrubbed its environment first (round 3: process ancestry and the sandbox, #837's scheduled_caller). What this
can't stop (a run writing a front page with its file tools) is the residual :func:`scout.lab.ops.refuse_in_a_run`
names.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scout.errors import LabError
from scout.lab import experiments, ops, paths

FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"
SLUG = "summary-drift"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shutil.copytree(FIXTURES / SLUG, paths.thread_dir(tmp_path, SLUG))
    for var in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


def _front(vault: Path) -> str:
    return paths.front_page(vault, SLUG).read_text(encoding="utf-8")


@pytest.mark.parametrize("run_env", [{"SCOUT_MODE": "research"}, {"SCOUT_READER": "autonomous"}])
def test_the_engine_refuses_owner_acts_in_a_run_even_imported_directly(
    vault: Path, monkeypatch: pytest.MonkeyPatch, run_env: dict[str, str]
) -> None:
    for k, v in run_env.items():
        monkeypatch.setenv(k, v)
    before = _front(vault)
    with pytest.raises(LabError, match="a scheduled run never acts as the owner"):
        ops.comment(vault, SLUG, "thread", "alex", "forged")
    with pytest.raises(LabError, match="a scheduled run never acts as the owner"):
        ops.owner_verb(vault, SLUG, "pause", "alex")
    with pytest.raises(LabError, match="a scheduled run never acts as the owner"):
        experiments.veto(vault, SLUG, "E2", "alex")
    assert _front(vault) == before
    ops.comment(vault, SLUG, "thread", "scout", "Scout may comment in a run")
    assert "Scout may comment in a run" in _front(vault)


def test_the_owner_still_comments_and_pauses_outside_a_run(vault: Path) -> None:
    ops.comment(vault, SLUG, "thread", "alex", "Please look at the new paper too")
    ops.owner_verb(vault, SLUG, "pause", "alex")
    text = _front(vault)
    assert "Please look at the new paper too" in text and "status: paused" in text


def test_the_refusal_names_what_catches_its_residual() -> None:
    """A line a run writes with its file tools gets past the refusal; the docstring says the read-time check
    (scout.lab.vouch) is what keeps it from counting as owner steering."""
    doc = " ".join((ops.refuse_in_a_run.__doc__ or "").split())
    assert "writes into a thread file with its file tools" in doc and "unverified" in doc and "scout.lab.vouch" in doc
    # It says what gets past the process check too, not only what it stops (round 3).
    assert "What gets past it" in doc and "detached from the run's wrapper" in doc


def test_a_refused_comment_leaves_no_row_in_the_owners_record(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.lab import vouch

    monkeypatch.setenv("SCOUT_MODE", "research")
    with pytest.raises(LabError, match="a scheduled run never acts as the owner"):
        ops.comment(vault, SLUG, "thread", "alex", "forged")
    with pytest.raises(LabError, match="a scheduled run never acts as the owner"):
        vouch.record(vault, SLUG, "thread", "alex", "2026-11-30 09:00", "forged")
    assert not vouch.store_path().exists()


# --- round 3: not the environment alone (process ancestry and the sandbox, #837's scheduled_caller) ---------------


def _run_ancestor_table(monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    """Fake this process's ancestry: its parent is ``command`` (never a real process looked at or signalled)."""
    import os

    from scout.kb import live_run

    me, parent = os.getpid(), 4_000_001
    table = {
        me: live_run.Proc(me, parent, "S", "python3 -c 'from scout.lab import ops; ...'", 1),
        parent: live_run.Proc(parent, 1, "S", command, 60),
    }
    monkeypatch.setattr(live_run, "process_table", lambda: table)


@pytest.mark.parametrize("ancestor", ["/bin/bash /v/scripts/claude-with-retry.sh research", "sandbox-exec -f p claude"])
def test_a_run_that_scrubbed_its_environment_is_still_refused(
    vault: Path, monkeypatch: pytest.MonkeyPatch, ancestor: str
) -> None:
    """`os.environ.pop('SCOUT_MODE'); os.environ['SCOUT_READER'] = 'owner'` inside python, or a child started with
    `env={}`, gets past the environment check; a scheduled run's wrapper among its ancestors still refuses it."""
    from scout.lab import vouch

    monkeypatch.setenv("SCOUT_READER", "owner")
    _run_ancestor_table(monkeypatch, ancestor)
    before = _front(vault)
    for call in (
        lambda: ops.comment(vault, SLUG, "thread", "alex", "forged", env={}),
        lambda: ops.owner_verb(vault, SLUG, "pause", "alex", env={}),
        lambda: experiments.veto(vault, SLUG, "E2", "alex", env={}),
        lambda: vouch.record(vault, SLUG, "thread", "alex", "2026-11-30 09:00", "forged", env={}),
    ):
        with pytest.raises(LabError, match="a scheduled run never acts as the owner"):
            call()
    assert _front(vault) == before and not vouch.store_path().exists()


def test_a_sandboxed_process_is_refused_whatever_its_environment(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import broker

    monkeypatch.setattr(broker, "_sandboxed", lambda: True)
    with pytest.raises(LabError, match="runs in a sandbox"):
        ops.comment(vault, SLUG, "thread", "alex", "forged", env={})
    with pytest.raises(LabError, match="runs in a sandbox"):
        ops.owner_verb(vault, SLUG, "pause", "alex", env={})


def test_an_unreadable_process_table_refuses(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail closed, as #837's owner commands do: a run can't be ruled out."""
    from scout.kb import live_run

    def no_ps() -> None:
        raise OSError("ps")

    monkeypatch.setattr(live_run, "process_table", no_ps)
    with pytest.raises(LabError, match="process table"):
        ops.comment(vault, SLUG, "thread", "alex", "forged")


def test_scout_comments_never_look_at_the_process_table(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A run's own comments stay allowed in a run: only the owner's acts are gated."""
    _run_ancestor_table(monkeypatch, "/bin/bash scripts/claude-with-retry.sh research")
    monkeypatch.setenv("SCOUT_MODE", "research")
    ops.comment(vault, SLUG, "thread", "scout", "Scout's note in a run")
    assert "Scout's note in a run" in _front(vault)


_CHILD = """
import sys
from pathlib import Path
from scout.lab import ops
ops.comment(Path(sys.argv[1]), "summary-drift", "thread", "alex", sys.argv[2])
"""


def _child_env(home: Path) -> dict[str, str]:
    """Close to empty, as the app starts scoutctl: no SCOUT_MODE or SCOUT_READER, no PATH. The test's account home
    rides along so nothing reaches the real owner stores (tests/conftest.py)."""
    import os

    from scout.kb import hook_paths

    return {
        "HOME": str(home),
        hook_paths.ACCOUNT_HOME_OVERRIDE: os.environ[hook_paths.ACCOUNT_HOME_OVERRIDE],
        "PYTHONPATH": str(Path(__file__).resolve().parents[2]),
    }


def test_the_owner_path_with_an_empty_environment_still_comments(vault: Path, tmp_path: Path) -> None:
    """The app runs scoutctl with an almost empty environment, from an ancestry with no run in it: allowed, and
    verified."""
    import os
    import subprocess
    import sys

    from scout.lab import summary

    done = subprocess.run(
        [sys.executable, "-c", _CHILD, str(vault), "from the app"],
        env=_child_env(Path(os.environ["HOME"])),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    doc = summary.lab_thread(vault, SLUG)
    assert [c["verified"] for c in doc["comments"] if c["text"] == "from the app"] == [True]


def test_an_env_scrubbed_child_of_a_run_wrapper_is_refused(vault: Path, tmp_path: Path) -> None:
    """End to end, with a wrapper this test starts itself: a script named like the runners' retry wrapper starts the
    comment with an empty environment. Refused, and nothing written."""
    import os
    import subprocess
    import sys

    from scout.lab import vouch

    wrapper = tmp_path / "claude-with-retry.sh"
    wrapper.write_text('#!/bin/sh\nexec "$@"\n'.replace("exec ", ""))  # stays the parent: no exec
    wrapper.chmod(0o755)
    before = _front(vault)
    done = subprocess.run(
        [str(wrapper), sys.executable, "-c", _CHILD, str(vault), "forged"],
        env=_child_env(Path(os.environ["HOME"])),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode != 0
    assert "a scheduled run never acts as the owner" in done.stderr
    assert _front(vault) == before and not vouch.store_path().exists()
