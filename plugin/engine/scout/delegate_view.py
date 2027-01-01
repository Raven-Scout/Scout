"""A delegate's view: exactly what its mirror would hold, as a folder every read can serve (#550 V2, #1039 §9.2).

A delegate reads the vault two ways: through its mirror (a clone of what :func:`scout.delegate_mirror.plan`
builds from the vault's ``HEAD``), and live on the laptop (``scoutctl mcp serve``'s tools, ``scoutctl query``,
``scoutctl kb read | search | files | stat`` with ``SCOUT_READER=delegate:<id>``). The live reads used to read
the working tree: text the owner hadn't committed, and lines that name a note hidden from the delegate, which
the mirror leaves out. So a hidden note's name, or a draft, could reach the delegate live although its mirror
hid it.

Now the live reads serve the view: the same :func:`~scout.delegate_mirror.plan` of ``HEAD`` the next sync
would push, written into a folder under the vault's git directory (never the working tree, never a commit).
Each read verb then runs over that folder as it would in a mirror clone, so the two can't drift: one plan, one
redaction (:func:`~scout.delegate_mirror.redact_lines`, which also drops the frontmatter keys no delegate is
served, :data:`~scout.delegate_mirror.DELEGATE_DROPPED_KEYS`). Uncommitted text is never served: the mirror
holds commits only, and so does the view.

A view is rebuilt when anything the plan reads changes (:func:`_key`): ``HEAD``, the live ``scout-config.yaml``,
the owner's trust grants, the shared-reads ledger, the code. The key and the plan read one snapshot of the live
config and the grants (:func:`_snapshot`), so a grant or an edit landing mid-build can't leave a view built under
one policy kept under another's key. Files unchanged since the last view are hard-linked from it, and their
privacy-index entries carried over (re-keyed to the link's own stat), so a new commit costs one plan and the
changed files. A view's folder holds a ``.git`` file pointing nowhere: git run in it finds no repository, never
the vault's. A symlink is written to its normalised target, never its committed text, so it can't climb out of
the view through another link.

Who reads through a view (:func:`view_reader`): a ``delegate:<id>`` reader the live policy lists, reading a
vault (not a mirror clone or a view, which already hold only its view). Not the owner's own agent (``profile:
owner`` with the owner's grant): it reads the vault live by design, local-only paths included, which no mirror
ever holds. Every other reader (owner, autonomous, ``elsewhere``) reads the vault as before.

A view that can't be built (the committed ``scout-config.yaml`` doesn't list the delegate, a broken overlay, an
unreadable shared-reads ledger, a vault with no commits, a folder that can't be written) is :class:`ViewError`:
the read is refused, never served from the working tree.

An agent that may be a delegate is never read as ``elsewhere`` instead (:func:`held_as_delegate`): when the
config committed at ``HEAD`` lists it but the live one doesn't (unparseable, ``privacy:`` renamed, the entry
dropped), its reads are refused too.
"""

from __future__ import annotations

import contextlib
import fcntl
import functools
import hashlib
import json
import os
import posixpath
import shutil
import stat
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from scout.safe_write import atomic_write_bytes_at, nofollow_dir

if TYPE_CHECKING:
    from scout.kb.privacy import Policy

VIEWS_DIR = "scout-delegate-views"  # under the vault's git directory: never walked, never committed or pushed
MARKER = ".scout-delegate-view.json"  # in a finished view: what it was built from, and its files
SCHEMA_VERSION = 1
KEEP = 3  # finished views kept per delegate: a read still running in an older one keeps its folder
STALE_BUILD_S = 3600.0  # a half-built view this old was left by a build that died


class ViewError(Exception):
    """The delegate's view can't be built, so it may read nothing: ``code`` a stable word."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class View:
    """One delegate's view of one vault commit: the folder its reads run over, and the files it holds."""

    root: Path
    head: str
    paths: frozenset[str]


