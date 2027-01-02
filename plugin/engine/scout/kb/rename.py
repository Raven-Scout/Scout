"""``scoutctl kb rename`` and ``scoutctl kb merge``: give a note a new name, or make two notes one.

Only the owner applies either. Mixing up two people is the edit Scout can least afford to get wrong, so a scheduled run
may only preview one (``--dry-run``) and put it in the review queue.

**A rename** changes the note's file name, its ``name:`` (or ``title:``) and its top heading, and keeps the old name
and the old file name as aliases. **A merge** puts one note's whole text at the end of the other, one heading level
down, and deletes its file. The kept note's frontmatter wins; fields only the other has are added, lists are joined,
and what differs is kept in the text, so nothing either note said is lost. Every name of the note that goes becomes an
alias of the one that stays.

Both then change every link in the vault (:mod:`scout.kb.name_uses` finds them) and are one save, which
``scoutctl kb undo`` takes back whole. All of it applies or none (:data:`WHY`):

- **No guessing.** A link that could mean another note too is left alone and listed, as is the name in running text.
- **No link changes hands.** After the change every other link must still reach the note it did (:func:`_check_links`).
- **Never opened up.** The result is at least as private as every note it came from (:func:`_keep_closed`): private if
  either was, shared with no one who couldn't read both. What can't be kept that way is refused.
- **Only saved text.** A note with edits that aren't in the vault's history is refused, since no undo could tell those
  edits from this one.

Notes only. A file runs find by its name (``people.md``), a project's or topic's front page, whose folder has the same
name, and an agent's note the owner hasn't taken over are refused (:func:`_movable`).
"""

from __future__ import annotations

import datetime as dt
import os
import posixpath
import re
import unicodedata
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from scout import delegate_apply as da
from scout.changes import actions
from scout.changes.actions import _Op
from scout.changes.scan import BRAIN_FILES, is_overlay_path
from scout.kb import edit, undo
from scout.kb.import_notes import ALSO_IMPORTED
from scout.kb.name_uses import (
    KB,
    NameIndex,
    Use,
    file_links,
    frontmatter_end,
    heading_links,
    headings,
    in_code,
    links,
    mask_code,
    mentions,
    name_pattern,
    names_of,
    uses,
)
from scout.kb.privacy import (
    FULL_READERS,
    FederationScope,
    Label,
    Policy,
    classifier_block,
    classify,
    decode_head,
    load_frontmatter_yaml,
    load_policy,
    visible_to,
)
from scout.kb.wikilinks import norm_target
from scout.plural import count
from scout.repo_sync import RepoSyncError, headless_gate

SCHEMA_VERSION = 1
MAX_NAME_CHARS = 120
MAX_OTHER_BYTES = 1 << 20  # a file that isn't a note is only searched for the old path up to this size
SHOWN = 20
_BOM = "\ufeff"
# What a link, a file name or a YAML value can't hold on every system the vault syncs to.
_BAD_NAME = re.compile(r"[\[\]|#^\\/:*?\"<>%`{}\x00-\x1f\x7f]")
_ENGINE_FOLDERS = ("scripts/", ".claude/", "phases/", "governance-pending/")
_PROTECTIVE = ("visibility", "federation_scope", "delegate_scope")
_NAMING = ("name", "title", "aka", "aliases")
_KEPT_PROPERTIES = "Properties of the merged note that differ:"  # above the ones its new home can't hold
_LATIN = str.maketrans({"ł": "l", "ø": "o", "đ": "d", "ß": "ss", "æ": "ae", "œ": "oe", "ı": "i", "þ": "th", "ð": "d"})

WHY = {
    "not_found": "no such note",
    "ambiguous": "more than one note answers to that name",
    "not_movable": "this note can't be renamed or merged away",
    "bad_name": "the new name can't be used",
    "taken": "the new name is taken",
    "same_note": "both names are the same note",
    "different_kinds": "the notes are about different kinds of things",
    "unreadable": "a note can't be read",
    "unsaved_edits": "some notes have edits that aren't saved to the vault's history yet",
    "would_open_up": "more readers could see the text than now",
    "shared_mention": "a shared note would name a private one",
    "links_change": "a link would change what it points to",
    "ignored": "the vault's .gitignore covers the new file, so it couldn't be saved",
    "changed_since": "the notes changed after the preview",
    "nothing_to_do": "nothing would change",
}


class Refused(Exception):
    """The change may not be made as asked; nothing was written. ``code`` is a key of :data:`WHY`."""

    def __init__(self, code: str, message: str, paths: Sequence[str] = ()) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.paths = list(paths)


