"""Every place a person's name is kept: the vault's files, its history, and the copies made from it.

Only looks; :mod:`scout.kb.forget` reports what this finds and, when the owner says so, takes it out of the files.

**Who is meant** (:class:`Person`). A name of two words or more, an email address, a Slack id and the path of their
note are theirs (**sure**). One word alone ("Sam", "Rivera") may be someone else, so it is only **possible**, until the
owner adds it with ``--also``. So is a full name another note answers to as well.

**How a name matches.** As in :mod:`scout.kb.outbound`, whose folding this uses: any letter case, accents or not, whole
words, the words apart by spaces, a line break, ``-`` or ``_``. On top of that ``Rivera, Sam``, ``sam.rivera``,
``Sam%20Rivera``, bold on one of the words, and a letter written ``\\u00e9``, as JSON logs do. An email address whose
name part holds the name is found whole.

Words apart by spaces need the capitals the name has: "the mark will hold" may be Mark Will, so it is only possible.

**What it can't see**: nicknames nobody told it, initials, a role ("the new hire"), a picture, a PDF, a compressed file.
Files it can't read as text are counted, never passed over in silence.

**The history** is every object git holds for the vault, not only what a branch reaches: a stash, an old mirror commit
and an abandoned save count too. A copy (the Agnes repository, an agent's mirror, a git remote) is judged by the last
commit this computer sent there, from the objects kept here; nothing is asked over the network.
"""

from __future__ import annotations

import bisect
import os
import re
import stat
import subprocess
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from scout.changes.scan import BRAIN_FILES
from scout.kb.outbound import _folds, _norm, _unaccent

