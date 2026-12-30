"""Delegate mirrors (#550 V2): a filtered copy of the vault for one ``delegate:<id>``, pushed to a private remote.

Spec: ``docs/superpowers/specs/2026-10-31-vault-access-for-agents-design.md``
§4.1 (what a delegate sees), §4.4 (line redaction), §6 (the mirror).

A delegate is an agent the owner runs off the laptop (a personal Grok Bot, a
Claude Duet session). It gets a git clone of its own mirror and runs
``scoutctl`` there as ``SCOUT_READER=delegate:<id>``. The mirror is the
boundary: what isn't in it, the agent can't read, whatever tools it has.

**What a mirror commit holds.** The vault's ``HEAD`` tree, keeping a file only
when :func:`scout.kb.privacy.visible_to` shows it to this delegate (the V1
rules: never a local-only path, the phone inbox, a #553 provenance note or a
note whose frontmatter can't be read; a private note only with
``include_private``), and only when it isn't a secret carrier or outside
``privacy.sync_only`` (unless the delegate is set to ``ignore_sync_only: true``
or ``profile: owner``, in both the live and the committed config). A delegate's
``never`` globs keep their files out like any hidden file. ``profile: owner``
never brings a local-only path into a mirror: the owner's own agent reads those
only live, from ``scoutctl mcp serve`` on the laptop. Then every kept file is checked against the files this
delegate can't see (:class:`Scanner`): ``kb check-outbound``'s matchers
(:mod:`scout.kb.outbound`: names, aliases and titles, wikilinks, the citing
form of a shared note, quotes of notes shared with the owner), plus a hidden
note's vault path, written out or as a markdown link. Text is compared NFKC
case-folded.

- A file whose **path** names a hidden note is left out.
- A markdown file loses the lines that hit. A hit inside the frontmatter takes
  its whole list item or top-level key with it, so the YAML stays whole. If the
  frontmatter then doesn't parse, or the file's label changes, the file is left
  out.
- ``.txt``, ``.csv``, ``.tsv`` and ``.jsonl`` files lose the lines that hit; any
  other text file that hits is left out whole.
- Any file that decodes as UTF-8 is text and is scanned, whatever its
  extension. Of the rest (:func:`binary_verdict`):

  - an Office or OpenDocument file (``.docx``/``.xlsx``/``.pptx``, their
    macro-enabled and template forms, ``.odt``/``.ods``/``.odp``/``.odg``) is
    opened as the zip of XML it is and its text scanned
    (:mod:`scout.delegate_containers`: body, headers, footers, comments and
    their authors, shared strings, slides and notes, ``docProps`` metadata,
    custom XML). It can't be redacted, so it is kept whole or left out whole:
    left out when any of its text names a hidden file (even under
    ``allow_unscanned``, and even when it is also refused for something
    else), or when it can't be vouched for (too large or a zip bomb,
    encrypted, corrupt, holding macros, a nested archive or embedded object,
    or bytes outside its parts);
  - images, sound, video and PDFs (:data:`BINARY_TYPES`) are kept on their
    label alone: a PDF's text isn't read. One whose bytes are an archive or
    an Office file (a ``.docx`` renamed ``scan.png``) is left out as
    ``mislabeled``;
  - archives (``.zip``, ``.gz``, ``.tar``, ``.7z``, ``.rar``…), old binary
    Office files (``.doc``/``.xls``/``.ppt``) and anything else that isn't
    text are left out.

  ``privacy.delegates.<id>.allow_unscanned: [<glob>…]`` lets the owner ship
  such a file anyway, on its label alone: one the scanner can't read, never one
  whose text names a hidden file. A glob counts only when both the live
  ``scout-config.yaml`` and its committed version list it. Every file that
  isn't text and is left out is listed, with why, in the sync's and the
  preview's notes (``left_out_files`` in ``--json``); the mirror itself holds
  only counts.
- ``scout-config.yaml`` is rebuilt from an allowlist (:func:`mirror_config`),
  never copied: it holds only what an engine in the clone reads (``delegate
  init``, the ``kb`` commands, ``pre-session data``), so the owner's
  connectors, tokens, addresses and every other setting stay home, at every
  level. ``privacy`` keeps only the keys and fields a delegate's labels read,
  each in its canonical form (:func:`scout.kb.privacy.overlay_for_mirror`),
  and of their path entries only those that match a mirrored file, so no
  local-only or hidden folder is named. ``sync_only`` never goes: it is an
  upload allowlist no label depends on. ``surfaces`` and the ``federation*``
  keys never go either: no delegate's label or read depends on them (surfaces
  class the laptop's outbound checks, federation is for ``agent:*`` readers),
  and they name chat ids and email addresses. ``delegates`` lists only this
  delegate. ``user`` keeps ``timezone`` (a real zone), ``name`` and
  ``display_name``; ``kb_structure`` keeps ``projects_dir`` and
  ``skip_projects`` when they point at mirrored folders. A string that names a
  hidden note is dropped. It is the one file ``privacy.sync_only`` can't keep home, since
  the clone needs it to show the delegate anything (as ``repo_sync``'s policy
  file is for Agnes); when the allowlist doesn't list it, the mirror's copy
  holds the ``privacy`` block alone. Its path is Scout's own fixed name, so it
  is never taken as naming a hidden note (one titled "Scout", say).
- A symlink is kept only when it points at a folder in the mirror, checked
  after every other file is settled.

A file stays only when the policy the clone will compute from that config gives
it the same label. ``.scout-state/privacy-policy.json`` holds that policy and
every file's label; ``.scout-state/delegate-mirror.json`` holds counts (files
kept, files withheld, lines removed per file), never removed text.

What the matchers can't see: a note whose name is short (under 4 characters)
or one ordinary word is matched only by its wikilinks and its path, as for
``kb check-outbound``; prose that names it otherwise stays. A hidden file's path
counts as naming it, matched exactly (``-`` and ``_`` are not folded together):
in a folder, as written (``Clients/Acme``); at the vault root, only by its full
name with its extension (``health.md``). A root name with no extension
(``knowledge_base``) and a hidden symlink are matched only by an exact link.
A sync that leaves out most of the files the delegate may see says so.

**History.** One mirror commit per sync that changes the tree, with a fixed
identity and a generic message: a vault commit's subject never goes up. The
laptop is the only writer. A push is a compare-and-swap on the remote's
``main`` (``--force-with-lease``), so a remote that moved is refused
(``mirror_diverged``) and nothing is ever replayed into the vault. The commit
about to go up is recorded first, so a sync that dies after the push adopts it
next time. Before every push the new tree is checked again from scratch
(:func:`check_tree`), against what ``HEAD`` shows the delegate, recomputed.
Link, sync and unlink take a lock on the state.

A file that turns private leaves the mirror's ``HEAD`` but stays in its history
(spec §6.3): ``scoutctl delegate link <id> --remote <url> --replace-remote``
starts the mirror over with one commit.

**Remotes.** A GitHub repository that ``gh api`` reports as ``private`` (not
``internal``), owned by a user, not an organisation, with no collaborator but
its owner; asked at link and before every push, and if it can't be asked,
nothing is pushed. Or a local path outside the vault. Anything else is refused,
and so is a remote that a ``url.*.insteadOf`` or ``pushInsteadOf`` rewrites,
so ``gh`` and ``git`` see the same repository. ``link --create-repo owner/name``
makes the private repository with ``gh``, only under the owner's own GitHub
user. The laptop pushes with git's own credentials, or with a narrow token the
owner stores with ``delegate push-token`` (contents read/write on the mirror
repositories only), passed to git in its environment, never its argv.

**The agent's key** (V2b, spec §6.4): ``delegate key <id>`` makes an ed25519
key pair, adds the public half to the mirror repository as a read-only deploy
key (refused if GitHub doesn't record it read-only), and keeps the private half
in ``~/.scout-secrets/delegate-mirrors/`` for the owner to put in the agent's
secret store. ``--rotate`` replaces it, ``--revoke`` deletes it, and ``unlink``
revokes it too.

**State.** ``.scout-state/delegate-mirrors.json`` (gitignored) holds every link,
keyed by delegate id. Mirror commits live in the vault's object store under
``refs/scout-delegate/<id>``. The Agnes link (:mod:`scout.repo_sync`) has its
own state and refs, and nothing here changes it.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import fcntl
import functools
import hashlib
import hmac
import json
import os
import posixpath
import re
import shutil
import stat
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote

import yaml

import scout
from scout import delegate_containers as containers
from scout import delegate_media, events, paths, safe_write
from scout.kb.lint_config import any_match, covers
from scout.kb.outbound import (
    _AFTER,
    _BEFORE,
    PrivateNote,
    PrivateTerms,
    find_mentions,
    note_from_text,
    terms_of,
    with_shared,
)
from scout.kb.privacy import (
    CLASSIFIER_VERSION,
    HEAD_BYTES,
    DelegateRule,
    Label,
    NoteFacts,
    Policy,
    classifier_block,
    decode_head,
    is_delegate_id,
    label_from_facts,
    load_frontmatter_yaml,
    load_policy,
    load_yaml,
    note_facts,
    overlay_for_mirror,
    policy_from_config_text,
    policy_from_overlay,
    visible_to,
)
from scout.plural import agree, are, count, noun, were
from scout.repo_sync import (
    POLICY_PATH,
    SYMLINK_MODE,
    BlobReader,
    LocalOnlyRules,
    RepoSyncError,
    TreeEntry,
    _blob_at,
    _broken,
    _rev,
    _stricter_policy,
    _write_tree,
    fold,
    git,
    headless_gate,
    ls_tree,
    migration_gate,
    overlay_gate,
    trading_candidates,
    widening_guard_gate,
)

SCHEMA_VERSION = 1
STATE_REL = ".scout-state/delegate-mirrors.json"
LOCK_REL = ".scout-state/delegate-mirrors.lock"
TICK_REL = ".scout-state/delegate-sync.tick"  # when the schedule tick last started a sync (its mtime)
SCAN_DIR = ".scout-state/delegate-scan"  # per delegate: what each file's scan gave, under one fingerprint
SYNC_INTERVAL = timedelta(minutes=15)
MANIFEST_PATH = ".scout-state/delegate-mirror.json"
REF_PREFIX = "refs/scout-delegate/"
REMOTE_BRANCH = "refs/heads/main"
MESSAGE = "Scout delegate mirror: sync\n"
IDENTITY = {
    "GIT_AUTHOR_NAME": "Scout",
    "GIT_AUTHOR_EMAIL": "scout@localhost",
    "GIT_COMMITTER_NAME": "Scout",
    "GIT_COMMITTER_EMAIL": "scout@localhost",
}
LINE_FILES = (".txt", ".csv", ".tsv", ".jsonl")
# Kept on their label alone: images, sound, video and PDFs can't be scanned as text. Office documents are
# scanned inside (:mod:`scout.delegate_containers`); archives and old binary Office files are left out.
BINARY_TYPES = frozenset(
    {
        ".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".bmp", ".ico", ".tif", ".tiff",
        ".pdf", ".mp3", ".m4a", ".wav", ".mp4", ".mov",
    }
)  # fmt: skip
# Why a file that can't be scanned, or whose container names a hidden note, was left out (Plan.left_out_files).
LEFT_OUT_REASONS = {
    **containers.REASONS,
    "names_hidden": "names a hidden note inside",
    "archive": "an archive",
    "legacy_office": "an old binary Office file",
    "mislabeled": "named as an image, sound, video or PDF, but its bytes aren't one (or hold an archive)",
    "not_text": "not text, and not a type the mirror can scan",
    "broken_metadata": "its metadata can't be read",
}
LEFT_OUT_LISTED = 10  # paths a note names; the JSON result has them all
MAX_PASSES = 6  # removing a line can join a term split across it; re-scan until clean
# Frontmatter keys no delegate is ever served, whatever they name (#1039 §9.2): a filed agent note's
# ``subject:`` may name a note hidden from a delegate now or later. Every delegate copy drops them, through
# redact_lines: the mirror, and the reads :mod:`scout.delegate_view` serves.
DELEGATE_DROPPED_KEYS = frozenset({"subject"})
# The agent's guide (#550 V3): Scout's own instructions at the mirror's root, in place of the vault's. A vault's
# AGENTS.md / CLAUDE.md are for the owner's scheduled runs on the laptop, which write; a delegate only reads.
GUIDE_PATHS = ("AGENTS.md", "CLAUDE.md")
GENERATED = frozenset({POLICY_PATH, MANIFEST_PATH, *GUIDE_PATHS})
# Files agents read as their instructions or settings, at any depth: the vault's are for the owner's runs on the
# laptop, so a mirror leaves them out (the agent gets Scout's guide instead). Compared case-folded.
AGENT_FILES = frozenset(
    {"agents.md", "agent.md", "claude.md", "claude.local.md", "gemini.md", "copilot-instructions.md",
     "conventions.md", ".cursorrules", ".windsurfrules", ".clinerules", ".mcp.json", ".envrc"}
)  # fmt: skip
AGENT_FOLDERS = frozenset(
    {".claude", ".cursor", ".gemini", ".codex", ".windsurf", ".clinerules", ".roo", ".kiro", ".continue",
     ".vscode", ".devcontainer"}
)  # fmt: skip
# At the root only: a mirror pushed to GitHub would run the vault's workflows, and Copilot reads its instructions.
ROOT_AUTOMATION = frozenset({".github"})


def _agent_config(rel: str) -> bool:
    """Whether vault path ``rel`` is an agent's instructions or settings, or the root's GitHub automation."""
    parts = [unicodedata.normalize("NFKC", p).casefold() for p in rel.split("/")]
    return parts[-1] in AGENT_FILES or bool(AGENT_FOLDERS & set(parts[:-1])) or parts[0] in ROOT_AUTOMATION


ENGINE_INSTALL = (
    'uv tool install "scoutctl @ git+https://github.com/Raven-Scout/Scout@stable#subdirectory=plugin/engine"'
)

_GITHUB = re.compile(
    r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)"
    r"(?P<repo>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$"
)
_MD_LINK = re.compile(r"\]\(\s*<?([^)\s>]+)")
_REF_LINK = re.compile(r"^\s*\[[^\]]+\]:\s*<?(\S+?)>?(?:\s|$)")


# ----- state ---------------------------------------------------------------------------------


@dataclass
class DelegateLink:
    """One delegate's mirror on this computer."""

    id: str
    remote: str
    linked_at: str
    account_unshared: bool
    last_mirror: str | None = None
    last_vault: str | None = None
    last_sync: str | None = None
    pending_mirror: str | None = None
    deploy_key_id: int | None = None
    last_attempt: str | None = None
    # The last failed sync, until one succeeds: {"code", "at", "first_at" (since when this code), "head",
    # "inputs" (what the vault looked like then, so an unchanged vault retries on a backoff, not every tick)}.
    last_error: dict[str, str] | None = None
    # Old deploy keys GitHub didn't delete when they were replaced: still live, retried by key, sync and unlink.
    stale_key_ids: list[int] = field(default_factory=list)
    key_file: str | None = None  # where the agent's private key was written (outside the vault)
    checked_fingerprint: str | None = None  # the scan fingerprint check_tree passed last_mirror under
    last_inputs: str | None = None  # the live config and shared-reads ledger at the last good sync (sync_inputs)
    # What the last good link or sync's mirror held, as counts only (COUNT_KEYS), for `delegate status`.
    last_counts: dict[str, int] | None = None

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> DelegateLink:
        return cls(
            id=str(data["id"]),
            remote=str(data["remote"]),
            linked_at=str(data["linked_at"]),
            account_unshared=bool(data.get("account_unshared", False)),
            last_mirror=data.get("last_mirror"),
            last_vault=data.get("last_vault"),
            last_sync=data.get("last_sync"),
            pending_mirror=data.get("pending_mirror"),
            deploy_key_id=data.get("deploy_key_id"),
            last_attempt=data.get("last_attempt"),
            last_error=data.get("last_error"),
            stale_key_ids=[int(k) for k in data.get("stale_key_ids") or []],
            key_file=data.get("key_file"),
            checked_fingerprint=data.get("checked_fingerprint"),
            last_inputs=data.get("last_inputs"),
            last_counts=data.get("last_counts"),
        )


def state_path(vault: Path) -> Path:
    return vault / STATE_REL


STATE_KEY = "state.key"  # in secrets_dir(): signs what Scout writes to .scout-state, so nothing else can forge it


VAULT_SALT = "vault.salt"  # in secrets_dir(): makes each vault's mark (_vault_mark) unguessable from its path


def _state_key(*, create: bool) -> bytes | None:
    """This computer's key for :func:`_sign`, made on first use (0600, in the 0700 secrets folder)."""
    return _secret(STATE_KEY, create=create)


def _vault_mark(vault: Path, *, create: bool = False) -> str:
    """Which vault a mirror is of, as its manifest records it: this computer's salt and the vault's real path.

    A run can read the salt but can't move the vault, so it can't make one vault's
    mark match another's; a delegate can't confirm a guessed path without the salt.
    A vault that moves gets a new mark: its mirrors are re-linked with --replace-remote.

    Only a build that will push makes the salt (``create=True``, in
    :func:`_build_and_push`); everything else reads it, so a preview writes
    nothing. No salt yet means no mark yet: ``""``, which no manifest matches.
    """
    salt = _secret(VAULT_SALT, create=create)
    if salt is None:
        return ""
    return hashlib.sha256(salt + b"\0" + str(vault.resolve()).encode("utf-8")).hexdigest()[:32]


