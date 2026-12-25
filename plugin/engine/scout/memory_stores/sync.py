"""``scoutctl memory bind | sync | status | unbind``: one of the owner's agents keeps a copy of the notes it may read.

A binding ties one store to one ``delegate:<id>``. A sync makes the store hold exactly that delegate's view of the
vault's last commit (:mod:`scout.memory_stores.build`), and nothing goes the other way: what an agent writes there
reaches the vault only as a proposal the owner accepts (:mod:`scout.memory_stores.returned`, a command of its own).

**In order.** Deletes first, so a note made private, deleted or renamed leaves the store before anything new goes
in. A delegate the owner took out of ``privacy.delegates`` loses everything. A view that can't be built changes
nothing: an unreadable config is never taken for "nothing is visible".

**What Scout wrote stays what Scout wrote.** A file somebody changed is put back, and a change to a note
becomes a proposal the owner reviews (:mod:`scout.memory_stores.edits`). Their version is kept first, for
the owner, under the vault's git directory (:data:`EDITS_DIR`, never committed or pushed, and out of a run's reach),
because it may hold something worth having, or lines the agent may no longer read.

**Dying part-way is safe.** The refs about to be written are saved first (``StoreState.pending``), so the next sync
knows them as Scout's and finishes the job.

**The owner's, between runs.** Every command refuses in a scheduled run and for any reader but the owner
(``headless_gate``). Nothing starts a sync but the owner.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
import posixpath
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout import delegate_inbox as di
from scout import delegate_mirror as dm
from scout import delegate_proposals as dp
from scout import paths
from scout.delegate_view import View, ViewError, _git_dir, view
from scout.kb.privacy import is_delegate_id, load_policy
from scout.memory_stores import build, edits, ids, state
from scout.memory_stores.folder import FolderStore
from scout.memory_stores.letta import LettaStore
from scout.memory_stores.record import MemoryRecord
from scout.memory_stores.state import Row, StoreState
from scout.memory_stores.store import Binding, MemoryStore, StoreError, StoreWrite
from scout.repo_sync import RepoSyncError, _broken, git, headless_gate
from scout.safe_write import atomic_write_bytes_at, nofollow_dir

EDITS_DIR = "scout-memory-edits"  # under the vault's git directory, as the delegates' views are
EDITS_KEPT = 20  # syncs whose replaced files are kept, newest first


@dataclass
class Result:
    name: str
    delegate: str
    folder: str
    dry_run: bool = False
    notes: int = 0
    entities: int = 0
    added: int = 0
    updated: int = 0
    deleted: int = 0
    changed_there: list[str] = field(default_factory=list)  # files somebody changed or removed, now as Scout has them
    proposed: list[str] = field(default_factory=list)  # changes to notes there, now proposals for the owner's review
    would_propose: int = 0  # a dry run's
    not_proposed: dict[str, str] = field(default_factory=dict)  # the changes that are only kept, and why
    kept_in: str | None = None  # the folder holding what the changed ones said
    ids_added: int = 0
    needs_id: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)
    delegate_removed: bool = False
    keeps_history: bool = False  # what was deleted can still be found in the store's history

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _now() -> datetime:
    return datetime.now(UTC)


def _head(vault: Path) -> str | None:
    out = git(vault, "rev-parse", "-q", "--verify", "HEAD", check=False)
    return out.stdout.strip() if out.returncode == 0 else None


# ----- bind, status, unbind ---------------------------------------------------------------------------


def store_for(binding: Binding) -> FolderStore:
    return (LettaStore if binding.kind == "letta" else FolderStore)(Path(binding.folder))


def bind(
    vault: Path,
    name: str,
    delegate: str,
    folder: str,
    *,
    replace: bool = False,
    letta: bool = False,
    hosted: bool = False,
    env: Mapping[str, str] | None = None,
) -> Binding:
    """Tie ``<folder>/scout/`` to ``delegate``. Writes the marker and the agent's guide; the first sync fills it.
    ``letta``: the folder is a Letta agent's memory repository. ``hosted``: it may have a remote."""
    headless_gate(os.environ if env is None else env, "scoutctl memory bind")
    vault = vault.resolve()
    state.check_name(name)
    if not is_delegate_id(delegate) or load_policy(vault).delegate(f"delegate:{delegate}") is None:
        raise RepoSyncError(
            "delegate_not_listed",
            f"refused: {delegate} isn't listed under privacy.delegates in scout-config.yaml. That entry decides what "
            "the store may hold; see it first with: scoutctl delegate preview " + delegate,
        )
    path = Path(folder).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise RepoSyncError("bad_folder", f"refused: {folder} isn't a folder that exists, given by its full path")
    path = path.resolve()
    if dm._overlaps(path, vault):
        raise RepoSyncError("bad_folder", "refused: the folder is the vault, or inside it, or holds it")
    with state.locked(vault):
        ours = False  # the signed state says this very folder is this store's
        for other in state.names(vault):
            if other == name:
                ours = _may_replace(vault, name, path, "letta" if letta else "folder", replace)
            elif dm._overlaps(path, Path(state.load(vault, other).binding.folder)):
                raise RepoSyncError("folder_taken", f"refused: that folder is {other}'s; each store needs its own")
        binding = Binding(
            name=name,
            delegate=delegate,
            folder=str(path),
            bound_at=dm._now(),
            kind="letta" if letta else "folder",
            hosted=hosted,
        )
        store = store_for(binding)
        store.check(binding, dm._vault_mark(vault))
        if replace and (ours or store.marker() is not None):
            store.clear()
        elif not store.empty():
            raise RepoSyncError(
                "folder_in_use",
                f"refused: {path / 'scout'} already holds something. Move it aside or choose another folder; if "
                f"Scout marked it as this vault's {name} store, --replace clears it and starts over",
            )
        state.ensure_ignored(vault)
        store.prepare(binding, dm._vault_mark(vault, create=True))
        # What the owner already looked at stays looked at when the same agent's store starts over.
        old = state.load(vault, name) if ours else None
        same = old is not None and old.binding.delegate == delegate
        state.save(vault, StoreState(binding, returned=old.returned if old is not None and same else {}))
        store.finish(())
    return binding


