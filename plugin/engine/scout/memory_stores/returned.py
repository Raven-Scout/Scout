"""``scoutctl memory import``: what an agent wrote in its own files, as proposals the owner reviews.

Scout never reads an agent's files as notes. Each piece of text becomes an ``observation`` in the inbox the owner
already reviews (``scoutctl inbox review``, and the app's review list), under the same strict text rules as one the
agent proposed itself (:mod:`scout.delegate_proposals`). No run reads it there, and nothing but the owner's accept
puts it in the vault, as a private note no agent sees.

**What is read.** Markdown (and, in a plain folder, ``.txt``) files anywhere in the bound folder but Scout's own
``scout/``: no dot files, no link followed, nothing over :data:`MAX_FILE`. In a Letta repository its ``skills/`` and
``MEMORY.md`` indexes are left out too: they are the agent's instructions and tables of contents.

**A piece** is a whole file without its frontmatter. When that is too long or breaks a rule, it is each section under a
heading instead, so one web address costs one section. A section that still breaks a rule is refused and named by file
and line. Text is never repaired: what the owner accepts is what the agent wrote.

**Once each.** The signed ledger keeps a digest of every piece that became a proposal, so text already decided on
isn't asked about again. Text the agent's own view of the vault holds is Scout's, come back, and is left out. When a
file changes, a proposal its old text made that still waits is withdrawn, so only the latest waits.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import hashlib
import os
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout import delegate_inbox as di
from scout import delegate_mirror as dm
from scout import delegate_proposals as dp
from scout.delegate_review import shown
from scout.memory_stores import state
from scout.memory_stores.folder import ROOT
from scout.memory_stores.letta import INDEX
from scout.memory_stores.store import Binding, StoreError
from scout.memory_stores.sync import _view, store_for
from scout.repo_sync import RepoSyncError, headless_gate
from scout.safe_write import UnsafeFileError, nofollow_dir, open_read

MAX_FILE = 256 * 1024
MAX_FILES = 2000  # files looked at in one import
MAX_DEPTH = 12
MAX_PER_IMPORT = dp.MAX_PER_PULL  # proposals made in one import, as in one pull of an inbox; the rest wait
TEXT_LIMIT = 4000  # an observation's text
_HEADING = re.compile(r"^ {0,3}#{1,6}(?:\s|$)")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


@dataclass
class Returned:
    name: str
    delegate: str
    dry_run: bool = False
    files: int = 0
    proposed: list[str] = field(default_factory=list)  # the new proposals' ids; empty in a dry run
    new: int = 0
    known: int = 0  # proposed before, whatever the owner decided
    already_there: int = 0  # the vault's own text
    withdrawn: int = 0
    waiting: int = 0  # over the cap: for the next import
    refused: list[dict[str, Any]] = field(default_factory=list)  # {"file", "line", "why"}
    skipped: dict[str, str] = field(default_factory=dict)  # files not read, and why

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _names(binding: Binding, under: str) -> Iterator[str | tuple[str, str]]:
    """The files to read, in order, or ``(path, why)`` for one that can't be."""
    letta = binding.kind == "letta"
    endings = (".md",) if letta else (".md", ".txt")

    def walk(parts: list[str]) -> Iterator[str | tuple[str, str]]:
        here = "/".join(parts)
        if len(parts) > MAX_DEPTH:
            yield here, "too many folders deep"
            return
        try:
            with nofollow_dir(binding.folder, parts) as fd:
                names = [] if fd is None else sorted((e.name, e.is_dir(follow_symlinks=False)) for e in os.scandir(fd))
        except UnsafeFileError as e:
            yield here, e.why
            return
        except OSError as e:
            yield here, f"can't be opened ({e.strerror})"
            return
        for name, folder in names:
            if name.startswith(".") or (not parts and (name == ROOT or (letta and name == "skills"))):
                continue
            if folder:
                yield from walk([*parts, name])
            elif name.lower().endswith(endings) and not (letta and name == INDEX):
                yield "/".join([*parts, name])

    yield from walk([p for p in under.split("/") if p])


def _read(folder: str, rel: str) -> str:
    """The file's text, or ``ValueError`` saying why not."""
    *parts, name = rel.split("/")
    try:
        with nofollow_dir(folder, parts) as fd:
            if fd is None:
                raise ValueError("gone")
            with open_read(name, dir_fd=fd) as fh:
                data: bytes = fh.read(MAX_FILE + 1)
    except UnsafeFileError as e:
        raise ValueError(e.why) from e
    except OSError as e:
        raise ValueError(f"can't be read ({e.strerror})") from e
    if len(data) > MAX_FILE:
        raise ValueError(f"larger than {MAX_FILE // 1024} KB")
    try:
        return data.decode("utf-8").replace("\r\n", "\n")
    except UnicodeDecodeError as e:
        raise ValueError("not UTF-8 text") from e


def _body(text: str) -> tuple[int, str]:
    """``text`` without its frontmatter, and the line it starts on (from 1)."""
    from scout.kb.frontmatter import frontmatter_block

    lines = text.split("\n")
    block = frontmatter_block(lines)
    start = 0 if block is None else len(block) + 2
    return start + 1, "\n".join(lines[start:])


