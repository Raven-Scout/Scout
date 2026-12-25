"""``scoutctl hosted finish``: checks what the agent on Agnes wrote, and makes the posts from it.

The agent leaves ``briefing.md``, ``actions.md`` and ``sources.json`` in the output folder
(``phases/agnes/briefing.md``). This command names everything that is wrong with them at once, because the agent has
few tries, or writes ``posts/01.md`` (the briefing) and on (the list, split between items). It first removes the posts
of an earlier try, so a refusal leaves nothing old to post. The notes are only read.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TypeVar
from zoneinfo import ZoneInfo

from scout import paths, safe_write
from scout.hosted import output
from scout.hosted.output import HostedError
from scout.kb.wikilinks import body_links, norm_target, path_keys_for_md
from scout.plural import count

POST_MAX = 7_500  # characters
POSTS_MAX = 15
NAMED_WITHIN = 600  # the characters of the briefing that name what could not be read
FILE_MAX = 1_000_000  # bytes
STATUSES = ("read", "failed", "not_connected")

# The same four as in the script of phases/agnes/briefing.md, "Before You Run Finish". Signs may stand between the box
# and an item's tag (`⬜`, `🔴`, `**`), but no word: a tag further on is only mentioned. A comment that is never closed
# hides nothing, and one quoted in backticks is text (the first group, which stays): neither may make open items
# disappear.
OPEN_TAG = re.compile(r"^[ \t]*- \[ \][^\w\[\n]*(\[#\w+\])", re.MULTILINE)
KEPT_TAG = re.compile(r"^[ \t]*- \[[ xX]\][^\w\[\n]*(\[#\w+\])", re.MULTILINE)
UNTAGGED = re.compile(r"^[ \t]*- \[ \](?![^\w\[\n]*\[#\w+\]).*", re.MULTILINE)
COMMENT = re.compile(r"(?s)((`+)[^`\n]*\2)|<!--.*?-->")

# "Not read:" at the start of a line or a sentence, up to the end of either.
_NOT_READ = re.compile(
    r"(?:^[ \t>#*_+-]*|[.!?][*_]*[ \t]+[*_]*)not read[*_]*:(?P<sources>(?:[^.!?\n]|[.!?](?![\s*_]|$))*)",
    re.IGNORECASE | re.MULTILINE,
)
_ASIDE = re.compile(r"\((?:[^()\n]|\([^()\n]*\))*\)|https?://\S*[^\s.,;:!?)]")  # a reason, a web address
_LEFTOVER = re.compile(r"\.(\d{2,}\.md)\.[0-9a-f]{12}\.tmp")  # as safe_write names a file it is still writing
_CANT_WRITE = (
    "make room if the disk is full, and run finish again. If that doesn't help, end the run, report this message and "
    "post nothing from posts/."
)
_CODE = re.compile(r"(`+)[^`\n]*\1")
_CHECKBOX = re.compile(r"\s*[-*+] \[[ xX]\]\s")
_BOX = re.compile(r"\s*[-*+] \[[ xX]\]\s*")
_OWN_TAG = re.compile(r"^([^\w\[\n]*)\[#\w+\]\s*")
_TITLE_ENDS = re.compile(r"\s[—–·]\s")
_LINK = re.compile(r"\[\[(?:[^\[\]|\n]*\|)?([^\[\]\n]*)\]\]|\[([^\[\]\n]*)\]\([^()\n]*\)")
_MARKUP = re.compile(r"~~|[*`<>|\\\[\]]|(?<!\w)_+|_+(?!\w)")
_ITEM = re.compile(r"(?:[-*+]|\d{1,9}[.)])\s")
_HEADING = re.compile(r"(#{1,6})(?:\s|$)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_LIST_NAME = re.compile(r"action-items-(\d{4}-\d{2}-\d{2})\.md")
_NAMED_MAX = 10  # names of one kind in a message, and characters of each below
_NAME_MAX = 60
_T = TypeVar("_T")


def finish(*, out: str, trial: bool) -> dict[str, Any]:
    """Check the three files and write the posts. The answer has the shape of ``prepare``'s."""
    return output.answer("finish", lambda: _finish(out, trial))