@dataclass
class Change:
    """A rename or a merge worked out against the vault as it is now. Nothing is written yet."""

    verb: str  # rename | merge
    old: str  # the note renamed, or merged away
    new: str  # its new path, or the note it goes into
    old_name: str = ""
    new_name: str = ""
    links: int = 0  # changed, in every file
    ops: list[_Op] = field(default_factory=list)
    files: list[undo.FileUndo] = field(default_factory=list)
    unclear: list[tuple[str, int]] = field(default_factory=list)  # links that may mean another note: left alone
    headings: list[tuple[str, int]] = field(default_factory=list)  # links to a heading both merged notes have
    mentions: list[tuple[str, int]] = field(default_factory=list)  # (file, how often) the old name in running text
    skipped: list[tuple[str, str]] = field(default_factory=list)  # files that use the name and stay: (file, why)
    notices: list[str] = field(default_factory=list)
    labels: list[Label] = field(default_factory=list)
    commit: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "verb": self.verb,
            "applied": self.commit is not None,
            "commit": self.commit,
            "from": {"path": self.old, "name": self.old_name},
            "to": {"path": self.new, "name": self.new_name},
            "links": self.links,
            "files": [f.to_json() for f in self.files],
            "unclear": [{"path": p, "line": n} for p, n in self.unclear],
            "headings": [{"path": p, "line": n} for p, n in self.headings],
            "mentions": [{"path": p, "count": n} for p, n in self.mentions],
            "skipped": [{"path": p, "reason": why} for p, why in self.skipped],
            "notices": self.notices,
        }

    def lines(self) -> list[str]:
        """The summary, for the owner to read before they say yes; the changed lines are in ``files``."""
        if self.verb == "rename":
            out = [f"Rename {self.old_name} to {self.new_name}: {self.old} becomes {self.new}"]
            if self.old == self.new:
                out = [f"Rename {self.old_name} to {self.new_name}: the file stays {self.old}"]
        else:
            out = [f"Merge {self.old_name} into {self.new_name}: {self.old} goes into {self.new} and is removed"]
        others = [f for f in self.files if f.path not in (self.old, self.new)]
        out.append(f"{count(self.links, 'link')} changed, in {count(len(others), 'other file')}")
        out += self.notices
        if self.unclear:
            out.append(f"{count(len(self.unclear), 'link')} left alone: another note answers to the same name.")
            out += _some([f"  {p}:{n}" for p, n in self.unclear])
        if self.headings:
            out.append(
                f"{count(len(self.headings), 'link')} to a heading or block that {self.new_name} already has: "
                "after the merge they lead to that one, not to the text merged in. Check them:"
            )
            out += _some([f"  {p}:{n}" for p, n in self.headings])
        if self.mentions:
            total = sum(n for _p, n in self.mentions)
            out.append(f"{count(total, 'mention')} of the old name in plain text, left as written:")
            out += _some([f"  {p} ({n})" for p, n in self.mentions])
        if self.skipped:
            out.append("Files that use the old name and aren't changed:")
            out += _some([f"  {p}: {why}" for p, why in self.skipped])
        return out


def _some(rows: list[str]) -> list[str]:
    more = len(rows) - SHOWN
    return rows[:SHOWN] + ([f"  and {more} more"] if more > 0 else [])


# ----- reading the vault -------------------------------------------------------------------------


@dataclass
class _Vault:
    root: Path
    policy: Policy
    labels: dict[str, Label]
    states: dict[str, actions._State] = field(default_factory=dict)
    texts: dict[str, str] = field(default_factory=dict)  # every note that reads as text
    unread: list[str] = field(default_factory=list)
    index: NameIndex = field(default_factory=NameIndex)


def _read_vault(root: Path, reader: str) -> _Vault:
    from scout.kb.read import all_labels

    policy = load_policy(root)
    labels = {rel: lb for rel, lb in all_labels(root, policy).items() if visible_to(lb, reader, policy)}
    vault = _Vault(root, policy, labels)
    for rel in sorted(labels):
        if not rel.endswith(".md"):
            continue
        state = actions._current(root / rel)
        if state[0] != "file":
            continue
        try:
            vault.texts[rel] = state[1].decode("utf-8")
            vault.states[rel] = state
        except UnicodeDecodeError:
            vault.unread.append(rel)
    vault.index = NameIndex.of(vault.texts)
    return vault


def _find(vault: _Vault, asked: str) -> str:
    """The note ``asked`` names: a path (with or without ``knowledge-base/`` and ``.md``), a name or an alias."""
    text = asked.strip().removeprefix("[[").removesuffix("]]").strip()
    root = str(vault.root) + "/"
    text = text.removeprefix(root).removeprefix("./")
    for path in (text, text + ".md", KB + text, KB + text + ".md"):
        if path in vault.texts:
            return path
    found = vault.index.owners(text) if text else set()
    if not found:
        raise Refused("not_found", f"no note answers to {asked!r}; give its path under {KB}")
    if len(found) > 1:
        rows = ", ".join(sorted(found)[:SHOWN])
        raise Refused("ambiguous", f"{asked!r} may be any of these notes; give the path: {rows}", sorted(found))
    return next(iter(found))


def _movable(vault: _Vault, rel: str, *, stays: bool = False) -> None:
    """Refuse a note that Scout finds by its path, or whose text isn't the owner's yet. ``stays``: it keeps its path,
    as the note a merge goes into does."""
    from scout.kb.hook_paths import protected_write

    def no(why: str) -> Refused:
        return Refused("not_movable", f"{rel}: {why}", [rel])

    parts = rel.split("/")
    if not rel.startswith(KB) or rel.startswith(KB + "ontology/schema"):
        raise no(f"only notes under {KB} can be renamed or merged")
    if protected_write(vault.root / rel, vault.root, os.environ, file_tool=True) is not None:
        raise no("it is a file Scout protects, or it has a second name on disk")
    if not actions._inside(vault.root, rel):
        raise no("it is a link, or in a folder that is one")
    label = vault.labels[rel]
    if label.warnings and {"frontmatter-unparseable", "file-unreadable"} & set(label.warnings):
        raise Refused("unreadable", f"{rel}: its properties can't be read; fix the block at its top first", [rel])
    if label.delegate_source or label.unaccepted:
        raise no("it is an agent's text you haven't taken over yet; accept and promote it first")
    if stays:
        return
    if len(parts) == 2:
        raise no("Scout's runs find this file by its name")
    if norm_target(parts[-1][:-3]) == norm_target(parts[-2]):
        raise no("it is the front page of a folder with the same name; renaming the whole folder isn't supported yet")


# ----- names -------------------------------------------------------------------------------------


def _title(text: str) -> tuple[int, int, str] | None:
    """The span and text of the first ``# heading`` outside frontmatter and code."""
    end = frontmatter_end(text)
    m = re.compile(r"^#[ \t]+(\S.*?)[ \t]*\r?$", re.MULTILINE).search(mask_code(text), end)
    return (m.start(1), m.end(1), text[m.start(1) : m.end(1)]) if m else None


