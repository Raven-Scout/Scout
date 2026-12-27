"""Per-item context notes: `action-items/context/<TAG>.md`.

An action item in the daily file is one line. Its context — status,
evidence, quotes, links — lives in its own note, which the apps read into
Full context / Launch Claude. `backfill_context` restores notes, verbatim,
from the pre-restructure snapshot of a daily file (the one-time conversion to
one-line items moved everything but the first sub-bullet there).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from scout import config, paths, safe_write
from scout.ids import leading_prefix_pattern
from scout.kb.lint_config import load_lint_config
from scout.yaml_safe import load_yaml_key

_TASK = re.compile(r"^(\s*)- \[([ xX])\] (.*)$")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_RETAG = re.compile(r"re-tagged from `?\[#([A-Z0-9]{2,8})\]`?")
_DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
# Multi-word titles cannot be space keys. Reserve single-word section titles even without an emoji.
_SECTION_NAMES = {
    "urgent",
    "watching",
    "parked",
    "done",
    "meetings",
    "digest",
    "inbox",
    "focus",
    "backlog",
    "carryover",
    "snoozed",
}


def context_note_rel(tag: str) -> str:
    return f"action-items/context/{tag}.md"


def _tag_of(rest: str) -> str | None:
    m = leading_prefix_pattern().match(rest)
    return m.group(1) if m else None


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def snapshot_occurrences(text: str) -> dict[str, list[list[str]]]:
    """Every block of each tag, in file order. A block is the task's line plus
    every following blank or more-indented line. Nested tagged tasks get their
    own sub-block and stay in their parent's."""
    occurrences: dict[str, list[list[str]]] = {}
    active: list[tuple[list[str], int]] = []
    for line in text.split("\n"):
        if not line.strip():
            for block, _ in active:
                block.append(line)
            continue
        ind = _indent(line)
        active = [(b, i) for b, i in active if i < ind]
        for block, _ in active:
            block.append(line)
        m = _TASK.match(line)
        if m:
            new_tag = _tag_of(m.group(3))
            if new_tag is not None:
                block = [line]
                occurrences.setdefault(new_tag, []).append(block)
                active.append((block, ind))
    for blocks in occurrences.values():
        for lines in blocks:
            while lines and not lines[-1].strip():
                lines.pop()
    return occurrences


def snapshot_blocks(text: str) -> dict[str, list[str]]:
    """Each tag's first block — the converter's rule: first occurrence wins."""
    return {tag: blocks[0] for tag, blocks in snapshot_occurrences(text).items()}


def _block_title(block: list[str]) -> str:
    return _plain_title(_TASK.sub(r"\3", block[0]))  # block[0] is always a task line


def _pick(blocks: list[list[str]], title: str, *, own_tag: bool) -> list[str] | None:
    """The block for an item titled `title`. One occurrence: that one. A reused
    tag: the one with the same title; else, under the item's own tag, the first
    (the row the converter kept), and under a re-tag source, none — the re-tag
    usually split a collision, so guessing would copy another item's context."""
    if len(blocks) == 1:
        return blocks[0]
    for block in blocks:
        if _block_title(block) == title:
            return block
    return blocks[0] if own_tag else None


