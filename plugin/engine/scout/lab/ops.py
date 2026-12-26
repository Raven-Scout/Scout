"""Locked read/transform/atomic-write for lab files, plus the owner verbs and comments.

Every lab write goes through :func:`lab_lock` (one exclusive ``flock`` on
``<vault>/.scout-state/lab.lock``), so two writers on one thread (the app's comment and a run's
question answer) both land. Transforms are the pure ``str -> str`` functions of
:mod:`scout.lab.writer`; nothing is written when a transform raises. This module never commits.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as _dt
import fcntl
import os
import re
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING

from scout import config, plural, typed_config
from scout.errors import LabError
from scout.kb.privacy import read_head
from scout.kb.wikilinks import frontmatter_head_info, norm_target, path_keys_for_md, split_target
from scout.lab import paths, writer
from scout.lab.model import CLOSE_PREFIX, Thread, TimelineEntry
from scout.lab.parser import fenced, parse_front_page, split_lines
from scout.lab.refs import Notes
from scout.safe_write import atomic_write_text, open_lock

if TYPE_CHECKING:
    from scout.lab.migration import MigrationState

LOCK_TIMEOUT_S = 30.0
_POLL_S = 0.02

OWNER_TRANSITIONS: dict[str, tuple[frozenset[str], str]] = {
    "approve": (frozenset({"proposed"}), "active"),
    "reject": (frozenset({"proposed"}), "rejected"),
    "pause": (frozenset({"active"}), "paused"),
    "resume": (frozenset({"paused"}), "active"),
    "close": (frozenset({"active", "paused"}), "closed"),
    "reopen": (frozenset({"closed", "rejected"}), "active"),
}


def _article(word: str) -> str:
    """``a`` or ``an`` for ``word`` (status names: an active, a paused)."""
    return "an" if word[:1].lower() in "aeiou" else "a"


# --- lock, read, write -----------------------------------------------------------------


@contextlib.contextmanager
def lab_lock(vault: Path) -> Iterator[None]:
    """Hold the vault's lab lock; wait up to ``LOCK_TIMEOUT_S`` seconds, then raise ``LabError``."""
    state = vault / ".scout-state"
    state.mkdir(parents=True, exist_ok=True)
    handle = open_lock(state / "lab.lock")
    try:
        deadline = time.monotonic() + LOCK_TIMEOUT_S
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise LabError(
                        f"another lab write holds {state / 'lab.lock'}; gave up after {LOCK_TIMEOUT_S:.0f}s"
                    ) from None
                time.sleep(_POLL_S)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def _read_text(path: Path) -> str:
    """The file's text with its line endings untouched (``read_text`` would turn CRLF into LF)."""
    return path.read_bytes().decode("utf-8")


def _read(path: Path) -> str:
    try:
        return _read_text(path)
    except FileNotFoundError:
        raise LabError(f"{path} does not exist") from None


def mutate(vault: Path, path: Path, fn: Callable[[str], str], *, slug: str | None = None) -> None:
    """Under the lab lock: read ``path``, apply ``fn``, write atomically. Nothing is written if ``fn`` raises.

    With ``slug`` the result must still have undamaged ``##`` headings: a write that would lock the page
    (an unbalanced code fence, say) is refused. So is one that would turn readable frontmatter unreadable.
    """
    with lab_lock(vault):
        old = _read(path)
        new = fn(old)
        if slug is not None:
            guard_headings(slug, new)
            guard_frontmatter(slug, old, new)
        atomic_write_text(path, new)


def stamp(vault: Path, now: _dt.datetime | None = None) -> str:
    """``YYYY-MM-DD HH:MM`` in the vault's zone (``now`` is injected by tests)."""
    moment = now if now is not None else config.now(vault)
    return moment.strftime("%Y-%m-%d %H:%M")


_Content = str | Callable[[], str]