def _finish(out: str, trial: bool) -> str:
    if not out.strip():
        raise HostedError("Say which folder holds the files you wrote, with --out.")
    vault = os.environ.get("SCOUT_DATA_DIR", "").strip()
    notes = paths.resolve_path(vault) if vault else None
    folder = output.checked_folder(paths.resolve_path(out), notes)
    with output.writing(folder, _CANT_WRITE):
        problems = _remove_old(folder)
    if not trial:
        raise HostedError("Only trial runs exist so far: add --trial.")
    if notes is None or not (notes / paths.VAULT_MARKER).is_file():
        raise HostedError(
            "SCOUT_DATA_DIR doesn't name the notes folder: run the whole finish command as the instructions give it."
        )
    run = _prepared(folder, "assemble", "run.json")
    if run is None:
        raise HostedError(
            "run.json is missing or isn't as prepare wrote it: delete it if it is there, run the context, kb-filter "
            "and assemble steps of prepare again, and then finish."
        )

    briefing, actions, sources = (
        _or_problem(problems, _written, folder, name) for name in ("briefing.md", "actions.md", "sources.json")
    )
    today = datetime.now(ZoneInfo(run["timezone"])).date().isoformat()
    previous = _or_problem(problems, _previous, notes, today)
    unread = _check_sources(sources, run["connectors"], problems) if sources is not None else []
    if briefing is not None:
        _check_briefing(briefing, unread, problems)
    remarks: list[str] = []
    not_found = ""
    posts: list[str] = []
    if actions is not None:
        ending = _about_the_notes(run)
        if previous is not None:
            remarks, not_found = _check_dropped(previous[0], previous[1], actions, _tasks(folder), problems)
            if not_found:
                ending = f"{not_found}\n\n{ending}"
                remarks.append(not_found)
        _check_comments(actions, problems)
        posts, too_long = split(actions, ending)
        problems += too_long
        if 1 + len(posts) > POSTS_MAX:
            problems.append(
                f"actions.md is too long: with the briefing it makes {1 + len(posts)} posts, and at most {POSTS_MAX} "
                "are allowed. Shorten the items, without leaving one out."
            )
    if problems:
        numbered = " ".join(f"{n}) {problem}" for n, problem in enumerate(problems, 1))
        what = problems[0] if len(problems) == 1 else f"{len(problems)} things to correct: {numbered}"
        raise HostedError(" ".join([what, *remarks]))
    files = {f"posts/{n:02}.md": text for n, text in enumerate([(briefing or "").strip(), *posts], 1)}
    try:
        with output.writing(folder, _CANT_WRITE):
            (folder / "posts").mkdir(exist_ok=True)
        output.write(folder, "finish", files, advice=_CANT_WRITE)
    except HostedError:  # a full disk, say: half of the posts are worse than none
        with contextlib.suppress(OSError):
            _remove_old(folder)
        raise
    done = f"Wrote {count(len(files), 'post')} to {folder}. Post them here, in this order: {', '.join(files)}."
    if not_found:
        remarks.append("The last post says so: if you dropped one, put it back and run finish again before you post.")
    return " ".join([done, *remarks])


def _or_problem(problems: list[str], read: Callable[..., _T], *args: object) -> _T | None:
    """What ``read`` finds, or None with its refusal added to ``problems``: the rest is checked all the same."""
    try:
        return read(*args)
    except HostedError as e:
        problems.append(str(e))
        return None


# ----- the files ------------------------------------------------------------------


