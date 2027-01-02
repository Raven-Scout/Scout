"""``scoutctl kb import``: bring a folder of someone's own notes (an Obsidian vault, say) into the knowledge base.

The notes are copied; the folder is only ever read. (``scoutctl memory`` is about agents' memories, not this.)

**Where they land.** ``knowledge-base/personal/imported/<name>/``, in the folder's own layout. Everything under
``knowledge-base/personal/`` is private by the engine's policy, so a picture, which has no properties to say so, is
private too, and the KB passes that rank stale or oversized notes leave these alone. Each copy also says
``visibility: private`` itself, so one moved elsewhere stays private.

**What a copy holds.** The note's text, its links pointing at the other copies (:mod:`scout.kb.import_links`), and
its own properties whole under ``original:``. Nothing there is read as Scout's: a note's own ``type: task`` or
``federation_scope: org`` means nothing here. Properties that aren't readable YAML are kept in the text.

**Running it again.** There is no list of what was imported: each copy says which note of which folder it is
(``imported_from``, ``import_id``) and carries a hash of the rest of itself (``import_sha256``), as an accepted
document does (:mod:`scout.delegate_review`). A copy is made afresh each time and written only when it differs, and
never over one that was edited here, by hand or by a run. A copy the owner moved is still found. A copy whose note
is gone from the folder is kept and named.

**Names.** A private note's file name, title and aliases are private words: Scout refuses to send a message holding
one (:mod:`scout.kb.outbound`). Kept for every note of a big folder, that would stop Scout saying "Python", or
today's date. So a name that Scout already uses openly in its own notes, that is another note's name, or that has no
letters in it, is left *open*. That is settled name by name, once, and written in the copy (``open_names``): an open
title or alias stands only there and under ``original:``, and a file whose own name is open gets a suffix
(``Python-1a2b3c4d.md``). A note's other names stay protected, as its text does. The preview counts the protected ones,
and ``open_names`` opens them all. What an agent filed (``from-agents/``) opens nothing. The suffix also keeps Scout's
own ``[[Priya]]`` from reaching an imported ``Priya``. A file whose name had to change for another reason has the
suffix too, and keeps its real name as an alias.

**Left out**, each counted with its reason: notes marked private, or in a folder named Private, and notes that hold
what looks like a key (both can be asked for by glob), and what can't be read as a note.

**Writing.** The owner's act, between runs, like ``inbox review``: refused in a scheduled run, under the vault's
session lock, and committed through the vault's own helper in batches; a batch that can't be committed is put back,
and the next import picks it up.
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import os
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from scout.kb.frontmatter import frontmatter_block
from scout.kb.import_links import Folder, Rewritten, fold, rewrite, rewrite_values
from scout.kb.lint_config import any_covers
from scout.kb.privacy import load_frontmatter_yaml
from scout.plural import count

IMPORTED = ("knowledge-base", "personal", "imported")
VISIBILITY = "private"
MAX_NOTE_BYTES = 1_000_000
MAX_ATTACHMENT_BYTES = 10_000_000
# What a note may show that comes along with it: pictures, documents and recordings, nothing that runs.
ATTACHMENTS = frozenset(
    ".avif .bmp .gif .heic .jpeg .jpg .png .svg .webp .pdf .flac .m4a .mp3 .ogg .wav .webm .mov .mp4".split()
)
# On a copy that `kb merge` put another copy into: "<import_id> <imported_from>" of each one it took in.
ALSO_IMPORTED = "also_imported"
BATCH = 1000  # files in one commit, which its checks must get through in time
_SKIP_DIRS = frozenset({"node_modules"})  # and every dot-folder (.obsidian, .trash, .git)
# Left out unless the owner names them; the keys are the preview's words.
MARKED_PRIVATE = "marked private in your notes"
HOLDS_KEY = "holding what looks like a key or token"
_UNREADABLE = "not readable as text"
_TOO_BIG = f"over {MAX_NOTE_BYTES // 1_000_000} MB"
_NOT_DOWNLOADED = "still in iCloud, not on this computer"
_LINKED = "a link to somewhere else"
_EXCLUDED = "left out by --exclude"
_FORGOTTEN = "taken out of Scout with `kb forget`"
_OTHER_ENDING = "named .markdown (only .md files come in)"

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
_UNSAFE = re.compile(r"[\x00-\x1f\x7f\\:*?\"<>|\[\]#^%]")
_ICLOUD = re.compile(r"\.(.+\.md)\.icloud", re.IGNORECASE)
_SHA_LINE = re.compile(rb"^import_sha256: ([0-9a-f]{64})\n", re.MULTILINE)
_NAMING = ("name", "title", "aliases")
_MARKED = re.compile(r"""["']?visibility["']?\s*:\s*\[?\s*["']?private\b""", re.IGNORECASE)


# What `kb forget` took out of the copies, by hash, so the lists name nobody: a folder with one file for each removal,
# so that taking one back never touches another's, and one line in it for each note or picture.
FORGOTTEN = "/".join((*IMPORTED, ".forgotten"))


def forgotten_line(path: str) -> str:
    """The line of :data:`FORGOTTEN` for a note's path in its folder, or a picture's copy's path in the vault."""
    return hashlib.sha256(unicodedata.normalize("NFC", path).casefold().encode("utf-8", "surrogateescape")).hexdigest()


class ImportRefused(Exception):
    """Nothing was written; the message says why and what to do."""


