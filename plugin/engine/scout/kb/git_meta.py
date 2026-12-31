"""``scoutctl kb git``: the few read-only git forms a run needs in its vault, narrowed per reader.

A scheduled run reads its vault's git through these and ``kb delta`` rather than running git itself, so its
sandbox can deny reads of the vault's git folder (spec 2026-12-17 §7). Each form is fixed: no revision, option or
pathspec of the caller's reaches git as one, so the forms can't grow into a general git.

- :func:`cmd_head`: HEAD's commit and branch.
- :func:`cmd_status`: ``git status --porcelain`` of the named paths (or the vault), each entry labelled.
- :func:`cmd_diff`: the working tree's diff against the index (``--cached``: the index's against HEAD) for named
  paths.
- :func:`cmd_show`: a path's content at HEAD, byte for byte, so
  ``> <path>.restore && mv <path>.restore <path> || rm -f <path>.restore`` restores it.

**Readers.** A path's label is the most private of its labels in the work tree, the index and HEAD (as
:mod:`scout.kb.delta` labels it). Every path a call would print is judged, not only the paths it names: ``diff``
lists the files it covers first (a folder's every file) and diffs exactly those, ``status`` lists an untracked folder
only when every file below it may be listed. A scheduled reader never sees the agent text folder
(:data:`~scout.kb.hook_paths.AGENT_TEXT_DIR`), which its sandbox doesn't let it read.
``owner`` and ``autonomous`` see every path (``autonomous`` not an agent's note the owner hasn't accepted, as
:func:`~scout.kb.privacy.visible_to` rules); ``elsewhere`` the paths visible to it. A ``delegate:<id>`` sees in
``status`` only the paths its view holds and visible to it, and gets no ``diff`` or ``show``: its mirror holds no
history. An ``agent:*`` reader gets nothing,
before git is run. ``diff`` and ``show`` print a path's text only when ``kb read`` would show the reader that path:
a path it can't see is a denial (exit 3) and nothing of the call's text is printed, so these forms are never a way
around the read rules. The repository's own attributes hold (a ``-diff`` path diffs as binary): the forms never pass
``--text``, a text conversion or an external diff.

**git.** Every call runs with no system or global git config, no inherited ``GIT_*`` variable, no hooks and no
fsmonitor, and never looks for changes inside a repository the vault records in itself, whose own config could name
programs (:func:`_git`).
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.kb.delta import _Labeller, merge_labels
from scout.kb.git_io import BlobHeads
from scout.kb.privacy import Label, load_policy, normalize_rel, reads_any, visible_to
from scout.kb.read import Output, UsageError, _mark

MAX_DIFF_BYTES = 2 << 20  # a diff over this is refused, never cut: a cut diff applies wrongly
MAX_SHOW_BYTES = 4 << 20  # a file over this at HEAD is refused, never cut: `> path` would truncate it
MAX_PATHS = 200
MAX_FOLDER_ENTRIES = 5000  # an untracked folder with more files and folders below isn't listed (can't be judged)
_SAFE_C = ("-c", "core.quotepath=false", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
           "-c", "diff.ignoreSubmodules=dirty")  # fmt: skip
_SAFE_ENV = {
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}


def git_env(env: Mapping[str, str]) -> dict[str, str]:
    """``env`` with no ``GIT_*`` variable of its own (one could turn the literal pathspecs into plain names, or pick
    another repository) and :data:`_SAFE_ENV`: no system or global config, so no filter or attributes file of it."""
    return {**{k: v for k, v in env.items() if not k.startswith("GIT_")}, **_SAFE_ENV}


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(["git", *_SAFE_C, *args], cwd=root, env=git_env(os.environ), capture_output=True, check=False)


@dataclass(frozen=True)
class StatusEntry:
    """One ``git status --porcelain`` entry: ``xy`` is git's two letters; ``orig`` a rename's or copy's source."""

    xy: str
    path: str
    orig: str | None = None


def _repo(vault: Path) -> Path:
    root = vault.resolve()
    proc = _git(root, "rev-parse", "--is-inside-work-tree")
    if proc.returncode != 0 or proc.stdout.strip() != b"true":
        raise UsageError(f"not a git repository: {vault}")
    return root


def _has_head(root: Path) -> bool:
    return _git(root, "rev-parse", "--verify", "-q", "HEAD").returncode == 0


