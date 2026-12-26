"""A vault's own brain rules (the ``phases.local/`` overlay) and how far a live brain file has drifted (#929).

The engine assembles ``SKILL.md``, ``DREAMING.md``, ``RESEARCH.md`` and ``RESPOND.md`` from ``plugin/phases/``.
Runs used to grow those files in place, so after months a vault ran a brain that shared little with the one the
engine assembles and the evals test, and nothing measured the gap.

**The overlay.** A vault keeps its own rules in ``phases.local/<KIND>/*.md`` (``phases.local/SKILL/20-wrap.md``):
plain Markdown, no frontmatter. Every assembly appends them to ``<KIND>.md`` in a fixed order:

1. the shipped phases (``phases/core/``, then the brain file's own folder, each file in name order, filtered by
   the vault's connectors and the file's modes);
2. custom-connector sections (in RESEARCH.md, just before Deep Research instead);
3. this vault's ``phases.local/<KIND>/*.md``, in code-point order of their file names (so ``10-a.md`` before
   ``20-b.md``; give them numeric prefixes), under one ``Local Rules`` heading that says they win over anything
   earlier they contradict, except the privacy, governance, approval, rollback and guardrail sections: a local
   rule never overrides those.

Only regular files directly in the kind's folder count, with names ending ``.md`` and not starting with ``.``, of at
most :data:`MAX_RULE_BYTES`, and with no other hard link. A symlink (the folder, ``phases.local`` itself or a file)
is refused: assembly runs as the owner, outside the run sandbox, so a link would let a run copy a file it can't
read into its own brain. So is a folder spelled in another case (``PHASES.LOCAL/skill/``): a case-insensitive disk
would open it, but every guard that judges what runs write to the overlay names ``phases.local/<KIND>/``. A refused
or unreadable file is a problem the doctor reports; it never stops an assembly. A vault with no ``phases.local/``
assembles exactly as before.

Upgrades keep the overlay: it is vault content, and every assembly re-reads it. ``scoutctl phases apply-local``
folds a changed overlay into the live brain files without a plugin upgrade (:func:`scout.scripts.bootstrap
.apply_local_overlay`).

**Drift.** :func:`measure` is the share of a live brain file's bytes that the assembly it last absorbed (the
``.scout-state/last-assembled/`` snapshot, which includes the overlay) did not produce: line by line, each live
line consuming one equal line of the snapshot, trailing whitespace ignored. 0 for an untouched assembly; a vault
whose runs edited the file in place shows what they added. The snapshot counts only when the engine is known to
have written it (``brain_merge.is_plugin_assembly``): a seeded snapshot is a copy of the live file and would read
as 0.
"""

from __future__ import annotations

import contextlib
import os
import stat
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path

from scout import layout
from scout.scripts import brain_merge

OVERLAY_DIR = "phases.local"
# At or above this share of drifted bytes, the doctor and run health warn.
DRIFT_WARN_SHARE = 0.20
_MARKER = "<!-- scout:phases.local {kind} -->"
# A local rule is a few lines; a file past this is refused, not read.
MAX_RULE_BYTES = 64 * 1024
# A brain file or snapshot past this isn't measured (the assembled brain files are a few hundred KB at most).
MAX_BRAIN_BYTES = 8 * 1024 * 1024
_quiet = False


def marker(kind: str) -> str:
    """The first line of the overlay block in an assembled ``<KIND>.md``."""
    return _MARKER.format(kind=kind)


def _is_link(path: Path) -> bool:
    try:
        return stat.S_ISLNK(path.lstat().st_mode)
    except FileNotFoundError:
        return False


def fold(name: str) -> str:
    """``name`` as a case-insensitive disk compares it (``scout.kb.raw_read.fold``'s rule): NFKC, full case folding,
    NFKC again."""
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", name).casefold())


def _spelled(parent: Path, name: str) -> str | None:
    """How ``name`` is spelled in ``parent``: itself, another case of it (which a case-insensitive disk opens as
    ``name``), or None when neither is there or ``parent`` can't be listed."""
    try:
        names = os.listdir(parent)
    except OSError:
        return None
    if name in names:
        return name
    return next((n for n in sorted(names) if fold(n) == fold(name)), None)


def _holds_git(folder: Path) -> bool:
    """Whether ``folder`` has a ``.git`` entry of any kind (a folder, a ``gitdir:`` file, a link), in any case: git
    in the vault then sees the folder as another repository (untracked, or a gitlink once added) and never the
    files in it, so the changes map and the governance backstop would never judge a rule there."""
    try:
        return any(fold(n) == ".git" for n in os.listdir(folder))
    except OSError:
        return False