def _sections(line: int, body: str) -> Iterator[tuple[int, str]]:
    """``body`` cut before each heading that isn't in a code block, with the line each section starts on."""
    begun, held, fence = line, list[str](), ""
    for n, raw in enumerate(body.split("\n"), line):
        mark = _FENCE.match(raw)
        if fence:
            if mark and mark[1].startswith(fence) and not raw.strip().strip(fence[0]):
                fence = ""
        elif mark:
            fence = mark[1]
        elif _HEADING.match(raw) and held:
            yield begun, "\n".join(held)
            begun, held = n, []
        held.append(raw)
    yield begun, "\n".join(held)


def _squeezed(text: str) -> str:
    return " ".join(text.split())


def _digest(rel: str, text: str) -> str:
    """What the ledger knows a piece by: the same words in another file are another piece."""
    return hashlib.sha256(f"{rel}\0{_squeezed(text)}".encode("utf-8", "surrogatepass")).hexdigest()


def _proposal(binding: Binding, rel: str, text: str, when: dt.datetime) -> dp.Proposal:
    source = f"memory store {binding.name}: {rel}"
    return dp.make(binding.delegate, "observation", {"text": text.strip(), "source": source}, now=when)


def _pieces(binding: Binding, rel: str, text: str, when: dt.datetime) -> Iterator[tuple[int, str, dp.Proposal | str]]:
    """``(line, text, the proposal or why it can't be one)`` for each piece of the file."""
    line, body = _body(text)
    if not body.strip():
        return
    try:
        yield line, body, _proposal(binding, rel, body, when)
        return
    except dp.ProposalError:
        pass
    for at, section in _sections(line, body):
        if not section.strip():
            continue
        if len(section.strip()) > TEXT_LIMIT:
            yield at, section, f"longer than {TEXT_LIMIT} characters with no heading to cut it at"
            continue
        try:
            yield at, section, _proposal(binding, rel, section, when)
        except dp.ProposalError as e:
            yield at, section, str(e).removeprefix("bad_field: ")


def _under(path: str | None) -> str:
    parts = [p for p in (path or "").split("/") if p and p != "."]
    if ".." in parts or (path or "").startswith("/"):
        raise RepoSyncError("bad_arguments", "refused: --path is a folder inside the store's folder, such as notes")
    if parts and parts[0] == ROOT:
        raise RepoSyncError("bad_arguments", f"refused: {ROOT}/ holds Scout's own copies, not the agent's notes")
    return "/".join(parts)


def bring_back(
    vault: Path,
    name: str,
    *,
    path: str | None = None,
    dry_run: bool = False,
    now: dt.datetime | None = None,
    env: Mapping[str, str] | None = None,
) -> Returned:
    """Propose what the agent wrote in its own files since the last time. ``path`` reads one folder of them only."""
    headless_gate(os.environ if env is None else env, "scoutctl memory import")
    vault = vault.resolve()
    under = _under(path)
    when = now or dt.datetime.now(dt.UTC)
    with state.locked(vault):
        st = state.load(vault, name)
        binding = st.binding
        result = Returned(name=name, delegate=binding.delegate, dry_run=dry_run)
        # Reading needs no opt-in for a remote; only sending does.
        store_for(binding).check(dataclasses.replace(binding, hosted=True), dm._vault_mark(vault))
        seen = _view(vault, binding.delegate)
        if seen is None:
            raise RepoSyncError(
                "delegate_not_listed",
                f"refused: {binding.delegate} is no longer listed under privacy.delegates, so nothing it wrote is read",
            )
        if under and not (Path(binding.folder) / under).is_dir():
            raise StoreError("bad_folder", f"refused: there is no folder {under} in {binding.folder}")
        ours = "\0".join(
            _squeezed((seen.root / rel).read_bytes().decode("utf-8", "replace"))
            for rel in seen.paths
            if rel.lower().endswith(".md")
        )
        new: dict[str, tuple[str, dp.Proposal]] = {}
        stale: set[str] = set()
        for entry in _names(binding, under):
            if isinstance(entry, tuple):
                result.skipped[shown(entry[0]) or "."] = entry[1]
                continue
            if result.files >= MAX_FILES:
                result.skipped["…"] = f"more than {MAX_FILES} files; read one folder at a time with --path"
                break
            result.files += 1
            try:
                text = _read(binding.folder, entry)
            except ValueError as e:
                result.skipped[shown(entry)] = str(e)
                continue
            here: set[str] = set()
            for line, piece, made in _pieces(binding, entry, text, when):
                digest = _digest(entry, piece)
                here.add(digest)
                if _squeezed(piece) in ours:
                    result.already_there += 1
                elif digest in st.returned or digest in new:
                    result.known += 1
                elif isinstance(made, str):
                    result.refused.append({"file": shown(entry), "line": line, "why": made})
                elif len(new) >= MAX_PER_IMPORT:
                    result.waiting += 1
                else:
                    new[digest] = (entry, made)
            stale |= {d for d, row in st.returned.items() if row["file"] == entry and d not in here}
        result.new = len(new)
        if dry_run:
            return result
        old = {d: st.returned[d]["ulid"] for d in stale}
        gone = di.take_local(
            vault, binding.delegate, [made for _file, made in new.values()], withdraw=old.values(), now=when
        )
        result.withdrawn = len(gone)
        for digest, ulid in old.items():
            if ulid in gone:  # one the owner decided on stays on record: that text isn't asked about again
                del st.returned[digest]
        for digest, (rel, made) in new.items():
            st.returned[digest] = {"file": rel, "ulid": made.id, "at": di._stamp(when)}
        result.proposed = [made.id for _file, made in new.values()]
        state.save(vault, st)
    return result
