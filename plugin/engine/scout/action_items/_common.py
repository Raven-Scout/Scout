"""Shared helpers for action-item mutators.

Factored out of mark_done/snooze/add_comment so each mutator's public
function is a thin wrapper around resolution + the actual mutation +
Event construction.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from pathlib import Path

from scout import paths
from scout.action_items.parser import ActionItem
from scout.action_items.task_fields import TASK_FIELD_KEYS
from scout.errors import ActionItemAmbiguous, ActionItemError, ActionItemNotFound
from scout.id_map import IdMap, IdMapEntry
from scout.ids import new_ulid
from scout.plural import count

# Matches the comment shape that `add-comment` writes:
#   `  - <author>: <text>`
# Author allows letters/digits/`._-` to mirror the parser's tolerance.
# The snooze marker `  - snoozed-until: YYYY-MM-DD` and the board fields
# (`  - State: waiting`, see task_fields.py) also fit this shape; we strip
# those when listing comments since they are not user-authored notes.
_COMMENT_SUB_BULLET_RE = re.compile(r"^(?P<indent>\s+)-\s+(?P<author>[A-Za-z][A-Za-z0-9._-]*)\s*:\s*(?P<text>.+?)\s*$")
_NON_COMMENT_AUTHORS = {"snoozed-until"} | TASK_FIELD_KEYS
# Any task line, at any depth. The comment lister and the plan-marker scan
# (plan_marks.py) use it to keep out of another task's sub-bullets.
TASK_LINE_RE = re.compile(r"^\s*-\s+\[[ xX]\]")

# Names a comment can't be signed with: the line would read back as metadata.
_RESERVED_AUTHORS = _NON_COMMENT_AUTHORS | {"refs", "estimate", "block", "actual"}
# Letters that Unicode doesn't decompose into an ASCII letter and an accent.
_PLAIN_LETTERS = str.maketrans(
    {"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "ı": "i",
     "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "þ": "th", "Þ": "TH"}
)  # fmt: skip


def author_handle(name: str) -> str:
    """`name` in the one shape every reader takes for a comment's author, `[A-Za-z][A-Za-z0-9._-]*`.

    "Priya Example" becomes "Priya-Example". Written as it is, a name with a
    space reads as a plain detail bullet: `edit-comment` and `delete-comment`
    don't list it, and `--index` counts past it to another comment. The rule is
    the app's (`CommentAuthor.handle`), except that it romanizes other scripts
    and this doesn't: a name with no Latin letter becomes "user".
    """
    plain = unicodedata.normalize("NFKD", name.translate(_PLAIN_LETTERS))
    words = re.split(r"[\s-]+", plain)
    kept = [w for w in (re.sub(r"[^A-Za-z0-9._]", "", w) for w in words) if w]
    handle = re.sub(r"^[^A-Za-z]+", "", "-".join(kept)) or "user"
    if handle.lower() in _RESERVED_AUTHORS:
        raise ActionItemError(f"a comment can't be signed {handle!r}: `- {handle}:` marks a task's own data")
    return handle


def one_line(text: str) -> str:
    """`text` with its lines joined by spaces: a comment is one line under its task, and a second line would be
    read as whatever it looks like, a new task included."""
    return " ".join(part for line in text.splitlines() if (part := line.strip()))


def sub_bullet_indent(task_line: str) -> str:
    """The indent of a sub-bullet written under `task_line`: one level deeper than the task's own."""
    return task_line[: _indent(task_line)] + "  "


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" \t"))


def _is_tabbed(line: str) -> bool:
    return "\t" in line[: _indent(line)]