def _display(vault: _Vault, rel: str) -> str:
    names = vault.index.notes[rel]
    if names.name:
        return names.name
    head = _title(vault.texts[rel])
    if head and norm_target(head[2]) == norm_target(names.stem) != "":
        return head[2]
    return names.stem


def _clean_name(raw: str) -> str:
    name = " ".join(unicodedata.normalize("NFC", raw).split())
    if not name or len(name) > MAX_NAME_CHARS:
        raise Refused("bad_name", f"a name has 1 to {MAX_NAME_CHARS} characters")
    if _BAD_NAME.search(name) or name[0] in ".-!&@'," or name.endswith((".", ".md")):
        raise Refused("bad_name", "a name can't hold any of [ ] | # ^ \\ / : * ? \" < > % ` { } or start with a sign")
    if not any(ch.isalnum() for ch in name):
        raise Refused("bad_name", "a name needs a letter or a digit")
    return name


def _slug(name: str, sep: str) -> str:
    """``name`` as a file name in small letters. Latin accents go, as in the vault's links; other scripts stay."""
    out = ""
    for ch in unicodedata.normalize("NFC", name.casefold()).translate(_LATIN):
        base = unicodedata.normalize("NFKD", ch)[0]
        if unicodedata.category(ch)[0] == "M":  # a vowel sign belongs to its letter; an accent left over goes
            out += "" if out[-1:].isascii() else ch
        elif not ch.isalnum():
            out += " "
        else:
            out += base if base.isascii() else ch
    return sep.join(out.split())


def _new_stem(old_stem: str, old_name: str, new_name: str) -> str:
    """The new file name, in the old one's style: ``sam-rivera`` for a file named so, else the name itself."""
    if old_stem == old_name and (" " in old_stem or old_stem != old_stem.lower()):
        return new_name
    if " " in old_stem:
        return new_name
    return _slug(new_name, "_" if "_" in old_stem and "-" not in old_stem else "-")


# ----- editing one note --------------------------------------------------------------------------


def _set_field(rel: str, text: str, name: str, value: Any) -> str:
    """One frontmatter field set (``value`` None: removed), every other kept; the block is made when there is none.
    A comment written in the field moves to a line of its own above it."""
    if classifier_block(text) is None:
        text = "---\n---\n\n" + text
    raw = next((raw for key, raw in _chunks(text) if key == name), "")
    notes = "".join(f"{m.group(1)}\n" for m in re.finditer(r"(?:^|(?<=\s))(#.*)$", raw, re.MULTILINE))
    if notes and raw in text:
        text = text.replace(raw, notes + raw, 1)
    op = {"field": name, "remove": True} if value is None else {"field": name, "value": value}
    try:
        return edit._frontmatter(1, text, op)[0]
    except edit.OpFailed as e:
        raise Refused("unreadable", f"{rel}: its properties can't be changed safely ({e.why})", [rel]) from e


def _extend(rel: str, text: str, name: str, add: Sequence[Any]) -> str:
    """``add`` put at the end of a frontmatter list, written as the list is, so its lines and comments stay."""
    before = _properties(text)
    have = before.get(name)
    want = {**before, name: [*_as_list(have), *add]}
    raw = next((raw for key, raw in _chunks(text) if key == name), "")
    if isinstance(have, list) and have and raw:
        flow = re.fullmatch(r"([^\n]*\[[^\n#]*?)([ \t]*\][ \t]*(?:#[^\n]*)?\n)", raw)
        item = re.search(r"^([ \t]*)-[ \t]", raw, re.MULTILINE)
        new = raw
        if flow:
            line = yaml.safe_dump(
                list(add), default_flow_style=True, allow_unicode=True, sort_keys=False, width=1 << 20
            )
            new = f"{flow.group(1)}, {line.strip()[1:-1]}{flow.group(2)}"
        elif item:
            rows = yaml.safe_dump(list(add), allow_unicode=True, sort_keys=False, width=1 << 20).splitlines()
            new = raw.rstrip("\n") + "\n" + "".join(f"{item.group(1)}{row}\n" for row in rows)
        out = text.replace(raw, new, 1)
        try:
            if new != raw and _properties(out) == want:
                return out
        except (yaml.YAMLError, ValueError, TypeError):
            pass
    return _set_field(rel, text, name, want[name])


def _plainly(text: str, change: Callable[[str], str]) -> str:
    """``change`` on ``text`` without its byte order mark and Windows line ends, which are put back."""
    bom = text.startswith(_BOM)
    body = text.removeprefix(_BOM)
    crlf = "\r\n" in body and "\n" not in body.replace("\r\n", "")
    out = change(body.replace("\r\n", "\n") if crlf else body)
    return (_BOM if bom else "") + (out.replace("\n", "\r\n") if crlf else out)