def _remove_old(folder: Path) -> list[str]:
    """Remove the posts this command wrote, and one it was still writing when it was stopped. Any other file there is
    a problem: the agent posts all of ``posts/``."""
    hashes = output.record(folder, "finish").get("files", {})
    posts, others = folder / "posts", []
    if posts.is_symlink() or (posts.exists() and not posts.is_dir()):
        others.append("posts")
    elif posts.is_dir():
        for path in sorted(posts.iterdir()):
            name = f"posts/{path.name}"
            leftover = _LEFTOVER.fullmatch(path.name)
            if path.is_symlink() or not path.is_file():
                others.append(name)
            elif leftover and f"posts/{leftover[1]}" in hashes:
                path.unlink()
            elif name in hashes and output.digest(path.read_bytes()) == hashes[name]:
                path.unlink()
            else:
                others.append(name)
    if hashes:
        (folder / ".finish.json").unlink()
    elif os.path.lexists(folder / ".finish.json"):
        others.append(".finish.json")
    if not others:
        return []
    return [f"The output folder has {_names(others)}, not written by this command or changed since: delete it."]


def _prepared(folder: Path, step: str, name: str) -> dict[str, Any] | None:
    """What ``step`` of prepare wrote to ``name``, or None when it isn't there as prepare wrote it."""
    try:
        with safe_write.open_read(folder / name) as file:
            data = file.read()
        found = json.loads(data)
    except (OSError, ValueError, RecursionError):
        return None
    same = output.digest(data) == output.record(folder, step).get("files", {}).get(name)
    return found if same and isinstance(found, dict) else None


def _written(folder: Path, name: str) -> str:
    try:
        with safe_write.open_read(folder / name) as file:
            data = file.read(FILE_MAX + 1)
        if len(data) > FILE_MAX:
            raise HostedError(f"{name} is over 1 MB: write it again, with only what the instructions ask for.")
        text = _text(data)
    except FileNotFoundError:
        raise HostedError(f"{name} isn't there: write it in the output folder.") from None
    except safe_write.UnsafeFileError:
        raise HostedError(f"{name} isn't an ordinary file: delete it, and write the text to a new file.") from None
    except OSError:
        raise HostedError(f"{name} can't be read: delete it, and write it again.") from None
    except UnicodeDecodeError:
        raise HostedError(f"{name} isn't UTF-8 text: write it again as UTF-8.") from None
    if not text.strip():
        raise HostedError(f"{name} is empty: write it as the instructions say.")
    if found := _CONTROL.search(text):
        line = text.count("\n", 0, found.start()) + 1
        raise HostedError(f"{name} has a control character (U+{ord(found[0]):04X}) on line {line}: take it out.")
    return text


def _text(data: bytes) -> str:
    return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")


def _names(names: Iterable[str]) -> str:
    """Names the agent or a file chose, short enough for a message."""
    return _listed([_short(name) for name in names])


def _listed(entries: Sequence[str]) -> str:
    more = f" and {len(entries) - _NAMED_MAX} more" if len(entries) > _NAMED_MAX else ""
    return ", ".join(entries[:_NAMED_MAX]) + more


def _short(text: str) -> str:
    text = output.one_line(text)
    return text if len(text) <= _NAME_MAX else f"{text[:_NAME_MAX]}…"


# ----- briefing.md and sources.json -----------------------------------------------


def _check_sources(text: str, connectors: Sequence[str], problems: list[str]) -> list[str]:
    """The connectors that could not be read."""
    try:
        sources = json.loads(text)
    except (ValueError, RecursionError) as e:
        where = f" (line {e.lineno})" if isinstance(e, json.JSONDecodeError) else ""
        problems.append(f"sources.json isn't valid JSON{where}: write it again as the instructions show.")
        return []
    if not isinstance(sources, dict):
        problems.append("sources.json must be one JSON object, with an entry for each connector in run.json.")
        return []
    if missing := [key for key in connectors if key not in sources]:
        problems.append(f"sources.json has no entry for {', '.join(missing)}: add it, as run.json lists it.")
    if others := [key for key in sources if key not in connectors]:
        problems.append(f"sources.json names {_names(others)}, which run.json doesn't list: take it out.")
    unread = []
    for key in connectors:
        if key not in sources:
            continue
        entry = sources[key] if isinstance(sources[key], dict) else {}
        status, reason = entry.get("status"), entry.get("reason")
        if status not in STATUSES:
            problems.append(f"In sources.json, the status of {key} must be one of {', '.join(STATUSES)}.")
        elif status != "read":
            unread.append(key)
            if not (isinstance(reason, str) and reason.strip()):
                problems.append(f"In sources.json, {key} is {status} without a reason: say in a few words why.")
    return unread