def own_sub_lines(lines: list[str], *, task_line_number: int) -> Iterator[tuple[int, str]]:
    """The `(line_number, line)` of each line in the task's own sub-list, in file order.

    The task's sub-list ends at an empty line or at the first line indented no
    deeper than the task line itself: a sibling task, in a list that is itself
    indented, is indented too. Inside the sub-list, a child task's own
    sub-bullets (the lines indented deeper than the child's line) are skipped.
    Before #556 only an empty or unindented line ended the walk, so `--index`
    could reach the next task's or a child task's sub-bullets.
    """
    idx = task_line_number - 1
    if not 0 <= idx < len(lines):
        raise ActionItemError(f"task line {task_line_number} out of range (1..{len(lines)})")
    task_indent = _indent(lines[idx])
    # Indent of the child task whose sub-bullets are being skipped, if any.
    child_indent: int | None = None
    for number, line in enumerate(lines[idx + 1 :], start=idx + 2):
        if not line.strip():
            return
        indent = _indent(line)
        # Stop when we drop back to the task's own level (or above it): the
        # next task, a plain bullet or a paragraph.
        if indent <= task_indent:
            return
        if TASK_LINE_RE.match(line):
            # A child task. Its sub-bullets are its own; a grandchild task is
            # one of them.
            if child_indent is None or indent <= child_indent:
                child_indent = indent
            continue
        if child_indent is not None:
            if indent > child_indent:
                continue
            child_indent = None
        yield number, line


def list_comment_lines(path: Path, *, task_line_number: int) -> list[tuple[int, str, str]]:
    """The comments under `task_line_number`.

    Returns a list of `(line_number, author, text)` tuples for each comment
    `  - <author>: <text>` sub-bullet attached to the task (:func:`own_sub_lines`),
    in file order. The `snoozed-until` marker and board fields are filtered
    out — they're machine metadata, not user-authored comments.

    The /scout-plan markers (`  - estimate: 45m`, see plan_marks.py) stay in
    this list on purpose. `--index` is what every Scout.app version sends: an
    app from before the plan chip shows the markers as comments, and a newer
    one hides them and adds the markers above a comment back into the index it
    sends (`TaskPlan.engineCommentIndex`). Skipping them here would make one
    of the two edit the wrong line.
    """
    lines = path.read_text(encoding="utf-8").splitlines()
    comments: list[tuple[int, str, str]] = []
    for number, line in own_sub_lines(lines, task_line_number=task_line_number):
        m = _COMMENT_SUB_BULLET_RE.match(line)
        # Anything else indented is a detail bullet; comments may follow it.
        if m is not None and m.group("author").lower() not in _NON_COMMENT_AUTHORS:
            comments.append((number, m.group("author"), m.group("text")))
    return comments


def select_comment(
    *,
    candidates: list[tuple[int, str, str]],
    index: int | None,
    text: str | None,
) -> tuple[int, str, str]:
    """Pick a single comment from `candidates` by 1-based `index` or substring `text`.

    Exactly one of `index` / `text` must be provided. Substring matching is
    case-insensitive against the comment body and must resolve to exactly
    one row — ambiguous matches raise.
    """
    if (index is None) == (text is None):
        raise ActionItemError("comment selector requires exactly one of --index or --text")
    if not candidates:
        raise ActionItemError("no comments found on this task")
    if index is not None:
        if index < 1 or index > len(candidates):
            raise ActionItemError(f"--index {index} out of range; task has {count(len(candidates), 'comment')}")
        return candidates[index - 1]
    assert text is not None
    needle = text.lower()
    matches = [c for c in candidates if needle in c[2].lower()]
    if not matches:
        raise ActionItemError(f"no comment matched text: {text!r}")
    if len(matches) > 1:
        raise ActionItemError(
            f"ambiguous comment text {text!r}; matched {len(matches)}:\n"
            + "\n".join(f"  {i + 1}. {c[2]}" for i, c in enumerate(matches))
        )
    return matches[0]