def _forgotten(vault: Path) -> frozenset[str]:
    """Every line of :data:`FORGOTTEN`. Refused when a file can't be read, as a note could come back."""
    try:
        files = [p.read_bytes() for p in (vault / FORGOTTEN).iterdir() if p.is_file()]
    except FileNotFoundError:
        return frozenset()
    except OSError as e:
        raise ImportRefused(f"refused: {FORGOTTEN}/, what `kb forget` took out, can't be read ({e.strerror})") from e
    return frozenset(line for data in files for line in data.decode("utf-8", "replace").split())


@dataclass
class Note:
    """One note of the folder, read."""

    rel: str
    body: str
    properties: dict[str, Any]
    unreadable_header: str | None = None  # the text between its fences, when it isn't YAML Scout can read

    @property
    def stem(self) -> str:
        return self.rel.rpartition("/")[2][:-3]

    def naming(self) -> dict[str, list[str]]:
        """The properties that name it."""
        return _naming(self.properties)

    def names(self) -> list[str]:
        named = [self.stem, *(n for values in self.naming().values() for n in values)]
        return [n for n in named if n.strip()]


def _naming(header: Mapping[str, Any]) -> dict[str, list[str]]:
    """``header``'s names as the privacy check reads them: a number is a name too, and a bare word a list of one."""
    from scout.kb.outbound import _strings

    return {key: values for key in _NAMING if (values := _strings(header.get(key)))}


@dataclass
class Copy:
    """A copy already in the vault."""

    path: str
    source: str
    import_id: str
    intact: bool  # still, byte for byte, what an import wrote
    opened: frozenset[str] = frozenset()  # the names it was given that aren't private words
    kept: frozenset[str] = frozenset()  # and those in its header that are
    was: frozenset[str] = frozenset()  # the ids its folder had before it moved
    merged: bool = False  # `kb merge` put it into another copy, the one at ``path``


@dataclass
class Write:
    path: str
    data: bytes | None  # None: a file to copy from ``source`` (an attachment)
    source: str
    before: bytes | None  # what is at ``path`` now, so a change made meanwhile is seen
    replaces: str | None = None  # an earlier copy, elsewhere, that this one takes the place of


@dataclass
class Plan:
    vault: Path
    folder: Path
    name: str
    import_id: str
    notes: int = 0
    new: list[Write] = field(default_factory=list)
    changed: list[Write] = field(default_factory=list)
    attachments: list[Write] = field(default_factory=list)
    attachment_bytes: int = 0
    unchanged: int = 0
    uncommitted: list[str] = field(default_factory=list)  # as they should be, but not in git yet
    edited: list[str] = field(default_factory=list)  # copies edited here that the folder's note no longer matches
    gone: list[str] = field(default_factory=list)  # copies whose note left the folder
    left_out: dict[str, list[str]] = field(default_factory=dict)
    left_attachments: list[str] = field(default_factory=list)
    protected: list[str] = field(default_factory=list)  # names Scout won't send while these notes are private
    with_key: list[str] = field(default_factory=list)  # hold what looks like a key, and --include brings them in
    missing_links: int = 0
    readers: list[str] = field(default_factory=list)  # who else will have the notes

    @property
    def into(self) -> str:
        return "/".join((*IMPORTED, self.name))

    @property
    def writes(self) -> list[Write]:
        return [*self.attachments, *self.new, *self.changed]

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "into": self.into,
            "notes": self.notes,
            "new": [w.path for w in self.new],
            "changed": [w.path for w in self.changed],
            "attachments": [w.path for w in self.attachments],
            "attachment_bytes": self.attachment_bytes,
            "unchanged": self.unchanged,
            "edited_here": self.edited,
            "gone_from_folder": self.gone,
            "left_out": self.left_out,
            "left_out_attachments": self.left_attachments,
            "included_with_key": self.with_key,
            "protected_names": self.protected,
            "links_to_nothing_imported": self.missing_links,
            "readers": self.readers,
        }


# ----- reading the folder ------------------------------------------------------------------------


def _walk(folder: Path, left: Callable[[str, str], None]) -> Iterator[str]:
    """Every regular file of ``folder``, by its path there; dot-files, dot-folders and links are not entered."""
    unread: list[OSError] = []
    for current, dirs, files in os.walk(folder, onerror=unread.append):
        base = Path(current).relative_to(folder)
        kept = []
        for name in sorted(dirs):
            if name.startswith(".") or name in _SKIP_DIRS:
                continue
            if os.path.islink(os.path.join(current, name)):
                left(_LINKED, (base / name).as_posix())
            else:
                kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            rel = (base / name).as_posix()
            if away := _ICLOUD.fullmatch(name):
                left(_NOT_DOWNLOADED, (base / away[1]).as_posix())
            elif name.startswith("."):
                continue
            elif os.path.islink(os.path.join(current, name)):
                left(_LINKED, rel)
            else:
                yield rel
    if unread:
        raise ImportRefused(f"refused: {unread[0].filename} can't be read ({unread[0].strerror}); nothing was imported")


def _read(path: Path, limit: int) -> bytes | None:
    """The plain file's bytes, None when it is bigger than ``limit``."""
    from scout.safe_write import open_read

    with open_read(path) as fh:
        data: bytes = fh.read(limit + 1)
    return data if len(data) <= limit else None


def _parse(rel: str, text: str) -> Note:
    lines = text.split("\n")
    block = frontmatter_block(lines)
    if block is None:
        return Note(rel, text, {})
    body = "\n".join(lines[len(block) + 2 :])
    header = "\n".join(block)
    try:
        data = load_frontmatter_yaml(header)
        if data is None:
            return Note(rel, body, {})
        # What is written must be readable again, under one more level.
        if isinstance(data, dict) and load_frontmatter_yaml(_dump({"original": data})) == {"original": data}:
            return Note(rel, body, data)
    except (yaml.YAMLError, ValueError, RecursionError):
        pass
    return Note(rel, body, {}, unreadable_header=header)