def _may_replace(vault: Path, name: str, path: Path, kind: str, replace: bool) -> bool:
    """Refuse to bind ``name`` again unless the owner said so and it stays in its folder, of its kind: moving it
    would leave the old copy behind with nothing to delete it. False for a state file that
    can't be read, which says nothing."""
    if not replace:
        raise RepoSyncError("already_bound", f"refused: {name} is already bound; start it over with --replace")
    try:
        old = state.load(vault, name).binding
    except RepoSyncError:
        return False
    if (Path(old.folder), old.kind) != (path, kind):
        raise RepoSyncError(
            "already_bound",
            f"refused: {name} is bound to {old.folder} as a {old.kind} store. Run "
            f"scoutctl memory unbind {name} first: it deletes that copy",
        )
    return True


def unbind(vault: Path, name: str, *, keep_files: bool = False, env: Mapping[str, str] | None = None) -> Result:
    """Delete what Scout put in the store and forget it. ``keep_files`` leaves the files where they are."""
    headless_gate(os.environ if env is None else env, "scoutctl memory unbind")
    vault = vault.resolve()
    with state.locked(vault):
        st = state.load(vault, name)
        result = Result(name=name, delegate=st.binding.delegate, folder=st.binding.folder)
        if not keep_files:
            store = store_for(st.binding)
            # Taking the notes away is never refused for a remote that turned up since.
            store.check(dataclasses.replace(st.binding, hosted=True), dm._vault_mark(vault))
            _apply(vault, st, store, _Plan(delete=sorted(_ours(st))), result)
            store.release()
            store.finish(())
        state.forget(vault, name)
    return result