def resolve_target(
    *,
    items: list[ActionItem],
    data_dir: Path,
    by_id: str | None,
    by_subject: str | None,
    status: str = "open",
) -> tuple[ActionItem, str, str]:
    """Resolve which `ActionItem` a mutator should act on.

    Returns `(target, item_ulid, via)` where `via` is `"id"` or
    `"subject"`. `item_ulid` may be empty string if a `--by-subject` lookup
    matched a legacy unprefixed line and no IdMap entry exists for it.

    `status` constrains the --subject lookup ("open" for mutations of live
    tasks, "done" for undo/reopen). The --by-id path is status-agnostic:
    a stable id is unique, so status filtering would only create
    found-but-wrong-status dead ends.

    Raises `ActionItemError` on bad arguments, `ActionItemNotFound` on an
    unknown prefix or no match, and `ActionItemAmbiguous` on more than one
    match. Both are `ActionItemError` subclasses with their own exit codes.
    """
    if (by_id is None) == (by_subject is None):
        raise ActionItemError("resolve_target requires exactly one of by_id or by_subject")

    id_map = IdMap.load(data_dir)

    if by_id is not None:
        entry = id_map.lookup_by_prefix(by_id)
        candidates = [i for i in items if i.short_prefix == by_id]
        if len(candidates) > 1:
            raise ActionItemAmbiguous(
                f"ambiguous id [#{by_id}]; matched {len(candidates)} tasks:\n"
                + "\n".join(f"  - {c.title}" for c in candidates)
            )
        match = candidates[0] if candidates else None
        if entry is None:
            # The briefing / consolidation skill can write a fresh `[#XXXX]`
            # line straight into the markdown without calling
            # `add_prefix_to_line` — which means the prefix lives in the
            # file but never gets registered. If we can see the prefix on a
            # real task line in this same file, auto-register it now and
            # carry on. This keeps `mark-done --by-id` working even when
            # the skill writer skips registration. (Legacy unprefixed lines
            # still need `--by-subject`; the error message points the way.)
            if match is None:
                raise ActionItemNotFound(
                    f"prefix [#{by_id}] not found in id-map; if this is a legacy line, retry with --by-subject"
                )
            entry = IdMapEntry(
                ulid=new_ulid(),
                short_prefix=by_id,
                last_title=match.title,
                last_file=str(paths.action_items_daily_path(data=data_dir).name),
                last_line=match.line_number,
            )
            id_map.register(entry)
            id_map.save()
            return match, entry.ulid, "id"
        if match is None:
            raise ActionItemNotFound(f"prefix [#{by_id}] is in id-map but not present in this file")
        return match, entry.ulid, "id"

    # by_subject path
    assert by_subject is not None  # enforced by the exactly-one-of check above
    # Match against the cleaned title, NOT the raw_line. raw_line includes
    # the `[#XXXX]` prefix marker and priority emoji, which would cause a
    # user search for e.g. "A3F7" to silently match the prefix token of an
    # unrelated task. Users wanting to find by prefix should use --by-id.
    needle = by_subject.lower()
    matches = [i for i in items if i.status == status and needle in i.title.lower()]
    if len(matches) == 0:
        raise ActionItemNotFound(f"no {status} task matched subject: {by_subject!r}")
    if len(matches) > 1:
        raise ActionItemAmbiguous(
            f"ambiguous subject {by_subject!r}; matched:\n" + "\n".join(f"  - {m.title}" for m in matches)
        )
    match = matches[0]
    # A sub-task can't be picked here, so when the text fits one too, the task
    # that is left may not be the one meant: refuse. Only for tab-indented
    # sub-tasks, which were tasks of their own until a tab counted as a level;
    # for space-indented ones the text has always picked the task.
    subtasks = [
        s
        for i in items
        for s in i.subtasks
        if _is_tabbed(s.raw_line) and s.status == status and needle in s.title.lower()
    ]
    if subtasks:
        raise ActionItemAmbiguous(
            f"ambiguous subject {by_subject!r}; matched a task and {count(len(subtasks), 'sub-task')}:\n"
            + "\n".join(f"  - {m.title}" for m in [match, *subtasks])
        )
    item_ulid = ""
    if match.short_prefix:
        sub_entry = id_map.lookup_by_prefix(match.short_prefix)
        if sub_entry is not None:
            item_ulid = sub_entry.ulid
    return match, item_ulid, "subject"