def _properties(text: str) -> dict[str, Any]:
    block = classifier_block(text)
    data = load_frontmatter_yaml("\n".join(block)) if block else None
    return data if isinstance(data, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return [] if value is None else list(value) if isinstance(value, list) else [value]


def _aliases(have: Any, add: Sequence[str], own: Sequence[str]) -> list[Any]:
    """``have`` with ``add`` after it: each spelling once, and none the note already goes by (``own``)."""
    out = [a for a in _as_list(have) if str(a) not in own]
    for name in add:
        if name and name not in own and name not in [str(a) for a in out]:
            out.append(name)
    return out


def _with_aliases(rel: str, text: str, add: Sequence[str], own: Sequence[str]) -> str:
    have = _properties(text).get("aliases")
    new = _aliases(have, add, own)
    old = _as_list(have)
    if new == old:
        return text
    if old and new[: len(old)] == old:
        return _extend(rel, text, "aliases", new[len(old) :])
    return _set_field(rel, text, "aliases", new or None)


def _renamed(rel: str, text: str, old_name: str, old_stem: str, new_name: str, new_stem: str) -> str:
    fields = _properties(text)
    for key in ("name", "title"):
        if isinstance(fields.get(key), str) and fields[key].strip() == old_name:
            text = _set_field(rel, text, key, new_name)
    head = _title(text)
    if head and head[2] == old_name:
        text = text[: head[0]] + new_name + text[head[1] :]
    kept = [n for n in (old_name, old_stem) if n not in (new_name, new_stem)]
    return _with_aliases(rel, text, kept, [new_name])


# ----- merging two notes' text -------------------------------------------------------------------


def _chunks(text: str) -> list[tuple[str | None, str]]:
    """The frontmatter as ``(top-level key, its raw lines)``; a comment or blank line of its own has key None."""
    out: list[tuple[str | None, str]] = []
    for line in classifier_block(text) or []:
        m = re.match(r"([^\s#'\"-][^:]*?)[ \t]*:(?:[ \t]|$)", line)
        if m:
            out.append((m.group(1), line + "\n"))
        elif out and out[-1][0] is not None and line[:1] in (" ", "\t", "-"):
            out[-1] = (out[-1][0], out[-1][1] + line + "\n")
        else:
            out.append((None, line + "\n"))
    return out


def _demoted(body: str) -> str:
    """Every heading one level down, so the kept note's own sections stay the only ones at their level."""
    out = list(body)
    for m in reversed(list(re.finditer(r"^#{1,5}(?=[ \t]+\S)", mask_code(body), re.MULTILINE))):
        out.insert(m.start(), "#")
    return "".join(out)


def _comment(raw: str) -> bool:
    return re.search(r"(?:^|\s)#", raw) is not None


def _is_self(entry: Any, names: Sequence[str]) -> bool:
    """A relationship entry whose target is the merged note itself."""
    if not isinstance(entry, dict) or not isinstance(entry.get("target"), str):
        return False
    target = re.sub(r"^\[\[|\]\]$", "", entry["target"].strip()).split("|", 1)[0].strip()
    return target in names


def _copied_from(fields: Mapping[str, Any]) -> str | None:
    """Which note of which folder an imported copy is, as :data:`ALSO_IMPORTED` lists it."""
    folder, source = fields.get("import_id"), fields.get("imported_from")
    return f"{folder} {source}" if isinstance(folder, str) and isinstance(source, str) else None


def _joined(into: str, away: str, away_text: str, into_text: str, away_name: str, own: Sequence[str]) -> str:
    """The text of ``into`` with everything ``away`` says added. ``own``: the kept note's name, file name and paths."""
    mine, theirs = _properties(into_text), _properties(away_text)
    text = into_text
    kept: list[str] = []  # raw frontmatter of ``away`` the kept note's fields can't hold
    copy = _copied_from(theirs) if _copied_from(mine) else None
    if copy:  # both came in with `kb import`: without this, the next import would bring the merged one back
        text = _extend(into, text, ALSO_IMPORTED, [copy])
        mine = _properties(text)
    for key, raw in _chunks(away_text):
        if key is None:
            if raw.strip():
                kept.append(raw)
            continue
        if copy and key in ("imported_from", "import_id", "import_was", "import_sha256") and not _comment(raw):
            continue
        if key in _PROTECTIVE or key in _NAMING:  # the label and the aliases are worked out apart
            if _comment(raw):
                kept.append(raw)
            continue
        have, new = mine.get(key), theirs.get(key)
        union = isinstance(new, list) and (have is None or isinstance(have, list))
        union |= isinstance(have, list) and not isinstance(new, (list, dict))
        if key == "source" and have is not None and have != new:
            union = True  # who the text came from decides who may read it: both stay
        if union:
            entries = [e for e in _as_list(new) if not _is_self(e, own)]
            extra = [e for e in entries if e not in _as_list(have)]
            if extra:
                text = _extend(into, text, key, extra)
            if _comment(raw) or len(entries) != len(_as_list(new)):
                kept.append(raw)
        elif key not in mine:
            text = _set_field(into, text, key, new)
            if _comment(raw):
                kept.append(raw)
        elif have != new or _comment(raw):
            kept.append(raw)

    body = _demoted(away_text[frontmatter_end(away_text) :]).strip("\n")
    if not body.strip() and not kept:
        return text
    section = [] if re.match(r"##[ \t]", body) else [f"## {away_name}"]
    if body.strip():
        section.append(body)
    if kept:
        fence = "```"
        while any(fence in raw for raw in kept):
            fence += "`"
        section.append(f"{_KEPT_PROPERTIES}\n\n{fence}yaml\n{''.join(kept)}{fence}")
    return text.rstrip("\n") + "\n\n" + "\n\n".join(section) + "\n"


# ----- privacy -----------------------------------------------------------------------------------


def _shared_by(a: FederationScope, b: FederationScope) -> FederationScope:
    """Who both scopes admit."""
    if a == "none" or b == "none":
        return "none"
    if a == "org":
        return b
    if b == "org":
        return a
    return tuple(p for p in a if p in b) or "none"


def _keep_closed(vault: _Vault, rel: str, text: str, before: Sequence[Label]) -> str:
    """``text`` at ``rel`` with its privacy fields narrowed until no reader sees more than all of ``before`` let them,
    or refused."""

    def label(t: str) -> Label:
        return classify(rel, decode_head(t.encode("utf-8")), vault.policy)

    def put(name: str, value: Any) -> str:
        return _plainly(text, lambda t: _set_field(rel, t, name, value))

    if any(b.visibility == "private" for b in before) and label(text).visibility != "private":
        text = put("visibility", "private")
    limits = [set(b.delegate_scope) for b in before if b.delegate_scope is not None]
    if limits and len(before) > 1:
        text = put("delegate_scope", sorted(set.intersection(*limits)))
    if any(undo._opens(b, label(text)) for b in before):
        scope: FederationScope = "org"
        for b in before:
            scope = _shared_by(scope, b.federation_scope_declared)
        text = put("federation_scope", list(scope) if isinstance(scope, tuple) else scope)
    if any(undo._opens(b, label(text)) for b in before):
        text = put("federation_scope", "none")
    after = label(text)
    if any(undo._opens(b, after) for b in before):
        why = (
            f"{rel} would leave this Mac, and the text it takes in must not; merge the other way round"
            if any(b.local_only for b in before) and not after.local_only
            else f"{rel} would be readable by more people than now; change its privacy by hand first"
        )
        raise Refused("would_open_up", why, [rel])
    return text


# ----- changing the links ------------------------------------------------------------------------


@dataclass(frozen=True)
class _To:
    """What the links to ``old`` become."""

    old: str
    new: str
    old_name: str
    new_name: str
    index: NameIndex  # the vault's names after the change

    @property
    def stems(self) -> tuple[str, str]:
        return posixpath.basename(self.old)[:-3], posixpath.basename(self.new)[:-3]


def _new_target(to: _To, target: str) -> str:
    """``target`` for the note's new name, spelled in the same way; an alias stays, the note still answers to it."""
    old_stem, new_stem = to.stems
    suffix = ".md" if target.lower().endswith(".md") else ""
    bare = target[:-3] if suffix else target
    folder, slash, last = bare.rpartition("/")
    if slash and last.casefold() == old_stem.casefold():
        if posixpath.dirname(to.old) == posixpath.dirname(to.new):
            wanted = f"{folder}/{new_stem}"
        else:
            wanted = to.new[:-3] if bare.startswith(KB) else to.new[len(KB) : -3]
    elif not slash and target == to.old_name:
        wanted = to.new_name
    elif not slash and bare.casefold() == old_stem.casefold():
        wanted = new_stem
    else:
        wanted = bare
    for spelling in (wanted, to.new[len(KB) : -3], to.new[:-3]):
        if to.index.one(spelling) == to.new:
            return spelling + suffix
    raise Refused("links_change", f"no link can name {to.new} for sure: other notes answer to all its names", [to.new])


def _new_link(to: _To, inner: str, target: str) -> str:
    """The inside of ``[[...]]`` for the new name: the heading stays, and so does a display text of the owner's own."""
    bar = re.search(r"\\?\|", inner)
    left, shown = (inner[: bar.start()], inner[bar.end() :]) if bar else (inner, "")
    name, mark, heading = left.partition("#")
    lead = name[: len(name) - len(name.lstrip())]
    tail = name[len(name.rstrip()) :]
    if shown.strip() == to.old_name:
        shown = shown.replace(to.old_name, to.new_name)
    elif shown.strip() == to.stems[0]:
        shown = shown.replace(*to.stems)
    return f"{lead}{_new_target(to, target)}{tail}{mark}{heading}{bar.group(0) if bar else ''}{shown}"


def _new_path(to: _To, rel: str, raw: str) -> str:
    if raw.startswith("/"):
        path = "/" + to.new
    else:
        path = posixpath.relpath(to.new, posixpath.dirname(rel) or ".")
        path = "./" + path if raw.startswith("./") else path
    return quote(path, safe="/()'!,&=+@~;") if "%" in raw or " " in path else path


def _yaml_scalar(value: str) -> str:
    line = str(yaml.safe_dump([value], allow_unicode=True, width=1 << 20, default_flow_style=True))
    return line.strip()[1:-1]


def _reworded(to: _To, rel: str, text: str, use: Use) -> str:
    """What the ``use`` in ``text`` says for the new name."""
    was = text[use.start : use.end]
    if use.kind == "link":
        return _new_link(to, was, use.target)
    if use.kind == "path":
        return _new_path(to, rel, was)
    if use.kind == "marker":
        return to.stems[1]
    return _yaml_scalar(_new_target(to, use.target))


def _rewrite(to: _To, rel: str, text: str, found: Sequence[Use]) -> str:
    """``text`` with each certain use changed. In the frontmatter the result must read back with only the names
    changed, else the file is refused."""
    end = frontmatter_end(text)
    try:
        before = _strings(_properties(text)) if end else []
    except (yaml.YAMLError, ValueError, TypeError) as e:
        raise Refused(
            "unreadable", f"{rel}: its properties can't be read; fix the block at its top first", [rel]
        ) from e
    want = Counter(before)
    for use in sorted((u for u in found if u.certain), key=lambda u: -u.start):
        new = _reworded(to, rel, text, use)
        if use.kind == "link" and use.start < end and "'" in new and _in_single_quotes(text, use.start):
            new = new.replace("'", "''")
        text = text[: use.start] + new + text[use.end :]
    if end:
        try:
            after = Counter(_strings(_properties(text)))
        except (yaml.YAMLError, ValueError, TypeError):
            after = None
        if after is None or sum(after.values()) != sum(want.values()):
            raise Refused(
                "unreadable", f"{rel}: the new name doesn't fit its properties; change that link by hand", [rel]
            )
    return text


def _in_single_quotes(text: str, at: int) -> bool:
    line = text[text.rfind("\n", 0, at) + 1 : at]
    return line.replace("''", "").count("'") % 2 == 1 and '"' not in line


def _strings(value: Any) -> list[str]:
    """Every scalar in a parsed block, keys included."""
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (str(k), *_strings(v))]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [str(value)]