def _check_briefing(text: str, unread: Sequence[str], problems: list[str]) -> None:
    text = text.strip()
    if len(text) > POST_MAX:
        problems.append(
            f"briefing.md has {len(text):,} characters, and at most {POST_MAX:,} fit in a post: write a shorter one."
        )
    # Only as "Not read: …": "Nothing on your calendar today" must not pass for a calendar that could not be read.
    plain = _ASIDE.sub(lambda aside: " " * len(aside[0]), text[:POST_MAX])
    lists = [found.span("sources") for found in _NOT_READ.finditer(plain)]
    if unnamed := [key for key in unread if not any(_named(key, plain, *span) for span in lists)]:
        problems.append(
            f"The first {NAMED_WITHIN} characters of briefing.md don't say that {', '.join(unnamed)} could not be "
            f"read. Write a line there in this form: Not read: {', '.join(f'{key} (the reason)' for key in unnamed)}."
        )


def _named(key: str, text: str, start: int, end: int) -> bool:
    """Whether ``key`` is a word of its own there: not a part of ``github.com`` or ``my-github``."""
    word = re.compile(rf"(?<![^\W_])(?<![^\W_][-_.]){re.escape(key)}(?![^\W_]|[-_.][^\W_])", re.IGNORECASE)
    return any(found.end() <= min(end, NAMED_WITHIN) for found in word.finditer(text, start))


# ----- the previous list ----------------------------------------------------------


def _previous(vault: Path, today: str) -> tuple[str, str] | None:
    """The date and the text of the latest list up to ``today``, or None when there is no list."""
    folder = paths.action_items_dir(vault)
    if not os.path.lexists(folder):
        return None
    name = ""
    try:
        dates = [m[1] for entry in os.listdir(folder) if (m := _LIST_NAME.fullmatch(entry)) and m[1] <= today]
        if not dates:
            return None
        name = f"/action-items-{max(dates)}.md"
        with safe_write.open_read(f"{folder}{name}") as file:
            return max(dates), _text(file.read())
    except (OSError, UnicodeDecodeError):
        raise HostedError(
            f"action-items{name} in the notes can't be read, so nothing shows whether an item was dropped: end the run "
            "and report this message. The owner has to correct it on their computer and sync the notes again."
        ) from None


@dataclass(frozen=True)
class _Task:
    muted: bool
    links: set[str]  # each way a wikilink can name its note
    names: set[str]


def _tasks(folder: Path) -> list[_Task] | None:
    """The unfinished task notes, or None when session-context.json doesn't say which ones are muted."""
    context = _prepared(folder, "context", "session-context.json") or {}
    triggers, rows = context.get("surface_triggers"), context.get("personal_tasks")
    muted = triggers.get("muted") if isinstance(triggers, dict) else None
    if not (isinstance(muted, list) and all(isinstance(path, str) for path in muted)):
        return None
    if not (isinstance(rows, list) and all(isinstance(row, dict) for row in rows)):
        return None
    tasks = []
    for row in rows:
        path, names = str(row.get("path")), [str(row[key]) for key in ("name", "title") if row.get(key)]
        tasks.append(_Task(path in muted, path_keys_for_md(path, names), {_folded(name) for name in names}))
    return tasks


