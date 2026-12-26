"""Links between a folder of someone's own notes, read as Obsidian reads them and rewritten for their copies.

``scoutctl kb import`` (:mod:`scout.kb.import_notes`) copies a folder's notes into the vault under new paths, so a
link that named a note by its file name, or by its path in the old folder, must name the copy instead. Every link to
a file that comes in is written with the copy's full vault path, never its bare name: a bare name could mean one of
Scout's own notes. What a reader sees stays the same, as the link's display text.

A link that names nothing that comes in is left exactly as it was, as is anything in a code block or inline code.
"""

from __future__ import annotations

import posixpath
import re
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, unquote

from scout.kb.wikilinks import FENCE_RE, INLINE_CODE_RE

_LINK = re.compile(
    r"(?P<bang>!?)(?:"
    r"\[\[(?P<wiki>[^\[\]\n]+?)\]\]"
    r"|\[(?P<text>(?:\\.|[^\[\]\\\n])*)\]\((?P<dest><[^<>\n]+>|(?:[^()\s<>]|\([^()\s]*\))+)(?P<title>\s+\"[^\"\n]*\")?\)"
    r")"
)
_REFERENCE = re.compile(r"^(?P<lead> {0,3}\[[^\[\]\n]+\]:\s+)(?P<dest><[^<>\n]+>|\S+)(?P<rest>.*)$")
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def fold(path: str) -> str:
    """``path`` as links and case-ignoring disks compare it: composed, any letter case."""
    return unicodedata.normalize("NFC", path).casefold()


class Folder:
    """The files of the folder being imported, found the way Obsidian finds a link's file.

    ``names`` maps a name a note's own properties give it (a title, an alias) to the note: the last resort, since
    Scout's own notes may be linked that way.
    """

    def __init__(self, files: Iterable[str], names: Mapping[str, str] | None = None) -> None:
        self._exact: dict[str, str] = {}
        self._tails: dict[str, list[str]] = {}
        for rel in sorted(files):
            folded = fold(rel)
            self._exact.setdefault(folded, rel)
            parts = folded.split("/")
            for i in range(len(parts)):
                self._tails.setdefault("/".join(parts[i:]), []).append(rel)
        self._names = {fold(name): rel for name, rel in sorted((names or {}).items(), reverse=True)}

    def find(self, target: str, source: str) -> str | None:
        """The file a link to ``target`` in the note ``source`` opens, else None."""
        target = target.strip().replace("\\", "/")
        if not target or _SCHEME.match(target):
            return None
        here = posixpath.dirname(source)
        rooted = target.lstrip("/")
        for name in (f"{rooted}.md", rooted):  # `[[v1.2]]` is v1.2.md before it is a file named v1.2
            if not target.startswith("/"):
                near = posixpath.normpath(posixpath.join(here, name))
                if target.startswith(("./", "../")):
                    if found := self._exact.get(fold(near)):
                        return found
                    continue
            else:
                near = name
            if found := self._exact.get(fold(name)) or self._exact.get(fold(near)):
                return found
            if tails := self._tails.get(fold(name)):
                # Several notes with one name: the one beside the link, else the one nearest the folder's top.
                return min(tails, key=lambda r: (posixpath.dirname(r) != here, r.count("/"), r))
        return self._names.get(fold(rooted))


@dataclass
class Rewritten:
    text: str
    to: set[str] = field(default_factory=set)  # the files its links reach, by path in the imported folder
    missing: int = 0  # links to a file that isn't coming in (or isn't there)


# A file of the imported folder -> its copy's vault path, or None when it isn't coming in.
Landing = Callable[[str], str | None]


def rewrite(text: str, source: str, copy: str, folder: Folder, landing: Landing) -> Rewritten:
    """``text`` of the note ``source``, its links pointing at the copies. ``copy`` is this note's own copy."""
    out = Rewritten("")
    fence = ""
    lines: list[str] = []
    for line in text.split("\n"):
        if mark := FENCE_RE.match(line):
            fence = mark.group(1) if not fence else ("" if mark.group(1) == fence else fence)
        elif not fence:
            line = _line(line, source, copy, folder, landing, out)
        lines.append(line)
    out.text = "\n".join(lines)
    return out


