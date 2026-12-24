"""Sync a Scout vault with the person's Agnes Personal Knowledge Repository (R1).

Agnes spec: "Scout in Agnes" (2026-10-20), §3 storage, §4 sync, §5 lease,
§15 R1. Privacy
spec: ``docs/superpowers/specs/2026-10-20-per-note-privacy-design.md`` (§4.3,
§5.1, §5.4, §10 P5/P7).

The hosted repository is a **filtered mirror** of the vault: the same files
minus Local-Only Paths, as its own linear history that starts at link time.

- ``link`` checks the gates, creates the repository on Agnes if needed, adds
  the vault's plain local-only paths to the host's list, turns OTLP content
  export off for the vault, and pushes one snapshot commit of the filtered HEAD.
- ``sync`` first replays every commit made on the mirror (in Agnes) onto the
  vault, one vault commit per mirror commit, then pushes one mirror commit per
  new vault commit: the vault commit's tree minus Local-Only Paths, plus a
  generated ``.scout-state/privacy-policy.json`` that holds the commit's
  effective policy (``scoutctl kb policy --json``) and the label of every file
  in the mirror commit (``scoutctl kb classify --json``).
- ``unlink`` forgets the link on this computer.

The Local-Only set is the **union** of the vault's effective policy (engine
default + ``privacy.local_only_add``, including what ``bootstrap
privacy-migrate`` wrote), the policy recorded in each commit being mirrored,
the host's per-person list, the host's built-in plumbing list, and the host's
secret-carrier rule. Matching is case- and Unicode-folded like the host's, so
a spelling the vault treats as different can't slip past either side. Every
mirror commit is checked again against that set before anything is pushed.

``privacy.sync_only`` turns this round for a vault that wants only named folders
on the server: anything outside the list is Local-Only too, except the policy
file, and the mirror names nothing outside it (the host's list, the policy file's
entries, commit messages). The list is pinned in the link state, so editing
``scout-config.yaml`` or mirroring an older commit without the key can only narrow
it; widening or lifting takes the owner's :func:`accept_sync_only`. This is enforced
on the laptop alone: the host has no matching check.

A vault can link to a plain git remote instead (:mod:`scout.git_host`). Where this says Agnes, that remote does the
same, less what only a server can do: see :class:`HostKind`, :func:`leaves` and that module.

Mirror objects live in the vault's own object store under ``refs/scout-mirror/``.
A push sends only what a mirror commit reaches, so a Local-Only blob is never
packed. The commit map is ``.scout-state/repo-sync.json`` (gitignored); the
Agnes token is kept outside the vault, in ``~/.scout-secrets/``. Each link, sync
and scheduled run's lease also writes the host's Local-Only list, with when it
was read and from which Agnes, to ``.scout-state/repo-sync-host.json``
(gitignored), so the commit hook can block a scheduled run's move out of a path
only Agnes keeps home without asking Agnes. Sync itself refuses to push such a
move, judged against the list it has just fetched, unless the owner confirms it.

Every push goes up under the Repository Writer Lease (R2, ``scout.repo_lease``):
a sync during a scheduled run reuses the run's lease, read from this computer's
lease file, and any other sync or link takes the lease for itself and gives it
back when it is done.

A sync can stop anywhere between a replay and its push (a refused push, a
SIGKILL). The state is saved after each replay, so ``last_mirror`` and ``pairs``
say what has already come home and it is never replayed again; ``last_laptop``
moves only when the sync finishes. The next sync reads that span from the state,
not from what it replayed itself, so the laptop's commits still go up as one on
top of Agnes's changes. A sync can also stop after its push landed, so it first
writes what it is about to push to ``.scout-state/repo-sync-pending.json``
(gitignored). The next sync finds those mirror commits on Agnes and doesn't
replay them: they are the laptop's own work, and anything done here since would
be undone. The note is only a claim, tested like a replay's trailer.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import json
import os
import posixpath
import re
import shlex
import subprocess
import tempfile
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

import yaml

import scout
from scout import paths, safe_write
from scout.kb import agent_git
from scout.kb.lint_config import covers, glob_match
from scout.kb.privacy import (
    CEILING_LEVELS,
    HEAD_BYTES,
    Label,
    Policy,
    classify,
    decode_head,
    label_file,
    load_config_yaml,
    load_policy,
    policy_from_overlay,
    privacy_config_problem,
    under_from_agents,
    visible_to,
)
from scout.kb.reader import ELSEWHERE_READER
from scout.kb.unaccepted import unaccepted_paths
from scout.plural import agree, are, count

SCHEMA_VERSION = 1
STATE_FILE = "repo-sync.json"
POLICY_PATH = ".scout-state/privacy-policy.json"
STATE_REL = f".scout-state/{STATE_FILE}"
# The host's Local-Only list as the last link, sync or run lease read it, for the
# commit hook, which runs offline (#596). Its own file: an older engine refuses a
# link state with a key it doesn't know, and this one must not stop it.
HOST_CACHE_FILE = "repo-sync-host.json"
HOST_CACHE_REL = f".scout-state/{HOST_CACHE_FILE}"
# The mirror commits a sync is about to push, for the sync after one that stopped before it
# could record them. Its own file for the same reason as the host cache.
PENDING_FILE = "repo-sync-pending.json"
PENDING_REL = f".scout-state/{PENDING_FILE}"
# Every scheduled run on a linked vault takes the Repository Writer Lease first,
# and taking it refreshes the cache (scout.repo_lease.acquire_for_run), so a
# cache a week old means no run has reached Agnes in a week (an expired token,
# Agnes unreachable), not a long weekend with the laptop shut. Only the owner
# edits the host list, in Agnes, and rarely.
HOST_CACHE_MAX_AGE = timedelta(days=7)
# A fetch time this far ahead of the clock is skew or a hand edit, and counts as stale.
HOST_CACHE_MAX_SKEW = timedelta(minutes=5)
MIRROR_REF = "refs/scout-mirror/main"
REMOTE_REF = "refs/scout-mirror/remote"
REMOTE_BRANCH = "refs/heads/main"
REPLAY_TRAILER = "Scout-Mirror-Commit"
# A pair's kind for a replay read back from its commit's trailer, which anyone can write. It counts as a
# replay when commits are squashed, and as a laptop commit for host_moves_gate. Older engines read it that way too.
RECOVERED_KIND = "recovered"
REPLAY_KINDS = frozenset({"replay", RECOVERED_KIND})
# A pair's kind for a push read back from the pending note, which anyone can write too. The mirror already has
# the commits up to it, and it's a laptop commit for host_moves_gate. Older engines read it as a laptop commit.
RECOVERED_PUSH_KIND = "recovered-push"
RECOVERED_KINDS = frozenset({RECOVERED_KIND, RECOVERED_PUSH_KIND})
LEASE_TOKEN_HEADER = "X-Agnes-Lease-Token"
LEASE_GENERATION_HEADER = "X-Agnes-Lease-Generation"

# git sends a pack over its http.postBuffer (1 MiB by default) chunked, after a
# bare ``0000`` probe POST that Agnes refuses as malformed (HTTP 400). Agnes caps
# a repository at max_repository_mb (500 by default), so a buffer of that plus
# slack sends every pack it would accept in one request.
GIT_DEFAULT_POST_BUFFER = 1024 * 1024
POST_BUFFER_BYTES = (500 + 100) * 1024 * 1024

# A real vault syncs only once the engine has the per-note privacy guard that
# stops a scheduled run from un-privating a note right before it syncs (#504:
# ``scout.kb.lint_privacy``, run by the vault's pre-commit hook). A vault the
# test fixtures name in this variable (its resolved path) skips that one check,
# so R1 can be exercised before #504 ships; ``~/Scout`` never does.
TEST_VAULT_ENV = "SCOUT_REPO_SYNC_TEST_VAULT"
WIDENING_GUARD = ("scout.kb.lint_privacy", "privacy_staged")
HOOK_FAILS_CLOSED = "privacy check could not run"

# The host's built-in lists (Agnes ``src/knowledge_repository/paths.py``),
# applied here too so the vault never offers what Agnes would refuse.
HOST_ALWAYS_LOCAL = (
    ".scout-logs/",
    ".scout-cache/",
    ".claude/",
    ".venv/",
    ".obsidian/",
    ".pytest_cache/",
    ".mcp.json",
    ".env*",
    ".scout-state/",
)
HOST_SYNCED_STATE = frozenset(
    {".scout-state/schedule.yaml", ".scout-state/id-map.json", ".scout-state/privacy-policy.json"}
)

# Claude Code reads these from the vault's .claude/settings.json; "0" keeps
# prompts, responses and tool content out of any OTLP export for sessions run
# in the vault, whatever the user-level telemetry settings say (Agnes §6).
OTLP_CONTENT_OFF = {
    "OTEL_LOG_USER_PROMPTS": "0",
    "OTEL_LOG_ASSISTANT_RESPONSES": "0",
    "OTEL_LOG_TOOL_DETAILS": "0",
    "OTEL_LOG_TOOL_CONTENT": "0",
}

# Root-level file names that look like trading or brokerage data. privacy-migrate
# proposes the plainest ones (TRADING.md); link and sync check all of these,
# whatever the owner declined there. A substring of the case-folded name matches,
# which over-matches on purpose (fail closed): the owner keeps a false positive
# by confirming it once.
TRADING_NAME_PARTS = (
    "trading",
    "brokerage",
    "broker",
    "positions",
    "portfolio",
    "investment",
    "investing",
    "holdings",
)

SYNC_ONLY_INVALID = "privacy-sync-only-invalid"
# Under an allowlist every mirror commit has this message: a laptop subject, or a
# squash's list of them, can name what the allowlist keeps home.
SYNC_MESSAGE_PREFIX = "Scout sync: "
GENERIC_MESSAGE = f"{SYNC_MESSAGE_PREFIX}mirror update\n"
UNCOMMITTED_PRIVACY_NOTE = (  # {host}: HostKind.name
    "scout-config.yaml's privacy settings have uncommitted changes, so the stricter of those and HEAD's applies: what "
    "either keeps home stays home, and what either marks private is private. A file only the uncommitted settings "
    "would upload stays home, and comes off {host}'s current files if an earlier sync uploaded it. Commit the file to "
    "use its settings alone"
)
# What a repository keeps can't be taken back from here, on a host that guards no labels least of all.
UNGUARDED_HISTORY_NOTE = (
    "{files} on the git remote now stay{s} on this computer (private, local-only or gone from disk), so this sync "
    "takes {them} off its current files. Its history still has {them}, and whoever can fetch it can read that. To "
    "remove it for good, make a new empty repository, run scoutctl repo unlink, link the new one, and delete the old"
)
SYNC_ONLY_HISTORY_NOTE = (
    "What is already on Agnes stays there: earlier commits and its Local-Only list keep their names. For a clean "
    "start, run scoutctl repo unlink --delete-remote, then link again"
)
# The policy file's place on a host that guards no labels. No engine version: an update alone isn't worth a commit.
UNGUARDED_DOCUMENT = {
    "schema_version": SCHEMA_VERSION,
    "generator": "scoutctl repo sync",
    "note": "A filtered copy of a Scout vault. Local-only and private notes, and scout-config.yaml, are not in it.",
}
REPLAY_SKIPPED_SHOWN = 20
# How many mirror commits one sync reads back for the warning about files outside the allowlist.
SKIP_WALK_LIMIT = 500
SYMLINK_MODE = "120000"
FILE_MODES = frozenset({"100644", "100755"})
# A copy of a note under another ending (x.md.bak, x.md~, a conflict's x.md.proposed-merge): no note of its own, so
# there is no header to go by.
_NOTE_COPY = re.compile(r"\.md[.~]")


@dataclass(frozen=True)
class HostKind:
    """What a sync has to know about where a vault goes.

    ``name`` is how messages call it. ``guards_labels``: something there keeps a private note from other readers,
    so one may upload with its label. ``grants_lease``: it lets one place write at a time.
    """

    name: str
    guards_labels: bool
    grants_lease: bool


AGNES = HostKind("Agnes", guards_labels=True, grants_lease=True)
# A git repository the owner has (scout.git_host). Nothing there reads a label: whoever can fetch it reads all of it.
PLAIN_GIT = HostKind("the git remote", guards_labels=False, grants_lease=False)


class RepoSyncError(Exception):
    """A refusal or failure, with a stable code for ``--json`` callers."""

    def __init__(self, code: str, message: str, detail: Mapping[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = dict(detail or {})


# ----- path rules ---------------------------------------------------------------------

_IGNORABLE = dict.fromkeys(
    [0x00AD, 0x034F, 0x180E, 0xFEFF, *range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2060, 0x2070)]
)


def fold(path: str) -> str:
    """The host's comparison form of a path (NFKC, invisible marks dropped, case-folded, no trailing dots)."""
    cleaned = unicodedata.normalize("NFKC", path).translate(_IGNORABLE).casefold()
    return "/".join(segment.rstrip(". ") or segment for segment in cleaned.split("/"))


_folded = lru_cache(maxsize=4096)(fold)


@lru_cache(maxsize=1 << 16)
def _named(globs: tuple[str, ...], rel: str) -> bool:
    """Whether a Local-Only glob takes in ``rel``: as the label reads it (:func:`covers`), or in the host's form.

    Cached: a sync asks twice about every file of every mirror commit it builds."""
    folded_path = _folded(rel)
    return any(covers(g, rel) or glob_match(_folded(g), folded_path) for g in globs)


def _host_matches(folded_path: str, entry: str) -> bool:
    entry = _folded(entry)
    if entry.endswith("*"):
        return folded_path.startswith(entry[:-1])
    if entry.endswith("/"):
        return folded_path == entry[:-1] or folded_path.startswith(entry)
    return folded_path == entry or folded_path.startswith(entry + "/")


def is_secret_file(path: str) -> bool:
    """The host's secret-carrier rule: ``.mcp.json``, ``.env*``, ``*.pem``, ``id_rsa*``, ``.scout-secrets/``."""
    segments = fold(path).split("/")
    name = segments[-1]
    return (
        ".scout-secrets" in segments[:-1]
        or name == ".mcp.json"
        or name.startswith(".env")
        or name.endswith(".pem")
        or name.startswith("id_rsa")
    )


_PLAIN_ENTRY = re.compile(r"^[^*?\[\]{}!]+(/\*\*)?$")