def _lexical(vault: Path, root: Path, p: str) -> str | None:
    """``p`` vault-relative by its spelling alone (no symlink followed), or None when it doesn't start in the vault."""
    lex = os.path.normpath(p if os.path.isabs(p) else os.path.join(root, p))
    for base in (str(root), os.path.normpath(os.path.abspath(vault))):
        if lex == base:
            return "."
        if lex.startswith(base + os.sep):
            return lex[len(base) + 1 :].replace(os.sep, "/")
    return None


def _folded(rel: str) -> str:
    """``rel`` as the file system and the vault's aliases may take it: NFC, case-folded, ``knowledge_base`` as
    ``knowledge-base``. Two spellings that fold the same name one file, only one of them as it is on disk."""
    folded = unicodedata.normalize("NFC", rel).casefold()
    head, sep, rest = folded.partition("/")
    return ("knowledge-base" if head == "knowledge_base" else head) + sep + rest


def _rels(vault: Path, root: Path, paths: Sequence[str]) -> list[str]:
    """Each path vault-relative, ``.`` for the vault (``UsageError`` for one outside the vault, one through a symlink,
    which git wouldn't follow and the labels would, or too many)."""
    if len(paths) > MAX_PATHS:
        raise UsageError(f"at most {MAX_PATHS} paths")
    out: list[str] = []
    for p in paths:
        if not p or "\0" in p:
            raise UsageError("an empty path")
        lexical = _lexical(vault, root, p)
        if lexical == ".":
            out.append(".")
            continue
        try:
            rel = normalize_rel(root, p)
        except ValueError as e:
            raise UsageError(f"not a path in the vault: {p}") from e
        if lexical != rel:
            if lexical is not None and _folded(lexical) == _folded(rel):
                raise UsageError(f"{p} isn't spelled as it is on disk: give it as {rel}")
            raise UsageError(f"not a path in the vault: {p} (it goes through a symlink, which git doesn't follow)")
        out.append(rel)
    return out


def _spec(rel: str) -> str:
    """A pathspec that matches ``rel`` and nothing else: no glob or magic of the caller's."""
    return f":(literal){rel}" if rel not in ("", ".") else ":(literal)."


class _Labels:
    """Labels for one call: :class:`scout.kb.delta._Labeller` against HEAD, plus the index's copy: the most private
    of the work tree's, the index's and HEAD's. ``head`` is the commit HEAD named when the call began."""

    def __init__(self, root: Path, heads: BlobHeads, reader: str) -> None:
        self.labeller = _Labeller(root, load_policy(root), heads)
        self.reader = reader
        sha = _git(root, "rev-parse", "--verify", "-q", "HEAD^{commit}").stdout.decode("ascii", "replace").strip()
        self.head = sha or None

    @property
    def policy(self) -> Any:
        return self.labeller.policy

    def label(self, rel: str) -> Label:
        index = self.labeller._at("", rel)  # the index's copy (``:./rel``); path defaults when it has none
        return merge_labels([self.labeller.label(rel, self.head), index])

    def visible(self, rel: str) -> bool:
        return visible_to(self.label(rel), self.reader, self.policy)


def _denial(reader: str, denied: Sequence[str]) -> Output:
    rows = [{"path": p, "denied": True, "reason": f"not visible to {reader}"} for p in denied]
    return Output(data=rows, lines=[json.dumps(r) for r in rows], denied=len(rows), code=3)


def cmd_head(vault: Path, reader: str) -> Output:
    """HEAD's commit (None before the first) and branch (None when detached)."""
    if not reads_any(reader):
        return Output(data={"head": None, "branch": None}, lines=[])
    root = _repo(vault)
    sha = _git(root, "rev-parse", "--verify", "-q", "HEAD").stdout.decode("ascii", "replace").strip() or None
    branch = _git(root, "symbolic-ref", "-q", "--short", "HEAD").stdout.decode("utf-8", "replace").strip() or None
    return Output(data={"head": sha, "branch": branch}, lines=[f"{sha or '(no commits)'} {branch or '(detached)'}"])


def parse_status(data: bytes) -> list[StatusEntry]:
    """``git status --porcelain=v1 -z`` output: ``XY path\\0``, and ``XY path\\0orig\\0`` for a rename or copy."""
    fields = data.decode("utf-8", "replace").split("\0")
    out: list[StatusEntry] = []
    i = 0
    while i < len(fields):
        rec = fields[i]
        i += 1
        if len(rec) < 4:
            continue
        xy, path = rec[:2], rec[3:]
        orig = None
        if "R" in xy or "C" in xy:
            orig = fields[i] if i < len(fields) else None
            i += 1
        out.append(StatusEntry(xy, path, orig))
    return out