def _gitlinked(vault: Path, kind: str) -> str | None:
    """``phases.local`` or ``phases.local/<kind>`` (as git spells it) when the vault's index records it as a gitlink
    (mode 160000): git then never reads the folder's files, even with no ``.git`` in it. None otherwise, and when
    the vault isn't a git repository or git can't say."""
    from scout.changes.scan import _git

    listed = _git(vault, "ls-files", "-z", "-s", "--", f":(icase){OVERLAY_DIR}")
    wanted = {fold(OVERLAY_DIR), fold(f"{OVERLAY_DIR}/{kind}")}
    for entry in (listed or "").split("\0"):
        head, _, path = entry.partition("\t")  # "<mode> <object> <stage>\t<path>"
        if head.startswith("160000 ") and fold(path) in wanted:
            return path
    return None


@dataclass(frozen=True)
class OverlayFile:
    rel: str  # vault-relative, e.g. phases.local/SKILL/20-wrap.md
    text: str


@dataclass(frozen=True)
class Overlay:
    kind: str
    files: tuple[OverlayFile, ...] = ()
    problems: tuple[str, ...] = ()  # files refused or unreadable, one line each


def read_overlay(vault: Path, kind: str) -> Overlay:
    """The overlay files for ``kind``, in assembly order, and the ones refused. Never raises for the vault's content."""
    root = vault / OVERLAY_DIR
    folder = root / kind
    problems: list[str] = []
    for parent, name, rel in ((vault, OVERLAY_DIR, OVERLAY_DIR), (root, kind, f"{OVERLAY_DIR}/{kind}")):
        spelled = _spelled(parent, name)
        if spelled is None:
            if parent == vault:
                return Overlay(kind)
            break  # no such folder; or phases.local can't be listed, which the listing below reports
        if spelled != name:
            seen = spelled if parent == vault else f"{OVERLAY_DIR}/{spelled}"
            return Overlay(kind, problems=(f"{seen} is not spelled {rel}; local rules go in {OVERLAY_DIR}/{kind}/",))
    for d in (root, folder):
        rel = d.relative_to(vault).as_posix()
        if _is_link(d):
            return Overlay(kind, problems=(f"{rel} is a symlink; local rules must be plain files in the vault",))
        if _holds_git(d):  # a repository of its own: what it holds, git in the vault never sees
            return Overlay(kind, problems=(f"{rel} holds a git repository (.git); local rules must be plain files",))
    gitlinked = _gitlinked(vault, kind)
    if gitlinked is not None:
        return Overlay(
            kind,
            problems=(f"{gitlinked} is recorded in git as another repository; local rules must be plain files",),
        )
    try:
        entries = sorted(os.listdir(folder))
    except FileNotFoundError:
        return Overlay(kind)
    except OSError as e:
        return Overlay(kind, problems=(f"{OVERLAY_DIR}/{kind}: can't be listed: {e.strerror or e}",))
    files: list[OverlayFile] = []
    for name in entries:
        if name.startswith(".") or not name.endswith(".md"):
            continue
        rel = f"{OVERLAY_DIR}/{kind}/{name}"
        path = folder / name
        try:
            # O_NONBLOCK: a FIFO named *.md must be refused below, not hang the open waiting for a writer.
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
        except OSError as e:
            if _is_link(path):
                problems.append(f"{rel} is a symlink; local rules must be plain files in the vault")
            else:
                problems.append(f"{rel}: can't be read: {e.strerror or e}")
            continue
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                if not stat.S_ISDIR(info.st_mode):  # a folder is ignored, like a file not ending .md
                    problems.append(f"{rel} is not a regular file")
                continue
            if info.st_nlink > 1:  # another name for a file elsewhere: like a symlink, it could bring that in
                problems.append(f"{rel} has another hard link; local rules must be plain files in the vault")
                continue
            with os.fdopen(fd, "rb", closefd=False) as fh:
                raw = fh.read(MAX_RULE_BYTES + 1)
        finally:
            os.close(fd)
        if len(raw) > MAX_RULE_BYTES:
            problems.append(f"{rel} is over {MAX_RULE_BYTES // 1024} KB; a local rule is a few lines")
            continue
        try:
            text = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            problems.append(f"{rel} is not UTF-8 text")
            continue
        if text.strip():
            files.append(OverlayFile(rel, text.strip("\n")))
    return Overlay(kind, tuple(files), tuple(problems))


def render_block(overlay: Overlay) -> str | None:
    """The block assembly appends for ``overlay``, or None when it has no files (the brain file is then unchanged)."""
    if not overlay.files:
        return None
    kind = overlay.kind
    parts = [
        f"{marker(kind)}\n## Local Rules ({OVERLAY_DIR}/{kind}/)\n\n"
        f"This vault's own rules, kept in `{OVERLAY_DIR}/{kind}/` and added after every section above at each "
        "assembly. Where one contradicts an earlier section, follow it, except that a local rule never overrides "
        "the privacy, governance, approval (Step 1d), rollback (Step 1e) or guardrail rules above: where it "
        "conflicts with one of those, those rules stand. To add, change or drop one, edit its file there and run "
        f"`scout/scripts/scoutctl phases apply-local`; never edit this section in {kind}.md itself."
    ]
    parts += [f"<!-- {f.rel} -->\n{f.text}" for f in overlay.files]
    return "\n\n".join(parts)