MAX_TEXT_BYTES = 32 << 20  # a larger file is only searched for the name as bytes
MAX_OLD_BYTES = 8 << 20  # and an old version of one isn't searched at all, only counted
# File kinds whose words aren't in their bytes: not finding a name in one says nothing.
OPAQUE = frozenset(
    ".pdf .docx .xlsx .pptx .pages .numbers .key .zip .gz .tgz .png .jpg .jpeg .gif .webp .heic .tiff "
    ".mp3 .m4a .wav .mp4 .mov .webm".split()
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
_SLACK_ID = re.compile(r"\b[UW][A-Z0-9]{8,11}\b")
_AFTER_AT = re.compile(r"(?:\+[A-Za-z0-9._-]*)?@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
# Between two words of a name: spaces or one line break (never a list's next bullet), bold or italic marks beside
# them, or one of the joins a file name, a handle or a link uses.
_SEP = r"(?:[*_]{0,3}(?:[ \t]+|[ \t]*\r?\n[ \t]*(?:>[ \t]*)?)[*_]{0,3}|[_-]+|\.|\+|%20)"
# A word starts after anything but a letter or digit, or after an escape, whose last character is one.
_START = r"(?:(?<![^\W_])|(?<=\\[nrt])|(?<=\\u[0-9a-f]{4})|(?<=%[0-9a-f]{2}))"
_END = r"(?![^\W_])"
_NO_SPACES = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL", "THAI", "LAO", "KHMER", "MYANMAR")


@dataclass(frozen=True)
class Hit:
    """``text[start:end]`` names the person. ``join`` is what stands between its words ('' for one word)."""

    start: int
    end: int
    join: str = " "


def words_of(name: str) -> list[str]:
    return [w for w in re.split(r"[\s_.-]+", unicodedata.normalize("NFC", name)) if w]


def _unspaced(ch: str) -> bool:
    """Whether ``ch`` is of a script written without spaces, where a name has no word boundary to look for."""
    return unicodedata.name(ch, "").startswith(_NO_SPACES)


def _word(word: str) -> str:
    out = []
    for ch in word:
        if ch in "'’":
            out.append("['’]?")
            continue
        forms = [re.escape(_unaccent(_norm(ch)))]
        if not ch.isascii():
            for c in dict.fromkeys((ch, ch.lower(), ch.upper())):
                if len(c) == 1 and ord(c) <= 0xFFFF:
                    forms.append(rf"\\u{ord(c):04x}")
                forms.append("".join(f"%{b:02x}" for b in c.encode("utf-8")))
        out.append(forms[0] if len(forms) == 1 else f"(?:{'|'.join(forms)})")
    return "".join(out)


def _name_form(name: str) -> str:
    name = unicodedata.normalize("NFC", name)
    words = words_of(name)
    # An initial keeps its full stop before a space ("Sam R. Rivera"); any other full stop there ends a sentence.
    parts = [_word(w) + (r"\.?" if re.search(rf"\b{re.escape(w)}\.\s", name) else "") for w in words]
    form = _SEP.join(parts)
    if len(parts) > 1:
        form = rf"(?:{form}|{parts[-1]}[ \t]*,[ \t]*{_SEP.join(parts[:-1])})"
    start = "" if _unspaced(words[0][0]) else _START
    end = "" if _unspaced(words[-1][-1]) else _END
    return start + form + end


def _exact_form(text: str) -> str:
    """An address, an id or a path: as written, in any letter case."""
    form = re.escape(_unaccent(_norm(text))).replace("@", "(?:@|%40)")
    return rf"(?<![\w.+-]){form}(?![\w-])"


def _light(text: str) -> str:
    """``text`` in small letters without accents, made fast: only to pass over texts that can't hold the name."""
    if text.isascii():
        return text.lower()
    return re.sub("[\u0300-\u036f]", "", unicodedata.normalize("NFKD", text)).lower()


def _probes(name: str) -> list[str]:
    """Pieces one of which is in every :func:`_light` text that holds ``name``."""
    out = []
    for word in words_of(name):
        runs = sorted(re.findall(r"[a-z0-9]{2,}", _light(word)), key=len)
        out.append(runs[-1] if runs else _light(word))
    return out


@dataclass(frozen=True)
class Person:
    """Who is looked for. ``rel`` is their own note, when they have one."""

    name: str
    rel: str | None = None
    names: tuple[str, ...] = ()  # sure: names of two words or more, and any the owner added
    exact: tuple[str, ...] = ()  # sure: addresses, ids and the note's path
    possible: tuple[str, ...] = ()  # one word, or a name someone else has too

    @property
    def sure(self) -> re.Pattern[str]:
        forms = [_exact_form(e) for e in sorted(self.exact, key=len, reverse=True)]
        forms += [_name_form(n) for n in sorted(self.names, key=len, reverse=True)]
        return re.compile("|".join(forms) if forms else r"(?!)")

    @property
    def maybe(self) -> re.Pattern[str]:
        forms = [_name_form(n) for n in sorted(self.possible, key=len, reverse=True)]
        return re.compile("|".join(forms) if forms else r"(?!)")


class Finder:
    """A :class:`Person`'s patterns, compiled once."""

    def __init__(self, person: Person) -> None:
        self.person = person
        self._sure, self._maybe = person.sure, person.maybe
        words = {w for n in person.names for w in words_of(n)}
        # Written with a capital in every spelling the owner or the note gives, so "mark will" may be plain words.
        small = {w for n in person.names if " " in n for w in words_of(n) if w[0].islower()}
        self._capital = {w.casefold() for w in words if w[0].isupper()} - small
        self._probes = {p for n in (*person.names, *person.possible) for p in _probes(n)}
        self._probes |= {_light(e) for e in person.exact}

    def _may_hold(self, text: str) -> bool:
        low = _light(text)
        return any(p in low for p in self._probes) or "%40" in low

    @staticmethod
    def _spans(pattern: re.Pattern[str], text: str, folded: tuple[str, list[int] | None]) -> Iterator[Hit]:
        bare, origin = folded
        for m in pattern.finditer(bare):
            start, end = m.span()
            if origin is not None:
                start = origin[start]
                end = origin[end] if end < len(origin) else len(text)
            yield Hit(start, end, _join(text[start:end]))

    def find(self, text: str) -> tuple[list[Hit], list[Hit]]:
        """``(sure, possible)``: where ``text`` names the person, and where it may, each in order. A sure hit inside an
        email address is the whole address. A possible one has a capital, where the script has them, or an ``@``; or it
        is the whole name in small letters where the name has capitals ("mark will")."""
        if not self._may_hold(text):
            return [], []
        folded = _folds(text)[1]
        sure: list[Hit] = []
        plain: list[Hit] = []
        for hit in self._spans(self._sure, text, folded):
            if sure and hit.start < sure[-1].end:
                continue
            if self._plain_words(text[hit.start : hit.end], hit.join):
                plain.append(hit)
                continue
            if m := _AFTER_AT.match(text, hit.end):
                hit = Hit(hit.start, m.end(), hit.join)
            sure.append(hit)
        starts = [h.start for h in sure]
        maybe = plain
        for hit in self._spans(self._maybe, text, folded) if self.person.possible else ():
            if text[hit.start].islower() and text[max(0, hit.start - 1) : hit.start] != "@":
                continue
            before = bisect.bisect_right(starts, hit.start) - 1
            if before >= 0 and sure[before].end > hit.start:
                continue
            maybe.append(hit)
        return sure, sorted(maybe, key=lambda h: h.start)

    def _plain_words(self, matched: str, join: str) -> bool:
        """Whether words apart by spaces lack a capital the name has: "the mark will hold" isn't Mark Will."""
        return join == " " and any(
            w[0].islower() and w.casefold() in self._capital for w in re.findall(r"\w+", matched)
        )

    def sure(self, text: str) -> list[Hit]:
        return self.find(text)[0]

    def holds(self, data: bytes) -> bool:
        """Whether ``data``, text or not, names the person."""
        text = data.decode("utf-8", "replace")
        if not self._may_hold(text):
            return False
        found = self._spans(self._sure, text, _folds(text)[1])
        return any(not self._plain_words(text[h.start : h.end], h.join) for h in found)


def _join(matched: str) -> str:
    if re.search(r"\s", matched):
        return " "
    m = re.search(r"%20|[_.+-]", matched)
    return m.group(0) if m else ""


def _lines(text: str, hits: Sequence[Hit]) -> set[int]:
    """The 1-based lines ``hits``, in order, start on."""
    out, line, at = set(), 1, 0
    for hit in hits:
        line += text.count("\n", at, hit.start)
        at = hit.start
        out.add(line)
    return out


# ----- the vault's files -------------------------------------------------------------------------


@dataclass
class FileTrace:
    """One file that names the person, or may. Lines are 1-based."""

    path: str
    area: str
    lines: list[int] = field(default_factory=list)
    in_name: bool = False  # its path names them
    possible: list[int] = field(default_factory=list)
    in_bytes: bool = False  # not text: the name is somewhere in it

    @property
    def sure(self) -> bool:
        return bool(self.lines or self.in_name or self.in_bytes)


@dataclass
class Unsearched:
    """Files whose words can't be read here, by why."""

    opaque: list[str] = field(default_factory=list)  # pictures, PDFs, archives, sound
    unreadable: list[str] = field(default_factory=list)


AREAS = ("notes", "tasks", "instructions", "state", "logs", "caches")


def area_of(rel: str) -> str:
    top = rel.split("/", 1)[0]
    if top == "action-items":
        return "tasks"
    if top == ".scout-logs":
        return "logs"
    if top == ".scout-cache":
        return "caches"
    if rel in BRAIN_FILES or top in ("scripts", "phases", "phases.local", ".claude"):
        return "instructions"
    if top.startswith(".") or rel == "scout-config.yaml":
        return "state"
    return "notes"


def files_of(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    """Every file and link in the vault, plumbing and ignored files too; git's own folder and a Python environment are
    left out."""
    stack = [""]
    while stack:
        base = stack.pop()
        try:
            entries = sorted(os.scandir(root / base), key=lambda e: e.name)
        except OSError:
            continue
        for entry in entries:
            rel = base + entry.name
            try:
                if entry.is_dir(follow_symlinks=False):
                    if entry.name not in (".git", ".venv", "node_modules"):
                        stack.append(rel + "/")
                else:
                    yield rel, entry.stat(follow_symlinks=False)
            except OSError:
                continue


def trace_files(
    root: Path, finder: Finder, linked: dict[str, tuple[set[int], set[int]]]
) -> tuple[list[FileTrace], Unsearched]:
    """Each file of the vault that names the person or may. ``linked``: per note, the lines whose links mean them for
    sure, and those that may."""
    out: list[FileTrace] = []
    blind = Unsearched()
    for rel, st in files_of(root):
        found = FileTrace(rel, area_of(rel), in_name=bool(finder.sure(rel)) or rel == finder.person.rel)
        if stat.S_ISREG(st.st_mode):
            text = _look_in(root / rel, rel, st, finder, found, blind)
            sure, maybe = linked.get(rel, (set(), set()))
            if text is not None:
                hits, others = finder.find(text)
                sure = sure | _lines(text, hits)
                maybe = maybe | _lines(text, others)
            found.lines, found.possible = sorted(sure), sorted(maybe - sure)
        elif stat.S_ISLNK(st.st_mode):
            try:
                found.in_bytes = finder.holds(os.fsencode(os.readlink(root / rel)))
            except OSError:
                pass
        if found.sure or found.possible:
            out.append(found)
    return out, blind


def _look_in(
    path: Path, rel: str, st: os.stat_result, finder: Finder, found: FileTrace, blind: Unsearched
) -> str | None:
    """The file's text, or None when it has none; then ``found`` and ``blind`` say what its bytes did."""
    try:
        if st.st_size > MAX_TEXT_BYTES:
            found.in_bytes = _in_large(path, finder)
            return None
        data = path.read_bytes()
    except OSError:
        blind.unreadable.append(rel)
        return None
    opaque = os.path.splitext(rel)[1].lower() in OPAQUE
    if not opaque and b"\0" not in data[:8192]:
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            pass
    found.in_bytes = finder.holds(data)
    if opaque and not found.in_bytes:
        blind.opaque.append(rel)
    return None


def _in_large(path: Path, finder: Finder) -> bool:
    keep = 512  # a name over the edge of two pieces
    tail = b""
    with open(path, "rb") as f:
        while piece := f.read(4 << 20):
            if finder.holds(tail + piece):
                return True
            tail = piece[-keep:]
    return False


# ----- the history -------------------------------------------------------------------------------


@dataclass
class History:
    """What git keeps. ``old`` are versions of files that name the person and aren't a file's present one."""

    old: dict[str, str] = field(default_factory=dict)  # blob -> a path it was at ('' when none is known)
    now: set[str] = field(default_factory=set)  # blobs of HEAD that name them
    paths: list[str] = field(default_factory=list)  # old file names that name them, not among HEAD's
    messages: int = 0  # saves whose message, author or committer does
    too_large: int = 0
    readable: bool = True

    @property
    def files(self) -> int:
        return len({p for p in self.old.values() if p} | set(self.paths))

    @property
    def any(self) -> bool:
        return bool(self.old or self.now or self.paths or self.messages)


def _git(root: Path, *args: str, stdin: bytes | None = None) -> bytes | None:
    from scout.repo_sync import _git_env

    proc = subprocess.run(["git", *args], cwd=root, env=_git_env(), input=stdin, capture_output=True, check=False)
    return proc.stdout if proc.returncode == 0 else None


def objects_of(root: Path, *revs: str) -> dict[str, str] | None:
    """Every object ``revs`` reach, to the first path git names it by."""
    raw = _git(root, "-c", "core.quotePath=false", "rev-list", "--objects", *revs)
    if raw is None:
        return None
    out = {}
    for line in raw.decode("utf-8", "surrogateescape").splitlines():
        sha, _space, path = line.partition(" ")
        out[sha] = path
    return out


def tree_of(root: Path, rev: str) -> dict[str, str] | None:
    """``path -> blob`` of a commit."""
    raw = _git(root, "ls-tree", "-r", "-z", "--full-tree", rev)
    if raw is None:
        return None
    rows = (rec.partition("\t") for rec in raw.decode("utf-8", "surrogateescape").split("\0") if rec)
    return {path: meta.split()[2] for meta, _tab, path in rows}


def _batch(root: Path, shas: Sequence[str]) -> Iterator[tuple[str, bytes]]:
    from scout.repo_sync import BlobReader

    if not shas:
        return
    reader = BlobReader(root)
    try:
        for sha in shas:
            yield sha, reader.read(sha)
    finally:
        reader.close()


def trace_history(root: Path, finder: Finder) -> History:
    """Every old version of a file, old file name and save message that names the person."""
    out = History()
    sizes = _git(root, "cat-file", "--batch-all-objects", "--batch-check=%(objecttype) %(objectname) %(objectsize)")
    known = objects_of(root, "--all", "--reflog")
    if sizes is None or known is None:
        out.readable = False
        return out
    head = tree_of(root, "HEAD") or {}
    current = set(head.values())
    blobs, commits = [], []
    for row in sizes.decode().splitlines():
        kind, sha, size = row.split()
        if kind == "blob" and int(size) > MAX_OLD_BYTES:
            out.too_large += 1
        elif kind == "blob":
            blobs.append(sha)
        elif kind in ("commit", "tag"):
            commits.append(sha)
    for sha, data in _batch(root, blobs):
        if finder.holds(data):
            if sha in current:
                out.now.add(sha)
            else:
                out.old[sha] = known.get(sha, "")
    out.messages = sum(finder.holds(data) for _sha, data in _batch(root, commits))
    # rev-list names each version once; a file that moved had other names too
    log = _git(root, "log", "--all", "--reflog", "--format=", "--name-only", "--no-renames", "-m", "-z")
    ever = {p.strip("\n") for p in (log or b"").decode("utf-8", "surrogateescape").split("\0")} | set(out.old.values())
    out.paths = sorted(p for p in ever if p and p not in head and finder.sure(p))
    return out


# ----- the copies --------------------------------------------------------------------------------


@dataclass
class Copy:
    """A copy of the vault, or of part of it, somewhere else, as this computer last sent it."""

    kind: str  # remote | agnes | agent
    name: str
    where: str
    files: list[str] | None = None  # files there now that name them; None: this computer can't tell
    history: int = 0  # older versions there that do

    @property
    def holds(self) -> bool:
        return self.files is None or bool(self.files or self.history)


def _plain_url(url: str) -> str:
    """A remote's address without a sign-in in it."""
    if "://" not in url:
        return url
    parts = urlsplit(url)
    host = parts.hostname or ""
    return f"{parts.scheme}://{host}{f':{parts.port}' if parts.port else ''}{parts.path}"


def _judge(root: Path, copy: Copy, revs: Sequence[str], tip: str | None, history: History) -> Copy:
    hits = {**history.old, **dict.fromkeys(history.now, "")}
    tree = tree_of(root, tip) if tip else None
    known = objects_of(root, *revs) if revs else None
    if tree is None or known is None or not history.readable:
        copy.files = None
        return copy
    copy.files = sorted(p for p, sha in tree.items() if sha in hits)
    copy.history = len((hits.keys() & known.keys()) - set(tree.values()))
    return copy


def trace_copies(root: Path, history: History) -> tuple[list[Copy], list[str]]:
    """Each copy this computer knows of, and what about them couldn't be read."""
    from scout import delegate_mirror, repo_sync
    from scout.repo_sync import RepoSyncError

    out: list[Copy] = []
    problems: list[str] = []
    for name in (_git(root, "remote") or b"").decode().split():
        url = (_git(root, "remote", "get-url", "--push", name) or b"").decode().strip()
        refs = _git(root, "for-each-ref", "--sort=-committerdate", "--format=%(refname)", f"refs/remotes/{name}/")
        tips = (refs or b"").decode().split()
        out.append(_judge(root, Copy("remote", name, _plain_url(url)), tips, tips[0] if tips else None, history))
    try:
        if (state := repo_sync.load_state(root)) is not None:
            tip = state.last_mirror
            out.append(_judge(root, Copy("agnes", "Agnes", _plain_url(state.clone_url)), [tip], tip, history))
    except RepoSyncError as e:
        problems.append(f"the link to Agnes: {e.message.removeprefix('refused: ')}")
    try:
        for ident, link in sorted(delegate_mirror.load_links(root).items()):
            tip = link.pending_mirror or link.last_mirror or ""
            copy = Copy("agent", ident, _plain_url(link.remote))
            out.append(_judge(root, copy, [tip] if tip else [], tip or None, history))
    except RepoSyncError as e:
        problems.append(f"agents' copies: {e.message.removeprefix('refused: ')}")
    return out, problems


def shared_with(root: Path, paths: Iterable[str]) -> dict[str, list[str]]:
    """Of ``paths``, the notes each person or group may read through Agnes."""
    from scout.kb.share import list_shares

    wanted = set(paths)
    enabled, rows = list_shares(root)
    out: dict[str, set[str]] = {}
    for row in rows if enabled else ():
        for who in row.principals:
            if hit := wanted & set(row.shared):
                out.setdefault(who, set()).update(hit)
    return {who: sorted(notes) for who, notes in sorted(out.items())}


def session_records(root: Path, finder: Finder) -> tuple[Path, int]:
    """Claude Code's own records of its sessions in this vault, and how many name the person."""
    home = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").expanduser()
    folder = home / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(root))
    found = 0
    for base, _dirs, names in os.walk(folder):
        for name in names:
            path = Path(base) / name
            try:
                if path.is_file() and not path.is_symlink() and _in_large(path, finder):
                    found += 1
            except OSError:
                continue
    return folder, found


# ----- who is meant ------------------------------------------------------------------------------


def contact_details(text: str) -> list[str]:
    """The email addresses and Slack ids in ``text``."""
    return list(dict.fromkeys([*_EMAIL.findall(text), *_SLACK_ID.findall(text)]))