def creation_spaces(vault: Path, sources: list[str]) -> dict[str, str]:
    """Registered spaces for new notes, from source metadata and sections, never Lane prose.

    No explicit registry means no reliable configuration for this authoring operation.
    Sources are in precedence order (the daily file before the backlog).
    """
    try:
        raw = load_yaml_key(paths.config_path(vault).read_text(encoding="utf-8"), "spaces")
        if raw is None:
            return {}
        registry = config.parse_spaces(raw)
    except (OSError, UnicodeDecodeError, yaml.YAMLError, config.ConfigError):
        return {}
    keys = {space.key for space in registry}
    default = config.default_space(registry).key
    out: dict[str, str] = {}
    for text in sources:
        text = text.removeprefix("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
        explicit = None
        if text.startswith("---\n") and "\n---" in text[4:]:
            try:
                value = load_yaml_key(text.split("\n---", 1)[0][4:], "space")
            except yaml.YAMLError:
                value = None
            if isinstance(value, str) and value in keys:
                explicit = value
        section_space = None
        for line in text.splitlines():
            if line.startswith("## "):
                heading = line[3:].strip()
                # A registered key named by the source heading is explicit metadata.
                words = heading.lower().split()
                if len(words) == 2 and not any(ch.isalnum() for ch in words[0]):
                    words = words[1:]
                name = words[0] if len(words) == 1 else ""
                section_space = name if name in keys and name not in _SECTION_NAMES else None
                if section_space is None and ("🐾" in heading or heading.lower() == "personal"):
                    section_space = "personal" if "personal" in keys else None
            match = _TASK.match(line)
            if match and (tag := _tag_of(match.group(3))) is not None:
                out.setdefault(tag, explicit or section_space or default)
    return out


def render_note(tag: str, title: str, day: str, block: list[str], *, space: str | None = None) -> str:
    return (
        f"---\ntag: {tag}\ntitle: {json.dumps(title, ensure_ascii=False)}\n"
        + (f"space: {space}\n" if space is not None else "")
        + f"created: {day}\nupdated: {day}\n---\n\n"
        f"Restored verbatim from the {day} pre-restructure snapshot.\n\n" + "\n".join(block) + "\n"
    )


@dataclass
class BackfillContextReport:
    to_write: list[str] = field(default_factory=list)
    existing: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ambiguous: list[str] = field(default_factory=list)
    over_budget: list[tuple[str, int]] = field(default_factory=list)
    # (tag, longest line) for notes with a line over kb-lint's `mega-line`
    # limit — a blocking finding when the backfill is committed in block mode.
    long_lines: list[tuple[str, int]] = field(default_factory=list)


def _plain_title(rest: str) -> str:
    """The bold title after the `[#TAG]`, or the rest of the line if unbolded."""
    rest = leading_prefix_pattern().sub("", rest, count=1).strip()
    m = _BOLD.search(rest)
    return (m.group(1) if m else rest).strip()


def _open_items(path: Path) -> list[tuple[str, str, str]]:
    """(tag, title, raw line) for every open tagged task line in `path`,
    nested child tasks included. Scans lines directly: `parse_lines` folds an
    indented `- [ ]` child into its parent's details, so it would miss them."""
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _TASK.match(line)
        if m is None or m.group(2) != " ":
            continue
        tag = _tag_of(m.group(3))
        if tag is not None:
            out.append((tag, _plain_title(m.group(3)), line))
    return out


def backfill_context(*, data_dir: Path, snapshot: Path, daily: Path, write: bool) -> BackfillContextReport:
    occurrences = snapshot_occurrences(snapshot.read_text(encoding="utf-8"))
    m = _DATE.search(snapshot.name)
    day = m.group(1) if m else ""
    cfg = load_lint_config(data_dir)
    backlog = data_dir / "action-items" / "backlog.md"
    spaces = creation_spaces(
        data_dir,
        [
            daily.read_text(encoding="utf-8") if daily.exists() else "",
            backlog.read_text(encoding="utf-8") if backlog.exists() else "",
        ],
    )
    report = BackfillContextReport()
    seen: set[str] = set()
    for tag, title, raw in _open_items(daily) + _open_items(data_dir / "action-items" / "backlog.md"):
        if tag in seen:
            continue
        seen.add(tag)
        rel = context_note_rel(tag)
        path = data_dir / rel
        if path.exists():
            report.existing.append(tag)
            continue
        block = None
        if tag in occurrences:
            block = _pick(occurrences[tag], title, own_tag=True)
        elif (rt := _RETAG.search(raw)) and rt.group(1) in occurrences:
            block = _pick(occurrences[rt.group(1)], title, own_tag=False)
            if block is None:
                report.ambiguous.append(tag)
                continue
        if block is None:
            report.missing.append(tag)
            continue
        text = render_note(tag, title, day, block, space=spaces.get(tag))
        size = len(text.encode("utf-8"))
        budget = cfg.budget_for(rel)
        if budget is not None and size > budget:
            report.over_budget.append((tag, size))
        longest = max(len(line) for line in text.split("\n"))
        if longest > cfg.line_limit(rel):
            report.long_lines.append((tag, longest))
        report.to_write.append(tag)
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
            safe_write.atomic_write_text(path, text)
    return report
