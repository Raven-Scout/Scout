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
   earlier they contradict.

Only regular files directly in the kind's folder count, with names ending ``.md`` and not starting with ``.``. A
symlink (the folder, ``phases.local`` itself or a file) is refused: assembly runs as the owner, outside the run
sandbox, so a link would let a run copy a file it can't read into its own brain. A refused or unreadable file is
a problem the doctor reports; it never stops an assembly. A vault with no ``phases.local/`` assembles exactly as
before.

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

import os
import stat
import sys
from collections import Counter
from dataclasses import dataclass, field, replace
from pathlib import Path

from scout.scripts import brain_merge

OVERLAY_DIR = "phases.local"
# At or above this share of drifted bytes, the doctor and run health warn.
DRIFT_WARN_SHARE = 0.20
_MARKER = "<!-- scout:phases.local {kind} -->"


def marker(kind: str) -> str:
    """The first line of the overlay block in an assembled ``<KIND>.md``."""
    return _MARKER.format(kind=kind)


def _is_link(path: Path) -> bool:
    try:
        return stat.S_ISLNK(path.lstat().st_mode)
    except FileNotFoundError:
        return False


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
    for d in (root, folder):
        if _is_link(d):
            rel = d.relative_to(vault).as_posix()
            return Overlay(kind, problems=(f"{rel} is a symlink; local rules must be plain files in the vault",))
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
            mode = os.fstat(fd).st_mode
            if not stat.S_ISREG(mode):
                if not stat.S_ISDIR(mode):  # a folder is ignored, like a file not ending .md
                    problems.append(f"{rel} is not a regular file")
                continue
            with os.fdopen(fd, "rb", closefd=False) as fh:
                raw = fh.read()
        finally:
            os.close(fd)
        try:
            text = raw.decode("utf-8")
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
        "assembly. Where one contradicts an earlier section, follow it. To add, change or drop one, edit its file "
        f"there and run `scripts/scoutctl phases apply-local`; never edit this section in {kind}.md itself."
    ]
    parts += [f"<!-- {f.rel} -->\n{f.text}" for f in overlay.files]
    return "\n\n".join(parts)


def warn_problems(overlay: Overlay) -> None:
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


def _read(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except (FileNotFoundError, IsADirectoryError):
        return None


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
        live = _read(vault / name)
        snap = _read(snapshot_dir / name)
        prov = records.get(name, brain_merge.Provenance())
        if block is not None:
            pending = snap is None or not snap.endswith(block)
        else:  # every local rule was removed, and the brain file may still carry them
            pending = snap is not None and marker(kind) in snap
        base = BrainDrift(name, overlay_files=len(overlay.files), overlay_pending=pending, problems=overlay.problems)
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
