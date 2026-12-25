"""Atomic write-back for action-items markdown files.

POSIX `os.replace` is atomic: readers see either the old complete
file or the new complete file, never a torn state. We write to a
sibling temp file in the same directory, fsync it, then rename.

Each function that changes a line holds the folder's edit lock
(:mod:`scout.action_items.edit_lock`) from its read to its write. A caller
that looked the line up first holds it around both, so the number is still
right when the write happens.
"""

from __future__ import annotations

import functools
import os
import re
import tempfile
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Concatenate, ParamSpec

from scout.action_items.edit_lock import edit_lock
from scout.errors import ActionItemError
from scout.ids import short_prefix_pattern

# Top-level checkbox line, with any leading whitespace. Captures the indent
# and the marker so the prefix can be inserted while preserving the indent.
# Case-insensitive `[x]` matches `[X]` too, mirroring the parser/backfill
# candidate regex.
_CHECKBOX_LINE_RE = re.compile(r"^(?P<indent>\s*)(?P<marker>- \[[ xX]\] )")

# Completion marker in either casing; reopen must accept both (#56).
_DONE_MARK_RE = re.compile(r"\[[xX]\]")

_P = ParamSpec("_P")


def _one_edit(func: Callable[Concatenate[Path, _P], None]) -> Callable[Concatenate[Path, _P], None]:
    """Run ``func(target, …)`` under the edit lock of ``target``'s folder."""

    @functools.wraps(func)
    def locked(target: Path, *args: _P.args, **kwargs: _P.kwargs) -> None:
        with edit_lock(target.parent):
            func(target, *args, **kwargs)

    return locked


def _require_one_line(what: str, text: str) -> None:
    """Refuse text that would read back as more than one line, by the split every reader here uses."""
    if len(text.splitlines()) > 1 or text.endswith(("\n", "\r")):
        raise ActionItemError(f"{what}: the text must be one line, got {text!r}")


def atomic_write_lines(
    target: Path,
    lines: list[str],
    *,
    newline: str = "\n",
    trailing_newline: bool = True,
) -> None:
    """Replace `target`'s contents with `lines`, one per line.

    ``newline`` is the line separator written between lines (and as the
    final terminator); ``trailing_newline`` controls whether the file ends
    with one. Both default to the historical behavior (LF, trailing newline)
    but mutators pass the values detected from the original file so a CRLF
    file or a file without a final newline round-trips byte-for-byte instead
    of being silently reflowed (#34). Opened with ``newline=""`` so the
    explicit separators are written verbatim (no platform translation).
    """
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(parent))
    tmp = Path(tmp_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(newline.join(lines))
            if lines and trailing_newline:
                f.write(newline)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, target)
    except BaseException:
        # Cleanup on any failure (including the simulated OSError in tests).
        if tmp.exists():
            tmp.unlink()
        raise


def _read_lines_with_style(target: Path) -> tuple[list[str], str, bool]:
    """Read `target` as ``(lines, newline, trailing_newline)``.

    Decodes the raw bytes (not text mode, whose universal-newline translation
    would erase the original ending) so CRLF is detectable, then splits on
    both endings. ``newline`` is ``"\\r\\n"`` if the file uses CRLF anywhere,
    else ``"\\n"``; ``trailing_newline`` is whether the file ends with a
    newline. Threaded into atomic_write_lines so edits preserve both (#34).
    """
    text = target.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in text else "\n"
    trailing_newline = text.endswith("\n")
    return text.splitlines(), newline, trailing_newline


@_one_edit
def flip_checkbox(target: Path, *, line_number: int, to_done: bool) -> None:
    """Toggle `[ ]` ⇄ `[x]` on the 1-indexed line. Preserves all other bytes.

    Reopening accepts either completion casing (`[x]` or `[X]`) and always
    writes back the canonical open marker `[ ]` (#56).
    """
    lines, newline, trailing = _read_lines_with_style(target)
    idx = line_number - 1
    if not 0 <= idx < len(lines):
        raise ActionItemError(f"flip_checkbox: line {line_number} out of range (1..{len(lines)})")
    line = lines[idx]
    if to_done:
        if "[ ]" not in line:
            raise ActionItemError(f"flip_checkbox: line {line_number} does not contain `[ ]`")
        lines[idx] = line.replace("[ ]", "[x]", 1)
    else:
        m = _DONE_MARK_RE.search(line)
        if m is None:
            raise ActionItemError(f"flip_checkbox: line {line_number} does not contain `[x]`")
        lines[idx] = line[: m.start()] + "[ ]" + line[m.end() :]
    atomic_write_lines(target, lines, newline=newline, trailing_newline=trailing)


