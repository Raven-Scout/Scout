"""The run broker's ``engine_clone`` verb: make a scheduled run's clone of Scout's repository for it.

A run may improve Scout itself in a clone under ``~/.scout-worktrees/<name>`` (phases/core/git-setup.md), but the
write sandbox refuses every repository's ``.git/config`` and ``.git/hooks/`` (:mod:`scout.sandbox.profile`), so a
sandboxed run can't make one. The broker makes it for the run, outside the sandbox:

1. **The name** is lowercase kebab-case, at most 41 characters (:data:`scout.sandbox.engine_push.NAME`, within
   ``[a-z0-9][a-z0-9-]{0,40}``), the same one ``engine push`` takes.
2. **The folder.** ``~/.scout-worktrees`` and the clone's folder are real folders, reached through no symlink from
   the filesystem's root. A clone that is already there is handed back only if it passes ``engine push``'s own
   clone checks (:func:`scout.sandbox.engine_push.check_clone`), made in this run for a run's broker (``engine
   push`` refuses an older one); any other folder there is refused, never replaced.
3. **The source** is Scout's canonical remote, or the engine checkout's origin when that is exactly one of Scout's
   URLs and its config rewrites no URL (``url.*``): the form the owner's own login already reaches. A stand-in
   (``engine_push.remote_urls`` in the owner's broker config) replaces both, for a fork or a test.
4. **The clone** is ``git clone --template= --no-local`` by a git with the 2024 fixes for cloned repositories
   (:func:`scout.sandbox.engine_push.check_git_version`), with hooks and fsmonitor off, no global or system config
   (only the owner's credential helpers, passed with ``-c`` and so never written into the clone), objects checked
   as they arrive. It is made in the owner's broker folder (a protected engine root a run can't write), checked
   there, so its config holds only the keys ``git clone`` writes and it has no hooks folder, then moved into
   place with one ``rename`` through file descriptors held on the real folders.

The run then edits the work tree and runs ``git switch -c scout/<name>`` and ``git commit`` there: the sandbox
lets it write only what those write in the clone's ``.git`` (:func:`scout.sandbox.profile.engine_clone_rules`),
never its config, hooks, ``info/`` or ``objects/info/``. ``engine push`` checks and pushes the branch.
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import stat
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.sandbox import engine_push as ep

EVENT = "engine_clone"
EVENTS_NAME = "clone-events.jsonl"  # in engine push's folder of the run brokers' (engine_push.push_dir)
# The canonical forms of Scout's URL, as `git clone` from GitHub spells them (and #817's gate accepts as a clone's
# origin): the first is the one a clone uses when the engine checkout's origin isn't one of them.
CLONE_URLS: tuple[str, ...] = ("https://github.com/Raven-Scout/Scout.git", "git@github.com:Raven-Scout/Scout.git")
BRANCH = "main"
CLONE_TIMEOUT_S = 600.0
# A random token the broker writes in each clone's .git as it makes it, and keeps in its own log, so a prune knows the
# folder is the one it made whatever the filesystem reuses (Linux hands a removed folder's inode straight back). A
# sandboxed run can't write it: the sandbox allows back no name in a clone's .git but what switch and commit write
# (scout.sandbox.profile.ENGINE_GIT_CARVE_FILES), and engine push copies only objects, refs, packed-refs and HEAD.
CLONE_ID_NAME = "scout-clone-id"

EXIT_MADE = 0  # made, or already a plain clone of Scout's
EXIT_FAILED = ep.EXIT_FAILED
EXIT_REFUSED = ep.EXIT_REFUSED
EXIT_NOT_RUN = ep.EXIT_NOT_RUN
EXIT_LIMIT = ep.EXIT_LIMIT

CHECK_REQUEST = ep.CHECK_REQUEST
CHECK_FOLDER = "folder"
CHECK_CLONE = ep.CHECK_CLONE
CHECK_SOURCE = "source"


@dataclass
class CloneResult:
    """What the run reads and the event records: the status, the failed check and why, never a URL or a path
    beyond the clone's own."""

    exit: int
    status: str  # "cloned" | "exists" | "refused" | "failed" | "not_run"
    check: str = ""
    reason: str = ""
    name: str = ""
    # What the broker's own log keeps of a clone it made, for retention (scout.sandbox.engine_prune): its size on
    # disk as made, and its .git folder's inode and device, so a folder made again under the name is never pruned.
    bytes: int = 0
    ino: int | None = None
    dev: int | None = None
    born: float | None = None  # the .git folder's birth time, where the filesystem keeps one (APFS does)
    clone_id: str = ""  # the token in its .git/scout-clone-id (CLONE_ID_NAME)

    def line(self) -> str:
        where = f"~/{ep.WORKTREES_DIR}/{self.name}" if self.name else "the clone"
        if self.status == "cloned":
            return f"engine clone: made {where} from Scout's main; switch -c scout/{self.name} and commit there"
        if self.status == "exists":
            return f"engine clone: {where} is already a plain clone of Scout's; work on scout/{self.name} there"
        word = {"refused": "refused", "failed": "failed", "not_run": "not run"}.get(self.status, self.status)
        check = f" [{self.check}]" if self.check else ""
        return f"engine clone {word}{check}: {self.reason}"

    def payload(self, run: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "check": self.check,
            "name": self.name if ep._good_name(self.name) else "",
        }
        if run:
            out["run"] = run
        return out

    def ledger(self) -> dict[str, int | float | str]:
        """The broker log's extra fields for a clone it made (never the vault's)."""
        if self.status != "cloned" or self.ino is None or self.dev is None or not self.clone_id:
            return {}
        out: dict[str, int | float | str] = {
            "bytes": self.bytes,
            "ino": self.ino,
            "dev": self.dev,
            "clone_id": self.clone_id,
        }
        if self.born is not None:
            out["born"] = self.born
        return out