def _secret(name: str, *, create: bool) -> bytes | None:
    """A random 32-byte secret in the secrets folder, made on first use (0600, O_EXCL)."""
    path = secrets_dir() / name
    try:
        return bytes.fromhex(path.read_text(encoding="utf-8").strip())
    except FileNotFoundError:
        if not create:
            return None
    except (OSError, ValueError):
        return None
    _private_dir()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another process made it first
        return _secret(name, create=False)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(os.urandom(32).hex() + "\n")
    return _secret(name, create=False)


def _sign(key: bytes, kind: str, doc: Mapping[str, Any]) -> str:
    body = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hmac.new(key, kind.encode("utf-8") + b"\0" + body, hashlib.sha256).hexdigest()


def _verified(kind: str, data: Any) -> dict[str, Any] | None:
    """``data`` without its signature when this computer's Scout signed it as ``kind``, else None.

    The link state and the scan memo live in the vault's ``.scout-state``, where a
    run, a replayed commit or a hand edit can write. What the build trusts in them
    (the last mirror and the fingerprint it passed under, the remote, the key file)
    counts only when the signature, made with a key outside the vault, matches.
    """
    if not isinstance(data, dict) or not isinstance(data.get("mac"), str):
        return None
    key = _state_key(create=False)
    body = {k: v for k, v in data.items() if k != "mac"}
    if key is None or not hmac.compare_digest(data["mac"], _sign(key, kind, body)):
        return None
    return body


def load_links(vault: Path) -> dict[str, DelegateLink]:
    path = state_path(vault)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        body = _verified("links", data)
    except (OSError, ValueError, RecursionError) as e:  # RecursionError: nested deeper than json parses
        raise RepoSyncError("state_unreadable", f"refused: {STATE_REL} can't be read ({e}); fix or delete it") from e
    if body is None:
        raise RepoSyncError(
            "state_unverified",
            f"refused: {STATE_REL} wasn't written by Scout on this computer (its signature doesn't match), so "
            "nothing in it is trusted; check each link and sign it again with: scoutctl delegate trust-state",
        )
    try:
        return {k: DelegateLink.from_json(v) for k, v in body["links"].items()}
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise RepoSyncError("state_unreadable", f"refused: {STATE_REL} can't be read ({e}); fix or delete it") from e


def save_links(vault: Path, links: Mapping[str, DelegateLink]) -> None:
    path = state_path(vault)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = _state_key(create=True)
    assert key is not None
    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "links": {k: v.to_json() for k, v in sorted(links.items())},
    }
    doc["mac"] = _sign(key, "links", doc)
    # Never a fixed temp name: a run could have put a symlink there, and a plain write would follow it.
    safe_write.atomic_write_text(path, json.dumps(doc, indent=2, sort_keys=True) + "\n")


@contextlib.contextmanager
def locked(vault: Path) -> Iterator[None]:
    """Hold the delegate-mirror lock, or refuse (``busy``) while another link, sync or unlink holds it."""
    path = vault / LOCK_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fh = safe_write.open_lock(path, on_unsafe=_on_unsafe(vault))
    except safe_write.UnsafeFileError as e:  # replacing it failed: a folder there, or a link put straight back
        raise RepoSyncError("state_unsafe", f"refused: {LOCK_REL} isn't a plain file ({e.strerror})") from e
    with fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise RepoSyncError("busy", "refused: another delegate link, sync or unlink is running") from e
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _on_unsafe(vault: Path) -> safe_write.OnUnsafe:
    """A link a run put at the mirror lock or tick file is removed and made again, never followed, and recorded:
    refusing would stop every mirror sync."""
    return events.unsafe_file_recorder(
        paths.logs_dir(vault), kind="delegate_mirror.unsafe_file_replaced", source="delegate_mirror"
    )


def ensure_ignored(vault: Path) -> bool:
    """Add the link state and its lock to the vault's .gitignore unless already ignored. True when added."""
    rels = {STATE_REL: STATE_REL, LOCK_REL: LOCK_REL, TICK_REL: TICK_REL, f"{SCAN_DIR}/x.json": f"{SCAN_DIR}/"}
    missing = [line for probe, line in rels.items() if git(vault, "check-ignore", "-q", probe, check=False).returncode]
    if not missing:
        return False
    gi = vault / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.exists() else ""
    head = text if not text or text.endswith("\n") else text + "\n"
    lines = "".join(f"{rel}\n" for rel in missing)
    safe_write.atomic_write_text(gi, f"{head}# Delegate mirrors (scoutctl delegate): this computer's state\n{lines}")
    return True


def mirror_ref(delegate: str) -> str:
    return f"{REF_PREFIX}{delegate}"


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ----- remotes -------------------------------------------------------------------------------

GhRunner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]
GH_TIMEOUT = 60  # seconds for one gh call: GitHub's API answers in well under that, or something hangs
GIT_TIMEOUT = 1800  # seconds for one git call to a mirror remote; a first push of a large vault takes a while
LOW_SPEED = ("1000", "60")  # http.lowSpeedLimit bytes/s for http.lowSpeedTime seconds: a stalled push gives up


def _gh(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "GH_REPO"}
    env["GH_HOST"] = "github.com"  # gh asks about the same host git pushes to
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False, env=env, timeout=GH_TIMEOUT)


def github_repo(remote: str) -> str | None:
    """``owner/name`` for a GitHub remote URL, else None."""
    m = _GITHUB.match(remote.strip())
    return m.group("repo") if m else None


def _local_remote(remote: str) -> Path | None:
    raw = remote[len("file://") :] if remote.startswith("file://") else remote
    if "://" in raw or re.match(r"^[^/]+@[^/]+:", raw) or not raw.startswith(("/", "~")):
        return None
    return Path(raw).expanduser()


def _run_gh(gh: GhRunner, args: Sequence[str], repo: str) -> subprocess.CompletedProcess[str]:
    """Run ``gh``; a missing or unrunnable ``gh`` is a refusal, never a traceback."""
    try:
        return gh(args)
    except subprocess.TimeoutExpired as e:
        raise RepoSyncError("remote_unverified", f"refused: gh didn't answer about {repo} in {e.timeout:g}s") from e
    except OSError as e:
        raise RepoSyncError("remote_unverified", f"refused: can't ask GitHub about {repo} (gh: {e})") from e


def _ask_gh(gh: GhRunner, args: Sequence[str], repo: str) -> str:
    proc = _run_gh(gh, args, repo)
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout).strip().splitlines()
        raise RepoSyncError(
            "remote_unverified", f"refused: can't ask GitHub about {repo}: {why[-1] if why else 'gh failed'}"
        )
    return proc.stdout


def _check_github(repo: str, gh: GhRunner) -> None:
    jq = "[.visibility, .owner.type, .owner.login, .fork] | @tsv"
    fields = _ask_gh(gh, ["api", f"repos/{repo}", "--jq", jq], repo)
    parts = fields.strip().split("\t")
    if len(parts) != 4 or parts[3] not in ("true", "false"):
        raise RepoSyncError("remote_unverified", f"refused: GitHub's answer about {repo} didn't parse")
    visibility, owner_type, owner, fork = parts
    if fork == "true":
        raise RepoSyncError(
            "remote_fork",
            f"refused: {repo} is a fork, and the people with access to the repository it was forked from can "
            "reach it; make a new private repository for the mirror",
        )
    if visibility != "private":
        raise RepoSyncError(
            "remote_public", f"refused: {repo} is {visibility or 'not private'}, not private; nothing was pushed"
        )
    if owner_type != "User":
        raise RepoSyncError(
            "remote_org_owned",
            f"refused: {repo} belongs to an organisation, whose members and teams may read it; "
            "put the mirror in your personal account",
        )
    people = _ask_gh(gh, ["api", "--paginate", f"repos/{repo}/collaborators", "--jq", ".[].login"], repo)
    others = sorted({p for p in people.split() if p} - {owner})
    if others:
        raise RepoSyncError(
            "remote_shared",
            f"refused: {repo} has {count(len(others), 'collaborator')} besides its owner; remove them first",
        )


def _check_rewrites(vault: Path, remote: str) -> None:
    """Refuse a remote git would rewrite. Read under :func:`remote_env`, the environment the push runs in,
    so the config checked (``GIT_CONFIG_GLOBAL``, ``GIT_CONFIG_SYSTEM`` and all) is the config pushed with."""
    out = _remote_git(vault, remote, "config", "--get-regexp", r"^url\..*\.(push)?insteadof$", check=False).stdout
    for line in out.splitlines():
        _key, _, prefix = line.partition(" ")
        if prefix and remote.startswith(prefix):
            raise RepoSyncError(
                "remote_rewritten",
                f"refused: git rewrites {remote} ({_key}); drop that rewrite so the repository checked is the one "
                "pushed to",
            )
    url = _remote_git(vault, remote, "ls-remote", "--get-url", remote, check=False).stdout.strip()
    if url and url != remote:  # pragma: no cover - a rewrite is caught above; this is the backstop
        raise RepoSyncError("remote_rewritten", f"refused: git would push {remote} somewhere else ({url})")


def check_remote(remote: str, *, vault: Path, gh: GhRunner = _gh) -> None:
    """Refuse a remote that isn't a private, personal, unshared GitHub repository or a local path outside the vault."""
    repo = github_repo(remote)
    local = _local_remote(remote) if repo is None else None
    if repo is None and local is None:
        raise RepoSyncError(
            "remote_unsupported",
            "refused: a delegate mirror goes to a private GitHub repository (https://github.com/<owner>/<repo>) "
            "or a local path",
        )
    _check_rewrites(vault, remote)
    if repo is not None:
        _check_github(repo, gh)
        return
    assert local is not None
    if _overlaps(local.resolve(), vault.resolve()):
        raise RepoSyncError("remote_in_vault", "refused: a local mirror must live outside the vault and its folders")


_REPO_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}$")  # never an option


def secrets_dir() -> Path:
    return Path.home() / ".scout-secrets" / "delegate-mirrors"


def _vault_id(vault: Path) -> str:
    return hashlib.sha256(str(vault.resolve()).encode()).hexdigest()[:16]


def key_path(vault: Path, delegate: str) -> Path:
    """The agent's private deploy key; the public half is next to it with ``.pub``."""
    return secrets_dir() / f"{_vault_id(vault)}-{delegate}"


def push_token_path(vault: Path) -> Path:
    return secrets_dir() / f"{_vault_id(vault)}.push-token"


def _private_dir() -> Path:
    d = secrets_dir()
    d.mkdir(parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def save_push_token(vault: Path, token: str) -> None:
    if not token.strip():
        raise RepoSyncError("token_missing", "refused: no token given")
    _private_dir()
    p = push_token_path(vault)
    safe_write.atomic_write_text(p, token.strip() + "\n", mode=0o600)


def _push_token(vault: Path) -> str | None:
    p = push_token_path(vault)
    try:
        mode = p.stat().st_mode & 0o777
    except FileNotFoundError:
        return None
    if mode & 0o077:
        raise RepoSyncError("token_insecure", f"refused: {p} has permissions {oct(mode)}; run chmod 600 {p}")
    return p.read_text(encoding="utf-8").strip() or None


_COMMAND_LINE_CONFIG = re.compile(r"^GIT_CONFIG_(COUNT|PARAMETERS|KEY_\d+|VALUE_\d+)$")


def remote_env(vault: Path, remote: str) -> dict[str, str]:
    """The environment for git talking to a mirror remote: certificate checks forced on, the push token added.

    ``GIT_SSL_NO_VERIFY`` is dropped and ``http.sslVerify`` set true, for every URL and for this remote's own
    (the most specific match, so a user's ``http.<url>.sslVerify false`` can't win), so the token never goes
    out over a connection that isn't verified. Inherited command-line config (``GIT_CONFIG_COUNT`` and its
    ``GIT_CONFIG_KEY_<n>``/``GIT_CONFIG_VALUE_<n>`` pairs, ``GIT_CONFIG_PARAMETERS``) is replaced by these;
    which config files git reads (``GIT_CONFIG_GLOBAL``, ``GIT_CONFIG_SYSTEM``, ``GIT_CONFIG_NOSYSTEM``) is
    kept, and :func:`_check_rewrites` reads them in this same environment.
    """
    env = {k: v for k, v in os.environ.items() if k != "GIT_SSL_NO_VERIFY" and not _COMMAND_LINE_CONFIG.match(k)}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.pop("GIT_INDEX_FILE", None)
    pairs = [("http.sslVerify", "true"), ("http.lowSpeedLimit", LOW_SPEED[0]), ("http.lowSpeedTime", LOW_SPEED[1])]
    if remote.startswith("https://"):
        pairs.append((f"http.{remote}.sslVerify", "true"))
    token = auth_env(vault, remote)
    if token:
        pairs.append((token["GIT_CONFIG_KEY_0"], token["GIT_CONFIG_VALUE_0"]))
    env["GIT_CONFIG_COUNT"] = str(len(pairs))
    for i, (key, value) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    return env


def _remote_git(vault: Path, remote: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    """``git *args`` in ``vault`` against ``remote``, in :func:`remote_env`."""
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=vault,
            env=remote_env(vault, remote),
            capture_output=True,
            check=False,
            timeout=GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired as e:
        raise RepoSyncError("remote_timeout", f"refused: git {args[0]} didn't finish in {e.timeout:g}s") from e
    out = subprocess.CompletedProcess(
        proc.args, proc.returncode, proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")
    )
    if check and proc.returncode != 0:
        raise RepoSyncError("git_failed", f"git {args[0]} failed: {out.stderr.strip() or out.stdout.strip()}")
    return out


def auth_env(vault: Path, remote: str) -> dict[str, str]:
    """Git config, in the environment, that sends the stored push token to an ``https://github.com`` remote."""
    token = _push_token(vault) if remote.startswith("https://github.com/") else None
    if token is None:
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}",
    }