@_one_edit
def insert_below(target: Path, *, line_number: int, text: str) -> None:
    """Insert `text` as a new line directly below the 1-indexed line."""
    _require_one_line("insert_below", text)
    lines, newline, trailing = _read_lines_with_style(target)
    idx = line_number - 1
    if not 0 <= idx < len(lines):
        raise ActionItemError(f"insert_below: line {line_number} out of range (1..{len(lines)})")
    lines.insert(idx + 1, text)
    atomic_write_lines(target, lines, newline=newline, trailing_newline=trailing)


@_one_edit
def replace_line(target: Path, *, line_number: int, text: str) -> None:
    """Replace the 1-indexed line wholesale with `text`."""
    _require_one_line("replace_line", text)
    lines, newline, trailing = _read_lines_with_style(target)
    idx = line_number - 1
    if not 0 <= idx < len(lines):
        raise ActionItemError(f"replace_line: line {line_number} out of range (1..{len(lines)})")
    lines[idx] = text
    atomic_write_lines(target, lines, newline=newline, trailing_newline=trailing)


@_one_edit
def replace_lines_with_one(target: Path, *, line_numbers: Collection[int], text: str, below: int | None = None) -> None:
    """Remove the 1-indexed `line_numbers` and put `text` where the first of them was, or directly below the
    line `below` (one above them all) when given."""
    _require_one_line("replace_lines_with_one", text)
    lines, newline, trailing = _read_lines_with_style(target)
    if not line_numbers or not all(1 <= n <= len(lines) for n in line_numbers):
        raise ActionItemError(f"replace_lines_with_one: lines {sorted(line_numbers)} out of range (1..{len(lines)})")
    first = min(line_numbers)
    if below is not None and not 1 <= below < first:
        raise ActionItemError(f"replace_lines_with_one: line {below} isn't above line {first}")
    for n in sorted(line_numbers, reverse=True):
        del lines[n - 1]
    lines.insert(first - 1 if below is None else below, text)
    atomic_write_lines(target, lines, newline=newline, trailing_newline=trailing)


@_one_edit
def delete_line(target: Path, *, line_number: int) -> None:
    """Remove the 1-indexed line entirely."""
    lines, newline, trailing = _read_lines_with_style(target)
    idx = line_number - 1
    if not 0 <= idx < len(lines):
        raise ActionItemError(f"delete_line: line {line_number} out of range (1..{len(lines)})")
    del lines[idx]
    atomic_write_lines(target, lines, newline=newline, trailing_newline=trailing)


@_one_edit
def add_prefix_to_line(target: Path, *, line_number: int, prefix: str) -> None:
    """Insert `[#PREFIX] ` after the checkbox marker on the 1-indexed line.

    Preserves leading whitespace (the parser and backfill candidate regex
    both accept indented top-level items, so the writer must too).
    Accepts both `[x]` and `[X]` checkbox completion markers.

    Refuses if the line already carries a `[#XXXX]` prefix — the caller
    should not be asking to add one if scout.id_map already has a record.
    """
    lines, newline, trailing = _read_lines_with_style(target)
    idx = line_number - 1
    if not 0 <= idx < len(lines):
        raise ActionItemError(f"add_prefix_to_line: line {line_number} out of range (1..{len(lines)})")
    line = lines[idx]
    if short_prefix_pattern().search(line):
        raise ActionItemError(f"add_prefix_to_line: line {line_number} already has prefix")
    m = _CHECKBOX_LINE_RE.match(line)
    if m is None:
        raise ActionItemError(f"add_prefix_to_line: line {line_number} doesn't start with a checkbox marker")
    head_end = m.end()
    lines[idx] = line[:head_end] + f"[#{prefix}] " + line[head_end:]
    atomic_write_lines(target, lines, newline=newline, trailing_newline=trailing)
