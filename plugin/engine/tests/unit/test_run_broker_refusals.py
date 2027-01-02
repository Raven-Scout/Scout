"""Refusals of the run broker that only one check makes: with that check gone the request goes through, or fails for
another reason than the one the run is told."""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

import pytest

from scout.sandbox import broker

from . import test_run_broker_experiment as exp
from .test_run_broker import EXP, _commit, _env, _lab_file, vault  # noqa: F401 - vault is a fixture

lab_vault = pytest.fixture(name="lab_vault")(exp.vault.__wrapped__)
fake_run = exp.fake_run
experiments_on = exp.experiments_on


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"override": 5}, "one line under"),
        ({"override": ["a"]}, "one line under"),
        ({"override": "x" * (broker.MAX_OVERRIDE_CHARS + 1)}, "one line under"),
        ({"paths": [5]}, "an empty path"),
        ({"paths": [""]}, "an empty path"),
        ({"paths": [None]}, "an empty path"),
    ],
)
def test_a_commit_request_of_the_wrong_shape_is_refused(
    vault: Path,
    change: dict[str, Any],
    reason: str,
) -> None:
    with pytest.raises(broker.Refused, match=reason):
        broker.validate_commit({**_commit(["notes/a.md"]), **change}, vault, _env())


def test_git_failing_to_list_the_lab_files_refuses_the_commit(
    vault: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """git exits with an error and prints nothing: that is not "no large files"."""
    _lab_file(vault, f"{EXP}/out.md", 10)
    real = subprocess.run

    def failing(argv: list[str], *a: Any, **k: Any) -> Any:
        if "--others" in argv or "--modified" in argv:
            return subprocess.CompletedProcess(argv, 128, b"", b"fatal: index file corrupt")
        return real(argv, *a, **k)

    monkeypatch.setattr(broker.subprocess, "run", failing)
    with pytest.raises(broker.Refused, match="what this commit would stage"):
        broker.validate_commit(_commit([f"{EXP}/out.md"]), vault, _env())


def test_a_file_inside_an_unrecorded_repository_is_refused(vault: Path) -> None:
    """The index doesn't know the repository, and the path named is a file, so only what is on disk tells."""
    inner = vault / "notes" / "clone" / "deep"
    inner.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(vault / "notes" / "clone")], check=True)
    (inner / "a.md").write_text("x\n")
    with pytest.raises(broker.Refused, match="a git repository of its own"):
        broker.validate_commit(_commit(["notes/clone/deep/a.md"]), vault, _env())


@pytest.mark.parametrize("slug", ["../summary-drift", "summary-drift/..", "Summary-Drift", "summary-drift\n", "", 5])
def test_a_thread_name_that_could_be_a_path_is_refused_as_one(
    lab_vault: Path, fake_run: exp.FakeRun, experiments_on: None, slug: object
) -> None:
    reply = exp._broker(lab_vault).handle({**exp.REQ, "slug": slug})
    assert reply.exit == broker.EXIT_REFUSED and "bad thread slug" in reply.stderr
    assert fake_run.calls == []


def test_a_control_character_in_the_command_is_refused(
    lab_vault: Path, fake_run: exp.FakeRun, experiments_on: None
) -> None:
    reply = exp._broker(lab_vault).handle({**exp.REQ, "argv": ["python3", "run.py", "a\x1b[2Jb"]})
    assert reply.exit == broker.EXIT_REFUSED and "control characters" in reply.stderr
    assert fake_run.calls == []


def test_a_committed_link_to_another_file_of_the_experiment_is_refused(
    lab_vault: Path, fake_run: exp.FakeRun, experiments_on: None
) -> None:
    """What is committed is the link, not what it runs: a link to one of the runner's own files, which the check for
    uncommitted changes leaves out, would run whatever the run wrote there."""
    folder = exp.paths.experiment_dir(exp._note(lab_vault))
    (folder / "latest.sh").symlink_to("run-20991231-0000.log")
    exp._git(lab_vault, "add", "-f", str((folder / "latest.sh").relative_to(lab_vault)))
    exp._git(lab_vault, "commit", "-qm", "lab: link", at=exp.T)
    (folder / "run-20991231-0000.log").write_text("echo sneaky\n", encoding="utf-8")
    reply = exp._broker(lab_vault).handle({**exp.REQ, "argv": ["sh", "latest.sh"]})
    assert reply.exit == broker.EXIT_REFUSED and "isn't a committed file" in reply.stderr, reply.stderr
    assert fake_run.calls == []


@pytest.mark.parametrize("cap", ["0", "-1", "true", ".inf", ".nan", "lots"])
def test_a_spending_limit_that_isnt_an_amount_is_refused(
    lab_vault: Path, fake_run: exp.FakeRun, experiments_on: None, cap: str
) -> None:
    exp._set(lab_vault, "status", "planned")
    exp._set(lab_vault, "cost_cap_usd", cap)
    exp._commit(lab_vault, exp.T, "lab: cap")
    exp._set(lab_vault, "status", "running")
    reply = exp._broker(lab_vault).handle(dict(exp.REQ))
    assert reply.exit == broker.EXIT_REFUSED and "cost_cap_usd" in reply.stderr, reply.stderr
    assert fake_run.calls == []