def status(vault: Path) -> list[dict[str, Any]]:
    """Each binding, what its store holds and whether the vault has moved on since."""
    vault = vault.resolve()
    head = _head(vault)
    out: list[dict[str, Any]] = []
    for name in state.names(vault):
        try:
            st = state.load(vault, name)
        except RepoSyncError as e:
            out.append({"name": name, "error": e.code, "message": e.message})
            continue
        store = store_for(st.binding)
        kinds = [key.split(":", 1)[0] for key in st.rows]
        out.append(
            {
                "name": name,
                "delegate": st.binding.delegate,
                "folder": st.binding.folder,
                "kind": st.binding.kind,
                "hosted": st.binding.hosted,
                "keeps_history": store.capabilities.keeps_history,
                "notes": kinds.count("note"),
                "entities": kinds.count("entity"),
                "last_sync": st.last_sync,
                "unfinished": bool(st.pending),
                "behind": st.last_head != head,
            }
        )
    return out


# ----- sync -------------------------------------------------------------------------------------------


@dataclass
class _Plan:
    delete: list[str] = field(default_factory=list)  # refs, in order
    update: list[StoreWrite] = field(default_factory=list)
    add: list[StoreWrite] = field(default_factory=list)
    index: list[StoreWrite] = field(default_factory=list)  # the store's own overview, written last and not counted
    rows: dict[str, Row] = field(default_factory=dict)  # the ledger once it is all done
    records: dict[str, MemoryRecord] = field(default_factory=dict)  # by the ref each is written at


def sync(
    vault: Path,
    name: str,
    *,
    dry_run: bool = False,
    add_ids: bool = False,
    env: Mapping[str, str] | None = None,
    store: MemoryStore | None = None,
) -> Result:
    """Make the store hold what its delegate sees of ``HEAD``. ``dry_run`` works it out and writes nothing.

    A note with no ``scout_id`` isn't sent: ``add_ids`` gives those one, in the vault, in commits of their own.
    ``store`` stands in for the binding's own (tests).
    """
    headless_gate(os.environ if env is None else env, "scoutctl memory sync")
    vault = vault.resolve()
    with state.locked(vault):
        st = state.load(vault, name)
        binding = st.binding
        result = Result(name=name, delegate=binding.delegate, folder=binding.folder, dry_run=dry_run)
        store = store or store_for(binding)
        result.keeps_history = store.capabilities.keeps_history
        store.check(binding, dm._vault_mark(vault))
        seen = _view(vault, binding.delegate)
        built = build.Built()
        if seen is None:
            result.delegate_removed = True
        else:
            known = {key.split(":", 1)[1]: row.path for key, row in st.rows.items() if key.startswith("note:")}
            built = build.build(seen, binding.delegate, known=known)
            if add_ids and built.needs_id and not dry_run:
                changed, why = ids.add(vault, built.needs_id)
                result.ids_added = len(changed)
                if changed:
                    seen = _view(vault, binding.delegate)
                    if seen is None:  # pragma: no cover - the config changed in the last second
                        raise RepoSyncError("busy", "refused: scout-config.yaml changed during the sync; run it again")
                    built = build.build(seen, binding.delegate, known=known)
                built.needs_id = [rel for rel in built.needs_id if rel not in why]
                built.skipped.update(why)
        records = built.records if store.capabilities.facts else build.fold_facts(built.records)
        if any(r.audience != binding.audience for r in records):  # pragma: no cover - build() cuts for this one
            raise StoreError("wrong_audience", f"refused: a record isn't cut for {binding.audience}")
        result.needs_id, result.skipped = built.needs_id, dict(sorted(built.skipped.items()))
        result.notes = sum(r.kind == "note" for r in records)
        result.entities = sum(r.kind == "entity" for r in records)
        plan = _plan(st, records, store, seen, vault)
        if not dry_run:
            store.prepare(binding, dm._vault_mark(vault))
        _apply(vault, st, store, plan, result)
        if not dry_run:
            store.finish([row.ref for row in plan.rows.values()])
            st.rows, st.pending = plan.rows, {}
            st.last_sync = dm._now()
            st.last_head = seen.head if seen is not None else _head(vault)
            state.save(vault, st)
    return result