def _holds_key(text: str) -> bool:
    from scout.first_run.redact import _KNOWN, _PRIVATE_BLOCK

    return _KNOWN.search(text) is not None or _PRIVATE_BLOCK.search(text) is not None


def _read_folder(
    folder: Path, exclude: Sequence[str], include: Sequence[str], left: Callable[[str, str], None]
) -> tuple[dict[str, Note], list[str], list[str]]:
    """The notes that come in, the path of every other file, and the notes among the first that hold a key."""
    from scout.first_run.privacy import marked_private

    notes: dict[str, Note] = {}
    others: list[str] = []
    with_key: list[str] = []
    for rel in _walk(folder, left):
        if any_covers(tuple(exclude), rel):
            if rel.lower().endswith((".md", ".markdown")):
                left(_EXCLUDED, rel)
            continue
        if rel.lower().endswith(".markdown"):
            left(_OTHER_ENDING, rel)
            continue
        if not rel.lower().endswith(".md"):
            others.append(rel)
            continue
        try:
            data = _read(folder / rel, MAX_NOTE_BYTES)
            text = None if data is None else data.decode("utf-8-sig").replace("\r\n", "\n")
        except (OSError, UnicodeDecodeError):
            left(_UNREADABLE, rel)
            continue
        if text is None:
            left(_TOO_BIG, rel)
        elif "\0" in text:
            left(_UNREADABLE, rel)
        elif any_covers(tuple(include), rel):
            notes[rel] = _parse(rel, text)
            if _holds_key(text):
                with_key.append(rel)
        elif any(part.lower() == "private" for part in rel.split("/")[:-1]) or marked_private(text):
            left(MARKED_PRIVATE, rel)
        elif _visibility_private(note := _parse(rel, text), text):
            left(MARKED_PRIVATE, rel)
        elif _holds_key(text):
            left(HOLDS_KEY, rel)
        else:
            notes[rel] = note
    return notes, others, with_key


def _visibility_private(note: Note, text: str) -> bool:
    """Whether its header says ``visibility: private``, as YAML or, when it isn't quite, on a line of its own."""
    from scout.kb.outbound import _strings

    for key, value in note.properties.items():
        if str(key).strip().lower() == "visibility" and "private" in (v.lower() for v in _strings(value)):
            return True
    first, *rest = text.split("\n")
    if first.rstrip() != "---":
        return False
    header = itertools.takewhile(lambda line: line.rstrip() not in ("---", "..."), rest)
    return any(_MARKED.match(line) for line in header)


# ----- a copy, written and recognised ------------------------------------------------------------


def _dump(data: Mapping[str, Any]) -> str:
    return yaml.safe_dump(dict(data), sort_keys=False, allow_unicode=True, default_flow_style=False, width=10**6)


def _sealed(header: Mapping[str, Any], body: str) -> bytes:
    start = f"---\n{_dump(header)}".encode()
    end = f"---\n{body}".encode()
    return start + f"import_sha256: {hashlib.sha256(start + end).hexdigest()}\n".encode() + end


def _intact(data: bytes) -> bool:
    """Whether a copy is still, byte for byte, what :func:`_sealed` wrote."""
    m = _SHA_LINE.search(data)
    return m is not None and hashlib.sha256(data[: m.start()] + data[m.end() :]).hexdigest() == m[1].decode()


def _note_copy(note: Note, path: str, opened: frozenset[str], import_id: str, was: frozenset[str], folder: Folder,
               landing: Callable[[str], str | None]) -> tuple[bytes, Rewritten]:  # fmt: skip
    done = rewrite(note.body, note.rel, path, folder, landing)
    header: dict[str, Any] = {"visibility": VISIBILITY, "imported_from": note.rel, "import_id": import_id}
    if was:
        header["import_was"] = sorted(was)
    header |= _kept_naming(note, path, opened)
    if opened:
        header["open_names"] = sorted(opened)
    body = done.text
    if note.properties:
        header["original"] = rewrite_values(note.properties, note.rel, path, folder, landing, done)
    if note.unreadable_header is not None:
        tick = "~" * max(3, 1 + max((len(run) for run in re.findall("~+", note.unreadable_header)), default=0))
        body = f"{tick}yaml\n{note.unreadable_header}\n{tick}\n{body}"
    return _sealed(header, body), done


def copies_of(path: str, data: bytes) -> list[Copy]:
    """The copy a vault note is, and those `kb merge` put into it; empty when no import wrote it."""
    first = _copy_of(path, data)
    if first is None:
        return []
    out = [first]
    if not first.intact:
        for entry in _also(data):
            import_id, _, source = entry.partition(" ")
            if source:
                out.append(replace(first, source=source, import_id=import_id, was=frozenset(), merged=True))
    return out


def _also(data: bytes) -> list[str]:
    """The entries of :data:`ALSO_IMPORTED`, also when another field no longer parses."""
    text = data.decode("utf-8", "replace")
    try:
        header = load_frontmatter_yaml("\n".join(frontmatter_block(text.split("\n")) or []))
        if isinstance(header, dict):
            entries = header.get(ALSO_IMPORTED)
            return [str(e) for e in entries] if isinstance(entries, list) else []
    except (yaml.YAMLError, ValueError):
        pass
    found = re.search(rf"^{ALSO_IMPORTED}:.*(?:\n(?:[ \t#-].*)?)*", text, re.MULTILINE)
    lines = found[0].split("\n") if found else []
    lines = lines[: next((i for i, line in enumerate(lines) if line.startswith("---")), None)]
    try:
        entries = load_frontmatter_yaml("\n".join(lines)).get(ALSO_IMPORTED)
    except (yaml.YAMLError, ValueError, AttributeError):
        entries = [line.strip(" \t-'\"") for line in lines[1:]]
    return [str(e) for e in entries] if isinstance(entries, list) else []