# -- the folder ----------------------------------------------------------------------------------------------------


def _no_links(path: Path) -> None:
    """Refuse ``path`` unless it is absolute and no part of it, from ``/`` down, is a symlink (it needn't exist)."""
    if not path.is_absolute():
        raise ep.Refusal(CHECK_FOLDER, "the home folder isn't an absolute path")
    if os.path.realpath(path.parent) != str(path.parent):
        raise ep.Refusal(CHECK_FOLDER, "the path to the clone goes through a symlink")
    if os.path.islink(path):
        raise ep.Refusal(CHECK_FOLDER, "the path to the clone goes through a symlink")


def _open_dir(path: Path, what: str) -> int:
    """A descriptor on the real folder ``path`` (never through a link), checked to be this user's."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        raise ep.Refusal(CHECK_FOLDER, f"the {what} isn't a real folder") from None
    st = os.fstat(fd)
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():  # pragma: no cover - O_DIRECTORY, a test's own
        os.close(fd)
        raise ep.Refusal(CHECK_FOLDER, f"the {what} isn't this user's folder")
    return fd


def _worktrees(env: Mapping[str, str]) -> Path:
    home = Path(env.get("HOME") or Path.home())
    worktrees = home / ep.WORKTREES_DIR
    _no_links(worktrees)
    if not os.path.lexists(worktrees):
        try:
            worktrees.mkdir(mode=0o755)
        except FileExistsError:  # pragma: no cover - made meanwhile: checked like any other below
            pass
        except OSError:
            raise ep.Refusal(CHECK_FOLDER, f"~/{ep.WORKTREES_DIR} couldn't be made", exit_code=EXIT_FAILED) from None
    _no_links(worktrees)
    return worktrees


# -- the source ----------------------------------------------------------------------------------------------------


def _candidates(limits: ep.PushLimits) -> tuple[str, ...]:
    """Where a clone may come from: Scout's canonical URLs, or the owner's stand-ins (sorted, for a fixed pick)."""
    if limits.remote_urls == ep.SCOUT_URLS:
        return CLONE_URLS
    return tuple(sorted(limits.remote_urls))


def _engine_git_dir(env: Mapping[str, str]) -> Path | None:
    """The git folder of the engine checkout the engine pointer names: the nearest real ``.git`` folder at or above
    its engine root (a ``.git`` file or link is no plain checkout, and is skipped)."""
    from scout.engine_checkout import live_engine_root

    try:
        root = live_engine_root(home=Path(env.get("HOME") or Path.home()))
    except Exception:  # noqa: BLE001 - no pointer, an unreadable one: the canonical URL
        return None
    if root is None:
        return None
    for folder in (root, *root.parents):
        dotgit = folder / ".git"
        try:
            st = os.lstat(dotgit)
        except OSError:
            continue
        return dotgit if stat.S_ISDIR(st.st_mode) else None
    return None


def source_url(env: Mapping[str, str], limits: ep.PushLimits, git: ep.Git) -> str:
    """The URL the clone comes from (step 3)."""
    candidates = _candidates(limits)
    gitdir = _engine_git_dir(env)
    if gitdir is not None:
        try:
            text = git.out("config", "--file", str(gitdir / "config"), "--null", "--list")
        except ep._GitFailed:
            text = ""
        origin = ""
        rewrites = False
        for item in text.split("\0"):
            key, _, value = item.partition("\n")
            low = key.lower()
            if low.startswith("url."):
                rewrites = True
            elif low == "remote.origin.url":
                origin = value
        if origin in candidates and not rewrites:
            return origin
    return candidates[0]


# -- the clone -----------------------------------------------------------------------------------------------------


def _clone(git: ep.Git, url: str, dest: Path, creds: tuple[str, ...]) -> None:
    try:
        ep.Git(git.env, creds).out(
            *ep._FSCK_C,
            "-c",
            "submodule.recurse=false",
            "clone",
            "-q",
            "--template=",
            "--no-local",
            "--no-recurse-submodules",
            "--origin",
            "origin",
            "--branch",
            BRANCH,
            "--",
            url,
            str(dest),
            timeout=CLONE_TIMEOUT_S,
        )
    except ep._GitFailed:
        raise ep.Refusal(CHECK_SOURCE, "git couldn't clone Scout's main", exit_code=EXIT_FAILED) from None


def _check_made(git: ep.Git, repo: Path, name: str, limits: ep.PushLimits) -> None:
    """What the broker made is what a plain clone is (``engine push``'s checks), on ``main``, with no hooks
    folder and no ``info/``: the run never sees anything else."""
    ep.check_repo(repo, name, limits, git)
    for rel in ("hooks", "info"):
        if os.path.lexists(repo / ".git" / rel):  # pragma: no cover - --template= copies none
            raise ep.Refusal(CHECK_CLONE, f"the clone git made has a {rel} folder", exit_code=EXIT_FAILED)
    head = (repo / ".git" / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
    if head != f"ref: refs/heads/{BRANCH}":  # pragma: no cover - --branch main
        raise ep.Refusal(CHECK_CLONE, "the clone git made isn't on main", exit_code=EXIT_FAILED)


def clone(
    name: object, *, env: Mapping[str, str], limits: ep.PushLimits | None = None, not_before: float | None = None
) -> CloneResult:
    """Make ``~/.scout-worktrees/<name>`` a clone of Scout's ``main`` for a run; never raises for a refusal.

    ``not_before`` is the run's start (the broker's): a clone already there is handed back only if it was made since,
    as ``engine push`` will ask."""
    from scout.sandbox.broker import owner_dir

    limits = limits or ep.load_limits(env)
    shown = str(name) if ep._good_name(name) else ""
    git = ep.Git(ep.git_env(env))
    try:
        checked = ep.check_name(name)
        worktrees = _worktrees(env)
        target = worktrees / checked
        _no_links(target)
        if os.path.lexists(target):
            try:
                ep.check_clone(env, checked, limits, git, not_before=not_before)
            except ep.Refusal:
                raise ep.Refusal(
                    CHECK_FOLDER,
                    f"~/{ep.WORKTREES_DIR}/{checked} is already there and isn't a plain clone of Scout's made in this "
                    "run; pick another name",
                ) from None
            return CloneResult(EXIT_MADE, "exists", name=checked)
        ep.check_git_version(git)
        url = source_url(env, limits, git)
        creds = ep.credential_args(env)
        base = owner_dir(env) / "engine-clone"
        try:
            _private_dir(base)
            stage = Path(tempfile.mkdtemp(prefix="stage.", dir=base))
        except OSError as e:  # the owner's folder unwritable or full: no path in what the run reads or the record
            raise ep.Refusal(
                CHECK_FOLDER, f"the broker's staging folder can't be made ({type(e).__name__})", exit_code=EXIT_FAILED
            ) from None
        try:
            repo = stage / "repo"
            _clone(git, url, repo, creds)
            _check_made(git, repo, checked, limits)
            size = disk_bytes(repo)
            clone_id = _mark(repo)
            ino, dev, born = _place(stage, worktrees, checked)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
    except ep.Refusal as r:
        status = "refused" if r.exit_code == EXIT_REFUSED else "failed"
        return CloneResult(r.exit_code, status, r.check, r.reason, shown)
    except ep._GitFailed as e:  # pragma: no cover - a config read of the clone git just made
        return CloneResult(EXIT_FAILED, "failed", CHECK_CLONE, f"a git check failed (exit {e.code})", shown)
    return CloneResult(EXIT_MADE, "cloned", name=checked, bytes=size, ino=ino, dev=dev, born=born, clone_id=clone_id)


def disk_bytes(folder: Path) -> int:
    """What ``folder`` takes on disk (allocated blocks), walked without following a link: measured once, as the
    broker makes a clone, so health never walks the clones."""
    total = 0
    for root, dirs, files in os.walk(folder, followlinks=False):
        for name in (*dirs, *files):
            with contextlib.suppress(OSError):
                st = os.lstat(os.path.join(root, name))
                total += st.st_blocks * 512
    return total


def _mark(repo: Path) -> str:
    """Write a new random token to the staged clone's ``.git/scout-clone-id`` (the broker's own folder, before it is
    moved into place) and return it."""
    token = secrets.token_hex(16)
    try:
        fd = os.open(repo / ".git" / CLONE_ID_NAME, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except OSError as e:  # pragma: no cover - the broker's own folder, just made
        raise ep.Refusal(
            CHECK_CLONE, f"the clone's id couldn't be written ({type(e).__name__})", exit_code=EXIT_FAILED
        ) from None
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(token + "\n")
    return token


def _place(stage: Path, worktrees: Path, name: str) -> tuple[int, int, float | None]:
    """Move ``stage/repo`` to ``worktrees/name`` in one rename that never replaces (:func:`rename_no_replace`), by
    descriptors on both real folders: a folder the run swaps in for either meanwhile is never written through, and a
    name the run took meanwhile, an empty folder included, is refused and kept. Returns the placed ``.git``
    folder's inode, device and birth time, where the filesystem keeps one (a rename keeps all three)."""
    src = _open_dir(stage, "broker's staging folder")
    try:
        dst = _open_dir(worktrees, f"~/{ep.WORKTREES_DIR} folder")
        try:
            try:
                st = os.stat("repo/.git", dir_fd=src, follow_symlinks=False)  # the broker's own folder
                rename_no_replace(src, "repo", dst, name)
            except FileExistsError:
                raise ep.Refusal(
                    CHECK_FOLDER, f"~/{ep.WORKTREES_DIR}/{name} appeared while the clone was made; pick another name"
                ) from None
            except OSError as e:
                raise ep.Refusal(
                    CHECK_FOLDER, f"the clone couldn't be moved into place ({type(e).__name__})", exit_code=EXIT_FAILED
                ) from None
        finally:
            os.close(dst)
    finally:
        os.close(src)
    born = getattr(st, "st_birthtime", None)
    return st.st_ino, st.st_dev, None if born is None else float(born)