def _view(vault: Path, delegate: str) -> View | None:
    """``delegate``'s view, or None when a config that reads whole no longer lists it. Refuses when it can't tell."""
    try:
        return view(vault, delegate)
    except ViewError as e:
        policy = load_policy(vault)
        read = paths.config_path(vault).is_file() and not _broken(policy)
        if read and policy.delegate(f"delegate:{delegate}") is None:
            return None
        raise RepoSyncError(e.code, f"refused: {e}. Nothing in the store was changed") from e


def _ours(st: StoreState) -> set[str]:
    return {row.ref for row in st.rows.values()} | set(st.pending)


def _plan(st: StoreState, records: list[MemoryRecord], store: MemoryStore, seen: View | None, vault: Path) -> _Plan:
    plan = _Plan()
    commit = seen.head[:12] if seen is not None else ""
    at = git(vault, "show", "-s", "--format=%cI", seen.head).stdout.strip() if seen is not None else ""
    held: list[tuple[MemoryRecord, StoreWrite]] = []
    for record in records:
        old = st.rows.get(record.key)
        content = record.content_hash
        if old is not None and old.content_hash == content:
            stamped = dataclasses.replace(record, version=old.version, recorded_at=old.recorded_at, commit=old.commit)
        else:
            version = old.version + 1 if old is not None else 1
            stamped = dataclasses.replace(record, version=version, recorded_at=at, commit=commit)
        write = store.from_record(stamped)
        held.append((stamped, write))
        plan.records[write.ref] = stamped
        (plan.add if old is None else plan.update).append(write)
        plan.rows[record.key] = Row(
            ref=write.ref,
            digest=write.digest,
            content_hash=content,
            version=stamped.version,
            recorded_at=stamped.recorded_at,
            commit=stamped.commit,
            path=record.path,
        )
    for write in store.index(held) if held else ():
        key = f"index:{write.ref}"
        old = st.rows.get(key)
        same = old is not None and old.digest == write.digest
        plan.index.append(write)
        plan.rows[key] = Row(
            write.ref, write.digest, write.digest, (old.version if old else 0) + (not same), at, commit, ""
        )
    plan.delete = sorted(_ours(st) - {row.ref for row in plan.rows.values()})
    return plan


def _apply(vault: Path, st: StoreState, store: MemoryStore, plan: _Plan, result: Result) -> None:
    """Bring the store to ``plan``: deletes, then what changed in the vault, then the agent's changes put back.

    In that order, so text the agent may no longer read is gone before anything it wrote is compared or proposed."""
    written = {row.ref: row.digest for row in st.rows.values()}
    keep = _Keeper(vault, st.binding.name)

    def foreign(ref: str, now: str) -> bool:
        return now not in (written.get(ref), st.pending.get(ref))

    for ref in plan.delete:
        now = store.digest(ref)
        if now is None:
            continue
        if foreign(ref, now):
            result.changed_there.append(ref)
            if not result.dry_run:
                keep(ref, store.read(ref))
        if not result.dry_run:
            store.delete(ref)
        result.deleted += 1

    writes = [(w, store.digest(w.ref)) for w in (*plan.update, *plan.add, *plan.index)]
    writes = [(w, now) for w, now in writes if now != w.digest]
    before, planned = dict(st.pending), {**st.pending, **{w.ref: w.digest for w, _now in writes}}

    def save() -> None:
        st.pending = planned
        state.save(vault, st)
        st.pending = before  # what a foreign file is judged by: a planned write isn't there yet

    if not result.dry_run and writes:
        save()
    new, overview = {w.ref for w in plan.add}, {w.ref for w in plan.index}
    put_back: list[tuple[StoreWrite, bytes | None]] = []
    for w, now in writes:
        same = written.get(w.ref) == w.digest  # the vault's note is the one Scout copied
        if now is None and same:
            result.changed_there.append(w.ref)  # somebody removed it
        elif now is not None and foreign(w.ref, now):
            result.changed_there.append(w.ref)
            theirs = store.read(w.ref)
            if not result.dry_run:
                keep(w.ref, theirs)
            if same:
                put_back.append((w, theirs))
                continue
            if w.ref in plan.records:
                result.not_proposed[w.ref] = "the note has changed in the vault since"
        elif w.ref in new:
            result.added += 1
        elif w.ref not in overview:
            result.updated += 1
        if not result.dry_run:
            store.upsert(w)
    # Saved before the copies are put back, so a sync that fails there doesn't propose the same change again.
    if _offer(vault, st, plan, put_back, result):
        save()
    if not result.dry_run:
        for w, _theirs in put_back:
            store.upsert(w)
    result.kept_in = keep.finish()