def _copy_of(path: str, data: bytes) -> Copy | None:
    """The copy a vault note is, or None when no import wrote it."""
    if b"\nimport_id:" not in data[:65536]:
        return None
    text = data.decode("utf-8", errors="replace")
    block = frontmatter_block(text.split("\n"))
    try:
        header = load_frontmatter_yaml("\n".join(block or []))
    except yaml.YAMLError:
        header = None
    if not isinstance(header, dict):  # edited until it no longer parses: it still says what it is
        header = {}
        for key in ("imported_from", "import_id"):
            if found := re.search(rf"^{key}: ([^\r\n]+)", text, re.MULTILINE):
                try:
                    header |= load_frontmatter_yaml(found[0])
                except (yaml.YAMLError, ValueError, TypeError):
                    header[key] = found[1].strip("'\"")
    source, import_id = header.get("imported_from"), header.get("import_id")
    if not isinstance(source, str) or import_id is None:
        return None
    opened, was = header.get("open_names"), header.get("import_was")
    kept = {n for values in _naming(header).values() for n in values}
    return Copy(path, source, str(import_id), _intact(data),
                frozenset(map(str, opened)) if isinstance(opened, list) else frozenset(), frozenset(kept),
                frozenset(map(str, was)) if isinstance(was, list) else frozenset())  # fmt: skip


# ----- names -------------------------------------------------------------------------------------


def _suffix(rel: str) -> str:
    return "-" + hashlib.sha256(rel.encode("utf-8", "surrogateescape")).hexdigest()[:8]


def _part(name: str) -> str:
    """A file or folder name every disk, git and a wikilink can hold."""
    safe = _UNSAFE.sub("-", unicodedata.normalize("NFC", name)).strip().rstrip(".") or "_"
    while len(safe.encode("utf-8", "replace")) > 180:
        safe = safe[:-1]
    return safe


def _path(rel: str, into: str, opened: bool) -> str:
    *folders, name = rel.split("/")
    stem = _part(name[:-3])
    changed = stem != unicodedata.normalize("NFC", name[:-3])
    return "/".join((into, *map(_part, folders), stem + (_suffix(rel) if opened or changed else "") + ".md"))


def _plain_name(stem: str) -> str:
    """A file's own name as someone would say it, without the characters a disk or a link can't hold."""
    return " ".join(_UNSAFE.sub(" ", unicodedata.normalize("NFC", stem)).split())


def _is_word(name: str, path: str, alias: bool) -> bool:
    """Whether ``name`` alone makes a private word (:func:`scout.kb.outbound.note_from_text`): not "Budget"."""
    from scout.kb.outbound import MIN_TERM_CHARS, _names_a_proper_noun, _ordinary

    return len(name) >= MIN_TERM_CHARS and (alias or _names_a_proper_noun(path, {}) or not _ordinary(name))


def _kept_naming(note: Note, path: str, opened: frozenset[str]) -> dict[str, Any]:
    """The names a copy at ``path`` says as its own: those not ``opened``, and its file's when ``path`` doesn't."""
    out: dict[str, Any] = {}
    for key, values in note.naming().items():
        if kept := [v for v in values if v not in opened]:
            out[key] = kept[0] if key != "aliases" and len(kept) == 1 else kept
    stem = unicodedata.normalize("NFC", note.stem)
    if note.stem not in opened and path.rpartition("/")[2][:-3] != stem:
        plain = _plain_name(stem)
        if _is_word(plain, path, False):
            aliases = out.pop("aliases", [])
            out["aliases"] = list(dict.fromkeys([*aliases, plain, " ".join(stem.split())]))
    return out


def _open_names(names: Mapping[str, Sequence[str]], notes: Mapping[str, Note], into: str,
                vault_notes: Mapping[str, tuple[str, bool]]) -> dict[str, set[str]]:  # fmt: skip
    """Those of each note's ``names`` that can't be private words (module docstring).

    ``vault_notes``: every note the vault has besides the copies, as ``(text, is private)``.
    """
    from scout.kb.privacy import under_from_agents
    from scout.kb.wikilinks import frontmatter_head_info

    # An agent names and writes what is under from-agents/, so nothing there may open a name of the owner's.
    scouts = {rel: held for rel, held in vault_notes.items() if not under_from_agents(rel)}
    taken: set[tuple[str, ...]] = set()
    for rel, (text, _private) in scouts.items():
        taken |= {_words(name) for name in (rel.rpartition("/")[2][:-3], *frontmatter_head_info(text)[1])}
    opened: dict[str, set[str]] = {rel: set() for rel in names}
    unsaid: dict[tuple[str, ...], list[tuple[str, str]]] = {}  # a private word, as its own words -> whose it is
    for rel, own in names.items():
        note = notes[rel]
        aliases = note.naming().get("aliases", [])
        for name in own:
            words = _words(name)
            if words in taken or not any(c.isalpha() for c in name) or (name == note.stem and _agents_read(rel)):
                opened[rel].add(name)
            elif words and _is_word(name, f"{into}/{rel}", name in aliases):
                unsaid.setdefault(words, []).append((rel, name))
    lengths: dict[str, set[int]] = {}
    for words in unsaid:
        lengths.setdefault(words[0], set()).add(len(words))
    for text, private in scouts.values():
        if private:
            continue
        said = _words(text)
        for i, word in enumerate(said):
            for n in lengths.get(word, ()):
                for rel, name in unsaid.get(said[i : i + n], ()):
                    opened[rel].add(name)
    return opened