def is_mirror(folder: Path) -> bool:
    """Whether ``folder`` is a delegate mirror clone or a view: it holds only one delegate's view already."""
    from scout.delegate_mirror import MANIFEST_PATH

    try:
        doc = json.loads((folder / MANIFEST_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(doc, dict) and doc.get("generator") == "scoutctl delegate sync"


def is_view(folder: Path) -> bool:
    """Whether ``folder`` is a finished view: Scout's own files, hard-linked only to the same delegate's other views."""
    return folder.parent.parent.name == VIEWS_DIR and (folder / MARKER).is_file()


def view_reader(vault: Path, reader: str) -> str | None:
    """The delegate whose view serves ``reader``'s reads of ``vault``, or None when it reads ``vault`` itself."""
    from scout.kb.privacy import load_policy
    from scout.kb.reader import delegate_id

    delegate = delegate_id(reader)
    if delegate is None or is_mirror(vault):
        return None
    rule = load_policy(vault).delegate(reader)
    if rule is None or rule.owner:  # unlisted: it sees nothing anyway; the owner's own agent reads live
        return None
    return delegate


def root_for(vault: Path, reader: str) -> Path:
    """The folder ``reader``'s reads of ``vault`` run over: its view for a delegate (:func:`view_reader`), else
    ``vault``. :class:`ViewError` when the view can't be built."""
    delegate = view_reader(vault, reader)
    return vault if delegate is None else view(vault, delegate).root


def view_for(vault: Path, reader: str) -> View | None:
    """``reader``'s :class:`View` of ``vault``, or None when it reads ``vault`` itself."""
    delegate = view_reader(vault, reader)
    return None if delegate is None else view(vault, delegate)


def held_as_delegate(vault: Path, delegate: str) -> bool:
    """Whether anything but the live config says ``delegate`` is (or was) a delegate of ``vault``, so it may
    never read as ``elsewhere`` (the working tree): a ``scout-config.yaml`` committed at any point of ``HEAD``'s
    history listed it (removing a delegate never widens what its token reads), or the one at ``HEAD`` is missing
    or can't be read whole (nothing can say it isn't one). False only when the history says it never was one,
    or there is no history (a vault with no commits, or no repository): then the live config alone decides."""
    history = _config_history(vault)
    return history is not None and (history.unreadable or delegate in history.delegates)


@dataclass(frozen=True)
class _History:
    head: str
    delegates: frozenset[str]  # every id any committed scout-config.yaml up to head listed
    unreadable: bool  # head's scout-config.yaml is missing or doesn't load whole


_HISTORY: dict[str, _History] = {}
_HISTORY_LOCK = threading.Lock()


def _git_out(vault: Path, *args: str, stdin: bytes | None = None) -> bytes | None:
    proc = subprocess.run(["git", "-C", str(vault), *args], input=stdin, capture_output=True, check=False)
    return proc.stdout if proc.returncode == 0 else None


def _config_history(vault: Path) -> _History | None:
    """:class:`_History` of ``vault``'s ``HEAD``; None when there is none. Kept per vault in this process and
    extended from the last ``HEAD`` it saw, so a long-running server reads each config commit once."""
    from scout import paths
    from scout.kb.privacy import policy_from_config_text

    out = _git_out(vault, "rev-parse", "--verify", "-q", "HEAD^{commit}")
    if out is None:
        return None
    head = out.decode().strip()
    key = str(vault.resolve())
    with _HISTORY_LOCK:
        known = _HISTORY.get(key)
        if known is not None and known.head == head:
            return known
        since = [f"^{known.head}"] if known is not None else []  # an unrelated old head only adds ids: safe
        # --full-history: a side branch that listed an id and dropped it again, merged back, still counts
        revs = _git_out(vault, "rev-list", "--full-history", head, *since, "--", paths.VAULT_MARKER)
        if revs is None:
            return None
        wanted = [r for r in revs.decode().split() if r]
        ids = set(known.delegates) if known is not None else set()
        texts = _blobs(vault, [*wanted, head], paths.VAULT_MARKER)
        for rev in wanted:
            text = texts.get(rev)
            if text is not None:
                ids.update(d.id for d in policy_from_config_text(text).delegates)
        at_head = texts.get(head)
        unreadable = at_head is None or "privacy-overlay-unreadable" in policy_from_config_text(at_head).warnings
        history = _History(head, frozenset(ids), unreadable)
        _HISTORY[key] = history
        return history


def _blobs(vault: Path, revs: list[str], rel: str) -> dict[str, str]:
    """``rev -> text`` of ``rel`` at each of ``revs`` (one ``git cat-file --batch``); a rev without it is left out."""
    if not revs:
        return {}
    out = _git_out(vault, "cat-file", "--batch", stdin="".join(f"{r}:{rel}\n" for r in revs).encode())
    texts: dict[str, str] = {}
    if out is None:
        return texts
    pos = 0
    for rev in revs:
        nl = out.find(b"\n", pos)
        if nl < 0:
            break
        header = out[pos:nl].split()
        pos = nl + 1
        if len(header) != 3 or header[1] != b"blob":
            continue  # "<rev>:<rel> missing": no such file at that commit
        size = int(header[2])
        texts[rev] = out[pos : pos + size].decode("utf-8", errors="replace")
        pos += size + 1
    return texts


# ----- building ----------------------------------------------------------------------------------


def _git_dir(vault: Path) -> Path:
    proc = subprocess.run(
        ["git", "-C", str(vault), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise ViewError("not_a_repository", "the vault isn't a git repository, so it has no commits to show")
    return Path(proc.stdout.strip())


def _snapshot(vault: Path) -> tuple[bytes | None, Policy]:
    """The live ``scout-config.yaml`` and the policy read from those very bytes, with the owner's grants as they
    are now: :func:`_key` and the plan both use this one read (:func:`scout.kb.privacy.load_policy`'s rules)."""
    from scout import paths
    from scout.kb.privacy import load_policy, policy_from_config_text, with_owner_grants

    try:
        data = paths.config_path(vault).read_bytes()
    except FileNotFoundError:
        return None, load_policy(None)
    except OSError:
        return b"", load_policy(None)  # unreadable: the engine default, which lists no delegate
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return data, load_policy(None)
    return data, with_owner_grants(policy_from_config_text(text), vault)


@functools.cache
def _code() -> str:
    """A hash of the code a view depends on beyond the scan's (``_matcher_source``): a dev checkout changes it
    without a version bump, and a view made by other code must not be reused."""
    from scout import delegate_mirror, repo_sync
    from scout.kb import lint_config, read

    h = hashlib.sha256(delegate_mirror._matcher_source().encode())
    for module in (delegate_mirror, repo_sync, lint_config, read):
        with contextlib.suppress(OSError, TypeError):
            h.update(Path(str(module.__file__)).read_bytes())
    with contextlib.suppress(OSError):
        h.update(Path(__file__).read_bytes())
    return h.hexdigest()


def _key(vault: Path, delegate: str, head: str, config: bytes | None, policy: Policy) -> str:
    """Everything the plan of ``head`` reads besides ``head``'s own tree: equal keys, equal views. ``config`` and
    ``policy`` are one :func:`_snapshot`, the one the plan is then built under."""
    import scout
    from scout.kb import outbound
    from scout.kb.read import policy_hash

    h = hashlib.sha256()
    h.update(json.dumps([SCHEMA_VERSION, scout.__version__, _code(), delegate, head]).encode())
    h.update(b"c\0-" if config is None else b"c\0" + config)
    # The owner's grants aren't in the policy's JSON (DelegateRule.trusted), so not in its hash: key them apart.
    trusted = sorted(d.id for d in policy.delegates if d.trusted)
    h.update(f"\np\0{policy_hash(policy)}\nt\0{','.join(trusted)}\n".encode())
    ledger = vault / outbound.LEDGER_DIR
    with contextlib.suppress(OSError):
        for f in sorted(ledger.iterdir()):
            st = f.stat()
            h.update(f"l\0{f.name}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def _finished(folder: Path, key: str) -> View | None:
    try:
        doc = json.loads((folder / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("key") != key or not isinstance(doc.get("files"), dict):
        return None
    return View(folder, str(doc.get("head")), frozenset(doc["files"]))


@contextlib.contextmanager
def _locked(base: Path) -> Iterator[None]:
    """One build per delegate at a time, across threads and processes (each open of the lock file is its own)."""
    from scout.safe_write import open_lock

    base.mkdir(parents=True, exist_ok=True)
    with open_lock(base / ".lock") as fh:  # never through a link or a hard link put at the lock's name
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def view(vault: Path, delegate: str) -> View:
    """``delegate``'s view of ``vault``'s ``HEAD``: the finished one when nothing it depends on changed, else a
    new one built from :func:`scout.delegate_mirror.plan`. :class:`ViewError` when it can't be: a folder that
    can't be written included, never an ``OSError``."""
    from scout.delegate_mirror import _head
    from scout.repo_sync import RepoSyncError

    try:
        base = _git_dir(vault) / VIEWS_DIR / delegate
        try:
            head = _head(vault)
        except RepoSyncError as e:
            raise ViewError(e.code, str(e.message).removeprefix("refused: ")) from e
        config, policy = _snapshot(vault)
        key = _key(vault, delegate, head, config, policy)
        folder = base / f"{head[:12]}-{key[:16]}"
        done = _finished(folder, key)
        if done is not None:
            return done
        with _locked(base):
            done = _finished(folder, key)  # another call built it while this one waited
            carried: Carried | None = None
            if done is None:
                done, carried = _build(vault, delegate, head, key, base, folder, policy)
            _prune(base, keep=folder)
            if carried is not None:  # after the prune: unlinking the old views' copies changed the files' ctime too
                _rekey(folder, carried)
        return done
    except OSError as e:
        raise ViewError("view_unwritable", f"the delegate's view couldn't be written: {e.strerror or e}") from e


def _previous(base: Path) -> tuple[Path, dict[str, str]] | None:
    """The newest finished view, and its ``path -> sha256`` of each file, to link unchanged files from."""
    best: tuple[float, Path, dict[str, str]] | None = None
    with contextlib.suppress(OSError):
        for folder in base.iterdir():
            if folder.name.startswith(".") or not folder.is_dir():
                continue
            try:
                doc = json.loads((folder / MARKER).read_text(encoding="utf-8"))
                at = (folder / MARKER).stat().st_mtime
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict) and isinstance(doc.get("files"), dict) and (best is None or at > best[0]):
                best = (at, folder, {str(k): str(v) for k, v in doc["files"].items()})
    return None if best is None else (best[1], best[2])


Carried = tuple[str, dict[str, dict[str, Any]]]  # a privacy index's policy hash, and its entries for the linked files


def _build(
    vault: Path, delegate: str, head: str, key: str, base: Path, folder: Path, policy: Policy
) -> tuple[View, Carried | None]:
    """The view, and the last view's privacy-index entries of the files it hard-linked from that one
    (:func:`_rekey` writes them once the old views are pruned)."""
    from scout import delegate_mirror as dm
    from scout.repo_sync import POLICY_PATH, RepoSyncError

    blobs = dm.BlobReader(vault)
    tmp = base / f".build-{uuid.uuid4().hex}"
    try:
        try:  # under the snapshot the key was made from: never a policy loaded again in between
            the_plan = dm.plan(vault, head, delegate, blobs, memo=dm.ScanMemo.load(vault, delegate), live=policy)[0]
        except RepoSyncError as e:
            raise ViewError(e.code, str(e.message).removeprefix("refused: ")) from e
        prev = _previous(base)
        tmp.mkdir(parents=True)
        # Every write below goes through scout.safe_write, by a folder fd opened from tmp down with O_NOFOLLOW: a
        # link put anywhere in the build (or a symlink the plan itself holds) is refused, never written through.
        _write(tmp, ".git", b"gitdir: .no-repository\n")  # git here finds no repository
        files: dict[str, str] = {}
        linked: set[str] = set()
        links: list[tuple[str, str]] = []
        by_folder: dict[str, list[dm.MirrorFile]] = {}
        for f in the_plan.files:
            by_folder.setdefault(posixpath.dirname(f.path), []).append(f)
        for folder_rel, planned in by_folder.items():
            with nofollow_dir(tmp, _parts(folder_rel), create=True) as fd:
                assert fd is not None
                for f in planned:
                    name = posixpath.basename(f.path)
                    data = f.data if f.data is not None else blobs.read(f.sha)
                    if f.mode == dm.SYMLINK_MODE:
                        target = _link_text(f.path, data)
                        if target is not None:
                            links.append((f.path, target))  # made last: no file is written past one
                        continue
                    digest = hashlib.sha256(data).hexdigest()
                    files[f.path] = digest
                    if prev is not None and prev[1].get(f.path) == digest and _hard_link(prev[0] / f.path, fd, name):
                        linked.add(f.path)
                        continue
                    atomic_write_bytes_at(fd, name, data, mode=0o755 if f.mode == "100755" else None, fsync=False)
        for rel, target in links:
            with nofollow_dir(tmp, _parts(posixpath.dirname(rel)), create=True) as fd:
                assert fd is not None
                os.symlink(target, posixpath.basename(rel), dir_fd=fd)
        # What an engine in a mirror clone reads besides the files: its policy and its manifest. Not the clone's
        # AGENTS.md and CLAUDE.md, which tell an agent how to use a clone, not anything about the vault.
        generated = {POLICY_PATH: the_plan.policy_document(), dm.MANIFEST_PATH: the_plan.manifest()}
        for rel, data in generated.items():
            _write(tmp, rel, data)
        carried = _carried(prev[0], linked) if prev is not None and linked else None
        marker = {"schema_version": SCHEMA_VERSION, "key": key, "head": head, "files": files}
        _write(tmp, MARKER, json.dumps(marker, sort_keys=True).encode("utf-8"))
        try:
            tmp.rename(folder)
        except OSError:  # pragma: no cover - the lock makes this the only build of this folder
            shutil.rmtree(tmp, ignore_errors=True)
        built = _finished(folder, key)
        if built is None:  # pragma: no cover - just written
            raise ViewError("view_unwritable", "the delegate's view couldn't be written")
        return built, carried
    finally:
        blobs.close()
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


def _parts(folder_rel: str) -> list[str]:
    return [p for p in folder_rel.split("/") if p]


def _write(tmp: Path, rel: str, data: bytes) -> None:
    """Write ``rel`` under ``tmp`` with :func:`scout.safe_write.atomic_write_bytes_at`, from a folder fd opened with
    ``O_NOFOLLOW`` at every level below ``tmp``."""
    with nofollow_dir(tmp, _parts(posixpath.dirname(rel)), create=True) as fd:
        assert fd is not None
        atomic_write_bytes_at(fd, posixpath.basename(rel), data, fsync=False)


def _hard_link(source: Path, dir_fd: int, name: str) -> bool:
    """Hard-link the last view's ``source`` as ``name`` in ``dir_fd``, keeping it only when it is a regular file
    (a link put at ``source`` is linked as itself, never followed, and then removed). False when it isn't kept."""
    try:
        os.link(source, name, dst_dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return False
    try:
        kept = stat.S_ISREG(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode)
    except OSError:
        kept = False
    if not kept:
        with contextlib.suppress(OSError):
            os.unlink(name, dir_fd=dir_fd)
    return kept


def _link_text(rel: str, target: bytes) -> str | None:
    """What a view writes for the symlink at ``rel``: its target normalised from the link's own folder (the plan
    kept it only when that is a mirrored folder), never its committed text, whose ``..`` could pass through
    another link and out of the view. None for a target that leaves the view."""
    name = target.decode("utf-8", errors="replace")
    if name.startswith("/"):
        return None
    folder = posixpath.dirname(rel)
    resolved = posixpath.normpath(posixpath.join(folder, name))
    if resolved in (".", "..") or resolved.startswith("../"):
        return None
    return posixpath.relpath(resolved, folder or ".")


def _carried(prev: Path, linked: set[str]) -> Carried | None:
    """``prev``'s privacy-index entries of the files hard-linked from it: the same text, so the same facts."""
    from scout.kb.read import INDEX_FILENAME, _read_index

    policy, entries = _read_index(prev / ".scout-cache" / INDEX_FILENAME)
    kept = {rel: entry for rel, entry in entries.items() if rel in linked and isinstance(entry, dict)}
    return None if policy is None or not kept else (policy, kept)


def _rekey(folder: Path, carried: Carried) -> None:
    """Write ``carried`` as ``folder``'s privacy index, each entry keyed to its file's stat now: linking (and
    pruning the views that shared the file) changed its ctime, which the index key holds. Best effort."""
    from scout.kb.read import INDEX_FILENAME, _stat_key, _write_index

    policy, entries = carried
    files: dict[str, Any] = {}
    for rel, entry in entries.items():
        with contextlib.suppress(OSError):
            files[rel] = {**entry, "key": _stat_key(os.stat(folder / rel))}
    if files:
        _write_index(folder / ".scout-cache" / INDEX_FILENAME, policy, files)


def _prune(base: Path, keep: Path) -> None:
    """Drop all but the newest :data:`KEEP` finished views (and ``keep``), and half-built ones a dead build left."""
    finished: list[tuple[float, Path]] = []
    now = time.time()
    with contextlib.suppress(OSError):
        for folder in base.iterdir():
            if not folder.is_dir():
                continue
            if folder.name.startswith(".build-"):
                with contextlib.suppress(OSError):
                    if now - folder.stat().st_mtime > STALE_BUILD_S:
                        shutil.rmtree(folder, ignore_errors=True)
                continue
            if folder.name.startswith("."):
                continue
            with contextlib.suppress(OSError):
                finished.append((folder.stat().st_mtime, folder))
    finished.sort(reverse=True)
    for _at, folder in finished[KEEP:]:
        if folder != keep:
            shutil.rmtree(folder, ignore_errors=True)
