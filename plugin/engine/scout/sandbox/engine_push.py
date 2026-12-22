"""The run broker's ``engine_push`` verb: stage a scheduled run's engine branch for the owner, after checking it.

A run may improve Scout itself in a clone of Scout's repository under ``~/.scout-worktrees/<name>``, on the branch
``scout/<name>`` (phases/core/git-setup.md). Scout's repository is public, so anything a run sends there is an
outbound channel for the vault. #817's reviews found that judging ``git push`` as a command, before it runs, can't
hold, and #837's review found that no content check can prove a branch carries none of the vault's words (an edited,
encoded or split note passes any of them). So the owner promotes (Jordan, 2026-11-28): **nothing from a run reaches
Scout's public repository without the owner.** A run can't push (#817), and this module, as the run broker, only
*stages* the run's branch for the owner:

1. **The clone** (:func:`check_clone`) is a plain ``git clone`` of Scout's, made during this run: real folders all
   the way (``lstat``), no gitfile, alternates, linked worktree, grafts or shallow file, no hook but git's
   ``*.sample`` files, and a config holding only what ``git clone`` and ``git push -u`` write.
2. **A copy, then a snapshot** (:func:`copy_git_dir`, :func:`_snapshot`). The clone stays the run's to write, so
   nothing is checked or sent from it: its ``objects/``, ``refs/``, ``packed-refs`` and ``HEAD`` are copied into the
   broker's folder (a protected engine root) without following a link, and the branch and the clone's
   ``origin/main`` are fetched from that copy into a bare snapshot of the broker's own, with ``fsckObjects`` on.
   Scout's ``main`` is fetched into it from Scout's URL. Every check reads the snapshot.
3. **The checks** refuse: a branch that doesn't descend from Scout's ``main`` or has a root or merge commit; any
   commit that touches a KB path, ``.github/``, a top-level file, a path outside ``main``'s folders or with a
   character outside ``[A-Za-z0-9._/-]``, a symlink or a submodule; a blob that isn't UTF-8 text, has a NUL, or is
   in the vault's object store or byte for byte a file in the vault's folder; an added line, commit message or path
   that names a private note (the #733 names scan, :func:`scout.kb.outbound.check_outbound`'s terms), looks like a
   secret, or holds a long base64 or hex run; and anything over the owner's limits.
4. **The rewrite.** Every commit is made again in the snapshot with the bot identity as author and committer (same
   tree, message and dates), so no identity a run chose leaves the machine. It is deterministic, so a later
   stage of the same branch fast-forwards.
5. **The stage.** The snapshot is kept in the broker's folder (``staged/<name>.git``), pushed to the owner's private
   ``staging_remote`` when one is configured (never Scout's repository), and an owner-review record (branch, diff
   stat and check counts) is filed there, which ``scoutctl health`` shows.

Promotion is the owner's own step: ``scoutctl engine promote <name>`` (:func:`promote`), refused for any scheduled
caller, pushes the staged commit, exactly that one, never forced, to Scout's repository. Every git call runs with
hooks, fsmonitor, lazy fetch, replace objects and grafts off and no global or system config (only the owner's
credential helpers, passed with ``-c``), on a git with the 2024 clone fixes. The run reads counts and the failed
check, never a path or content. Every attempt is an ``engine_push`` event in the broker's own log, which health
reads, and in the vault's.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
import posixpath
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import unicodedata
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
# A change's name: the clone's folder and the branch's last part. Lowercase kebab-case (letters and digits, single
# dashes between them), at most 41 characters, always fullmatched: within `[a-z0-9][a-z0-9-]{0,40}`. `engine clone`
# and `engine push` take the same names.
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
MAX_NAME_CHARS = 41
WORKTREES_DIR = ".scout-worktrees"
EVENT = "engine_push"
PUSH_DIR = "engine-push"  # in the run brokers' folder
STAGED_DIR = "staged"
REVIEW_DIR = "review"
EVENTS_NAME = "events.jsonl"

EXIT_STAGED = 0
EXIT_FAILED = 1  # git, the copy or a remote failed: nothing a check refused
EXIT_REFUSED = 2  # a check refused it
EXIT_NOT_RUN = 4  # no broker to stage it, or not the owner (promote)
EXIT_LIMIT = 5  # this run has used its pushes
EXIT_ASK = 3  # promote without --yes: shown, nothing pushed

# Checks, as the run, the event and health name them.
CHECK_REQUEST = "request"
CHECK_CLONE = "clone"
CHECK_BRANCH = "branch"
CHECK_PATHS = "paths"
CHECK_CONTENT = "content"
CHECK_NAMES = "names"
CHECK_SECRETS = "secrets"
CHECK_VAULT = "vault_content"
CHECK_LIMITS = "limits"
CHECK_REMOTE = "remote"
CHECK_PUSH = "push"
CHECK_GIT = "git"

# KB paths, compared case-folded: a folder of either name at any depth, action-items/context/ at any depth, and
# the KB's index file.
KB_DIRS = frozenset({"knowledge-base", "knowledge_base"})
KB_FILES = frozenset({"knowledge-base.md"})
KB_PAIRS = frozenset({("action-items", "context")})
# Never from a run, whatever the content: CI that runs on push with the repository's token (review A14).
FORBIDDEN_TOP = frozenset({".github"})
PATH_CHARS = re.compile(r"[A-Za-z0-9._/-]+")

EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"  # no content to carry; any repository may have it
MODE_SYMLINK = "120000"
MODE_GITLINK = "160000"

# Text that looks like a credential, in an added line, a message or a path.
SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{16,}"),
    re.compile(r"sk-[A-Za-z0-9]{32,}"),
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"xox[abposr]-[A-Za-z0-9-]{10,}"),
)
# An encoded payload: a long unbroken base64 or hex run (a git object id is 40 or 64 hex characters).
ENCODED_RUN = re.compile(r"[A-Za-z0-9+/]{100,}={0,2}|[0-9a-fA-F]{80,}")

# A clone's config, as `git clone` (git 2.3x–2.5x) and `git push -u` write it: these keys, each once.
_CORE_BOOLS = frozenset({"core.filemode", "core.logallrefupdates", "core.ignorecase", "core.precomposeunicode"})
_ORIGIN_FETCH = "+refs/heads/*:refs/remotes/origin/*"
_SAMPLE = ".sample"  # git clone's hook templates; nothing in the hooks folder runs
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
# What the broker copies out of the clone's git dir, and nothing else.
_COPY_TREES = ("objects", "refs")
_COPY_FILES = ("packed-refs", "HEAD")

DEFAULT_SUFFIXES: frozenset[str] = frozenset(
    {
        "",  # a script with no suffix (scripts/scoutctl)
        ".py",
        ".pyi",
        ".md",
        ".sh",
        ".zsh",
        ".bash",
        ".bats",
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
        ".svg",
        ".png",  # main has some; a PNG is binary, so the text rule refuses one from a run anyway
        ".golden",
        ".csv",
        ".xml",
        ".sb",
        ".gitignore",
        ".gitattributes",
    }
)
DEFAULT_IDENTITY = ("Scout", "scout-bot@users.noreply.github.com")

GIT_TIMEOUT_S = 120.0
PUSH_TIMEOUT_S = 240.0
VAULT_WALK_MAX_FILES = 500_000
# git with the fixes for CVE-2024-32002/32004/32465 (clone and local-repository code execution), by minor version.
GIT_FLOOR = {39: 4, 40: 2, 41: 1, 42: 2, 43: 4, 44: 1, 45: 1}
_DEFAULT_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
_CREDENTIAL_KEY = re.compile(r"credential\.(?:.+\.)?(?:helper|username|usehttppath)")
# Each git call reads no hook, no fsmonitor and no ext transport.
_SAFE_C = ("-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "protocol.ext.allow=never")
_FSCK_C = ("-c", "fetch.fsckObjects=true", "-c", "transfer.fsckObjects=true")


@dataclass(frozen=True)
class PushLimits:
    """The owner's engine-push settings (``config.json``'s ``"engine_push"`` in the run brokers' folder)."""

    remote_urls: frozenset[str] = SCOUT_URLS  # where a clone's origin, and a promotion, may point
    staging_remote: str | None = None  # the owner's private remote; None: staged in the broker's folder only
    identity: tuple[str, str] = DEFAULT_IDENTITY
    max_per_run: int = 3
    max_commits: int = 30
    max_files: int = 200
    max_added_lines: int = 1500
    max_blob_bytes: int = 1 << 20
    max_total_bytes: int = 4 << 20
    max_message_bytes: int = 2000
    max_line_chars: int = 4000  # an added line (a phase file's paragraph is one line)
    max_added_bytes: int = 256 << 10  # every added line together
    max_copy_bytes: int = 1 << 30  # the clone's git dir, copied before anything is read from it
    prune_after_days: int = 7  # a broker-made clone with nothing staged goes after this (scout.sandbox.engine_prune)
    suffixes: frozenset[str] | None = DEFAULT_SUFFIXES  # None: any file type