def _words(text: str) -> tuple[str, ...]:
    """``text`` as the words a name is compared by, in any letter case, accents and punctuation aside."""
    plain = unicodedata.normalize("NFKD", text.casefold())
    return tuple(re.findall(r"[^\W_]+", "".join(c for c in plain if not unicodedata.combining(c))))


def _agents_read(rel: str) -> bool:
    """A note an agent would take for its own instructions (``CLAUDE.md``) must not keep that name in the vault."""
    from scout.delegate_mirror import AGENT_FILES

    return unicodedata.normalize("NFKC", rel.rpartition("/")[2]).casefold() in AGENT_FILES


def _protected_names(note: Note, path: str, opened: frozenset[str]) -> list[str]:
    from scout.kb.outbound import note_from_text

    terms = note_from_text(path, f"---\n{_dump(_kept_naming(note, path, opened))}---\n").terms
    return [t for t in terms if not t.endswith(_suffix(note.rel))]


# ----- the plan ----------------------------------------------------------------------------------


def _roots(vault: Path, folder: Path) -> tuple[Path, Path]:
    from scout.paths import VAULT_MARKER

    vault = vault.resolve()
    try:
        folder = folder.expanduser().resolve(strict=True)
    except OSError as e:
        raise ImportRefused(f"refused: {folder} isn't there ({e.strerror})") from e
    if not folder.is_dir():
        raise ImportRefused(f"refused: {folder} isn't a folder")
    if not (vault / VAULT_MARKER).is_file():
        raise ImportRefused(f"refused: {vault} isn't a Scout vault (it has no {VAULT_MARKER}); name yours with --repo")
    if not (vault / ".git").exists():
        raise ImportRefused(f"refused: {vault} isn't kept in git, so an import couldn't be undone")
    if folder.is_relative_to(vault) or vault.is_relative_to(folder):
        raise ImportRefused("refused: that folder and Scout's own are one inside the other; pick a folder outside it")
    return vault, folder


def _vault_notes(vault: Path) -> tuple[dict[str, tuple[str, bool]], list[Copy], Any]:
    """Every note of the vault an import didn't write, as ``{path: (text, is private)}``; every copy; the policy."""
    from scout.kb.privacy import load_policy
    from scout.kb.read import all_labels

    policy = load_policy(vault)
    notes: dict[str, tuple[str, bool]] = {}
    copies: list[Copy] = []
    for rel, label in sorted(all_labels(vault, policy).items()):
        if not rel.lower().endswith(".md"):
            continue
        try:
            data = (vault / rel).read_bytes()
        except OSError:
            continue
        if found := copies_of(rel, data):
            copies += found
        else:
            notes[rel] = (data.decode("utf-8", errors="replace"), label.visibility == "private")
    return notes, copies, policy


def _pick_name(folder: Path, name: str | None, import_id: str, copies: Sequence[Copy], moved: bool) -> str:
    """The import's folder name in the vault: the one it has already, else ``name``, else the folder's own."""
    top = "/".join(IMPORTED) + "/"
    held: dict[str, Counter[str]] = {}  # name -> how many copies it has of each folder
    for c in copies:
        if c.path.startswith(top):
            held.setdefault(c.path[len(top) :].split("/")[0], Counter())[c.import_id] += not c.merged
    # Most of its copies first, then the fewest of other folders: the owner may have moved some into another import's.
    before = sorted(
        (n for n, ids in held.items() if ids[import_id]),
        key=lambda n: (-held[n][import_id], held[n].total(), n),
    )
    if name is not None and not _NAME.fullmatch(name):
        raise ImportRefused("refused: --name takes up to 40 lowercase letters, digits and hyphens")
    if before:
        if name not in (None, *before):
            raise ImportRefused(f"refused: this folder is already imported as {before[0]}; leave --name out")
        return name or before[0]
    if name is None:
        plain = unicodedata.normalize("NFKD", folder.name).encode("ascii", "ignore").decode().lower()
        name = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:40].strip("-") or "notes"
    if name in held and not moved:
        raise ImportRefused(
            f"refused: {top}{name} holds notes imported from another folder. If this is that folder, moved or "
            "renamed, add --moved; if it isn't, choose another --name"
        )
    if moved and name not in held:
        raise ImportRefused(f"refused: nothing is imported as {name}, so there is nothing --moved could mean")
    return name


def _former_ids(copies: Sequence[Copy], into: str, import_id: str) -> frozenset[str]:
    """The ids this folder had before it moved. Its copies say so (``import_was``) once an import with --moved wrote
    them; until then, the ids most of whose copies in the imports' folders are in ``into``.

    One copy the owner put there from another import doesn't count, as the rest of that import is elsewhere."""
    top = "/".join(IMPORTED) + "/"
    where: dict[str, Counter[str]] = {}
    for c in copies:
        if c.path.startswith(top):
            name = c.path[len(top) :].split("/")[0]
            where.setdefault(c.import_id, Counter())[top + name] += not c.merged
    here = {i for i, n in where.items() if all(n[into] > n[other] for other in n if other != into) and n[into]}
    # What another folder's copies say it was stays that folder's.
    here -= {i for c in copies if c.import_id not in here | {import_id} for i in c.was}
    while more := {i for c in copies if c.import_id in here | {import_id} for i in c.was} - here:
        here |= more
    return frozenset(here - {import_id})


