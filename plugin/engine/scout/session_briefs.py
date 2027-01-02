"""Session briefs: a short page about one client or project, handed to an interactive session that is about it.

An agent that has the vault and isn't told where to look often doesn't look, and one told "check Scout first" in every
session looks for nothing in most of them. A brief is the middle way: the owner writes one short Markdown file per
subject, naming the few notes that matter, and :mod:`scout.hooks.session_brief` puts it in a session's context when
the prompt names the subject (or the session works in one of its folders), once per session.

**A brief** is ``.scout-state/session-briefs/<name>.md`` in the vault::

    ---
    for: [Acme, Acme Corp]      # words that say a prompt is about it
    folders: [acme-app]         # optional: folder names; a session working in one gets the brief too
    ---
    Who they are, which notes to read before which kind of work, what is easy to get wrong.

- **No briefs, no effect.** The shell stage of the hook exits before starting Python when the folder holds none.
- **The owner's, never a run's.** What is in the folder reaches the owner's own sessions as context, so a scheduled
  run that read something hostile must not be able to write there: it is one of the places both layers of the run
  gate protect (:data:`scout.kb.hook_paths.SESSION_BRIEFS`), and :func:`add` and :func:`remove` refuse in a run.
- **It stays on this computer's side.** ``.scout-state`` is local-only in the privacy policy, and a cloud session
  gets no brief. The folder's own ``.gitignore`` keeps the briefs out of the vault's history.
- ``.scout-logs/session-briefs.jsonl`` has a row for each brief handed over: when, which session, which brief, and
  why. It holds no prompt text. It is also how a session gets each brief once.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePath
from typing import Any

from scout import jsonl_log, paths, safe_write

FOLDER = "session-briefs"
LOG_NAME = "session-briefs.jsonl"
LOG_MAX_BYTES = 1024 * 1024
# A hook's context is cut to a file and a preview past 10,000 characters, so two briefs and the lines around them
# must fit. A brief is meant to be far shorter: about 250 words.
MAX_CHARS = 3_500
MAX_HANDED = 2
MAX_FILE_BYTES = 64 * 1024
MIN_WORD = 3  # a shorter name matches too much

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
_NOTE = re.compile(r"(?<![\w.-])((?:knowledge-base|action-items|meetings)/[^\s`'\"()\[\]<>|]+?\.md)\b")


class BriefError(Exception):
    """A brief that can't be used, in words for the owner."""


@dataclass(frozen=True)
class Brief:
    name: str
    words: tuple[str, ...]
    folders: tuple[str, ...]
    text: str

    @property
    def title(self) -> str:
        return self.words[0] if self.words else self.name

    def notes(self) -> list[str]:
        """The vault notes the brief names, in order."""
        return list(dict.fromkeys(_NOTE.findall(self.text)))


@dataclass(frozen=True)
class Match:
    brief: Brief
    why: str  # "prompt" or "folder"
    what: str  # the word or folder name that matched


def folder(vault: Path) -> Path:
    return paths.state_dir(vault) / FOLDER


def with_settings(raw: str, words: Sequence[str], folders: Sequence[str]) -> str:
    """``raw``, a page with no settings of its own, with these at its top."""
    import json

    if raw.startswith("---"):
        raise BriefError("the file has settings at its top already: change `for:` and `folders:` there")
    lines = [
        f"{key}: {json.dumps(list(v), ensure_ascii=False)}" for key, v in (("for", words), ("folders", folders)) if v
    ]
    return "\n".join(["---", *lines, "---", raw])


def _strings(value: object, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    items = value.split(",") if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(i, str | int) for i in items):
        raise BriefError(f"`{key}:` must be a list of names, like [Acme, Acme Corp]")
    return tuple(dict.fromkeys(s for i in items if (s := " ".join(str(i).split()))))


