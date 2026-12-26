"""``eval run|build --brain-file``: a scenario against a named brain file, not the assembled one (#929, #945)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from scout import layout
from tests.eval.harness import cli as eval_cli
from tests.eval.harness.build import build_vault, parse_brain_files, use_brain_file

TODAY = date(2026, 10, 13)


def _named_brain(tmp_path: Path, name: str = "SKILL.md", vault: str = "/home/alex/OtherVault") -> Path:
    src = tmp_path / "named" / name
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_text(
        f"# SKILL\n\n**BASE_DIR:** `{vault}`\n\n## A Rule Grown In Place\n\n"
        f"Read `{vault}/inbox.md` first, then `{vault}/action-items/`.\n",
        encoding="utf-8",
    )
    return src


def test_parse_takes_a_brain_file_name_or_an_explicit_one(tmp_path: Path) -> None:
    skill = _named_brain(tmp_path)
    other = tmp_path / "copy-of-dreaming.md"
    other.write_text("x", encoding="utf-8")
    assert parse_brain_files([str(skill), f"dreaming={other}"]) == {
        "SKILL.md": skill.resolve(),
        "DREAMING.md": other.resolve(),
    }
    assert parse_brain_files(None) == {}
    with pytest.raises(ValueError, match="say which brain file"):
        parse_brain_files([str(other)])
    with pytest.raises(ValueError, match="no such file"):
        parse_brain_files([f"SKILL.md={tmp_path / 'missing.md'}"])
    with pytest.raises(ValueError, match="twice"):
        parse_brain_files([str(skill), f"SKILL={skill}"])


def test_use_brain_file_points_every_vault_path_at_the_fixture(tmp_path: Path) -> None:
    dest = tmp_path / "fixture"
    dest.mkdir()
    use_brain_file(dest, "SKILL.md", _named_brain(tmp_path))
    text = (dest / "SKILL.md").read_text(encoding="utf-8")
    assert "OtherVault" not in text
    assert f"**BASE_DIR:** `{dest}`" in text and f"Read `{dest}/inbox.md` first" in text


def test_use_brain_file_rewrites_whole_paths_in_every_home_spelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    vault = f"{home}/Vault"
    src = tmp_path / "named" / "SKILL.md"
    src.parent.mkdir(parents=True)
    src.write_text(
        f"**BASE_DIR:** `{vault}`\n\nRead `~/Vault/a.md`, `$HOME/Vault/b.md` and `${{HOME}}/Vault/c.md`.\n"
        f"Leave `{vault}-other/d.md`, `~/Vault2/e.md` and `/srv{vault}/f.md` alone.\n",
        encoding="utf-8",
    )
    dest = tmp_path / "fixture"
    dest.mkdir()
    use_brain_file(dest, "SKILL.md", src)
    text = (dest / "SKILL.md").read_text(encoding="utf-8")
    assert f"Read `{dest}/a.md`, `{dest}/b.md` and `{dest}/c.md`." in text
    assert f"Leave `{vault}-other/d.md`, `~/Vault2/e.md` and `/srv{vault}/f.md` alone." in text


def test_use_brain_file_refuses_a_file_without_its_vault_folder(tmp_path: Path) -> None:
    src = tmp_path / "SKILL.md"
    src.write_text("# SKILL\n\nNo header here.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="BASE_DIR"):
        use_brain_file(tmp_path, "SKILL.md", src)


def test_build_runs_the_scenario_against_the_named_brain(tmp_path: Path) -> None:
    scenario = tmp_path / "scenario"
    (scenario / "brain").mkdir(parents=True)
    (scenario / "brain" / "SKILL.md").write_text("## Scenario Addition\n\nSend the wrap twice.\n", encoding="utf-8")
    vault = build_vault(
        tmp_path / "v", today=TODAY, scenario_dir=scenario, brain_files={"SKILL.md": _named_brain(tmp_path)}
    )
    text = (vault / layout.brain_path("SKILL")).read_text(encoding="utf-8")
    assert text.startswith(f"# SKILL\n\n**BASE_DIR:** `{vault}`")
    assert "## A Rule Grown In Place" in text and text.rstrip().endswith("Send the wrap twice.")
    # The other brain files stay the assembled ones.
    assert "A Rule Grown In Place" not in (vault / layout.brain_path("DREAMING")).read_text(encoding="utf-8")


def test_the_cli_refuses_a_bad_brain_file_before_any_session(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    bad = tmp_path / "notes.md"
    bad.write_text("x", encoding="utf-8")
    code = eval_cli.main(["run", "busy-briefing", "--reps", "1", "--yes", "--brain-file", str(bad)])
    assert code == 2
    assert "say which brain file" in capsys.readouterr().err


def test_the_cli_builds_with_a_named_brain(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    dest = tmp_path / "v"
    code = eval_cli.main(
        ["build", str(dest), "--today", TODAY.isoformat(), "--brain-file", str(_named_brain(tmp_path))]
    )
    assert code == 0
    assert "A Rule Grown In Place" in (dest / layout.brain_path("SKILL")).read_text(encoding="utf-8")
