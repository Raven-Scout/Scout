"""Cached run-gate verdicts for the vault's own scripts, worked out by the owner's upgrade.

The vault's tooling includes scripts the gate can't judge within a hook's time and budgets (the dreaming preflight:
14 KiB of text and two nested checkers, over the 32 KiB budget; review of #840, round 4). ``/scout-update``
(``scoutctl bootstrap upgrade``) walks each script the owner's baseline (scout.kb.script_baseline) holds through the
same gate, with no deadline and wider budgets, its positional parameters left unfilled, and keeps the allows here, in
the owner store runs can't write. The hook then takes a kept verdict instead of walking the script, only when nothing
the walk depended on can have changed (Jordan and the coordinator, round 4):

- every script file the walk read or ran (the script, the checkers it runs, the helpers it sources) is still the
  vault's own (scout.kb.script_files.vault_class) and byte-for-byte the blob the walk read;
- the command hands it only inert arguments (no path, no KB name, no git subcommand, no program), no stdin, and sets
  none of the environment names its text reads, nor any that change how a shell or a program runs;
- it runs from the vault's top, in its own shell (not sourced);
- the entry is as new as the baseline, the store parses and has this schema, and the gate's switches are as they were.

Anything else, a missing cache included, is a live walk. Only an allow is kept, with what the walk recorded (replayed
as the live walk would record it) and the files it writes or hands a program the gate can't follow (so a script the
command runs after it is judged as if this one had been walked).

The file is ``~/.local/state/scout/scout-change-ledger-owner/script-verdicts.json`` (under a protected engine root):
``{"schema": 1, "vaults": {"<vault key>": {"baseline": <its recorded time>, "switches": {...}, "entries": {"<path
relative to the vault>": {...}}}}}``.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from scout.changes import store

VERDICTS_NAME = "script-verdicts.json"
SCHEMA = 1
# How long the upgrade spends working out verdicts, in all: past it, the rest stay walked live.
BUILD_BUDGET_S = 180.0
# How long one script's walk may take: a script too big to judge in this gets none kept, and leaves the budget to
# the rest (review of #840, round 8: two scripts took ~155 s of 180 and were denied anyway).
WALK_CAP_S = 20.0


@dataclass(frozen=True)
class Entry:
    """One kept verdict: the files it read (path relative to the vault, blob), the environment names its texts read,
    what it recorded, and what it writes."""

    deps: tuple[tuple[str, str], ...]
    env: frozenset[str]
    categories: frozenset[str]
    tracked_reads: int
    writes: tuple[str, ...] = ()
    blind: tuple[tuple[str, ...], ...] = ()
    recorded: tuple[str, ...] = field(default=())  # the scripts it recorded against (live_run.RECORDED_SCRIPTS)


def path() -> Path:
    return store.owner_dir(os.environ) / VERDICTS_NAME


def _switches() -> dict[str, bool]:
    from scout.hooks import kb_read_gate
    from scout.kb import live_run

    return {
        "DENY_TRACKED_SCRIPT_KB_READS": bool(live_run.DENY_TRACKED_SCRIPT_KB_READS),
        "DENY_UNRESOLVED_READS": bool(kb_read_gate.DENY_UNRESOLVED_READS),
    }


def _load() -> dict[str, Any] | None:
    """The store, or None when it is missing, unreadable, a link, or of another schema (fail closed: a live walk)."""
    p = path()
    try:
        if p.is_symlink() or not p.is_file():
            return None
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("vaults"), dict):
        return None
    return data


def lookup(vault: Path, rel: str) -> Entry | None:
    """The kept verdict for the vault script ``rel``, or None (no store, no entry, an entry older than the baseline
    or kept under other switches, or one that doesn't parse). Whether its files are unchanged is the caller's
    check (:func:`deps_unchanged`)."""
    from scout.kb import script_baseline

    data = _load()
    baseline = script_baseline.read(vault)
    if data is None or baseline is None:
        return None
    vault_data = data["vaults"].get(store.vault_key(vault))
    if not isinstance(vault_data, dict) or vault_data.get("baseline") != baseline.recorded:
        return None
    if vault_data.get("switches") != _switches():
        return None
    raw = (vault_data.get("entries") or {}).get(rel)
    if not isinstance(raw, dict):
        return None
    try:
        return Entry(
            deps=tuple((str(p), str(b)) for p, b in raw["deps"]),
            env=frozenset(str(n) for n in raw["env"]),
            categories=frozenset(str(c) for c in raw["categories"]),
            tracked_reads=int(raw["tracked_reads"]),
            writes=tuple(str(w) for w in raw.get("writes", [])),
            blind=tuple(tuple(str(t) for t in b) for b in raw.get("blind", [])),
            recorded=tuple(str(r) for r in raw.get("recorded", [])),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _blob(data: bytes, like: str) -> str:
    header = b"blob %d\0" % len(data)
    algo = hashlib.sha256 if len(like) == 64 else hashlib.sha1
    return algo(header + data).hexdigest()


def deps_unchanged(vault: Path, entry: Entry, is_own: Callable[[Path], bool]) -> bool:
    """Whether every file ``entry``'s walk read is still there, the same bytes, and the vault's own (``is_own``: the
    run gate's own lookup, with the run's environment)."""
    from scout.kb.script_files import MAX_BYTES

    home = vault.resolve()
    for rel, blob in entry.deps:
        target = home / rel
        try:
            if target.is_symlink() or not target.is_file() or target.stat().st_size > max(MAX_BYTES, 1 << 22):
                return False
            data = target.read_bytes()
        except OSError:
            return False
        if _blob(data, blob) != blob or not is_own(target):
            return False
    return True


@contextmanager
def _wide_budgets(seconds: float = 600.0) -> Iterator[None]:
    """The live gate's caps, widened for an upgrade's walk (no hook timeout to beat)."""
    from scout.kb import live_run

    names = {
        "DEADLINE_S": seconds,
        "MAX_SCRIPT_BYTES": 1 << 20,
        "MAX_SCRIPTS": 4096,
        "MAX_SCRIPT_CALLS": 1 << 14,
        "MAX_SCRIPT_CALL_BYTES": 1 << 22,
        "MAX_CHECKED_PATHS": live_run.MAX_CHECKED_PATHS * 16,
        "MAX_LITERAL_READS": live_run.MAX_LITERAL_READS * 16,
    }
    saved = {name: getattr(live_run, name) for name in names}
    for name, value in names.items():
        setattr(live_run, name, value)
    try:
        yield
    finally:
        for name, value in saved.items():
            setattr(live_run, name, value)


# The files the last :func:`_walk` read, in the vault, by blob: what a denial is kept against (round 9 of #840).
LAST_DEPS: dict[str, str] = {}


def _dep_blobs(home: Path, paths: list[str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for one in dict.fromkeys(paths):
        real = Path(one).resolve()
        if not real.is_relative_to(home):
            continue
        try:
            out[real.relative_to(home).as_posix()] = _blob(real.read_bytes(), "0" * 40)
        except OSError:
            out[real.relative_to(home).as_posix()] = ""
    return out


def _walk(vault: Path, rel: str, env: Mapping[str, str], seconds: float = 600.0) -> dict[str, Any] | None:
    """One script's verdict as a run would get it, walked whole: the entry to keep, or None (denied, or the gate
    couldn't finish it)."""
    from scout.hooks import kb_read_gate as gate
    from scout.kb import live_run

    categories: set[str] = set()
    tracked = [0]

    def unresolved(_vault: Path, cats: list[str], _mode: str | None, _whole: list[str] | None = None) -> None:
        categories.update(cats)

    def tracked_reads(_vault: Path, scripts: int, _mode: str | None) -> None:
        tracked[0] += scripts

    real_unresolved, real_tracked = gate._record_unresolved_read, gate._record_tracked_script_kb_reads
    gate._record_unresolved_read, gate._record_tracked_script_kb_reads = unresolved, tracked_reads  # type: ignore[assignment]
    entry = str((vault / rel).resolve())
    live_run.CACHE_BUILD = {"entry": entry, "deps": [], "env": set()}
    try:
        with _wide_budgets(seconds):
            reason = gate._decide_bash(f"bash {rel}", vault, vault, env, "dreaming")
        build = live_run.CACHE_BUILD
        writes = sorted({w.path for w in live_run._STATE.get("writes", [])})
        blind = sorted({tuple(b.targets) for b in live_run._STATE.get("blind", [])})
        recorded = sorted(live_run.RECORDED_SCRIPTS)
    except Exception:  # noqa: BLE001 - a walk that fails keeps nothing: the script is walked live
        return None
    finally:
        live_run.CACHE_BUILD = None
        gate._record_unresolved_read, gate._record_tracked_script_kb_reads = real_unresolved, real_tracked
    home = vault.resolve()
    if build is not None:
        LAST_DEPS.clear()
        LAST_DEPS.update(_dep_blobs(home, [entry, *build["deps"]]))
    if reason is not None or build is None:
        return None
    from scout.kb.script_files import TRACKED, vault_class

    deps: list[list[str]] = []
    for one in dict.fromkeys([entry, *build["deps"]]):
        real = Path(one).resolve()
        if not real.is_relative_to(home):
            return None  # it read a script outside the vault: nothing the baseline vouches for
        try:
            data = real.read_bytes()
        except OSError:
            return None
        if vault_class(real, data, home, env) != TRACKED:
            return None  # a file the vault doesn't have as its own: nothing to keep
        deps.append([real.relative_to(home).as_posix(), _blob(data, "0" * 40)])
    return {
        "deps": deps,
        "env": sorted(build["env"]),
        "categories": sorted(categories),
        "tracked_reads": tracked[0],
        "writes": writes,
        "blind": [list(b) for b in blind],
        "recorded": recorded,
    }


# What isn't a shell script, by its name, when it has no `#!`: never run as one.
_NOT_SHELL = frozenset({
    ".py", ".pyc", ".txt", ".md", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".csv", ".expected", ".gitkeep",
    ".js", ".ts", ".rb", ".pl", ".lua", ".r", ".php", ".html", ".css", ".tmpl", ".example", ".lock",
    ".gitignore", ".gitattributes", ".keep", ".ds_store",
})  # fmt: skip


def _not_shell_name(rel: str) -> bool:
    """Whether ``rel``'s name says it isn't a shell script: its suffix, or a dotfile's whole name (`.gitkeep` has
    no suffix)."""
    name = Path(rel).name.lower()
    return Path(name).suffix in _NOT_SHELL or (name.startswith(".") and name in _NOT_SHELL)


def _build_order(vault: Path, listing: str, blobs: frozenset[str]) -> list[str]:
    """The baselined shell scripts to work out, the ones runs call first: a preflight (and the scripts it names),
    then the rest from the smallest, so the budget covers the most of them."""
    from scout.kb.script_files import program_kind

    found: dict[str, tuple[int, bytes]] = {}
    for row in listing.split("\0"):
        meta, _, rel = row.partition("\t")
        parts = meta.split()
        if len(parts) != 3 or parts[1] != "blob" or parts[2] not in blobs:
            continue
        try:
            data = (vault / rel).read_bytes()
        except OSError:
            continue
        if not data.startswith(b"#!") and _not_shell_name(rel):
            continue
        if program_kind(data[:4096]) != "shell":
            continue
        found[rel] = (len(data), data)
    first = [rel for rel in found if "preflight" in Path(rel).name]
    named = [rel for rel in found if rel not in first and any(Path(rel).name.encode() in found[f][1] for f in first)]
    rest = sorted((rel for rel in found if rel not in first and rel not in named), key=lambda r: found[r][0])
    return [*first, *named, *rest]


def _engine_version() -> str:
    import scout

    return str(getattr(scout, "__version__", ""))


def refused_why(vault: Path, env: Mapping[str, str]) -> str:
    """Why :func:`record` (here or in scout.kb.script_baseline) kept nothing, for the upgrade's output."""
    from scout.kb import script_baseline

    if not store.is_owner_caller(env, vault):
        return "a Scout run is live (only the owner may record these)"
    if script_baseline.read(vault) is None:
        return "no script baseline is recorded"
    return "the vault has no commit, or the owner store couldn't be written"


def record(vault: Path, env: Mapping[str, str]) -> int | None:
    """Work out and keep the verdicts of the shell scripts the owner's baseline holds; how many were kept, or None
    when it didn't (not the owner, no baseline, or the store can't be written). Only the owner may: a run's would
    vouch for its own scripts."""
    from scout.kb import script_baseline
    from scout.kb.script_files import _git

    if not store.is_owner_caller(env, vault):
        return None
    baseline = script_baseline.read(vault)
    listing = _git(vault, ["ls-tree", "-r", "-z", "HEAD", "--", f"{script_baseline.SCRIPTS_DIR}/"], env)
    head = _git(vault, ["rev-parse", "--verify", "HEAD"], env)
    if baseline is None or listing is None or head is None:
        return None
    run_env = {**env, "SCOUT_MODE": "dreaming", "SCOUT_READER": "autonomous", "SCOUT_RUN_START_HEAD": head.strip()}
    blob_of = {}
    for row in listing.split("\0"):
        meta, _, rel = row.partition("\t")
        if len(meta.split()) == 3:
            blob_of[rel] = meta.split()[2]
    data = _load() or {"schema": SCHEMA, "vaults": {}}
    # The scripts the last build walked and kept nothing for, by blob: walked again only when the blob, the engine or
    # the gate's switches changed (round 8 of #840), so a script too big to judge doesn't spend the budget each time.
    previous = data["vaults"].get(store.vault_key(vault))
    engine = _engine_version()
    denied_before: dict[str, dict[str, str]] = {}
    if isinstance(previous, dict) and previous.get("engine") == engine and previous.get("switches") == _switches():
        raw = previous.get("denied")
        if isinstance(raw, dict):
            for k, v in raw.items():
                if isinstance(k, str) and isinstance(v, dict) and all(isinstance(x, str) for x in v.values()):
                    denied_before[k] = {str(a): str(b) for a, b in v.items()}
    home = vault.resolve()
    entries: dict[str, Any] = {}
    denied: dict[str, dict[str, str]] = {}
    deadline = time.monotonic() + BUILD_BUDGET_S
    for rel in _build_order(vault, listing, baseline.blobs):
        before = denied_before.get(rel)
        # Unchanged since its last walk kept nothing: it, and every file that walk read (round 9 of #840).
        if (
            before
            and before.get(rel) == blob_of.get(rel)
            and _dep_blobs(home, [str(home / d) for d in before]) == before
        ):
            denied[rel] = before
            continue
        left = deadline - time.monotonic()
        if left <= 1.0:
            break  # past the budget: the rest stay walked live
        LAST_DEPS.clear()
        kept = _walk(vault, rel, run_env, min(WALK_CAP_S, left))  # each walk ends with its cap or the budget
        if kept is not None:
            entries[rel] = kept
        elif left > WALK_CAP_S:  # a walk cut short by the budget's end, not its cap, is tried again
            denied[rel] = {**LAST_DEPS, **_dep_blobs(home, [str(home / rel)])}
    data["vaults"][store.vault_key(vault)] = {
        "baseline": baseline.recorded,
        "switches": _switches(),
        "engine": engine,
        "entries": entries,
        "denied": denied,
    }
    return len(entries) if store.atomic_write_json(path(), data) else None


__all__ = ["Entry", "deps_unchanged", "lookup", "record"]