# renameatx_np's RENAME_EXCL (macOS <sys/stdio.h>) and renameat2's RENAME_NOREPLACE (Linux <linux/fs.h>).
_RENAME_EXCL = 0x00000004
_RENAME_NOREPLACE = 1


def rename_no_replace(src_fd: int, src: str, dst_fd: int, dst: str) -> None:
    """``rename(src, dst)`` relative to the two folders, refusing with :class:`FileExistsError` whatever is at ``dst``
    (a plain ``rename`` replaces an empty folder there). Atomic where the kernel offers it: ``renameatx_np`` with
    ``RENAME_EXCL`` on macOS, ``renameat2`` with ``RENAME_NOREPLACE`` on Linux; elsewhere a check right before the
    rename, which only the run's own empty folder could slip past, replaced by the clone."""
    import ctypes
    import errno
    import sys

    def call(fn: Any, flag: int) -> None:
        fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        if fn(src_fd, os.fsencode(src), dst_fd, os.fsencode(dst), flag) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), dst) if code != errno.EEXIST else FileExistsError(code, dst)

    if sys.platform == "darwin":
        call(ctypes.CDLL("/usr/lib/libSystem.dylib", use_errno=True).renameatx_np, _RENAME_EXCL)
        return
    try:  # pragma: no cover - Linux (CI): glibc 2.28+ has renameat2
        fn = ctypes.CDLL(None, use_errno=True).renameat2
    except (AttributeError, OSError):  # pragma: no cover - no renameat2: check, then rename
        try:
            os.stat(dst, dir_fd=dst_fd, follow_symlinks=False)
        except FileNotFoundError:
            os.rename(src, dst, src_dir_fd=src_fd, dst_dir_fd=dst_fd)
            return
        raise FileExistsError(errno.EEXIST, dst) from None
    call(fn, _RENAME_NOREPLACE)  # pragma: no cover - Linux