def _write_files(steps: list[tuple[Path, _Content]]) -> None:
    """Write ``steps`` in order; if one fails, restore the files already written and re-raise.

    A step's content may be a callable, evaluated when its turn comes (the index is rendered from
    the files written before it). Call under the lab lock.
    """
    done: list[tuple[Path, str | None]] = []
    try:
        for path, content in steps:
            text = content if isinstance(content, str) else content()
            prior = _read_text(path) if path.is_file() else None
            atomic_write_text(path, text)
            done.append((path, prior))
    except BaseException:
        for path, prior in reversed(done):
            if prior is None:
                path.unlink(missing_ok=True)
            else:
                atomic_write_text(path, prior)
        raise


def _timeline_with(slug: str, thread: Thread, entry: TimelineEntry, timeline: Path) -> str:
    """The timeline text with ``entry`` prepended; a missing timeline starts fresh."""
    if timeline.is_file():
        old = _read_text(timeline)
    else:
        old = writer.new_timeline(slug, thread.title or slug, thread.visibility)
    try:
        return writer.with_visibility(writer.prepend_timeline(old, entry), thread.visibility)
    except LabError as exc:
        raise LabError(f"{slug}: cannot update {timeline.name}: {exc}") from exc


# --- damaged-page guard ----------------------------------------------------------------


def guard_headings(slug: str, text: str) -> Thread:
    """Parse a front page and refuse when its ``##`` headings are damaged.

    The writers silently use the first of a duplicated heading, so a page with a missing, renamed,
    duplicated or out-of-order heading must not be written at all. Other problem kinds do not block.
    """
    thread = parse_front_page(slug, text)
    for problem in thread.problems:
        if "heading" in problem.message:
            where = f" (line {problem.line})" if problem.line else ""
            raise LabError(f"{slug}: front page is damaged: {problem.message}{where}; fix the page by hand")
    return thread


def _frontmatter_readable(slug: str, text: str) -> bool:
    return not any(p.line == 1 and "frontmatter" in p.message for p in parse_front_page(slug, text).problems)


def guard_frontmatter(slug: str, old: str, new: str) -> None:
    """Refuse a write whose result's frontmatter no longer parses when the page's did: an unreadable block reads
    as no frontmatter at all (no status, so every later research write is refused)."""
    if _frontmatter_readable(slug, old) and not _frontmatter_readable(slug, new):
        raise LabError(f"{slug}: this change would leave the page's frontmatter unreadable; nothing was written")


def front_mutate(vault: Path, slug: str, fn: Callable[[str], str]) -> None:
    """:func:`mutate` for a thread's front page, refusing a page with damaged headings."""
    paths.check_slug(slug)

    def guarded(text: str) -> str:
        guard_headings(slug, text)
        return fn(text)

    mutate(vault, paths.front_page(vault, slug), guarded, slug=slug)


# --- owner verbs -----------------------------------------------------------------------


def refuse_in_a_run(what: str, env: Mapping[str, str] | None = None, vault: Path | None = None) -> None:
    """Raise :class:`LabError` unless this process is shown to be the owner's (review of #831): a run never acts as
    the owner. ``env`` defaults to this process's environment, ``vault`` to :func:`scout.paths.data_dir`.

    The test is :func:`scout.sandbox.broker.scheduled_caller` (#837's, for the owner's engine commands), so not the
    environment alone. Refused when:

    - the environment says a scheduled run or another reader (``SCOUT_MODE`` set, or ``SCOUT_READER`` anything but
      exactly ``owner``);
    - this process runs in a sandbox (a scheduled run's write sandbox; ``sandbox_check``), whatever its environment;
    - the process table can't be read (a sandboxed run can't start ``ps``), so a run can't be ruled out;
    - a scheduled run's wrapper (``claude-with-retry``) or ``sandbox-exec`` is among its ancestors, for any vault, so
      a run that scrubbed its environment (``os.environ.pop('SCOUT_MODE')`` in python, or a child started with
      ``env={}``) is still refused;
    - a scheduled run of ``vault`` is its ancestor or holds the vault's lock (:func:`scout.kb.live_run.commit_source`).

    What gets past it: a process a run started that detached from the run's wrapper (``setsid``, ``nohup … &``, a
    launchd job) and runs outside the run's sandbox. A run's sandbox doesn't let it start one that escapes the
    sandbox, and with the kernel sandbox on, the owner's record (:mod:`scout.lab.vouch`) can't be written from a run
    anyway; with the sandbox off (``SCOUT_RUN_SANDBOX=off``), this check and the hook's are all there is.

    Around it: the run's PreToolUse hook denies any change to ``SCOUT_MODE``/``SCOUT_READER`` in a Bash command, and
    denies the owner's ``scoutctl lab`` verbs by name (:data:`scout.kb.live_run.LAB_OWNER_FORM`). A line a run writes
    into a thread file with its file tools gets past all of these; it has no row in the owner's record, so it reads
    as unverified and isn't owner steering (:mod:`scout.lab.vouch`)."""
    from scout.sandbox import broker

    if vault is None:
        from scout import paths as _paths

        vault = _paths.data_dir()
    why = broker.scheduled_caller(os.environ if env is None else env, vault)
    if why:
        raise LabError(
            f"refused: {what} is the owner's, and {why}; a scheduled run never acts as the owner "
            "(a run's comments are Scout's own: `--author scout`)"
        )