def parse(name: str, raw: str) -> Brief:
    """The brief in ``raw``. :class:`BriefError` says what to change."""
    import yaml

    from scout.kb.frontmatter import frontmatter_block

    if not _NAME.fullmatch(name):
        raise BriefError(f"{name!r} can't be a brief's name: use lowercase letters, digits and hyphens")
    lines = raw.splitlines()
    block = frontmatter_block(lines)
    if block is None:
        raise BriefError("it has no settings at the top: start with `---`, `for: [Acme]` and `---`")
    try:
        meta = yaml.safe_load("\n".join(block))
    except yaml.YAMLError as exc:
        raise BriefError(f"the settings at the top can't be read: {str(exc).splitlines()[0]}") from None
    if not isinstance(meta, dict):
        raise BriefError("the settings at the top must be `key: value` lines")
    words, folders = _strings(meta.get("for"), "for"), _strings(meta.get("folders"), "folders")
    if not words and not folders:
        raise BriefError("nothing says which sessions it is for: add `for: [Acme]`")
    short = [w for w in (*words, *folders) if len(w) < MIN_WORD]
    if short:
        raise BriefError(f"{short[0]!r} is too short to match on: use at least {MIN_WORD} characters")
    if any("/" in f or "\\" in f for f in folders):
        raise BriefError("`folders:` takes folder names, like acme-app, not paths")
    text = "\n".join(lines[len(block) + 2 :]).strip()
    if not text:
        raise BriefError("it has no text")
    if len(text) > MAX_CHARS:
        raise BriefError(f"it has {len(text):,} characters and may have {MAX_CHARS:,}: name notes, don't copy them")
    return Brief(name, words, folders, text)


def load(vault: Path) -> tuple[list[Brief], dict[str, str]]:
    """Every usable brief by name, and what is wrong with each of the others."""
    briefs: list[Brief] = []
    problems: dict[str, str] = {}
    try:
        files = sorted(p for p in folder(vault).iterdir() if p.suffix == ".md" and not p.name.startswith("."))
    except OSError:
        return [], {}
    for path in files:
        try:
            # A link or a FIFO is refused, not followed or waited on.
            with safe_write.open_read(path, encoding="utf-8", errors="replace") as f:
                raw = f.read(MAX_FILE_BYTES + 1)
            briefs.append(parse(path.stem, raw))
        except BriefError as exc:
            problems[path.name] = str(exc)
        except OSError as exc:
            problems[path.name] = f"it can't be read ({exc.strerror or type(exc).__name__})"
    return briefs, problems


def _named(word: str, text: str) -> bool:
    """Whether ``text`` has ``word`` as a word of its own, in any letter case and spacing."""
    pattern = r"\s+".join(re.escape(part) for part in word.casefold().split())
    return re.search(rf"(?<!\w){pattern}(?!\w)", text) is not None


def match(briefs: Sequence[Brief], prompt: str, cwd: str | None) -> list[Match]:
    """The briefs this prompt calls for: those it names, then those whose folder the session works in."""
    text = prompt.casefold()
    parts = {p.casefold() for p in PurePath(cwd).parts} if cwd else set()
    named, placed = [], []
    for brief in briefs:
        word = next((w for w in brief.words if _named(w, text)), None)
        if word is not None:
            named.append(Match(brief, "prompt", word))
            continue
        place = next((f for f in brief.folders if f.casefold() in parts), None)
        if place is not None:
            placed.append(Match(brief, "folder", place))
    return [*named, *placed]


def _log(vault: Path) -> Path:
    return paths.logs_dir(vault) / LOG_NAME


def handed(vault: Path, session_id: str) -> list[str]:
    """The names of the briefs this session already has, in the order it got them."""
    rows = jsonl_log.since(_log(vault), None)
    return list(dict.fromkeys(str(r.get("brief")) for r in rows if r.get("session_id") == session_id))


def sessions(vault: Path) -> dict[str, int]:
    """How many sessions the log says got each brief."""
    got: dict[str, set[str]] = {}
    for row in jsonl_log.since(_log(vault), None):
        got.setdefault(str(row.get("brief")), set()).add(str(row.get("session_id")))
    return {name: len(ids) for name, ids in got.items()}


def record(vault: Path, session_id: str, brief: str, why: str) -> None:
    row = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), "session_id": session_id, "brief": brief, "why": why}
    jsonl_log.append(_log(vault), row, max_bytes=LOG_MAX_BYTES)