def _rebased(root: Path, rel: str, new_rel: str, text: str) -> str:
    """The Markdown links of a note that moves to another folder, still pointing where they did."""
    old_dir, new_dir = posixpath.dirname(rel), posixpath.dirname(new_rel)
    if old_dir == new_dir:
        return text
    for start, end, raw, path in sorted(file_links(rel, text), reverse=True):
        if not raw.startswith("/") and os.path.lexists(root / path):
            new = posixpath.relpath(path, new_dir)
            text = text[:start] + (quote(new, safe="/()'!,&=+@~;") if "%" in raw or " " in new else new) + text[end:]
    return text


# ----- working it out ----------------------------------------------------------------------------


def _engine_file(rel: str) -> bool:
    return rel in BRAIN_FILES or is_overlay_path(rel) or rel.startswith(_ENGINE_FOLDERS)


def _saved(root: Path) -> set[str]:
    """The files in the vault's history and index."""
    raw = actions._git_bytes(root, "ls-files", "-z", "--cached")
    if raw is None:
        raise RepoSyncError("git_unreadable", "refused: the vault's history can't be read right now")
    return {p for p in os.fsdecode(raw).split("\0") if p}


def _work_out(vault: _Vault, change: Change, build: Callable[[str, str | None], str], after: NameIndex) -> None:
    """Fill ``change``: ``build(text of the old note, text of the note it goes into)`` makes the resulting note from
    both texts with their links already changed; ``after`` is the vault's names once it is done."""
    to = _To(change.old, change.new, change.old_name, change.new_name, after)
    saved = _saved(vault.root)
    ends = {change.old, change.new} if change.verb == "merge" else {change.old}
    new_texts: dict[str, str | None] = {}
    left: dict[str, str] = {}
    code = 0
    for rel, text in vault.texts.items():
        found = uses(vault.index, rel, text, change.old)
        code += in_code(vault.index, text, change.old)
        change.unclear += [(rel, u.line) for u in found if not u.certain]
        found = [u for u in found if u.certain]
        if not found and rel not in ends:
            continue
        if rel not in ends and _engine_file(rel):
            left[rel] = "one of Scout's own instruction files; change it by hand"
        elif rel not in ends and rel not in saved:
            left[rel] = "it isn't in the vault's history, so this couldn't be undone there"
        else:
            new_texts[rel] = _rewrite(to, rel, text, found)
            # A link by an alias the note keeps stays as it is written.
            change.links += sum(_reworded(to, rel, text, u) != text[u.start : u.end] for u in found)
    text = build(new_texts[change.old] or "", new_texts.get(change.new) if change.new != change.old else None)
    sources = [vault.labels[rel] for rel in sorted(ends)]
    text = _keep_closed(vault, change.new, text, sources)
    if change.old != change.new:
        new_texts[change.old] = None
    new_texts[change.new] = text
    if not ends <= saved:
        rows = sorted(ends - saved)
        raise Refused("unsaved_edits", f"not in the vault's history yet: {', '.join(rows)}; save it first", rows)

    for rel, new in sorted(new_texts.items()):
        was = vault.states.get(rel, actions._ABSENT)
        data = None if new is None else new.encode("utf-8")
        if was[0] == "file" and data == was[1]:
            continue
        mode = was[2] if was[0] == "file" else vault.states[change.old][2]
        change.ops.append(_Op(rel, data, mode, expect=was))
    if not change.ops:
        raise Refused("nothing_to_do", "nothing would change")
    if ignored := undo.ignored(vault.root, change.ops):
        raise Refused(
            "ignored",
            f"{', '.join(ignored)}: the vault's .gitignore covers this file, so it couldn't be saved; "
            "pick another name or change .gitignore",
            ignored,
        )
    _check_saved(vault, [op.path for op in change.ops])
    _check_links(vault, change, new_texts, left)
    _check_shared(vault, change, new_texts)
    _describe(vault, change)

    if change.verb == "merge":
        there = headings(vault.texts[change.new])
        for rel, note in vault.texts.items():
            at = sorted(n for n, heading in heading_links(vault.index, rel, note, change.old) if heading in there)
            change.headings += [(rel, n) for n in at]
    names = [change.old_name] if change.old_name != change.new_name else []
    pattern = name_pattern(names)
    for rel in sorted({*vault.texts, change.new}):
        body = new_texts.get(rel, vault.texts.get(rel))
        if pattern is None or body is None:
            continue
        at = mentions(pattern, body)
        if rel == change.new:  # its own aliases, and the heading of what was merged in, name it on purpose
            top = body.count("\n", 0, frontmatter_end(body))
            at = [n for n in at if n > top and not body.split("\n")[n - 1].startswith("#")]
        if at:
            change.mentions.append((rel, len(at)))
    change.skipped = sorted({**left, **_other_files(vault, change)}.items())
    if code:
        change.notices.append(f"{count(code, 'link')} in code left as written: they are examples, not links")
    head = _title(text)
    if change.verb == "rename" and head and head[2] != change.new_name:
        change.notices.append(f"Its heading stays as it is: {head[2]}")
    if _keeps_properties(vault, change, text):
        change.notices.append(
            "Properties that differ stay as text at the end of the note, and links in them stop working"
        )
    change.labels = sources