def load_limits(env: Mapping[str, str]) -> PushLimits:
    """The owner's settings; a missing or malformed file, or a value that isn't one, means the default.

    Only the owner's folder, which a run can't write, can name where a run's branch is staged or promoted.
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
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 1 << 40:
            return value
        fallback: int = getattr(default, name)
        return fallback

    def text(value: object) -> bool:
        return isinstance(value, str) and bool(value) and not _control(value)

    urls = section.get("remote_urls")
    remote_urls = frozenset(urls) if isinstance(urls, list) and urls and all(map(text, urls)) else default.remote_urls
    staging = section.get("staging_remote")
    who = section.get("identity")
    identity = (
        (who["name"], who["email"])
        if isinstance(who, dict) and text(who.get("name")) and text(who.get("email")) and "<" not in str(who)
        else default.identity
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
        staging_remote=staging if text(staging) and not public_remote(str(staging), remote_urls) else None,
        identity=identity,
        max_per_run=number("max_per_run"),
        max_commits=number("max_commits"),
        max_files=number("max_files"),
        max_added_lines=number("max_added_lines"),
        max_blob_bytes=number("max_blob_bytes"),
        max_total_bytes=number("max_total_bytes"),
        max_message_bytes=number("max_message_bytes"),
        max_line_chars=number("max_line_chars"),
        max_added_bytes=number("max_added_bytes"),
        prune_after_days=number("prune_after_days"),
        max_copy_bytes=number("max_copy_bytes"),
        suffixes=suffixes,
    )


def url_key(url: str) -> str:
    """A remote's spelling folded to compare (review M3): no scheme, user, port, case, ``www.``, ``ssh.`` or trailing
    dot on the host, percent-encoding, ``//``, ``/./``, ``x/../``, trailing ``/`` or ``.git``; the scp form
    ``host:path`` as ``host/path``; a local path resolved (``~`` is the account's home, never ``$HOME``)."""
    from urllib.parse import unquote

    from scout.kb import hook_paths

    u = unquote(url.strip())
    scp = re.fullmatch(r"(?:[^@/:]+@)?([^/:]+):(?!//)(.*)", u)
    if "://" in u:
        u = u.split("://", 1)[1]
        u = u.split("@", 1)[1] if "@" in u.split("/", 1)[0] else u
        host, _, rest = u.partition("/")
    elif scp is not None and not u.startswith(("/", ".", "~")):
        host, rest = scp[1], scp[2]
    else:
        if u == "~" or u.startswith("~/"):
            u = str(hook_paths.account_home()) + u[1:]
        return _strip_git(os.path.realpath(u).casefold())
    host = host.split(":", 1)[0].rstrip(".").casefold()
    for prefix in ("www.", "ssh."):
        host = host.removeprefix(prefix)
    path = posixpath.normpath("/" + rest).lstrip("/")
    return _strip_git(f"{host}/{path}".casefold())


def _strip_git(u: str) -> str:
    u = u.rstrip("/")
    while u.endswith((".git", "/")):
        u = u.removesuffix(".git").rstrip("/")
    return u


def public_remote(url: str, remote_urls: Iterable[str]) -> bool:
    """Whether ``url`` is Scout's repository (or one the owner listed as its origin), however it is spelled."""
    keys = {url_key(u) for u in (*SCOUT_URLS, *remote_urls)}
    return url_key(url) in keys


def _control(text: str) -> bool:
    return any(ord(c) < 32 or ord(c) == 127 for c in text)


@dataclass
class PushResult:
    """What the run reads (counts and the failed check, never a path or content) and what the event records."""

    exit: int
    status: str  # "staged" | "refused" | "failed" | "not_run"
    check: str = ""
    reason: str = ""
    name: str = ""
    commits: int = 0
    files: int = 0
    bytes: int = 0
    added_lines: int = 0
    sha: str = ""  # the staged commit
    where: str = ""  # "local" | "staging"
    extra: dict[str, int] = field(default_factory=dict)

    def line(self) -> str:
        branch = f"scout/{self.name}" if self.name else "the branch"
        if self.status == "staged":
            place = "the owner's staging remote" if self.where == "staging" else "the broker's folder"
            return (
                f"engine push: staged {branch} for the owner's review in {place} ({_count(self.commits, 'commit')}, "
                f"{_count(self.files, 'file')}, +{self.added_lines} lines); the owner promotes it"
            )
        word = {"refused": "refused", "failed": "failed", "not_run": "not run"}.get(self.status, self.status)
        check = f" [{self.check}]" if self.check else ""
        return f"engine push {word}{check}: {self.reason}"

    def payload(self, run: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {
            "status": self.status,
            "check": self.check,
            "branch": f"scout/{self.name}" if _good_name(self.name) else "",
            "commits": self.commits,
            "files": self.files,
            "bytes": self.bytes,
            "added_lines": self.added_lines,
        }
        if self.sha:
            out["sha"] = self.sha
        if self.where:
            out["where"] = self.where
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
    """The only variables a git call gets: no global or system config, no lazy fetch, no replace objects, no grafts,
    no prompt."""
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
        "GIT_NO_LAZY_FETCH": "1",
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
        extra_env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        argv = ["git", *_SAFE_C, *self.extra_c]
        if git_dir is not None:
            argv.append(f"--git-dir={git_dir}")
        argv.extend(args)
        if _STOPPING.is_set():
            raise Refusal(CHECK_GIT, "the broker is stopping", exit_code=EXIT_FAILED)
        try:
            # Its own process group, so a timeout or a stopping broker stops git and every helper it started
            # (index-pack, the https or ssh transport), not git alone.
            child = subprocess.Popen(
                argv,
                cwd=str(cwd) if cwd is not None else "/",
                env={**self.env, **(extra_env or {})},
                stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as e:  # pragma: no cover - git missing
            raise Refusal(CHECK_GIT, f"git didn't finish ({type(e).__name__})", exit_code=EXIT_FAILED) from None
        with _LIVE_LOCK:
            _LIVE.add(child)
        try:
            if _STOPPING.is_set():  # stop_git ran between the check above and the registration
                _stop_group(child)
            # Bytes, decoded here: text mode's universal newlines turn a bare CR into a line break, and the rest of
            # an added line then lost its "+" and was never scanned (review B1).
            try:
                out, err = child.communicate(
                    None if stdin is None else stdin.encode("utf-8", "surrogateescape"), timeout=timeout
                )
            except subprocess.TimeoutExpired:
                _stop_group(child)
                child.communicate()
                raise Refusal(CHECK_GIT, "git didn't finish (TimeoutExpired)", exit_code=EXIT_FAILED) from None
            except BaseException:  # pragma: no cover - an interrupt in the owner's terminal: git goes with it
                _stop_group(child)
                child.wait()
                raise
        finally:
            with _LIVE_LOCK:
                _LIVE.discard(child)
        if _STOPPING.is_set():
            raise Refusal(CHECK_GIT, "the broker is stopping", exit_code=EXIT_FAILED)
        proc = subprocess.CompletedProcess(
            argv,
            child.returncode,
            out.decode("utf-8", "surrogateescape"),
            err.decode("utf-8", "surrogateescape"),
        )
        if check and proc.returncode != 0:
            raise _GitFailed(proc.returncode)
        return proc

    def out(self, *args: str, **kw: Any) -> str:
        return self.run(*args, **kw).stdout


# Every git this process runs, so a broker that is stopping can stop the clone or push its worker is running
# (scout.sandbox.broker.serve): the wrapper waits for the broker as the run ends, and a clone may take 600 s.
_LIVE: set[subprocess.Popen[bytes]] = set()
_LIVE_LOCK = threading.Lock()
_STOPPING = threading.Event()


def _stop_group(child: subprocess.Popen[bytes]) -> None:
    # A known, accepted window (review N5): `communicate` reaps git before `run` drops it from _LIVE, so a stop_git
    # landing in between signals a process group id the kernel may already have handed to a new process of this
    # user's. It needs a pid reused within microseconds, by a process that made itself a group leader.
    with contextlib.suppress(OSError):
        os.killpg(child.pid, signal.SIGKILL)


def stop_git() -> int:
    """Stop every git this process is running, with what each started, and refuse new ones until
    :func:`resume_git`: the broker stopping while a worker clones or pushes. Returns how many were stopped."""
    _STOPPING.set()
    with _LIVE_LOCK:
        live = list(_LIVE)
    for child in live:
        _stop_group(child)
    return len(live)


def resume_git() -> None:
    _STOPPING.clear()


class _GitFailed(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(f"git exited {code}")
        self.code = code


def git_version(git: Git) -> tuple[int, int, int] | None:
    found = re.search(r"(\d+)\.(\d+)\.(\d+)", git.out("--version"))
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def check_git_version(git: Git) -> None:
    """Refuse a git without the 2024 fixes for code execution through a cloned or local repository."""
    version = git_version(git)
    ok = (
        version is not None
        and version[0] == 2
        and (version[1] > max(GIT_FLOOR) or (version[1] in GIT_FLOOR and version[2] >= GIT_FLOOR[version[1]]))
    )
    if not ok and not (version is not None and version[0] > 2):
        raise Refusal(CHECK_GIT, "this git is older than the 2024 fixes for cloned repositories; update git")


def credential_args(env: Mapping[str, str]) -> tuple[str, ...]:
    """The owner's credential helpers, from their own global and system config, as ``-c`` pairs.

    Pushes read no global or system config, but a remote needs the owner's login (osxkeychain, ``gh auth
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
        if key and _CREDENTIAL_KEY.fullmatch(key.lower()) and not _control(value):
            out += ["-c", f"{key}={value}"]
    return tuple(out)


# -- 1. the clone --------------------------------------------------------------------------------------------------


def _lstat_dir(path: Path, what: str, check: str = CHECK_CLONE) -> os.stat_result:
    try:
        st = os.lstat(path)
    except OSError:
        raise Refusal(check, f"there is no {what}") from None
    if stat.S_ISLNK(st.st_mode):
        raise Refusal(check, f"the {what} is a symlink")
    if not stat.S_ISDIR(st.st_mode):
        raise Refusal(check, f"the {what} isn't a folder")
    if st.st_uid != os.getuid():  # pragma: no cover - a test can't make another user's folder
        raise Refusal(check, f"the {what} isn't this user's")
    return st


def clone_dir(env: Mapping[str, str], name: str) -> Path:
    return Path(env.get("HOME") or Path.home()) / WORKTREES_DIR / name


def _good_name(name: object) -> bool:
    return isinstance(name, str) and len(name) <= MAX_NAME_CHARS and NAME.fullmatch(name) is not None


def check_name(name: object) -> str:
    if not _good_name(name):
        raise Refusal(
            CHECK_REQUEST,
            f"the name must be lowercase kebab-case (letters and digits, single dashes between them), at most "
            f"{MAX_NAME_CHARS} characters",
        )
    assert isinstance(name, str)
    return name


def _born(st: os.stat_result) -> float:
    return float(getattr(st, "st_birthtime", st.st_ctime))


def clone_git_dir(env: Mapping[str, str], name: str) -> tuple[Path, os.stat_result]:
    """``~/.scout-worktrees/<name>/.git`` and its ``lstat``: real folders all the way, no link and no gitfile."""
    clone = clone_dir(env, name)
    _lstat_dir(clone.parent, f"{WORKTREES_DIR} folder")
    return _git_dir_of(clone)


def _git_dir_of(clone: Path) -> tuple[Path, os.stat_result]:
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
    return dotgit, _lstat_dir(dotgit, "clone's .git folder")


def check_clone(
    env: Mapping[str, str], name: str, limits: PushLimits, git: Git, *, not_before: float | None = None
) -> str:
    """Check ``~/.scout-worktrees/<name>`` is a plain clone of Scout's (step 1); return its origin, one of the
    owner's URLs. With ``not_before`` (the run's start), the clone's git dir must have been made since."""
    dotgit, st = clone_git_dir(env, name)
    if not_before is not None and _born(st) < not_before - 60:
        raise Refusal(CHECK_CLONE, "the clone was made before this run; make a fresh clone in this run")
    return _check_git_dir(dotgit, name, limits, git)


def check_repo(clone: Path, name: str, limits: PushLimits, git: Git) -> str:
    """:func:`check_clone` for the clone at ``clone``, wherever it is (``engine clone`` checks the one it made in its
    own folder before moving it into place); its origin."""
    dotgit, _ = _git_dir_of(clone)
    return _check_git_dir(dotgit, name, limits, git)


def _check_git_dir(dotgit: Path, name: str, limits: PushLimits, git: Git) -> str:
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


# -- 2. the copy and the snapshot ----------------------------------------------------------------------------------


def copy_git_dir(src: Path, dest: Path, max_bytes: int) -> None:
    """Copy the clone's object store and refs into ``dest`` (a bare repository of the broker's own), refusing any
    link and anything but plain files and folders, each opened without following a link (review C5: a linked
    ``objects/pack`` read another repository's objects). ``objects/info/`` and promisor marks are left behind."""
    dest.mkdir(mode=0o700)
    total = 0

    def copy_file(s: Path, d: Path) -> None:
        nonlocal total
        try:
            fd = os.open(s, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            raise Refusal(CHECK_CLONE, "the clone's git dir has a link or a file that can't be read") from None
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise Refusal(CHECK_CLONE, "the clone's git dir has something that isn't a plain file")
            total += st.st_size
            if total > max_bytes:
                raise Refusal(CHECK_LIMITS, f"the clone's git dir is larger than the owner's {max_bytes} bytes")
            with open(d, "wb") as out:
                while chunk := os.read(fd, 1 << 20):
                    out.write(chunk)
        finally:
            os.close(fd)

    for name in _COPY_FILES:
        if os.path.lexists(src / name):
            copy_file(src / name, dest / name)
    for tree in _COPY_TREES:
        _lstat_dir(src / tree, f"clone's {tree} folder")
        stack = [Path(tree)]
        while stack:
            rel = stack.pop()
            (dest / rel).mkdir(mode=0o700, exist_ok=True)
            with os.scandir(src / rel) as it:
                entries = list(it)
            for entry in entries:
                sub = rel / entry.name
                if sub.parts[:2] == ("objects", "info") or entry.name.endswith(".promisor"):
                    continue
                st = entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(st.st_mode):
                    stack.append(sub)
                elif stat.S_ISREG(st.st_mode):
                    copy_file(src / sub, dest / sub)
                else:
                    raise Refusal(CHECK_CLONE, "the clone's git dir has a link or a special file")
    (dest / "config").write_text("[core]\n\trepositoryformatversion = 0\n\tbare = true\n", encoding="utf-8")


@dataclass(frozen=True)
class Snapshot:
    git_dir: Path
    tip: str
    clone_main: str
    main: str


_BRANCH_REF = "refs/heads/scout/{name}"
_CLONE_MAIN = "refs/scout/clone-main"
_REMOTE_MAIN = "refs/scout/remote-main"
_STAGED_BASE = "refs/scout/base"


def _snapshot(git: Git, snap: Path, copy: Path, name: str, url: str, creds: tuple[str, ...]) -> Snapshot:
    branch = _BRANCH_REF.format(name=name)
    try:
        git.out("init", "-q", "--bare", "--template=", str(snap))
    except _GitFailed:  # pragma: no cover - the owner's folder is writable, or _private_dir refused it
        raise Refusal(CHECK_GIT, "the broker couldn't make its snapshot", exit_code=EXIT_FAILED) from None
    fetch = ("fetch", "-q", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules")
    try:
        git.out(
            *_FSCK_C, *fetch, str(copy), f"+{branch}:{branch}", f"+refs/remotes/origin/main:{_CLONE_MAIN}", git_dir=snap
        )
    except _GitFailed:
        raise Refusal(
            CHECK_BRANCH, f"the clone has no scout/{name} branch and origin/main, or their objects fail git's check"
        ) from None
    try:
        Git(git.env, creds).out(
            *_FSCK_C, *fetch, url, f"+refs/heads/main:{_REMOTE_MAIN}", git_dir=snap, timeout=PUSH_TIMEOUT_S
        )
    except _GitFailed:
        raise Refusal(CHECK_REMOTE, "Scout's main couldn't be fetched", exit_code=EXIT_FAILED) from None

    def commit(ref: str) -> str:
        try:
            return git.out("rev-parse", "--verify", "-q", f"{ref}^{{commit}}", git_dir=snap).strip()
        except _GitFailed:
            raise Refusal(CHECK_BRANCH, "the branch isn't a commit") from None

    return Snapshot(snap, commit(branch), commit(_CLONE_MAIN), commit(_REMOTE_MAIN))


def _is_ancestor(git: Git, snap: Path, a: str, b: str) -> bool:
    proc = git.run("merge-base", "--is-ancestor", a, b, git_dir=snap, check=False)
    if proc.returncode not in (0, 1):  # pragma: no cover - both are commits in the snapshot
        raise Refusal(CHECK_BRANCH, "git couldn't compare the branch with main")
    return proc.returncode == 0


# -- 3. the checks -------------------------------------------------------------------------------------------------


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
    """The commits to stage, oldest first."""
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
            out.append(Change(meta[1], meta[3], fields[i + 1]))
            i += 2
    return out


def check_paths(git: Git, s: Snapshot, found: Sequence[Change], limits: PushLimits) -> int:
    """Paths and file types; the number of distinct paths."""
    top = {n for n in git.out("ls-tree", "-d", "--name-only", "-z", s.main, git_dir=s.git_dir).split("\0") if n}

    def refuse(test: Any, why: str, key: str) -> None:
        n = sum(1 for ch in found if test(ch))
        if n:
            raise Refusal(CHECK_PATHS, f"{_count(n, 'change')} {why}", **{key: n})

    refuse(
        lambda ch: not PATH_CHARS.fullmatch(ch.path), "to a path with a character outside A-Z a-z 0-9 . _ / -", "chars"
    )
    refuse(lambda ch: kb_path(ch.path), "to a KB path", "kb_paths")
    refuse(lambda ch: ch.path.split("/", 1)[0].casefold() in FORBIDDEN_TOP, "to .github/", "github")
    refuse(lambda ch: "/" not in ch.path, "to a top-level file", "top_level")
    refuse(lambda ch: ch.path.split("/", 1)[0] not in top, "outside the folders Scout's main has", "outside")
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
    """(id, type, size) of every object ``main..tip`` reaches that ``main`` doesn't."""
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
    blobs = [size for _, kind, size in objects if kind == "blob"]
    big = sum(1 for size in blobs if size > limits.max_blob_bytes)
    if big:
        raise Refusal(CHECK_LIMITS, f"{_count(big, 'file')} larger than the owner's {limits.max_blob_bytes} bytes")
    total = sum(blobs)
    if total > limits.max_total_bytes:
        raise Refusal(CHECK_LIMITS, f"{total} bytes of new content, more than the owner's {limits.max_total_bytes}")
    return total


def read_blobs(git: Git, snap: Path, ids: Iterable[str]) -> dict[str, bytes]:
    """The content of each blob (all within the owner's byte limits by now)."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    proc = subprocess.run(
        ["git", *_SAFE_C, f"--git-dir={snap}", "cat-file", "--batch"],
        input=("\n".join(wanted) + "\n").encode(),
        env=git.env,
        cwd="/",
        capture_output=True,
        timeout=GIT_TIMEOUT_S,
        check=False,
    )
    data, out, at = proc.stdout, {}, 0
    for oid in wanted:
        end = data.index(b"\n", at)
        size = int(data[at:end].split()[2])
        out[oid] = data[end + 1 : end + 1 + size]
        at = end + 1 + size + 1
    return out


def hidden_chars(text: str) -> bool:
    """A control character other than tab, LF and a CR before an LF, or an invisible format or separator character
    (zero-width, bidi, U+2028/9): what can hide text from a reader or from a line-by-line scan (review N2, B1)."""
    if _BARE_CR.search(text):
        return True
    return any(c not in "\t\n\r" and unicodedata.category(c) in _HIDDEN_CATEGORIES for c in set(text))


_BARE_CR = re.compile(r"\r(?!\n)")


# Cs: a lone surrogate is a byte that isn't UTF-8, decoded with surrogateescape (review round 4, N1).
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Cs"})


def check_text(blobs: Mapping[str, bytes]) -> None:
    """Every new file is UTF-8 text with no NUL, other control character or invisible format character."""
    binary = hidden = 0
    for content in blobs.values():
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            binary += 1
            continue
        if "\0" in text:
            binary += 1
        elif hidden_chars(text):
            hidden += 1
    if binary:
        raise Refusal(CHECK_CONTENT, f"{_count(binary, 'file')} that isn't UTF-8 text", binary=binary)
    if hidden:
        raise Refusal(
            CHECK_CONTENT, f"{_count(hidden, 'file')} with a control or invisible format character", hidden=hidden
        )


def added_lines(git: Git, snap: Path, commits: Sequence[str]) -> list[str]:
    """Every line any commit adds (a later commit may remove it: it is sent all the same)."""
    out: list[str] = []
    for c in commits:
        patch = git.out(
            "diff-tree",
            "-p",
            "-U0",
            "--no-color",
            "--no-ext-diff",
            "--no-textconv",
            "--no-commit-id",
            f"{c}^",
            c,
            git_dir=snap,
        )
        out.extend(_added(patch))
    return out


def _added(patch: str) -> list[str]:
    """The ``+`` lines of a patch's hunks. A file's headers (``+++ b/…``) come only before its first ``@@``, and every
    line in a hunk starts with ``+``, ``-``, `` `` or ``\\``, so a ``diff --git`` line can only be the next file's.
    Split on ``\\n`` only: ``splitlines`` would also split a line at a form feed, U+2028 and the like, and a piece
    after one was dropped (review N1, N2)."""
    out: list[str] = []
    in_hunk = False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and line.startswith("+"):
            out.append(line[1:])
    return out


@dataclass
class CommitInfo:
    sha: str
    tree: str
    parent: str
    author_date: str
    committer_date: str
    message: str


def commit_infos(git: Git, snap: Path, commits: Sequence[str]) -> list[CommitInfo]:
    out: list[CommitInfo] = []
    for c in commits:
        raw = git.out("cat-file", "commit", c, git_dir=snap)
        head, _, message = raw.partition("\n\n")
        fields: dict[str, str] = {}
        for line in head.split("\n"):
            key, _, value = line.partition(" ")
            fields.setdefault(key, value)
        out.append(
            CommitInfo(
                c,
                fields["tree"],
                fields["parent"],
                _git_date(fields["author"]),
                _git_date(fields["committer"]),
                message,
            )
        )
    return out


def _git_date(ident: str) -> str:
    """``<seconds> <zone>`` from an ident line, as git takes it back (``@<seconds> <zone>``)."""
    parts = ident.rsplit(" ", 2)
    return f"@{parts[-2]} {parts[-1]}"


def check_messages(infos: Sequence[CommitInfo], limits: PushLimits) -> None:
    hidden = sum(1 for i in infos if hidden_chars(i.message))
    if hidden:
        raise Refusal(CHECK_CONTENT, f"{_count(hidden, 'commit message')} with a control or invisible character")
    long = sum(1 for i in infos if len(i.message.encode("utf-8", "surrogateescape")) > limits.max_message_bytes)
    if long:
        raise Refusal(
            CHECK_LIMITS, f"{_count(long, 'commit message')} longer than the owner's {limits.max_message_bytes} bytes"
        )


def check_words(vault: Path, texts: Sequence[str]) -> None:
    """Added lines, commit messages and paths: no private note named, no secret, no encoded run, under the cap."""
    lines = [ln for t in texts for ln in t.split("\n")]
    secrets = sum(1 for ln in lines if any(p.search(ln) for p in SECRET_PATTERNS))
    if secrets:
        raise Refusal(CHECK_SECRETS, f"{_count(secrets, 'line')} that look like a credential", secrets=secrets)
    encoded = sum(1 for ln in lines if ENCODED_RUN.search(ln))
    if encoded:
        raise Refusal(CHECK_CONTENT, f"{_count(encoded, 'line')} with a long base64 or hex run", encoded=encoded)
    from scout.kb import outbound
    from scout.kb.shared_reads import SharedReadsUnreadable

    try:
        terms = outbound.outbound_terms(vault, "public_repo")
        hits = 0 if terms is None else len(outbound.find_mentions("\n".join(lines), terms, allow_markers=False))
    except (SharedReadsUnreadable, OSError):
        raise Refusal(CHECK_NAMES, "the vault's private names can't be read, so the text can't be checked") from None
    if hits:
        raise Refusal(CHECK_NAMES, f"{_count(hits, 'line')} that name a private note", names=hits)


def _vault_git_dir(git: Git, vault: Path) -> Path:
    """The vault's git dir (``--git-dir``, never a search), refused when it could fetch objects lazily (review C3)."""
    from scout.kb import hook_paths

    unreadable = Refusal(CHECK_VAULT, "the vault's git store can't be read, so the content can't be checked")
    dirs = hook_paths.git_dirs(vault)
    if not dirs:
        raise unreadable
    try:
        text = git.out("config", "--local", "--includes", "--null", "--list", git_dir=dirs[0])
    except _GitFailed:
        raise unreadable from None
    for item in text.split("\0"):
        key = item.partition("\n")[0].lower()
        if key == "extensions.partialclone" or key.endswith((".promisor", ".partialclonefilter")):
            raise Refusal(CHECK_VAULT, "the vault is a partial clone, which could run a fetch; the owner fixes it")
    return dirs[0]


def check_vault(git: Git, vault: Path, objects: Sequence[tuple[str, str, int]]) -> None:
    """No new blob is in the vault's object store or, byte for byte, a file in the vault's folder."""
    gd = _vault_git_dir(git, vault)  # first: a branch with no new blob still needs a vault to check against
    blobs = {oid: size for oid, kind, size in objects if kind == "blob" and oid != EMPTY_BLOB}
    if not blobs:
        return
    try:
        text = git.out(
            "cat-file", "--batch-check=%(objectname) %(objecttype)", git_dir=gd, stdin="\n".join(blobs) + "\n"
        )
    except _GitFailed:  # pragma: no cover - a vault git can list but not read
        raise Refusal(CHECK_VAULT, "the vault's git store can't be read, so the content can't be checked") from None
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
    """Which of ``blobs`` are a file in the vault's folder, committed or not; only the vault's own top-level
    ``.git`` is skipped (a nested one is a folder like any other: review A15).

    Only a regular file whose size is one of the blobs' is read, opened without following a link and without
    blocking, so a link, a FIFO or a device a run puts in the vault can't take the broker elsewhere or stall it.
    """
    sizes = set(blobs.values())
    found: set[str] = set()
    seen = 0
    top_git = vault / ".git"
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
                    if Path(entry.path) != top_git:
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


# -- 4. the rewrite ------------------------------------------------------------------------------------------------


def rewrite(git: Git, s: Snapshot, infos: Sequence[CommitInfo], identity: tuple[str, str]) -> str:
    """Make each commit again with the bot identity, the same tree and message, and dates of its own: the first
    commit's parent's commit time plus 1, 2, … seconds, in UTC, so a run's dates carry nothing (review L1). The
    same branch makes the same commits, so a later stage fast-forwards. Return the new tip."""
    name, email = identity
    base = int(git.out("show", "-s", "--format=%ct", infos[0].parent, git_dir=s.git_dir).strip())
    mapped: dict[str, str] = {}
    tip = ""
    for i, info in enumerate(infos, 1):
        when = f"@{base + i} +0000"
        parent = mapped.get(info.parent, info.parent)
        tip = git.out(
            "commit-tree",
            info.tree,
            "-p",
            parent,
            git_dir=s.git_dir,
            stdin=info.message,
            extra_env={
                "GIT_AUTHOR_NAME": name,
                "GIT_AUTHOR_EMAIL": email,
                "GIT_COMMITTER_NAME": name,
                "GIT_COMMITTER_EMAIL": email,
                "GIT_AUTHOR_DATE": when,
                "GIT_COMMITTER_DATE": when,
            },
        ).strip()
        mapped[info.sha] = tip
    git.out("update-ref", _BRANCH_STAGED, tip, git_dir=s.git_dir)
    git.out("update-ref", _STAGED_BASE, s.main, git_dir=s.git_dir)
    return tip


_BRANCH_STAGED = "refs/heads/staged"


# -- 5. the stage --------------------------------------------------------------------------------------------------


def push_dir(env: Mapping[str, str]) -> Path:
    from scout.sandbox.broker import owner_dir

    return owner_dir(env) / PUSH_DIR


def _push_exact(git: Git, snap: Path, url: str, sha: str, name: str, creds: tuple[str, ...]) -> None:
    """Push exactly ``sha`` to ``refs/heads/scout/<name>`` at ``url``: no force, no other ref."""
    proc = Git(git.env, creds).run(
        "push",
        "--porcelain",
        "--no-verify",
        "--no-recurse-submodules",
        "--no-follow-tags",
        url,
        f"{sha}:{_BRANCH_REF.format(name=name)}",
        git_dir=snap,
        timeout=PUSH_TIMEOUT_S,
        check=False,
    )
    if proc.returncode == 0:
        return
    said = proc.stdout + proc.stderr
    if "[rejected]" in said or "non-fast-forward" in said or "fetch first" in said:
        raise Refusal(
            CHECK_PUSH,
            f"the remote's scout/{name} has commits this branch lacks; nothing was forced",
            exit_code=EXIT_FAILED,
        )
    raise Refusal(CHECK_PUSH, f"git push failed (exit {proc.returncode})", exit_code=EXIT_FAILED)


def _diffstat(git: Git, snap: Path, base: str, tip: str) -> dict[str, int]:
    text = git.out("diff", "--shortstat", "--no-ext-diff", base, tip, git_dir=snap)
    out: dict[str, int] = {}
    for key, word in (("files", "file"), ("insertions", "insertion"), ("deletions", "deletion")):
        found = re.search(rf"(\d+) {word}", text)
        out[key] = int(found[1]) if found else 0
    return out


def stage(
    git: Git,
    env: Mapping[str, str],
    snap: Path,
    s: Snapshot,
    name: str,
    tip: str,
    origin: str,
    limits: PushLimits,
    creds: tuple[str, ...],
    counts: Mapping[str, int],
    run: str | None,
) -> str:
    """Keep the snapshot as ``staged/<name>.git``, push it to the staging remote if there is one, and file the
    owner-review record. Return where it is staged."""
    where = "local"
    if limits.staging_remote:
        _push_exact(git, snap, limits.staging_remote, tip, name, creds)
        where = "staging"
    base = push_dir(env)
    staged = base / STAGED_DIR / f"{name}.git"
    staged.parent.mkdir(mode=0o700, exist_ok=True)
    old = staged.with_name(f"{name}.git.old")
    if staged.exists():
        shutil.rmtree(old, ignore_errors=True)
        staged.rename(old)
    snap.rename(staged)
    shutil.rmtree(old, ignore_errors=True)
    review = base / REVIEW_DIR
    review.mkdir(mode=0o700, exist_ok=True)
    record = {
        "name": name,
        "branch": f"scout/{name}",
        "sha": tip,
        "base": s.main,
        "origin": origin,
        "where": where,
        "staging_remote": bool(limits.staging_remote),
        "git_dir": str(staged),
        "at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "run": run or "",
        "status": "pending",
        "diffstat": _diffstat(git, staged, s.main, tip),
        **{k: int(v) for k, v in counts.items()},
    }
    _write_json(review / f"{name}.json", record)
    return where


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    _write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def _write_text(path: Path, text: str) -> None:
    """Write ``path`` whole or not at all (a temp file renamed over it), never through a link."""
    from scout import safe_write

    safe_write.atomic_write_text(path, text, mode=0o600)


SUSPICIOUS_RUN = re.compile(r"[A-Za-z0-9+/=]{40,}|[0-9a-fA-F]{32,}")


@dataclass
class Verified:
    commits: int
    files: int
    bytes: int
    added_lines: int
    suspicious: int  # lines with a shorter encoded-looking run: shown to the owner, not refused (review L2)
    infos: list[CommitInfo]


def verify(git: Git, s: Snapshot, vault: Path, limits: PushLimits, seen: dict[str, int] | None = None) -> Verified:
    """Every check on ``s.main..s.tip`` (step 3): at the stage, and again when the owner promotes (review M2).
    ``seen`` gets each count as it is known, for a refusal's report."""
    seen = {} if seen is None else seen
    found_commits = check_branch(git, s, limits)
    seen["commits"] = len(found_commits)
    found = changes(git, s.git_dir, found_commits)
    files = seen["files"] = check_paths(git, s, found, limits)
    objects = new_objects(git, s)
    total = seen["bytes"] = check_sizes(objects, limits)
    blobs = read_blobs(git, s.git_dir, [oid for oid, kind, _ in objects if kind == "blob"])
    check_text(blobs)
    infos = commit_infos(git, s.git_dir, found_commits)
    check_messages(infos, limits)
    added = added_lines(git, s.git_dir, found_commits)
    seen["added_lines"] = len(added)
    check_added(added, limits)
    check_words(vault, [*added, *(i.message for i in infos), *(ch.path for ch in found)])
    check_vault(git, vault, objects)
    suspicious = sum(1 for line in added if SUSPICIOUS_RUN.search(line))
    return Verified(len(found_commits), files, total, len(added), suspicious, infos)


def check_added(added: Sequence[str], limits: PushLimits) -> None:
    if len(added) > limits.max_added_lines:
        raise Refusal(
            CHECK_LIMITS, f"{len(added)} added lines, more than the owner's {limits.max_added_lines}; ask the owner"
        )
    long = sum(1 for line in added if len(line) > limits.max_line_chars)
    if long:
        raise Refusal(CHECK_LIMITS, f"{_count(long, 'added line')} longer than the owner's {limits.max_line_chars}")
    size = sum(len(line.encode("utf-8", "surrogateescape")) + 1 for line in added)
    if size > limits.max_added_bytes:
        raise Refusal(CHECK_LIMITS, f"{size} bytes of added lines, more than the owner's {limits.max_added_bytes}")


def push(
    name: object,
    *,
    vault: Path,
    env: Mapping[str, str],
    limits: PushLimits | None = None,
    run: str | None = None,
    not_before: float | None = None,
) -> PushResult:
    """Check ``~/.scout-worktrees/<name>``'s ``scout/<name>`` and stage it for the owner; never raises a refusal."""
    limits = limits or load_limits(env)
    shown = str(name) if _good_name(name) else ""
    git = Git(git_env(env))
    seen: dict[str, int] = {}
    try:
        name = check_name(name)
        check_git_version(git)
        origin = check_clone(env, name, limits, git, not_before=not_before)
        creds = credential_args(env)
        base = push_dir(env)
        _private_dir(base)
        work = Path(tempfile.mkdtemp(prefix="snap.", dir=base))
        try:
            copy = work / "copy.git"
            copy_git_dir(clone_dir(env, name) / ".git", copy, limits.max_copy_bytes)
            snap = work / "repo.git"
            s = _snapshot(git, snap, copy, name, origin, creds)
            v = verify(git, s, vault, limits, seen)
            tip = rewrite(git, s, v.infos, limits.identity)
            counts = {
                "commits": v.commits,
                "files": v.files,
                "bytes": v.bytes,
                "added_lines": v.added_lines,
                "suspicious_lines": v.suspicious,
            }
            where = stage(git, env, snap, s, name, tip, origin, limits, creds, counts, run)
        finally:
            shutil.rmtree(work, ignore_errors=True)
    except Refusal as r:
        status = "refused" if r.exit_code == EXIT_REFUSED else "failed"
        return _result(r.exit_code, status, r.check, r.reason, shown, seen, extra=dict(r.counts))
    except _GitFailed as e:
        return _result(EXIT_FAILED, "failed", CHECK_GIT, f"a git check failed (exit {e.code})", shown, seen)
    return _result(EXIT_STAGED, "staged", "", "", shown, seen, sha=tip, where=where)


def _result(
    exit_code: int,
    status: str,
    check: str,
    reason: str,
    name: str,
    seen: Mapping[str, int],
    *,
    sha: str = "",
    where: str = "",
    extra: dict[str, int] | None = None,
) -> PushResult:
    return PushResult(
        exit_code,
        status,
        check,
        reason,
        name,
        commits=int(seen.get("commits", 0)),
        files=int(seen.get("files", 0)),
        bytes=int(seen.get("bytes", 0)),
        added_lines=int(seen.get("added_lines", 0)),
        sha=sha,
        where=where,
        extra=extra or {},
    )


def _private_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise Refusal(CHECK_GIT, "the broker's engine-push folder isn't its own", exit_code=EXIT_FAILED)
    os.chmod(path, 0o700)
    # Work folders a broker that was stopped mid-check left: an hour old at least, nothing reads them.
    cutoff = time.time() - 3600
    with os.scandir(path) as it:
        for entry in it:
            if entry.name.startswith("snap.") and entry.stat(follow_symlinks=False).st_mtime < cutoff:
                shutil.rmtree(entry.path, ignore_errors=True)


# -- records -------------------------------------------------------------------------------------------------------


def _slot(env: Mapping[str, str]) -> str | None:
    """The run's schedule from its environment, when it is a well-formed label; None for the owner's own push."""
    from scout.changes import run_commits

    mode = run_commits.mode_label(env.get("SCOUT_MODE"))
    return None if mode == "unknown" else mode


def record(vault: Path, result: PushResult, *, run: str | None, source: str, env: Mapping[str, str]) -> None:
    """The ``engine_push`` event: in the broker's own log (health reads it; a run can't write it) and the vault's.
    Best effort: the outcome stands without it."""
    from scout import safe_write
    from scout.events import now_iso

    payload = result.payload(run)
    # The schedule this run belongs to (a scheduled runner exports its slot key as SCOUT_MODE): health counts a
    # schedule's repeated refusals by it, never by the broker's per-run id.
    slot = _slot(env)
    if slot:
        payload["slot"] = slot
    row = {"ts": now_iso(), "kind": EVENT, "source": source, "payload": payload}
    try:
        base = push_dir(env)
        _private_dir(base)
        with safe_write.open_append(base / EVENTS_NAME, mode=0o600) as f:
            f.write(json.dumps(row, sort_keys=True) + "\n")
    except (OSError, Refusal):
        pass
    try:
        from scout import paths
        from scout.events import append_event

        append_event(paths.logs_dir(vault), kind=EVENT, source=source, payload=payload)
    except Exception:  # noqa: BLE001, S110 - an unwritable vault log never turns a stage into a failure
        pass


def read_events(env: Mapping[str, str], *, since: dt.datetime) -> list[dict[str, Any]]:
    """The broker's own ``engine_push`` rows at or after ``since``, oldest first; each payload with its ``ts``."""
    try:
        text = (push_dir(env) / EVENTS_NAME).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rows: list[dict[str, Any]] = []
    for line in text.splitlines():
        try:
            obj = json.loads(line)
            ts = dt.datetime.fromisoformat(str(obj["ts"]).replace("Z", "+00:00"))
        except (ValueError, KeyError, TypeError):
            continue
        payload = obj.get("payload") if isinstance(obj, dict) else None
        if ts >= since and isinstance(payload, dict):
            rows.append({**payload, "ts": ts})
    return rows


def reviews(env: Mapping[str, str]) -> list[dict[str, Any]]:
    """Every owner-review record, oldest first."""
    folder = push_dir(env) / REVIEW_DIR
    out: list[dict[str, Any]] = []
    try:
        paths_ = sorted(folder.glob("*.json"))
    except OSError:  # pragma: no cover - an unreadable folder
        return []
    for p in paths_:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict) and _good_name(data.get("name")):
            out.append(data)
    return sorted(out, key=lambda r: str(r.get("at")))


def describe(results: Iterable[Mapping[str, Any]]) -> dict[str, int]:
    """How many of ``results`` each check refused or failed (health's summary)."""
    out: dict[str, int] = {}
    for r in results:
        key = str(r.get("check") or "other")
        out[key] = out.get(key, 0) + 1
    return out


# -- promotion: the owner's own step -------------------------------------------------------------------------------


@dataclass
class Promotion:
    exit: int
    lines: list[str]


CHECK_OWNER = "owner"
_STAGED_CONFIG = "[core]\n\trepositoryformatversion = 0\n\tbare = true\n"


def owner_probe(env: Mapping[str, str]) -> None:
    """Refuse unless this process can write the broker's folder: a scheduled run's write sandbox can't, whatever its
    environment says (review H1). The one check a run can't talk its way past; the callers also ask
    :func:`scout.sandbox.broker.scheduled_caller`."""
    base = push_dir(env)
    probe = base / f".owner-probe.{os.getpid()}"
    try:
        _private_dir(base)
        fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        os.unlink(probe)
    except (OSError, Refusal):
        raise Refusal(
            CHECK_OWNER,
            "this process can't write the run brokers' folder: only the owner's own session can",
            exit_code=EXIT_NOT_RUN,
        ) from None


def _review_path(env: Mapping[str, str], name: str) -> Path:
    return push_dir(env) / REVIEW_DIR / f"{name}.json"


_SAFE_LOG = (
    "-c", "log.showSignature=false", "log", "-p", "--no-color", "--no-ext-diff", "--no-textconv", "--no-show-signature",
    "--no-notes",
)  # fmt: skip


def safe_log_command(git_dir: Path | str, base: str, sha: str) -> str:
    """How the owner reads a staged branch's diff with nothing run: no pager, external diff, textconv, signature
    program, lazy fetch, hook, fsmonitor, or global or system config (review L3, B2). The staged repository's config
    is the broker's own (promote rewrites it)."""
    return (
        "GIT_NO_LAZY_FETCH=1 GIT_NO_REPLACE_OBJECTS=1 GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null git --no-pager "
        "-c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.pager=cat "
        f"--git-dir={git_dir} {' '.join(_SAFE_LOG)} {base}..{sha}"
    )


def printable(text: str) -> str:
    """``text`` with every control or invisible character but tab and LF shown escaped, so a run's text never
    reaches the owner's terminal as an escape sequence: a control as ``\\xNN``, a byte that isn't UTF-8 (a lone
    surrogate from surrogateescape) as ``\\xNN`` of that byte, any other as ``\\uNNNN`` or ``\\UNNNNNNNN``."""
    out: list[str] = []
    for c in text:
        n = ord(c)
        if c in "\t\n" or unicodedata.category(c) not in _HIDDEN_CATEGORIES:
            out.append(c)
        elif 0xDC80 <= n <= 0xDCFF:
            out.append(f"\\x{n - 0xDC00:02x}")
        elif n < 0x100:
            out.append(f"\\x{n:02x}")
        elif n <= 0xFFFF:
            out.append(f"\\u{n:04x}")
        else:
            out.append(f"\\U{n:08x}")
    return "".join(out)


def inspect(name: object, *, env: Mapping[str, str]) -> Promotion:
    """A run's clone's commits since its ``origin/main``, read from a copy the broker makes (its objects and refs,
    no config, hook or promisor of the run's), so nothing the run wrote runs as the owner (review B2). For a
    refused stage, whose clone is all there is."""
    if not _good_name(name):
        return Promotion(EXIT_REFUSED, ["engine inspect refused: not a branch name"])
    assert isinstance(name, str)
    git = Git(git_env(env))
    try:
        check_git_version(git)
        base = push_dir(env)
        _private_dir(base)
        work = Path(tempfile.mkdtemp(prefix="snap.", dir=base))
        try:
            dotgit, _ = clone_git_dir(env, name)  # never a symlinked clone or .git (review N5)
            copy = work / "copy.git"
            copy_git_dir(dotgit, copy, load_limits(env).max_copy_bytes)
            since, said = _inspect_base(git, env, name, copy)
            text = git.out(
                *_SAFE_LOG, f"{since}..{_BRANCH_REF.format(name=name)}", git_dir=copy, timeout=PUSH_TIMEOUT_S
            )
        finally:
            shutil.rmtree(work, ignore_errors=True)
    except Refusal as r:
        return Promotion(r.exit_code, [f"engine inspect refused [{r.check}]: {r.reason}"])
    except _GitFailed as e:
        return Promotion(EXIT_FAILED, [f"engine inspect failed: git couldn't read the branch (exit {e.code})"])
    return Promotion(0, [said, printable(text).rstrip("\n") or f"scout/{name} has no commits after that base"])


def _inspect_base(git: Git, env: Mapping[str, str], name: str, copy: Path) -> tuple[str, str]:
    """Where ``inspect`` starts, and a line saying so: Scout's main as the broker fetched it when it last checked
    this branch, if the clone has that commit; else the clone's own ``origin/main``, which the run can move (N4)."""
    rec = next((r for r in reviews(env) if r.get("name") == name), None)
    base = str(rec.get("base") or "") if rec else ""
    if re.fullmatch(r"[0-9a-f]{40}", base) and git.run("cat-file", "-e", f"{base}^{{commit}}", git_dir=copy,
                                                       check=False).returncode == 0:  # fmt: skip
        return base, f"base: Scout's main {base[:12]}, as the broker fetched it when it staged this branch"
    return (
        "refs/remotes/origin/main",
        "base: the clone's own origin/main, which the run could have moved; compare with Scout's main",
    )


def promote(name: object, *, env: Mapping[str, str], vault: Path, yes: bool) -> Promotion:
    """Push a staged branch's exact commit to Scout's repository after checking it again against the vault as it is
    now; the caller has checked it is the owner. The record is written first (status ``promoting``): a run's write
    sandbox can't, so a run never reaches the push."""
    if not _good_name(name):
        return Promotion(EXIT_REFUSED, ["engine promote refused: not a branch name"])
    assert isinstance(name, str)
    rec = next((r for r in reviews(env) if r["name"] == name), None)
    if rec is None or rec.get("status") != "pending":
        return Promotion(EXIT_REFUSED, [f"engine promote refused: scout/{name} isn't waiting for review"])
    limits = load_limits(env)
    staged = push_dir(env) / STAGED_DIR / f"{name}.git"
    git = Git(git_env(env))
    origin = str(rec.get("origin") or "")
    sha = str(rec.get("sha") or "")
    base = str(rec.get("base") or "")
    if (
        origin not in limits.remote_urls
        or not re.fullmatch(r"[0-9a-f]{40}", sha)
        or not re.fullmatch(r"[0-9a-f]{40}", base)
    ):
        return Promotion(EXIT_REFUSED, ["engine promote refused: the record's origin or commits aren't ones"])
    try:
        check_git_version(git)
        _write_text(staged / "config", _STAGED_CONFIG)  # the broker's own, whatever is there
        have = git.out("rev-parse", "--verify", "-q", f"{_BRANCH_STAGED}^{{commit}}", git_dir=staged).strip()
    except (Refusal, _GitFailed, OSError):
        return Promotion(EXIT_FAILED, ["engine promote failed: the staged copy can't be read"])
    if have != sha:
        return Promotion(EXIT_REFUSED, ["engine promote refused: the staged copy isn't the commit that was checked"])
    try:
        v = verify(git, Snapshot(staged, sha, base, base), vault, limits)
    except Refusal as r:
        return Promotion(EXIT_REFUSED, [f"engine promote refused [{r.check}]: checked again, {r.reason}"])
    except _GitFailed as e:
        return Promotion(EXIT_FAILED, [f"engine promote failed: a git check failed (exit {e.code})"])
    stat_ = rec.get("diffstat") or {}
    shown = [
        f"scout/{name} at {sha[:12]}: {_count(v.commits, 'commit')}, {stat_.get('files', 0)} files, "
        f"+{stat_.get('insertions', 0)} -{stat_.get('deletions', 0)}, to {origin}",
        f"{_count(v.suspicious, 'added line')} with an encoded-looking run of 32+ characters: read "
        f"{'them' if v.suspicious != 1 else 'it'} closely."
        if v.suspicious
        else "No added line has an encoded-looking run.",
        f"Read the whole diff first: {safe_log_command(staged, base, sha)}",
    ]
    if not yes:
        return Promotion(EXIT_ASK, [*shown, "Nothing pushed. Run again with --yes to push it."])
    path = _review_path(env, name)
    try:
        _write_json(path, {**rec, "status": "promoting"})
    except OSError:
        return Promotion(EXIT_NOT_RUN, ["engine promote not run: the review record can't be written (not the owner)"])
    try:
        _push_exact(git, staged, origin, sha, name, credential_args(env))
    except Refusal as r:
        _write_json(path, rec)
        return Promotion(r.exit_code, [*shown, f"engine promote failed: {r.reason}"])
    _write_json(
        path, {**rec, "status": "promoted", "promoted_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}
    )
    return Promotion(0, [*shown, f"engine promote: pushed scout/{name}; open the draft PR from it"])


def discard(name: object, *, env: Mapping[str, str]) -> Promotion:
    """Drop a staged branch, its record and its branch on the staging remote (the owner's own step). The record is
    written first (status ``discarding``): a run's write sandbox can't, so a run never removes anything."""
    if not _good_name(name):
        return Promotion(EXIT_REFUSED, ["engine discard refused: not a branch name"])
    assert isinstance(name, str)
    path = _review_path(env, name)
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = None
    if not isinstance(rec, dict):
        return Promotion(EXIT_REFUSED, [f"engine discard refused: nothing is staged as scout/{name}"])
    try:
        _write_json(path, {**rec, "status": "discarding"})
    except OSError:
        return Promotion(EXIT_NOT_RUN, ["engine discard not run: the review record can't be written (not the owner)"])
    staged = push_dir(env) / STAGED_DIR / f"{name}.git"
    line = f"engine discard: dropped scout/{name}"
    limits = load_limits(env)
    remote = limits.staging_remote
    if rec.get("where") == "staging" and not (remote and staged.is_dir()):
        line += (
            "; its branch on the staging remote wasn't deleted (no staged copy or no staging remote), "
            "so delete it there by hand"
        )
    elif rec.get("where") == "staging":
        git = Git(git_env(env), credential_args(env))
        ref = _BRANCH_REF.format(name=name)
        proc = git.run(
            "push", "--no-verify", "--porcelain", str(remote), f":{ref}",
            git_dir=staged, timeout=PUSH_TIMEOUT_S, check=False,
        )  # fmt: skip
        line += (
            " and its branch on the staging remote"
            if proc.returncode == 0
            else "; its branch on the staging remote couldn't be deleted, so delete it there by hand"
        )
    shutil.rmtree(staged, ignore_errors=True)
    path.unlink()
    return Promotion(0, [line])
