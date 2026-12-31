"""Whether a daily file's item is about a private note, for a place that must not show one.

An item is private when its block (the task line and everything indented under it) names or links a private note or a
note someone shared with the owner (:mod:`scout.kb.outbound`, the check Slack messages go through), when its context
note is private, or when its parent task is. The daily file itself being private makes every item private.

Like the Slack check, this can't see a private note's content retold in other words with no name or link.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from scout.action_items.parser import ActionItem, parse_lines
from scout.kb.outbound import PrivateTerms, find_mentions, private_terms, with_shared
from scout.kb.privacy import load_policy
from scout.kb.read import all_labels

_CONTEXT = "action-items/context/"


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def block_of(lines: Sequence[str], item: ActionItem) -> list[str]:
    """The item's line and every line indented deeper below it, blank lines between them included."""
    first = item.line_number - 1
    end = first + 1
    while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > _indent(lines[first])):
        end += 1
    return list(lines[first:end])


class ItemPrivacy:
    """The private notes of one vault, read once, asked about any number of items of one daily file."""

    def __init__(self, vault: Path, daily: Path, lines: Sequence[str]) -> None:
        root = vault.resolve()
        policy = load_policy(root)
        labels = all_labels(root, policy)
        self._terms: PrivateTerms = with_shared(private_terms(root, policy), root)
        self._lines = lines
        self._contexts = {
            rel[len(_CONTEXT) :].removesuffix(".md").casefold()
            for rel, label in labels.items()
            if rel.startswith(_CONTEXT) and label.visibility == "private"
        }
        label = labels.get(f"action-items/{daily.name}")
        self._all = label is None or label.visibility == "private"
        # A subtask is part of its parent task; a `parent:` field names one by tag, anywhere in the file.
        self._by_tag: dict[str, ActionItem] = {}
        self._above: dict[int, ActionItem] = {}
        for item in parse_lines(list(lines)):
            for row in (item, *item.subtasks):
                if row.short_prefix:
                    self._by_tag.setdefault(row.short_prefix.upper(), row)
                if row is not item:
                    self._above[row.line_number] = item

    def names_private(self, text: str) -> bool:
        return bool(find_mentions(text, self._terms, allow_markers=False))

    def private(self, item: ActionItem) -> bool:
        """Whether ``item`` (from the same lines) is about a private note, itself or through a task above it."""
        if self._all:
            return True
        seen: set[int] = set()
        rows = [item]
        while rows:
            row = rows.pop()
            if row.line_number in seen:
                continue
            seen.add(row.line_number)
            parent = (row.fields.parent or "").upper()
            if {(row.short_prefix or "").casefold(), parent.casefold()} & self._contexts:
                return True
            if self.names_private("\n".join(block_of(self._lines, row))):
                return True
            rows += [r for r in (self._above.get(row.line_number), self._by_tag.get(parent)) if r is not None]
        return False
