"""The home file a new meeting starts from, and the index's link to the list of meetings (#169)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from scout.scripts.bootstrap import BootstrapConfig, _assemble, install, upgrade

PLUGIN = Path(__file__).resolve().parents[3]
TEMPLATE = "scout/meeting-home-template.md"
TEMPLATE_SOURCE = "templates/docs/meeting-home-template.md.tmpl"
INDEX = "knowledge-base/knowledge-base.md"
LIST = "knowledge-base/meetings.md"
LIST_LINK = "[[meetings]]"
HOME = "knowledge-base/work/meetings/platform-sync/platform-sync.md"


def _cfg(vault: Path) -> BootstrapConfig:
    return BootstrapConfig(
        vault=vault,
        plugin_root=PLUGIN,
        instance_name="Scout",
        instance_name_lower="scout",
        user_name="Sam",
        user_email="sam@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.0.0",
        enabled_connectors={"calendar"},
        connector_inputs={},
        skip_jobs=True,
    )


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    vault = tmp_path / "Scout"
    install(_cfg(vault))
    return vault


def _block(text: str) -> str:
    """The home file inside the template's fence, which is the only one."""
    (block,) = re.findall(r"^```markdown\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    return block


def test_setup_seeds_a_template_with_every_part_the_phases_use(vault: Path) -> None:
    text = (vault / TEMPLATE).read_text(encoding="utf-8")
    assert "{{" not in text
    block = _block(text)
    _, frontmatter, body = block.split("---\n", 2)
    # A list, as the matching rule reads it, not one string.
    assert isinstance(yaml.safe_load(frontmatter)["calendar_match"], list)
    assert re.findall(r"^## (.+)$", body, re.MULTILINE) == ["Running Themes", "Key Decisions", "Next Session Notes"]
    assert "\n[new - needs review]\n" in body
    assert LIST_LINK in body


def test_a_briefing_copies_the_template_and_lists_the_meeting(tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path / "Scout"), "SKILL")
    step = text[text.index("### Step 3: Handle untracked meetings") : text.index("### Step 4: Update action items")]
    for named in (TEMPLATE, "`knowledge-base/<space>/meetings/<slug>/<slug>.md`", "[new - needs review]", LIST):
        assert named in step
    # What the later steps read and write by name is in the template.
    block = _block((PLUGIN / TEMPLATE_SOURCE).read_text(encoding="utf-8"))
    for part in ("calendar_match", "## Next Session Notes", "Running Themes", "Key Decisions"):
        assert part in text and part in block


def test_a_new_index_links_the_list_setup_creates(vault: Path) -> None:
    assert LIST_LINK in (vault / INDEX).read_text(encoding="utf-8")
    assert (vault / LIST).is_file()


@pytest.mark.parametrize("kind", ["SKILL", "DREAMING"])
def test_runs_are_told_to_link_the_list_from_an_older_index(kind: str, tmp_path: Path) -> None:
    text = _assemble(_cfg(tmp_path / "Scout"), kind)
    root = text[text.index("— Root index**") : text.index("— People directory**")]
    assert LIST_LINK in root and "add one row for it and leave the rest as it is" in root


def test_an_upgrade_adds_the_template_and_leaves_the_owners_files_alone(vault: Path) -> None:
    """A vault from before the template: its index was edited by hand, and it already tracks a meeting."""
    (vault / TEMPLATE).unlink()
    mine = {
        INDEX: "# My index\n\n- [[people]]\n- [[projects]]\n",
        LIST: "# Meetings\n\n| Meeting |\n|---|\n| [[work/meetings/platform-sync/platform-sync]] |\n",
        HOME: "# Platform sync\n\nMy own layout.\n",
    }
    for rel, text in mine.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        (vault / rel).write_text(text, encoding="utf-8")

    upgrade(_cfg(vault))

    assert (vault / TEMPLATE).is_file()
    assert {rel: (vault / rel).read_text(encoding="utf-8") for rel in mine} == mine


def test_an_upgrade_keeps_the_owners_version_of_the_template(vault: Path) -> None:
    (vault / TEMPLATE).write_text("# My own meeting page\n", encoding="utf-8")
    upgrade(_cfg(vault))
    assert (vault / TEMPLATE).read_text(encoding="utf-8") == "# My own meeting page\n"