def _folded(text: str) -> str:
    """The words of ``text``: what two spellings of a title have in common."""
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def _title(line: str) -> str:
    """The title of the item ``line``, as plain text: what is bold at its start, or else what comes before a dash."""
    text = _OWN_TAG.sub(r"\1", _BOX.sub("", line, count=1), count=1)
    bold = _BOLD.search(text)
    # `**Urgent:** Call Sam` has a label there, not its title.
    if bold and not _folded(text[: bold.start()]) and _folded(bold[1]) and not bold[1].rstrip().endswith(":"):
        text = bold[1]
    else:
        text = _TITLE_ENDS.split(text, maxsplit=1)[0]
    text = _MARKUP.sub("", _LINK.sub(lambda link: link[1] or link[2] or "", text))
    return "".join(c if c.isprintable() else " " for c in text).strip()


def _check_dropped(
    date: str, previous: str, actions: str, tasks: list[_Task] | None, problems: list[str]
) -> tuple[list[str], str]:
    """Every open item of the previous list has to be in ``actions``, unless it is about a muted task: one with a tag by
    its tag, as often as there, and one without by its title. A title may have been reworded, so a missing one is no
    problem, only named. Returns what the answer has to say, and the sentence that names those titles."""
    lines = COMMENT.sub(r"\1", previous).split("\n")
    known = {found[1] for line in lines if (found := KEPT_TAG.match(line))}
    kept: Counter[str] = Counter()
    for line in COMMENT.sub(r"\1", actions).split("\n"):
        tag = KEPT_TAG.match(line)
        if tag:
            kept[tag[1]] += 1
        if _CHECKBOX.match(line) and not (tag and tag[1] in known):  # that one is the item of its tag
            kept[_folded(_title(line))] += 1

    items: dict[str, list[int]] = {}  # tag, or the words of the title -> the lines of its items
    above: int | None = None  # the indent of the open item that has the line under it
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        # As Scout's own parser has it: two columns further in, a line belongs to the item above. The agent may
        # shorten that one, so a part without a tag isn't looked for.
        part = above is not None and _indent(line) >= above + 2
        if not part:
            above = None
        if tag := OPEN_TAG.match(line):
            key = tag[1]
        elif not part and UNTAGGED.match(line):
            key = _folded(_title(line))
        else:
            continue
        if not part:
            above = _indent(line)
        if key:
            items.setdefault(key, []).append(i)

    dropped: list[str] = []
    not_found: list[str] = []
    muted: list[str] = []
    for key, starts in items.items():
        if kept[key] >= len(starts):
            continue
        tagged = key.startswith("[#")
        name = key if tagged else f"“{_short(_title(lines[starts[0]]))}”"
        if all(_is_muted(_own_lines(lines, start), tasks or []) for start in starts):
            muted.append(name)
            continue
        if len(starts) > 1:
            name += f" ({len(starts)} items there, {kept[key]} here)"
        (dropped if tagged else not_found).append(name)
    if dropped:
        problems.append(
            f"actions.md lacks {', '.join(dropped)}, open in the list of {date}: put each one back, open or finished, "
            f"with the tag right after the box, as in `- [ ] {dropped[0].split()[0]}`."
        )
    remarks = [f"Left out of the list, because the task is muted: {', '.join(muted)}."] if muted else []
    if tasks is None:
        remarks = ["session-context.json doesn't say which tasks are muted, so none was taken as muted."]
    if not not_found:
        return remarks, ""
    return remarks, f"Open in the list of {date}, but not in this one under the same title: {_listed(not_found)}."


def _own_lines(lines: Sequence[str], start: int) -> list[str]:
    """The item at ``start`` and the lines under it, without the items in it."""
    own, inner = [lines[start]], None
    for line in lines[start + 1 :]:
        if not line.strip():
            continue
        if _indent(line) <= _indent(lines[start]):
            break
        if inner is not None and _indent(line) > inner:
            continue
        inner = _indent(line) if _CHECKBOX.match(line) else None
        if inner is None:
            own.append(line)
    return own