def _offer(
    vault: Path,
    st: StoreState,
    plan: _Plan,
    changed: list[tuple[StoreWrite, bytes | None]],
    result: Result,
) -> bool:
    """Propose each change to a note Scout copied, before the copy is put back; whether ``st`` changed. A change that
    can't be proposed, or an inbox that can't take it, never stops the sync: the agent's version is kept either way."""
    when = _now()
    new: dict[str, tuple[str, dp.Proposal]] = {}
    replaced: dict[str, str] = {}
    compared = 0
    for w, theirs in changed:
        record = plan.records.get(w.ref)
        if record is None:  # the store's own overview
            continue
        if compared >= edits.MAX_PER_SYNC:  # whatever became of those: it is comparing that takes time
            result.not_proposed[w.ref] = f"more than {edits.MAX_PER_SYNC} notes were changed at once"
            continue
        compared += 1
        made = edits.propose(vault, st.binding, record, w.data, theirs, when)
        if isinstance(made, str):
            result.not_proposed[w.ref] = made
            continue
        key, file = edits.digest(w.ref, made), f"scout/{w.ref}"
        replaced |= {d: r["ulid"] for d, r in st.returned.items() if r["file"] == file and d != key}
        if key in st.returned:
            result.not_proposed[w.ref] = "it was proposed before"
        else:
            new[key] = (file, made)
    if result.dry_run or not (new or replaced):
        result.would_propose = len(new)
        return False
    try:
        gone = di.take_local(
            vault, st.binding.delegate, [m for _f, m in new.values()], withdraw=replaced.values(), now=when
        )
    except (RepoSyncError, OSError) as e:
        why = e.message if isinstance(e, RepoSyncError) else str(e)
        result.not_proposed |= {file.removeprefix("scout/"): why for file, _m in new.values()}
        return False
    for key, ulid in replaced.items():
        if ulid in gone:
            del st.returned[key]
    for key, (file, made) in new.items():
        st.returned[key] = {"file": file, "ulid": made.id, "at": di._stamp(when)}
        result.proposed.append(made.id)
    return True


class _Keeper:
    """What somebody else wrote where Scout is about to write or delete, kept for the owner in the vault's git
    directory: ``scout-memory-edits/<store>/<time>/<ref>``."""

    def __init__(self, vault: Path, name: str) -> None:
        self.vault = vault
        self.name = name
        self.base: Path | None = None
        self.stamp = _now().strftime("%Y%m%dT%H%M%S%fZ")

    def __call__(self, ref: str, data: bytes | None) -> None:
        if data is None:  # a link, a folder, or too large to be a note: there is no text to keep
            return
        try:
            self.base = _git_dir(self.vault)
            parts = [EDITS_DIR, self.name, self.stamp, *[p for p in posixpath.dirname(ref).split("/") if p]]
            with nofollow_dir(self.base, parts, create=True) as fd:
                assert fd is not None
                atomic_write_bytes_at(fd, posixpath.basename(ref), data, mode=0o600, fsync=False)
        except (OSError, ViewError) as e:
            raise RepoSyncError(
                "cannot_keep", f"refused: {ref} was changed in the store and that version can't be kept ({e})"
            ) from e

    def finish(self) -> str | None:
        """Where they are, when there are any; older syncs' past :data:`EDITS_KEPT` are dropped."""
        if self.base is None:
            return None
        folder = self.base / EDITS_DIR / self.name
        with contextlib.suppress(OSError):
            for old in sorted((p for p in folder.iterdir() if p.is_dir()), reverse=True)[EDITS_KEPT:]:
                shutil.rmtree(old, ignore_errors=True)
        return str(folder / self.stamp)