def host_entry(glob: str) -> str | None:
    """A policy glob in the host's Local-Only Path form, or None when it isn't a plain path.

    ``trading/**`` → ``trading/``; ``notes/x.md`` → ``notes/x.md``. A glob with
    wildcards elsewhere stays a vault-side rule only (Agnes stores paths, not
    globs); the vault still strips it.
    """
    g = glob.strip().replace("\\", "/")
    while g.startswith("./"):
        g = g[2:]
    if not g or g.startswith("/") or not _PLAIN_ENTRY.match(g):
        return None
    if g.endswith("/**"):
        g = g[:-2]
    parts = g.rstrip("/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        return None
    return "/".join(parts) + ("/" if g.endswith("/") else "")


_WILDCARD = re.compile(r"[*?\[]")


def _sync_entry_allows(entry: str, path: str) -> bool:
    """Whether a ``sync_only`` entry takes in a path (both :func:`as_written`): a glob, or a plain path and below."""
    if glob_match(entry, path):
        return True
    return not _WILDCARD.search(entry) and path.startswith(entry.rstrip("/") + "/")


def as_written(path: str) -> str:
    """A path as an allowlist compares it: NFC only, so case, invisible marks and trailing dots still count.

    Folding (:func:`fold`) makes a denylist over-match, which fails closed. An
    allowlist compared that way would let in ``projects./`` or a fullwidth
    ``ｐrojects/`` for ``projects/``, so it matches the spelling it names and
    nothing else: a spelling it doesn't name stays home.
    """
    return unicodedata.normalize("NFC", path)


def _literal_root(entry: str) -> str:
    """The folders an entry names outright, up to its first wildcard: ``a/b/*/c`` → ``a/b``."""
    root: list[str] = []
    for segment in entry.split("/"):
        if not segment:
            continue
        if _WILDCARD.search(segment):
            break
        root.append(segment)
    return "/".join(root)


def _sync_lists(lists: Iterable[Sequence[str] | None]) -> tuple[tuple[str, ...], ...]:
    out: dict[tuple[str, ...], None] = {}
    for entries in lists:
        if entries is not None:
            out[tuple(as_written(e) for e in entries)] = None
    return tuple(out)


@dataclass(frozen=True)
class LocalOnlyRules:
    """The union Local-Only set for one sync (see the module docstring).

    ``sync_only`` holds one tuple per allowlist in force: the owner's pinned list,
    the live config's and a mirrored commit's own. A path must be on all of them.
    Empty means no allowlist; a list inside it that is empty allows nothing.

    ``kind`` is where the files go. For one that guards no labels, ``judge`` is the policy each file is
    labelled under (None: nothing may go) and ``held`` the files kept home for what they are on disk now
    (:func:`_held_on_disk`); :func:`leaves` reads all three.
    """

    globs: tuple[str, ...]
    always: tuple[str, ...]
    sync_allow: tuple[str, ...]
    host_entries: tuple[str, ...]
    sync_only: tuple[tuple[str, ...], ...] = ()
    kind: HostKind = AGNES
    judge: Policy | None = None
    held: frozenset[str] = frozenset()

    @classmethod
    def build(
        cls,
        policies: Iterable[Policy],
        host_entries: Iterable[str],
        *,
        pinned: Sequence[str] | None = None,
        kind: HostKind = AGNES,
        judge: Policy | None = None,
        held: frozenset[str] = frozenset(),
    ) -> LocalOnlyRules:
        policies = list(policies)
        globs: list[str] = []
        always: list[str] = []
        sync_allow: list[str] = []
        for p in policies:
            globs += p.local_only
            always += p.local_only_always
            sync_allow += p.sync_allow
        return cls(
            globs=tuple(dict.fromkeys(globs)),
            always=tuple(dict.fromkeys(always)),
            sync_allow=tuple(dict.fromkeys(sync_allow)),
            host_entries=tuple(dict.fromkeys(host_entries)),
            sync_only=_sync_lists([pinned, *(p.sync_only for p in policies)]),
            kind=kind,
            judge=judge,
            held=held,
        )

    def with_policy(self, policy: Policy) -> LocalOnlyRules:
        """These rules for one commit: its Local-Only paths are added, and its allowlist can only narrow."""
        return dataclasses.replace(
            self,
            globs=tuple(dict.fromkeys((*self.globs, *policy.local_only))),
            always=tuple(dict.fromkeys((*self.always, *policy.local_only_always))),
            sync_only=_sync_lists([*self.sync_only, policy.sync_only]),
            judge=None if self.judge is None else _stricter_policy(self.judge, policy),
        )

    def outside_sync_only(self, rel: str) -> bool:
        """True when an allowlist keeps ``rel`` home. The policy document, by its exact name, is the one exception."""
        if rel == POLICY_PATH:
            return False
        path = as_written(rel)
        return any(not any(_sync_entry_allows(e, path) for e in entries) for entries in self.sync_only)

    def entry_in_scope(self, entry: str) -> bool:
        """Whether a path entry may be named on the server: it only names folders the allowlist reaches.

        True when, for every allowlist, the entry is on it, or the folder it names
        outright is allowed, or the folder an allowlist entry names outright falls
        under it. So ``**/name/**`` or ``other/*`` beside ``notes/**`` is False:
        dropping an entry here can't send more, because the laptop still enforces
        all of them, and it is the only way to be sure the name stays home.
        """
        e = as_written(entry)
        root = _literal_root(e)

        def reaches(allowed: str) -> bool:
            if e == allowed:
                return True
            if root and (_sync_entry_allows(allowed, root) or _sync_entry_allows(allowed, f"{root}/x")):
                return True
            allowed_root = _literal_root(allowed)
            return bool(allowed_root) and (
                _sync_entry_allows(e, allowed_root) or _sync_entry_allows(e, f"{allowed_root}/x")
            )

        return all(any(reaches(a) for a in entries) for entries in self.sync_only)

    def in_scope_entries(self, entries: Iterable[str]) -> list[str]:
        """``entries`` the server may be told about: all of them unless an allowlist is on."""
        return [e for e in entries if not self.sync_only or self.entry_in_scope(e)]

    def local_only(self, rel: str) -> bool:
        """True when ``rel`` must never leave the laptop."""
        f = fold(rel)
        if rel != POLICY_PATH and f == POLICY_PATH:
            return True  # only the generated file may carry that name; a lookalike would carry laptop content
        if self.outside_sync_only(rel):
            return True
        if _named(self.globs, rel):
            return True
        if any(_host_matches(f, e) for e in self.host_entries):
            return True
        if rel in HOST_SYNCED_STATE or any(glob_match(g, rel) for g in self.sync_allow):  # only as spelled
            return False
        if _named(self.always, rel):
            return True
        return any(_host_matches(f, e) for e in HOST_ALWAYS_LOCAL)

    def refused(self, rel: str) -> bool:
        """True when a mirror commit must not contain ``rel``."""
        return self.local_only(rel) or is_secret_file(rel) or (not self.kind.guards_labels and _unguarded_refused(rel))

    def turned_away(self, rel: str) -> bool:
        """Whether a file written at ``rel`` on the host is reported when it can't come home.

        Agnes refuses a write to a Local-Only path itself, so only an allowlist's are news. A plain git remote
        takes any write.
        """
        return self.outside_sync_only(rel) or (not self.kind.guards_labels and self.refused(rel))

    def link_leaves(self, rel: str, target: bytes) -> bool:
        """Whether a symlink at ``rel`` points outside what may upload. Its blob is the target path, a name.

        A target outside the vault, or one that neither syncs itself nor holds a
        file that does (a folder link), stays home with the link.
        """
        name = target.decode("utf-8", errors="replace")
        if name.startswith("/"):
            return True
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(rel), name))
        if resolved in (".", "..") or resolved.startswith("../"):
            return True
        return self.refused(resolved) and self.refused(f"{resolved}/x")


def _unguarded_refused(rel: str) -> bool:
    """What a host that guards no labels is never sent, whatever its label, and never sends home.

    ``scout-config.yaml`` names the folders that stay home, and one written on the host could open them.
    Scout's state files name notes by id. A copy of a note under another ending (:data:`_NOTE_COPY`) isn't a note.
    """
    f = _folded(rel)
    return (
        f.startswith(paths.VAULT_MARKER)
        or (f.startswith(".scout-state/") and rel != POLICY_PATH)
        or _NOTE_COPY.search(posixpath.basename(f)) is not None
        or (f.endswith(".md") and not rel.lower().endswith(".md"))  # `x.md `, say
    )


# ----- git -------------------------------------------------------------------------------


def _git_env(extra: Mapping[str, str | None] | None = None) -> dict[str, str]:
    """The environment for git: this process's, with ``extra`` on top (None takes a variable out)."""
    env: dict[str, str | None] = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_INDEX_FILE": None, **(extra or {})}
    return {key: value for key, value in env.items() if value is not None}


def git(
    vault: Path,
    *args: str,
    env: Mapping[str, str | None] | None = None,
    input: str | bytes | None = None,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", *args],
        cwd=vault,
        env=_git_env(env),
        input=input.encode("utf-8") if isinstance(input, str) else input,
        capture_output=True,
        check=False,
    )
    out = subprocess.CompletedProcess(
        proc.args,
        proc.returncode,
        proc.stdout.decode("utf-8", errors="replace"),
        proc.stderr.decode("utf-8", errors="replace"),
    )
    if check and proc.returncode != 0:
        raise RepoSyncError("git_failed", f"git {args[0]} failed: {out.stderr.strip() or out.stdout.strip()}")
    return out


def _rev(vault: Path, ref: str) -> str | None:
    proc = git(vault, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False)
    return proc.stdout.strip() if proc.returncode == 0 else None


def _is_ancestor(vault: Path, old: str, new: str) -> bool:
    return git(vault, "merge-base", "--is-ancestor", old, new, check=False).returncode == 0


@dataclass(frozen=True)
class TreeEntry:
    mode: str
    kind: str
    sha: str
    path: str


def ls_tree(vault: Path, rev: str) -> list[TreeEntry]:
    out = git(vault, "ls-tree", "-r", "-z", "--full-tree", rev).stdout
    entries: list[TreeEntry] = []
    for rec in out.split("\0"):
        if not rec:
            continue
        meta, _, path = rec.partition("\t")
        mode, kind, sha = meta.split()
        entries.append(TreeEntry(mode, kind, sha, path))
    return entries