def _indent(line: str) -> int:
    return len(line[: len(line) - len(line.lstrip())].expandtabs(4))


def _is_muted(item: Sequence[str], tasks: Sequence[_Task]) -> bool:
    """Whether ``item`` names a task, by a link or as its title, and every task it names is muted."""
    found = []
    for link in body_links("\n".join(item)):
        hits = [task.muted for task in tasks if {link.target, norm_target(link.target)} & task.links]
        if not hits and link.target.rpartition("/")[2].casefold().startswith("task-"):
            return False  # a finished task, or one that isn't known
        found += hits
    if title := _folded(_title(item[0])):
        found += [task.muted for task in tasks if title in task.names]
    return bool(found) and all(found)


# ----- the list as posts ----------------------------------------------------------


def _check_comments(actions: str, problems: list[str]) -> None:
    lines = [n for n, line in enumerate(actions.split("\n"), 1) if "<!--" in _CODE.sub("", line)]
    if lines:
        problems.append(f"actions.md has a comment (<!--) on line {_names(map(str, lines))}: take it out.")


def _about_the_notes(run: dict[str, Any]) -> str:
    at = datetime.fromisoformat(run["notes_committed_at"]).strftime("%Y-%m-%d %H:%M")
    return f"Notes: version {run['notes_commit'][:12]}, from {at} ({run['timezone']})."


def split(actions: str, last_line: str) -> tuple[list[str], list[str]]:
    """``actions`` as posts, the last of them ending with ``last_line``; and what is too long for a post."""
    lines = actions.split("\n")
    parts = _parts(lines)
    before = [0]  # characters before each line
    for line in lines:
        before.append(before[-1] + len(line) + 1)
    ending = f"\n\n{last_line}"
    too_long: list[str] = []
    posts: list[list[int]] = []
    for start, end, item in parts:
        size = before[end] - before[start] - 1
        if size > POST_MAX:
            too_long.append(f"{size:,} for “{_short(lines[item])}”")
        # The last item takes ``last_line`` with it, unless no post has room for both.
        with_ending = end == parts[-1][1] and size + len(ending) <= POST_MAX
        room = POST_MAX - (len(ending) if with_ending else 0)
        if posts and before[end] - before[posts[-1][0]] - 1 <= room:
            posts[-1][1] = end
        else:
            posts.append([start, end])
    texts = ["\n".join(lines[start:end]) for start, end in posts]
    if len(texts[-1]) + len(ending) <= POST_MAX:
        texts[-1] += ending
    else:
        texts.append(last_line)
    if not too_long:
        return texts, []
    return texts, [
        f"In actions.md, an item with its lines and the heading above it has over {POST_MAX:,} characters, too many "
        f"for a post: {_listed(too_long)}. Shorten it; a line indented under another is a part of it."
    ]


def _parts(lines: Sequence[str]) -> list[tuple[int, int, int]]:
    """What stays together: an item with the more indented lines under it, and with the headings and text above it when
    it is the first of its section. Each as its first line, the line after its last, and the line that names it."""
    parts: list[list[int]] = []
    level = 0  # of the last heading, while no item has followed it
    indent: int | None = None  # of the item or line above; None under a heading
    above = 0  # that item or line
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        here, text = _indent(line), line.lstrip()
        if indent is not None and here > indent:
            parts[-1][1:] = [i + 1, above]
            if _ITEM.match(line.lstrip()):
                level = 0
            continue
        heading, item = _HEADING.match(text), _ITEM.match(text)
        # A heading of the same level or a higher one: the section above it is empty.
        joins = level > 0 and (heading is None or len(heading[1]) > level)
        if joins:
            parts[-1][1] = i + 1
        else:
            parts.append([i, i + 1, i])
        if heading:
            level, indent = len(heading[1]), None
        else:
            indent, above = here, i
            if item:
                level, parts[-1][2] = 0, i
    return [(start, end, name) for start, end, name in parts]


__all__ = ["finish"]