def cmd_status(
    vault: Path, reader: str, paths: Sequence[str], *, untracked_all: bool, shown: frozenset[str] | None = None
) -> Output:
    """``git status --porcelain`` of ``paths`` (the whole vault when none), the entries ``reader`` may see.

    ``shown``: a delegate's view; only its paths are listed. An entry is listed only when every path it names
    (a rename's both) is visible, so a move out of a hidden folder shows neither end."""
    if not reads_any(reader):
        return Output(data=[], lines=[])
    root = _repo(vault)
    rels = _rels(vault, root, paths)
    args = ["status", "--porcelain=v1", "-z", "--renames"]
    args.append("--untracked-files=all" if untracked_all else "--untracked-files=normal")
    proc = _git(root, *args, "--", *([_spec(r) for r in rels] or [_spec(".")]))
    if proc.returncode != 0:
        raise UsageError(f"git status failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    rows: list[dict[str, Any]] = []
    lines: list[str] = []
    labels: list[Any] = []
    with BlobHeads(root) as heads:
        lab = _Labels(root, heads, reader)
        for e in parse_status(proc.stdout):
            named = [p for p in (e.orig, e.path) if p is not None]
            folders = [_files_below(root, p) for p in named if p.endswith("/")]
            if any(f is None for f in folders):
                continue  # too many files below it to judge
            judged = [p for p in named if not p.endswith("/")] + [f for fs in folders for f in fs or []]
            if shown is not None and not all(p in shown for p in judged):
                continue
            if not all(lab.visible(p) for p in judged):
                continue
            pl = {p: lab.label(p) for p in named}
            rows.append(
                {
                    "xy": e.xy,
                    "path": e.path,
                    "orig": e.orig,
                    "labels": {p: label.to_json() for p, label in pl.items()},
                }
            )
            labels += [label.to_json() for label in pl.values()]
            where = f"{_mark(pl[e.orig])}{e.orig} -> " if e.orig is not None else ""
            lines.append(f"{e.xy} {where}{_mark(pl[e.path])}{e.path}")
    return Output(data=rows, lines=lines, labels=labels)


def _files_below(root: Path, folder: str) -> list[str] | None:
    """The files below an untracked ``folder`` (vault-relative, ending in ``/``), no symlink followed, the folder's
    own included; None (the entry is then hidden) when the folder is a symlink or not a folder by now, when the walk
    meets an error, or when it holds more than :data:`MAX_FOLDER_ENTRIES` files and folders."""
    top = root / folder
    try:
        if not stat.S_ISDIR(os.lstat(top).st_mode):
            return None
    except OSError:
        return None
    out: list[str] = []
    entries = 0

    def stop(err: OSError) -> None:
        raise err

    try:
        for here, dirs, files in os.walk(top, onerror=stop):
            dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(here, d))]
            entries += len(dirs) + len(files)
            if entries > MAX_FOLDER_ENTRIES:
                return None
            rel_here = os.path.relpath(here, root).replace(os.sep, "/")
            out += [f"{rel_here}/{f}" for f in files]
    except OSError:
        return None
    return out


def _gate(root: Path, reader: str, rels: Sequence[str], heads: BlobHeads, what: str) -> tuple[Output | None, _Labels]:
    """The labels for ``rels``, or the denial to return instead: a delegate (no history), or a path not visible."""
    from scout.kb.reader import delegate_id

    lab = _Labels(root, heads, reader)
    if delegate_id(reader) is not None:
        raise UsageError(f"kb git {what} isn't available to a delegate reader: its mirror holds no history")
    denied = [r for r in rels if not lab.visible(r)]
    return (_denial(reader, denied) if denied else None), lab