def plan_import(
    vault: Path,
    folder: Path,
    *,
    name: str | None = None,
    exclude: Sequence[str] = (),
    include: Sequence[str] = (),
    open_names: bool = False,
    moved: bool = False,
) -> Plan:
    """What an import of ``folder`` would do now. Writes nothing."""
    vault, folder = _roots(vault, folder)
    import_id = "folder-" + hashlib.sha256(os.fsencode(folder)).hexdigest()[:12]
    vault_notes, copies, policy = _vault_notes(vault)
    name = _pick_name(folder, name, import_id, copies, moved)
    plan = Plan(vault, folder, name, import_id)

    def left(why: str, rel: str) -> None:
        plan.left_out.setdefault(why, []).append(rel)

    notes, others, plan.with_key = _read_folder(folder, exclude, include, left)
    ours: dict[str, Copy] = {}
    copies = sorted(copies, key=lambda c: c.merged)  # a note's own copy first, should the owner have put one back
    for c in copies:
        if c.import_id == import_id:
            ours.setdefault(c.source, c)
    former = _former_ids(copies, plan.into, import_id)
    was = former if moved else frozenset(i for c in copies if c.import_id == import_id for i in c.was)
    for c in copies:
        # A copy edited in Scout keeps the id it came with, also after --moved. An intact one doesn't, so without
        # --moved one of another id was put there by the owner.
        if c.import_id in former and (moved or not c.intact):
            ours.setdefault(c.source, c)

    forgotten = _forgotten(vault)
    for rel in [r for r in notes if forgotten_line(r) in forgotten and r not in ours]:
        if not any_covers(tuple(include), rel):
            left(_FORGOTTEN, rel)
            del notes[rel]
    plan.notes = len(notes)
    plan.with_key = [rel for rel in plan.with_key if rel in notes]
    at, opened = _place(plan, notes, ours, [*vault_notes, *(c.path for c in copies)], vault_notes, open_names)
    pictures = _Attachments(plan, set(others), forgotten, include)
    by_name = {n: rel for rel in sorted(notes, reverse=True) for n in notes[rel].names()[1:]}
    links = Folder([*notes, *others, *(r for rels in plan.left_out.values() for r in rels)], by_name)

    def landing(rel: str) -> str | None:
        return at.get(rel) or pictures.landing(rel)

    same: list[str] = []
    for rel, note in sorted(notes.items()):
        path, held = at[rel], ours.get(rel)
        data, done = _note_copy(note, path, opened[rel], import_id, was, links, landing)
        plan.missing_links += done.missing
        plan.protected += _protected_names(note, path, opened[rel])
        if held is None:
            plan.new.append(Write(path, data, rel, _bytes_at(vault, path)))
            continue
        before = _bytes_at(vault, held.path)
        if before == data and held.path == path:
            same.append(path)
        elif not held.intact:
            if held.path not in plan.edited:  # two notes merged into one copy
                plan.edited.append(held.path)
        elif held.path == path:
            plan.changed.append(Write(path, data, rel, before))
        else:
            plan.changed.append(Write(path, data, rel, _bytes_at(vault, path), replaces=held.path))
    out = {rel for rels in plan.left_out.values() for rel in rels}
    edited = set(plan.edited)  # a merged copy may have one note that comes in still, and one that doesn't
    gone = {c.path for src, c in ours.items() if src not in notes and src not in out}
    plan.gone = sorted(gone - edited)
    # A note imported before and left out now (a key was added, an --exclude): its copy stays, and is named too.
    plan.gone += sorted({c.path for src, c in ours.items() if src in out} - edited - gone)
    plan.protected = sorted(
        {_words(n): n for n in plan.protected}.values(), key=lambda n: (len(n.split()), n.casefold())
    )
    plan.unchanged = len(same)
    plan.uncommitted = _uncommitted(plan, {*same, *pictures.there})
    plan.readers = _readers(vault, policy)
    return plan


def _place(plan: Plan, notes: Mapping[str, Note], ours: Mapping[str, Copy], taken: Sequence[str],
           vault_notes: Mapping[str, tuple[str, bool]], open_names: bool,
           ) -> tuple[dict[str, str], dict[str, frozenset[str]]]:  # fmt: skip
    """Each note's copy's path, and which of its names are open.

    Its path is where its copy is already, else a new one no other file has in any letter case. A name its copy has
    already stays as it is there; one the note got since is settled now. ``taken``: the path of every note there is.
    """
    before: dict[str, set[str]] = {}
    unsettled: dict[str, list[str]] = {}
    at: dict[str, str] = {}
    for rel, note in notes.items():
        held = ours.get(rel)
        before[rel] = set(held.opened) if held else set()
        known = held.opened | held.kept | {note.stem} if held else frozenset()
        unsettled[rel] = [n for n in note.names() if n not in known]
        if held and not (open_names and held.intact and note.stem not in held.opened
                         and held.path.startswith(plan.into + "/")):  # fmt: skip
            at[rel] = held.path
    settled = {} if open_names else _open_names(unsettled, notes, plan.into, vault_notes)
    opened: dict[str, frozenset[str]] = {}
    for rel, note in notes.items():
        names = set(note.names())
        now = names if open_names else (before[rel] | settled[rel]) & names
        if rel in at and note.stem not in before[rel]:
            now = now - {note.stem}  # its copy stays where it is, under that name
        opened[rel] = frozenset(now)
    used = {fold(p) for p in (*at.values(), *taken)}
    for rel in sorted(set(notes) - set(at)):
        path = _path(rel, plan.into, notes[rel].stem in opened[rel])
        if fold(path) in used:
            path = _path(rel, plan.into, True)
        used.add(fold(path))
        at[rel] = path
    return at, opened