class BlobReader:
    """``git cat-file --batch`` over one process, for the classifier's head reads."""

    def __init__(self, vault: Path) -> None:
        self._proc = subprocess.Popen(
            ["git", "cat-file", "--batch"],
            cwd=vault,
            env=_git_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def read(self, sha: str) -> bytes:
        assert self._proc.stdin is not None and self._proc.stdout is not None
        self._proc.stdin.write(f"{sha}\n".encode())
        self._proc.stdin.flush()
        header = self._proc.stdout.readline().decode().split()
        if len(header) < 3 or header[1] == "missing":  # pragma: no cover - only shas from ls-tree are read
            raise RepoSyncError("git_failed", f"object {sha} is missing")
        size = int(header[2])
        data = self._proc.stdout.read(size)
        self._proc.stdout.read(1)
        return data

    def close(self) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.close()
        self._proc.wait()


def cat_blob(vault: Path, sha: str) -> bytes:
    proc = subprocess.run(["git", "cat-file", "blob", sha], cwd=vault, env=_git_env(), capture_output=True, check=False)
    if proc.returncode != 0:
        raise RepoSyncError("git_failed", f"object {sha} is missing")
    return proc.stdout


def _blob_at(vault: Path, rev: str, rel: str) -> TreeEntry | None:
    out = git(vault, "ls-tree", "-z", "--full-tree", rev, "--", rel, check=False).stdout
    for rec in out.split("\0"):
        if rec:
            meta, _, path = rec.partition("\t")
            mode, kind, sha = meta.split()
            if path == rel and kind == "blob":
                return TreeEntry(mode, kind, sha, path)
    return None


@dataclass(frozen=True)
class CommitMeta:
    sha: str
    tree: str
    author_name: str
    author_email: str
    author_date: str
    committer_name: str
    committer_email: str
    committer_date: str
    message: str

    def env(self) -> dict[str, str]:
        return {
            "GIT_AUTHOR_NAME": self.author_name,
            "GIT_AUTHOR_EMAIL": self.author_email,
            "GIT_AUTHOR_DATE": self.author_date,
            "GIT_COMMITTER_NAME": self.committer_name,
            "GIT_COMMITTER_EMAIL": self.committer_email,
            "GIT_COMMITTER_DATE": self.committer_date,
        }


def commit_meta(vault: Path, rev: str) -> CommitMeta:
    fmt = "%H%x00%T%x00%an%x00%ae%x00%ad%x00%cn%x00%ce%x00%cd%x00%B"
    out = git(vault, "show", "-s", "--date=raw", f"--format={fmt}", rev).stdout
    sha, tree, an, ae, ad, cn, ce, cd, body = out.split("\0", 8)
    return CommitMeta(sha, tree, an, ae, ad, cn, ce, cd, message=body.rstrip("\n") + "\n")


def _commit_tree(vault: Path, tree: str, parents: Sequence[str], message: str, ident: Mapping[str, str]) -> str:
    args = ["commit-tree", "--no-gpg-sign", tree]
    for p in parents:
        args += ["-p", p]
    return git(vault, *args, env=ident, input=message).stdout.strip()


# ----- policy and labels from a commit -------------------------------------------------


def policy_at(vault: Path, rev: str, blobs: BlobReader) -> Policy:
    """``load_policy`` for the vault as it was at ``rev`` (its committed ``scout-config.yaml``)."""
    base = load_policy(None)
    entry = _blob_at(vault, rev, paths.VAULT_MARKER)
    if entry is None:
        return base
    try:
        data = load_config_yaml(blobs.read(entry.sha).decode("utf-8"))
    except (UnicodeDecodeError, yaml.YAMLError):
        return dataclasses.replace(base, warnings=("privacy-overlay-unreadable",))
    if data is None:
        return base
    if not isinstance(data, dict):
        return dataclasses.replace(base, warnings=("privacy-overlay-unreadable",))
    return policy_from_overlay(data.get("privacy"))


def _committed_policy(vault: Path, rev: str, blobs: BlobReader) -> Policy | None:
    """``rev``'s own policy, or None when it has no config, or one that can't be trusted."""
    policy = policy_at(vault, rev, blobs)
    return None if _blob_at(vault, rev, paths.VAULT_MARKER) is None or _broken(policy) else policy


def _stricter_policy(live: Policy, committed: Policy) -> Policy:
    """A policy no more open than ``live`` or ``committed``, for a mirror commit when the two differ.

    The Agnes indexer classifies from one policy document, so this has to be one
    policy. Where the first match decides, the strictest entries of both go first,
    which can make a file stricter than either says: an entry that opens up part of
    a private folder loses to that folder until the two agree again. It fails
    closed, and only while they differ. ``sync_only`` is ``committed``'s because
    the rules already enforce the live list and a path must be on every list.

    Scope defaults can't be combined that way, since dropping an entry can open what
    it carved out, so none apply. That withdraws every folder share, so
    :func:`sharing_gate` refuses it at HEAD. It reaches only an older commit in a
    span, whose mirror commit goes up in one push under a tip that states them all.
    ``local_only`` keeps ``committed``'s order, so a reorder leaves the document as it was.
    """
    if live == committed:
        return live
    same_visibility = live.visibility_defaults == committed.visibility_defaults
    same_defaults = live.federation_defaults == committed.federation_defaults
    shared_surfaces = live.shared_surfaces | committed.shared_surfaces
    return dataclasses.replace(
        live,
        local_only=tuple(dict.fromkeys((*committed.local_only, *live.local_only))),
        visibility_defaults=(
            live.visibility_defaults
            if same_visibility
            else tuple(
                sorted(
                    dict.fromkeys((*live.visibility_defaults, *committed.visibility_defaults)),
                    key=lambda entry: entry[1] == "normal",
                )
            )
        ),
        owner_only_surfaces=(live.owner_only_surfaces | committed.owner_only_surfaces) - shared_surfaces,
        shared_surfaces=shared_surfaces,
        shared_files=tuple(g for g in live.shared_files if g in committed.shared_files),
        federation_enabled=live.federation_enabled and committed.federation_enabled,
        federation_ceilings_overlay=tuple(
            sorted(
                dict.fromkeys((*live.federation_ceilings_overlay, *committed.federation_ceilings_overlay)),
                key=lambda rule: CEILING_LEVELS.index(rule.ceiling),
            )
        ),
        federation_defaults=live.federation_defaults if same_defaults else (),
        warnings=tuple(dict.fromkeys((*live.warnings, *committed.warnings))),
        sync_only=live.sync_only if committed.sync_only is None else committed.sync_only,
    )


def label_blob(rel: str, entry: TreeEntry, policy: Policy, blobs: BlobReader) -> Label:
    """The label ``scoutctl kb classify`` gives ``rel`` when its content is the blob ``entry``."""
    if not rel.lower().endswith(".md") or entry.mode == "120000":
        return classify(rel, None, policy)
    return classify(rel, decode_head(blobs.read(entry.sha)[:HEAD_BYTES]), policy)


def leaves(rules: LocalOnlyRules, entry: TreeEntry, blobs: BlobReader) -> bool:
    """Whether a file no path rule keeps home may go to ``rules.kind``, or is on it already under these rules.

    Always, for a host that guards labels. Any other gets plain files alone, and only those the owner would be
    shown away from the vault (:func:`visible_to`): never a private note, one whose header can't be read, one that
    may hold someone else's shared text, an agent's unpromoted text or the phone inbox.
    """
    if rules.kind.guards_labels:
        return True
    if entry.mode not in FILE_MODES or rules.judge is None or entry.path in rules.held:
        return False
    return visible_to(label_blob(entry.path, entry, rules.judge, blobs), ELSEWHERE_READER)


def _held_on_disk(vault: Path, judge: Policy) -> frozenset[str]:
    """Files whose uncommitted version is one that may not leave, or that are gone from disk.

    The mirror is built from HEAD, so a note just marked private, or just moved into a private folder, would
    otherwise go up as it was.
    """
    changed = [rel for rel in git(vault, "diff", "--name-only", "--no-renames", "-z", "HEAD").stdout.split("\0") if rel]
    return frozenset(
        rel
        for rel in changed
        if not (vault / rel).is_file() or not visible_to(label_file(vault, rel, judge), ELSEWHERE_READER)
    )


def rules_for(
    vault: Path,
    policy: Policy,
    host_entries: Iterable[str],
    *,
    pinned: Sequence[str] | None,
    kind: HostKind,
) -> LocalOnlyRules:
    """The rules a link, sync or preview to ``kind`` goes by, with ``policy`` the vault's live one."""
    if kind.guards_labels:
        return LocalOnlyRules.build([policy], host_entries, pinned=pinned, kind=kind)
    blobs = BlobReader(vault)
    try:
        committed = _committed_policy(vault, _head(vault), blobs)
    finally:
        blobs.close()
    judge = policy if committed is None else _stricter_policy(policy, committed)
    held = _held_on_disk(vault, judge)
    return LocalOnlyRules.build([policy], host_entries, pinned=pinned, kind=kind, judge=judge, held=held)


def scoped_policy_json(policy: Policy, rules: LocalOnlyRules, mirrored: Sequence[str]) -> dict[str, Any]:
    """``policy.to_json()`` holding no name outside the allowlist, with every mirrored file's label unchanged.

    The Agnes indexer classifies each file again from this document, so an entry
    that decides a label is kept whenever it matches a file in this commit, however
    its glob is written. One that matches none can't change any label here, so it
    goes unless the engine ships it (those are public). ``local_only.default``
    decides no mirrored file's label, since a mirrored file is never local-only, so
    it keeps what :meth:`LocalOnlyRules.entry_in_scope` allows, for the host's check.
    """
    base = load_policy(None)

    def hit(glob: str) -> bool:
        return any(covers(glob, rel) for rel in mirrored)

    doc = policy.outbound_json()
    doc["local_only"]["default"] = rules.in_scope_entries(policy.local_only)
    doc["visibility_defaults"] = [
        {"glob": g, "visibility": v}
        for g, v in policy.visibility_defaults
        if (g, v) in base.visibility_defaults or hit(g)
    ]
    doc["shared_files"] = [g for g in policy.shared_files if g in base.shared_files or hit(g)]
    doc["surfaces"] = {
        "owner_only": sorted(policy.owner_only_surfaces & (base.owner_only_surfaces | base.shared_surfaces)),
        "shared": sorted(policy.shared_surfaces & (base.owner_only_surfaces | base.shared_surfaces)),
    }
    doc["federation_ceilings_overlay"] = [r.to_json() for r in policy.federation_ceilings_overlay if hit(r.glob)]
    doc["federation_defaults"] = [
        d.to_json() for d in policy.federation_defaults if d in base.federation_defaults or hit(d.glob)
    ]
    doc["sync_only"] = rules.in_scope_entries(dict.fromkeys(e for entries in rules.sync_only for e in entries))
    return doc


def policy_document(
    policy: Policy, labels: Sequence[Label], *, host_entries: Sequence[str], rules: LocalOnlyRules | None = None
) -> bytes:
    """``.scout-state/privacy-policy.json``: the effective policy plus every mirrored file's label.

    The Agnes indexer reads ``policy`` (it accepts the document or its
    ``policy`` key) and the ``labels`` manifest. Under an allowlist (``rules``)
    the policy and the host list are cut down so they name nothing it keeps home.
    A host that guards no labels reads none of it, so its file only says what the
    copy is: a policy names folders that stay home.
    """
    if rules is not None and not rules.kind.guards_labels:
        return (json.dumps(UNGUARDED_DOCUMENT, indent=2, sort_keys=True) + "\n").encode("utf-8")
    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "generator": "scoutctl repo sync",
        "engine_version": scout.__version__,
        "policy": policy.outbound_json(),  # no delegates: never globs and profiles stay home
        "host_local_only_paths": list(host_entries),
        "labels": [label.to_json() for label in sorted(labels, key=lambda lb: lb.path)],
    }
    if rules is not None and rules.sync_only:
        doc["policy"] = scoped_policy_json(policy, rules, [lb.path for lb in labels])
        doc["host_local_only_paths"] = rules.in_scope_entries(host_entries)
    return (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")


@dataclass(frozen=True)
class MirrorPlan:
    """What one vault commit's mirror holds, before anything is written to the object store."""

    kept: tuple[TreeEntry, ...]
    stripped: int
    labels: tuple[Label, ...]
    document: bytes
    withheld: int = 0  # of `stripped`, those no path rule keeps home: private notes, mostly (see `leaves`)


class MirrorBuilder:
    """Builds filtered mirror trees from vault commits, caching labels per (path, blob)."""

    def __init__(self, vault: Path, rules: LocalOnlyRules, host_entries: Sequence[str]) -> None:
        self.vault = vault
        self.rules = rules
        self.host_entries = list(host_entries)
        self.blobs = BlobReader(vault)
        self._labels: dict[tuple[str, str, str], Label] = {}

    def close(self) -> None:
        self.blobs.close()

    def policy(self, rev: str) -> Policy:
        return policy_at(self.vault, rev, self.blobs)

    def committed_policy(self, rev: str) -> Policy | None:
        return _committed_policy(self.vault, rev, self.blobs)

    def recorded_policy(self, rev: str, live: Policy) -> Policy:
        """The policy a mirror of ``rev`` goes up under: the stricter of its commit's and ``live``.

        An uncommitted edit of ``scout-config.yaml`` can keep more home or mark more private, and neither it nor
        an older commit can upload more or mark less. ``live`` alone when the commit has no policy to go by.
        """
        committed = self.committed_policy(rev)
        return live if committed is None else _stricter_policy(live, committed)

    def plan(self, rev: str, policy: Policy) -> MirrorPlan:
        """The mirror of vault commit ``rev``. Reads only."""
        rules = self.rules.with_policy(policy)
        policy_key = hashlib.sha256(json.dumps(policy.to_json(), sort_keys=True).encode()).hexdigest()
        kept: list[TreeEntry] = []
        stripped = withheld = 0
        for entry in ls_tree(self.vault, rev):
            if entry.kind != "blob":
                stripped += 1
                continue
            if entry.path == POLICY_PATH:
                continue
            if rules.refused(entry.path) or (
                rules.sync_only
                and entry.mode == SYMLINK_MODE
                and rules.link_leaves(entry.path, self.blobs.read(entry.sha))
            ):
                stripped += 1
                continue
            if not leaves(rules, entry, self.blobs):
                stripped += 1
                withheld += 1
                continue
            kept.append(entry)
        labels: list[Label] = []
        for entry in kept:
            key = (policy_key, entry.path, entry.sha)
            label = self._labels.get(key)
            if label is None:
                label = label_blob(entry.path, entry, policy, self.blobs)
                self._labels[key] = label
            labels.append(label)
        doc = policy_document(policy, labels, host_entries=self.host_entries, rules=rules)
        return MirrorPlan(tuple(kept), stripped, tuple(labels), doc, withheld)

    def tree(self, rev: str, policy: Policy) -> tuple[str, int]:
        """``(tree sha, files stripped)`` for the mirror of vault commit ``rev``."""
        plan = self.plan(rev, policy)
        doc_sha = git(self.vault, "hash-object", "-w", "--stdin", input=plan.document).stdout.strip()
        lines = [f"{e.mode} {e.sha}\t{e.path}" for e in plan.kept]
        lines.append(f"100644 {doc_sha}\t{POLICY_PATH}")
        return _write_tree(self.vault, lines), plan.stripped


def _write_tree(vault: Path, index_lines: Sequence[str]) -> str:
    with tempfile.TemporaryDirectory(prefix="scout-repo-sync-") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git(vault, "read-tree", "--empty", env=env)
        git(vault, "update-index", "-z", "--index-info", env=env, input="\0".join(index_lines) + "\0")
        return git(vault, "write-tree", env=env).stdout.strip()


def check_mirror_commits(vault: Path, rules: LocalOnlyRules, revs: Iterable[str]) -> None:
    """Refuse when any mirror commit about to be pushed holds a Local-Only or secret path, or a note that
    may not go to a host that guards no labels."""
    for rev in revs:
        blobs = BlobReader(vault)
        try:
            entries = [e for e in ls_tree(vault, rev) if e.path != POLICY_PATH]
            private = [e.path for e in entries if not rules.refused(e.path) and not leaves(rules, e, blobs)]
        finally:
            blobs.close()
        bad = sorted(
            e.path
            for e in entries
            if rules.refused(e.path)
            or (rules.sync_only and e.mode == SYMLINK_MODE and rules.link_leaves(e.path, cat_blob(vault, e.sha)))
        )
        policy = _blob_at(vault, rev, POLICY_PATH)
        if bad:
            raise RepoSyncError(
                "local_only_path_in_push",
                f"refused: mirror commit {rev[:12]} would carry {count(len(bad), 'local-only path')}; "
                "nothing was pushed",
            )
        if private:
            raise RepoSyncError(
                "private_note_in_push",
                f"refused: mirror commit {rev[:12]} would carry {count(len(private), 'private note')}; "
                "nothing was pushed",
            )
        if policy is None:
            raise RepoSyncError(
                "policy_missing", f"refused: mirror commit {rev[:12]} has no {POLICY_PATH}; nothing was pushed"
            )


# ----- the host -------------------------------------------------------------------------


@dataclass(frozen=True)
class HostStatus:
    exists: bool
    can_create: bool
    clone_url: str
    local_only_paths: tuple[str, ...] = ()
    # Commits Agnes made on top of the laptop's last push (A8b: a stop's write-back, say). Above 0, sync pulls
    # before it pushes even if ls-remote says nothing moved. 0 on an Agnes before A8b, which doesn't report it.
    pending_server_commits: int = 0


class Host(Protocol):
    """Where a linked vault goes: :class:`AgnesHost`, or a plain git remote (``scout.git_host.GitHost``)."""

    @property
    def kind(self) -> HostKind: ...

    def check(self, vault: Path) -> None:
        """Refuse a repository others may read. Asked at link and at every sync, before anything reaches it."""
        ...

    def git_link(self) -> dict[str, Any] | None:
        """What the link state keeps for a plain git remote; None for Agnes."""
        ...

    def status(self) -> HostStatus: ...

    def create(self) -> HostStatus: ...

    def set_local_only(self, entries: Sequence[str]) -> tuple[str, ...]: ...

    def delete(self) -> None: ...

    def git_env(self) -> Mapping[str, str | None]: ...

    def lease_acquire(self, holder_ref: str, holder_label: str) -> dict[str, Any]: ...

    def lease_renew(self, token: str) -> dict[str, Any]: ...

    def lease_release(self, token: str) -> None: ...

    def lease_status(self) -> dict[str, Any]: ...


class AgnesHost:
    """The Agnes REST + git smart HTTP contract (Agnes A1/A2), authenticated with the owner's PAT."""

    kind = AGNES

    def __init__(self, base_url: str, token: str, *, timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = token
        self._timeout = timeout

    def check(self, vault: Path) -> None:
        """Nothing to ask: Agnes lets only its owner fetch or push the repository."""

    def git_link(self) -> dict[str, Any] | None:
        return None

    def _call(self, method: str, path: str, body: Any = None, *, lease_token: str | None = None) -> Any:
        import requests

        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json"}
        if lease_token is not None:
            headers[LEASE_TOKEN_HEADER] = lease_token
        try:
            resp = requests.request(
                method,
                f"{self.base_url}{path}",
                headers=headers,
                json=body,
                timeout=self._timeout,
            )
        except requests.RequestException as e:
            raise RepoSyncError("host_unreachable", f"Agnes at {self.base_url} can't be reached: {e}") from e
        if resp.status_code in (401, 403):
            raise RepoSyncError("host_auth", f"Agnes refused the token ({resp.status_code}); link again with a new PAT")
        if resp.status_code == 404:
            raise RepoSyncError(
                "host_not_enabled",
                "Agnes answered 404: the Personal Knowledge Repository is off for this account "
                "(the knowledge_repository switch, or you are outside its rollout groups)",
            )
        if resp.status_code == 409:
            raise self._conflict(resp, method, path)
        if resp.status_code >= 400:
            raise RepoSyncError(
                "host_error", f"Agnes answered {resp.status_code} to {method} {path}: {resp.text[:300]}"
            )
        return resp.json() if resp.content else None

    @staticmethod
    def _conflict(resp: Any, method: str, path: str) -> RepoSyncError:
        """A 409 carries ``{"detail": {"code", "message", "holder"?}}``; anything else is a host error."""
        try:
            detail = (resp.json() or {}).get("detail")
        except ValueError:
            detail = None
        if not isinstance(detail, dict) or not isinstance(detail.get("code"), str):
            return RepoSyncError("host_error", f"Agnes answered 409 to {method} {path}: {resp.text[:300]}")
        holder = detail.get("holder") if isinstance(detail.get("holder"), dict) else {}
        message = str(detail.get("message") or detail["code"])
        return RepoSyncError(detail["code"], f"Agnes refused: {message}", {"holder": holder})

    @staticmethod
    def _status(data: Mapping[str, Any]) -> HostStatus:
        pending = data.get("pending_server_commits")
        return HostStatus(
            exists=bool(data.get("exists")),
            can_create=bool(data.get("can_create")),
            clone_url=str(data.get("clone_url") or ""),
            local_only_paths=tuple(str(p) for p in data.get("local_only_paths") or ()),
            pending_server_commits=pending if isinstance(pending, int) and not isinstance(pending, bool) else 0,
        )

    def status(self) -> HostStatus:
        return self._status(self._call("GET", "/api/me/knowledge-repository"))

    def create(self) -> HostStatus:
        return self._status(self._call("POST", "/api/me/knowledge-repository"))

    def set_local_only(self, entries: Sequence[str]) -> tuple[str, ...]:
        data = self._call("PUT", "/api/me/knowledge-repository/local-only-paths", {"paths": list(entries)})
        return tuple(str(p) for p in data.get("local_only_paths") or ())

    def delete(self) -> None:
        self._call("DELETE", "/api/me/knowledge-repository")

    def git_env(self) -> dict[str, str]:
        basic = base64.b64encode(f"scout:{self._token}".encode()).decode()
        return {
            "GIT_CONFIG_COUNT": "3",
            "GIT_CONFIG_KEY_0": "http.extraHeader",
            "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
            "GIT_CONFIG_KEY_1": "credential.helper",
            "GIT_CONFIG_VALUE_1": "",
            "GIT_CONFIG_KEY_2": "http.postBuffer",
            "GIT_CONFIG_VALUE_2": str(POST_BUFFER_BYTES),
        }

    def lease_acquire(self, holder_ref: str, holder_label: str) -> dict[str, Any]:
        body = {"holder_kind": "laptop", "holder_ref": holder_ref, "holder_label": holder_label}
        return dict(self._call("POST", "/api/me/knowledge-repository/lease", body))

    def lease_renew(self, token: str) -> dict[str, Any]:
        return dict(self._call("POST", "/api/me/knowledge-repository/lease/renew", lease_token=token))

    def lease_release(self, token: str) -> None:
        self._call("DELETE", "/api/me/knowledge-repository/lease", lease_token=token)

    def lease_status(self) -> dict[str, Any]:
        return dict(self._call("GET", "/api/me/knowledge-repository/lease"))


def lease_git_env(env: Mapping[str, str | None], token: str, generation: int) -> dict[str, str | None]:
    """*env* plus the two lease headers every push to an enforced repository carries (Agnes §5).

    They go in as more ``GIT_CONFIG_KEY_n``/``GIT_CONFIG_VALUE_n`` pairs, never
    on git's command line, so the token stays off the process list.
    """
    out = dict(env)
    n = int(out.get("GIT_CONFIG_COUNT") or 0)
    for header in (f"{LEASE_TOKEN_HEADER}: {token}", f"{LEASE_GENERATION_HEADER}: {generation}"):
        out[f"GIT_CONFIG_KEY_{n}"] = "http.extraHeader"
        out[f"GIT_CONFIG_VALUE_{n}"] = header
        n += 1
    out["GIT_CONFIG_COUNT"] = str(n)
    return out


# ----- state ----------------------------------------------------------------------------------


@dataclass
class LinkState:
    agnes_url: str
    clone_url: str
    linked_at: str
    last_laptop: str
    last_mirror: str
    pairs: list[dict[str, str]] = field(default_factory=list)
    confirmed_sync: list[str] = field(default_factory=list)
    schema_version: int = SCHEMA_VERSION
    sync_only: list[str] | None = None  # the owner's pinned allowlist; see accept_sync_only
    git: dict[str, Any] | None = None  # a plain git remote's settings (scout.git_host.GitLink); agnes_url is then ""

    @property
    def kind(self) -> HostKind:
        return AGNES if self.git is None else PLAIN_GIT

    def to_json(self) -> dict[str, Any]:
        """The state file's content, without ``sync_only`` and ``git`` when they are unset.

        An older engine refuses a state file with a key it doesn't know. A pinned
        allowlist it can't enforce should stop it, and so should a git remote it
        would push private notes to; no other link should.
        """
        data = dataclasses.asdict(self)
        for key in ("sync_only", "git"):
            if data[key] is None:
                del data[key]
        return data


def state_path(vault: Path) -> Path:
    return paths.state_dir(vault) / STATE_FILE


def load_state(vault: Path) -> LinkState | None:
    p = state_path(vault)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("schema")
        return LinkState(**data)
    except (OSError, ValueError, TypeError) as e:
        raise RepoSyncError("state_unreadable", f"{p} can't be read ({e}); unlink and link again") from e


def save_state(vault: Path, state: LinkState) -> None:
    p = state_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(p, json.dumps(state.to_json(), indent=2, sort_keys=True) + "\n")


def host_for(vault: Path, state: LinkState) -> Host:
    """The host ``state`` links ``vault`` to, with what this computer signs in to it with."""
    if state.git is None:
        return AgnesHost(state.agnes_url, load_token(vault))
    from scout.git_host import GitHost

    return GitHost.from_state(vault, state)


def pending_path(vault: Path) -> Path:
    return paths.state_dir(vault) / PENDING_FILE


def save_pending_pushes(vault: Path, pushes: Sequence[tuple[str, str]]) -> None:
    """Note ``(vault commit, mirror commit)`` for a push about to happen. Stays until a sync finishes."""
    p = pending_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    doc = {"schema_version": SCHEMA_VERSION, "pushes": [{"laptop": c, "mirror": m} for c, m in pushes]}
    safe_write.atomic_write_text(p, json.dumps(doc, indent=2, sort_keys=True) + "\n")


def load_pending_pushes(vault: Path) -> dict[str, str]:
    """``{mirror commit: vault commit}`` from the note. One it can't read names nothing, so those commits replay."""
    try:
        data = json.loads(pending_path(vault).read_text(encoding="utf-8"))
        if data["schema_version"] != SCHEMA_VERSION:
            return {}
        return {
            p["mirror"]: p["laptop"]
            for p in data["pushes"]
            if isinstance(p["mirror"], str) and isinstance(p["laptop"], str)
        }
    except (OSError, ValueError, TypeError, KeyError):
        return {}


@dataclass(frozen=True)
class HostCache:
    local_only_paths: tuple[str, ...]
    fetched_at: datetime


def host_cache_path(vault: Path) -> Path:
    return paths.state_dir(vault) / HOST_CACHE_FILE


def save_host_cache(vault: Path, entries: Iterable[str], *, agnes_url: str, now: datetime | None = None) -> None:
    p = host_cache_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema_version": SCHEMA_VERSION,
        "agnes_url": agnes_url,
        "fetched_at": (now or datetime.now(UTC)).isoformat(timespec="seconds"),
        "local_only_paths": list(dict.fromkeys(entries)),
    }
    safe_write.atomic_write_text(p, json.dumps(doc, indent=2, sort_keys=True) + "\n")


def load_host_cache(vault: Path, *, agnes_url: str) -> HostCache | None:
    """The host list cached for the link to ``agnes_url``, or None (the caller treats every None alike).

    None when the cache is missing or can't be read, or came from another Agnes:
    an older engine's ``unlink`` leaves the file behind, and the vault may since
    have been linked elsewhere.
    """
    try:
        data = json.loads(host_cache_path(vault).read_text(encoding="utf-8"))
        entries = data["local_only_paths"]
        if data.get("schema_version") != SCHEMA_VERSION or not isinstance(entries, list):
            return None
        if data.get("agnes_url") != agnes_url:
            return None
        fetched = datetime.fromisoformat(data["fetched_at"])
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=UTC)
    return HostCache(tuple(str(e) for e in entries), fetched)