STAGE_KEEP_S = 2 * CLONE_TIMEOUT_S  # a stage folder older than this is one a stopped broker left


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise ep.Refusal(CHECK_FOLDER, "the broker's staging folder isn't its own", exit_code=EXIT_FAILED)
    os.chmod(path, 0o700)
    # A broker stopped mid-clone (the run ended) never reached its own clean-up.
    cutoff = time.time() - STAGE_KEEP_S
    with os.scandir(path) as it:
        for entry in it:
            if entry.name.startswith("stage.") and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                shutil.rmtree(entry.path, ignore_errors=True)


def record(vault: Path, result: CloneResult, *, run: str | None, source: str, env: Mapping[str, str]) -> None:
    """The ``engine_clone`` event: in the broker's own log (:data:`EVENTS_NAME`, beside ``engine push``'s; a run can't
    write it) and the vault's. Best effort: the clone stands without it."""
    from scout import safe_write
    from scout.events import now_iso

    row = {"ts": now_iso(), "kind": EVENT, "source": source, "payload": {**result.payload(run), **result.ledger()}}
    try:
        base = ep.push_dir(env)
        ep._private_dir(base)
        with safe_write.open_append(base / EVENTS_NAME, mode=0o600) as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    except (OSError, ep.Refusal):
        pass
    try:
        from scout import paths
        from scout.events import append_event

        append_event(paths.logs_dir(vault), kind=EVENT, source=source, payload=result.payload(run))
    except Exception:  # noqa: BLE001, S110 - an unwritable vault log never turns a clone into a failure
        pass