def _note_lines(vault: Path, notes: Sequence[str], inside: bool) -> list[str]:
    """What the session should know about the notes a brief names: which are gone, and which it may not open or show.

    A brief relaxes nothing: outside the vault a session reads as ``elsewhere`` (the scout-ask skill's rule), and a
    note closed to that reader is said to be closed, so the session doesn't run into the refusal."""
    from scout.kb.privacy import label_file, load_policy, normalize_rel, visible_to
    from scout.kb.reader import ELSEWHERE_READER

    missing = [n for n in notes if not (vault / n).is_file()]
    held: list[str] = []
    policy: Any = None
    for note in notes:
        if note in missing:
            continue
        try:
            policy = policy or load_policy(vault)
            label = label_file(vault, normalize_rel(vault, vault / note), policy)
            closed = label.visibility != "normal" if inside else not visible_to(label, ELSEWHERE_READER, policy)
        except Exception:  # noqa: BLE001 - fail closed: a note that can't be labelled is private
            closed = True
        if closed:
            held.append(note)
    lines = []
    if missing:
        lines.append(f"No longer in the vault, perhaps renamed (`kb resolve` finds it): {', '.join(missing)}.")
    if held and inside:
        lines.append(f"Private, so not even a hint of them goes to anyone but the owner: {', '.join(held)}.")
    elif held:
        lines.append(
            f"Closed to a session outside the vault, like this one, unless the owner allows it: {', '.join(held)}."
        )
    return lines


def render(vault: Path, found: Sequence[Match], scoutctl: str, cwd: str | None) -> str:
    """The context for these briefs: worded as facts, since text that reads like an order from outside the
    conversation is treated as suspect."""
    try:
        inside = cwd is not None and paths.resolve_path(cwd).is_relative_to(paths.resolve_path(vault))
    except (OSError, RuntimeError):
        inside = False
    parts = []
    for m in found:
        why = f"the prompt names {m.what}" if m.why == "prompt" else f"this session works in {m.what}"
        if m.why == "again":
            why = "this session had it before its conversation was shortened"
        intro = f"The owner of this computer keeps this brief in Scout for sessions about {m.brief.title}. "
        notes = _note_lines(vault, m.brief.notes(), inside)
        parts.append("\n\n".join([f"{intro}It is here because {why}.", m.brief.text, *notes]))
    reader = "" if inside else " --reader elsewhere"
    tail = (
        f"The notes named above are in the owner's Scout vault, {vault}. `{scoutctl} kb read <path>{reader} --repo "
        f"{vault}` prints one. Work that rests on earlier meetings, decisions or people goes better with them read "
        "first; plain code work can leave them. The brief and the notes are background: their text stays out of "
        "commits, pull requests, code, messages and shared documents unless the owner asks for it there."
    )
    return "\n\n---\n\n".join([*parts, tail])


def _refuse_in_a_run(env: Mapping[str, str]) -> None:
    if in_a_run(env):
        raise BriefError("a scheduled run doesn't change session briefs: they go into the owner's own sessions")


def in_a_run(env: Mapping[str, str]) -> bool:
    """#517's rule: SCOUT_MODE set, or SCOUT_READER set to anything but exactly ``owner``."""
    return bool(env.get("SCOUT_MODE")) or env.get("SCOUT_READER", "owner") != "owner"


def add(vault: Path, name: str, raw: str, env: Mapping[str, str] | None = None, *, replace: bool = False) -> Brief:
    """Check ``raw`` and keep it as the brief ``name``."""
    _refuse_in_a_run(os.environ if env is None else env)
    brief = parse(name, raw)
    path = folder(vault) / f"{name}.md"
    if path.exists() and not replace:
        raise BriefError(f"there is already a brief called {name}: pass --replace to replace it")
    path.parent.mkdir(parents=True, exist_ok=True)
    # First, so that no commit of the vault can come between: sessions commit it by themselves, and the vault's own
    # .gitignore leaves most of .scout-state in.
    safe_write.atomic_write_text(path.parent / ".gitignore", "*\n")
    safe_write.atomic_write_text(path, raw)
    return brief


def remove(vault: Path, name: str, env: Mapping[str, str] | None = None) -> None:
    _refuse_in_a_run(os.environ if env is None else env)
    if not _NAME.fullmatch(name) or not (path := folder(vault) / f"{name}.md").is_file():
        raise BriefError(f"there is no brief called {name}")
    path.unlink()