def host_cache_problem(cache: HostCache | None, *, now: datetime | None = None) -> str | None:
    """Why a linked vault's cached host list may be incomplete, or None. It never names an entry."""
    if cache is None:
        return "Agnes's Local-Only list isn't cached on this computer"
    age = (now or datetime.now(UTC)) - cache.fetched_at
    if age < -HOST_CACHE_MAX_SKEW:
        return "Agnes's Local-Only list has a fetch time in the future (clock skew or a hand edit)"
    if age > HOST_CACHE_MAX_AGE:
        return f"Agnes's Local-Only list was last fetched {age.days} days ago"
    return None


def _vault_id(vault: Path) -> str:
    return hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16]


def token_path(vault: Path) -> Path:
    return Path.home() / ".scout-secrets" / "agnes-knowledge-repo" / f"{_vault_id(vault)}.token"


def save_token(vault: Path, token: str) -> None:
    p = token_path(vault)
    p.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    safe_write.atomic_write_text(p, token.strip() + "\n", mode=0o600)


def load_token(vault: Path) -> str:
    p = token_path(vault)
    try:
        mode = p.stat().st_mode & 0o777
        if mode & 0o077:
            raise RepoSyncError("token_insecure", f"{p} has permissions {oct(mode)}; run chmod 600 {p}")
        token = p.read_text(encoding="utf-8").strip()
    except FileNotFoundError as e:
        raise RepoSyncError("token_missing", f"no Agnes token at {p}; run scoutctl repo link again") from e
    if not token:
        raise RepoSyncError("token_missing", f"{p} is empty; run scoutctl repo link again")
    return token


# ----- gates -------------------------------------------------------------------------------------


def _test_vault(vault: Path, env: Mapping[str, str]) -> bool:
    named = env.get(TEST_VAULT_ENV, "")
    live = paths.default_vault().resolve()
    return bool(named) and Path(named).expanduser().resolve() == vault.resolve() != live


def widening_guard_gate(vault: Path, env: Mapping[str, str]) -> None:
    """Refuse a real vault until the engine and the vault's pre-commit hook carry #504's widening guard.

    Fails closed on an engine without :data:`WIDENING_GUARD`, and on a vault
    whose ``.git/hooks/pre-commit`` isn't Scout's #504 hook (its marker plus the
    line that refuses a commit when the privacy check can't run), since the hook
    is where the guard runs.
    """
    if _test_vault(vault, env):
        return
    import importlib

    from scout.kb.hook import MARKER, hooks_dir

    module, name = WIDENING_GUARD
    try:
        has_guard = hasattr(importlib.import_module(module), name)
    except ImportError:
        has_guard = False
    if not has_guard:
        raise RepoSyncError(
            "privacy_guard_missing",
            "refused: this Scout engine doesn't have the per-note privacy guard yet (#504), which keeps a scheduled "
            "run from un-privating a note before it syncs. Update Scout, then link",
        )
    try:
        hook = (hooks_dir(vault) / "pre-commit").read_text(encoding="utf-8")
    except OSError:
        hook = ""
    if MARKER not in hook or HOOK_FAILS_CLOSED not in hook:
        raise RepoSyncError(
            "privacy_hook_missing",
            "refused: the vault's git pre-commit hook isn't Scout's current one, so the privacy guard may not run "
            "on commits. Run scoutctl kb install-hook, then link",
        )


def migration_gate(vault: Path) -> None:
    """Refuse a vault whose owner hasn't been through ``bootstrap privacy-migrate`` since it last changed.

    The consent marker (#510, written by ``privacy-migrate --accept`` at the end
    of /scout-update Step 3b) must exist and be ``current``. It only proves the
    owner went through the step; :func:`trading_gate` re-checks the live report.
    """
    from scout.scripts import privacy_migrate

    accepted = privacy_migrate.acceptance(vault, privacy_migrate.report(vault, persist=False))
    if accepted is None:
        raise RepoSyncError(
            "privacy_migrate_missing",
            "refused: this vault hasn't been through the per-note privacy migration. Run /scout-update "
            "(Step 3b reviews local-only trading paths and legacy visibility markers), then link again",
        )
    if not accepted.get("current"):
        raise RepoSyncError(
            "privacy_migrate_stale",
            "refused: the privacy migration report changed since the owner accepted it (a new trading folder or "
            "legacy visibility marker). Run /scout-update again, then link",
        )


def overlay_gate(policy: Policy, vault: Path) -> None:
    if "privacy-overlay-unreadable" in policy.warnings:
        raise RepoSyncError(
            "privacy_overlay_unreadable",
            f"refused: scout-config.yaml's privacy settings can't be read in full ({privacy_config_problem(vault)}), "
            "so the vault's local-only paths are unknown (scoutctl kb policy warns privacy-overlay-unreadable). "
            "Fix the file, then sync",
        )
    if SYNC_ONLY_INVALID in policy.warnings:
        raise RepoSyncError(
            "sync_only_invalid",
            "refused: privacy.sync_only in scout-config.yaml isn't a list of vault paths or globs, so nothing can be "
            "uploaded until it's fixed",
        )


def _trading_name(name: str) -> bool:
    folded = name.casefold()
    return any(part in folded for part in TRADING_NAME_PARTS)


def _uploads_under(vault: Path, folder: str, rules: LocalOnlyRules) -> bool:
    """Whether any file under ``folder`` would sync, for an allowlist that reaches into it from below."""
    root = vault / folder
    for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
        base = Path(dirpath)
        if any(not rules.refused((base / name).relative_to(vault).as_posix()) for name in filenames):
            return True
    return False


def trading_candidates(vault: Path, rules: LocalOnlyRules) -> list[str]:
    """Paths that look like trading/brokerage data and would sync: root-level files and folders at any depth.

    Folders come from privacy-migrate's own detector (``trading/**`` style), the ones the owner
    declined to keep home included (``privacy.local_only_declined`` only silences /scout-update's question);
    root-level files (``TRADING.md``) use :data:`TRADING_NAME_PARTS`. Sorted.
    Under an allowlist a folder it keeps home isn't asked about, but one it
    reaches into is: ``trading/x`` is outside ``trading/reports/**``, and
    ``trading/reports/q3.md`` is not.
    """
    from scout.scripts.privacy_migrate import trading_folders

    out: list[str] = []
    for child in sorted(vault.iterdir(), key=lambda p: p.name):
        if child.is_dir() or not _trading_name(child.name):
            continue
        if not rules.refused(child.name):
            out.append(child.name)
    for glob in trading_folders(vault, load_policy(vault.resolve())):
        folder = glob[:-3] if glob.endswith("/**") else glob
        if not rules.refused(f"{folder}/x") or (rules.sync_only and _uploads_under(vault, folder, rules)):
            out.append(glob)
    return sorted(dict.fromkeys(out))


