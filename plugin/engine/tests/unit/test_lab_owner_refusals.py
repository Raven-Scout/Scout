"""A scheduled run never acts as the owner in the Lab, even calling the engine directly (review of #831).

`python -c 'from scout.lab import ops; ops.comment(..., "alex", ...)'` in a run is refused like the CLI. What this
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


def test_the_refusal_states_its_residual() -> None:
    doc = ops.refuse_in_a_run.__doc__ or ""
    assert "Residual" in doc and "edits a thread file directly" in doc and "read time" in doc