def rewrite_values(value: Any, source: str, copy: str, folder: Folder, landing: Landing, out: Rewritten) -> Any:
    """The same for the links inside a note's properties (``up: "[[Trips]]"``), whatever lists and maps hold them."""
    if isinstance(value, str):
        return _links(value, False, source, copy, folder, landing, out)
    if isinstance(value, list):
        return [rewrite_values(v, source, copy, folder, landing, out) for v in value]
    if isinstance(value, dict):
        return {k: rewrite_values(v, source, copy, folder, landing, out) for k, v in value.items()}
    return value


def _line(line: str, source: str, copy: str, folder: Folder, landing: Landing, out: Rewritten) -> str:
    if ref := _REFERENCE.match(line):
        dest = _dest(ref["dest"], source, copy, folder, landing, out)
        return line if dest is None else f"{ref['lead']}{dest}{ref['rest']}"
    table = line.lstrip().startswith("|")
    done, at = [], 0
    for code in INLINE_CODE_RE.finditer(line):
        done += [_links(line[at : code.start()], table, source, copy, folder, landing, out), code.group()]
        at = code.end()
    return "".join(done) + _links(line[at:], table, source, copy, folder, landing, out)


def _links(
    text: str, table: bool, source: str, copy: str, folder: Folder, landing: Landing, out: Rewritten
) -> str:  # fmt: skip
    def one(m: re.Match[str]) -> str:
        if m["wiki"] is not None:
            return _wikilink(m, table, source, folder, landing, out)
        dest = _dest(m["dest"], source, copy, folder, landing, out)
        if dest is None:
            return m.group()
        path, _, anchor = dest.partition("#")
        label = m["text"]
        if not m["bang"] and path.lower().endswith(".md") and label and not re.search(r"[\\|]", label):
            # A link to a note becomes a wikilink: those are the links Scout follows between notes.
            target = posixpath.normpath(posixpath.join(posixpath.dirname(copy), unquote(path)))
            shown = f"{target[:-3]}#{unquote(anchor)}" if anchor else target[:-3]
            return f"[[{shown}{chr(92) if table else ''}|{label}]]"
        return f"{m['bang']}[{label}]({dest}{m['title'] or ''})"

    return _LINK.sub(one, text)


def _reach(target: str, source: str, folder: Folder, landing: Landing, out: Rewritten) -> str | None:
    found = folder.find(target, source)
    lands = landing(found) if found is not None else None
    if found is None or lands is None:
        out.missing += 1
        return None
    out.to.add(found)
    return lands


def _wikilink(
    m: re.Match[str], table: bool, source: str, folder: Folder, landing: Landing, out: Rewritten
) -> str:  # fmt: skip
    inner = m["wiki"]
    bar = "\\|" if table or "\\|" in inner else "|"
    named, piped, shown = inner.replace("\\|", "|").partition("|")
    target, hashed, anchor = named.partition("#")
    if not target.strip():  # `[[#Heading]]`: this same note
        return m.group()
    lands = _reach(target, source, folder, landing, out)
    if lands is None:
        return m.group()
    path = lands[:-3] if lands.lower().endswith(".md") else lands
    if not piped and not m["bang"]:  # an embed's text would be a size, so it gets none
        shown = target.strip() + (f" > {anchor.replace('#', ' > ')}" if anchor else "")
        piped = "|"
    return f"{m['bang']}[[{path}{hashed}{anchor}{bar if piped else ''}{shown}]]"


def _dest(raw: str, source: str, copy: str, folder: Folder, landing: Landing, out: Rewritten) -> str | None:
    """A Markdown link's destination, as a path from the copy's own folder; None to leave the link as it is."""
    path, hashed, anchor = raw.strip("<>").partition("#")
    if not path or _SCHEME.match(path) or path.startswith("//"):
        return None
    lands = _reach(unquote(path), source, folder, landing, out)
    if lands is None:
        return None
    return quote(posixpath.relpath(lands, posixpath.dirname(copy)), safe="/!$&'*+,;=:@~") + hashed + anchor