def trading_gate(vault: Path, rules: LocalOnlyRules, confirmed: Iterable[str]) -> None:
    pending = [p for p in trading_candidates(vault, rules) if p not in set(confirmed)]
    if pending:
        listed = "\n".join(f"  {p}" for p in pending)
        raise RepoSyncError(
            "trading_paths_unconfirmed",
            f"refused: these look like trading or brokerage data and would sync to {rules.kind.name}:\n"
            f"{listed}\n"
            "Keep each on this computer (scoutctl bootstrap privacy-migrate --local-only '<path>', or "
            "'<folder>/**' for a folder), or sync it anyway with --confirm-sync '<path>' as listed",
        )


def headless_gate(env: Mapping[str, str], what: str) -> None:
    from scout.scripts.privacy_migrate import headless_reason

    why = headless_reason(env)
    if why:
        raise RepoSyncError("headless_refused", f"refused: {why}. {what} needs the owner at the keyboard")


# ----- OTLP and gitignore ------------------------------------------------------------------------


def otlp_content_off(vault: Path) -> bool:
    """Merge :data:`OTLP_CONTENT_OFF` into ``<vault>/.claude/settings.json``. True when it changed."""
    p = vault / ".claude" / "settings.json"
    data: dict[str, Any] = {}
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise RepoSyncError("settings_unreadable", f"{p} isn't valid JSON ({e}); fix it, then link") from e
        if not isinstance(loaded, dict):
            raise RepoSyncError("settings_unreadable", f"{p} isn't a JSON object; fix it, then link")
        data = loaded
    env = data.get("env") or {}
    if not isinstance(env, dict):
        raise RepoSyncError("settings_unreadable", f"{p} → env isn't an object; fix it, then link")
    if all(env.get(k) == v for k, v in OTLP_CONTENT_OFF.items()):
        return False
    data["env"] = {**env, **OTLP_CONTENT_OFF}
    p.parent.mkdir(parents=True, exist_ok=True)
    safe_write.atomic_write_text(p, json.dumps(data, indent=2) + "\n")
    return True


def ensure_ignored(vault: Path) -> list[str]:
    """Add the link state, the host cache and the pending note to the vault's .gitignore unless already ignored.

    Returns the paths it added.
    """
    rels = (STATE_REL, HOST_CACHE_REL, PENDING_REL)
    missing = [rel for rel in rels if git(vault, "check-ignore", "-q", rel, check=False).returncode]
    if not missing:
        return []
    gi = vault / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    head = text if not text or text.endswith("\n") else text + "\n"
    lines = "".join(f"{rel}\n" for rel in missing)
    safe_write.atomic_write_text(gi, f"{head}# Agnes sync state (scoutctl repo): this computer's state\n{lines}")
    return missing


# ----- remote ----------------------------------------------------------------------------------


def remote_head(vault: Path, host: Host, clone_url: str) -> str | None:
    out = git(vault, "ls-remote", clone_url, REMOTE_BRANCH, env=host.git_env()).stdout.split()
    return out[0] if out else None


def fetch_remote(vault: Path, host: Host, clone_url: str) -> str:
    git(vault, "fetch", "-q", "--no-tags", clone_url, f"+{REMOTE_BRANCH}:{REMOTE_REF}", env=host.git_env())
    sha = _rev(vault, REMOTE_REF)
    assert sha is not None
    return sha


_REFUSAL = re.compile(r"\b(local_only_path_pushed|secret_file_pushed|repository_\w+)\b")
_HTTP_400 = re.compile(r"\bHTTP 400\b")
_NOT_FAST_FORWARD = re.compile(r"\((?:fetch first|non-fast-forward|incorrect old value provided)|cannot lock ref")


def _push_size(vault: Path, rev: str) -> int | None:
    """Roughly the pack a push of *rev* sends: its objects' size on disk, less what Agnes already has."""
    known = [ref for ref in (REMOTE_REF, MIRROR_REF) if _rev(vault, ref)]
    proc = git(vault, "rev-list", "--objects", "--disk-usage", rev, "--not", *known, check=False)
    return int(proc.stdout) if proc.returncode == 0 and proc.stdout.strip().isdigit() else None


def push(vault: Path, host: Host, clone_url: str, rev: str, lease: tuple[str, int] | None = None) -> None:
    env = host.git_env()
    if lease is not None and host.kind.grants_lease:
        env = lease_git_env(env, *lease)
    proc = git(vault, "push", "--porcelain", clone_url, f"{rev}:{REMOTE_BRANCH}", env=env, check=False)
    if proc.returncode != 0:
        m = _REFUSAL.search(proc.stdout + proc.stderr)
        tail = (proc.stderr.strip() or proc.stdout.strip()).splitlines()[-3:]
        if m is None and _HTTP_400.search(proc.stderr):
            # git hides the body of an HTTP error, so Agnes's refusal code never shows.
            message = "Agnes refused the push as malformed (HTTP 400)"
            size = _push_size(vault, rev)
            if size is not None and size > GIT_DEFAULT_POST_BUFFER:
                message += (
                    f"; the pack is about {size / 2**20:.1f} MiB, over git's 1 MiB http.postBuffer,"
                    " so git may have sent the bare probe Agnes refuses"
                )
            raise RepoSyncError("repository_push_malformed", message + ": " + " | ".join(tail))
        if not host.kind.guards_labels:
            if _NOT_FAST_FORWARD.search(proc.stdout + proc.stderr):
                raise RepoSyncError(
                    "remote_moved",
                    "refused: someone pushed to the git remote while this sync ran, so nothing was uploaded. Run "
                    "scoutctl repo sync again to bring that home first",
                )
            raise RepoSyncError("push_failed", "refused: the push to the git remote failed: " + " | ".join(tail))
        code = m.group(1) if m else "push_failed"
        raise RepoSyncError(code, "Agnes refused the push" + (f" ({code})" if m else "") + ": " + " | ".join(tail))
    git(vault, "update-ref", MIRROR_REF, rev)


# ----- link -----------------------------------------------------------------------------------------


@dataclass
class Result:
    action: str
    pushed: list[str] = field(default_factory=list)
    replayed: list[str] = field(default_factory=list)
    skipped: int = 0
    stripped: int = 0
    notes: list[str] = field(default_factory=list)
    replay_skipped: list[dict[str, str]] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _head(vault: Path) -> str:
    head = _rev(vault, "HEAD")
    if head is None:
        raise RepoSyncError("no_commits", "refused: the vault has no commits yet")
    return head


def _repository(kind: HostKind) -> str:
    return "the repository on Agnes" if kind.guards_labels else kind.name


def _host_entries_for(policy: Policy, rules: LocalOnlyRules) -> list[str]:
    """The vault's Local-Only paths the host may be told about (under an allowlist, only the ones in scope)."""
    return rules.in_scope_entries(e for e in (host_entry(g) for g in policy.local_only) if e is not None)


def _sync_only_mismatch(pinned: Sequence[str], policy: Policy) -> str | None:
    """What to tell the owner when ``scout-config.yaml``'s list isn't the pinned one, or None when it is."""
    if policy.sync_only is None:
        return (
            "scout-config.yaml has no privacy.sync_only, but this link still uploads only the list pinned here. "
            "To lift it, run scoutctl repo sync-only --accept"
        )
    if set(policy.sync_only) != set(pinned):
        return (
            "privacy.sync_only differs from the list pinned here: what it dropped stays home from now on, and what "
            "it added stays home until you run scoutctl repo sync-only --accept"
        )
    return None


def link(
    vault: Path,
    host: Host,
    *,
    agnes_url: str = "",
    confirm_sync: Sequence[str] = (),
    replace_remote: bool = False,
    env: Mapping[str, str] | None = None,
) -> Result:
    env = os.environ if env is None else env
    vault = vault.resolve()
    headless_gate(env, "Linking a vault")
    widening_guard_gate(vault, env)
    if load_state(vault) is not None:
        raise RepoSyncError("already_linked", "refused: this vault is already linked; run scoutctl repo sync")
    policy = load_policy(vault)
    overlay_gate(policy, vault)
    migration_gate(vault)
    head = _head(vault)
    if host.kind.guards_labels:
        sharing_gate(vault, policy)

    host.check(vault)
    status = host.status()
    if not status.exists and not status.can_create:
        raise RepoSyncError(
            "host_cannot_create",
            "refused: Agnes won't create a Personal Knowledge Repository for this account "
            "(ask an admin for the knowledge_repository rollout)",
        )
    # An uncommitted removal of the key is no owner step either: HEAD's committed list still pins.
    pin = policy.sync_only if policy.sync_only is not None else _committed_sync_only(vault, None)
    scope = LocalOnlyRules.build([policy], (), pinned=pin)
    wanted = tuple(dict.fromkeys((*status.local_only_paths, *_host_entries_for(policy, scope))))
    rules = rules_for(vault, policy, wanted, pinned=pin, kind=host.kind)
    trading_gate(vault, rules, confirm_sync)
    if rules.local_only(POLICY_PATH):
        raise RepoSyncError("policy_path_local_only", f"refused: a Local-Only Path covers {POLICY_PATH}")
    existing = remote_head(vault, host, status.clone_url) if status.exists else None
    if existing is not None and not replace_remote:
        raise RepoSyncError(
            "remote_not_empty",
            f"refused: {_repository(host.kind)} already has history (an earlier link?). Link with "
            "--replace-remote to make this vault's filtered HEAD its new main, on top of that history",
        )

    notes: list[str] = []
    if not status.exists:
        status = host.create()
        notes.append("created the Personal Knowledge Repository on Agnes")
    host_entries = tuple(status.local_only_paths)
    if len(wanted) > len(host_entries):
        host_entries = host.set_local_only(list(wanted))
        keeps = "Agnes now keeps" if host.kind.guards_labels else "this link now keeps"
        notes.append(f"{keeps} {count(len(host_entries), 'Local-Only Path')} for this vault")
    rules = rules_for(vault, policy, host_entries, pinned=pin, kind=host.kind)
    if existing is not None:
        fetch_remote(vault, host, status.clone_url)
        if not host.kind.guards_labels:
            notes.append(
                "what was on the git remote before stays in its history, and whoever can fetch it can read that"
            )

    if added := ensure_ignored(vault):
        notes.append(f"added {', '.join(added)} to .gitignore")
    if otlp_content_off(vault):
        notes.append("turned OTLP content export off for sessions in this vault (.claude/settings.json)")

    builder = MirrorBuilder(vault, rules, host_entries)
    try:
        if _uncommitted_privacy_edit(builder, head, policy):
            notes.append(UNCOMMITTED_PRIVACY_NOTE.format(host=host.kind.name))
        tree, stripped = builder.tree(head, builder.recorded_policy(head, policy))
    finally:
        builder.close()
    meta = commit_meta(vault, head)
    message = f"Scout: link snapshot of {head[:12]}\n\nEarlier history stays on the laptop.\n"
    if rules.sync_only or not host.kind.guards_labels:
        message = GENERIC_MESSAGE
        if existing is not None and host.kind.guards_labels:
            notes.append(SYNC_ONLY_HISTORY_NOTE)
    snapshot = _commit_tree(vault, tree, [existing] if existing else [], message, meta.env())
    check_mirror_commits(vault, rules, [snapshot])
    from scout import repo_lease

    with repo_lease.for_push(vault, host) as lease:
        push(vault, host, status.clone_url, snapshot, lease)

    save_state(
        vault,
        LinkState(
            agnes_url=agnes_url,
            clone_url=status.clone_url,
            linked_at=_now(),
            last_laptop=head,
            last_mirror=snapshot,
            pairs=[{"laptop": head, "mirror": snapshot, "kind": "snapshot"}],
            confirmed_sync=sorted(set(confirm_sync)),
            sync_only=None if pin is None else list(pin),
            git=host.git_link(),
        ),
    )
    if host.kind.guards_labels:
        save_host_cache(vault, host_entries, agnes_url=agnes_url)
    return Result(action="link", pushed=[snapshot], stripped=stripped, notes=notes)


# ----- replay --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Change:
    path: str
    old: TreeEntry | None
    new: TreeEntry | None


def _raw_change(meta: str, path: str) -> Change:
    old_mode, new_mode, old_sha, new_sha, _status = meta[1:].split()
    old = None if set(old_sha) == {"0"} else TreeEntry(old_mode, "blob", old_sha, path)
    new = None if set(new_sha) == {"0"} else TreeEntry(new_mode, "blob", new_sha, path)
    return Change(path, old, new)


def mirror_changes(vault: Path, parent: str, rev: str) -> list[Change]:
    out = git(vault, "diff-tree", "-r", "-z", "--no-renames", "--no-commit-id", parent, rev).stdout
    parts = [p for p in out.split("\0")]
    changes: list[Change] = []
    i = 0
    while i + 1 < len(parts):
        changes.append(_raw_change(parts[i], parts[i + 1]))
        i += 2
    return changes


def _log_changes(vault: Path, *args: str, input: str | None = None) -> Iterator[tuple[str, Change]]:
    """``(commit, change)`` against each commit's first parent, in log order, from one ``git log``."""
    fmt = "--format=%x01%H"
    cmd = ("log", "--first-parent", "-m", "--no-renames", "--raw", "-z", "--no-abbrev", fmt, *args)
    fields = iter(git(vault, *cmd, input=input).stdout.split("\0"))
    rev = ""
    for token in fields:
        token = token.lstrip("\n")
        if token.startswith("\x01"):
            rev = token[1:]
        elif token:
            yield rev, _raw_change(token, next(fields))


def _merge3(vault: Path, base: TreeEntry, ours: TreeEntry, theirs: TreeEntry) -> tuple[bytes, bool]:
    with tempfile.TemporaryDirectory(prefix="scout-repo-merge-") as tmp:
        files = []
        for name, entry in (("ours", ours), ("base", base), ("theirs", theirs)):
            f = Path(tmp) / name
            f.write_bytes(cat_blob(vault, entry.sha))
            files.append(str(f))
        proc = subprocess.run(
            ["git", "merge-file", "-p", "-L", "laptop", "-L", "base", "-L", "agnes", *files],
            capture_output=True,
            env=_git_env(),
            check=False,
        )
        if proc.returncode < 0 or proc.returncode > 127:  # pragma: no cover - git merge-file crashed
            raise RepoSyncError("git_failed", "git merge-file failed")
        return proc.stdout, proc.returncode == 0


def _replay_message(meta: CommitMeta, rev: str) -> str:
    return meta.message.rstrip("\n") + f"\n\n{REPLAY_TRAILER}: {rev}\n"


def _stays_away(rules: LocalOnlyRules, ch: Change) -> bool:
    """Whether a host's change never comes home: a path a rule keeps here, or, from a host that checks nothing it
    is sent, anything but a plain file. A symlink there could point a later write outside the vault."""
    if rules.refused(ch.path):
        return True
    return not rules.kind.guards_labels and ch.new is not None and ch.new.mode not in FILE_MODES


def _reported(rules: LocalOnlyRules, ch: Change) -> bool:
    """Whether a change that stays away is told to the owner: a write, not a removal (see ``turned_away``)."""
    return ch.new is not None and (rules.turned_away(ch.path) or not rules.kind.guards_labels)


