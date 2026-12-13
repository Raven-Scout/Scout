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
the owner's trust grants, the shared-reads ledger, the engine. Files unchanged since the last view are
hard-linked from it, and its privacy index carried over, so a new commit costs one plan and the changed files.
A view's folder holds a ``.git`` file pointing nowhere: git run in it finds no repository, never the vault's.

Who reads through a view (:func:`view_reader`): a ``delegate:<id>`` reader the live policy lists, reading a
vault (not a mirror clone or a view, which already hold only its view). Not the owner's own agent (``profile:
owner`` with the owner's grant): it reads the vault live by design, local-only paths included, which no mirror
ever holds. Every other reader (owner, autonomous, ``elsewhere``) reads the vault as before.

A view that can't be built (the committed ``scout-config.yaml`` doesn't list the delegate, a broken overlay, an
unreadable shared-reads ledger, a vault with no commits) is :class:`ViewError`: the read is refused, never
served from the working tree.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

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


# ----- building ----------------------------------------------------------------------------------


def _git_dir(vault: Path) -> Path:
    proc = subprocess.run(
        ["git", "-C", str(vault), "rev-parse", "--absolute-git-dir"], capture_output=True, text=True, check=False
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise ViewError("not_a_repository", "the vault isn't a git repository, so it has no commits to show")
    return Path(proc.stdout.strip())


def _key(vault: Path, delegate: str, head: str) -> str:
    """Everything the plan of ``head`` reads besides ``head``'s own tree: equal keys, equal views."""
    import scout
    from scout import paths
    from scout.delegate_mirror import _matcher_source
    from scout.kb import outbound
    from scout.kb.privacy import load_policy
    from scout.kb.read import policy_hash

    h = hashlib.sha256()
    h.update(json.dumps([SCHEMA_VERSION, scout.__version__, _matcher_source(), delegate, head]).encode())
    try:
        h.update(b"c\0" + paths.config_path(vault).read_bytes())
    except OSError:
        h.update(b"c\0-")
    h.update(f"\np\0{policy_hash(load_policy(vault))}\n".encode())  # the trust grants are in it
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
    base.mkdir(parents=True, exist_ok=True)
    with (base / ".lock").open("a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def view(vault: Path, delegate: str) -> View:
    """``delegate``'s view of ``vault``'s ``HEAD``: the finished one when nothing it depends on changed, else a
    new one built from :func:`scout.delegate_mirror.plan`."""
    from scout.delegate_mirror import _head
    from scout.repo_sync import RepoSyncError

    base = _git_dir(vault) / VIEWS_DIR / delegate
    try:
        head = _head(vault)
    except RepoSyncError as e:
        raise ViewError(e.code, str(e.message).removeprefix("refused: ")) from e
    key = _key(vault, delegate, head)
    folder = base / f"{head[:12]}-{key[:16]}"
    done = _finished(folder, key)
    if done is not None:
        return done
    with _locked(base):
        done = _finished(folder, key)  # another call built it while this one waited
        if done is None:
            done = _build(vault, delegate, head, key, base, folder)
        _prune(base, keep=folder)
    return done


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


def _build(vault: Path, delegate: str, head: str, key: str, base: Path, folder: Path) -> View:
    from scout import delegate_mirror as dm
    from scout.kb.read import INDEX_FILENAME
    from scout.repo_sync import POLICY_PATH, RepoSyncError

    blobs = dm.BlobReader(vault)
    tmp = base / f".build-{uuid.uuid4().hex}"
    try:
        try:
            the_plan = dm.plan(vault, head, delegate, blobs, memo=dm.ScanMemo.load(vault, delegate))[0]
        except RepoSyncError as e:
            raise ViewError(e.code, str(e.message).removeprefix("refused: ")) from e
        prev = _previous(base)
        tmp.mkdir(parents=True)
        (tmp / ".git").write_text("gitdir: .no-repository\n", encoding="utf-8")  # git here finds no repository
        files: dict[str, str] = {}
        for f in the_plan.files:
            dest = tmp / f.path
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = f.data if f.data is not None else blobs.read(f.sha)
            if f.mode == dm.SYMLINK_MODE:
                os.symlink(data.decode("utf-8"), dest)
                continue
            digest = hashlib.sha256(data).hexdigest()
            files[f.path] = digest
            if prev is not None and prev[1].get(f.path) == digest:
                with contextlib.suppress(OSError):
                    os.link(prev[0] / f.path, dest)
                    continue
            dest.write_bytes(data)
            if f.mode == "100755":
                dest.chmod(0o755)
        # What an engine in a mirror clone reads besides the files: its policy and its manifest. Not the clone's
        # AGENTS.md and CLAUDE.md, which tell an agent how to use a clone, not anything about the vault.
        generated = {POLICY_PATH: the_plan.policy_document(), dm.MANIFEST_PATH: the_plan.manifest()}
        for rel, data in generated.items():
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_bytes(data)
        if prev is not None:  # the privacy index: entries of hard-linked files stay good (same inode and times)
            index = prev[0] / ".scout-cache" / INDEX_FILENAME
            if index.is_file():
                (tmp / ".scout-cache").mkdir(exist_ok=True)
                with contextlib.suppress(OSError):
                    shutil.copy2(index, tmp / ".scout-cache" / INDEX_FILENAME)
        marker = {"schema_version": SCHEMA_VERSION, "key": key, "head": head, "files": files}
        (tmp / MARKER).write_text(json.dumps(marker, sort_keys=True), encoding="utf-8")
        try:
            tmp.rename(folder)
        except OSError:  # pragma: no cover - the lock makes this the only build of this folder
            shutil.rmtree(tmp, ignore_errors=True)
        built = _finished(folder, key)
        if built is None:  # pragma: no cover - just written
            raise ViewError("view_unwritable", "the delegate's view couldn't be written")
        return built
    finally:
        blobs.close()
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)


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
