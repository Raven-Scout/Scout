"""The run broker's ``engine_push`` verb: push a scheduled run's engine branch after checking what it sends.

A run may improve Scout itself in a clone of Scout's repository under ``~/.scout-worktrees/<name>``, on the branch
``scout/<name>`` (phases/core/git-setup.md). The repository is public, so its pushes are an outbound channel for the
vault. #817's security reviews found that judging ``git push`` as a command, before it runs, can't hold: a commit
that adds a KB note and a later one that deletes it leave an empty end-to-end diff; ``git commit && git push`` is
judged before the commit exists; the vault's objects can be copied into the clone, or a prepared clone moved in.
So a run can't push (#817 removes ``push`` from the run's git allowlist), and this module does it for the run, as
the run broker, after the commits exist and on the exact objects it sends:

1. **The clone** (:func:`check_clone`) is a plain ``git clone`` of Scout's: real folders all the way (``lstat``, no
   symlinked ``.git``, no gitfile), no alternates, linked worktrees, ``commondir``, grafts or shallow file, no hooks
   but git's ``*.sample`` files, and a config that holds only what ``git clone`` and ``git push -u`` write, its
   origin one of Scout's URLs.
2. **A snapshot** (:func:`_snapshot`). The clone stays writable by the run while the broker works, so nothing is
   checked or pushed from it: the broker fetches the branch and the clone's ``origin/main`` into a bare repository
   of its own, in the owner's broker folder (a protected engine root, :func:`scout.kb.hook_paths.engine_roots`),
   with ``fsckObjects`` on, and then fetches Scout's ``main`` from Scout's URL into it. Every check below reads the
   snapshot, and the push sends the snapshot's commit by its id, so a ref, config, hook or object the run changes
   in the clone after the checks changes nothing that is sent.
3. **The branch** descends from the clone's ``origin/main``, which is an ancestor of Scout's ``main`` as fetched
   (so a forged ``origin/main`` can't hide commits), and ``main..branch`` has no root and no merge commit.
4. **Every commit** in ``main..branch`` changes only paths under ``main``'s top-level names, none a KB path, and no
   symlink or submodule.
5. **Every object** in ``main..branch`` (``rev-list --objects``) is checked: no blob is in the vault's object store
   or byte for byte one of the vault's files on disk (committed, staged, untracked or ignored alike). That is
   content identity, so a copied note fails under any path and any commit's history.
6. **The owner's limits**: commits, files, bytes, a commit's size and the file types.

Then the snapshot pushes exactly ``<commit>:refs/heads/scout/<name>`` to Scout's URL: no force, no other ref, git
with hooks and fsmonitor off, no global or system config (only the owner's credential helpers, passed with
``-c``), no replace objects and no grafts. The run reads counts and which check failed, never a path or content.
Every attempt is an ``engine_push`` event (:func:`record`), which ``scoutctl health`` reads.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# The URLs Scout's repository answers on. The repository was renamed from scout-plugin, whose URLs still redirect,
# and older clones' engine checkouts still carry them (git-setup clones from the engine checkout's origin).
SCOUT_URLS: frozenset[str] = frozenset(
    f"{base}Raven-Scout/{repo}{suffix}"
    for base in ("https://github.com/", "git@github.com:", "ssh://git@github.com/")
    for repo in ("Scout", "scout-plugin")
    for suffix in ("", ".git")
)
# A change's name: the clone's folder and the branch's last part. Lowercase letters, digits and dashes, starting
# with a letter or digit, at most 41 characters; `engine clone` and `engine push` take the same names.
NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,40}\Z")
MAX_NAME_CHARS = 41
WORKTREES_DIR = ".scout-worktrees"
EVENT = "engine_push"

EXIT_PUSHED = 0
EXIT_FAILED = 1  # git or the remote failed (the network, a non-fast-forward): nothing the checks refused
EXIT_REFUSED = 2  # a check refused it
EXIT_NOT_RUN = 4  # no broker to push it
EXIT_LIMIT = 5  # this run has used its pushes

# Checks, as the run, the event and health name them.
CHECK_REQUEST = "request"
CHECK_CLONE = "clone"
CHECK_BRANCH = "branch"
CHECK_PATHS = "paths"
CHECK_VAULT = "vault_content"
CHECK_LIMITS = "limits"
CHECK_REMOTE = "remote"
CHECK_PUSH = "push"

# KB paths, compared case-folded: a folder of either name at any depth, action-items/context/ at any depth, and
# the KB's index file.
KB_DIRS = frozenset({"knowledge-base", "knowledge_base"})
KB_FILES = frozenset({"knowledge-base.md"})
KB_PAIRS = frozenset({("action-items", "context")})

EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"  # no content to carry; any repository may have it
MODE_SYMLINK = "120000"
MODE_GITLINK = "160000"

# A clone's config, as `git clone` (git 2.3x–2.5x) and `git push -u` write it: these keys, each once.
_CORE_BOOLS = frozenset({"core.filemode", "core.logallrefupdates", "core.ignorecase", "core.precomposeunicode"})
_ORIGIN_FETCH = "+refs/heads/*:refs/remotes/origin/*"
# git clone's hook templates: what a fresh clone's hooks folder holds. Nothing in it runs.
_SAMPLE = ".sample"
# What a clone's git dir must not hold: another object store, a linked worktree's pointers, grafts, a shallow file.
_FORBIDDEN_GIT_ENTRIES = (
    "objects/info/alternates",
    "objects/info/http-alternates",
    "commondir",
    "gitdir",
    "worktrees",
    "config.worktree",
    "info/grafts",
    "shallow",
    "modules",
)

DEFAULT_SUFFIXES: frozenset[str] = frozenset(
    {
        "",  # a script with no suffix (scripts/scoutctl)
        ".py",
        ".pyi",
        ".md",
        ".sh",
        ".zsh",
        ".bash",
        ".tmpl",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".txt",
        ".cfg",
        ".ini",
        ".swift",
        ".plist",
        ".html",
        ".css",
        ".js",
        ".ts",
        ".golden",
        ".csv",
        ".xml",
        ".sb",
        ".gitignore",
        ".gitattributes",
    }
)

GIT_TIMEOUT_S = 120.0
PUSH_TIMEOUT_S = 240.0
VAULT_WALK_MAX_FILES = 500_000
_DEFAULT_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
_CREDENTIAL_KEY = re.compile(r"^credential\.(?:.+\.)?(?:helper|username|usehttppath)$")
# Each git call reads no hook, no fsmonitor, no replace object and no graft, and never prompts.
_SAFE_C = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.ext.allow=never")
_FSCK_C = ("-c", "fetch.fsckObjects=true", "-c", "transfer.fsckObjects=true")


@dataclass(frozen=True)
class PushLimits:
    """The owner's engine-push limits (``config.json``'s ``"engine_push"`` in the run brokers' folder)."""

    remote_urls: frozenset[str] = SCOUT_URLS
    max_per_run: int = 3
    max_commits: int = 30
    max_files: int = 200
    max_blob_bytes: int = 1 << 20
    max_total_bytes: int = 4 << 20
    max_commit_bytes: int = 8 << 10  # a commit object: headers and message
    suffixes: frozenset[str] | None = DEFAULT_SUFFIXES  # None: any file type


