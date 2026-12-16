"""The privacy fixture vault with an outside agent's research notes the owner hasn't accepted.

:func:`build_unaccepted_vault` adds to the vault of :func:`privacy_vault_helpers.build_privacy_vault`, committed:

- :data:`NOTE`: an unaccepted note titled :data:`TITLE` whose body says :data:`PHRASE`. It declares everything an
  entity would (name, type, aliases, a relationship) and links to :data:`LINKED`;
- :data:`BROKEN`: one whose frontmatter doesn't parse, with a title of the same shape;
- :data:`LINKED`: a normal note that links back to it by file name, so nothing in its own text names the title.

A scheduled run must not see either note: :func:`traces` finds what would give one away. With ``named`` the normal
entity :data:`NAMED` also links to the note by its title, in a relationship and in its body, as an owner might write.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.privacy_vault_helpers import build_privacy_vault, commit_files

TITLE = "Quokka title"
PHRASE = "quokka-phrase"
FOLDER = "knowledge-base/from-agents/agnes"
HEX = "0123456789abcdef0123456789abcdef"
BROKEN_HEX = "fedcba9876543210fedcba9876543210"
STEM = f"2026-12-10-{HEX}"
NOTE = f"{FOLDER}/{STEM}.md"
BROKEN = f"{FOLDER}/2026-12-11-{BROKEN_HEX}.md"
LINKED = "knowledge-base/topics/misc/linked.md"
NAMED = "knowledge-base/projects/gadget/gadget.md"
SUBJECT = "inbox: research note from Agnes"

NOTE_TEXT = f"""---
name: {TITLE}
title: {TITLE}
type: project
status: active
aliases: [Quokka alias]
last_updated: 2026-12-10
accepted_at: null
relationships:
  - type: depends_on
    target: "[[widget]]"
---

# {TITLE}

The {PHRASE} body, about [[linked]] and [[widget]].
"""

BROKEN_TEXT = f"""---
title: {TITLE}: "broken
name: [quokka
---

# {TITLE}

Another {PHRASE} body.
"""

# What only the two notes hold: their title, alias and phrase, and the file names that are their paths and links.
TRACES = ("quokka", HEX, BROKEN_HEX)


def traces(text: str) -> list[str]:
    """What ``text`` gives away about the research notes."""
    return [t for t in TRACES if t in text.lower()]


def accept(vault: Path) -> None:
    """Mark :data:`NOTE` accepted, as the owner's review does."""
    path = vault / NOTE
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("accepted_at: null", "accepted_at: 2026-12-12T09:00:00+00:00"), encoding="utf-8")


def build_unaccepted_vault(tmp: Path, *, named: bool = False) -> Path:
    vault = build_privacy_vault(tmp)
    (vault / LINKED).write_text(f"# Linked\n\nSee [[{STEM}]].\n", encoding="utf-8")
    added = [LINKED]
    if named:
        (vault / NAMED).parent.mkdir(parents=True)
        (vault / NAMED).write_text(
            "---\nname: gadget\ntype: project\nstatus: active\nrelationships:\n"
            f'  - type: depends_on\n    target: "[[{TITLE}]]"\n'
            '  - type: depends_on\n    target: "[[Nobody wrote this]]"\n---\n\n'
            f"# Gadget\n\nSee [[{TITLE}]] and [[Nobody linked this]].\n",
            encoding="utf-8",
        )
        added.append(NAMED)
    commit_files(vault, "a normal note", *added)
    (vault / FOLDER).mkdir(parents=True)
    (vault / NOTE).write_text(NOTE_TEXT, encoding="utf-8")
    (vault / BROKEN).write_text(BROKEN_TEXT, encoding="utf-8")
    commit_files(vault, SUBJECT, NOTE, BROKEN)
    return vault


def run_env(vault: Path) -> dict[str, str]:
    """What a scheduled run's environment says about ``vault`` and its reader."""
    return {"SCOUT_DATA_DIR": str(vault), "SCOUT_READER": "autonomous", "SCOUT_MODE": "research"}


def owner_env(vault: Path) -> dict[str, str]:
    return {"SCOUT_DATA_DIR": str(vault), "SCOUT_READER": "owner", "SCOUT_MODE": ""}


def pre_session(vault: Path, monkeypatch: pytest.MonkeyPatch, *, owner: bool = False, kind: str = "research") -> str:
    """The text of the ``session-context.json`` a scheduled run (or, with ``owner``, the owner) gets for ``vault``."""
    from scout.scripts import pre_session_data

    with monkeypatch.context() as patch:
        for key, value in (owner_env if owner else run_env)(vault).items():
            patch.setenv(key, value)
        patch.setattr(pre_session_data, "get_pr_authored", list)  # no gh call
        patch.setattr(pre_session_data, "get_pr_review_requested", list)
        out = pre_session_data.run(kind, data_dir=vault)
    return out.read_text(encoding="utf-8")