class _Attachments:
    """The files the notes show, brought in when a note that comes in links to one.

    A copy is named by its content (``map-1a2b3c4d.png``), so a changed picture is a new file and one already there
    is never written over.
    """

    def __init__(self, plan: Plan, files: set[str], forgotten: frozenset[str], include: Sequence[str]) -> None:
        self.plan, self.files, self.forgotten, self.include = plan, files, forgotten, tuple(include)
        self.at: dict[str, str | None] = {}
        self.there: list[str] = []

    def landing(self, rel: str) -> str | None:
        if rel not in self.files:
            return None
        if rel not in self.at:
            self.at[rel] = self._bring(rel)
            if self.at[rel] is None and rel not in self.plan.left_out.get(_FORGOTTEN, []):
                self.plan.left_attachments.append(rel)
        return self.at[rel]

    def _bring(self, rel: str) -> str | None:
        *folders, name = rel.split("/")
        stem, ext = os.path.splitext(name)
        if ext.lower() not in ATTACHMENTS:
            return None
        try:
            data = _read(self.plan.folder / rel, MAX_ATTACHMENT_BYTES)
        except OSError:
            return None
        if data is None:
            return None
        path = "/".join((self.plan.into, *map(_part, folders), f"{_part(stem)}-{_digest(data)}{ext.lower()}"))
        if forgotten_line(path) in self.forgotten and not any_covers(self.include, rel):
            self.plan.left_out.setdefault(_FORGOTTEN, []).append(rel)
            return None
        if os.path.lexists(self.plan.vault / path):
            self.there.append(path)
        elif not any(w.path == path for w in self.plan.attachments):
            self.plan.attachments.append(Write(path, None, rel, None))
            self.plan.attachment_bytes += len(data)
        return path


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:8]


def _bytes_at(vault: Path, rel: str) -> bytes | None:
    try:
        return (vault / rel).read_bytes()
    except OSError:
        return None


def _uncommitted(plan: Plan, paths: set[str]) -> list[str]:
    """Those of ``paths`` git doesn't have as they are: an import stopped between writing and committing them."""
    return sorted(_not_in_git(plan.vault, plan.into) & paths) if paths else []


def _not_in_git(vault: Path, folder: str) -> set[str]:
    """The files under ``folder`` that are new, changed or deleted since the last commit."""
    from scout.repo_sync import git

    out = git(vault, "status", "--porcelain", "-z", "--no-renames", "--untracked-files=all", "--", folder)
    return {entry[3:] for entry in out.stdout.split("\0") if entry}


def _readers(vault: Path, policy: Any) -> list[str]:
    """Who else gets a private note of this vault: Agnes, when it is linked, and agents allowed private notes."""
    from scout.repo_sync import RepoSyncError, load_state

    try:
        linked = load_state(vault) is not None
    except RepoSyncError:
        linked = True  # linked, with a state file that needs fixing
    agents = [d.id for d in policy.delegates if d.sees_private]
    return [*(["your Agnes, at the next sync"] if linked else []), *(f"your agent {a}" for a in agents)]


# ----- what the owner reads ----------------------------------------------------------------------


def _some(items: Sequence[str], n: int = 5) -> str:
    more = f" and {len(items) - n} more" if len(items) > n else ""
    return ", ".join(items[:n]) + more


def _size(n: int) -> str:
    return f"{n / 1_000_000:.1f} MB" if n >= 100_000 else f"{max(1, round(n / 1000))} KB"


def lines(plan: Plan) -> list[str]:
    """The preview."""
    out = [f"From {plan.folder}", f"Into {plan.into}/ (private; your folder is only read)", ""]
    out.append(f"  {count(len(plan.new), 'new note')}")
    if plan.attachments:
        out.append(f"  {count(len(plan.attachments), 'picture or file', 'pictures and files')} those notes show, "
                   f"{_size(plan.attachment_bytes)}")  # fmt: skip
    if plan.changed:
        out.append(f"  {count(len(plan.changed), 'note')} to update")
    if plan.unchanged:
        out.append(f"  {count(plan.unchanged, 'note')} already up to date")
    if plan.edited:
        out.append(f"  {count(len(plan.edited), 'copy', 'copies')} edited in Scout, left as you have them: "
                   f"{_some(plan.edited)}")  # fmt: skip
    if plan.gone:
        out.append(f"  {count(len(plan.gone), 'copy', 'copies')} kept although the note no longer comes in: "
                   f"{_some(plan.gone)}")  # fmt: skip
    if plan.left_out or plan.left_attachments:
        out += ["", "Left out:"]
        out += [f"  {len(rels)} {why}: {_some(rels)}" for why, rels in plan.left_out.items()]
        if plan.left_attachments:
            out.append(f"  {count(len(plan.left_attachments), 'linked file')} too big, unreadable or of a kind Scout "
                       f"doesn't copy: {_some(plan.left_attachments)}")  # fmt: skip
        if {MARKED_PRIVATE, HOLDS_KEY} & set(plan.left_out):
            out.append("  To bring one of the private or key-holding notes in anyway: --include '<path or pattern>'")
        if _FORGOTTEN in plan.left_out:
            out.append("  To bring one you took out back in: --include '<path or pattern>'")
    if plan.with_key:
        out += ["", f"Holding what looks like a key or token, and coming in because of --include: "
                f"{_some(plan.with_key)}"]  # fmt: skip
    if plan.missing_links:
        out += ["", f"{count(plan.missing_links, 'link')} to something that isn't coming in stay as written."]
    if plan.protected:
        out += [
            "",
            f"Private names: {len(plan.protected)}. While these notes are private, Scout won't send a message that "
            "contains one of their names, such as:",
            f"  {_some(plan.protected, 12)}",
            "  If Scout should be free to say them, add --open-names. The notes stay private either way.",
        ]
    out += ["", "Your scheduled runs can read these notes" + (f", and so can {' and '.join(plan.readers)}."
                                                             if plan.readers else ".")]  # fmt: skip
    return out