def _check_saved(vault: _Vault, paths: Sequence[str]) -> None:
    dirty = undo._dirty(vault.root, paths)
    if dirty is None:
        raise RepoSyncError("git_unreadable", "refused: git can't say which notes have unsaved edits")
    rows = sorted(dirty)
    if rows:
        shown = ", ".join(rows[:SHOWN]) + (f" and {len(rows) - SHOWN} more" if len(rows) > SHOWN else "")
        raise Refused("unsaved_edits", f"edits not saved to the vault's history yet in {shown}; save them first", rows)


def _keeps_properties(vault: _Vault, change: Change, text: str) -> bool:
    """Whether this merge put a block of kept properties at the end of the note, not only an earlier one."""
    if change.verb != "merge":
        return False
    earlier = vault.texts[change.old].count(_KEPT_PROPERTIES) + vault.texts[change.new].count(_KEPT_PROPERTIES)
    return text.count(_KEPT_PROPERTIES) > earlier


def _check_links(vault: _Vault, change: Change, new_texts: Mapping[str, str | None], left: Mapping[str, str]) -> None:
    """Refuse unless every link that reached a note for sure still reaches it, ``old``'s now reaching ``new``."""
    final = dict(vault.texts)
    for rel, text in new_texts.items():
        if text is None:
            del final[rel]
        else:
            final[rel] = text
    after = NameIndex.of(final)

    def reached(index: NameIndex, text: str) -> Counter[str]:
        return Counter(rel for _s, _e, target in links(text) if (rel := index.one(target)) is not None)

    def moved(found: Counter[str]) -> Counter[str]:
        if change.old != change.new and change.old in found:
            found[change.new] += found.pop(change.old)
        return found

    for rel, text in vault.texts.items():
        if rel == change.old and change.verb == "merge":
            continue  # its text is in the kept note: counted there
        was = moved(reached(vault.index, text))
        if rel == change.new and change.verb == "merge":
            # A property kept as an example below the text isn't a link any more, but nothing it said is lost. One
            # both notes had is there once.
            away = vault.texts[change.old]
            mine, theirs = frontmatter_end(text), frontmatter_end(away)
            was = moved(reached(vault.index, text[mine:])) + moved(reached(vault.index, away[theirs:]))
            was += moved(reached(vault.index, text[:mine])) | moved(reached(vault.index, away[:theirs]))
            if _keeps_properties(vault, change, final[rel]):
                was -= moved(reached(vault.index, final[rel].rpartition(_KEPT_PROPERTIES)[2].replace("`", "")))
        lost = was - reached(after, final[change.new if rel == change.old else rel])
        if lost and rel not in left:
            what = ", ".join(sorted(lost)[:SHOWN])
            raise Refused(
                "links_change", f"{rel}: links to {what} would point somewhere else; change them first", [rel]
            )