def cmd_diff(vault: Path, reader: str, paths: Sequence[str], *, cached: bool) -> Output:
    """The unified diff of ``paths``: the working tree against the index, or (``cached``) the index against HEAD.

    Exit 3 with no diff when any path is one ``reader`` may not see. Refused (exit 2) above
    :data:`MAX_DIFF_BYTES`."""
    if not paths:
        raise UsageError("kb git diff takes one or more paths")
    if not reads_any(reader):
        return _denial(reader, list(paths))
    root = _repo(vault)
    rels = _rels(vault, root, paths)
    which = ["--cached"] if cached else []
    # The files the diff covers, a folder's every one and both ends of a move: each is judged, and the diff names
    # exactly these, never the folder (a file added to it meanwhile isn't diffed unjudged).
    listed = _git(root, "diff", "--no-renames", "--name-only", "-z", *which, "--", *(_spec(r) for r in rels))
    if listed.returncode != 0:
        raise UsageError(f"git diff failed: {listed.stderr.decode('utf-8', 'replace').strip()}")
    files = sorted({f for f in listed.stdout.decode("utf-8", "replace").split("\0") if f})
    if len(files) > MAX_PATHS:
        raise UsageError(f"the diff covers {len(files)} files, over the {MAX_PATHS} this prints: name fewer")
    with BlobHeads(root) as heads:
        denial, lab = _gate(root, reader, [*rels, *(f for f in files if f not in rels)], heads, "diff")
        if denial is not None:
            return denial
        pl = {f: lab.label(f) for f in files}
    if not files:
        return Output(data={"paths": [], "labels": [], "diff": ""}, raw="", labels=[])
    args = ["diff", "--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", *which]
    proc = _git(root, *args, "--", *(_spec(f) for f in files))
    if proc.returncode != 0:
        raise UsageError(f"git diff failed: {proc.stderr.decode('utf-8', 'replace').strip()}")
    if len(proc.stdout) > MAX_DIFF_BYTES:
        raise UsageError(
            f"the diff is {len(proc.stdout)} bytes, over the {MAX_DIFF_BYTES} this prints: diff fewer paths"
        )
    text = proc.stdout.decode("utf-8", "replace")
    labels: list[Mapping[str, Any]] = [label.to_json() for label in pl.values()]
    return Output(data={"paths": files, "labels": labels, "diff": text}, raw=text, labels=labels)


@dataclass(frozen=True)
class Shown:
    """:func:`cmd_show`'s result: the output and the path's label (the CLI says it on stderr, not in the text)."""

    out: Output
    label: Label | None


def readable_at(vault: Path, reader: str, path: str, rev: str) -> tuple[str, str] | None:
    """``path`` and ``rev`` as the vault-relative path and the commit they name, or None when :func:`cmd_show` would
    refuse ``reader`` the path, judged by its copy at ``rev`` as well. ``UsageError`` when either names nothing."""
    if not reads_any(reader):
        return None
    root = _repo(vault)
    (rel,) = _rels(vault, root, [path])
    sha = _git(root, "rev-parse", "--verify", "-q", f"{rev}^{{commit}}").stdout.decode("ascii", "replace").strip()
    if not sha:
        raise UsageError(f"no commit {rev}")
    with BlobHeads(root) as heads:
        denial, lab = _gate(root, reader, [rel], heads, "show")
        if denial is not None or not visible_to(lab.labeller.label(rel, sha), reader, lab.policy):
            return None
    return rel, sha


def cmd_show(vault: Path, reader: str, path: str) -> Shown:
    """``path``'s content at HEAD, byte for byte (``> path.restore && mv path.restore path`` restores it). Exit 3 when
    ``reader`` may not see it; a path HEAD has no file at (a folder, a symlink, a submodule) or a file over
    :data:`MAX_SHOW_BYTES` is refused (exit 2). ``--json`` gives the content as text, or None when it isn't UTF-8."""
    if not reads_any(reader):
        return Shown(_denial(reader, [path]), None)
    root = _repo(vault)
    (rel,) = _rels(vault, root, [path])
    if rel == ".":
        raise UsageError("HEAD has no file at .")
    if not _has_head(root):
        raise UsageError("the vault has no commits yet")
    with BlobHeads(root) as heads:
        denial, lab = _gate(root, reader, [rel], heads, "show")
        if denial is not None:
            return Shown(denial, None)
        label = lab.label(rel)
        head = lab.head  # the commit the label was judged at, so the blob is the one judged
    entry = _git(root, "ls-tree", "-z", "--full-tree", head or "HEAD", "--", _spec(rel)).stdout.split(b"\0")[0]
    meta, _, name = entry.partition(b"\t")
    fields = meta.split()
    if name.decode("utf-8", "replace") != rel or len(fields) != 3 or fields[0] not in (b"100644", b"100755"):
        raise UsageError(f"HEAD has no file at {rel}")
    oid = fields[2].decode("ascii")
    size = _git(root, "cat-file", "-s", oid)
    if size.returncode != 0 or int(size.stdout.strip() or b"0") > MAX_SHOW_BYTES:
        raise UsageError(f"{rel} is over the {MAX_SHOW_BYTES} bytes this prints")
    blob = _git(root, "cat-file", "blob", oid)
    if blob.returncode != 0:
        raise UsageError(f"can't read {rel} at HEAD")
    try:
        text: str | None = blob.stdout.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    j = label.to_json()
    data = {"path": rel, "label": j, "content": text, "bytes": len(blob.stdout)}
    return Shown(Output(data=data, raw=blob.stdout, labels=[j]), label)