# ----- writing -----------------------------------------------------------------------------------


@dataclass
class Result:
    written: int = 0
    commits: list[str] = field(default_factory=list)


Committer = Callable[[Path, str, list[str]], str]


def _commit(vault: Path, message: str, rels: list[str]) -> str:
    """The vault's own helper, past the size budgets: they are for what Scout writes, not the owner's old notes.

    It starts several gits for each path it is given, so an import's folder goes as one path when nothing else in it
    has changed.
    """
    from scout.action_items import retitle
    from scout.repo_sync import RepoSyncError

    folders: dict[str, set[str]] = {}
    for rel in rels:
        if rel.startswith("/".join(IMPORTED) + "/"):
            folders.setdefault("/".join(rel.split("/")[: len(IMPORTED) + 1]), set()).add(rel)
    for folder, inside in folders.items():
        if _not_in_git(vault, folder) == inside:
            rels = [folder, *(r for r in rels if r not in inside)]
    try:
        return retitle.git_safe_commit(
            vault, message, rels, lint_override="the owner's own notes, imported as they are"
        )
    except (retitle.RetitleError, OSError) as e:
        raise RepoSyncError("commit_failed", f"no commit landed ({e})") from e


def apply(plan: Plan, *, env: Mapping[str, str], commit: Committer | None = None,
          progress: Callable[[str], None] = lambda _line: None) -> Result:  # fmt: skip
    """Write what ``plan`` says, in commits of up to :data:`BATCH` files. Raises :class:`ImportRefused`.

    Each batch is committed or put back whole, so a stop part-way leaves only finished batches; the next import
    does the rest.
    """
    from scout import delegate_apply as da
    from scout.repo_sync import RepoSyncError, headless_gate

    result = Result()
    try:
        headless_gate(env, "kb import")
        with da._session(plan.vault, "kb import"):
            if plan.uncommitted:
                for n in range(0, len(plan.uncommitted), BATCH):
                    rels = plan.uncommitted[n : n + BATCH]
                    result.commits.append((commit or _commit)(plan.vault, _message(plan, "finish"), rels))
            writes = plan.writes
            batches = [writes[n : n + BATCH] for n in range(0, len(writes), BATCH)]
            for i, batch in enumerate(batches, 1):
                what = f"{count(len(batch), 'file')}" + (f", part {i} of {len(batches)}" if len(batches) > 1 else "")
                sha = _write_batch(plan, batch, _message(plan, what), commit or _commit)
                result.written += len(batch)
                result.commits.append(sha)
                if len(batches) > 1:
                    progress(f"{result.written} of {len(writes)} files saved")
    except RepoSyncError as e:
        done = f" {count(result.written, 'file')} were saved before that; run it again for the rest." if (
            result.written) else ""  # fmt: skip
        raise ImportRefused(f"{e}.{done}" if done else str(e)) from e
    return result


def _message(plan: Plan, what: str) -> str:
    return f"kb import: {plan.name}, {what}"


def _write_batch(plan: Plan, batch: Sequence[Write], message: str, commit: Committer) -> str:
    from scout import delegate_apply as da
    from scout import safe_write
    from scout.delegate_review import _plain_dirs
    from scout.repo_sync import RepoSyncError

    rels = [p for w in batch for p in (w.path, w.replaces) if p is not None]
    for w in batch:
        if _bytes_at(plan.vault, w.path) != w.before or (w.before is None and os.path.lexists(plan.vault / w.path)):
            raise RepoSyncError("changed", f"refused: {w.path} changed while this ran; run it again")
        if w.before is not None and not da._plain(plan.vault, w.path):
            raise RepoSyncError("unsafe", f"refused: {w.path} isn't a plain file; left alone")
        if w.replaces is not None and not _intact(da._read_plain(plan.vault, w.replaces) or b""):
            raise RepoSyncError("changed", f"refused: {w.replaces} changed while this ran; run it again")
    saved = da._snapshot(plan.vault, rels)
    try:
        for w in batch:
            _plain_dirs(plan.vault, w.path.split("/")[:-1])
            safe_write.atomic_write_bytes(plan.vault / w.path, _data(plan, w), fsync=False)
            if w.replaces is not None:
                (plan.vault / w.replaces).unlink()
    except BaseException:
        for path, data in saved.items():
            with contextlib.suppress(OSError):
                if data is None:
                    path.unlink(missing_ok=True)
                else:
                    da._write_bytes(path, data)
        raise
    return da._commit_change(plan.vault, message, saved, commit) or ""


def _data(plan: Plan, w: Write) -> bytes:
    from scout.repo_sync import RepoSyncError

    if w.data is not None:
        return w.data
    try:
        data = _read(plan.folder / w.source, MAX_ATTACHMENT_BYTES)
    except OSError:
        data = None
    if data is None or not w.path.rpartition(".")[0].endswith(f"-{_digest(data)}"):
        raise RepoSyncError("changed", f"refused: {w.source} changed while this ran; run it again")
    return data