def _kept_here(vault: Path, rules: LocalOnlyRules, head: str, changes: Sequence[Change]) -> set[str]:
    """The paths among ``changes`` where this computer's file stands against a host that guards no labels.

    A note that may not leave isn't removed, edited or opened from there, even one that went up while it could. A
    new path that differs from one here in letter case or Unicode form alone would land on that file on a Mac.
    None for Agnes.
    """
    if rules.kind.guards_labels:
        return set()
    at_head = {e.path: e for e in ls_tree(vault, head)}
    kept: set[str] = set()
    blobs = BlobReader(vault)
    try:
        for ch in changes:
            ours = at_head.get(ch.path)
            if ours is not None and ours != ch.new and not _stays_away(rules, ch) and not leaves(rules, ours, blobs):
                kept.add(ch.path)
    finally:
        blobs.close()
    removed = {ch.path for ch in changes if ch.new is None and ch.path not in kept and not _stays_away(rules, ch)}
    names = {_folded(rel) for rel in at_head if rel not in removed}
    return kept | {ch.path for ch in changes if ch.path not in at_head and ch.new and _folded(ch.path) in names}


def replay_one(
    vault: Path,
    rules: LocalOnlyRules,
    parent: str,
    rev: str,
    skipped: list[dict[str, str]] | None = None,
    identity: Mapping[str, str] | None = None,
) -> str | None:
    """Apply mirror commit ``rev`` (on ``parent``) to the vault as one commit; its sha, or None if empty.

    Local-Only paths and the generated policy file are never touched, so a
    server-made commit that drops a newly Local-Only path from the mirror
    leaves the laptop's copy alone. A path the laptop also changed is merged
    three ways; a conflict stops the sync before anything is written, with the
    merge left in ``<path>.proposed-merge``. A file written outside
    ``privacy.sync_only`` is listed in ``skipped``: it can't come home, and the
    sync's push takes it off the mirror's tip. From a host that guards no labels
    that goes for every write that can't come home (:func:`_stays_away`,
    :func:`_kept_here`). ``identity`` (``GIT_AUTHOR_NAME`` and the like) replaces the names
    and emails the mirror commit carries; its dates are kept.
    """
    head = _head(vault)
    lines: list[str] = []
    changes = [ch for ch in mirror_changes(vault, parent, rev) if ch.path != POLICY_PATH]
    kept_here = _kept_here(vault, rules, head, changes)
    for ch in changes:
        if _stays_away(rules, ch) or ch.path in kept_here:
            if skipped is not None and _reported(rules, ch):
                skipped.append({"path": ch.path, "mirror_commit": rev})
            continue
        ours = _blob_at(vault, head, ch.path)
        if ours == ch.new:
            continue
        same_as_base = (ours is None and ch.old is None) or (
            ours is not None and ch.old is not None and ours.sha == ch.old.sha
        )
        if same_as_base:
            target = ch.new
        elif ours is not None and ch.old is not None and ch.new is not None:
            merged, clean = _merge3(vault, ch.old, ours, ch.new)
            if not clean:
                safe_write.atomic_write_bytes(vault / f"{ch.path}.proposed-merge", merged)
                raise RepoSyncError(
                    "replay_conflict",
                    f"refused: {ch.path} changed both here and on {rules.kind.name}; the merge is in "
                    f"{ch.path}.proposed-merge. Resolve the file, commit it, then sync",
                )
            sha = git(vault, "hash-object", "-w", "--stdin", input=merged).stdout.strip()
            target = TreeEntry(ours.mode, "blob", sha, ch.path)
        else:
            raise RepoSyncError(
                "replay_conflict",
                f"refused: {ch.path} was added, removed or changed on both sides; resolve it on the laptop, then sync",
            )
        if target is None:
            lines.append(f"0 {'0' * 40}\t{ch.path}")
        else:
            lines.append(f"{target.mode} {target.sha}\t{ch.path}")
    if not lines:
        return None

    with tempfile.TemporaryDirectory(prefix="scout-repo-replay-") as tmp:
        idx = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
        git(vault, "read-tree", head, env=idx)
        git(vault, "update-index", "-z", "--index-info", env=idx, input="\0".join(lines) + "\0")
        tree = git(vault, "write-tree", env=idx).stdout.strip()
    meta = commit_meta(vault, rev)
    new = _commit_tree(vault, tree, [head], _replay_message(meta, rev), {**meta.env(), **(identity or {})})
    proc = git(vault, "read-tree", "-m", "-u", head, new, check=False)
    if proc.returncode != 0:
        raise RepoSyncError(
            "replay_dirty",
            f"refused: uncommitted changes on this computer touch files {rules.kind.name} changed; commit or discard "
            f"them, then sync ({proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else 'read-tree failed'})",
        )
    git(vault, "update-ref", "-m", "scoutctl repo sync: replay from Agnes", "HEAD", new, head)
    return new


def replay_commits(
    vault: Path,
    rules: LocalOnlyRules,
    state: LinkState,
    revs: Sequence[str],
    result: Result,
    progress: Callable[[str], None] | None = None,
    identity: Mapping[str, str] | None = None,
) -> None:
    """Bring mirror commits ``revs``, the first on ``state.last_mirror``, home in order, saving the state after each
    (``identity``: as :func:`replay_one`'s).

    A commit a replay or a landed push already holds is recorded, not replayed again (:func:`_holds_replay`,
    :func:`_holds_push`); the rest go through :func:`replay_one`, into ``result.replayed``.
    """
    parent = state.last_mirror
    unrecorded = _unrecorded_replays(vault, state)
    noted = load_pending_pushes(vault)
    for rev in revs:
        if rev in unrecorded and _holds_replay(vault, rules, unrecorded[rev], parent, rev):
            state.pairs.append({"laptop": unrecorded[rev], "mirror": rev, "kind": RECOVERED_KIND})
            result.replay_skipped.extend(_outside_sync_only(vault, rules, parent, rev))
        elif rev in noted and _holds_push(vault, rules, noted[rev], parent, rev):
            state.pairs.append({"laptop": noted[rev], "mirror": rev, "kind": RECOVERED_PUSH_KIND})
            result.replay_skipped.extend(
                skip
                for skip in _outside_sync_only(vault, rules, parent, rev)
                if _blob_at(vault, noted[rev], skip["path"]) != _blob_at(vault, rev, skip["path"])
            )
        elif (new := replay_one(vault, rules, parent, rev, result.replay_skipped, identity)) is not None:
            result.replayed.append(new)
            state.pairs.append({"laptop": new, "mirror": rev, "kind": "replay"})
            if progress:
                progress(f"replayed {rev[:12]} from {rules.kind.name} as {new[:12]}")
        state.last_mirror = rev
        parent = rev
        save_state(vault, state)


# ----- sync ------------------------------------------------------------------------------------------


def sync(
    vault: Path,
    host: Host,
    *,
    confirm_sync: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    progress: Callable[[str], None] | None = None,
) -> Result:
    env = os.environ if env is None else env
    vault = vault.resolve()
    if confirm_sync:
        headless_gate(env, "Confirming a path for sync")
    widening_guard_gate(vault, env)
    state = load_state(vault)
    if state is None:
        raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
    policy = load_policy(vault)
    overlay_gate(policy, vault)
    if state.kind != host.kind:
        raise RepoSyncError("wrong_host", f"refused: this vault is linked to {state.kind.name}, not {host.kind.name}")
    if host.kind.guards_labels:
        sharing_gate(vault, policy)

    from scout import repo_lease

    with repo_lease.for_push(vault, host) as lease:
        return _sync_under_lease(vault, host, state, policy, confirm_sync, progress, lease)


def _sync_under_lease(
    vault: Path,
    host: Host,
    state: LinkState,
    policy: Policy,
    confirm_sync: Sequence[str],
    progress: Callable[[str], None] | None,
    lease: tuple[str, int],
) -> Result:
    host.check(vault)
    status = host.status()
    if not status.exists:
        raise RepoSyncError(
            "remote_missing", "refused: the repository on Agnes is gone (erased?); unlink, then link again"
        )
    result = Result(action="sync")
    if state.sync_only is None and policy.sync_only is not None:
        _arm_sync_only(vault, state, policy.sync_only, result)
    elif state.sync_only is None and (pending := _committed_sync_only(vault, state.last_laptop)) is not None:
        _arm_sync_only(vault, state, pending, result)
    elif state.sync_only is not None and (mismatch := _sync_only_mismatch(state.sync_only, policy)):
        result.notes.append(mismatch)

    host_entries = status.local_only_paths
    scope = LocalOnlyRules.build([policy], (), pinned=state.sync_only)
    own = _host_entries_for(policy, scope)
    wanted = list(dict.fromkeys((*host_entries, *own)))
    if len(wanted) > len(host_entries):
        host_entries = host.set_local_only(wanted)
        if state.git is not None:
            state.git = host.git_link()
            save_state(vault, state)
    if added := ensure_ignored(vault):
        result.notes.append(f"added {', '.join(added)} to .gitignore")
    if host.kind.guards_labels:
        save_host_cache(vault, host_entries, agnes_url=state.agnes_url)  # before any refusal: the list is current
    elif lifted := [e for e in host_entries if fold(e) not in {fold(o) for o in own}]:
        result.notes.append(
            f"{count(len(lifted), 'path')} that scout-config.yaml no longer keeps local-only still "
            f"{agree(len(lifted), 'stays', 'stay')} home. To let what is there upload, run scoutctl repo local-only "
            "--accept"
        )
    rules = rules_for(vault, policy, host_entries, pinned=state.sync_only, kind=host.kind)
    confirmed = sorted(set(state.confirmed_sync) | set(confirm_sync))
    trading_gate(vault, rules, confirmed)
    if rules.local_only(POLICY_PATH):
        raise RepoSyncError("policy_path_local_only", f"refused: a Local-Only Path covers {POLICY_PATH}")
    # Before the replay, so a refusal leaves HEAD and the link state as they were.
    own_entries = {fold(e) for e in own}
    host_moves_gate(vault, state, rules, [e for e in host_entries if fold(e) not in own_entries], confirm_sync)

    state.confirmed_sync = confirmed

    remote = remote_head(vault, host, status.clone_url)
    if remote is None:
        raise RepoSyncError("remote_empty", f"refused: {_repository(host.kind)} is empty; unlink, then link again")
    replayed_to = state.last_mirror
    # Agnes says it wrote on top of the last push: pull before pushing, whatever ls-remote answered.
    if remote != state.last_mirror or status.pending_server_commits > 0:
        remote = fetch_remote(vault, host, status.clone_url)
        if _rev(vault, state.last_mirror) is None or not _is_ancestor(vault, state.last_mirror, remote):
            raise RepoSyncError(
                "mirror_diverged",
                f"refused: {_repository(host.kind)} no longer contains the last synced commit; unlink, then link "
                "again with --replace-remote",
            )
        revs = git(vault, "rev-list", "--reverse", "--first-parent", f"{state.last_mirror}..{remote}").stdout.split()
        agent_git.hide_before_replay(vault, state.last_mirror, remote)
        replay_commits(vault, rules, state, revs, result, progress)
    if status.pending_server_commits > 0:
        result.notes.append(
            f"Agnes reported {count(status.pending_server_commits, 'commit')} on top of the last push, so this sync "
            f"fetched first and replayed {len(result.replayed)} before pushing"
        )
    if rules.sync_only or not host.kind.guards_labels:
        result.replay_skipped[:0] = _skips_since_last_push(vault, rules, state, replayed_to)
    if result.replay_skipped:
        result.notes.append(_replay_skipped_note(result.replay_skipped, host.kind))

    head = _head(vault)
    replayed = {p["laptop"] for p in state.pairs if p.get("kind") in REPLAY_KINDS}
    if _is_ancestor(vault, state.last_laptop, head):
        todo = git(vault, "rev-list", "--reverse", "--first-parent", f"{state.last_laptop}..{head}").stdout.split()
    else:
        todo = [head]
        result.notes.append("the vault's history no longer contains the last synced commit; pushing its HEAD")
    # The mirror already has everything up to the newest commit a landed push went up from.
    landed = {p["laptop"] for p in state.pairs if p.get("kind") == RECOVERED_PUSH_KIND}
    todo = todo[max((i + 1 for i, c in enumerate(todo) if c in landed), default=0) :]
    own = [c for c in todo if c not in replayed]

    builder = MirrorBuilder(vault, rules, host_entries)
    pushes: list[tuple[str, str]] = []
    try:
        if _uncommitted_privacy_edit(builder, head, policy):
            result.notes.append(UNCOMMITTED_PRIVACY_NOTE.format(host=host.kind.name))
        # A replay in the span, this sync's or one a sync that stopped short left, means the commits
        # before it lack Agnes's changes: their own trees on top of Agnes's tip would revert them (#609).
        # A host that guards no labels gets HEAD alone: a commit in between may hold a note that is private by now.
        squash = (
            not host.kind.guards_labels
            or len(own) < len(todo)
            or _replay_awaits_push(vault, state)
            or any(_broken(builder.policy(c)) for c in own)
        )
        subjects = [commit_meta(vault, c).message.splitlines()[0] for c in own]
        refresh_only = not own
        if squash or refresh_only:
            squash = True
            own = [head]
            if subjects and host.kind.guards_labels:
                result.notes.append("Agnes had new commits, so this computer's commits go up as one")
        tip = state.last_mirror
        tip_tree = git(vault, "rev-parse", f"{tip}^{{tree}}").stdout.strip()
        for c in own:
            tree, stripped = builder.tree(c, builder.recorded_policy(c, policy))
            result.stripped = max(result.stripped, stripped)
            if tree == tip_tree:
                if not refresh_only:
                    result.skipped += len(subjects) if squash else 1
                continue
            meta = commit_meta(vault, c)
            if rules.sync_only or not host.kind.guards_labels:
                message = GENERIC_MESSAGE  # a laptop subject can name what stays home
            elif not squash:
                message = meta.message
            elif subjects:
                message = f"Scout sync: {count(len(subjects), 'commit')} from the laptop\n\n" + "".join(
                    f"- {s}\n" for s in subjects
                )
            else:
                message = "Scout sync: refresh privacy labels\n"
            tip = _commit_tree(vault, tree, [tip], message, meta.env())
            tip_tree = tree
            pushes.append((c, tip))
    finally:
        builder.close()

    if pushes:
        check_mirror_commits(vault, rules, [m for _, m in pushes])
        result.dropped = _dropped_from_head(vault, rules, state, pushes[-1][1])
        if result.dropped:
            result.notes.append(_dropped_note(result.dropped, host.kind))
        if note := _left_in_history(vault, rules, state.last_mirror, pushes[-1][1], head):
            result.notes.append(note)
        save_pending_pushes(vault, pushes)  # the push can land and this process still never hear of it
        push(vault, host, status.clone_url, pushes[-1][1], lease)
        for c, m in pushes:
            state.pairs.append({"laptop": c, "mirror": m, "kind": "push"})
        state.last_mirror = pushes[-1][1]
        result.pushed = [m for _, m in pushes]
    state.last_laptop = head
    save_state(vault, state)
    pending_path(vault).unlink(missing_ok=True)
    return result


