"""The Linux view's own lists: names an entry of which can go missing without any other test noticing."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.sandbox import linux_view
from scout.sandbox.profile import build_rules


@pytest.mark.parametrize("name", [".codex", ".gemini", ".agents", ".grok", ".cursor", ".claude", ".git", ".mcp.json"])
def test_a_nested_folder_an_agent_or_git_reads_is_found(tmp_path: Path, name: str) -> None:
    inside = tmp_path / "notes" / name
    inside.mkdir(parents=True)
    assert list(linux_view.nested_names([str(tmp_path)])) == [str(inside)]


@pytest.mark.parametrize("name", ["scripts", "hooks", ".venv", ".scout-state"])
def test_a_run_never_writes_the_owners_folders(tmp_path: Path, name: str) -> None:
    vault, home = tmp_path.resolve() / "vault", tmp_path.resolve() / "home"
    (vault / name).mkdir(parents=True)
    home.mkdir()
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    linux_view.prepare_vault(vault)
    plan = linux_view.build_plan(vault, env, model=True, rules=build_rules(vault, env))
    assert linux_view.decide(plan, str(vault / name / "new.py")) == "deny"


@pytest.mark.parametrize("strict", ["mask", "empty", "ro", "ro-try", "tmp"])
@pytest.mark.parametrize("strict_first", [True, False])
def test_the_stricter_of_two_rules_for_one_path_wins(tmp_path: Path, strict: str, strict_first: bool) -> None:
    b = linux_view._Builder()
    for kind in (strict, "rw") if strict_first else ("rw", strict):
        b.put(tmp_path, kind)
    assert list(b.entries.values()) == [strict]