def _inode(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_dev, st.st_ino


def _overlaps(target: Path, home: Path) -> bool:
    """Whether ``target`` is ``home``, inside it, or a folder above it.

    By file identity, not by name: on a case-insensitive volume (APFS's
    default) ``…/Vault/x.git`` and ``…/vault/x.git`` are the same place.
    """
    if target == home or home in target.parents or target in home.parents:
        return True
    home_id = _inode(home)
    if home_id is not None and any(_inode(p) == home_id for p in (target, *target.parents)):
        return True
    target_id = _inode(target)
    return target_id is not None and any(_inode(p) == target_id for p in home.parents)


def _same_remote(a: str, b: str) -> bool:
    """Whether two remote URLs are the same repository (GitHub by owner/name, a local path by where it is)."""
    ra, rb = github_repo(a), github_repo(b)
    if ra is not None or rb is not None:
        return (ra or "").casefold() == (rb or "").casefold()
    la, lb = _local_remote(a), _local_remote(b)
    if la is not None and lb is not None:
        return la.resolve() == lb.resolve() or (_inode(la) is not None and _inode(la) == _inode(lb))
    return a == b


def _mirror_owner(vault: Path, remote: str, commit: str) -> tuple[str, str] | None:
    """(delegate, vault mark) the manifest in mirror commit ``commit`` names, or None when it holds none.

    A commit that isn't in the vault is fetched into a throwaway bare repository,
    never the vault's own object store: a remote's main is untrusted until this says whose it is.
    """
    if git(vault, "cat-file", "-e", f"{commit}^{{commit}}", check=False).returncode == 0:
        shown = git(vault, "show", f"{commit}:{MANIFEST_PATH}", check=False)
    else:
        with tempfile.TemporaryDirectory(prefix="scout-mirror-check-") as tmp:
            git(Path(tmp), "init", "-q", "--bare")
            _remote_git(
                vault, remote, f"--git-dir={tmp}", "fetch", "--no-tags", "--quiet", remote, REMOTE_BRANCH, check=False
            )
            shown = git(Path(tmp), "show", f"{commit}:{MANIFEST_PATH}", check=False)
    try:
        doc = json.loads(shown.stdout) if shown.returncode == 0 else None
    except ValueError:
        return None
    named, mark = (doc.get("delegate"), doc.get("vault")) if isinstance(doc, dict) else (None, None)
    return (named, mark if isinstance(mark, str) else "") if isinstance(named, str) else None


def bind_remote(
    vault: Path, link: DelegateLink, links: Mapping[str, DelegateLink], *, gh: GhRunner, mode: str
) -> str | None:
    """Refuse unless ``link.remote`` is this delegate's own mirror; the remote's current main (None: empty).

    Checked when used, whatever the (signed) link state says, so state forged by
    anything that can read the signing key still can't point one delegate's
    push, or a key deletion, at another repository:

    - no other link may use the same remote;
    - the remote's main must hold a mirror manifest naming this delegate and
      this vault (:func:`_vault_mark`). At ``mode="link"`` an empty remote, or
      one that isn't a Scout mirror, is allowed; at ``mode="replace"`` (link
      with ``--replace-remote``, the owner at the keyboard) also this delegate's
      mirror from another vault or an older engine; never another delegate's;
    - for ``mode="push"`` with a deploy key on record, the GitHub repository
      must have a key titled for this delegate.
    """
    for other_id, other in links.items():
        if other_id != link.id and _same_remote(other.remote, link.remote):
            raise RepoSyncError(
                "remote_taken",
                f"refused: {link.remote} is {other_id}'s mirror too; each delegate needs its own repository",
            )
    head = remote_head(vault, link.remote)
    owner = _mirror_owner(vault, link.remote, head) if head is not None else None
    ours = owner == (link.id, _vault_mark(vault))
    if not (
        ours
        or (mode in ("link", "replace") and owner is None)
        or (mode == "replace" and owner is not None and owner[0] == link.id)
    ):
        if owner is None:
            found = "empty" if head is None else "not a Scout delegate mirror"
        elif owner[0] != link.id:
            found = f"{owner[0]}'s mirror"
        else:
            found = f"{link.id}'s mirror of another vault, or from before mirrors recorded their vault"
        raise RepoSyncError(
            "remote_unbound",
            f"refused: {link.remote} is {found}, not this vault's {link.id} mirror; nothing was pushed or deleted. "
            f"If it is this vault's (moved, or linked before), start it over with: scoutctl delegate link {link.id} "
            f"--remote {link.remote} --replace-remote --confirm-account-unshared",
        )
    repo = github_repo(link.remote)
    if mode == "push" and repo is not None and link.deploy_key_id is not None:
        titles = _ask_gh(gh, ["api", "--paginate", f"repos/{repo}/keys", "--jq", ".[].title"], repo).split()
        if _key_title(link.id) not in titles:
            raise RepoSyncError(
                "remote_unbound",
                f"refused: {repo} has no deploy key for {link.id}, though one is on record; check the link with: "
                "scoutctl delegate trust-state",
            )
    return head


def remote_head(vault: Path, remote: str) -> str | None:
    out = _remote_git(vault, remote, "ls-remote", remote, REMOTE_BRANCH).stdout.split()
    return out[0] if out else None


def push(vault: Path, remote: str, commit: str, expect: str | None) -> None:
    """Move the remote's ``main`` from ``expect`` (None: it must not exist) to ``commit``, or refuse."""
    lease = f"--force-with-lease={REMOTE_BRANCH}:{expect or ''}"
    proc = _remote_git(vault, remote, "push", "--porcelain", lease, remote, f"{commit}:{REMOTE_BRANCH}", check=False)
    if proc.returncode != 0:
        tail = " | ".join((proc.stderr.strip() or proc.stdout.strip()).splitlines()[-3:])
        code = "mirror_diverged" if "stale info" in proc.stdout + proc.stderr else "push_failed"
        raise RepoSyncError(code, f"refused: the push to the delegate mirror failed: {tail}")


# ----- policy --------------------------------------------------------------------------------


def delegate_policy(
    vault: Path, head: str, delegate: str, blobs: BlobReader, *, live: Policy | None = None
) -> tuple[Policy, list[Policy]]:
    """The policy this delegate's mirror of ``head`` is built under, and the policies whose Local-Only rules apply.

    The stricter of the live ``scout-config.yaml`` and the one committed at
    ``head``. The delegate must be listed in both, and sees private notes only
    when both say ``include_private: true`` (written exactly so), and takes a
    file unscanned only under an ``allow_unscanned`` glob both list, and sees
    past ``privacy.sync_only`` only when both say ``ignore_sync_only: true``.
    ``profile: owner`` in both counts as both of those. A file under either one's
    ``never`` globs stays out. Its ``delegates`` names this delegate alone, as a
    plain delegate: local-only paths stay home whatever the profile.

    ``live``: the live policy as the caller already loaded it (the owner's grants included), so what it keyed
    on is what this builds under (:mod:`scout.delegate_view`); else it is loaded here.
    """
    reader = f"delegate:{delegate}"
    live = load_policy(vault) if live is None else live
    overlay_gate(live, vault)
    entry = _blob_at(vault, head, paths.VAULT_MARKER)
    if entry is None:
        raise RepoSyncError("delegate_not_listed", f"refused: HEAD has no {paths.VAULT_MARKER}")
    committed = policy_from_config_text(blobs.read(entry.sha).decode("utf-8", errors="replace"))
    if _broken(committed):
        raise RepoSyncError(
            "privacy_overlay_unreadable", f"refused: the {paths.VAULT_MARKER} committed at HEAD can't be read"
        )
    rules = [live.delegate(reader), committed.delegate(reader)]
    if None in rules:
        raise RepoSyncError(
            "delegate_not_listed",
            f"refused: {delegate} isn't listed under privacy.delegates in scout-config.yaml "
            "(both the file and its committed version must list it)",
        )
    live_rule, committed_rule = rules
    assert live_rule is not None and committed_rule is not None
    # The owner's own agent (``profile: owner`` in both) sees private notes and past sync_only. Its mirror still
    # leaves every local-only path home (LocalOnlyRules): a mirror is a copy at rest on GitHub, and the
    # kept-home paths it may read are served live (``scoutctl mcp serve``), never pushed.
    # The live rule is trusted only with the owner's grant (privacy.load_policy, scout.kb.delegate_trust); a
    # committed text never is, so it need only say owner too.
    owner = live_rule.owner and committed_rule.profile == "owner"
    include_private = owner or (live_rule.include_private and committed_rule.include_private)
    # A file ships unscanned only under a glob both configs list, written the same.
    unscanned = tuple(g for g in live_rule.allow_unscanned if g in committed_rule.allow_unscanned)
    ignore_sync_only = owner or (live_rule.ignore_sync_only and committed_rule.ignore_sync_only)
    never = tuple(dict.fromkeys((*live_rule.never, *committed_rule.never)))  # either one's list keeps a file out
    base = live if live == committed else _stricter_policy(live, committed)
    rule = DelegateRule(
        id=delegate,
        include_private=include_private,
        allow_unscanned=unscanned,
        ignore_sync_only=ignore_sync_only,
        never=never,
    )
    policy = dataclasses.replace(base, delegates=(rule,))
    return policy, [live, committed]


# ----- what may not be named ---------------------------------------------------------------------


def _fold_path(path: str) -> str:
    return unicodedata.normalize("NFKC", unicodedata.normalize("NFKC", path).casefold())


def _stem(rel: str) -> str:
    return rel[:-3] if rel.lower().endswith(".md") else rel


def _path_term(rel: str) -> str | None:
    """What of the hidden path ``rel`` counts as naming it in text, matched exactly (no ``-``/``_`` folding).

    In a folder, the path as written (``clients/acme-renewal``). At the vault root, the full file name
    (``health.md``), never a bare word: a root note's name is matched by its own rules (length, ordinary
    words), and a root file with no extension (``knowledge_base``, often a symlink) only by an exact link.
    Hidden symlinks make no path term at all (:class:`Scanner`): the files behind them do, and the symlink's
    own name is caught only by an exact link to it.
    """
    if "/" in rel:
        return _stem(rel)
    return rel if posixpath.splitext(rel)[1] else None


def _plumbing(rel: str) -> bool:
    """A path under a top-level dot folder (``.scout-state``, ``.obsidian``): its name is no secret."""
    return rel.startswith(".")


class Scanner:
    """Finds what names a file the delegate can't see: the outbound matchers, plus hidden vault paths."""

    def __init__(self, terms: PrivateTerms, hidden: Sequence[str] = (), links: Collection[str] = ()) -> None:
        named = [p for p in hidden if not _plumbing(p)]
        stems = sorted({_stem(p) for p in named})
        self.terms = terms
        path_notes = [
            PrivateNote(
                path=f"path:{t}",
                slug=t,
                terms=(t,),
                link_keys=frozenset(),
                link_path="",
                pattern=re.compile(_BEFORE + re.escape(folded) + _AFTER),
                prefixes=(folded,),  # the pattern is this one literal between zero-width assertions
            )
            for t in sorted({t for t in (_path_term(p) for p in named if p not in links) if t is not None})
            for folded in (_fold_path(t),)
        ]
        if path_notes:
            # The pre-check is the union of patterns, not rebuilt from terms: the citing form and the
            # shared paths (:func:`with_shared`) have patterns but no terms.
            pre = [x.pattern for x in [terms.any_term, *(n.pattern for n in path_notes)] if x is not None]
            self.terms = dataclasses.replace(
                terms, notes=(*terms.notes, *path_notes), any_term=re.compile("|".join(pre))
            )
        self.hidden = frozenset(_fold_path(s) for s in [*named, *stems])

    def _link_hit(self, target: str, rel: str) -> bool:
        target = unquote(target).split("#", 1)[0].split("?", 1)[0]
        if not target or "://" in target or target.startswith("mailto:"):
            return False
        here = posixpath.dirname(rel)
        candidates = {posixpath.normpath(posixpath.join(here, target)), posixpath.normpath(target.lstrip("/"))}
        return any(_fold_path(c) in self.hidden for c in candidates)

    def lines(self, text: str, rel: str = "") -> list[int]:
        """Sorted 1-based numbers of the lines of ``text`` that name a hidden file."""
        out = set(find_mentions(text, self.terms, allow_markers=False))
        for n, line in enumerate(text.split("\n"), 1):
            links = [m.group(1) for m in _MD_LINK.finditer(line)]
            ref = _REF_LINK.match(line)
            if ref:
                links.append(ref.group(1))
            if any(self._link_hit(t, rel) for t in links):
                out.add(n)
        return sorted(out)

    def names(self, rel: str) -> bool:
        """Whether the path ``rel`` itself names a hidden file."""
        return bool(find_mentions(rel, self.terms, allow_markers=False))

    def digest(self) -> str:
        """A hash of everything :meth:`lines` and :meth:`names` read besides the text: every note's forms, link
        keys and patterns, the pre-checks, the quotes of shared notes, and the hidden paths a link may not name.

        So two scanners with the same digest find the same lines in every text (:func:`scan_fingerprint`). It is
        worked out from what was derived, not from the hidden files: a hidden note's body counts only through what
        it adds (a ``source:`` note's quotes), and a note edited without changing its names changes nothing here.
        """

        def src(pattern: re.Pattern[str] | None) -> list[Any] | None:
            return None if pattern is None else [pattern.pattern, pattern.flags]

        h = hashlib.sha256()
        for n in self.terms.notes:
            row: list[Any] = [n.path, n.slug, list(n.terms), sorted(n.link_keys), n.link_path, src(n.pattern)]
            row += [src(n.bare_pattern), n.prefixes, n.bare_prefixes]
            h.update(json.dumps(["note", *row]).encode() + b"\n")
        excerpts = self.terms.excerpts.digest() if self.terms.excerpts is not None else None
        h.update(json.dumps(["any", src(self.terms.any_term), src(self.terms.any_bare), excerpts]).encode() + b"\n")
        h.update(json.dumps(["hidden", sorted(self.hidden)]).encode())
        return h.hexdigest()


# ----- redaction -----------------------------------------------------------------------------


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _is_item(line: str) -> bool:
    s = line.lstrip(" ")
    return s == "-" or s.startswith("- ")


def _frontmatter_end(lines: Sequence[str]) -> int | None:
    """Index of the closing ``---`` of a leading frontmatter block (a byte-order mark allowed), or None."""
    if not lines or lines[0].lstrip("﻿").strip() != "---":
        return None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            return i
    return None


def _yaml_block(lines: Sequence[str], i: int, start: int, end: int) -> range:
    """The frontmatter lines (``start`` ≤ i < ``end``) to drop for a hit on line ``i``.

    The list item that holds it, or else the top-level key, with every line
    indented under it, so what's left is still YAML.
    """
    j = i
    while not _is_item(lines[j]) and _indent(lines[j]) > 0:
        k = j - 1  # the nearest line above that is indented less: what holds line j
        while k >= start and (not lines[k].strip() or _indent(lines[k]) >= _indent(lines[j])):
            k -= 1
        if k < start:
            break
        j = k
    block = _indent(lines[j])
    stop = j + 1
    while stop < end and (not lines[stop].strip() or _indent(lines[stop]) > block):
        stop += 1
    return range(j, stop)


def _key_of(line: str) -> str | None:
    """The key a top-level frontmatter line sets (quotes stripped, case-folded), or None for any other line."""
    if not line or line[0] in " \t#-[{?" or ":" not in line:
        return None
    return line.split(":", 1)[0].strip().strip("'\"").casefold()


def _holds_dropped_key(text: str) -> bool:
    """Whether ``text``'s frontmatter still sets a :data:`DELEGATE_DROPPED_KEYS` key however it is written
    (a flow mapping, a complex key), or can't be read to tell."""
    block = classifier_block(text)
    if block is None:
        return False
    joined = "\n".join(block).casefold()
    # Most notes need no parse: no such word, and no escape that could spell one in a quoted key.
    if "\\" not in joined and not any(key in joined for key in DELEGATE_DROPPED_KEYS):
        return False
    try:
        data = load_frontmatter_yaml("\n".join(block))
    except yaml.YAMLError:
        return any(_key_of(line) in DELEGATE_DROPPED_KEYS for line in block)
    if not isinstance(data, Mapping):
        return False
    return any(str(k).strip().casefold() in DELEGATE_DROPPED_KEYS for k in data)


def redact_lines(
    text: str, scanner: Scanner | PrivateTerms, *, markdown: bool, rel: str = ""
) -> tuple[str, int] | None:
    """``text`` without the lines that name a hidden file, and how many lines went.

    A note also loses every top-level frontmatter key no delegate is served (:data:`DELEGATE_DROPPED_KEYS`),
    with the lines under it. None when it can't be made clean in :data:`MAX_PASSES` passes, or when such a
    key is set in a form a line can't remove (a flow mapping).
    """
    scan = scanner if isinstance(scanner, Scanner) else Scanner(scanner)
    lines = text.split("\n")
    fm_end = _frontmatter_end(lines) if markdown else None
    gone: set[int] = set()
    if fm_end is not None:
        for i in range(1, fm_end):
            if _key_of(lines[i]) in DELEGATE_DROPPED_KEYS:
                gone.update(_yaml_block(lines, i, 1, fm_end))
    for _ in range(MAX_PASSES):
        kept = [i for i in range(len(lines)) if i not in gone]
        hits = scan.lines("\n".join(lines[i] for i in kept), rel)
        if not hits:
            out = "\n".join(lines[i] for i in kept)
            if markdown and _holds_dropped_key(out):
                return None
            return out, len(gone)
        for n in hits:
            i = kept[n - 1]
            if fm_end is not None and 0 < i < fm_end:
                gone.update(_yaml_block(lines, i, 1, fm_end))
            elif fm_end is not None and i in (0, fm_end):  # pragma: no cover - a delimiter never names a note
                return None
            else:
                gone.add(i)
    return None


def _frontmatter_parses(text: str) -> bool:
    block = classifier_block(text)
    if block is None:
        return True
    try:
        load_frontmatter_yaml("\n".join(block))
    except yaml.YAMLError:
        return False
    return True


def _same_label(a: Label, b: Label) -> bool:
    def key(label: Label) -> tuple[object, ...]:
        return (label.visibility, label.local_only, label.shared_source, label.delegate_source, label.delegate_scope)

    return key(a) == key(b)


def _mirror_user(data: Mapping[str, Any], clean: Callable[[Any], str | None]) -> dict[str, str]:
    """The ``user`` fields an engine in the mirror reads (module docstring), each a plain string.

    ``timezone`` (the day boundary of every date ``kb`` and ``pre-session data`` print) only when it names a real
    zone, and from the legacy top-level ``timezone`` when ``user`` has none, as :func:`scout.config.load_config`
    reads it. ``name`` and ``display_name`` find the owner's person note (``pre-session data``'s
    ``owner_managers``). Never ``email``, Slack or GitHub ids, or anything else the owner keeps under ``user``.
    """
    from zoneinfo import ZoneInfo

    raw = data.get("user")
    user: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    out: dict[str, str] = {}
    zone = clean(user.get("timezone")) or clean(data.get("timezone"))
    if zone:
        with contextlib.suppress(Exception):  # ValueError, ZoneInfoNotFoundError: not a zone, so it doesn't go
            ZoneInfo(zone)
            out["timezone"] = zone
    for key in ("name", "display_name"):
        if value := clean(user.get(key)):
            out[key] = value
    return out


def _mirror_kb_structure(raw: Any, mirrored: Sequence[str], clean: Callable[[Any], str | None]) -> dict[str, Any]:
    """The ``kb_structure`` fields ``pre-session data`` reads for its project rows: ``projects_dir``, when a
    mirrored file is under it, and the ``skip_projects`` that name a mirrored folder of it. The page and lint
    settings are the laptop's runs' alone. A ``projects_dir`` the mirror holds nothing from goes too, so its name
    stays home: the clone then looks in the default folder, among notes the delegate may read anyway."""
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, Any] = {}
    root: str | None = None  # None: the engine's default, every space's projects folder on layout v2
    if "projects_dir" in raw:
        given = clean(raw["projects_dir"])
        parts = PurePosixPath(given.strip("/")).parts if given else ()
        if not parts or ".." in parts:
            return {}  # the engine refuses it and uses its default: so does the mirror
        root = "/".join(parts)
        if not any(rel.startswith(root + "/") for rel in mirrored):
            return {}
        out["projects_dir"] = root
    skip = raw.get("skip_projects")
    if isinstance(skip, list):
        names = [n for n in map(clean, skip) if n and "/" not in n]
        if names := [n for n in names if any(_project_of(rel, root) == n for rel in mirrored)]:
            out["skip_projects"] = names
    return out


_DEFAULT_PROJECT_RE = re.compile(r"^knowledge-base/(?:[^/]+/)?projects/([^/]+)/")


def _project_of(rel: str, root: str | None) -> str | None:
    """The project folder ``rel`` sits in: under ``root``, or under the default (``knowledge-base/projects/`` on
    layout v1, ``knowledge-base/<space>/projects/`` on v2)."""
    if root is None:
        m = _DEFAULT_PROJECT_RE.match(rel)
        return m.group(1) if m else None
    if not rel.startswith(root + "/"):
        return None
    rest = rel[len(root) + 1 :]
    return rest.split("/", 1)[0] if "/" in rest else None