@contextlib.contextmanager
def quiet() -> Iterator[None]:
    """Within it, assembly doesn't print overlay problems: the caller reports them itself, once."""
    global _quiet
    was, _quiet = _quiet, True
    try:
        yield
    finally:
        _quiet = was


def warn_problems(overlay: Overlay) -> None:
    if _quiet:
        return
    for p in overlay.problems:
        print(f"warning: {p} (left out of {overlay.kind}.md)", file=sys.stderr)


def measure(live: str, produced: str) -> tuple[int, int]:
    """``(drift_bytes, live_bytes)``: the UTF-8 bytes of ``live``'s lines that ``produced`` doesn't hold, counting
    each line of ``produced`` once, and ``live``'s size. Lines compare without trailing whitespace; moved lines
    count as produced."""
    pool = Counter(line.rstrip() for line in produced.splitlines())
    drift = 0
    for line in live.splitlines(keepends=True):
        key = line.rstrip()
        if pool[key] > 0:
            pool[key] -= 1
        else:
            drift += len(line.encode("utf-8"))
    return drift, len(live.encode("utf-8"))


@dataclass(frozen=True)
class BrainDrift:
    name: str  # SKILL.md
    live_bytes: int | None = None  # None: no live file
    drift_bytes: int | None = None  # None: unknown (see reason)
    reason: str | None = None  # why the figure is unknown
    overlay_files: int = 0
    overlay_pending: bool = False  # phases.local/<KIND>/ holds what the last assembly didn't fold in
    problems: tuple[str, ...] = field(default=())

    @property
    def share(self) -> float | None:
        if self.drift_bytes is None or not self.live_bytes:
            return None if self.drift_bytes is None else 0.0
        return self.drift_bytes / self.live_bytes

    @property
    def warns(self) -> bool:
        return self.share is not None and self.share >= DRIFT_WARN_SHARE

    def percent(self) -> str:
        share = self.share
        if share is None:
            return "unknown"
        pct = round(share * 100)
        return "<1%" if pct == 0 and self.drift_bytes else f"{pct}%"

    def to_dict(self) -> dict:
        return {
            "file": self.name,
            "live_bytes": self.live_bytes,
            "drift_bytes": self.drift_bytes,
            "share": None if self.share is None else round(self.share, 4),
            "warn": self.warns,
            "reason": self.reason,
            "overlay_files": self.overlay_files,
            "overlay_pending": self.overlay_pending,
            "problems": list(self.problems),
        }


class _Unreadable(Exception):
    """A brain file or snapshot that is there but can't be measured; the message says why."""


def _read(path: Path) -> str | None:
    """``path``'s text, or None when it doesn't exist. Never blocks: a FIFO, a device or a folder raises
    :class:`_Unreadable`, as does a file over :data:`MAX_BRAIN_BYTES` or one that isn't UTF-8."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise _Unreadable(f"{path.name} is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as fh:
            raw = fh.read(MAX_BRAIN_BYTES + 1)
    finally:
        os.close(fd)
    if len(raw) > MAX_BRAIN_BYTES:
        raise _Unreadable(f"{path.name} is too big to measure (over {MAX_BRAIN_BYTES:,} bytes)")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise _Unreadable(f"{path.name} is not UTF-8 text") from None


def brain_drift(vault: Path, kinds: tuple[str, ...] = brain_merge.BRAIN_KINDS) -> list[BrainDrift]:
    """The drift of each live brain file against the assembly it last absorbed. Pure read.

    Raises only for an I/O error on a brain file or snapshot that exists (callers catch and report it).
    """
    snapshot_dir = vault / ".scout-state" / "last-assembled"
    records = brain_merge.load_provenance(snapshot_dir, set_aside=False)
    out: list[BrainDrift] = []
    for kind in kinds:
        name = f"{kind}.md"
        overlay = read_overlay(vault, kind)
        block = render_block(overlay)
        base = BrainDrift(name, overlay_files=len(overlay.files), problems=overlay.problems)
        try:
            live = _read(vault / layout.for_vault(vault).brain(kind))
            snap = _read(snapshot_dir / name)
        except _Unreadable as e:
            out.append(replace(base, reason=str(e)))
            continue
        prov = records.get(name, brain_merge.Provenance())
        if block is not None:
            pending = snap is None or not snap.endswith(block)
        else:  # every local rule was removed, and the brain file may still carry them
            pending = snap is not None and marker(kind) in snap
        base = replace(base, overlay_pending=pending)
        if live is None:
            out.append(replace(base, reason=f"{name} is missing"))
        elif snap is None:
            out.append(replace(base, live_bytes=len(live.encode()), reason="no snapshot of the last assembly"))
        elif not brain_merge.is_plugin_assembly(kind, snap, prov):
            out.append(
                replace(
                    base,
                    live_bytes=len(live.encode()),
                    reason="the snapshot of the last assembly isn't one the engine is known to have written",
                )
            )
        else:
            drift, size = measure(live, snap)
            out.append(replace(base, live_bytes=size, drift_bytes=drift))
    return out