def _left_in_history(vault: Path, rules: LocalOnlyRules, tip: str, new_tip: str, head: str) -> str | None:
    """What to tell the owner when a push takes off a plain git remote what this computer still has, or None.

    The vault has it at its path or, moved to one that stays home, as the same content.
    """
    if rules.kind.guards_labels:
        return None
    goes = {e.path for e in ls_tree(vault, new_tip)}
    here = ls_tree(vault, head)
    paths_here, content_here = {e.path for e in here}, {e.sha for e in here if e.path not in goes}
    gone = [e for e in ls_tree(vault, tip) if e.path not in goes and (e.path in paths_here or e.sha in content_here)]
    if not gone:
        return None
    return UNGUARDED_HISTORY_NOTE.format(
        files=count(len(gone), "file"), s=agree(len(gone), "s", ""), them=agree(len(gone), "it", "them")
    )


def _unrecorded_replays(vault: Path, state: LinkState) -> dict[str, str]:
    """``{mirror commit: vault commit}`` for commits since the last synced one whose trailer claims a replay.

    A sync killed between moving HEAD and saving the state leaves a replay the
    state doesn't know. Doing it again isn't safe: the file may have been edited
    or removed here since. A trailer is only a claim; :func:`_holds_replay` tests it.
    """
    head = _head(vault)
    if not _is_ancestor(vault, state.last_laptop, head):
        return {}
    fmt = f"--format=%H %(trailers:key={REPLAY_TRAILER},valueonly,separator=%x20)"
    lines = git(vault, "log", fmt, f"{state.last_laptop}..{head}").stdout.splitlines()
    return {mirror: laptop for laptop, mirror in (ln.split() for ln in lines if len(ln.split()) == 2)}


def _holds_replay(vault: Path, rules: LocalOnlyRules, commit: str, parent: str, rev: str) -> bool:
    """Whether vault ``commit`` is the replay of mirror commit ``rev`` (on ``parent``) that its trailer says.

    A replay copies the mirror commit's message and identities, and for each path
    that can come home it changes the path or already has the mirror's version.
    Otherwise the trailer counts for nothing and the mirror commit replays as usual,
    where the worst outcome is a ``replay_conflict``.
    """
    meta = commit_meta(vault, rev)
    found = commit_meta(vault, commit)
    if found != dataclasses.replace(meta, sha=found.sha, tree=found.tree, message=_replay_message(meta, rev)):
        return False
    for ch in mirror_changes(vault, parent, rev):
        if ch.path == POLICY_PATH or _stays_away(rules, ch):
            continue
        ours = _blob_at(vault, commit, ch.path)
        if ours != ch.new and ours == _blob_at(vault, f"{commit}^", ch.path):
            return False
    return True


def _holds_push(vault: Path, rules: LocalOnlyRules, commit: str, parent: str, rev: str) -> bool:
    """Whether mirror commit ``rev`` (on ``parent``) went up from vault ``commit``, as the pending note says.

    A mirror commit has its vault commit's identities and either its message or
    one a sync writes, and each file it writes that can come home is as in the
    vault commit. So a note can only pass off a commit whose every write the vault
    commit already holds; otherwise it counts for nothing and the mirror commit
    replays as usual. A removal always counts as held. A push removes what a rule
    strips, the vault commit keeps its copy, and the rule may have gone by now, so
    replaying would delete the laptop's file; a real removal passed off this way
    loses nothing, since the file stays here and the next push restores it.

    ``commit`` needn't be in HEAD's history, since the owner may have reset it
    away. :func:`_dropped_from_head` warns when that takes a file off Agnes, so a
    note and a crafted commit can't do it silently.
    """
    if _rev(vault, commit) != commit:
        return False
    meta = commit_meta(vault, rev)
    found = commit_meta(vault, commit)
    if dataclasses.replace(found, sha=meta.sha, tree=meta.tree, message=meta.message) != meta:
        return False
    if meta.message != found.message and not meta.message.startswith(SYNC_MESSAGE_PREFIX):
        return False
    return all(
        ch.path == POLICY_PATH or rules.refused(ch.path) or ch.new is None or _blob_at(vault, commit, ch.path) == ch.new
        for ch in mirror_changes(vault, parent, rev)
    )


def _replay_awaits_push(vault: Path, state: LinkState) -> bool:
    """Whether the newest thing recorded is a replay no sync has finished with.

    A sync that finishes moves ``last_laptop`` past its replays. The span's commits
    may no longer show this one, under a new sha or off the first-parent line, but
    the mirror's tip still has its changes, so they go up as one all the same.
    """
    last = state.pairs[-1] if state.pairs else {}
    return last.get("kind") in REPLAY_KINDS and not _is_ancestor(vault, last["laptop"], state.last_laptop)


def _outside_sync_only(vault: Path, rules: LocalOnlyRules, parent: str, rev: str) -> list[dict[str, str]]:
    """What mirror commit ``rev`` (on ``parent``) wrote that a path rule turns away, as ``replay_one`` reports it."""
    return [
        {"path": ch.path, "mirror_commit": rev}
        for ch in mirror_changes(vault, parent, rev)
        if ch.path != POLICY_PATH and _stays_away(rules, ch) and _reported(rules, ch)
    ]


def _skips_since_last_push(
    vault: Path, rules: LocalOnlyRules, state: LinkState, replayed_to: str
) -> list[dict[str, str]]:
    """Files an earlier sync replayed past, up to ``replayed_to``, outside ``privacy.sync_only`` and still on the tip.

    A sync that skips a file takes it off the tip, so one left there means that
    sync never got to push. Its warning went with it, and the replay that would
    warn again won't run, so the next push would remove the file unannounced.

    Runs on every allowlist sync, so a tip with no such file costs one ``ls-tree``,
    and one with some reads the newest :data:`SKIP_WALK_LIMIT` mirror commits in
    one ``git log``. A file older than that is listed under the tip's commit, which
    holds it just as well.
    """
    base = next((p["mirror"] for p in reversed(state.pairs) if p.get("kind") not in REPLAY_KINDS), None)
    if base is None:
        return []
    on_tip = {e.path: e for e in ls_tree(vault, state.last_mirror) if rules.turned_away(e.path)}
    if not on_tip or not _is_ancestor(vault, base, replayed_to):
        return []
    at_head = {e.path: e for e in ls_tree(vault, _head(vault))}
    span = f"{base}..{replayed_to}"
    skipped: list[dict[str, str]] = []
    seen: set[str] = set()
    for rev, ch in _log_changes(vault, "--reverse", f"--max-count={SKIP_WALK_LIMIT}", span):
        if ch.new is not None and ch.path in on_tip:
            seen.add(ch.path)
            if at_head.get(ch.path) != ch.new:
                skipped.append({"path": ch.path, "mirror_commit": rev})
    unseen = sorted(on_tip.keys() - seen)
    if unseen and int(git(vault, "rev-list", "--count", "--first-parent", span).stdout) > SKIP_WALK_LIMIT:
        skipped[:0] = [
            {"path": rel, "mirror_commit": state.last_mirror} for rel in unseen if at_head.get(rel) != on_tip[rel]
        ]
    return skipped


def _not_in_head(vault: Path, commits: Sequence[str]) -> set[str]:
    """Those of ``commits`` that HEAD doesn't reach, including any git has since pruned."""
    if not commits:
        return set()
    lines = git(vault, "cat-file", "--batch-check", input="".join(f"{c}\n" for c in commits)).stdout.splitlines()
    present = [c for c, ln in zip(commits, lines, strict=True) if ln.split()[1] == "commit"]
    unreached = git(vault, "rev-list", "--stdin", input="".join(f"{c}\n" for c in present) + "^HEAD\n").stdout.split()
    return (set(commits) - set(present)) | (set(commits) & set(unreached))


def _dropped_from_head(vault: Path, rules: LocalOnlyRules, state: LinkState, new_tip: str) -> list[dict[str, str]]:
    """What a push to ``new_tip`` takes off Agnes's tip because the commit that brought it here was rewritten away.

    ``last_mirror`` is already past that commit, so nothing brings the file back:
    a ``git reset`` over a replay leaves it on neither side, in Agnes's history
    alone. A path counts when the tip still has what the newest of those mirror
    commits wrote and HEAD is back to a version one of them replaced, so a reset
    over several commits on one file counts too. A rewrite that kept the content,
    or an edit since, isn't this, except for a push read back from the pending
    note: only the note says it came from a commit that's gone, so any change to
    what it wrote counts. A sync that changes no file costs one diff.
    """
    changed = {ch.path for ch in mirror_changes(vault, state.last_mirror, new_tip)} - {POLICY_PATH}
    if not changed:
        return []
    came_here = {p["laptop"]: p["mirror"] for p in state.pairs if p.get("kind") in REPLAY_KINDS | RECOVERED_KINDS}
    gone = _not_in_head(vault, list(came_here))
    mirrors = [m for c, m in came_here.items() if c in gone]
    if not mirrors:
        return []
    claimed = {p["mirror"] for p in state.pairs if p.get("kind") == RECOVERED_PUSH_KIND}
    on_tip = {e.path: e for e in ls_tree(vault, state.last_mirror)}
    at_head = {e.path: e for e in ls_tree(vault, _head(vault))}
    newest: dict[str, tuple[str, TreeEntry | None]] = {}
    replaced: dict[str, list[TreeEntry | None]] = {}
    # In the order the state recorded them, oldest first, so the last one for a path is its newest.
    for rev, ch in _log_changes(vault, "--no-walk=unsorted", "--stdin", input="".join(f"{m}\n" for m in mirrors)):
        if ch.path in changed and not rules.refused(ch.path):
            newest[ch.path] = (rev, ch.new)
            replaced.setdefault(ch.path, []).append(ch.old)
    return [
        {"path": rel, "mirror_commit": rev}
        for rel, (rev, written) in sorted(newest.items())
        if written is not None and on_tip.get(rel) == written and (rev in claimed or at_head.get(rel) in replaced[rel])
    ]


def host_only_moves(
    vault: Path, rules: LocalOnlyRules, host_entries: Sequence[str], spans: Iterable[tuple[str, str]]
) -> list[str]:
    """New paths of files moved, in ``spans`` (``(old, new)`` revisions), out of a path on Agnes's list.

    Only moves to a path that uploads count. Git pairs the paths as the commit
    hook does (a rename, or a delete and an add of similar content in one span).
    """
    out: dict[str, None] = {}
    for old, new in spans:
        raw = git(vault, "diff-tree", "-r", "-z", "-M", "--no-commit-id", "--name-status", old, new).stdout
        fields = raw.split("\0")
        i = 0
        while i < len(fields) - 1:
            status = fields[i]
            if status.startswith(("R", "C")):
                src, dst = fields[i + 1], fields[i + 2]
                i += 3
                if status.startswith("R") and _on_host_list(src, host_entries) and not rules.refused(dst):
                    out[dst] = None
            else:
                i += 2
    return list(out)


def _on_host_list(rel: str, host_entries: Sequence[str]) -> bool:
    f = fold(rel)
    return any(_host_matches(f, e) for e in host_entries)


def _keeper(kind: HostKind) -> str:
    return kind.name if kind.guards_labels else "this link"


def host_moves_gate(
    vault: Path, state: LinkState, rules: LocalOnlyRules, host_only: Sequence[str], confirmed: Sequence[str]
) -> None:
    """Refuse a sync whose commits move a file out of a path only Agnes keeps local-only (#596).

    The commit hook judges a run's moves by a cached copy of the list, which may
    be missing or stale; this is the one place with Agnes's current list.
    ``host_only`` leaves out the entries the vault's own policy put there, which
    #562 already guards (the owner may move out of those). Only this call's
    ``--confirm-sync`` paths are allowed, each once: a span is checked only
    until a sync gets past it.
    """
    if not host_only:
        return
    head = _head(vault)
    if _is_ancestor(vault, state.last_laptop, head):
        replayed = {p["laptop"] for p in state.pairs if p.get("kind") == "replay"}
        revs = git(vault, "rev-list", "--first-parent", f"{state.last_laptop}..{head}").stdout.split()
        spans = [(f"{c}^", c) for c in revs if c not in replayed and _rev(vault, f"{c}^") is not None]
    else:
        # History rewritten: compare HEAD with the newest synced commit this vault still has.
        known = [
            state.last_laptop,
            *(p["laptop"] for p in reversed(state.pairs) if p.get("kind") not in RECOVERED_KINDS),
        ]
        base = next((c for c in known if _rev(vault, c) is not None), None)
        if base is None:
            raise RepoSyncError(
                "local_only_move_unchecked",
                "refused: no commit this vault last synced is in its history any more, so a file moved out of a "
                f"path {_keeper(rules.kind)} keeps local-only can't be found. Run scoutctl repo unlink, then "
                "scoutctl repo link --replace-remote",
            )
        spans = [(base, head)]
    if unconfirmed := [p for p in host_only_moves(vault, rules, host_only, spans) if p not in set(confirmed)]:
        raise RepoSyncError(
            "local_only_move",
            f"refused: a commit since the last sync moves a file out of a path {_keeper(rules.kind)} keeps "
            f"local-only, so it would upload from {', '.join(unconfirmed)}. If it should, run scoutctl repo sync "
            "--confirm-sync <path>; if not, add the path to privacy.local_only_add in scout-config.yaml, then sync "
            "again",
            {"paths": unconfirmed},
        )


def _broken(policy: Policy) -> bool:
    """A commit whose config can't be trusted: it goes up squashed, under HEAD's policy, never its own."""
    return "privacy-overlay-unreadable" in policy.warnings or SYNC_ONLY_INVALID in policy.warnings


def _uncommitted_privacy_edit(builder: MirrorBuilder, head: str, live: Policy) -> bool:
    """Whether ``scout-config.yaml``'s privacy settings differ from HEAD's, so the stricter of the two is in force.

    The order of ``local_only`` means nothing, so a reorder alone is no difference.
    """
    committed = builder.committed_policy(head)
    if committed is None or set(committed.local_only) != set(live.local_only):
        return committed is not None
    return dataclasses.replace(committed, local_only=live.local_only) != live


def _uncommitted_sharing(committed: Policy | None, live: Policy) -> bool:
    """Whether the live folder shares differ from the committed ones. Their order counts: the first match decides."""
    return committed is not None and (
        committed.federation_defaults != live.federation_defaults
        or committed.federation_enabled != live.federation_enabled
    )