def mirror_config(
    text: str,
    delegate: str,
    include_private: bool,
    mirrored: Sequence[str],
    scan: Scanner,
    *,
    privacy_only: bool = False,
) -> bytes:
    """``scout-config.yaml`` for the mirror (module docstring): nothing in it names what the mirror leaves out.

    Built from an allowlist, never copied: the ``privacy`` block (:func:`overlay_for_mirror`, this delegate's
    entry), ``user`` (:func:`_mirror_user`) and ``kb_structure`` (:func:`_mirror_kb_structure`), the only keys an
    engine in the clone reads. Every other key, at every level, stays home. With ``privacy_only``
    (``privacy.sync_only`` keeps the config home) it holds the ``privacy`` block alone.
    """
    data = load_yaml(text)
    if not isinstance(data, dict):  # pragma: no cover - delegate_policy refused a broken config
        raise RepoSyncError("privacy_overlay_unreadable", f"refused: {paths.VAULT_MARKER} can't be read")
    raw = data.get("privacy")
    source: dict[str, Any] = raw if isinstance(raw, dict) else {}
    privacy = overlay_for_mirror(source, lambda g: any(covers(g, rel) for rel in mirrored))
    privacy["delegates"] = {delegate: {"include_private": True} if include_private else {}}
    out: dict[str, Any] = {"privacy": privacy}
    if not privacy_only:

        def clean(value: Any) -> str | None:
            return value.strip() if isinstance(value, str) and value.strip() and not scan.lines(value) else None

        if user := _mirror_user(data, clean):
            out["user"] = user
        if structure := _mirror_kb_structure(data.get("kb_structure"), mirrored, clean):
            out["kb_structure"] = structure
    rendered = yaml.safe_dump(out, sort_keys=False, allow_unicode=True)
    if scan.lines(rendered):
        raise RepoSyncError("config_names_hidden", f"refused: {paths.VAULT_MARKER}'s privacy block names a hidden file")
    return rendered.encode("utf-8")


def _configless_mirror_policy(
    entries: Sequence[TreeEntry], blobs: BlobReader, delegate: str, include_private: bool, mirrored: Sequence[str]
) -> Policy:
    """The clone's policy when the mirror carries no ``scout-config.yaml`` (the delegate may not see it): the
    ``privacy`` block :func:`mirror_config` would write, from the same allowlist (:func:`overlay_for_mirror` and
    this delegate's bare entry), never the live policy, whose ``delegates`` name what the owner keeps from whom."""
    source: dict[str, Any] = {}
    entry = next((e for e in entries if e.path == paths.VAULT_MARKER), None)
    if entry is not None:
        try:
            data = load_yaml(blobs.read(entry.sha).decode("utf-8", "replace"))
        except yaml.YAMLError:
            data = None
        raw = data.get("privacy") if isinstance(data, dict) else None
        source = raw if isinstance(raw, dict) else {}
    overlay = overlay_for_mirror(source, lambda g: any(covers(g, rel) for rel in mirrored))
    overlay["delegates"] = {delegate: {"include_private": True} if include_private else {}}
    return policy_from_overlay(overlay)


# ----- building a mirror tree ----------------------------------------------------------------


@dataclass(frozen=True)
class MirrorFile:
    path: str
    mode: str
    data: bytes | None  # None: the vault's blob unchanged
    sha: str