def owner_verb(
    vault: Path,
    slug: str,
    verb: str,
    author: str,
    reason: str | None = None,
    now: _dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> Thread:
    """Apply an owner status transition: front page and timeline change under one lock. Refused unless the caller is
    the owner (:func:`refuse_in_a_run`, with ``env``, default this process's)."""
    paths.check_slug(slug)
    refuse_in_a_run(f"`lab {verb}`", env, vault)
    if verb not in OWNER_TRANSITIONS:
        raise LabError(f"unknown owner verb '{verb}'")
    allowed, target = OWNER_TRANSITIONS[verb]
    when = stamp(vault, now)
    front = paths.front_page(vault, slug)
    timeline = paths.timeline_path(vault, slug)
    bullet = f"**{verb.capitalize()}:** by {author}"
    if reason:
        bullet += f" — {reason}"

    with lab_lock(vault):
        text = _read(front)
        thread = guard_headings(slug, text)
        if thread.status not in allowed:
            raise LabError(f"cannot {verb} {_article(thread.status)} {thread.status} thread")
        fields: dict[str, str | int] = {"status": target}
        if verb == "approve":
            fields["approved"] = when[:10]
        new_front = writer.set_frontmatter(text, **fields)
        new_timeline = _timeline_with(slug, thread, TimelineEntry(when, "owner", [bullet]), timeline)
        # Timeline first: a failure after it leaves an audit entry with no status change, never the reverse.
        _write_files([(timeline, new_timeline), (front, new_front), (paths.index_path(vault), _index_step(vault))])
        return parse_front_page(slug, new_front)


# --- comments --------------------------------------------------------------------------


def _check_commentable(thread: Thread) -> None:
    if thread.status == "rejected":
        raise LabError(f"{thread.slug} is rejected; reopen it before commenting")


def comment(
    vault: Path,
    slug: str,
    target: str,
    author: str,
    body: str,
    now: _dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> None:
    """Add a comment to ``thread``, a ``Q<n>`` or an ``E<n>``; allowed in every status but rejected.

    Any author but ``scout`` is the owner's: refused in a scheduled run (:func:`refuse_in_a_run`), and vouched for in
    the owner's record (:func:`scout.lab.vouch.record`) under the lab lock, after the page is checked and before it is
    written, so it reads as verified; when the record can't be written, neither is the comment."""
    paths.check_slug(slug)
    when = stamp(vault, now)
    if author != "scout":
        refuse_in_a_run(f"a comment by {author!r}", env, vault)

    def fn(text: str) -> str:
        _check_commentable(guard_headings(slug, text))
        out = writer.add_comment(text, target, author, body, when)
        if author != "scout":
            from scout.lab import vouch

            vouch.record(vault, slug, target, author, when, body, env)
        return out

    mutate(vault, paths.front_page(vault, slug), fn, slug=slug)


def reply(
    vault: Path,
    slug: str,
    target: str,
    index: int,
    body: str,
    now: _dt.datetime | None = None,
) -> None:
    """Scout's reply to the ``index``-th (1-based) top-level comment of ``target``."""
    paths.check_slug(slug)
    when = stamp(vault, now)

    def fn(text: str) -> str:
        _check_commentable(guard_headings(slug, text))
        return writer.add_reply(text, target, index, body, when)

    mutate(vault, paths.front_page(vault, slug), fn, slug=slug)


def propose_close(vault: Path, slug: str, reason: str, now: _dt.datetime | None = None) -> None:
    """Scout asks the owner to close ``slug``: a thread-level comment ``Proposing to close: <reason>``.

    Allowed while the thread is active or paused. Only the comment is written; the run's own ``research run``
    timeline entry records the rest.
    """
    paths.check_slug(slug)
    when = stamp(vault, now)

    def fn(text: str) -> str:
        thread = guard_headings(slug, text)
        if thread.status not in ("active", "paused"):
            raise LabError(f"{slug} is {thread.status}; only an active or paused thread can be proposed for closing")
        return writer.add_comment(text, "thread", "scout", f"{CLOSE_PREFIX}: {reason.strip()}", when)

    mutate(vault, paths.front_page(vault, slug), fn, slug=slug)


def require_active(thread: Thread) -> None:
    if thread.status != "active":
        raise LabError(f"{thread.slug} is {thread.status}; research writes need an active thread")


# --- sources ---------------------------------------------------------------------------


class _NoteNames:
    """The vault's notes by name, and which names may mean a private one. Build one per write."""

    def __init__(self, vault: Path) -> None:
        self._vault = vault
        self.notes = Notes(vault, lambda _rel: True)

    def _private(self, rels: list[str]) -> list[str]:
        from scout.lab import migration

        return [rel for rel, visibility in migration._classified(self._vault, rels).items() if visibility != "normal"]

    @cached_property
    def _private_keys(self) -> set[str]:
        """Every spelling the KB resolver gives a private note: its path, and its frontmatter name and aliases."""
        keys: set[str] = set()
        for rel in self._private(self.notes.paths):
            keys |= path_keys_for_md(rel, frontmatter_head_info(read_head(self._vault / rel)[0] or "")[1])
        return keys

    def may_be_private(self, target: str) -> bool:
        """Whether any file ``target`` names is private. When no file answers to it, whether a private note does in
        the KB's own links, by a path spelling or a frontmatter name; only then is every note read."""
        found = self.notes.candidates(target)
        if found:
            return bool(self._private(found))
        spellings = {target.strip(), split_target(target)}
        spellings |= {norm_target(s) for s in spellings}
        return not self._private_keys.isdisjoint(spellings - {""})


def _refuse_private(names: _NoteNames, thread: Thread, name: str) -> None:
    """Refuse ``name`` on a normal thread when it may mean a private note. Only ``name``, as the caller typed it, is
    repeated: never a private note's path or title."""
    if thread.visibility != "private" and names.may_be_private(name):
        raise LabError(f"'{name}' is private; '{thread.slug}' is a normal thread")


def _sources(names: _NoteNames, thread: Thread, sources: Sequence[str], *, dot: bool = False) -> list[str]:
    """The link names of the notes ``sources`` mean, each once, in the order given: the bare stem when no other note
    shares it, else the shortest path that names that note alone. Every name is checked here, before any write: it
    must name exactly one note, a normal thread takes no private one, and the link must be writable (with ``dot``,
    as in an answer, it can't hold ``" · "`` either)."""
    links: dict[str, str] = {}
    for name in sources:
        found = names.notes.candidates(name)
        if not found:
            raise LabError(f"no note named '{name}'")
        _refuse_private(names, thread, name)  # first: the next refusal lists paths
        if len(found) > 1:
            raise LabError(f"'{name}' could be {' or '.join(found)}; give the path")
        parts = found[0].removesuffix(".md").split("/")
        spellings = ("/".join(parts[-n:]) for n in range(1, len(parts) + 1))
        link = next((s for s in spellings if names.notes.resolve(s) == found[0]), "/".join(parts))
        if any(c in link for c in "[]|#\n\r") or (dot and " · " in link):
            raise LabError(f"'{name}' can't be written as a [[link]]; rename the note")
        links[found[0]] = link
    return list(links.values())


def _unlisted(names: _NoteNames, thread: Thread, links: list[str]) -> list[str]:
    """Those of ``links`` whose note the thread's Evidence does not list, however it spells it."""
    listed = {names.notes.resolve(e.target) for e in thread.evidence}
    return [link for link in links if names.notes.resolve(link) not in listed]


def _wikilinks(links: list[str]) -> str:
    return ", ".join(f"[[{link}]]" for link in links)


# --- run verbs -------------------------------------------------------------------------


def _run_mutate(vault: Path, slug: str, fn: Callable[[str, Thread], str]) -> None:
    """:func:`front_mutate` for run verbs: heading guard first, then the thread must be active."""

    def guarded(text: str) -> str:
        thread = parse_front_page(slug, text)
        require_active(thread)
        return fn(text, thread)

    front_mutate(vault, slug, guarded)


def question_add(vault: Path, slug: str, qtext: str, by: str | None = None, now: _dt.datetime | None = None) -> str:
    """Raise a new open question; returns its ID (taken from ``next_q``, never reused)."""
    day = stamp(vault, now)[:10]
    qids: list[str] = []

    def fn(text: str, thread: Thread) -> str:
        raw = thread.frontmatter.get("next_q")
        if isinstance(raw, int) and not isinstance(raw, bool):
            taken = {q.qid for q in [*thread.open, *thread.answered]}
            if f"Q{raw}" in taken:
                raise LabError(
                    f"{slug}: next_q is {raw} but Q{raw} already exists; fix next_q on the front page by hand"
                )
        new, qid = writer.add_question(text, qtext, day, by)
        qids.append(qid)
        return new

    _run_mutate(vault, slug, fn)
    return qids[0]


def question_answer(
    vault: Path,
    slug: str,
    qid: str,
    note: str,
    now: _dt.datetime | None = None,
    *,
    sources: Sequence[str] = (),
) -> list[str]:
    """Answer an open question; ``sources`` are linked after the note. Returns those not in the thread's Evidence."""
    day = stamp(vault, now)[:10]
    unlisted: list[str] = []

    def fn(text: str, thread: Thread) -> str:
        answer = note
        if sources:
            names = _NoteNames(vault)
            links = _sources(names, thread, sources, dot=True)
            answer = note.strip()
            if not answer:
                raise LabError("answer note is empty")
            if not answer.endswith((".", "!", "?")):
                answer += "."
            answer += f" Sources: {_wikilinks(links)}."
            unlisted.extend(_unlisted(names, thread, links))
        return writer.answer_question(text, qid, answer, day)

    _run_mutate(vault, slug, fn)
    return unlisted


def question_drop(
    vault: Path,
    slug: str,
    qid: str,
    reason: str,
    owner_comment: int | None = None,
    now: _dt.datetime | None = None,
) -> None:
    """Drop an open question. One the owner commented on needs ``owner_comment`` naming one of those comments; a
    comment the owner's record doesn't vouch for is plain text here (:mod:`scout.lab.vouch`): it neither needs naming
    nor counts when named."""
    from scout.lab import vouch

    day = stamp(vault, now)[:10]
    vouches = vouch.load()
    _run_mutate(
        vault,
        slug,
        lambda text, _t: writer.drop_question(text, qid, reason, day, owner_comment, slug=slug, vouches=vouches),
    )


def understanding_set(vault: Path, slug: str, prose: str) -> None:
    _run_mutate(vault, slug, lambda text, _t: writer.set_understanding(text, prose))


def standing_set(vault: Path, slug: str, prose: str, now: _dt.datetime | None = None) -> None:
    """Write ``## Where it stands`` and stamp it: ``standing_as_of`` is now, ``standing_covers`` the items dated
    today (read as a full reader), so a result landing later the same day still reads as newer. Each is recorded
    as :func:`scout.lab.feed.cover_digest` (keyed by its title), never its key: the page may be ``normal`` and
    the item a private study."""
    from scout.lab import feed, studies
    from scout.lab.summary import _timeline_entries

    when = stamp(vault, now)

    def fn(text: str, thread: Thread) -> str:
        items = feed.build(vault, thread, _timeline_entries(vault, slug), studies.scan(vault), lambda _rel: True).items
        covers = [feed.cover_digest(slug, i) for i in items if i.date and i.date[:10] == when[:10]]
        out = writer.set_standing(text, prose)
        out = writer.set_frontmatter(out, standing_as_of=when.replace(" ", "T"))
        return writer.set_frontmatter_list(out, "standing_covers", covers)

    _run_mutate(vault, slug, fn)


def evidence_add(vault: Path, slug: str, target: str, why: str) -> None:
    """List ``target`` as evidence. It need not exist yet; a normal thread takes no private note."""

    def fn(text: str, thread: Thread) -> str:
        _refuse_private(_NoteNames(vault), thread, target)
        return writer.add_evidence(text, target, why)

    _run_mutate(vault, slug, fn)


def timeline_add(
    vault: Path,
    slug: str,
    tag: str,
    did: str,
    found: str,
    questions: str,
    steers: str | None = None,
    evidence: str | None = None,
    now: _dt.datetime | None = None,
    *,
    sources: Sequence[str] = (),
) -> list[str]:
    """Prepend a timeline entry; a ``research run`` also sets ``last_run`` on the front page. ``sources`` become the
    entry's Evidence line, in place of ``evidence``. Returns those not in the thread's Evidence."""
    paths.check_slug(slug)
    if sources and evidence is not None:
        raise LabError("use --source or --evidence, not both")
    when = stamp(vault, now)
    bullets = [f"**Did:** {did}", f"**Found:** {found}", f"**Questions:** {questions}"]
    if steers is not None:
        bullets.append(f"**Steers handled:** {steers}")
    if evidence is not None:
        bullets.append(f"Evidence: {evidence}")
    front = paths.front_page(vault, slug)
    timeline = paths.timeline_path(vault, slug)

    with lab_lock(vault):
        text = _read(front)
        thread = guard_headings(slug, text)
        require_active(thread)
        unlisted: list[str] = []
        if sources:
            names = _NoteNames(vault)
            links = _sources(names, thread, sources)
            bullets.append(f"Evidence: {_wikilinks(links)}")
            unlisted = _unlisted(names, thread, links)
        new_timeline = _timeline_with(slug, thread, TimelineEntry(when, tag, bullets), timeline)
        steps: list[tuple[Path, _Content]] = [(timeline, new_timeline)]
        if tag == "research run":
            new_front = writer.set_frontmatter(text, last_run=when.replace(" ", "T"))
            guard_frontmatter(slug, text, new_front)
            steps.append((front, new_front))
        _write_files(steps)
    return unlisted


# --- proposals -------------------------------------------------------------------------


def max_open_proposals(vault: Path) -> int:
    """Proposed threads that may await the owner before `lab propose` refuses more (``lab.max_open_proposals``).
    A value that isn't a whole number of at least 0 is the default, with a line on stderr."""
    cfg = typed_config.load(vault)
    for p in cfg.problems_in("lab.max_open_proposals"):
        print(f"scout-config.yaml: {p.key}: {p.message}", file=sys.stderr)
    return cfg.get_int("lab.max_open_proposals")


def _threads(vault: Path) -> list[Thread]:
    """Every readable thread under ``knowledge-base/lab/``, by slug. Folders without a front page are skipped."""
    root = paths.lab_dir(vault)
    out: list[Thread] = []
    if not root.is_dir():
        return out
    for folder in sorted(p for p in root.iterdir() if p.is_dir()):
        front = folder / f"{folder.name}.md"
        try:
            out.append(parse_front_page(folder.name, _read_text(front)))
        except (OSError, UnicodeDecodeError):
            continue
    return out


def propose(
    vault: Path,
    slug: str,
    title: str,
    question: str,
    open_questions: list[str],
    evidence: list[tuple[str, str]],
    visibility: str = "normal",
    now: _dt.datetime | None = None,
    *,
    migration: bool = False,
) -> Thread:
    """Create a ``proposed`` thread: front page, timeline and index entry, or nothing at all.

    With ``migration`` it is one of the migration's grouping batch: allowed only while the migration is
    ``grouping-pending``, outside the ``max_open_proposals`` cap, at most ``MAX_MIGRATION_PROPOSALS`` in all
    (counted in the marker), and ``private`` whenever an Evidence target names a private source.
    """
    paths.check_slug(slug)
    when = stamp(vault, now)
    page = writer.new_front_page(slug, title, question, open_questions, evidence, when[:10], visibility)
    parsed = parse_front_page(slug, page)
    entry = TimelineEntry(when, "proposal", [f"**Proposed:** {question}"])
    timeline_text = writer.prepend_timeline(writer.new_timeline(slug, title, parsed.visibility), entry)
    limit = max_open_proposals(vault)
    folder = paths.thread_dir(vault, slug)
    if migration:
        from scout.lab import migration as lab_migration

        _migration_batch_open(lab_migration.read_state(vault))  # fail fast; checked again under the lock
        if parsed.visibility == "normal":
            private = lab_migration.private_source_stems(vault)
            if any(lab_migration.link_stem(target) in private for target, _why in evidence):
                raise LabError("a proposal built from private material must be --visibility private")

    with lab_lock(vault):
        names = _NoteNames(vault)
        for target, _why in evidence:
            _refuse_private(names, parsed, target)
        if folder.exists():
            if not _stranded_folder(vault, slug):
                raise LabError(f"thread '{slug}' already exists")
            _clear_stranded(vault, slug)
        state = None
        if migration:
            from scout.lab import migration as lab_migration

            state = _migration_batch_open(lab_migration.read_state(vault))
            cap = lab_migration.MAX_MIGRATION_PROPOSALS
            if slug not in state.proposals and len(state.proposals) >= cap:
                raise LabError(f"the migration batch is full ({cap} proposals)")
        else:
            open_proposals = sum(1 for t in _threads(vault) if t.status == "proposed")
            if open_proposals >= limit:
                raise LabError(
                    f"{open_proposals} open proposals already (limit {limit}); the owner must decide some first"
                )
        try:
            if state is not None and slug not in state.proposals:
                # Counted before the thread is written: a run cut short in between can only under-fill the batch.
                counted = dataclasses.replace(state, proposals=[*state.proposals, slug])
                lab_migration._write_state_unlocked(vault, counted)
            folder.mkdir(parents=True)
            _write_files(
                [
                    (paths.timeline_path(vault, slug), timeline_text),
                    (paths.front_page(vault, slug), page),
                    (paths.index_path(vault), _index_step(vault)),
                ]
            )
        except BaseException:
            with contextlib.suppress(OSError):
                folder.rmdir()
            if state is not None:
                with contextlib.suppress(OSError):
                    lab_migration._write_state_unlocked(vault, state)
            raise
    return parsed


def _stranded_leftovers(vault: Path, slug: str) -> list[Path] | None:
    """The files a proposal killed mid-write left in the thread's folder, or None when it is not that.

    ``propose`` writes the timeline, then the front page: a folder with no front page whose only files are the
    timeline (not tracked by git: a tracked one is a thread's history) and the writer's own
    ``.<name>.<hex>.tmp`` temp files (empty counts) is such a leftover. Anything else,
    a front page above all, is a thread, or someone's files, and stays.
    """
    folder = paths.thread_dir(vault, slug)
    if folder.is_symlink() or not folder.is_dir():
        return None
    leftovers: list[Path] = []
    for entry in folder.iterdir():
        is_temp = entry.name.startswith(".") and entry.name.endswith(".tmp")
        if entry.is_symlink() or not entry.is_file() or entry == paths.front_page(vault, slug):
            return None
        if not (is_temp or entry == paths.timeline_path(vault, slug)):
            return None
        if not is_temp and _git_tracked(vault, entry):
            return None  # committed history of a thread whose front page went missing: not ours to delete
        leftovers.append(entry)
    return leftovers


def _git_tracked(vault: Path, path: Path) -> bool:
    """``path`` is tracked by the vault's own git repository (False when the vault has none).

    Fails closed: only git's own "not tracked" answer (exit 1) reads as untracked; any other failure (a lock, a
    broken repository) counts as tracked, so the timeline is kept rather than deleted.
    """
    if not (vault / ".git").exists():
        return False
    from scout.kb.git_io import git_bytes

    proc = git_bytes(vault, "ls-files", "--error-unmatch", "--", path.relative_to(vault).as_posix())
    return proc.returncode != 1


def _stranded_folder(vault: Path, slug: str) -> bool:
    return _stranded_leftovers(vault, slug) is not None


def _clear_stranded(vault: Path, slug: str) -> None:
    """Remove a stranded proposal's leftovers and its folder (under the lab lock, after :func:`_stranded_folder`)."""
    for entry in _stranded_leftovers(vault, slug) or []:
        entry.unlink(missing_ok=True)
    paths.thread_dir(vault, slug).rmdir()


def _migration_batch_open(state: MigrationState | None) -> MigrationState:
    """``state`` (a migration marker) when the grouping batch takes proposals; ``LabError`` otherwise."""
    if state is None:
        raise LabError("the lab migration has not started")
    if state.state != "grouping-pending":
        raise LabError("the lab migration is finished")
    return state


# --- lab.md ----------------------------------------------------------------------------

_INDEX_SECTIONS = (
    ("Needs you", ("proposed",)),
    ("Active", ("active",)),
    ("Paused", ("paused",)),
    ("Closed", ("closed", "rejected")),
)
_BEFORE_HEADING = "## Before the lab"
_H2 = re.compile(r"^## ")


def _before_the_lab(existing: str) -> list[str]:
    """The ``## Before the lab`` section of an existing index, verbatim, trailing blank lines dropped."""
    lines = split_lines(existing)
    in_fence = fenced(lines)
    for i, ln in enumerate(lines):
        if not in_fence[i] and ln.rstrip() == _BEFORE_HEADING:
            end = next((j for j in range(i + 1, len(lines)) if not in_fence[j] and _H2.match(lines[j])), len(lines))
            block = lines[i:end]
            while block and not block[-1].strip():
                block.pop()
            return block
    return []


def _render_index(vault: Path, before: list[str] | None = None) -> str:
    """The index from the thread folders; ``before`` replaces the kept ``## Before the lab`` section when given."""
    threads = _threads(vault)
    out = ["# Lab", ""]
    hidden = sum(1 for t in threads if t.visibility == "private")
    for heading, statuses in _INDEX_SECTIONS:
        out.append(f"## {heading}")
        for t in threads:
            if t.status in statuses and t.visibility != "private":
                text = " ".join(t.question.split()) or t.title or t.slug
                out.append(f"- [[{t.slug}]] — {text}")
        out.append("")
    try:
        existing = _read_text(paths.index_path(vault))
    except (OSError, UnicodeDecodeError):
        existing = ""
    if hidden:
        out.extend([f"_{plural.count(hidden, 'private thread')} not listed._", ""])
    keep = _before_the_lab(existing) if before is None else before
    if keep:
        out.extend(keep)
        out.append("")
    return "\n".join(out)


def _index_step(vault: Path) -> Callable[[], str]:
    return lambda: _render_index(vault)


def write_index(vault: Path) -> None:
    """Rewrite ``lab.md`` from the thread folders, keeping any ``## Before the lab`` section verbatim."""
    with lab_lock(vault):
        _write_files([(paths.index_path(vault), _index_step(vault))])


def set_before_the_lab(vault: Path, body: str) -> None:
    """Write or replace the ``## Before the lab`` section of ``lab.md`` with ``body``, then rebuild the index.

    The only writer of that section; :func:`write_index` keeps it verbatim from then on. Creates
    ``knowledge-base/lab/`` and ``lab.md`` when they are missing. A body holding a ``## `` heading of its own is
    refused: the next index rebuild would cut the section there.
    """
    lines = split_lines(body)
    while lines and not lines[-1].strip():  # as _before_the_lab reads it back, so a rebuild changes nothing
        lines.pop()
    in_fence = fenced(lines)
    if any(not in_fence[i] and _H2.match(ln) for i, ln in enumerate(lines)):
        raise LabError("the Before the lab text cannot hold a '## ' heading of its own")
    section = [_BEFORE_HEADING, *lines]
    with lab_lock(vault):
        paths.lab_dir(vault).mkdir(parents=True, exist_ok=True)
        _write_files([(paths.index_path(vault), lambda: _render_index(vault, before=section))])
