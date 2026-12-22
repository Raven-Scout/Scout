"""What the session's hooks ask about a note: its privacy label, and a project's ``knowledge/`` notes.

A hook reads the note itself, as it always has. Where the run's sandbox refuses it that read (spec 2026-12-17 §5.4:
Claude may read a note, the programs it starts may not, and a hook is one), the run's broker answers instead, through
the hidden verb ``scoutctl kb label`` (:mod:`scout.sandbox.kb_broker`): the label and paths, never a note's text. The
broker is asked only after a refusal, so a hook costs nothing more anywhere else. With no answer the hook gets
:class:`Unavailable`, and treats the note as private, or as one the owner hasn't accepted.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from scout import safe_write

# One question, asked and answered. Below the read gate's own watchdog (kb_read_gate.WATCHDOG_S), so a slow broker is
# a refusal.
TIMEOUT_S = 5.0


_HIDDEN = {"unaccepted", "visible"}  # all ``kb label`` says of a note the reader may not see


class Unavailable(Exception):
    """The note can't be read here, and the run's broker didn't say."""


@dataclass(frozen=True)
class NoteLabel:
    """One note's label as a hook uses it. ``why``: the label's source. ``mark``: the ``[from-agent: …] `` mark of a
    note holding an agent's text. ``unaccepted``: an agent's note the owner hasn't accepted. ``visible``: whether the
    session's reader may see the note."""

    private: bool
    why: str
    mark: str | None
    unaccepted: bool
    visible: bool


def compute(vault: Path, rel: str, reader: str) -> tuple[NoteLabel, bool]:
    """The label of ``rel`` read here, and whether the file couldn't be read (the label is then private)."""
    from scout.kb.privacy import from_agent, label_file, load_policy, visible_to

    policy = load_policy(vault)
    label = label_file(vault, rel, policy)
    note = NoteLabel(
        private=label.visibility == "private",
        why=str(label.visibility_source),
        mark=from_agent(label),
        unaccepted=label.unaccepted,
        visible=visible_to(label, reader, policy),
    )
    return note, "file-unreadable" in label.warnings


def note_label(vault: Path, rel: str, reader: str, env: Mapping[str, str] | None = None) -> NoteLabel:
    """The label of ``rel``. :class:`Unavailable` when the sandbox refuses the note and the broker doesn't answer."""
    from scout.sandbox import kb_broker

    env = os.environ if env is None else env
    label, unreadable = compute(vault, rel, reader)
    if not unreadable or not kb_broker.wanted(env):
        return label
    data = _ask(env, ["--json", "--", rel])
    if isinstance(data, dict) and data.keys() == _HIDDEN and data["visible"] is False:
        from scout.kb.privacy import from_agent

        data = {**data, "private": True, "why": "hidden from this session", "mark": from_agent({"path": rel})}
    try:
        found = NoteLabel(**data)
    except TypeError:
        raise Unavailable("the broker's answer isn't a label") from None
    flags = (found.private, found.unaccepted, found.visible)
    if not all(isinstance(f, bool) for f in flags) or not isinstance(found.why, str):
        raise Unavailable("the broker's answer isn't a label")
    return found


def knowledge(vault: Path, front: str, reader: str) -> list[dict[str, Any]] | None:
    """The notes in the ``knowledge/`` folder beside the front page ``front`` that ``reader`` may see, newest
    ``as_of`` first, or None when it may not see the page itself (or its label can't be read)."""
    from scout.kb.read import visibility_map
    from scout.scripts.session_context_kb import knowledge_notes

    folder = f"{front.rpartition('/')[0]}/knowledge"
    labels = visibility_map(vault, reader, [front, f"{folder}/**"], who="front-page-reads")
    return knowledge_notes(vault, folder, labels, full=False) if front in labels else None


def project_knowledge_notes(
    vault: Path, front: str, reader: str, env: Mapping[str, str] | None = None
) -> list[dict[str, Any]] | None:
    """:func:`knowledge`, from the run's broker when the sandbox refuses the page here."""
    from scout.sandbox import kb_broker

    env = os.environ if env is None else env
    if not _refused(vault / front) or not kb_broker.wanted(env):
        return knowledge(vault, front, reader)
    rows = _ask(env, ["--knowledge", "--json", "--", front])
    if rows is None:
        return None
    if not isinstance(rows, list) or not all(isinstance(r, dict) and isinstance(r.get("path"), str) for r in rows):
        raise Unavailable("the broker's answer isn't a list of notes")
    return rows


def _refused(path: Path) -> bool:
    try:
        safe_write.open_read(path, follow_symlinks=True).close()
    except PermissionError:
        return True
    except OSError:
        return False
    return False


def _ask(env: Mapping[str, str], argv: list[str]) -> Any:
    from scout.sandbox import broker, kb_broker

    try:
        return json.loads(kb_broker.ask(env, ("label",), argv, timeout=TIMEOUT_S))
    except (broker.Unreachable, kb_broker.Refused, ValueError) as e:
        raise Unavailable(type(e).__name__) from None


def to_json(label: NoteLabel) -> dict[str, Any]:
    """What ``kb label`` prints: of a note the reader may not see, only :data:`_HIDDEN`."""
    return {k: v for k, v in asdict(label).items() if label.visible or k in _HIDDEN}