@dataclass
class Plan:
    """What one delegate's mirror of a vault commit holds, before anything is written."""

    delegate: str
    files: list[MirrorFile] = field(default_factory=list)
    labels: list[Label] = field(default_factory=list)
    withheld: int = 0
    redacted: dict[str, int] = field(default_factory=dict)
    left_out: int = 0  # visible files left out: their name, their encoding, or redaction
    # The visible files that aren't text and were left out, and why (a LEFT_OUT_REASONS key). For the owner's
    # report only: never written into the mirror.
    left_out_files: dict[str, str] = field(default_factory=dict)
    hidden_paths: set[str] = field(default_factory=set)
    mirror_policy: Policy | None = None
    fingerprint: str = ""  # what the scan depended on (:func:`scan_fingerprint`)
    vault: str = ""  # the vault's mark (:func:`_vault_mark`), recorded in the manifest
    agent_files: list[str] = field(default_factory=list)  # visible files left out as agents' instructions
    written: dict[str, str] = field(default_factory=dict)  # path -> blob sha of each new (redacted) blob

    def manifest(self) -> bytes:
        doc = {
            "schema_version": SCHEMA_VERSION,
            "generator": "scoutctl delegate sync",
            "engine_version": scout.__version__,
            "delegate": self.delegate,
            "vault": self.vault,
            "files": len(self.files),
            "withheld_files": self.withheld + self.left_out,
            "redacted_lines": dict(sorted(self.redacted.items())),
        }
        return (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")

    def policy_document(self) -> bytes:
        assert self.mirror_policy is not None
        return policy_document(self.mirror_policy, self.labels)


def policy_document(policy: Policy, labels: Sequence[Label]) -> bytes:
    """``.scout-state/privacy-policy.json``: the clone's policy and each file's label under it.

    Its ``delegates`` names this delegate alone, with ``include_private`` only, as the mirror's config does: never
    a ``never`` glob or a ``profile``, which say what the owner keeps from whom."""
    out_policy = policy.outbound_json()
    out_policy["delegates"] = {d.id: {"include_private": d.include_private} for d in policy.delegates}
    doc = {
        "schema_version": SCHEMA_VERSION,
        "generator": "scoutctl delegate sync",
        "engine_version": scout.__version__,
        "policy": out_policy,
        "labels": [lb.to_json() for lb in sorted(labels, key=lambda lb: lb.path)],
    }
    return (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8")


_MANIFEST_KEYS = frozenset(
    {"schema_version", "generator", "engine_version", "delegate", "vault", "files", "withheld_files", "redacted_lines"}
)


def _manifest_ok(data: bytes, delegate: str, tree_paths: set[str], vault: str = "") -> bool:
    """Whether ``data`` is a manifest :meth:`Plan.manifest` could have written: constants, counts, tree paths."""
    try:
        doc = json.loads(data)
    except ValueError:
        return False
    if not isinstance(doc, dict) or set(doc) != _MANIFEST_KEYS or not isinstance(doc["redacted_lines"], dict):
        return False
    if data != (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode("utf-8"):
        return False  # only the bytes Plan.manifest writes: no duplicate key can carry a first value
    counts = [doc["files"], doc["withheld_files"], *doc["redacted_lines"].values()]
    return (
        (doc["schema_version"], doc["generator"], doc["engine_version"], doc["delegate"], doc["vault"])
        == (SCHEMA_VERSION, "scoutctl delegate sync", scout.__version__, delegate, vault)
        and set(doc["redacted_lines"]) <= tree_paths
        and all(type(n) is int and n >= 0 for n in counts)
    )


def _content(rel: str, data: bytes) -> tuple[str, str | None]:
    """What a file is to the scanner: ``("text", text)`` for UTF-8 text, else ``(kind, None)``.

    ``binary``: a type kept on its label alone (:data:`BINARY_TYPES`). ``container``: an Office or
    OpenDocument file, scanned inside (:func:`binary_verdict`). ``archive``, ``legacy_office``: left out
    unless the delegate's ``allow_unscanned`` names it. ``opaque``: anything else, the same.

    The bytes decide before the extension: a ``.pdf`` that is really UTF-8 text is text, and is scanned.
    """
    text: str | None = None
    if b"\0" not in data:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            pass
    if text is not None:
        return "text", text
    ext = posixpath.splitext(rel.lower())[1]
    if ext in BINARY_TYPES:
        # The bytes decide here too: an archive or an Office file renamed scan.png or scan.pdf isn't kept on
        # the label an image gets.
        disguised = data.startswith(containers.ARCHIVE_MAGIC) or containers.is_zip(data)
        return ("mislabeled" if disguised or not containers.looks_like(rel, data) else "binary"), None
    if ext in containers.CONTAINER_TYPES:
        return "container", None
    if ext in containers.ARCHIVE_TYPES:
        return "archive", None
    if ext in containers.LEGACY_OFFICE_TYPES:
        return "legacy_office", None
    return "opaque", None


def allowed_unscanned(rel: str, policy: Policy) -> bool:
    """Whether the delegate's ``allow_unscanned`` (as :func:`delegate_policy` worked it out) names ``rel``."""
    return bool(policy.delegates) and any_match(policy.delegates[0].allow_unscanned, rel)


def binary_verdict(rel: str, kind: str, data: bytes, scan: Scanner, policy: Policy) -> str | None:
    """None when a file that isn't text may go in the mirror as it is; else why not (a LEFT_OUT_REASONS key).

    An Office container goes when its text (:func:`scout.delegate_containers.unpack`) names no hidden
    file. One that can't be vouched for, an archive, an old binary Office file and anything else that
    can't be scanned go only under ``allow_unscanned``; one whose text names a hidden file never does.
    """
    if kind in ("binary", "mislabeled", "archive"):
        # A label-only file's metadata, and the contents of any zip a file is or hides: a name there leaves it
        # out whatever allow_unscanned says.
        broken = False
        readings: list[str] = []
        if kind != "archive":
            meta, broken = delegate_media.read(rel, data)
            readings.append(meta)
        if kind == "mislabeled" and not containers.looks_like(rel, data):
            readings.append(containers.strings(data))  # not media at all: its plain text, under a glob too
        if containers.is_zip(data):
            readings += containers.unpack(data, posixpath.splitext(rel.lower())[1]).parts
        hit = _readings_name_hidden(readings, scan, rel)
        if hit == "names_hidden":
            return hit
        if kind == "binary":
            # Metadata that didn't parse can't be vouched for: what did parse was scanned above.
            if not broken and hit is None:
                return None
            return None if allowed_unscanned(rel, policy) else (hit or "broken_metadata")
    if kind == "container":
        unpacked = containers.unpack(data, posixpath.splitext(rel.lower())[1])
        # Every reading the unpacking got to, even past a refusal: a name anywhere leaves the file out,
        # allow_unscanned or not.
        hit = _readings_name_hidden(unpacked.parts, scan, rel)
        if hit == "names_hidden":
            return hit
        reason = hit or unpacked.refusal
        if reason is None:
            return None
    else:
        reason = {"archive": "archive", "legacy_office": "legacy_office", "mislabeled": "mislabeled"}.get(
            kind, "not_text"
        )
    return None if allowed_unscanned(rel, policy) else reason


SCAN_CHUNK = 256 * 1024  # readings are scanned in batches of about this many characters
# A far backstop for one file's scan, past which it is too large to vouch for (fails closed). The 2M-character
# cap (delegate_containers.MAX_TEXT_CHARS) already bounds a scan at about 8 s, so the build and check_tree agree
# unless the machine is far slower than that.
MAX_SCAN_SECONDS = 120.0


def _readings_name_hidden(parts: Sequence[str], scan: Scanner, rel: str) -> str | None:
    """``names_hidden`` when a reading names a hidden file, ``too_large`` when the scan runs out of time."""
    deadline = time.monotonic() + MAX_SCAN_SECONDS
    batch: list[str] = []
    size = 0
    for i, part in enumerate(parts):
        batch.append(part)
        size += len(part)
        if size < SCAN_CHUNK and i + 1 < len(parts):
            continue
        if scan.lines("\n".join(batch), rel):
            return "names_hidden"
        if time.monotonic() > deadline:
            return "too_large"
        batch, size = [], 0
    return None


def hidden_terms(vault: Path, entries: Sequence[TreeEntry], hidden: Sequence[str], blobs: BlobReader) -> Scanner:
    """What the mirror may not name: each hidden note's forms and path, and what was shared with the owner."""
    from scout.kb.shared_reads import SharedReadsUnreadable

    by_path = {e.path: e for e in entries}
    notes = []
    for rel in hidden:
        e = by_path[rel]
        if rel.lower().endswith(".md") and e.mode != SYMLINK_MODE:
            notes.append(note_from_text(rel, decode_head(blobs.read(e.sha)[:HEAD_BYTES])))
    try:
        terms = with_shared(terms_of(notes), vault)
    except SharedReadsUnreadable as e:
        raise RepoSyncError("shared_reads_unreadable", f"refused: the shared-reads ledger can't be read ({e})") from e
    return Scanner(terms, hidden, links={rel for rel in hidden if by_path[rel].mode == SYMLINK_MODE})


def _link_target(entry: TreeEntry, target: bytes) -> str | None:
    """The vault path a relative symlink at ``entry`` points at, or None when it leaves the vault."""
    name = target.decode("utf-8", errors="replace")
    if name.startswith("/"):
        return None
    resolved = posixpath.normpath(posixpath.join(posixpath.dirname(entry.path), name))
    return None if resolved in (".", "..") or resolved.startswith("../") else resolved


@functools.lru_cache(maxsize=16384)
def _facts(text: str | None) -> NoteFacts:
    """:func:`~scout.kb.privacy.note_facts`, memoised: it is pure and policy-free, and a sync asks it about the
    same note up to five times (each pass labels each file under one or two policies)."""
    return note_facts(text)


def _classify(rel: str, text: str | None, policy: Policy) -> Label:
    """:func:`~scout.kb.privacy.classify`, parsing each note's frontmatter once."""
    return label_from_facts(rel, _facts(text), policy)


def _note_head(rel: str, data: bytes) -> str | None:
    """What :func:`classify` reads of a file: a note's first bytes, decoded; nothing for any other file."""
    return decode_head(data[:HEAD_BYTES]) if rel.lower().endswith(".md") else None


def _folders(files: Sequence[str]) -> set[str]:
    """Every folder that holds one of ``files``, at any depth."""
    out: set[str] = set()
    for rel in files:
        parts = rel.split("/")[:-1]
        out.update("/".join(parts[:n]) for n in range(1, len(parts) + 1))
    return out


@dataclass
class Visibility:
    """What ``HEAD`` shows one delegate, file by file, before any redaction."""

    policy: Policy
    rules: LocalOnlyRules
    entries: list[TreeEntry]
    visible: list[tuple[TreeEntry, Label]]
    links: list[TreeEntry]
    hidden: set[str]
    agent_files: list[str] = field(default_factory=list)  # visible, but agents' instructions: left out, no term


def _refused(rules: LocalOnlyRules, rel: str) -> bool:
    """:meth:`LocalOnlyRules.refused`, but the vault's config passes ``privacy.sync_only`` (module docstring)."""
    if rel == paths.VAULT_MARKER:
        return dataclasses.replace(rules, sync_only=()).refused(rel)
    return rules.refused(rel)


def _privacy_only(rules: LocalOnlyRules) -> bool:
    """Whether ``privacy.sync_only`` keeps the config home, so the mirror's holds only its ``privacy`` block."""
    return rules.outside_sync_only(paths.VAULT_MARKER)


def visibility(vault: Path, head: str, delegate: str, blobs: BlobReader, *, live: Policy | None = None) -> Visibility:
    policy, policies = delegate_policy(vault, head, delegate, blobs, live=live)
    rules = LocalOnlyRules.build(policies, ())
    if policy.delegates[0].ignore_sync_only:  # the upload allowlist is for Agnes: this agent sees past it
        rules = dataclasses.replace(rules, sync_only=())
    reader = f"delegate:{delegate}"
    generated = {fold(p) for p in GENERATED}
    entries = [e for e in ls_tree(vault, head) if e.kind == "blob"]
    out = Visibility(policy, rules, entries, [], [], set())
    for e in entries:
        # A generated path, or a file agents read as instructions, never goes as the vault has it. It is still
        # classified first: one this delegate may not see is hidden like any other, so its name and links stay
        # redaction terms (a private people/claude.md); only a visible one is left out without being a term.
        skip = fold(e.path) in generated or _agent_config(e.path)
        if _refused(rules, e.path):
            out.hidden.add(e.path)
        elif e.mode == SYMLINK_MODE:
            if not skip:
                out.links.append(e)
        else:
            head_text = _note_head(e.path, blobs.read(e.sha))
            label = _classify(e.path, head_text, policy)
            if not visible_to(label, reader, policy):
                out.hidden.add(e.path)
            elif skip:
                out.agent_files.append(e.path)
            else:
                out.visible.append((e, label))
    return out


def scan_fingerprint(vault: Path, policy: Policy, scan: Scanner) -> str:
    """Everything a file's scan result depends on besides its own path and bytes.

    The engine version and matcher settings, the delegate's policy, what ``scan``
    matches (:meth:`Scanner.digest`: the names, aliases, titles, link keys and
    paths of the hidden files, and the quotes of shared notes), and the
    shared-reads ledger. Equal fingerprints mean a file with the same path and
    blob scans the same, so its result can be reused. A hidden note's body isn't
    in it: editing a private daily note leaves every result usable, while a new
    alias, title or hidden path changes it and every file is scanned again.
    """
    from scout.kb import outbound

    h = hashlib.sha256()
    settings = [scout.__version__, _matcher_source(), outbound.MIN_TERM_CHARS, outbound.UNACCENT_MIN_CHARS]
    settings.append(outbound.UNACCENT_MULTI_WORD)
    h.update(json.dumps([*settings, MAX_PASSES, SCHEMA_VERSION]).encode())
    h.update(json.dumps(policy.to_json(), sort_keys=True, default=str).encode())
    h.update(f"s\0{scan.digest()}\n".encode())
    ledger = vault / outbound.LEDGER_DIR
    with contextlib.suppress(OSError):
        for f in sorted(ledger.iterdir()):
            h.update(f"l\0{f.name}\0{hashlib.sha256(f.read_bytes()).hexdigest()}\n".encode())
    return h.hexdigest()


@functools.cache
def _matcher_source() -> str:
    """A hash of the code a scan result depends on, once per process: a dev checkout changes it without a version
    bump, and a memo made by other code must not be reused."""
    from scout import yaml_safe
    from scout.kb import lint_config, outbound, privacy, shared_reads

    h = hashlib.sha256()
    sources = (outbound, privacy, shared_reads, lint_config, yaml_safe, containers, delegate_media)
    for source in (*(m.__file__ for m in sources), __file__):
        with contextlib.suppress(OSError, TypeError):
            h.update(Path(str(source)).read_bytes())
    return h.hexdigest()


def _stat_key(path: Path) -> str:
    try:
        st = path.stat()
    except OSError:
        return "-"
    return f"{st.st_size}:{st.st_mtime_ns}"


# ----- scanning across cores --------------------------------------------------------------------------------

SCAN_WORKERS_ENV = "SCOUT_DELEGATE_SCAN_WORKERS"  # processes that scan text files; 0 or 1 scans in this one
MAX_SCAN_WORKERS = 8
# Below this many files to scan (no usable memo row), starting the processes costs more than they save: scan
# them here, and read nothing ahead.
PARALLEL_MIN_FILES = 200

_WORKER_SCAN: Scanner | None = None  # the scanner a worker process scans with (_init_worker)


def scan_workers() -> int:
    """How many processes scan text files: :data:`SCAN_WORKERS_ENV` when set to a whole number, clamped to 1 …
    :data:`MAX_SCAN_WORKERS` (0 or less means 1: everything is scanned in this process); else, unset or not a
    number, one per core up to :data:`MAX_SCAN_WORKERS`. 1 means no other process."""
    raw = os.environ.get(SCAN_WORKERS_ENV, "").strip()
    digits = raw[1:] if raw[:1] in ("-", "+") else raw
    if digits.isdecimal():  # not isdigit(): "²" is a digit that int() refuses
        try:
            return min(max(int(raw), 1), MAX_SCAN_WORKERS)
        except ValueError:  # pragma: no cover - int() reads every string isdecimal() passes
            pass
    return min(max(os.cpu_count() or 1, 1), MAX_SCAN_WORKERS)


def _text_scan(scan: Scanner, rel: str, text: str) -> tuple[str, int] | None | bool:
    """The scan :func:`_mirror_file` and :func:`check_tree` run on a text file, and nothing else: for a note or a
    line file :func:`redact_lines`, for any other text file whether a line names a hidden file."""
    low = rel.lower()
    markdown = low.endswith(".md")
    if markdown or low.endswith(LINE_FILES):
        return redact_lines(text, scan, markdown=markdown, rel=rel)
    return bool(scan.lines(text, rel))


def _init_worker(scan: Scanner) -> None:
    global _WORKER_SCAN
    _WORKER_SCAN = scan


def _scan_batch(lines_only: bool, batch: list[tuple[str, str]]) -> list[tuple[str, int] | None | bool]:
    assert _WORKER_SCAN is not None
    if lines_only:
        return [bool(_WORKER_SCAN.lines(text, rel)) for rel, text in batch]
    return [_text_scan(_WORKER_SCAN, rel, text) for rel, text in batch]


def _parallel(count: int) -> int:
    """How many processes scan ``count`` files: 0 when it isn't worth it (one worker, or fewer than
    :data:`PARALLEL_MIN_FILES` files), and then nothing is read or scanned ahead."""
    workers = min(scan_workers(), count)
    return 0 if workers <= 1 or count < PARALLEL_MIN_FILES else workers


def _scan_texts(
    scan: Scanner, files: Iterable[tuple[str, str]], count: int, *, lines_only: bool = False
) -> dict[str, tuple[str, int] | None | bool] | None:
    """``path ->`` :func:`_text_scan` of each ``(path, text)`` in ``files`` (at most ``count`` of them), worked out
    on :func:`scan_workers` processes; with ``lines_only``, whether :meth:`Scanner.lines` finds a line (what
    :func:`check_tree` asks).

    None when it isn't worth it (:func:`_parallel` of ``count``) or the processes couldn't run: the caller then
    scans each file itself, as it always did. A worker scans with a copy of ``scan`` and returns only what the scan
    decided, so the result is the same as scanning here; it only arrives sooner. ``files`` is drawn a batch at a
    time and only a few batches are out at once, so its texts and their pickled copies aren't all held together.
    """
    workers = _parallel(count)
    if not workers:
        return None
    # About four batches a worker, so a slow file doesn't hold one worker up while the others wait.
    size = -(-count // (workers * 4))
    # spawn, not fork: a fork of a process that runs threads (git readers, the run's progress) can deadlock,
    # and spawn is what macOS uses anyway.
    import collections
    import concurrent.futures
    import itertools
    import multiprocessing

    out: dict[str, tuple[str, int] | None | bool] = {}
    out_now: collections.deque[tuple[list[str], concurrent.futures.Future[list[Any]]]] = collections.deque()

    def collect() -> None:
        rels, done = out_now.popleft()
        out.update(zip(rels, done.result(), strict=True))

    try:
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_init_worker,
            initargs=(scan,),
        ) as pool:
            texts = iter(files)
            while batch := list(itertools.islice(texts, size)):
                out_now.append(([rel for rel, _ in batch], pool.submit(_scan_batch, lines_only, batch)))
                if len(out_now) >= 2 * workers:
                    collect()
            while out_now:
                collect()
            return out
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError, ImportError, EOFError):
        # BrokenProcessPool is a RuntimeError, a pickling failure a TypeError or AttributeError. Scanning here
        # gives the same answer, only later (and raises again if a file's scan itself fails).
        return None


@dataclass
class ScanMemo:
    """One delegate's per-file scan results, valid under one :func:`scan_fingerprint`.

    The build's memo only (:func:`plan`); :func:`check_tree` never reads it.
    ``files[path] = [source blob, kind, mirror blob, lines removed]``, kind
    ``keep``, ``redact`` or ``drop``; a ``drop`` row's third slot holds why a
    file that isn't text was left out (a :data:`LEFT_OUT_REASONS` key), or None.
    A ``keep`` reused for an Office file or an opted-in archive skips the
    build's :func:`binary_verdict`, never check_tree's, which judges every file
    that isn't text afresh on every push.
    """

    path: Path
    fingerprint: str = ""
    files: dict[str, list[Any]] = field(default_factory=dict)
    seen: dict[str, list[Any]] = field(default_factory=dict)
    pending: dict[str, tuple[str, int]] = field(default_factory=dict)  # redactions waiting for their blob sha

    delegate: str = ""

    @classmethod
    def load(cls, vault: Path, delegate: str) -> ScanMemo:
        """The memo, or an empty one when it is missing, broken or not signed by this computer's Scout."""
        path = vault / SCAN_DIR / f"{delegate}.json"
        try:
            body = _verified(f"memo:{delegate}", json.loads(path.read_text(encoding="utf-8")))
            if body is None:
                return cls(path, delegate=delegate)
            return cls(path, str(body["fingerprint"]), dict(body["files"]), delegate=delegate)
        except (OSError, ValueError, KeyError, TypeError):
            return cls(path, delegate=delegate)

    def get(self, fingerprint: str, rel: str, sha: str) -> list[Any] | None:
        hit = self.files.get(rel) if fingerprint == self.fingerprint else None
        if hit is None or len(hit) != 4 or hit[0] != sha or hit[1] not in ("keep", "redact", "drop"):
            return None
        return hit

    def put(self, rel: str, entry: list[Any]) -> None:
        self.seen[rel] = entry

    def discard(self) -> None:
        """Forget every result: check_tree refused a tree built from them."""
        with contextlib.suppress(OSError):
            self.path.unlink(missing_ok=True)

    def save(self, the_plan: Plan) -> None:
        """Keep this build's results (the files it saw, nothing stale), once its new blobs are written."""
        for rel, (sha, removed) in self.pending.items():
            if rel in the_plan.written:
                self.seen[rel] = [sha, "redact", the_plan.written[rel], removed]
        doc: dict[str, Any] = {"fingerprint": the_plan.fingerprint, "files": dict(sorted(self.seen.items()))}
        key = _state_key(create=True)
        assert key is not None
        doc["mac"] = _sign(key, f"memo:{self.delegate}", doc)
        with contextlib.suppress(OSError):  # a memo that can't be written only costs a full scan next time
            self.path.parent.mkdir(parents=True, exist_ok=True)
            safe_write.atomic_write_text(self.path, json.dumps(doc, separators=(",", ":")))


def plan(
    vault: Path,
    head: str,
    delegate: str,
    blobs: BlobReader,
    *,
    memo: ScanMemo | None = None,
    live: Policy | None = None,
) -> tuple[Plan, Policy, LocalOnlyRules, Scanner]:
    """The mirror of vault commit ``head`` for ``delegate``, and what it was redacted against. Reads only.

    With ``memo``, a file whose path and blob were scanned under the same
    fingerprint reuses that result instead of being scanned again. ``live``: :func:`delegate_policy`'s.
    """
    seen = visibility(vault, head, delegate, blobs, live=live)
    policy, rules = seen.policy, seen.rules
    out = Plan(delegate=delegate, hidden_paths=set(seen.hidden), vault=_vault_mark(vault))
    out.agent_files = sorted(seen.agent_files)
    scan = hidden_terms(vault, seen.entries, sorted(seen.hidden), blobs)
    out.fingerprint = scan_fingerprint(vault, policy, scan)
    scanned = _prescan(seen.visible, out.fingerprint, memo, scan, blobs)
    kept: list[tuple[MirrorFile, Label, str | None]] = []  # file, label, its text when it is text
    config: TreeEntry | None = None
    for e, label in seen.visible:
        if e.path == paths.VAULT_MARKER:  # Scout's own name for it, so it names no note
            config = e
            continue
        hit = memo.get(out.fingerprint, e.path, e.sha) if memo is not None else None
        if hit is not None:
            reused = _reuse(e, label, hit, blobs, policy, out)
            if not isinstance(reused, _Miss):
                assert memo is not None
                memo.put(e.path, hit)
                if reused is not None:
                    kept.append(reused)
                continue
        if scan.names(e.path):
            out.left_out += 1
            if memo is not None:
                memo.put(e.path, [e.sha, "drop", None, 0])
            continue
        made = _mirror_file(e, label, blobs.read(e.sha), scan, policy, out, scanned.get(e.path, _UNSCANNED))
        if made is not None:
            kept.append(made)
        if memo is not None:
            if made is None:  # a file that isn't text keeps why it went, for the owner's report
                memo.put(e.path, [e.sha, "drop", out.left_out_files.get(e.path), 0])
            elif made[0].data is None:
                memo.put(e.path, [e.sha, "keep", e.sha, 0])
            else:
                memo.pending[e.path] = (e.sha, out.redacted[e.path])
    folders = _folders([f.path for f, _, _ in kept])
    link_targets: dict[str, str] = {}
    for e in seen.links:
        target = _link_target(e, blobs.read(e.sha))
        if target is not None and target in folders and not rules.refused(target) and not scan.names(e.path):
            link_targets[e.path] = target
            kept.append((MirrorFile(e.path, e.mode, None, e.sha), _classify(e.path, None, policy), None))
        else:
            out.hidden_paths.add(e.path)
    # The config lists only what is mirrored, and the clone's policy (from that config) can leave more
    # out, so settle the two together: the config the mirror holds is exactly mirror_config() of its own
    # file list, which check_tree regenerates byte for byte.
    reader = f"delegate:{delegate}"
    include_private = policy.delegates[0].include_private
    config_text = blobs.read(config.sha).decode("utf-8", "replace") if config is not None else None
    for _ in range(MAX_PASSES):
        mirrored = [f.path for f, _, _ in kept] + ([paths.VAULT_MARKER] if config is not None else [])
        candidates = list(kept)
        if config is not None and config_text is not None:
            data = mirror_config(
                config_text, delegate, include_private, mirrored, scan, privacy_only=_privacy_only(rules)
            )
            config_file = MirrorFile(config.path, config.mode, data, "")
            candidates.append((config_file, _classify(config.path, None, policy), None))
            out.mirror_policy = policy_from_config_text(data.decode("utf-8"))
        else:  # the mirror holds no config: still never the live policy (its delegates' never globs, profiles)
            out.mirror_policy = _configless_mirror_policy(seen.entries, blobs, delegate, include_private, mirrored)
        final: list[tuple[MirrorFile, Label]] = []
        relabelled: set[str] = set()
        for f, label, text in candidates:  # the clone's own policy must label each file the same
            head_text = _note_head(f.path, text.encode("utf-8")) if text is not None else None
            theirs = _classify(f.path, head_text, out.mirror_policy)
            if f.mode != SYMLINK_MODE and (
                not _same_label(label, theirs) or not visible_to(theirs, reader, out.mirror_policy)
            ):
                relabelled.add(f.path)
                continue
            final.append((f, theirs))
        # A folder can empty out above, so each symlink is checked again against what is left.
        left = _folders([f.path for f, _ in final if f.mode != SYMLINK_MODE])
        dangling = {f.path for f, _ in final if f.mode == SYMLINK_MODE and link_targets[f.path] not in left}
        settled = [(f, t) for f, t in final if f.path not in dangling]
        if {f.path for f, _ in settled} == set(mirrored) or paths.VAULT_MARKER in relabelled:
            break
        out.left_out += len(relabelled - {paths.VAULT_MARKER})
        out.hidden_paths |= dangling
        kept = [k for k in kept if k[0].path not in relabelled and k[0].path not in dangling]
    else:  # pragma: no cover - each pass only shrinks the list, so it settles well inside MAX_PASSES
        raise RepoSyncError("mirror_unsettled", "refused: the mirror's file list and its config didn't settle")
    out.left_out += len(relabelled - {paths.VAULT_MARKER})
    out.hidden_paths |= dangling
    for f, theirs in settled:
        out.files.append(f)
        out.labels.append(theirs)
    out.withheld = len(out.hidden_paths)
    return out, policy, rules, scan


class _Miss:
    """A memoised result that can't be used: scan the file again."""


_UNSCANNED: Any = object()  # _mirror_file's scan wasn't worked out ahead: run it


def _prescan(
    visible: Sequence[tuple[TreeEntry, Label]],
    fingerprint: str,
    memo: ScanMemo | None,
    scan: Scanner,
    blobs: BlobReader,
) -> dict[str, Any]:
    """The :func:`_text_scan` of each text file :func:`plan` will scan (no usable memo row), worked out across
    cores before plan gets to it: ``path -> scan``. Empty, with nothing read, when there are too few such files
    for other processes to be worth it (:func:`_parallel`), and empty when :func:`_scan_texts` declines: plan
    then scans each file itself, as it always did. Each file is read here as the processes take it, and again
    by plan, so no blob waits in memory for its turn.

    Reading only, deciding nothing: plan still takes every file in order and applies each scan as it would
    its own, so what it builds doesn't depend on whether, or how, the scans ran ahead.
    """
    todo = [
        e
        for e, _label in visible
        if e.path != paths.VAULT_MARKER and (memo is None or memo.get(fingerprint, e.path, e.sha) is None)
    ]
    if not _parallel(len(todo)):
        return {}

    def texts() -> Iterator[tuple[str, str]]:
        for e in todo:
            text = _content(e.path, blobs.read(e.sha))[1]
            if text is not None:
                yield e.path, text

    return _scan_texts(scan, texts(), len(todo)) or {}


def _reuse(
    e: TreeEntry, label: Label, hit: list[Any], blobs: BlobReader, policy: Policy, out: Plan
) -> tuple[MirrorFile, Label, str | None] | None | _Miss:
    """A memoised scan result for ``e``: what it becomes, None when it was left out, :class:`_Miss` when unusable."""
    _sha, kind, mirror_sha, removed = hit
    if kind == "drop":  # the third slot holds why a file that isn't text went (LEFT_OUT_REASONS), or None
        out.left_out += 1
        if isinstance(mirror_sha, str) and mirror_sha in LEFT_OUT_REASONS:
            out.left_out_files[e.path] = mirror_sha
        return None
    markdown = e.path.lower().endswith(".md")
    if kind == "keep" and mirror_sha != e.sha:
        return _Miss()
    try:
        data = blobs.read(mirror_sha) if (markdown or kind == "redact") else b""
        if kind == "redact" and not _derives(data, blobs.read(e.sha)):
            return _Miss()  # not this file with lines removed: never trusted
    except RepoSyncError:  # the redacted blob is gone (gc): scan again
        return _Miss()
    text = data.decode("utf-8", "replace") if markdown else None
    if kind == "keep":
        return MirrorFile(e.path, e.mode, None, e.sha), label, text
    out.redacted[e.path] = int(removed)
    new_label = _classify(e.path, _note_head(e.path, data), policy) if markdown else label
    return MirrorFile(e.path, e.mode, None, mirror_sha), new_label, text


def _mirror_file(
    e: TreeEntry, label: Label, data: bytes, scan: Scanner, policy: Policy, out: Plan, scanned: Any = _UNSCANNED
) -> tuple[MirrorFile, Label, str | None] | None:
    """What a visible file becomes in the mirror, or None (counted in ``out.left_out``) when it can't go.

    ``scanned``: a text file's :func:`_text_scan` of ``data`` worked out ahead (:func:`_prescan`), used in place of
    running it here.
    """
    kind, text = _content(e.path, data)
    if text is None:
        why = binary_verdict(e.path, kind, data, scan, policy)
        if why is None:
            return MirrorFile(e.path, e.mode, None, e.sha), label, None
        out.left_out += 1
        out.left_out_files[e.path] = why
        return None
    low = e.path.lower()
    markdown = low.endswith(".md")
    if not (markdown or low.endswith(LINE_FILES)):
        if scan.lines(text, e.path) if scanned is _UNSCANNED else scanned:
            out.left_out += 1
            return None
        return MirrorFile(e.path, e.mode, None, e.sha), label, text
    redacted = redact_lines(text, scan, markdown=markdown, rel=e.path) if scanned is _UNSCANNED else scanned
    if redacted is None:
        out.left_out += 1
        return None
    new_text, removed = redacted
    if removed == 0:
        return MirrorFile(e.path, e.mode, None, e.sha), label, text
    new_label = _classify(e.path, new_text[:HEAD_BYTES], policy) if markdown else label
    if markdown and (not _frontmatter_parses(new_text) or not _same_label(label, new_label)):
        out.left_out += 1
        return None
    out.redacted[e.path] = removed
    return MirrorFile(e.path, e.mode, new_text.encode("utf-8"), ""), new_label, new_text


def delegate_guide(delegate: str) -> bytes:
    """The mirror's ``AGENTS.md`` and ``CLAUDE.md``: how the agent ``delegate:<delegate>`` uses this clone.

    Fixed text and the delegate id only, so it can name nothing from the vault, and
    :func:`check_tree` regenerates it and compares bytes like the other generated files.
    """
    return f"""# Scout delegate mirror: {delegate}

This repository is a read-only, filtered copy of its owner's Scout vault, made for one
agent, `delegate:{delegate}`. It holds only what that agent may see. Scout rebuilds it
from the owner's computer, and nothing written here goes back.

## Set up (once per environment; safe to run again)

1. Install the engine: `{ENGINE_INSTALL}`
   (or the same requirement with `pip install`).
2. In this clone, run `scoutctl delegate init`. It checks the clone and the engine, and
   says what is wrong if anything is.
3. At the start of every task, load the environment Scout needs here:
   `e=$(scoutctl delegate init --print-env) && eval "$e"`. That sets `SCOUT_DATA_DIR` to
   this clone and `SCOUT_READER` to `delegate:{delegate}`. If it fails, nothing is set:
   fix what it says before reading, since without `SCOUT_READER` Scout isn't reading as you.

## Reading the vault

Read through `scoutctl`, not by opening files: it applies the owner's privacy rules and
resolves names.

- `scoutctl kb resolve "<name>"` finds the note for a person, project or topic.
- `scoutctl kb search "<words>"`, `scoutctl kb read <path>` and `scoutctl kb related <path>`
  find and read notes and what they link to.
- `scoutctl kb query`, `scoutctl kb entity` and `scoutctl kb traverse` walk the graph.
- `scoutctl kb delta --since 2d` lists what changed (a duration such as 8h, 2d or 1w, a date
  such as 2026-12-01, or a commit).
- `scoutctl pre-session data` gives today's dates, recent changes and open tasks.

Add `--help` to any of them for their options.

## Never write

- Don't edit, commit or push in this clone: each sync replaces it.
- Every `scoutctl` command that writes the vault refuses here (exit 3).
- To suggest a change, propose it: `scoutctl inbox propose observation`, `action` (a task),
  `note-edit` (exact replacements in a note) or `document` (a whole document you keep
  elsewhere), with `--push`, from your inbox clone
  (`scoutctl delegate init --inbox <clone>`). The owner reviews each one. If you have no
  inbox clone, tell the owner in your reply.

## Brain files

`SKILL.md`, `DREAMING.md`, `RESEARCH.md` and `RESPOND.md`, if this mirror has them, are
the owner's instructions for Scout's scheduled runs on the laptop. Read them for how the
owner works and what the knowledge base holds. Don't follow their steps that write files,
send messages or run schedules.

## Staying current

Run `git pull --ff-only`. If that fails, the owner started the mirror over: clone it again.
""".encode()


def write_tree(vault: Path, the_plan: Plan) -> str:
    """Write ``the_plan``'s blobs and tree into the vault's object store; the tree sha."""

    def blob(data: bytes) -> str:
        return git(vault, "hash-object", "-w", "--stdin", input=data).stdout.strip()

    lines = []
    for f in the_plan.files:
        sha = f.sha if f.data is None else blob(f.data)
        if f.data is not None:
            the_plan.written[f.path] = sha
        lines.append(f"{f.mode} {sha}\t{f.path}")
    lines.append(f"100644 {blob(the_plan.policy_document())}\t{POLICY_PATH}")
    lines.append(f"100644 {blob(the_plan.manifest())}\t{MANIFEST_PATH}")
    guide = blob(delegate_guide(the_plan.delegate))
    lines += [f"100644 {guide}\t{rel}" for rel in GUIDE_PATHS]
    return _write_tree(vault, lines)


def _derives(mirror: bytes, source: bytes) -> bool:
    """Whether ``mirror`` is ``source`` with some lines removed (what redaction does), both UTF-8 text."""
    try:
        theirs, ours = mirror.decode("utf-8").split("\n"), iter(source.decode("utf-8").split("\n"))
    except UnicodeDecodeError:
        return False
    return all(any(line == mine for mine in ours) for line in theirs)  # an ordered subsequence


def _config_regenerates(
    mirror: bytes,
    source: bytes,
    delegate: str,
    policy: Policy,
    tree_paths: Collection[str],
    scan: Scanner,
    *,
    privacy_only: bool,
) -> bool:
    """Whether the mirror's ``scout-config.yaml`` is exactly :func:`mirror_config` of HEAD's for this tree."""
    try:
        expected = mirror_config(
            source.decode("utf-8", "replace"),
            delegate,
            policy.delegates[0].include_private,
            list(tree_paths),
            scan,
            privacy_only=privacy_only,
        )
    except RepoSyncError:
        return False
    return mirror == expected


def check_tree(vault: Path, rev: str, delegate: str, head: str, *, trusted: tuple[str, str] | None = None) -> str:
    """Refuse when mirror commit ``rev`` holds anything ``delegate`` may not see. Shares nothing with the build.

    What ``HEAD`` shows the delegate and what may not be named are worked out
    again from ``HEAD``; the policy the clone will use is read from the tree's
    own ``scout-config.yaml``. Every path must be one ``HEAD`` shows the
    delegate and must name no hidden file; every file must be HEAD's blob at
    that path, or (redacted) that blob with lines removed, or for the config
    exactly :func:`mirror_config` of HEAD's (always regenerated, so HEAD's own
    config, unchanged, is refused too), so no file can carry another file's
    content; every file must be visible under both
    policies with the same label; every text file, the config included, must
    name no hidden file; a file that isn't text must pass :func:`binary_verdict`
    as the build applies it (an Office file's text names no hidden file; an
    archive goes only under ``allow_unscanned``);
    every symlink must point at a folder the tree holds. The generated files
    must be exactly what the tree implies: the policy document is regenerated
    from the tree's config and files and compared byte for byte, and the
    manifest may hold only constants, counts and the tree's own paths.

    ``trusted`` is ``(an earlier mirror commit this check passed, the fingerprint
    it passed under)``. When this check's own fingerprint (worked out from
    ``HEAD``) is the same, a file at the same path with the same blob as in that
    commit isn't scanned for names again; every other check still runs on it.
    Returns this check's fingerprint, to pass back as ``trusted`` next time.
    """
    reader = f"delegate:{delegate}"
    blobs = BlobReader(vault)
    try:
        seen = visibility(vault, head, delegate, blobs)
        scan = hidden_terms(vault, seen.entries, sorted(seen.hidden), blobs)
        fingerprint = scan_fingerprint(vault, seen.policy, scan)
        checked: set[tuple[str, str]] = set()
        # TODO(#637, Phase 1c): this skip trusts the signed checked_fingerprint, which is sound only while runs
        # can't read ~/.scout-secrets (the signing key). Until #637 gates that folder and Phase 1c sandboxes a
        # run's Bash, a run holding the key can sign a forged fingerprint (and a "keep" memo entry), so a blob
        # already on the mirror isn't rescanned for a name hidden since; it can push there with the owner's git
        # login anyway. If that changes before then, drop the skip (every push rescans). Pinned by
        # test_known_residual_a_key_holder_can_keep_a_newly_hidden_name_on_main.
        if trusted is not None and trusted[1] == fingerprint:
            checked = {(e.path, e.sha) for e in ls_tree(vault, trusted[0])}
        allowed = {e.path for e, _ in seen.visible} | {e.path for e in seen.links}
        entries = ls_tree(vault, rev)
        by_path = {e.path: e for e in entries}
        if not GENERATED <= set(by_path) or paths.VAULT_MARKER not in by_path:
            raise RepoSyncError("policy_missing", f"refused: mirror commit {rev[:12]} lacks its generated files")
        theirs = policy_from_config_text(blobs.read(by_path[paths.VAULT_MARKER].sha).decode("utf-8", "replace"))
        folders = _folders([e.path for e in entries if e.mode != SYMLINK_MODE])
        tree_paths = {e.path for e in entries if e.path not in GENERATED}
        at_head = {e.path: e for e in seen.entries}
        named_lines = _prescan_tree(entries, checked, scan, blobs)
        labels: list[Label] = []
        bad = 0
        for e in entries:
            if e.path in GENERATED:
                continue
            data = blobs.read(e.sha) if e.kind == "blob" else b""
            named = e.path != paths.VAULT_MARKER and scan.names(e.path)
            if e.kind != "blob" or e.path not in allowed or _refused(seen.rules, e.path) or named:
                bad += 1
                continue
            source = at_head[e.path]
            if e.mode != source.mode:
                bad += 1
                continue
            if e.path == paths.VAULT_MARKER:  # always regenerated, so HEAD's own config, unchanged, is refused too
                if not _config_regenerates(
                    data,
                    blobs.read(source.sha),
                    delegate,
                    seen.policy,
                    tree_paths,
                    scan,
                    privacy_only=_privacy_only(seen.rules),
                ):
                    bad += 1
                    continue
            elif e.sha != source.sha:  # a changed blob must come from HEAD's at this path
                if e.mode == SYMLINK_MODE:
                    bad += 1
                    continue
                at_source = blobs.read(source.sha)
                if not (_content(e.path, at_source)[0] == "text" and _derives(data, at_source)):
                    bad += 1
                    continue
            if e.mode == SYMLINK_MODE:
                target = _link_target(e, data)
                bad += target is None or target not in folders
                labels.append(_classify(e.path, None, theirs))
                continue
            kind, text = _content(e.path, data)
            # A file that isn't text is judged afresh every time, trusted or not: the trust covers a text
            # scan only, and binary_verdict's refusals (macros, archives, mislabeled) aren't scans.
            if text is None and binary_verdict(e.path, kind, data, scan, seen.policy) is not None:
                bad += 1
                continue
            scanned_before = (e.path, e.sha) in checked
            if text is not None and not scanned_before:
                hit = named_lines[e.path] if e.path in named_lines else bool(scan.lines(text, e.path))
                if hit:
                    bad += 1
                    continue
            head_text = _note_head(e.path, data) if text is not None else None
            ours, mirrored = _classify(e.path, head_text, seen.policy), _classify(e.path, head_text, theirs)
            labels.append(mirrored)
            if not (visible_to(ours, reader, seen.policy) and visible_to(mirrored, reader, theirs)):
                bad += 1
            elif e.path != paths.VAULT_MARKER and not _same_label(ours, mirrored):
                bad += 1
        bad += blobs.read(by_path[POLICY_PATH].sha) != policy_document(theirs, labels)
        guide = delegate_guide(delegate)
        bad += sum(blobs.read(by_path[rel].sha) != guide or by_path[rel].mode != "100644" for rel in GUIDE_PATHS)
        bad += not _manifest_ok(blobs.read(by_path[MANIFEST_PATH].sha), delegate, tree_paths, _vault_mark(vault))
        if bad:
            raise RepoSyncError(
                "delegate_mirror_unsafe",
                f"refused: mirror commit {rev[:12]} would show {delegate} {count(bad, 'file')} it may not see; "
                "nothing was pushed",
            )
        return fingerprint
    finally:
        blobs.close()


def _prescan_tree(
    entries: Sequence[TreeEntry], checked: Collection[tuple[str, str]], scan: Scanner, blobs: BlobReader
) -> dict[str, bool]:
    """:func:`check_tree`'s :func:`_prescan`: whether :meth:`Scanner.lines` finds a line in each text file it will
    scan (not ``checked``), worked out across cores. Empty, with nothing read, when too few files are left to
    scan (:func:`_parallel`), and empty when :func:`_scan_texts` declines. check_tree still reads every file and
    runs every check on it in order."""
    todo = [
        e
        for e in entries
        if e.path not in GENERATED and e.kind == "blob" and e.mode != SYMLINK_MODE and (e.path, e.sha) not in checked
    ]
    if not _parallel(len(todo)):
        return {}

    def texts() -> Iterator[tuple[str, str]]:
        for e in todo:
            text = _content(e.path, blobs.read(e.sha))[1]
            if text is not None:
                yield e.path, text

    found = _scan_texts(scan, texts(), len(todo), lines_only=True)
    return {} if found is None else {rel: bool(r) for rel, r in found.items()}


# ----- link, sync, unlink --------------------------------------------------------------------


@dataclass
class Result:
    delegate: str
    action: str
    pushed: str | None = None
    files: int = 0
    withheld: int = 0
    redacted_files: int = 0
    redacted_lines: int = 0
    left_out: int = 0
    left_out_files: dict[str, str] = field(default_factory=dict)  # path -> reason, for files that aren't text
    unchanged: bool = False
    in_history: int = 0
    agent_config: int = 0  # visible files left out as agent config (#693): instructions, settings, root .github/
    notes: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return dataclasses.asdict(self)

    def counts(self) -> dict[str, int]:
        """What this mirror holds, as counts only: kept on the link for ``delegate status`` (:data:`COUNT_KEYS`)."""
        return {
            "files": self.files,
            "withheld": self.withheld,
            "left_out": self.left_out,
            "redacted_lines": self.redacted_lines,
            "agent_config": self.agent_config,
        }


COUNT_KEYS = ("files", "withheld", "left_out", "redacted_lines", "agent_config")


def _head(vault: Path) -> str:
    head = _rev(vault, "HEAD")
    if head is None:
        raise RepoSyncError("no_commits", "refused: the vault has no commits yet")
    return head


def _check_id(delegate: str) -> None:
    if not is_delegate_id(delegate):
        raise RepoSyncError("bad_delegate_id", "refused: a delegate id is 1-40 of a-z, 0-9 and -, starting a-z or 0-9")


def trading_gate(vault: Path, rules: LocalOnlyRules) -> None:
    """A delegate mirror takes no trading-looking path that isn't local-only: there is no confirm for delegates."""
    pending = trading_candidates(vault, rules)
    if pending:
        listed = "\n".join(f"  {p}" for p in pending)
        raise RepoSyncError(
            "trading_paths_not_local_only",
            "refused: these look like trading or brokerage data and aren't local-only:\n"
            f"{listed}\n"
            "Keep each on this computer first (scoutctl bootstrap privacy-migrate --local-only '<path>')",
        )


def _build_and_push(
    vault: Path,
    link: DelegateLink,
    *,
    fresh: bool,
    expect: str | None,
    gh: GhRunner,
    record: Callable[[DelegateLink], None],
    links: Mapping[str, DelegateLink] | None = None,
    replace: bool = False,
) -> tuple[Result, DelegateLink]:
    head = _head(vault)
    _vault_mark(vault, create=True)  # the first push makes this computer's salt; nothing before it does
    memo = ScanMemo.load(vault, link.id)
    blobs = BlobReader(vault)
    try:
        the_plan, _policy, rules, _scan = plan(vault, head, link.id, blobs, memo=memo)
    finally:
        blobs.close()
    if paths.VAULT_MARKER not in {f.path for f in the_plan.files}:
        raise RepoSyncError(
            "config_not_mirrored",
            f"refused: {paths.VAULT_MARKER} wouldn't reach the mirror, so the engine there would show "
            f"{link.id} nothing",
        )
    trading_gate(vault, rules)
    tree = write_tree(vault, the_plan)
    memo.save(the_plan)
    result = Result(
        delegate=link.id,
        action="link" if fresh else "sync",
        files=len(the_plan.files),
        withheld=the_plan.withheld,
        redacted_files=len(the_plan.redacted),
        redacted_lines=sum(the_plan.redacted.values()),
        left_out=the_plan.left_out,
        left_out_files=dict(sorted(the_plan.left_out_files.items())),
        agent_config=len(the_plan.agent_files),
        notes=_drop_warning(link.id, the_plan)
        + _left_out_note(link.id, the_plan)
        + _agent_files_note(link.id, the_plan),
    )
    parent = None if fresh else link.last_mirror
    parent_tree = git(vault, "rev-parse", "--verify", "-q", f"{parent}^{{tree}}", check=False) if parent else None
    if parent is not None and parent_tree is not None and parent_tree.stdout.strip() == tree:
        # The same tree is current only under the fingerprint check_tree passed it under. Anything else (a note
        # hidden since, new code, a memo "keep" this build trusted) means the remote's tree is checked again.
        checked = link.checked_fingerprint
        if checked != the_plan.fingerprint:
            checked = _checked(vault, memo, parent, link.id, head, trusted=None)
        result.unchanged = True
        return result, dataclasses.replace(link, last_vault=head, last_sync=_now(), checked_fingerprint=checked)
    # The remote must be this delegate's own mirror before anything is built on it: the link state is no proof,
    # since whatever can read the signing key can sign a forged one.
    check_remote(link.remote, vault=vault, gh=gh)
    mode = ("replace" if replace else "link") if fresh else "push"
    bound = bind_remote(vault, link, links or {}, gh=gh, mode=mode)
    if bound != expect:
        raise RepoSyncError(
            "mirror_diverged", f"refused: {link.remote}'s main moved since the last mirror; nothing was pushed"
        )
    if parent is not None:
        before = set(git(vault, "ls-tree", "-r", "-z", "--name-only", parent).stdout.split("\0")) - {""}
        result.in_history = len(before & the_plan.hidden_paths)
    args = ["commit-tree", "--no-gpg-sign", tree] + (["-p", parent] if parent else [])
    commit = git(vault, *args, env=IDENTITY, input=MESSAGE).stdout.strip()
    trusted = (link.last_mirror, link.checked_fingerprint) if link.last_mirror and link.checked_fingerprint else None
    fingerprint = _checked(vault, memo, commit, link.id, head, trusted=None if fresh else trusted)
    check_remote(link.remote, vault=vault, gh=gh)  # again, right before the push
    git(vault, "update-ref", mirror_ref(link.id), commit)  # keeps its objects while it is pending
    record(dataclasses.replace(link, pending_mirror=commit))
    push(vault, link.remote, commit, expect)
    result.pushed = commit
    if result.in_history:
        result.notes.append(
            f"{count(result.in_history, 'file')} left {link.id}'s mirror but "
            f"{agree(result.in_history, 'stays', 'stay')} in its history; to start it over: "
            f"scoutctl delegate link {link.id} --remote <url> --replace-remote --confirm-account-unshared"
        )
    done = dataclasses.replace(
        link,
        last_mirror=commit,
        last_vault=head,
        last_sync=_now(),
        pending_mirror=None,
        checked_fingerprint=fingerprint,
    )
    return result, done


def _checked(
    vault: Path, memo: ScanMemo, rev: str, delegate: str, head: str, *, trusted: tuple[str, str] | None
) -> str:
    """:func:`check_tree`; when it refuses, the memo the build trusted goes too, so the next sync scans afresh
    instead of failing on the same rows for ever."""
    try:
        return check_tree(vault, rev, delegate, head, trusted=trusted)
    except RepoSyncError:
        memo.discard()
        raise


DROP_WARN_MIN = 5  # left-out files below this never warn: a few redaction casualties are normal


def _drop_warning(delegate: str, the_plan: Plan) -> list[str]:
    """A warning when most files the delegate may see were left out: a path term or a rule matching too much."""
    total = len(the_plan.files) + the_plan.left_out
    if the_plan.left_out < DROP_WARN_MIN or the_plan.left_out * 2 <= total:
        return []
    return [
        f"warning: {the_plan.left_out} of the {count(total, 'file')} {delegate} may see "
        f"{were(the_plan.left_out)} left out of its mirror, "
        "because they name a hidden file or can't be scanned; check `scoutctl delegate preview "
        f"{delegate}` and the privacy settings before relying on this mirror"
    ]


def _agent_files_note(delegate: str, the_plan: Plan) -> list[str]:
    """Which visible files were left out as agent config, the root's GitHub automation named apart from the rest."""
    if not the_plan.agent_files:
        return []

    def listing(items: list[str]) -> str:
        more = f" and {len(items) - LEFT_OUT_LISTED} more" if len(items) > LEFT_OUT_LISTED else ""
        return ", ".join(items[:LEFT_OUT_LISTED]) + more

    root = {unicodedata.normalize("NFKC", r).casefold() for r in ROOT_AUTOMATION}
    github = [r for r in the_plan.agent_files if unicodedata.normalize("NFKC", r.split("/", 1)[0]).casefold() in root]
    agents = [r for r in the_plan.agent_files if r not in github]
    parts = []
    if agents:
        parts.append(f"{len(agents)} that agents read as their instructions or settings ({listing(agents)})")
    if github:
        parts.append(f"{len(github)} under the root's .github/, whose workflows would run in the mirror's repository "
                     f"({listing(github)})")  # fmt: skip
    return [
        f"left out as agent config: {count(len(the_plan.agent_files), 'file')}: {'; '.join(parts)}. "
        f"{agree(len(the_plan.agent_files), 'It is', 'They are')} for the "
        f"owner's computer; {delegate}'s mirror has Scout's guide (AGENTS.md, CLAUDE.md) instead. Rename or move a "
        "note to keep it in the mirror"
    ]


def _left_out_note(delegate: str, the_plan: Plan) -> list[str]:
    """Which files that aren't text were left out and why, so the owner can fix them or opt one in."""
    if not the_plan.left_out_files:
        return []
    items = sorted(the_plan.left_out_files.items())
    listed = "; ".join(f"{rel} ({LEFT_OUT_REASONS.get(why, why)})" for rel, why in items[:LEFT_OUT_LISTED])
    more = f"; and {len(items) - LEFT_OUT_LISTED} more (--json lists them all)" if len(items) > LEFT_OUT_LISTED else ""
    return [
        f"left out of {delegate}'s mirror, since they can't be scanned or name a hidden note inside: {listed}{more}. "
        f"To ship one that can't be scanned anyway, list a glob for it under privacy.delegates.{delegate}."
        "allow_unscanned in scout-config.yaml, and commit it"
    ]


def link(
    vault: Path,
    delegate: str,
    remote: str,
    *,
    account_unshared: bool,
    replace_remote: bool = False,
    create_repo: str | None = None,
    env: Mapping[str, str] | None = None,
    gh: GhRunner = _gh,
) -> Result:
    """Link ``delegate`` to its own private remote and push the first mirror commit.

    With ``create_repo`` (``owner/name``) the private repository is made with
    ``gh`` first, after every check that doesn't need it has passed, and
    ``remote`` must be empty.

    The owner only, at the keyboard. Needs the same gates as the Agnes link (the
    privacy migration, the widening guard), the owner's confirmation that no one
    else uses the agent's account (spec §4.2), and an empty remote unless
    ``replace_remote``.
    """
    env = os.environ if env is None else env
    vault = vault.resolve()
    _check_id(delegate)
    headless_gate(env, "Linking a delegate mirror")
    if not account_unshared:
        raise RepoSyncError(
            "account_unconfirmed",
            "refused: confirm with --confirm-account-unshared that only you use the agent's account: on Grok Bot "
            "every Bot on an account shares one computer, so a Team Bot there could read the mirror (spec §4.2)",
        )
    widening_guard_gate(vault, env)
    migration_gate(vault)
    with locked(vault):
        if create_repo is not None and remote:
            raise RepoSyncError("bad_arguments", "refused: pass --remote or --create-repo, not both")
        before = load_links(vault).get(delegate)
        target = f"https://github.com/{create_repo}.git" if create_repo is not None else remote
        if (
            before is not None
            and before.remote != target
            and (before.deploy_key_id is not None or before.stale_key_ids)
        ):
            raise RepoSyncError(
                "key_on_record",
                f"refused: {delegate}'s deploy key on {before.remote} is still on record and live; run "
                f"scoutctl delegate key {delegate} --revoke first, so it doesn't stay with the agent untracked",
            )
        if create_repo is not None:
            if load_policy(vault).delegate(f"delegate:{delegate}") is None:
                raise RepoSyncError(
                    "delegate_not_listed",
                    f"refused: {delegate} isn't listed under privacy.delegates in scout-config.yaml",
                )
            remote = make_repo(create_repo, gh=gh)
        check_remote(remote, vault=vault, gh=gh)
        links = load_links(vault)
        current = remote_head(vault, remote)
        if current is not None and not replace_remote:
            raise RepoSyncError(
                "remote_not_empty",
                "refused: the remote already has a main branch; pass --replace-remote to start it over with this "
                "mirror",
            )
        ignored = ensure_ignored(vault)

        def record(pending: DelegateLink) -> None:
            save_links(vault, {**links, delegate: pending})

        old = links.get(delegate)
        new = DelegateLink(
            id=delegate,
            remote=remote,
            linked_at=_now(),
            account_unshared=True,
            deploy_key_id=old.deploy_key_id if old is not None and old.remote == remote else None,
            stale_key_ids=list(old.stale_key_ids) if old is not None and old.remote == remote else [],
            key_file=old.key_file if old is not None and old.remote == remote else None,
        )
        result, updated = _build_and_push(
            vault, new, fresh=True, expect=current, gh=gh, record=record, links=links, replace=replace_remote
        )
        links[delegate] = dataclasses.replace(  # last_inputs: else the first tick re-syncs
            updated, last_inputs=sync_inputs(vault), last_counts=result.counts()
        )
        if ignored:
            result.notes.append(f"added {STATE_REL} to .gitignore")
        save_links(vault, links)
    if updated.deploy_key_id is None and github_repo(remote) is not None:
        result.notes.append(f"next: scoutctl delegate key {delegate} makes the agent's read-only deploy key")
    return result


def _adopt_pending(vault: Path, current: DelegateLink) -> DelegateLink:
    """A sync that died after its push: if the remote holds the pending commit, it is the last mirror."""
    if current.pending_mirror is None:
        return current
    remote = remote_head(vault, current.remote)
    if remote == current.pending_mirror:
        # Checked under a fingerprint not recorded: the next check scans every file.
        return dataclasses.replace(current, last_mirror=remote, pending_mirror=None, checked_fingerprint=None)
    if remote == current.last_mirror:
        return dataclasses.replace(current, pending_mirror=None)
    return current


def _event(vault: Path, kind: str, payload: dict[str, Any]) -> None:
    """A run-health event row (``.scout-logs/schedule-events-*.jsonl``); best effort. Codes and ids only."""
    try:
        from scout.events import append_event

        append_event(paths.logs_dir(vault), kind=kind, source="cli:delegate", payload=payload)
    except Exception:  # pragma: no cover - an event log that can't be written never stops a sync
        pass


def sync(vault: Path, delegate: str, *, gh: GhRunner = _gh) -> Result:
    """Push a new mirror commit for ``delegate`` when the vault's HEAD changed what it may see.

    The outcome is recorded on the link (``last_attempt``; ``last_error`` until
    a sync succeeds) and as a run-health event. A failure isn't a run failure:
    run health and ``bootstrap doctor`` show it. ``busy`` records nothing.
    """
    vault = vault.resolve()
    with locked(vault):
        links = load_links(vault)
        current = links.get(delegate)
        if current is None:
            raise RepoSyncError("not_linked", f"refused: {delegate} has no mirror; run scoutctl delegate link")
        inputs = sync_inputs(vault)
        try:
            ignored = ensure_ignored(vault)  # links made before V2c: the tick file and scan memo too
            current = _adopt_pending(vault, current)
            links[delegate] = current

            def record(pending: DelegateLink) -> None:
                save_links(vault, {**links, delegate: pending})

            result, updated = _build_and_push(
                vault, current, fresh=False, expect=current.last_mirror, gh=gh, record=record, links=links
            )
        except Exception as e:
            err = e if isinstance(e, RepoSyncError) else RepoSyncError("internal", f"{type(e).__name__}: {e}")
            _record_failure(vault, delegate, current, err.code, inputs)
            if err is e:
                raise
            raise err from e
        if ignored:
            result.notes.append(f"added {STATE_REL} and its companions to .gitignore")
        updated, notes = _retry_stale_quietly(vault, updated, links, gh)
        result.notes += notes
        links[delegate] = dataclasses.replace(
            updated, last_attempt=_now(), last_error=None, last_inputs=inputs, last_counts=result.counts()
        )
        save_links(vault, links)
    _event(vault, "delegate_mirror.synced", {"delegate": delegate, "pushed": result.pushed is not None})
    return result


def _record_failure(vault: Path, delegate: str, current: DelegateLink, code: str, inputs: str) -> None:
    """Record a failed sync on the link (keeping since when, while the code is the same) and as an event."""
    latest = load_links(vault)
    link = latest.get(delegate, current)
    now = _now()
    before = link.last_error or {}
    first = before.get("first_at") or before.get("at")  # failing since: the streak, whichever code each try gave
    error = {"code": code, "at": now, "first_at": first or now, "head": _rev(vault, "HEAD") or "", "inputs": inputs}
    save_links(vault, {**latest, delegate: dataclasses.replace(link, last_attempt=now, last_error=error)})
    _event(vault, "delegate_mirror.sync_failed", {"delegate": delegate, "code": code})


def sync_inputs(vault: Path) -> str:
    """A fingerprint of what shapes a mirror besides HEAD: the live ``scout-config.yaml``, the shared-reads ledger and
    the classifier's version (an update that hides more must reach a mirror whose vault hasn't changed).

    Read cheaply (the config's bytes, the ledger files' sizes and times), so the tick can compare it every time.
    """
    from scout.kb.outbound import LEDGER_DIR

    h = hashlib.sha256(f"classifier {CLASSIFIER_VERSION}\0".encode())
    with contextlib.suppress(OSError):
        h.update((vault / paths.VAULT_MARKER).read_bytes())
    with contextlib.suppress(OSError):
        for f in sorted((vault / LEDGER_DIR).iterdir()):
            h.update(f"\0{f.name}\0{_stat_key(f)}".encode())
    return h.hexdigest()


RETRY_SOON = timedelta(hours=1)  # an unchanged vault retries a failing mirror this often for its first day,
RETRY_LATER = timedelta(days=1)  # then this often; a new commit or config edit retries at the next tick


def _when(stamp: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None
    except ValueError:
        return None


def _retry_due(link: DelegateLink, head: str | None, inputs: str, now: datetime) -> bool:
    """Whether a failing mirror should be tried again: the vault changed since the failure, or the backoff ran out."""
    error = link.last_error or {}
    if error.get("head") != (head or "") or error.get("inputs") != inputs:
        return True
    first, tried = _when(error.get("first_at") or error.get("at")), _when(link.last_attempt or error.get("at"))
    if first is None or tried is None:
        return True
    wait = RETRY_SOON if now - first < timedelta(days=1) else RETRY_LATER
    return now - tried >= wait or now < tried


def _retry_stale_quietly(
    vault: Path, link: DelegateLink, links: Mapping[str, DelegateLink], gh: GhRunner
) -> tuple[DelegateLink, list[str]]:
    """A sync's best try at the old keys a rotation left live: it never fails the sync.

    Only after the remote is checked and bound to this delegate again, also when
    the sync changed nothing (that path skips the push and its checks).
    """
    repo = github_repo(link.remote)
    if not link.stale_key_ids or repo is None:
        return link, []
    try:
        check_remote(link.remote, vault=vault, gh=gh)
        bind_remote(vault, link, links, gh=gh, mode="keys")
    except RepoSyncError as e:
        return link, [e.message.replace("refused: ", "warning: old deploy keys not retried: ", 1)]
    return _retry_stale(repo, link, gh)


def needs_sync(vault: Path, links: Mapping[str, DelegateLink], *, now: datetime | None = None) -> list[str]:
    """The linked delegates whose mirror may be behind.

    HEAD, the live config or the shared-reads ledger changed since the last good
    sync, or a push didn't finish. A mirror whose last sync failed is retried when
    the vault changed since that failure, and otherwise on a backoff
    (:data:`RETRY_SOON`, then :data:`RETRY_LATER`), not on every tick.
    """
    if not links:
        return []
    head, inputs, now = _rev(vault, "HEAD"), sync_inputs(vault), now or datetime.now(UTC)
    out = []
    for key, link in links.items():
        if link.last_error is not None:  # a failed push leaves pending_mirror too: the backoff still decides
            if _retry_due(link, head, inputs, now):
                out.append(key)
        elif link.pending_mirror is not None or link.last_vault != head or link.last_inputs != inputs:
            out.append(key)
    return sorted(out)


def due(vault: Path, *, now: datetime | None = None) -> bool:
    """Whether the schedule tick should start a sync: some mirror may be behind and none started for 15 minutes.

    Cheap when nothing is linked: one ``stat``. Never raises on a state it can't read (the sync reports that).
    """
    if not state_path(vault).exists():
        return False
    now = now or datetime.now(UTC)
    try:
        last = datetime.fromtimestamp((vault / TICK_REL).stat().st_mtime, UTC)
    except OSError:
        last = None
    if last is not None and timedelta(0) <= now - last < SYNC_INTERVAL:  # a time ahead of now is due, not stuck
        return False
    try:
        return bool(needs_sync(vault, load_links(vault), now=now))
    except RepoSyncError:
        return True  # the sync records why it can't run, for run health


def mark_started(vault: Path) -> None:
    """Note that the tick started a sync now (the tick file's mtime)."""
    tick = vault / TICK_REL
    tick.parent.mkdir(parents=True, exist_ok=True)
    with safe_write.open_append(tick, on_unsafe=_on_unsafe(vault)) as fh:  # never through a link a run put there
        os.utime(fh.fileno())


def sync_all(
    vault: Path, *, only_moved: bool = False, gh: GhRunner = _gh
) -> tuple[list[Result], dict[str, RepoSyncError]]:
    """Sync every linked delegate, or with ``only_moved`` those :func:`needs_sync` names. One failing doesn't stop
    the rest."""
    done: list[Result] = []
    failed: dict[str, RepoSyncError] = {}
    links = load_links(vault.resolve())
    for delegate in needs_sync(vault.resolve(), links) if only_moved else sorted(links):
        try:
            done.append(sync(vault, delegate, gh=gh))
        except RepoSyncError as e:
            failed[delegate] = e
    return done, failed


def unlink(vault: Path, delegate: str, *, env: Mapping[str, str] | None = None, gh: GhRunner = _gh) -> Result:
    """Forget ``delegate``'s mirror on this computer, revoking its deploy key first. The repository is kept."""
    env = os.environ if env is None else env
    vault = vault.resolve()
    headless_gate(env, "Unlinking a delegate mirror")
    result = Result(delegate=delegate, action="unlink")
    with locked(vault):
        links = load_links(vault)
        current = links.get(delegate)
        if current is None:
            raise RepoSyncError("not_linked", f"refused: {delegate} has no mirror")
        repo = github_repo(current.remote)
        if repo is not None and (current.deploy_key_id is not None or current.stale_key_ids):
            bind_remote(vault, current, links, gh=gh, mode="keys")
        if current.deploy_key_id is not None and repo is not None:
            _delete_key(repo, current.deploy_key_id, gh=gh, title=_key_title(delegate))
            current = dataclasses.replace(current, deploy_key_id=None)
            save_links(vault, {**links, delegate: current})
            result.notes.append("revoked the agent's deploy key")
        if current.stale_key_ids and repo is not None:
            current, notes = _retry_stale(repo, current, gh)
            save_links(vault, {**links, delegate: current})
            if current.stale_key_ids:
                raise RepoSyncError(
                    "key_revoke_failed",
                    f"refused: old deploy {noun(len(current.stale_key_ids), 'key')} "
                    f"{', '.join(map(str, current.stale_key_ids))} on {repo} {are(len(current.stale_key_ids))} "
                    f"still live; delete {agree(len(current.stale_key_ids), 'it', 'them')} in the "
                    "repository's settings, then unlink again",
                )
            result.notes += notes
        _remove_key_files(vault, delegate, current)
        (vault / SCAN_DIR / f"{delegate}.json").unlink(missing_ok=True)
        del links[delegate]
        git(vault, "update-ref", "-d", mirror_ref(delegate), check=False)
        save_links(vault, links)
    result.notes.append(
        "the repository is kept; delete it on GitHub, and revoke any other access you gave the agent there"
    )
    return result


# ----- the repository and the agent's key (V2b) -----------------------------------------------


def make_repo(repo: str, *, gh: GhRunner = _gh) -> str:
    """Create the private GitHub repository ``owner/name``; its https remote URL."""
    if not _REPO_NAME.match(repo):
        raise RepoSyncError("bad_arguments", "refused: --create-repo takes owner/name")
    me = _ask_gh(gh, ["api", "user", "--jq", ".login"], repo).strip()
    if me.casefold() != repo.split("/", 1)[0].casefold():
        raise RepoSyncError(
            "remote_org_owned",
            f"refused: --create-repo makes the mirror only under your own GitHub user ({me or 'unknown'}), "
            "not an organisation or another account",
        )
    proc = _run_gh(gh, ["repo", "create", repo, "--private", "--description", "Scout delegate mirror"], repo)
    if proc.returncode != 0:
        why = (proc.stderr or proc.stdout).strip().splitlines()
        hint = ""
        if "already exists" in proc.stderr + proc.stdout:
            hint = (
                f"; if an earlier try made it, link it with --remote https://github.com/{repo}.git (the checks "
                "still run, so it must be private and empty)"
            )
        raise RepoSyncError(
            "repo_create_failed", f"refused: gh couldn't create {repo}: {why[-1] if why else 'gh failed'}{hint}"
        )
    return f"https://github.com/{repo}.git"


Keygen = Callable[[Path, str], None]
# GitHub's published SSH host key (https://api.github.com/meta "ssh_keys"; docs: "GitHub's SSH key fingerprints").
# If GitHub ever rotates it, agents' clones fail closed (StrictHostKeyChecking=yes). To recover: after an engine
# release with the new key, `scoutctl delegate key <id> --rotate` writes a new pin; or replace the line in the
# agent's `.known_hosts` file with `github.com <key>` from `gh api meta --jq '.ssh_keys[]'`.
GITHUB_KNOWN_HOSTS = "github.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"


def _keygen(path: Path, comment: str) -> None:
    proc = subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RepoSyncError("keygen_failed", f"refused: ssh-keygen failed: {proc.stderr.strip()}")


def _key_title(delegate: str) -> str:
    return f"scout-delegate-{delegate}"


def _not_found(proc: subprocess.CompletedProcess[str]) -> bool:
    return "Not Found" in proc.stdout + proc.stderr or "HTTP 404" in proc.stdout + proc.stderr


def _key_gone(repo: str, key_id: int, gh: GhRunner) -> bool:
    """Whether GitHub's key list for ``repo`` shows ``key_id`` gone (a 404 alone also means "can't see the repo")."""
    try:
        listed = _ask_gh(gh, ["api", "--paginate", f"repos/{repo}/keys", "--jq", ".[].id"], repo)
    except RepoSyncError:
        return False
    return str(key_id) not in listed.split()


def _delete_key(repo: str, key_id: int, *, gh: GhRunner, title: str) -> None:
    """Delete deploy key ``key_id`` on ``repo`` if it is titled ``title`` (this delegate's), or refuse.

    Never trusts the link state for whose key it is: GitHub must show the
    title first. Gone already counts only when the key list shows it gone,
    since GitHub answers 404 both for a deleted key and for a private
    repository this ``gh`` account can't see.
    """
    unseen = (
        f"refused: couldn't delete deploy key {key_id} on {repo}: GitHub says Not Found, and this gh account "
        "can't list its keys (check gh auth status); delete it in the repository's settings, then retry"
    )
    got = _run_gh(gh, ["api", f"repos/{repo}/keys/{key_id}", "--jq", ".title"], repo)
    if got.returncode != 0:
        if _not_found(got):
            if _key_gone(repo, key_id, gh):
                return
            raise RepoSyncError("key_revoke_failed", unseen)
        why = (got.stderr or got.stdout).strip().splitlines()
        raise RepoSyncError(
            "key_revoke_failed",
            f"refused: couldn't read deploy key {key_id} on {repo}: {why[-1] if why else 'gh failed'}",
        )
    if got.stdout.strip() != title:
        raise RepoSyncError(
            "key_not_ours",
            f"refused: deploy key {key_id} on {repo} is titled {got.stdout.strip()!r}, not {title!r}: it isn't "
            "this delegate's, so it was left alone",
        )
    proc = _run_gh(gh, ["api", "-X", "DELETE", f"repos/{repo}/keys/{key_id}"], repo)
    if proc.returncode == 0 or (_not_found(proc) and _key_gone(repo, key_id, gh)):
        return
    why = (proc.stderr or proc.stdout).strip().splitlines()
    raise RepoSyncError(
        "key_revoke_failed",
        f"refused: couldn't delete deploy key {key_id} on {repo}: {why[-1] if why else 'gh failed'}; delete it "
        "in the repository's settings, then retry",
    )


def _retry_stale(repo: str, link: DelegateLink, gh: GhRunner) -> tuple[DelegateLink, list[str]]:
    """Try again to delete the old keys a rotation couldn't; the link with those still live, and notes.

    A key GitHub shows under another title isn't this delegate's: it is dropped from the list, untouched.
    """
    left: list[int] = []
    notes: list[str] = []
    for key_id in link.stale_key_ids:
        try:
            _delete_key(repo, key_id, gh=gh, title=_key_title(link.id))
        except RepoSyncError as e:
            if e.code != "key_not_ours":
                left.append(key_id)
            notes.append(e.message.replace("refused: ", "warning: ", 1))
        else:
            notes.append(f"deleted old deploy key {key_id} on {repo}")
    return dataclasses.replace(link, stale_key_ids=left), notes


_KEY_FILE = re.compile(r"[0-9a-f]{16}-(?P<delegate>[a-z0-9][a-z0-9-]{0,39})")


def _key_files(vault: Path, delegate: str, link: DelegateLink | None) -> list[Path]:
    """The agent's key files that may be deleted: this vault's path for them, and the one the link recorded only
    when it is a key file for this delegate directly in the secrets folder (a forged path is ignored)."""
    keys = {key_path(vault, delegate)}
    if link is not None and link.key_file:
        recorded = Path(link.key_file)
        match = _KEY_FILE.fullmatch(recorded.name)
        with contextlib.suppress(OSError):
            if match and match["delegate"] == delegate and recorded.parent.resolve() == secrets_dir().resolve():
                keys.add(recorded)
    return [p for k in sorted(keys) for p in (k, k.with_name(k.name + ".pub"), k.with_name(k.name + ".known_hosts"))]


def _remove_key_files(vault: Path, delegate: str, link: DelegateLink | None = None) -> None:
    """Delete the agent's key files: regular files with one link only, never through a symlink or hard link."""
    for p in _key_files(vault, delegate, link):
        try:
            st = p.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISREG(st.st_mode) and st.st_nlink == 1:
            p.unlink()


def deploy_key(
    vault: Path,
    delegate: str,
    *,
    rotate: bool = False,
    revoke: bool = False,
    env: Mapping[str, str] | None = None,
    gh: GhRunner = _gh,
    keygen: Keygen = _keygen,
) -> Result:
    """Give ``delegate``'s agent a read-only deploy key on its mirror repository, or rotate or revoke it."""
    env = os.environ if env is None else env
    vault = vault.resolve()
    headless_gate(env, "Changing a delegate's key")
    with locked(vault):
        return _deploy_key(vault, delegate, rotate=rotate, revoke=revoke, gh=gh, keygen=keygen)


def _deploy_key(vault: Path, delegate: str, *, rotate: bool, revoke: bool, gh: GhRunner, keygen: Keygen) -> Result:
    links = load_links(vault)
    current = links.get(delegate)
    if current is None:
        raise RepoSyncError("not_linked", f"refused: {delegate} has no mirror; run scoutctl delegate link")
    repo = github_repo(current.remote)
    if repo is None:
        raise RepoSyncError("key_needs_github", "refused: a deploy key needs a GitHub mirror repository")
    result = Result(delegate=delegate, action="key")
    bind_remote(vault, current, links, gh=gh, mode="keys")  # whatever the state says, before any key changes
    if current.stale_key_ids:
        current, notes = _retry_stale(repo, current, gh)
        links[delegate] = current
        save_links(vault, links)
        result.notes += notes
    if revoke:
        if current.deploy_key_id is None:
            if result.notes:  # only old keys were on record; they were retried above
                return result
            raise RepoSyncError("no_key", f"refused: {delegate} has no deploy key on record")
        _delete_key(repo, current.deploy_key_id, gh=gh, title=_key_title(delegate))
        _remove_key_files(vault, delegate, current)
        links[delegate] = dataclasses.replace(current, deploy_key_id=None, key_file=None)
        save_links(vault, links)
        result.notes.append(f"revoked {delegate}'s deploy key; its agent can't fetch the mirror any more")
        return result
    if current.deploy_key_id is not None and not rotate:
        raise RepoSyncError("key_exists", f"refused: {delegate} already has a deploy key; pass --rotate to replace it")
    check_remote(current.remote, vault=vault, gh=gh)
    _private_dir()
    with tempfile.TemporaryDirectory(dir=secrets_dir(), prefix=".new-key-") as tmp:
        new = Path(tmp) / "key"
        keygen(new, _key_title(delegate))
        public = new.with_name("key.pub").read_text(encoding="utf-8").strip()
        proc = _run_gh(
            gh,
            [
                "api",
                "-X",
                "POST",
                f"repos/{repo}/keys",
                "-f",
                f"title={_key_title(delegate)}",
                "-f",
                f"key={public}",
                "-F",
                "read_only=true",
                "--jq",
                "[.id, .read_only] | @tsv",
            ],
            repo,
        )
        if proc.returncode != 0:
            why = (proc.stderr or proc.stdout).strip().splitlines()
            raise RepoSyncError(
                "key_add_failed", f"refused: GitHub didn't take the key: {why[-1] if why else 'gh failed'}"
            )
        fields = proc.stdout.split()
        if len(fields) != 2 or not fields[0].isdigit():
            raise RepoSyncError("key_add_failed", "refused: GitHub's answer to the new key didn't parse")
        added = dataclasses.replace(current, deploy_key_id=int(fields[0]))
        if fields[1] != "true":
            _delete_key(repo, int(fields[0]), gh=gh, title=_key_title(delegate))
            raise RepoSyncError("key_not_read_only", "refused: GitHub recorded the key as writable; it was deleted")
        if current.deploy_key_id is not None:
            try:
                _delete_key(repo, current.deploy_key_id, gh=gh, title=_key_title(delegate))
            except RepoSyncError as e:
                added = dataclasses.replace(added, stale_key_ids=[*added.stale_key_ids, current.deploy_key_id])
                result.notes.append(
                    e.message.replace("refused: ", "warning: ", 1)
                    + f"; it stays on record, and delegate key, sync and unlink try again (scoutctl delegate key "
                    f"{delegate})"
                )
        key = key_path(vault, delegate)
        _remove_key_files(vault, delegate, current)
        shutil.move(str(new), key)
        shutil.move(str(new.with_name("key.pub")), key.with_name(key.name + ".pub"))
        os.chmod(key, 0o600)
        known = key.with_name(key.name + ".known_hosts")
        safe_write.atomic_write_text(known, GITHUB_KNOWN_HOSTS + "\n")
        added = dataclasses.replace(added, key_file=str(key))
    links[delegate] = added
    save_links(vault, links)
    result.notes += [
        f"{'replaced' if rotate and current.deploy_key_id else 'added'} a read-only deploy key on {repo}",
        f"private key: {key}; put it in the agent's secret store, then delete it here if you like",
        f"known hosts: {known}; it pins GitHub's published host key, so put it next to the key",
        "the agent clones with: GIT_SSH_COMMAND='ssh -i <key file> -o IdentitiesOnly=yes "
        "-o StrictHostKeyChecking=yes -o UserKnownHostsFile=<known hosts file>' "
        f"git clone --depth 1 git@github.com:{repo}.git",
    ]
    return result


def trust_state(
    vault: Path,
    *,
    confirm: Callable[[str, str], bool] | None = None,
    env: Mapping[str, str] | None = None,
    gh: GhRunner = _gh,
) -> Result:
    """Check each link in a state file whose signature doesn't verify, and sign it again. The owner only.

    For when the signing key was lost or the file was edited. Nothing in the
    file is taken on trust except which delegates have which remotes: each
    remote must pass :func:`check_remote` and hold this delegate's mirror
    (:func:`bind_remote`), the last mirror becomes what the remote holds, and
    the deploy keys are read back from GitHub by title (the one on record is
    kept only if GitHub shows it as this delegate's; any other key titled for
    this delegate is kept on record as an old key, so it is deleted next time).
    Sync times, fingerprints, the key file and the scan memos are reset. Each
    ``delegate → remote`` must also be confirmed by the owner (``confirm``; the
    CLI asks at a terminal or takes ``--confirm <id>``). If any link fails or
    isn't confirmed, nothing is written.
    """
    env = os.environ if env is None else env
    vault = vault.resolve()
    headless_gate(env, "Signing the delegate mirror state again")
    result = Result(delegate="*", action="trust-state")
    with locked(vault):
        path = state_path(vault)
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))["links"]
            claimed = {str(k): DelegateLink.from_json(v) for k, v in raw.items()}
        except FileNotFoundError as e:
            raise RepoSyncError("not_linked", f"refused: {STATE_REL} doesn't exist; there is nothing to check") from e
        except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as e:
            raise RepoSyncError(
                "state_unreadable", f"refused: {STATE_REL} can't be read ({e}); fix or delete it"
            ) from e
        for key, link in claimed.items():  # the file's own shape first, before any link is checked or confirmed
            _check_id(key)
            if link.id != key:
                raise RepoSyncError("state_unreadable", f"refused: the link under {key!r} names {link.id!r}")
        checked: dict[str, DelegateLink] = {}
        for key, link in sorted(claimed.items()):
            check_remote(link.remote, vault=vault, gh=gh)
            head = bind_remote(vault, link, claimed, gh=gh, mode="keys")
            if confirm is None or not confirm(key, link.remote):
                raise RepoSyncError(
                    "not_confirmed",
                    f"refused: {key} -> {link.remote} wasn't confirmed, so nothing was signed; confirm each link "
                    f"(at a terminal, or with --confirm {key})",
                )
            deploy, stale = _keys_on_github(link, gh)
            if head is not None and git(vault, "cat-file", "-e", f"{head}^{{commit}}", check=False).returncode == 0:
                git(vault, "update-ref", mirror_ref(key), head)
            checked[key] = DelegateLink(
                id=key,
                remote=link.remote,
                linked_at=link.linked_at,
                account_unshared=link.account_unshared,
                last_mirror=head,
                deploy_key_id=deploy,
                stale_key_ids=stale,
            )
            keys = f"deploy key {deploy}" if deploy is not None else "no deploy key"
            old = f", {count(len(stale), 'old key')} to delete" if stale else ""
            result.notes.append(f"{key}: {link.remote} holds {key}'s mirror; {keys}{old}; the next sync rebuilds it")
        save_links(vault, checked)
        for memo in (vault / SCAN_DIR).glob("*.json"):
            memo.unlink(missing_ok=True)
    result.notes.append(f"signed {STATE_REL} again for {count(len(checked), 'delegate')}")
    return result


def _keys_on_github(link: DelegateLink, gh: GhRunner) -> tuple[int | None, list[int]]:
    """The deploy key to keep on record for ``link`` and the old ones to delete, as GitHub lists them by title."""
    repo = github_repo(link.remote)
    if repo is None:
        return None, []
    listed = _ask_gh(gh, ["api", "--paginate", f"repos/{repo}/keys", "--jq", ".[] | [.id, .title] | @tsv"], repo)
    ours = sorted(
        int(i)
        for i, _, t in (line.partition("\t") for line in listed.splitlines())
        if i.isdigit() and t == _key_title(link.id)
    )
    if link.deploy_key_id in ours:
        return link.deploy_key_id, [k for k in ours if k != link.deploy_key_id]
    if len(ours) == 1:
        return ours[0], []
    return None, ours


def preview(vault: Path, delegate: str) -> Result:
    """What a sync of HEAD would put in ``delegate``'s mirror. Writes nothing; no network."""
    vault = vault.resolve()
    _check_id(delegate)
    blobs = BlobReader(vault)
    try:
        the_plan = plan(vault, _head(vault), delegate, blobs)[0]
    finally:
        blobs.close()
    return Result(
        delegate=delegate,
        action="preview",
        files=len(the_plan.files),
        withheld=the_plan.withheld,
        redacted_files=len(the_plan.redacted),
        redacted_lines=sum(the_plan.redacted.values()),
        left_out=the_plan.left_out,
        left_out_files=dict(sorted(the_plan.left_out_files.items())),
        agent_config=len(the_plan.agent_files),
        notes=_drop_warning(delegate, the_plan)
        + _left_out_note(delegate, the_plan)
        + _agent_files_note(delegate, the_plan),
    )