def load_limits(env: Mapping[str, str]) -> PushLimits:
    """The owner's limits; a missing or malformed file, or a value that isn't one, means the default.

    ``remote_urls`` replaces Scout's URLs (a fork, or a stand-in repository in tests): only the owner's folder,
    which a run can't write, can name where a run's branch goes.
    """
    from scout.sandbox.broker import CONFIG_NAME, owner_dir

    default = PushLimits()
    try:
        data = json.loads((owner_dir(env) / CONFIG_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default
    section = data.get("engine_push") if isinstance(data, dict) else None
    if not isinstance(section, dict):
        return default

    def number(name: str) -> int:
        value = section.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 1 << 30:
            return value
        fallback: int = getattr(default, name)
        return fallback

    urls = section.get("remote_urls")
    remote_urls = (
        frozenset(urls)
        if isinstance(urls, list) and urls and all(isinstance(u, str) and u and not _control(u) for u in urls)
        else default.remote_urls
    )
    raw = section.get("suffixes", "default")
    suffixes: frozenset[str] | None
    if raw is None:
        suffixes = None
    elif isinstance(raw, list) and all(isinstance(s, str) for s in raw):
        suffixes = frozenset(s.lower() for s in raw)
    else:
        suffixes = default.suffixes
    return PushLimits(
        remote_urls=remote_urls,
        max_per_run=number("max_per_run"),
        max_commits=number("max_commits"),
        max_files=number("max_files"),
        max_blob_bytes=number("max_blob_bytes"),
        max_total_bytes=number("max_total_bytes"),
        max_commit_bytes=number("max_commit_bytes"),
        suffixes=suffixes,
    )


def _control(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


@dataclass
class PushResult:
    """What the run reads (counts and the failed check, never a path or content) and what the event records."""

    exit: int
    status: str  # "pushed" | "refused" | "failed" | "not_run"
    check: str = ""
    reason: str = ""
    name: str = ""
    commits: int = 0
    files: int = 0
    bytes: int = 0
    extra: dict[str, int] = field(default_factory=dict)

    def line(self) -> str:
        branch = f"scout/{self.name}" if self.name else "the branch"
        if self.status == "pushed":
            return (
                f"engine push: pushed {branch} ({_count(self.commits, 'commit')}, {_count(self.files, 'file')}, "
                f"{self.bytes} bytes)"
            )
        word = {"refused": "refused", "failed": "failed", "not_run": "not run"}.get(self.status, self.status)
        check = f" [{self.check}]" if self.check else ""
        return f"engine push {word}{check}: {self.reason}"

    def payload(self, run: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "check": self.check,
            "branch": f"scout/{self.name}" if NAME.match(self.name or "") else "",
            "commits": self.commits,
            "files": self.files,
            "bytes": self.bytes,
        }
        out.update(self.extra)
        if run:
            out["run"] = run
        return out


def _count(n: int, word: str, many: str | None = None) -> str:
    from scout import plural

    return plural.count(n, word, many)


class Refusal(Exception):
    def __init__(self, check: str, reason: str, *, exit_code: int = EXIT_REFUSED, **counts: int) -> None:
        super().__init__(reason)
        self.check = check
        self.reason = reason
        self.exit_code = exit_code
        self.counts = counts


# -- git -----------------------------------------------------------------------------------------------------------


def git_env(env: Mapping[str, str]) -> dict[str, str]:
    """The only variables a git call gets: no global or system config, no replace objects, no grafts, no prompt."""
    home = env.get("HOME") or str(Path.home())
    return {
        "PATH": env.get("PATH") or _DEFAULT_PATH,
        "HOME": home,
        "LANG": "C",
        "LC_ALL": "C",
        "TMPDIR": env.get("TMPDIR") or tempfile.gettempdir(),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_NO_REPLACE_OBJECTS": "1",
        "GIT_GRAFT_FILE": os.devnull,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_ASKPASS": "/usr/bin/false",
        "SSH_ASKPASS": "/usr/bin/false",
        # ssh asks nothing and keeps to the owner's keys (a run can't write ~/.ssh: hook_paths).
        "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
    }


@dataclass
class Git:
    env: dict[str, str]
    extra_c: tuple[str, ...] = ()

    def run(
        self,
        *args: str,
        cwd: Path | None = None,
        git_dir: Path | None = None,
        stdin: str | None = None,
        timeout: float = GIT_TIMEOUT_S,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        argv = ["git", *_SAFE_C, *self.extra_c]
        if git_dir is not None:
            argv.append(f"--git-dir={git_dir}")
        argv.extend(args)
        try:
            proc = subprocess.run(
                argv,
                cwd=str(cwd) if cwd is not None else None,
                env=self.env,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                errors="surrogateescape",
            )
        except (OSError, subprocess.TimeoutExpired) as e:  # pragma: no cover - git missing or hung
            raise Refusal(CHECK_PUSH, f"git didn't finish ({type(e).__name__})", exit_code=EXIT_FAILED) from None
        if check and proc.returncode != 0:
            raise _GitFailed(proc.returncode)
        return proc

    def out(self, *args: str, **kw: Any) -> str:
        return self.run(*args, **kw).stdout


class _GitFailed(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"git exited {code}")
        self.code = code


def credential_args(env: Mapping[str, str]) -> tuple[str, ...]:
    """The owner's credential helpers, from their own global and system config, as ``-c`` pairs.

    Pushes read no global or system config, but GitHub needs the owner's login (osxkeychain, ``gh auth
    git-credential``). Only ``credential.*`` helper, username and useHttpPath keys pass; a run can't write the
    owner's git config (:data:`scout.kb.hook_paths.USER_GIT_CONFIG`).
    """
    probe = {k: v for k, v in git_env(env).items() if k not in ("GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL")}
    try:
        proc = subprocess.run(
            ["git", "config", "--null", "--get-regexp", r"^credential\."],
            cwd="/",
            env=probe,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):  # pragma: no cover - git missing or hung
        return ()
    out: list[str] = []
    for item in proc.stdout.split("\0"):
        key, _, value = item.partition("\n")
        if key and _CREDENTIAL_KEY.match(key.lower()) and not _control(value):
            out += ["-c", f"{key}={value}"]
    return tuple(out)


# -- 1. the clone --------------------------------------------------------------------------------------------------


def _lstat_dir(path: Path, what: str) -> os.stat_result:
    try:
        st = os.lstat(path)
    except OSError:
        raise Refusal(CHECK_CLONE, f"there is no {what}") from None
    if stat.S_ISLNK(st.st_mode):
        raise Refusal(CHECK_CLONE, f"the {what} is a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise Refusal(CHECK_CLONE, f"the {what} isn't a folder")
    if st.st_uid != os.getuid():  # pragma: no cover - a test can't make another user's folder
        raise Refusal(CHECK_CLONE, f"the {what} isn't this user's")
    return st


def clone_dir(env: Mapping[str, str], name: str) -> Path:
    return Path(env.get("HOME") or Path.home()) / WORKTREES_DIR / name


def check_name(name: object) -> str:
    if not isinstance(name, str) or len(name) > MAX_NAME_CHARS or not NAME.match(name):
        raise Refusal(
            CHECK_REQUEST,
            f"the name must be lowercase letters, digits and dashes, starting with a letter or digit, at most "
            f"{MAX_NAME_CHARS} characters",
        )
    return name


def check_clone(env: Mapping[str, str], name: str, limits: PushLimits, git: Git) -> str:
    """Check ``~/.scout-worktrees/<name>`` is a plain clone of Scout's (step 1); return its origin, one of the
    owner's URLs: where the branch goes."""
    clone = clone_dir(env, name)
    _lstat_dir(clone.parent, f"{WORKTREES_DIR} folder")
    return check_repo(clone, name, limits, git)


def check_repo(clone: Path, name: str, limits: PushLimits, git: Git) -> str:
    """:func:`check_clone` for the clone at ``clone`` (``engine clone`` checks the one it made before handing it
    over); its origin."""
    _lstat_dir(clone, "clone folder")
    dotgit = clone / ".git"
    try:
        st = os.lstat(dotgit)
    except OSError:
        raise Refusal(CHECK_CLONE, "the clone has no .git folder") from None
    if stat.S_ISLNK(st.st_mode):
        raise Refusal(CHECK_CLONE, "the clone's .git is a symlink")
    if stat.S_ISREG(st.st_mode):
        raise Refusal(CHECK_CLONE, "the clone's .git is a file (a linked worktree or a separate git dir)")
    _lstat_dir(dotgit, "clone's .git folder")
    _lstat_dir(dotgit / "objects", "clone's object store")
    present = sum(1 for rel in _FORBIDDEN_GIT_ENTRIES if os.path.lexists(dotgit / rel))
    if present:
        raise Refusal(
            CHECK_CLONE,
            f"the clone's git dir has {_count(present, 'entry', 'entries')} a plain clone doesn't "
            "(alternates, a linked worktree, grafts or a shallow file)",
            entries=present,
        )
    _check_hooks(dotgit / "hooks")
    return _check_config(dotgit / "config", name, limits, git)


def _check_hooks(hooks: Path) -> None:
    if not os.path.lexists(hooks):
        return
    _lstat_dir(hooks, "clone's hooks folder")
    bad = 0
    with os.scandir(hooks) as it:
        for entry in it:
            if not entry.name.endswith(_SAMPLE) or not entry.is_file(follow_symlinks=False):
                bad += 1
    if bad:
        raise Refusal(CHECK_CLONE, f"the clone has {_count(bad, 'hook')}", hooks=bad)


def _check_config(path: Path, name: str, limits: PushLimits, git: Git) -> str:
    try:
        st = os.lstat(path)
    except OSError:
        raise Refusal(CHECK_CLONE, "the clone has no config") from None
    if not stat.S_ISREG(st.st_mode):
        raise Refusal(CHECK_CLONE, "the clone's config isn't a plain file")
    try:
        text = git.out("config", "--file", str(path), "--null", "--list")
    except _GitFailed:
        raise Refusal(CHECK_CLONE, "the clone's config can't be read") from None
    branches = {"main", f"scout/{name}"}
    seen: set[str] = set()
    url = ""
    bad = 0
    for item in text.split("\0"):
        if not item:
            continue
        key, _, value = item.partition("\n")
        low = key.lower()
        if low in seen:
            bad += 1
            continue
        seen.add(low)
        if low == "core.repositoryformatversion":
            ok = value == "0"
        elif low == "core.bare":
            ok = value == "false"
        elif low in _CORE_BOOLS:
            ok = value in ("true", "false")
        elif low == "remote.origin.url":
            ok = value in limits.remote_urls
            url = value
        elif low == "remote.origin.fetch":
            ok = value == _ORIGIN_FETCH
        else:
            ok = _branch_key_ok(key, value, branches)
        if not ok:
            bad += 1
    if "remote.origin.url" not in seen:
        raise Refusal(CHECK_CLONE, "the clone's origin isn't Scout's repository")
    if bad:
        raise Refusal(
            CHECK_CLONE,
            f"the clone's config has {_count(bad, 'setting')} a plain clone of Scout's doesn't "
            "(another origin, a pushurl or push refspec, a url rewrite, hooksPath or another key)",
            settings=bad,
        )
    return url


def _branch_key_ok(key: str, value: str, branches: set[str]) -> bool:
    # git prints a subsection as spelled and the section and variable folded: branch.<name>.remote|merge.
    if not key.startswith("branch."):
        return False
    sub, _, var = key[len("branch.") :].rpartition(".")
    if sub not in branches:
        return False
    if var == "remote":
        return value == "origin"
    if var == "merge":
        return value == f"refs/heads/{sub}"
    return False


# -- 2. the snapshot -----------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Snapshot:
    git_dir: Path
    tip: str
    clone_main: str
    main: str


_BRANCH_REF = "refs/heads/scout/{name}"
_CLONE_MAIN = "refs/scout/clone-main"
_REMOTE_MAIN = "refs/scout/remote-main"


def _snapshot(git: Git, snap: Path, clone: Path, name: str, url: str, creds: tuple[str, ...]) -> Snapshot:
    branch = _BRANCH_REF.format(name=name)
    try:
        git.out("init", "-q", "--bare", "--template=", str(snap))
    except _GitFailed:  # pragma: no cover - the owner's folder is writable, or _private_dir refused it
        raise Refusal(CHECK_PUSH, "the broker couldn't make its snapshot", exit_code=EXIT_FAILED) from None
    try:
        git.out(
            *_FSCK_C,
            "fetch",
            "-q",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            str(clone),
            f"+{branch}:{branch}",
            f"+refs/remotes/origin/main:{_CLONE_MAIN}",
            git_dir=snap,
        )
    except _GitFailed:
        raise Refusal(
            CHECK_BRANCH, f"the clone has no scout/{name} branch and origin/main, or their objects fail git's check"
        ) from None
    try:
        Git(git.env, creds).out(
            *_FSCK_C,
            "fetch",
            "-q",
            "--no-tags",
            "--no-write-fetch-head",
            "--no-recurse-submodules",
            url,
            f"+refs/heads/main:{_REMOTE_MAIN}",
            git_dir=snap,
            timeout=PUSH_TIMEOUT_S,
        )
    except _GitFailed:
        raise Refusal(CHECK_REMOTE, "Scout's main couldn't be fetched", exit_code=EXIT_FAILED) from None

    def commit(ref: str) -> str:
        try:
            return git.out("rev-parse", "--verify", "-q", f"{ref}^{{commit}}", git_dir=snap).strip()
        except _GitFailed:  # pragma: no cover - a tag or tree as the branch
            raise Refusal(CHECK_BRANCH, "a ref isn't a commit") from None

    return Snapshot(snap, commit(branch), commit(_CLONE_MAIN), commit(_REMOTE_MAIN))


def _is_ancestor(git: Git, snap: Path, a: str, b: str) -> bool:
    proc = git.run("merge-base", "--is-ancestor", a, b, git_dir=snap, check=False)
    if proc.returncode not in (0, 1):  # pragma: no cover - both are commits in the snapshot
        raise Refusal(CHECK_BRANCH, "git couldn't compare the branch with main")
    return proc.returncode == 0


# -- 3–6. the checks -----------------------------------------------------------------------------------------------


@dataclass
class Change:
    mode: str
    sha: str
    path: str


def kb_path(path: str) -> bool:
    parts = [p.casefold() for p in path.split("/")]
    if any(p in KB_DIRS for p in parts[:-1]) or parts[-1] in KB_FILES:
        return True
    return any((a, b) in KB_PAIRS for a, b in zip(parts, parts[1:], strict=False))


def check_branch(git: Git, s: Snapshot, limits: PushLimits) -> list[str]:
    """Step 3: the commits to send, oldest first."""
    snap = s.git_dir
    if not _is_ancestor(git, snap, s.clone_main, s.tip):
        raise Refusal(CHECK_BRANCH, "the branch doesn't descend from the clone's origin/main")
    if not _is_ancestor(git, snap, s.clone_main, s.main):
        raise Refusal(CHECK_BRANCH, "the clone's origin/main isn't part of Scout's main")
    rng = f"{s.main}..{s.tip}"
    commits = git.out("rev-list", "--reverse", rng, git_dir=snap).split()
    if not commits:
        raise Refusal(CHECK_BRANCH, "the branch has no commits that aren't on Scout's main")
    roots = len(git.out("rev-list", "--max-parents=0", rng, git_dir=snap).split())
    if roots:
        raise Refusal(CHECK_BRANCH, f"the branch adds {_count(roots, 'root commit')}", roots=roots)
    merges = len(git.out("rev-list", "--min-parents=2", rng, git_dir=snap).split())
    if merges:
        raise Refusal(CHECK_BRANCH, f"the branch has {_count(merges, 'merge commit')}", merges=merges)
    if len(commits) > limits.max_commits:
        raise Refusal(CHECK_LIMITS, f"{_count(len(commits), 'commit')}, more than the owner's {limits.max_commits}")
    return commits


def changes(git: Git, snap: Path, commits: Sequence[str]) -> list[Change]:
    """Every path each commit changes (against its one parent), with the new mode and blob."""
    out: list[Change] = []
    for c in commits:
        raw = git.out("diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-commit-id", f"{c}^", c, git_dir=snap)
        fields = raw.split("\0")
        i = 0
        while i + 1 < len(fields) and fields[i]:
            meta = fields[i].lstrip(":").split()
            path = fields[i + 1]
            i += 2
            out.append(Change(meta[1], meta[3], path))
    return out


def check_paths(git: Git, s: Snapshot, found: Sequence[Change], limits: PushLimits) -> int:
    """Step 4, and the file-type limit; the number of distinct paths."""
    top = {n for n in git.out("ls-tree", "--name-only", "-z", s.main, git_dir=s.git_dir).split("\0") if n}
    kb = sum(1 for ch in found if kb_path(ch.path))
    if kb:
        raise Refusal(CHECK_PATHS, f"{_count(kb, 'change')} to a KB path", kb_paths=kb)
    outside = sum(1 for ch in found if ch.path.split("/", 1)[0] not in top)
    if outside:
        raise Refusal(CHECK_PATHS, f"{_count(outside, 'change')} outside the folders Scout's main has", outside=outside)
    added = [ch for ch in found if set(ch.sha) != {"0"}]
    links = sum(1 for ch in added if ch.mode in (MODE_SYMLINK, MODE_GITLINK))
    if links:
        raise Refusal(CHECK_PATHS, _count(links, "symlink or submodule", "symlinks or submodules"), links=links)
    if limits.suffixes is not None:
        typed = sum(1 for ch in added if _suffix(ch.path) not in limits.suffixes)
        if typed:
            raise Refusal(CHECK_LIMITS, f"{_count(typed, 'file')} of a type the owner doesn't allow", types=typed)
    paths = len({ch.path for ch in found})
    if paths > limits.max_files:
        raise Refusal(CHECK_LIMITS, f"{_count(paths, 'file')} changed, more than the owner's {limits.max_files}")
    return paths


def _suffix(path: str) -> str:
    name = path.rsplit("/", 1)[-1].lower()
    if name.startswith(".") and name.count(".") == 1:
        return name  # .gitignore
    return Path(name).suffix


def new_objects(git: Git, s: Snapshot) -> list[tuple[str, str, int]]:
    """(id, type, size) of every object ``main..tip`` reaches that ``main`` doesn't: what the push may send."""
    ids = git.out("rev-list", "--objects", "--no-object-names", f"{s.main}..{s.tip}", git_dir=s.git_dir).split()
    text = git.out(
        "cat-file",
        "--batch-check=%(objectname) %(objecttype) %(objectsize)",
        git_dir=s.git_dir,
        stdin="\n".join(ids) + "\n",
    )
    out: list[tuple[str, str, int]] = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 3 or not parts[2].isdigit():  # pragma: no cover - fetched with fsck, nothing is missing
            raise Refusal(CHECK_BRANCH, "an object the branch reaches is missing")
        out.append((parts[0], parts[1], int(parts[2])))
    return out


def check_sizes(objects: Sequence[tuple[str, str, int]], limits: PushLimits) -> int:
    blobs = [(oid, size) for oid, kind, size in objects if kind == "blob"]
    big = sum(1 for _, size in blobs if size > limits.max_blob_bytes)
    if big:
        raise Refusal(CHECK_LIMITS, f"{_count(big, 'file')} larger than the owner's {limits.max_blob_bytes} bytes")
    total = sum(size for _, size in blobs)
    if total > limits.max_total_bytes:
        raise Refusal(CHECK_LIMITS, f"{total} bytes of new content, more than the owner's {limits.max_total_bytes}")
    long = sum(1 for _, kind, size in objects if kind == "commit" and size > limits.max_commit_bytes)
    if long:
        raise Refusal(CHECK_LIMITS, f"{_count(long, 'commit message')} longer than the owner allows")
    return total


def check_vault(git: Git, vault: Path, objects: Sequence[tuple[str, str, int]]) -> None:
    """Step 5: no new blob is in the vault's object store or, byte for byte, a file in the vault's folder."""
    blobs = {oid: size for oid, kind, size in objects if kind == "blob" and oid != EMPTY_BLOB}
    if not blobs:
        return
    unreadable = "the vault's git store can't be read, so the content can't be checked"
    try:
        top = git.out("rev-parse", "--show-toplevel", cwd=vault).strip()
        if not top or Path(top).resolve() != vault.resolve():
            raise Refusal(CHECK_VAULT, unreadable)
        text = git.out(
            "cat-file", "--batch-check=%(objectname) %(objecttype)", cwd=vault, stdin="\n".join(blobs) + "\n"
        )
    except _GitFailed:
        raise Refusal(CHECK_VAULT, unreadable) from None
    stored = {line.split()[0] for line in text.splitlines() if line.split()[-1:] != ["missing"]}
    on_disk = _on_disk(vault, blobs)
    hits = len(stored | on_disk)
    if hits:
        raise Refusal(
            CHECK_VAULT,
            f"{_count(hits, 'file')} in the branch {'is' if hits == 1 else 'are'} byte for byte vault content",
            vault_objects=len(stored),
            vault_files=len(on_disk),
        )


def blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False).hexdigest()


def _on_disk(vault: Path, blobs: Mapping[str, int]) -> set[str]:
    """Which of ``blobs`` are a file in the vault's folder, committed or not (its .git excluded).

    Only a regular file whose size is one of the blobs' is read, opened without following a link and without
    blocking, so a link, a FIFO or a device a run puts in the vault can't take the broker elsewhere or stall it.
    """
    sizes = set(blobs.values())
    found: set[str] = set()
    seen = 0
    stack = [vault]
    while stack:
        folder = stack.pop()
        try:
            it = os.scandir(folder)
        except OSError:  # pragma: no cover - a folder removed or locked mid-walk
            continue
        with it:
            for entry in it:
                seen += 1
                if seen > VAULT_WALK_MAX_FILES:
                    raise Refusal(CHECK_VAULT, "the vault has too many files to check the content against")
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError:  # pragma: no cover - removed mid-walk
                    continue
                if stat.S_ISDIR(st.st_mode):
                    if entry.name != ".git":
                        stack.append(Path(entry.path))
                elif stat.S_ISREG(st.st_mode) and st.st_size in sizes:
                    oid = _hash_file(entry.path)
                    if oid is None:  # a file the broker can't read could be the copy's source: fail closed
                        raise Refusal(CHECK_VAULT, "a vault file the size of one in the branch can't be read")
                    if oid in blobs:
                        found.add(oid)
    return found


def _hash_file(path: str) -> str | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):  # pragma: no cover - swapped after the walk's lstat
            return None
        chunks: list[bytes] = []
        while chunk := os.read(fd, 1 << 16):
            chunks.append(chunk)
        return blob_id(b"".join(chunks))
    except OSError:  # pragma: no cover - a read error
        return None
    finally:
        os.close(fd)


# -- the push ------------------------------------------------------------------------------------------------------


def _push(git: Git, s: Snapshot, name: str, url: str, creds: tuple[str, ...]) -> None:
    proc = Git(git.env, creds).run(
        "push",
        "--porcelain",
        "--no-verify",
        "--no-recurse-submodules",
        "--no-follow-tags",
        url,
        f"{s.tip}:{_BRANCH_REF.format(name=name)}",
        git_dir=s.git_dir,
        timeout=PUSH_TIMEOUT_S,
        check=False,
    )
    if proc.returncode == 0:
        return
    said = proc.stdout + proc.stderr
    if "[rejected]" in said or "non-fast-forward" in said or "fetch first" in said:
        raise Refusal(
            CHECK_PUSH,
            f"Scout's scout/{name} has commits this branch lacks; nothing was forced",
            exit_code=EXIT_FAILED,
        )
    raise Refusal(CHECK_PUSH, f"git push failed (exit {proc.returncode})", exit_code=EXIT_FAILED)


def push(name: object, *, vault: Path, env: Mapping[str, str], limits: PushLimits | None = None) -> PushResult:
    """Check and push ``~/.scout-worktrees/<name>``'s ``scout/<name>``; never raises for a refusal."""
    from scout.sandbox.broker import owner_dir

    limits = limits or load_limits(env)
    shown = name if isinstance(name, str) and NAME.match(name) and len(name) <= MAX_NAME_CHARS else ""
    git = Git(git_env(env))
    commits = files = total = 0
    try:
        name = check_name(name)
        url = check_clone(env, name, limits, git)
        creds = credential_args(env)
        base = owner_dir(env) / "engine-push"
        _private_dir(base)
        snap = Path(tempfile.mkdtemp(prefix="snap.", dir=base))
        try:
            s = _snapshot(git, snap / "repo.git", clone_dir(env, name), name, url, creds)
            found_commits = check_branch(git, s, limits)
            commits = len(found_commits)
            found = changes(git, s.git_dir, found_commits)
            files = check_paths(git, s, found, limits)
            objects = new_objects(git, s)
            total = check_sizes(objects, limits)
            check_vault(git, vault, objects)
            _push(git, s, name, url, creds)
        finally:
            shutil.rmtree(snap, ignore_errors=True)
    except Refusal as r:
        status = "refused" if r.exit_code == EXIT_REFUSED else "failed"
        return PushResult(r.exit_code, status, r.check, r.reason, shown, commits, files, total, extra=dict(r.counts))
    except _GitFailed as e:
        return PushResult(EXIT_FAILED, "failed", CHECK_PUSH, f"a git check failed (exit {e.code})", shown, commits)
    return PushResult(EXIT_PUSHED, "pushed", "", "", shown, commits, files, total)


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise Refusal(CHECK_PUSH, "the broker's snapshot folder isn't its own", exit_code=EXIT_FAILED)
    os.chmod(path, 0o700)
    # Snapshots a broker that was stopped mid-push left: an hour old at least, nothing reads them.
    cutoff = time.time() - 3600
    with os.scandir(path) as it:
        for entry in it:
            if entry.name.startswith("snap.") and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                shutil.rmtree(entry.path, ignore_errors=True)


def record(vault: Path, result: PushResult, *, run: str | None, source: str) -> None:
    """The ``engine_push`` event health reads; best effort, the push's outcome stands without it."""
    try:
        from scout import paths
        from scout.events import append_event

        append_event(paths.logs_dir(vault), kind=EVENT, source=source, payload=result.payload(run))
    except Exception:  # noqa: BLE001, S110 - an unwritable log never turns a push into a failure
        pass


def describe(results: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """How many of ``results`` each check refused or failed (health's summary)."""
    out: dict[str, int] = {}
    for r in results:
        key = str(r.get("check") or "other")
        out[key] = out.get(key, 0) + 1
    return out