def _check_shared(vault: _Vault, change: Change, new_texts: Mapping[str, str | None]) -> None:
    """Refuse when a shared note's changed line would name the private result: the save would be blocked."""
    from scout.kb.outbound import find_mentions, note_from_text, terms_of

    text = new_texts[change.new] or ""
    if classify(change.new, decode_head(text.encode("utf-8")), vault.policy).visibility != "private":
        return
    terms = terms_of([note_from_text(change.new, text)])
    rows = []
    for rel, new in new_texts.items():
        if new is None or rel == change.new or not vault.labels[rel].shared_file:
            continue
        old_lines = set(vault.texts[rel].split("\n"))
        lines = new.split("\n")
        if any(lines[n - 1] not in old_lines for n in find_mentions(new, terms, allow_markers=True)):
            rows.append(rel)
    if rows:
        raise Refused(
            "shared_mention",
            f"{change.new} is private, or would be, and these shared notes link to it: {', '.join(sorted(rows))}; "
            "take the links out first",
            sorted(rows),
        )


def _describe(vault: _Vault, change: Change) -> None:
    for op in change.ops:
        if op.path == change.old and change.old != change.new:
            if change.verb == "merge":
                change.files.append(undo._file("removed", op.path, op.expect[1], b"", None))
            continue
        moved = op.path == change.new and op.expect[0] == "absent"
        was = vault.states[change.old][1] if moved else op.expect[1]
        change.files.append(
            undo._file("moved" if moved else "edited", op.path, was, op.data or b"", change.old if moved else None)
        )
    text = next((op.data for op in change.ops if op.path == change.new and op.data is not None), None)
    if text is None:
        return
    before = [vault.labels[r] for r in {change.old, change.new} if r in vault.labels]
    after = classify(change.new, decode_head(text), vault.policy)
    if after.visibility == "private" and any(b.visibility != "private" for b in before):
        change.notices.append(f"{change.new} becomes private, because one of the notes is")
    if any(b.federation_scope not in ("none", after.federation_scope) for b in before):
        change.notices.append(f"{change.new} is then shared with fewer people than a note it comes from")
    try:
        from scout.kb.lint_config import load_lint_config

        budget = load_lint_config(vault.root).budget_for(change.new)
    except Exception:  # noqa: BLE001 - only a hint
        budget = None
    if budget and len(text) > budget and change.verb == "merge":
        change.notices.append(
            f"The merged note is {len(text) // 1024 + 1} KB, over its {budget // 1024} KB budget; tidy it afterwards"
        )


def _other_files(vault: _Vault, change: Change) -> dict[str, str]:
    """Files that aren't notes, or don't read as text, and hold the old path: a setting, a table, a canvas."""
    if change.old == change.new:
        return {}
    needles = [change.old.encode(), change.old[len(KB) : -3].encode()]
    out = {}
    for rel in vault.labels:
        if rel in vault.texts or rel.startswith("."):
            continue
        path = vault.root / rel
        try:
            if path.is_symlink() or path.stat().st_size > MAX_OTHER_BYTES:
                continue
            data = path.read_bytes()
        except OSError:
            continue
        if any(n in data for n in needles):
            out[rel] = "it holds the old path; look at it by hand"
    return out


# ----- the two commands --------------------------------------------------------------------------


def _open(root: Path, reader: str) -> _Vault:
    if reader not in FULL_READERS:
        raise RepoSyncError("not_the_owner", f"refused: {reader} doesn't rename or merge notes")
    root = root.resolve()
    if not actions._at_top(root):
        raise RepoSyncError("git_unreadable", f"refused: {root} isn't the top folder of a git repository")
    return _read_vault(root, reader)


