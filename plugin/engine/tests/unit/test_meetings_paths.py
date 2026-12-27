"""Every meetings path a prompt names is one setup creates (#169).

Setup seeds the list of tracked meetings, and runs keep each series' folder in its space (layout v2).
meeting-prep.md once read the list from ``knowledge-base/meetings/``, which nothing creates, while every
other prompt used ``meetings/``: a briefing found no list, so it could miss the tracked meetings.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scout.scripts.bootstrap import _INSTALL_ONLY_TEMPLATES

PLUGIN = Path(__file__).resolve().parents[3]

# Where meetings live: the list setup seeds first, then each folder a series' files go in. ``<name>``
# stands for any one path segment. A layout change edits this constant and nothing else here.
# The third is the same folder as a wikilink writes it, from the knowledge base's root.
MEETINGS = ("knowledge-base/meetings.md", "knowledge-base/<space>/meetings/<slug>/", "<space>/meetings/<slug>/")

REGISTRY_TEMPLATE = "templates/meetings/meetings.md.tmpl"
PROMPT_DIRS = ("phases", "skills", "templates", "commands")
# These three tell a run or a session where the list is.
NAME_THE_LIST = ("phases/core/meeting-prep.md", "phases/core/inbox-processing.md", "skills/scout-ask/SKILL.md")

_PATH = re.compile(r"[\w<>*?./{}-]+")


def _pattern(known: str) -> str:
    """``known`` as a regex; a note's ``.md`` is optional, since a wikilink leaves it out."""
    path = re.sub(r"<[^>]+>", "[^/]+", known)
    return path + ".*" if known.endswith("/") else re.sub(r"\.md$", r"(?:\\.md)?", path)


def wrong_paths(text: str) -> list[str]:
    """The meetings paths in ``text`` that are neither the seeded list nor in a series' folder.

    A bare ``meetings.md`` or ``[[meetings]]`` names no folder, so it is not judged. Nor is a glob over every
    space's sessions (``knowledge-base/*/meetings/...``) or the plugin's own ``templates/meetings/``.
    """
    paths = [m.group().rstrip(".") for m in _PATH.finditer(text)]
    named = [p for p in paths if "/meetings/" in f"/{p}" or p.endswith("/meetings.md")]
    named = [p for p in named if not p.startswith(("knowledge-base/*/meetings/", "templates/meetings/"))]
    return [p for p in named if not any(re.fullmatch(_pattern(known), p) for known in MEETINGS)]


def test_setup_seeds_the_list_of_tracked_meetings() -> None:
    assert [dest for dest, template in _INSTALL_ONLY_TEMPLATES if template == REGISTRY_TEMPLATE] == [MEETINGS[0]]


def test_prompts_name_only_meetings_paths_setup_creates() -> None:
    files = [p for d in PROMPT_DIRS for p in sorted((PLUGIN / d).rglob("*")) if p.is_file() and p.suffix != ".pyc"]
    texts = {p.relative_to(PLUGIN).as_posix(): p.read_text(encoding="utf-8") for p in files}
    wrong = [
        f"{name}:{n}: {path}"
        for name, text in texts.items()
        for n, line in enumerate(text.splitlines(), 1)
        for path in wrong_paths(line)
    ]
    assert not wrong, f"setup creates {MEETINGS}, but these name another meetings path:\n" + "\n".join(wrong)
    for name in NAME_THE_LIST:
        assert MEETINGS[0] in texts[name], f"{name} no longer names the list of tracked meetings"


@pytest.mark.parametrize("known", MEETINGS)
def test_the_scan_tells_a_known_path_from_a_misplaced_one(known: str) -> None:
    path = f"{known}<date>.md" if known.endswith("/") else known
    assert wrong_paths(f"Run `scripts/scoutctl kb files --all --glob '{path}'`, then read {path}.") == []
    assert wrong_paths(f"Run `scripts/scoutctl kb read elsewhere/{path}`.") == [f"elsewhere/{path}"]


def test_the_scan_reads_a_link_into_a_space_and_refuses_the_old_folder() -> None:
    assert wrong_paths("See [[meetings]] and [[work/meetings/platform-sync/platform-sync]].") == []
    assert wrong_paths("See [[meetings/meetings]].") == ["meetings/meetings"]
    assert wrong_paths("See [[meetings/platform-sync/platform-sync]].") == ["meetings/platform-sync/platform-sync"]
