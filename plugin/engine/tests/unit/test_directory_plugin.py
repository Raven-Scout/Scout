"""The skills-only plugin in ``directory-plugin/`` is what Anthropic's plugin directory lists.

The directory takes command hooks, scripts and any file that isn't Markdown, text, JSON, YAML or an image
only from Verified organizations (see ``test_hosted_plugin.py``), so ``plugin/`` can't be listed. Its name
can't be ``scout``: another publisher's plugin has it. These tests fail the build if a change would
make the directory refuse this one.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[4]
PLUGIN = REPO_ROOT / "directory-plugin"
MANIFEST = json.loads((PLUGIN / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
SKILLS = sorted(PLUGIN.glob("skills/*/SKILL.md"))

ALLOWED_SUFFIXES = {".md", ".json", ".png"}


def _files() -> list[Path]:
    return sorted(p for p in PLUGIN.rglob("*") if p.is_file())


def test_only_directory_safe_files() -> None:
    bad = [str(p.relative_to(PLUGIN)) for p in _files() if p.suffix not in ALLOWED_SUFFIXES or p.is_symlink()]
    assert not bad, f"directory-plugin/ may hold only Markdown, JSON and PNG files: {bad}"
    assert not [p for p in _files() if p.stat().st_mode & 0o111], "nothing in directory-plugin/ may be executable"


def test_it_runs_nothing() -> None:
    assert not {"hooks", "mcpServers", "lspServers", "version"} & MANIFEST.keys()
    assert not (PLUGIN / "hooks").exists()
    assert not (PLUGIN / ".mcp.json").exists()
    for skill in SKILLS:
        # `!`…`` in a skill runs a shell command when the skill loads.
        assert "!`" not in skill.read_text(encoding="utf-8"), skill


def test_manifest_has_what_the_directory_asks_for() -> None:
    assert MANIFEST["name"] == "raven-scout"
    assert MANIFEST["license"] == "MIT"
    assert MANIFEST["author"]["name"] == "Raven Scout"
    assert (PLUGIN / MANIFEST["icon"]).is_file()


def test_readme_is_long_enough_and_has_three_examples() -> None:
    readme = (PLUGIN / "README.md").read_text(encoding="utf-8")
    assert len(readme.split()) > 40
    assert len(re.findall(r"^\d\. \"", readme, re.MULTILINE)) >= 3
    assert "](../" not in readme, "the listing shows only this folder, so links must be full addresses"


@pytest.mark.parametrize("skill", SKILLS, ids=lambda p: p.parent.name)
def test_skill_front_matter(skill: Path) -> None:
    front = yaml.safe_load(skill.read_text(encoding="utf-8").split("---\n")[1])
    assert front["name"] == skill.parent.name
    assert isinstance(front["description"], str) and "Use when" in front["description"]


def test_the_skills_are_the_two_the_readme_names() -> None:
    assert [p.parent.name for p in SKILLS] == ["setup", "today"]