def plan_rename(root: Path, note: str, name: str, *, reader: str = "owner") -> Change:
    """The rename of ``note`` to ``name`` as the vault is now. Writes nothing."""
    vault = _open(root, reader)
    old = _find(vault, note)
    _movable(vault, old)
    new_name = _clean_name(name)
    old_name, old_stem = _display(vault, old), vault.index.notes[old].stem
    if new_name == old_name:
        raise Refused("nothing_to_do", f"{old} already has that name")
    stem = _new_stem(old_stem, old_name, new_name)
    # Only the letter case differs: the same file on a Mac's disk, so the file keeps its name.
    new = old if stem.casefold() == old_stem.casefold() else f"{posixpath.dirname(old)}/{stem}.md"
    others = (vault.index.owners(new_name) | vault.index.owners(stem)) - {old}
    if others:
        rows = sorted(others)
        raise Refused(
            "taken",
            f"{', '.join(rows[:SHOWN])} already answers to that name. If both are the same, merge them: "
            "scoutctl kb merge. If not, pick a name that tells them apart",
            rows,
        )
    if new != old and _exists(vault.root, new):
        raise Refused("taken", f"{new} is already there", [new])

    def build(text: str, _into: str | None) -> str:
        stem_now = posixpath.basename(new)[:-3]
        return _plainly(text, lambda t: _renamed(old, t, old_name, old_stem, new_name, stem_now))

    after = vault.index.without(old)
    after.add(names_of(new, build(vault.texts[old], None)))
    change = Change("rename", old, new, old_name, new_name)
    _work_out(vault, change, build, after)
    return change


def _exists(root: Path, rel: str) -> bool:
    """Whether a file is at ``rel`` in any letter case, as a Mac's disk compares names."""
    path = root / rel
    try:
        names = os.listdir(path.parent)
    except OSError:
        return os.path.lexists(path)
    want = unicodedata.normalize("NFC", path.name).casefold()
    return any(unicodedata.normalize("NFC", n).casefold() == want for n in names)


def plan_merge(root: Path, note: str, into: str, *, reader: str = "owner") -> Change:
    """The merge of ``note`` into ``into`` as the vault is now. Writes nothing."""
    vault = _open(root, reader)
    old, new = _find(vault, note), _find(vault, into)
    if old == new:
        raise Refused("same_note", f"both names are {old}", [old])
    _movable(vault, old)
    _movable(vault, new, stays=True)
    kinds = [_properties(vault.texts[r]).get("type") for r in (old, new)]
    if all(kinds) and kinds[0] != kinds[1]:
        raise Refused(
            "different_kinds",
            f"{old} is a {kinds[0]} and {new} a {kinds[1]}; give both the same type first",
            [old, new],
        )
    old_name, new_name = _display(vault, old), _display(vault, new)
    names, kept = vault.index.notes[old], vault.index.notes[new]
    own = [new_name, kept.stem, *kept.paths]

    def build(text: str, into_text: str | None) -> str:
        away = _rebased(vault.root, old, new, text.removeprefix(_BOM).replace("\r\n", "\n"))

        def join(mine: str) -> str:
            joined = _joined(new, old, away, mine, old_name, own)
            return _with_aliases(new, joined, [old_name, names.stem, *names.declared], [new_name, kept.stem])

        return _plainly(into_text or "", join)

    after = vault.index.without(old).without(new)
    after.add(names_of(new, build(vault.texts[old], vault.texts[new])))
    change = Change("merge", old, new, old_name, new_name)
    _work_out(vault, change, build, after)
    return change


def _message(change: Change) -> str:
    """The save's message. It names no note, as the subject may be shown where the note may not."""
    others = len([f for f in change.files if f.path not in (change.old, change.new)])
    what = "renamed a note" if change.verb == "rename" else "merged two notes"
    tail = f" and changed links in {count(others, 'other file')}" if others else ""
    return f"scout: {what}{tail}\n\n{undo.JOINT_TRAILER}: {change.verb}"


def _commit(vault: Path, message: str, paths: list[str]) -> str:
    """Through the vault's own script. A long line or a note over its budget isn't this change's to fix: that finding
    is logged and let through. A privacy finding still stops the save."""
    from scout.action_items import retitle

    try:
        return retitle.git_safe_commit(
            vault, message, paths, lint_override="a rename or merge of notes keeps every line"
        )
    except (retitle.RetitleError, OSError) as e:
        raise RepoSyncError("commit_failed", f"refused: no commit landed ({e})") from e


def apply(
    root: Path,
    plan: Callable[[], Change],
    *,
    shown: Change | None = None,
    env: Mapping[str, str] | None = None,
    commit: da.Committer | None = None,
) -> Change:
    """Work ``plan`` out again under the vault's session lock, write it and commit it as one save. Owner only.
    ``shown``: the preview the owner said yes to; when the files changed so that something else would be written, it is
    refused."""
    from scout.repo_research import _git_busy

    headless_gate(os.environ if env is None else env, "Renaming or merging notes")
    root = root.resolve()
    with da._session(root, "renaming or merging notes"):
        if _git_busy(root):
            raise RepoSyncError(
                "git_busy",
                "refused: the vault is on no branch, or in the middle of a merge, rebase, cherry-pick or revert; "
                "finish that first. Nothing was changed",
            )
        change = plan()
        if shown is not None and change.ops != shown.ops:
            raise Refused(
                "changed_since", "the notes changed after the preview. Nothing was written; run it again to see it anew"
            )
        actions._sweep(root, [op.path for op in change.ops], now=dt.datetime.now(dt.UTC))
        change.commit = undo.commit_ops(root, change.ops, _message(change), commit or _commit)
    return change