def sharing_gate(vault: Path, live: Policy) -> None:
    """Refuse a link or sync while ``scout-config.yaml``'s sharing settings differ from HEAD's.

    Agnes applies one policy document, and no merge of two share lists is safe:
    first match decides, so keeping the common entries opens what a dropped entry
    carved out, and keeping none withdraws every share. So the owner commits first.
    Read before the lease, any fetch or any replay, so nothing has moved.
    """
    blobs = BlobReader(vault)
    try:
        committed = _committed_policy(vault, _head(vault), blobs)
    finally:
        blobs.close()
    if _uncommitted_sharing(committed, live):
        raise RepoSyncError(
            "sharing_uncommitted",
            "refused: scout-config.yaml has uncommitted sharing changes, and Agnes applies what is committed. Run "
            f"git -C {shlex.quote(str(vault))} commit scout-config.yaml -m 'privacy: update shares', then try again. "
            "Nothing was pushed",
        )


def _committed_sync_only(vault: Path, since: str | None) -> tuple[str, ...] | None:
    """A ``sync_only`` list still committed here, or None.

    Looks at HEAD's config, then at the last synced commit ``since``, then at
    every commit after it. An uncommitted removal, or one committed after the
    last sync, is no owner step, so the list stays in force. That also covers a
    link state edited by hand to drop its pin. A lift through
    :func:`accept_sync_only` first needs the removal committed and synced. Read
    before anything reaches the host. A commit whose config can't be trusted is
    skipped.
    """
    head = _head(vault)
    revs = [head]
    if since is not None and _rev(vault, since) is not None:
        revs.append(since)
        if _is_ancestor(vault, since, head):
            revs += git(vault, "rev-list", "--reverse", "--first-parent", f"{since}..{head}").stdout.split()
    blobs = BlobReader(vault)
    try:
        for rev in dict.fromkeys(revs):
            p = policy_at(vault, rev, blobs)
            if p.sync_only is not None and not _broken(p):
                return p.sync_only
    finally:
        blobs.close()
    return None


def _arm_sync_only(vault: Path, state: LinkState, entries: Sequence[str], result: Result) -> None:
    """Pin an allowlist the link didn't have. Narrowing needs no owner step; lifting it does."""
    state.sync_only = list(entries)
    save_state(vault, state)
    result.notes.append(f"privacy.sync_only is now pinned for this link. {SYNC_ONLY_HISTORY_NOTE}")


def _listed_files(files: Sequence[Mapping[str, str]]) -> str:
    shown = [f"  {s['path']} (git show {s['mirror_commit'][:12]}:{s['path']})" for s in files[:REPLAY_SKIPPED_SHOWN]]
    more = len(files) - len(shown)
    if more:
        shown.append(f"  and {more} more (--json lists them)")
    return "\n".join(shown)


def _replay_skipped_note(skipped: Sequence[Mapping[str, str]], kind: HostKind = AGNES) -> str:
    n = len(skipped)
    if not kind.guards_labels:
        return (
            f"warning: {count(n, 'file')} written on {kind.name} can't come home (local-only here, a private note's "
            f"path, a link, or one of Scout's own settings), so this sync removes {agree(n, 'it', 'them')} from its "
            "current files. Each one is still in the repository's history; to keep one, copy it into the vault:\n"
            + _listed_files(skipped)
        )
    they, them = ("it wasn't", "it") if n == 1 else ("they weren't", "them")
    return (
        f"warning: {count(n, 'file')} written in Agnes {are(n)} outside privacy.sync_only, so {they} copied to "
        f"this computer and this sync removes {them} from Agnes's current files. Each one is still in the "
        "repository's "
        "history; to keep one, copy it into the vault:\n" + _listed_files(skipped)
    )


def _dropped_note(dropped: Sequence[Mapping[str, str]], kind: HostKind = AGNES) -> str:
    n = len(dropped)
    return (
        f"warning: {count(n, 'file')} came from commits this vault's history no longer has (a git reset or "
        f"rebase?), so this computer no longer has {agree(n, 'this version', 'these versions')} and this sync "
        f"removes or replaces {agree(n, 'it', 'them')} in {kind.name}'s "
        "current files. Each one is still in the repository's history; to keep one, copy it into the vault:\n"
        + _listed_files(dropped)
    )


def accept_sync_only(vault: Path, *, env: Mapping[str, str] | None = None) -> Result:
    """Make the link's pinned allowlist what ``scout-config.yaml`` says now: the one way to widen or lift it.

    Refused from a scheduled run. Lifting also waits until no unsynced commit
    still holds the key, because the next sync would pin it again.
    """
    env = os.environ if env is None else env
    vault = vault.resolve()
    headless_gate(env, "Changing what uploads")
    state = load_state(vault)
    if state is None:
        raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
    policy = load_policy(vault)
    overlay_gate(policy, vault)
    result = Result(action="sync-only")
    if policy.sync_only is not None:
        state.sync_only = list(policy.sync_only)
        result.notes.append(f"pinned privacy.sync_only: {count(len(policy.sync_only), 'entry', 'entries')}")
    elif state.sync_only is None:
        result.notes.append("no privacy.sync_only is set, and none is pinned; nothing to do")
        return result
    else:
        if _committed_sync_only(vault, state.last_laptop) is not None:
            raise RepoSyncError(
                "sync_only_pending",
                "refused: HEAD or an unsynced commit still has privacy.sync_only, and the next sync would pin it "
                "again. Commit its removal, run scoutctl repo sync, then lift it",
            )
        state.sync_only = None
        result.notes.append(
            "lifted privacy.sync_only: the next scoutctl repo sync uploads the whole vault minus Local-Only Paths. "
            "scoutctl repo preview lists what that is"
        )
    save_state(vault, state)
    return result


def accept_local_only(vault: Path, *, env: Mapping[str, str] | None = None) -> Result:
    """Make a plain git link's Local-Only list what ``scout-config.yaml`` says now: the one way to shorten it.

    Agnes keeps that list itself, and there the owner edits it in Agnes. The committed config counts too, so a
    removal is committed first. Refused from a scheduled run.
    """
    env = os.environ if env is None else env
    vault = vault.resolve()
    headless_gate(env, "Changing what uploads")
    state = load_state(vault)
    if state is None:
        raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
    if state.git is None:
        raise RepoSyncError("wrong_host", "refused: Agnes keeps this vault's Local-Only list; edit it in Agnes")
    policy = load_policy(vault)
    overlay_gate(policy, vault)
    blobs = BlobReader(vault)
    try:
        committed = _committed_policy(vault, _head(vault), blobs)
    finally:
        blobs.close()
    scope = LocalOnlyRules.build([policy], (), pinned=state.sync_only)
    live = _host_entries_for(policy, scope)
    unlifted = [e for e in _host_entries_for(committed, scope) if e not in live] if committed is not None else []
    keep = [*live, *unlifted]
    old = [str(e) for e in state.git.get("local_only") or ()]
    state.git = {**state.git, "local_only": list(dict.fromkeys(keep))}
    save_state(vault, state)
    gone = [e for e in old if e not in keep]
    result = Result(action="local-only")
    if unlifted:
        result.notes.append(
            f"HEAD's scout-config.yaml still keeps {', '.join(unlifted)} local-only: commit the change, then run "
            "this again"
        )
    result.notes.append(
        f"{count(len(gone), 'path')} no longer {agree(len(gone), 'stays', 'stay')} home for this link: "
        f"{', '.join(gone)}. scoutctl repo preview lists what uploads next"
        if gone
        else "this link's Local-Only list already matches scout-config.yaml; nothing to do"
    )
    return result


# ----- preview ---------------------------------------------------------------------------------------


@dataclass
class Preview:
    """What a link or the next full push would upload from HEAD, worked out without touching Agnes."""

    head: str
    sync_only: list[str] | None
    config_sync_only: list[str] | None
    paths: list[str]
    by_folder: dict[str, int]
    kept: int
    private: int
    host_local_only_paths: list[str]
    trading_unconfirmed: list[str]
    uncommitted_sharing: bool = False
    withheld: int = 0  # of `kept`, files a git remote never gets for what they are: private notes, mostly
    host: str = AGNES.name

    @property
    def total(self) -> int:
        return sum(self.by_folder.values())  # `paths` may leave out what the reader can't see

    def to_json(self, *, with_paths: bool) -> dict[str, Any]:
        out = {**dataclasses.asdict(self), "total": self.total}
        if not with_paths:
            del out["paths"]
        return out

    def _plain_git(self) -> bool:
        return self.host == PLAIN_GIT.name

    def lines(self) -> list[str]:
        uploads = count(self.total, "file")
        out = [f"From HEAD {self.head[:12]}, this uploads {uploads} and keeps {self.kept} on this computer."]
        if self._plain_git():
            out.append(
                f"{count(self.withheld, 'private note')} {are(self.withheld)} among those kept: nothing on a git "
                "remote keeps a note from whoever can read the repository. A note that uploads and mentions a "
                "private one goes up with the mention."
            )
        if self.sync_only is None and self._plain_git():
            out.append("There is no privacy.sync_only, so everything that may leave this computer uploads.")
        elif self.sync_only is None:
            out.append("There is no privacy.sync_only, so the whole vault uploads minus Local-Only Paths.")
        else:
            out.append(f"Only these are allowed (privacy.sync_only): {', '.join(self.sync_only) or '(nothing)'}")
        if self.sync_only is not None and self.config_sync_only is None:
            out.append("scout-config.yaml has no privacy.sync_only; the list above is the one pinned for this link.")
        elif self.config_sync_only is not None and set(self.config_sync_only) != set(self.sync_only or ()):
            out.append(
                f"scout-config.yaml lists {', '.join(self.config_sync_only) or '(nothing)'}; a file must be on both "
                "lists until you run scoutctl repo sync-only --accept."
            )
        out.append("By folder:")
        out += [f"  {folder}: {files}" for folder, files in sorted(self.by_folder.items())]
        if self.private:
            out.append(
                f"{count(self.private, 'private note')} {are(self.private)} among them. "
                f"Agnes keeps {agree(self.private, 'it', 'them')} from other readers, but whoever "
                "runs the server can read what is pushed."
            )
        if "scout-config.yaml" in self.paths:
            out.append("scout-config.yaml is among them, so the server sees its whole privacy: block, names included.")
        if self.host_local_only_paths and not self._plain_git():
            out.append("Agnes is told these Local-Only Paths: " + ", ".join(self.host_local_only_paths))
        if self.trading_unconfirmed:
            out.append("Link or sync will ask about these trading-looking paths first:")
            out += [f"  {p}" for p in self.trading_unconfirmed]
        if self.uncommitted_sharing and not self._plain_git():
            out.append(
                "scout-config.yaml has uncommitted sharing changes, so link and sync refuse until you commit it."
            )
        if not self._plain_git():
            out.append("Agnes's own Local-Only list can keep more home. Nothing was sent; only committed files count.")
        else:
            out.append("Nothing was sent; only committed files count.")
        return out


def preview(vault: Path, *, depth: int = 2, reader: str = "owner", kind: HostKind | None = None) -> Preview:
    """Read-only: no network, no token, nothing written to the vault or its object store.

    For the host the vault is linked to, or ``kind`` before it is (default: Agnes).

    An agent's note the owner hasn't accepted, in HEAD or on disk, is counted but not named for a ``reader`` who
    can't see it, and neither is a folder it is in.
    """
    vault = vault.resolve()
    state = load_state(vault)
    policy = load_policy(vault)
    overlay_gate(policy, vault)
    head = _head(vault)
    if state is not None:
        pinned = state.sync_only if state.sync_only is not None else _committed_sync_only(vault, state.last_laptop)
    else:
        pinned = policy.sync_only if policy.sync_only is not None else _committed_sync_only(vault, None)
    kind = state.kind if state is not None else kind or AGNES
    kept_by_link = tuple((state.git or {}).get("local_only") or ()) if state is not None else ()
    rules = rules_for(vault, policy, kept_by_link, pinned=pinned, kind=kind)
    builder = MirrorBuilder(vault, rules, _host_entries_for(policy, rules))
    try:
        plan = builder.plan(head, builder.recorded_policy(head, policy))
        uncommitted_sharing = _uncommitted_sharing(builder.committed_policy(head), policy)
    finally:
        builder.close()
    uploaded = sorted([*(e.path for e in plan.kept), POLICY_PATH])
    hidden = {lb.path for lb in plan.labels if lb.unaccepted and not visible_to(lb, reader, policy)}
    hidden |= unaccepted_paths(vault, reader, policy)
    by_folder: dict[str, int] = {}
    for rel in uploaded:
        levels = min(depth, 2) if rel in hidden else depth  # two: knowledge-base/from-agents
        folder = "/".join(rel.split("/")[:-1][: max(levels, 1)]) or "."
        by_folder[folder] = by_folder.get(folder, 0) + 1
    confirmed = state.confirmed_sync if state is not None else ()
    return Preview(
        head=head,
        sync_only=None if pinned is None else list(pinned),
        config_sync_only=None if policy.sync_only is None else list(policy.sync_only),
        paths=[rel for rel in uploaded if rel not in hidden],
        by_folder=by_folder,
        kept=plan.stripped,
        private=sum(1 for label in plan.labels if label.visibility == "private"),
        host_local_only_paths=builder.host_entries,
        trading_unconfirmed=[
            p
            for p in trading_candidates(vault, rules)
            if p not in set(confirmed) and (reader == "owner" or not under_from_agents(p))
        ],
        uncommitted_sharing=uncommitted_sharing,
        withheld=plan.withheld,
        host=kind.name,
    )


def sync_scope(vault: Path, policy: Policy) -> LocalOnlyRules:
    """The allowlist alone, for commands that decide what can reach Agnes. No allowlist: nothing is outside it."""
    try:
        state = load_state(vault)
    except RepoSyncError:
        state = None  # sync refuses this state, so nothing uploads; the live config still narrows
    return LocalOnlyRules.build([policy], (), pinned=state.sync_only if state is not None else None)


# ----- unlink ----------------------------------------------------------------------------------------


def unlink(
    vault: Path, host: Host | None, *, delete_remote: bool = False, env: Mapping[str, str] | None = None
) -> Result:
    env = os.environ if env is None else env
    vault = vault.resolve()
    headless_gate(env, "Unlinking a vault")
    result = Result(action="unlink")
    try:
        state = load_state(vault)
    except RepoSyncError:  # unlinking is how a state that can't be read is mended
        state = None
    kind = state.kind if state is not None else AGNES
    if delete_remote:
        if host is None:
            raise RepoSyncError("token_missing", "refused: no Agnes token to delete the repository with")
        host.delete()
        result.notes.append("deleted the Personal Knowledge Repository on Agnes")
    for ref in (MIRROR_REF, REMOTE_REF):
        git(vault, "update-ref", "-d", ref, check=False)
    state_path(vault).unlink(missing_ok=True)
    host_cache_path(vault).unlink(missing_ok=True)
    pending_path(vault).unlink(missing_ok=True)
    token_path(vault).unlink(missing_ok=True)
    if not kind.guards_labels:
        result.notes.append("the git remote is kept, with everything pushed to it; delete it where it is hosted")
    elif not delete_remote:
        result.notes.append("the repository on Agnes is kept; delete it with --delete-remote or in Agnes")
    result.notes.append("OTLP content export stays off for this vault (.claude/settings.json)")
    return result
