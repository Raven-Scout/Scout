"""``scoutctl backup``: a vault in one checked file, and that file back as a vault on another computer.

:func:`create` writes a ``.tar.gz`` holding, in this order:

- ``history.bundle``: every branch and commit of the vault's git repository, as ``git bundle`` writes it. Never the
  ``.git`` folder itself: its config can hold a password, and its hooks are programs.
- ``vault/…``: every file of the vault but the ones :func:`left_out` names, read as they are on disk, so edits
  nobody has committed come along.
- ``manifest.json``: each file's size and SHA-256, what was left out and what to sign in to again. It comes last,
  so a file that was cut short has none and is refused.

The new file is read back and checked in full, its git history unpacked, before it gets its name.

**Keys and sign-ins are never put in it** (:data:`KEY`, and ``~/.scout-secrets``, the keychain and Scout's settings
in the account, which are not in the vault at all). The backup names them, never their values. It does hold every
private note, and it isn't encrypted: the commands say so.

:func:`restore` unpacks beside the target, checks everything, and only then renames the result into place, so it
makes a whole vault or none. The target must be missing or empty: it never writes into a folder that holds
something. The file is treated as untrusted while it is read: only plain files with plain relative names, no
``.git`` at any depth, no link that leaves the vault, and nothing the manifest doesn't list.

:func:`activate` then does what an update does (``bootstrap.upgrade``), which writes this computer's paths into the
runner scripts, and sets up the scheduled jobs, unless this computer's Scout already runs from another vault.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import gzip
import hashlib
import json
import os
import platform
import re
import stat
import subprocess
import tarfile
import tempfile
import zlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Any

from scout import lost_runs, paths, safe_write, vault_maintenance
from scout.errors import ScoutError
from scout.plural import count

if TYPE_CHECKING:
    from scout.scripts.bootstrap import UpgradeResult

FORMAT = "scout-backup"
FORMAT_VERSION = 1
MANIFEST = "manifest.json"
HISTORY = "history.bundle"
VAULT = "vault"
MAX_MANIFEST_BYTES = 512 * 1024 * 1024
_GIT_TIMEOUT_S = 3600
_IN_MEMORY = 16 * 1024 * 1024
_CHUNK = 1024 * 1024
_DETACHED_REF = "refs/scout-restore/head"


class BackupError(ScoutError):
    """A backup that couldn't be made, read or restored, in words for the person."""


# ----- what stays out -----------------------------------------------------

# Why a path is left out. SKIP is never reported: it is rebuilt, or means something on this computer only.
SKIP = "skip"
KEY = "key"
LOCAL_SETTINGS = "local-settings"
CHECKPOINTS = "checkpoints"
NESTED_GIT = "nested-git"
OUTSIDE_LINK = "outside-link"
SPECIAL = "special"
STASH = "stash"
EXCLUDE = "exclude"

WHY: Mapping[str, str] = {
    KEY: "holds keys or passwords",
    LOCAL_SETTINGS: "settings for this computer, which can hold keys",
    CHECKPOINTS: "an experiment's checkpoints, which are large and can be made again",
    NESTED_GIT: "the git history of a repository inside your Scout folder (its files are in the backup)",
    OUTSIDE_LINK: "a link to something that isn't in the backup",
    SPECIAL: "not a file or a folder",
    STASH: "all but the newest of your git stashes",
    EXCLUDE: "your own list of files git ignores: without the history there is no repository to hold it",
}

_REBUILT = frozenset({".scout-cache", ".venv", "__pycache__", ".pytest_cache", ".DS_Store", ".localized"})
# In .scout-state: this computer's jobs, messages, links and locks. Another computer starts them afresh. Everything
# else there (the schedule, the merge bases of an upgrade, the id map) belongs to the vault and comes along.
# Most are in templates/.gitignore.tmpl for the same reason. The delegate state is signed with a key that stays out,
# so it could only be refused on another computer. pause.json: a vault paused for the move mustn't stay paused.
_HOST_STATE = re.compile(
    r"health-notify\.|telegram-sent\.jsonl|telegram-inbound$|repo-sync|research-pull|run-queue\.|broker-queue$"
    r"|delegate-|install-incomplete$|pause\.json$"
)


# Files that hold keys, and the copies editors, sync tools and people make of them (`.bak`, `~`, `.swp`, `(1)`, a temp
# name with a dot in front), never go in a backup. Matched on the case-folded name.
_KEY_NAME = re.compile(
    r"[.#~]*\.mcp\b.*\.json.*"
    r"|[.#~]*[._](?:netrc|git-credentials|pgpass)\b.*"
    r"|[.#~]*\.credentials\b.*\.json.*"
    r"|.*\.(?:pem|p12|pfx|ppk|jks|keystore)(?![a-z0-9]).*"
    r"|[.#~]*id_(?:dsa|ecdsa|ed25519)(?![a-z0-9]).*"
)
_NOT_A_KEY = (".md", ".pub", ".example", ".sample", ".template", ".tmpl", ".dist")
_KEY_FOLDERS = frozenset({".ssh", ".gnupg", ".aws"})
# These often hold a key and often don't (`talk.key` is a Keynote deck), so they go in, and the backup names them.
_MAYBE_KEY_NAME = re.compile(
    r"(?:.*[._-])?(?:credentials?|tokens?|secrets?|passwords?|client_secret.*|service[-_]account.*)(?:[._ -].*)?"
    r"\.(?:json|ya?ml|toml|ini|txt|csv)(?![a-z0-9]).*"
    r"|.*\.key(?![a-z0-9]).*|mcp\b.*\.json.*|\.(?:npmrc|pypirc)\b.*"
)


def _is_key(rel: str, secrets: str | None = None) -> bool:
    """Whether ``rel`` is a file or folder for keys. ``secrets``: the folder $SCOUT_SECRETS_DIR names in the vault."""
    from scout.repo_sync import is_secret_file

    folded = rel.casefold()
    parts = PurePosixPath(folded).parts
    if any(p.startswith(".scout-secrets") or p in _KEY_FOLDERS for p in parts):
        return True
    if secrets is not None and (folded == secrets.casefold() or folded.startswith(secrets.casefold() + "/")):
        return True
    name = parts[-1]
    # A temp file or editor's copy puts something in front: `..env.x1.tmp`, `.#.env`.
    if is_secret_file(rel) or is_secret_file("." + name.lstrip(".#~")) and name[0] in ".#~":
        return True
    return _KEY_NAME.fullmatch(name) is not None and not name.endswith(_NOT_A_KEY)


def _secrets_inside(vault: Path, env: Mapping[str, str]) -> str | None:
    """The vault path of the folder for keys, when $SCOUT_SECRETS_DIR puts it in the vault."""
    named = env.get("SCOUT_SECRETS_DIR")
    if not named:
        return None
    inside = os.path.relpath(os.path.realpath(named), os.path.realpath(vault))
    if inside == ".":
        raise BackupError("SCOUT_SECRETS_DIR is your Scout folder itself, so your keys can't be told from your notes")
    return None if inside == ".." or inside.startswith("../") else inside


def left_out(rel: str, secrets: str | None = None) -> str | None:
    """Why the vault path ``rel`` stays out of a backup, or None when it goes in."""
    parts = PurePosixPath(rel).parts
    name = parts[-1]
    if rel == ".git" or name in _REBUILT or name.endswith(".pyc"):
        return SKIP
    if name.casefold() == ".git":
        return NESTED_GIT
    if _is_key(rel, secrets):
        return KEY
    if parts[-2:] == (".claude", "settings.local.json"):
        return LOCAL_SETTINGS
    if len(parts) >= 4 and parts[-4:-2] == (".obsidian", "plugins") and name == "data.json":
        return LOCAL_SETTINGS
    if parts[0] == ".scout-state" and len(parts) == 2 and (_HOST_STATE.match(name) or name.endswith(".lock")):
        return SKIP
    if parts[0] == ".scout-logs" and len(parts) == 2 and (name.startswith(".") or name.endswith(".lock")):
        return SKIP  # the session lock and what a run keeps beside it
    if parts[:2] == ("knowledge-base", "lab") and len(parts) == 6 and parts[3] == "experiments":
        if name in ("checkpoints", ".tmp"):
            return CHECKPOINTS if name == "checkpoints" else SKIP
    return None


# ----- what to sign in to again -------------------------------------------

# By id: a backup carries only the ids, and these are the words of the engine that restores it.
AGAIN: Mapping[str, str] = {
    "claude": "Claude Code: run `claude auth login`. Every scheduled run needs it.",
    "claude-token": "The long-lived Claude token for scheduled runs: `scoutctl auth setup-token`.",
    "connectors": "Your tools: Slack, email and others you connected in Claude come back with your Claude account. "
    "Check them at https://claude.ai/settings/connectors.",
    "github": "GitHub: `gh auth login`.",
    "telegram": "Telegram: save the bot token and chat id again in ~/.scout-secrets (telegram-bot-token, "
    "telegram-chat-id).",
    "slack": "The Slack search token for event triggers: ~/.scout-secrets/slack-search-token.",
    "linear": "The Linear API key: ~/.scout-secrets/linear-api-key.",
    "agnes": "The sync with Agnes: `scoutctl repo link`. Unlink the old computer first.",
    "agents": "Copies for your own agents, and their inboxes: link each again with `scoutctl delegate`.",
    "limits": "Your own limits for scheduled runs: `scoutctl agent-runtime set-limit`.",
    "consent": "Which model providers may read your notes: a scheduled run on another provider asks again.",
}
_SECRET_IDS = {
    "telegram-bot-token": "telegram",
    "telegram-chat-id": "telegram",
    "slack-search-token": "slack",
    "linear-api-key": "linear",
    "agnes-knowledge-repo": "agnes",
    "delegate-mirrors": "agents",
}


def _names(folder: Path) -> list[str]:
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def sign_ins(vault: Path, *, home: Path, env: Mapping[str, str]) -> dict[str, list[str]]:
    """What the new computer needs again: ids of :data:`AGAIN`, and names. Looks only at what exists, never inside a
    key, except for the server names in ``.mcp.json``."""
    from scout import claude_auth
    from scout.agent_runtimes.resolve import default_runtime, slot_runtimes
    from scout.kb import hook_paths
    from scout.scripts.engine_pointer import state_dir

    ids = ["claude"]
    with contextlib.suppress(OSError):  # a locked keychain can't say
        if claude_auth.default_store(home).exists():
            ids.append("claude-token")
    enabled = _enabled_connectors(vault)
    if enabled:
        ids.append("connectors")
    if "github" in enabled:
        ids.append("github")
    secrets = Path(env["SCOUT_SECRETS_DIR"]) if env.get("SCOUT_SECRETS_DIR") else home / ".scout-secrets"
    held = [name for name in _names(secrets) if not name.startswith(".")]
    ids += [_SECRET_IDS[name] for name in held if name in _SECRET_IDS]
    owner = state_dir(home)
    if (owner / hook_paths.RUN_LIMITS_NAME).exists():
        ids.append("limits")
    if (owner / hook_paths.PROVIDER_CONSENT_NAME).exists():
        ids.append("consent")
    try:
        runtimes = {r or default_runtime(vault).runtime for r in slot_runtimes(vault).values()} - {"claude-code"}
    except Exception:  # noqa: BLE001 - a schedule that doesn't load is the doctor's to report
        runtimes = set()
    try:
        servers = json.loads((vault / ".mcp.json").read_text(encoding="utf-8")).get("mcpServers") or {}
        named = sorted(str(name) for name in servers)
    except (OSError, ValueError, AttributeError, TypeError):
        named = []
    return {
        "ids": list(dict.fromkeys(ids)),
        "secrets": [name for name in held if name not in _SECRET_IDS],
        "mcp_servers": named,
        "runtimes": sorted(runtimes),
    }


def _enabled_connectors(vault: Path) -> list[str]:
    from scout.yaml_safe import load_yaml

    try:
        config = load_yaml((vault / paths.VAULT_MARKER).read_text(encoding="utf-8"))
        return [str(name) for name in config["connectors"]["enabled"]]
    except Exception:  # noqa: BLE001 - a config that doesn't load is restored as it is, and the doctor says so
        return []


def _plain(text: object) -> str:
    """A name out of a backup, for the terminal: no control characters."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def again_lines(manifest: Mapping[str, Any]) -> list[str]:
    again = manifest.get("again")
    again = again if isinstance(again, dict) else {}

    def names(key: str) -> list[str]:
        value = again.get(key)
        return [_plain(v) for v in value] if isinstance(value, list) else []

    out = [AGAIN[i] for i in names("ids") if i in AGAIN]
    if servers := names("mcp_servers"):
        out.append(f"The MCP servers in .mcp.json, which holds their keys: write it again ({', '.join(servers)}).")
    out += [
        f"The agent {r}: install it, then `scoutctl agent-runtime install {r}` and sign it in."
        for r in names("runtimes")
    ]
    if others := names("secrets"):
        out.append(f"Other keys you kept in ~/.scout-secrets: {', '.join(others)}.")
    return out


# ----- git ----------------------------------------------------------------


def _git_command(repo: Path, args: tuple[str, ...]) -> tuple[list[str], dict[str, str]]:
    """git on ``repo`` and no other repository, starting no hook, file watcher or background upkeep."""
    quiet = ("core.hooksPath=/dev/null", "core.fsmonitor=false", "gc.auto=0", "maintenance.auto=false")
    argv = ["git", *(a for c in quiet for a in ("-c", c)), "-C", str(repo), *args]
    return argv, {**vault_maintenance._git_env(repo), "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"}


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    argv, env = _git_command(repo, args)
    try:
        proc = subprocess.run(
            argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="surrogateescape",
            timeout=_GIT_TIMEOUT_S, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as e:
        raise BackupError(f"git couldn't be run: {type(e).__name__}") from None
    if check and proc.returncode != 0:
        said = (proc.stderr or proc.stdout).strip().splitlines() or [f"exit {proc.returncode}"]
        raise BackupError(f"git {args[0]} failed: {_plain(said[-1])}")
    return proc


def _keys_in_history(vault: Path, secrets: str | None) -> list[str]:
    """The names of key files that any commit of the vault holds."""
    argv, env = _git_command(vault, ("rev-list", "--objects", "--all"))
    found: dict[str, None] = {}
    with subprocess.Popen(
        argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        assert proc.stdout is not None
        for line in proc.stdout:
            _, _, name = os.fsdecode(line.rstrip(b"\n")).partition(" ")
            if name and _is_key(name, secrets):
                found[name] = None
    if proc.returncode != 0:
        raise BackupError("git couldn't list the history of your Scout folder")
    return list(found)


def _exclude(vault: Path) -> str:
    """The owner's own ignore rules, which git keeps in its folder and no commit holds. Without them, the first run
    after a restore would commit what the owner kept out. "" when there are none."""
    if not (vault / ".git").exists():
        return ""
    path = vault / _git(vault, "rev-parse", "--git-path", "info/exclude").stdout.rstrip("\n")
    try:
        text = path.read_bytes().decode("utf-8", "surrogateescape")
    except FileNotFoundError:
        return ""
    except OSError as e:
        raise BackupError(f"can't read .git/info/exclude: {e.strerror}") from None
    return text if any(x.strip() and not x.startswith("#") for x in text.splitlines()) else ""


def _bundle(vault: Path, target: Path) -> dict[str, Any] | None:
    """The vault's history as a bundle at ``target``, and what to rebuild from it. None when it has no commit."""
    if not (vault / ".git").exists() or not _git(vault, "for-each-ref", "--count=1").stdout.strip():
        return None
    if _git(vault, "rev-parse", "--is-shallow-repository").stdout.strip() == "true":
        raise BackupError("the git history of your Scout folder is a shallow clone, which can't be backed up whole")
    commit = _git(vault, "rev-parse", "--verify", "-q", "HEAD^{commit}", check=False).stdout.strip()
    branch = _git(vault, "symbolic-ref", "-q", "HEAD", check=False).stdout.strip()
    _git(vault, "bundle", "create", "-q", str(target), "--all", *(["HEAD"] if commit else []))
    identity = {
        key: _git(vault, "config", "--local", "--get", key, check=False).stdout.strip()
        for key in ("user.name", "user.email")
    }
    remotes = _git(vault, "remote").stdout.split()
    return {"branch": branch, "commit": commit, "identity": identity, "remotes": remotes, "exclude": _exclude(vault)}


def _unbundle(bundle: Path, repo: Path, history: Mapping[str, Any], *, bare: bool = False) -> None:
    """Make ``repo`` a git repository holding ``bundle``, on the branch it was made on. git checks every object."""
    _git(repo, "init", "-q", "--template=", *(["--bare"] if bare else []))
    branch, commit = str(history.get("branch") or ""), str(history.get("commit") or "")
    refs = ["+refs/*:refs/*"]
    if commit and not branch:
        refs.append(f"+HEAD:{_DETACHED_REF}")
    if branch:  # first, so that the fetch fills the branch HEAD is on
        if not branch.startswith("refs/heads/"):
            raise BackupError("the backup's git history names no branch")
        _git(repo, "symbolic-ref", "HEAD", branch)
    _git(repo, "fetch", "-q", "--no-tags", "--update-head-ok", "--no-write-fetch-head", str(bundle), *refs)
    if commit and not branch:
        _git(repo, "update-ref", "--no-deref", "HEAD", _DETACHED_REF)
        _git(repo, "update-ref", "-d", _DETACHED_REF)
    now = _git(repo, "rev-parse", "--verify", "-q", "HEAD^{commit}", check=False).stdout.strip()
    if now != commit:
        raise BackupError("the backup's git history isn't the one it was made from")


def _put_back_beside_commits(repo: Path, history: Mapping[str, Any]) -> None:
    """The ignore rules, and the newest stash in the list `git stash` reads: a fetch brings only its commit."""
    if exclude := history.get("exclude"):
        info = repo / ".git" / "info"
        info.mkdir(exist_ok=True)
        safe_write.atomic_write_bytes(info / "exclude", str(exclude).encode("utf-8", "surrogateescape"))
    stash = _git(repo, "rev-parse", "-q", "--verify", "refs/stash", check=False).stdout.strip()
    if stash:
        about = _git(repo, "log", "-1", "--format=%s", stash).stdout.strip()
        _git(repo, "update-ref", "-d", "refs/stash")
        who = ("-c", "user.name=Scout", "-c", "user.email=scout@localhost")  # the list's log wants a name
        _git(repo, *who, "stash", "store", "-m", about, stash)


# ----- making one ---------------------------------------------------------


@dataclass
class Found:
    files: list[str] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)  # the empty ones: git and tar forget them
    links: dict[str, str] = field(default_factory=dict)  # relative, and inside the vault
    out: list[tuple[str, str]] = field(default_factory=list)  # (path, id of WHY)


def _link_target(vault: Path, rel: str, secrets: str | None) -> str | None:
    """The link's target relative to its own folder, or None when it leads out of the vault, or to what stays out."""
    raw = os.readlink(vault / rel)
    here = os.path.dirname(rel)
    inside = os.path.relpath(raw, vault) if os.path.isabs(raw) else os.path.normpath(os.path.join(here, raw))
    if inside == ".." or inside.startswith("../"):
        return None
    parts = PurePosixPath(inside).parts
    if any(left_out("/".join(parts[: n + 1]), secrets) is not None for n in range(len(parts))):
        return None
    return os.path.relpath(inside, here or ".")


def _walk(vault: Path, secrets: str | None) -> Found:
    found = Found()

    def visit(folder: str) -> bool:
        """Whether anything of ``folder`` goes in the backup."""
        any_in = False
        try:
            with os.scandir(vault / folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except FileNotFoundError:
            return False
        except OSError as e:
            raise BackupError(f"can't read the folder {_plain(folder) or vault}: {e.strerror}") from None
        for entry in entries:
            rel = f"{folder}/{entry.name}" if folder else entry.name
            why = left_out(rel, secrets)
            if why is not None:
                if why != SKIP:
                    found.out.append((rel, why))
            elif entry.is_symlink():
                try:
                    target = _link_target(vault, rel, secrets)
                except OSError:
                    continue  # gone since
                if target is None:
                    found.out.append((rel, OUTSIDE_LINK))
                else:
                    found.links[rel] = target
                    any_in = True
            elif entry.is_dir(follow_symlinks=False):
                if not visit(rel):
                    found.folders.append(rel)
                any_in = True
            elif entry.is_file(follow_symlinks=False):
                found.files.append(rel)
                any_in = True
            else:
                found.out.append((rel, SPECIAL))
        return any_in

    visit("")
    return found


# What a key looks like when someone wrote one into a note: the file is named, never the key.
_KEY_SHAPE = re.compile(
    rb"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}"
    rb"|xox[abposr]-[A-Za-z0-9-]{10,}|lin_api_[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16}|glpat-[A-Za-z0-9_-]{20,}"
    rb"|\d{8,}:[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-]))|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)


_OVERLAP = 256  # longer than the least each of those needs to match, so none hides across two chunks


def _copy(source: IO[bytes], sink: IO[bytes], look: Callable[[bytes], None] = lambda _: None) -> tuple[int, str]:
    size, digest, tail = 0, hashlib.sha256(), b""
    while chunk := source.read(_CHUNK):
        look(tail + chunk)
        tail = chunk[-_OVERLAP:]
        sink.write(chunk)
        digest.update(chunk)
        size += len(chunk)
    return size, digest.hexdigest()


def _add(tar: tarfile.TarFile, name: str, source: IO[bytes], st: os.stat_result) -> tuple[dict[str, Any], bool]:
    """Put ``source`` in the archive as it is read now, whatever else writes to it meanwhile. Returns its manifest
    entry, and whether something in it looks like a key."""
    keyish = False

    def look(piece: bytes) -> None:
        nonlocal keyish
        keyish = keyish or _KEY_SHAPE.search(piece) is not None

    with tempfile.SpooledTemporaryFile(max_size=_IN_MEMORY) as held:
        size, digest = _copy(source, held, look)
        info = tarfile.TarInfo(name)
        info.size, info.mtime = size, int(st.st_mtime)
        info.mode = 0o700 if st.st_mode & stat.S_IXUSR else 0o600
        held.seek(0)
        tar.addfile(info, held)
    return {"size": size, "sha256": digest}, keyish


@dataclass(frozen=True)
class Made:
    file: Path
    size: int
    manifest: dict[str, Any]
    looks_like_keys: list[str]


def default_file(home: Path, now: _dt.datetime) -> Path:
    return home / f"scout-backup-{now:%Y-%m-%d-%H%M%S}.tar.gz"


def create(
    vault: Path,
    file: Path,
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    history: bool = True,
    keys_in_history: bool = False,
    say: Callable[[str], None] = lambda _: None,
) -> Made:
    """Back ``vault`` up to ``file``, which must not exist. Holds the vault's session lock, so no run writes while it
    reads. The file appears under its name only once it has been read back and checked."""
    from scout.scripts.bootstrap_lock import LockBusyError, acquire_lock, release_lock

    vault = paths.resolve_path(vault)
    home = home or Path.home()
    file = Path(os.path.abspath(file.expanduser()))
    if not (vault / paths.VAULT_MARKER).is_file():
        raise BackupError(f"{vault} is not a Scout folder: it has no {paths.VAULT_MARKER}")
    if Path(os.path.realpath(file)).is_relative_to(vault):
        raise BackupError("put the backup outside your Scout folder: runs commit what they find in there")
    if not file.parent.is_dir():
        raise BackupError(f"there is no folder {file.parent}")
    if os.path.lexists(file):
        raise BackupError(f"{file} exists already, and a backup never replaces a file")
    lock = vault / ".scout-logs" / ".scout-session.lock"
    try:
        acquire_lock(lock)
    except LockBusyError:
        raise BackupError("a Scout run is going, and it may be writing. Try again when it has finished") from None
    try:
        # A private folder beside the target: the same disk, so the last step is a rename.
        with tempfile.TemporaryDirectory(prefix=".scout-backup-", dir=file.parent) as tmp:
            made = _write(
                vault, Path(tmp), home=home, env=os.environ if env is None else env,
                history=history, keys_in_history=keys_in_history, say=say,
            )  # fmt: skip
            release_lock(lock)  # the vault has been read
            say("Checking the backup…")
            check(made.file)
            try:
                os.link(made.file, file)  # unlike a rename, refuses a file made there meanwhile
            except FileExistsError:
                raise BackupError(f"{file} exists already, and a backup never replaces a file") from None
            except OSError:  # a disk without hard links, such as an exFAT stick
                if os.path.lexists(file):
                    raise BackupError(f"{file} exists already, and a backup never replaces a file") from None
                os.rename(made.file, file)
            return Made(file, made.size, made.manifest, made.looks_like_keys)
    except OSError as e:
        raise BackupError(f"couldn't write the backup: {e.strerror or e}") from None
    finally:
        release_lock(lock)


def _write(
    vault: Path,
    tmp: Path,
    *,
    home: Path,
    env: Mapping[str, str],
    history: bool,
    keys_in_history: bool,
    say: Callable[[str], None],
) -> Made:
    from scout import __version__

    git: dict[str, Any] | None = None
    bundle = tmp / HISTORY
    secrets = _secrets_inside(vault, env)
    if history:
        say("Reading the history of your notes…")
        try:
            git = _bundle(vault, bundle)
            old = _keys_in_history(vault, secrets) if git is not None and not keys_in_history else []
        except BackupError as e:
            raise BackupError(f"{e}. To back up your files without their history, add --without-history") from None
        if old:
            raise BackupError(
                f"your notes' history holds {count(len(old), 'file')} that can hold keys: "
                f"{', '.join(_plain(p) for p in old[:5])}. They are in old commits, even if the files are gone. "
                "Leave the history out with --without-history, or keep it, keys and all, with --keys-in-history"
            )
    say("Reading your notes…")
    found = _walk(vault, secrets)
    if git is not None and len(_git(vault, "stash", "list", "--format=%H", check=False).stdout.split()) > 1:
        found.out.append(("git stash", STASH))
    if git is None and _exclude(vault):
        found.out.append((".git/info/exclude", EXCLUDE))
    files: dict[str, dict[str, Any]] = {}
    keyish: list[str] = []
    archive = tmp / "backup.tar.gz"
    with tarfile.open(archive, "x:gz", format=tarfile.PAX_FORMAT, compresslevel=6) as tar:
        os.chmod(archive, 0o600)
        if git is not None:
            with bundle.open("rb") as source:
                git["bundle"], _ = _add(tar, HISTORY, source, os.fstat(source.fileno()))
            bundle.unlink()
        for rel in found.files:
            try:
                fd = os.open(vault / rel, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except FileNotFoundError:
                continue  # an editor's temp file, gone since
            except OSError as e:
                raise BackupError(f"can't read {_plain(rel)}: {e.strerror}. Nothing was backed up") from None
            with os.fdopen(fd, "rb") as source:
                st = os.fstat(fd)
                if stat.S_ISREG(st.st_mode):
                    files[rel], looks = _add(tar, f"{VAULT}/{rel}", source, st)
                    if looks or _MAYBE_KEY_NAME.fullmatch(PurePosixPath(rel).name.casefold()):
                        keyish.append(rel)
        manifest: dict[str, Any] = {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "scout_version": __version__,
            "made_at": _dt.datetime.now(_dt.UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
            "made_on": platform.system(),
            "vault": str(vault),
            "home": str(home),
            "history": git,
            "files": files,
            "folders": found.folders,
            "links": found.links,
            "left_out": [{"path": path, "why": why} for path, why in found.out],
            "again": sign_ins(vault, home=home, env=env),
        }
        data = json.dumps(manifest, indent=1, sort_keys=True).encode()
        info = tarfile.TarInfo(MANIFEST)
        info.size, info.mode = len(data), 0o600
        with tempfile.TemporaryFile() as held:
            held.write(data)
            held.seek(0)
            tar.addfile(info, held)
    with archive.open("rb") as done:
        os.fsync(done.fileno())
    return Made(archive, archive.stat().st_size, manifest, keyish)


# ----- reading one --------------------------------------------------------

Sink = Callable[[str, tarfile.TarInfo], "contextlib.AbstractContextManager[IO[bytes]]"]


def _vault_name(name: str) -> str:
    """The vault path of an archive member or manifest entry, refused unless it is a plain one that belongs there."""
    parts = name.split("/")
    if not name or "\0" in name or any(p in ("", ".", "..") or p.casefold() == ".git" for p in parts):
        raise BackupError(f"the backup holds a name that has no place in a Scout folder: {_plain(name)}")
    return name


def _read(file: Path, sink: Sink) -> dict[str, Any]:
    """Hand every file of the archive to ``sink`` and return the manifest, once all of them match it."""
    seen: dict[str, dict[str, Any]] = {}
    manifest: Any = None
    try:
        with gzip.open(file, "rb") as unpacked, tarfile.open(fileobj=unpacked, mode="r:") as tar:
            for member in tar:
                if manifest is not None:
                    raise BackupError("the backup has something after its end")
                source = tar.extractfile(member) if member.isreg() else None
                if source is None or member.name in seen:
                    raise BackupError(f"the backup holds something Scout never puts in one: {_plain(member.name)}")
                if member.name == MANIFEST:
                    if member.size > MAX_MANIFEST_BYTES:
                        raise BackupError("the backup's list of files is too big to be one")
                    manifest = json.loads(source.read())
                    continue
                if member.name != HISTORY:
                    top, _, rel = member.name.partition("/")
                    if top != VAULT:
                        raise BackupError(f"the backup holds something Scout never puts in one: {_plain(member.name)}")
                    _vault_name(rel)
                with sink(member.name, member) as out:
                    size, digest = _copy(source, out)
                seen[member.name] = {"size": size, "sha256": digest}
            while unpacked.read(_CHUNK):  # to the end, where gzip's own checksum covers the manifest too
                pass
    except (tarfile.TarError, gzip.BadGzipFile, EOFError, zlib.error, ValueError) as e:
        raise BackupError(f"{file} is damaged, cut short or not a Scout backup ({type(e).__name__})") from None
    if manifest is None:
        raise BackupError(f"{file} is cut short or not a Scout backup: it has no list of its files")
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise BackupError(f"{file} is not a Scout backup")
    if manifest.get("format_version") != FORMAT_VERSION:
        raise BackupError("this backup was made by a newer Scout. Update Scout here first, then try again")
    _check_shape(manifest)
    listed = {f"{VAULT}/{rel}": entry for rel, entry in manifest["files"].items()}
    if manifest["history"] is not None:
        listed[HISTORY] = manifest["history"].get("bundle")
    if listed != seen:
        wrong = sorted(n for n in listed.keys() | seen.keys() if listed.get(n) != seen.get(n))
        raise BackupError(f"the backup is damaged: {_plain(wrong[0])} isn't what it was when the backup was made")
    return manifest


def _check_shape(manifest: dict[str, Any]) -> None:
    history, files = manifest.get("history"), manifest.get("files")
    folders, links = manifest.get("folders"), manifest.get("links")
    if (
        not isinstance(files, dict)
        or not (history is None or isinstance(history, dict))
        or not isinstance(folders, list)
        or not isinstance(links, dict)
        or not isinstance((history or {}).get("exclude", ""), str)
        or paths.VAULT_MARKER not in files
    ):
        raise BackupError("the backup's list of files makes no sense")
    for rel in (*folders, *links):
        _vault_name(str(rel))
    for rel, target in links.items():
        inside = os.path.normpath(os.path.join(os.path.dirname(rel), str(target)))
        if os.path.isabs(str(target)) or inside == ".." or inside.startswith("../"):
            raise BackupError(f"the backup holds a link that leaves the Scout folder: {_plain(rel)}")
        if ".git" in PurePosixPath(inside.casefold()).parts:
            raise BackupError(f"the backup holds a link into git's own folder: {_plain(rel)}")


def check(file: Path) -> dict[str, Any]:
    """Read ``file`` in full: every file against its checksum, and the git history unpacked. Returns the manifest."""
    file = Path(os.path.abspath(file.expanduser()))
    if not file.is_file():
        raise BackupError(f"there is no file {file}")
    try:
        with tempfile.TemporaryDirectory(prefix=".scout-check-", dir=_scratch(file)) as tmp:
            bundle = Path(tmp) / HISTORY

            @contextlib.contextmanager
            def sink(name: str, _member: tarfile.TarInfo) -> Iterator[IO[bytes]]:
                with open(bundle if name == HISTORY else os.devnull, "wb") as out:
                    yield out

            manifest = _read(file, sink)
            if manifest["history"] is not None:
                repo = Path(tmp) / "repo"
                repo.mkdir()
                _unbundle(bundle, repo, manifest["history"], bare=True)
            return manifest
    except OSError as e:
        raise BackupError(f"couldn't check {file}: {e.strerror or e}") from None


def _scratch(file: Path) -> Path | None:
    """Where to unpack the history: beside the file, which has room for it, else the temp folder."""
    return file.parent if os.access(file.parent, os.W_OK) else None


# ----- restoring one ------------------------------------------------------

_FINDER = frozenset({".DS_Store", ".localized"})


def _version(text: object) -> tuple[int, ...]:
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", str(text))
    return tuple(int(n) for n in m.groups()) if m else ()


def _refuse_taken(target: Path) -> None:
    if not os.path.lexists(target):
        return
    if target.is_symlink() or not target.is_dir() or any(name not in _FINDER for name in os.listdir(target)):
        raise BackupError(
            f"{target} already holds something, and a restore never writes over it. Move it away "
            f'(mv "{target}" "{target}-old"), or name another folder with --vault'
        )


def restore(file: Path, target: Path, *, say: Callable[[str], None] = lambda _: None) -> dict[str, Any]:
    """Make ``target``, which must be missing or empty, the vault in ``file``. Whole or not at all. Sets up nothing
    outside the folder: that is :func:`activate`. Returns the manifest."""
    from scout import __version__

    file, target = Path(os.path.abspath(file.expanduser())), Path(os.path.abspath(target.expanduser()))
    if not file.is_file():
        raise BackupError(f"there is no file {file}")
    _refuse_taken(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=f".{target.name}.restoring-", dir=target.parent) as tmp:
            new, bundle = Path(tmp) / VAULT, Path(tmp) / HISTORY
            new.mkdir(mode=0o700)

            @contextlib.contextmanager
            def sink(name: str, member: tarfile.TarInfo) -> Iterator[IO[bytes]]:
                path = Path(tmp) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                try:
                    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                except FileExistsError:
                    raise BackupError(
                        f"two files in the backup have names this disk can't tell apart: {_plain(name)}"
                    ) from None
                with os.fdopen(fd, "wb") as out:
                    yield out
                os.chmod(path, 0o755 if member.mode & stat.S_IXUSR else 0o644)
                os.utime(path, (member.mtime, member.mtime))

            say("Reading and checking the backup…")
            manifest = _read(file, sink)
            if _version(manifest.get("scout_version")) > _version(__version__):
                raise BackupError(
                    f"this backup was made by Scout {_plain(manifest.get('scout_version'))}, and this is "
                    f"{__version__}. Update Scout here first, then try again"
                )
            for rel in manifest["folders"]:
                (new / rel).mkdir(parents=True, exist_ok=True)
            if manifest["history"] is not None:
                say("Putting back the history of your notes…")
                _unbundle(bundle, new, manifest["history"])
                identity = manifest["history"].get("identity")
                for key in ("user.name", "user.email"):
                    if isinstance(identity, dict) and identity.get(key):
                        _git(new, "config", key, str(identity[key]))
                _put_back_beside_commits(new, manifest["history"])
                if manifest["history"].get("commit"):
                    _git(new, "reset", "-q", "--mixed", check=False)  # the index only: the files are in place
            for rel, link in manifest["links"].items():  # last, so nothing above can be written through one
                (new / rel).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(link, new / rel)
            lost_runs.set_aside(new)  # else this computer's start would make a run stopped on the old one look cut off
            _refuse_taken(target)
            if target.is_dir():
                for name in os.listdir(target):
                    if name in _FINDER:
                        (target / name).unlink()
                target.rmdir()  # fails if something else arrived
            os.rename(new, target)
            return manifest
    except OSError as e:
        raise BackupError(f"couldn't restore the backup: {e.strerror or e}. {target} was not made") from None


@dataclass
class Activated:
    result: UpgradeResult | None
    problem: str = ""  # why the last step failed, when it did
    other: Path | None = None  # the vault this computer's Scout runs from instead


def running_vault(home: Path) -> Path | None:
    """The vault this computer's Scout runs from, when it still exists."""
    from scout.scripts.engine_pointer import read_pointer

    pointer = read_pointer(home=home)
    if pointer is None or not pointer.vault or not (Path(pointer.vault) / paths.VAULT_MARKER).is_file():
        return None
    return Path(pointer.vault)


def activate(vault: Path, *, home: Path, managed_by: str, claude_bin: str = "", jobs: bool = True) -> Activated:
    """Fit a restored vault to this computer: its paths in the runner scripts, the commit check, and, with ``jobs``,
    the scheduled jobs and the ``scoutctl`` command. Never takes the jobs away from another vault."""
    import yaml

    from scout import __version__
    from scout.scripts import bootstrap
    from scout.scripts.bootstrap_lock import LockBusyError
    from scout.scripts.install_cron import CrontabApplyError

    running = running_vault(home)
    other = running if running is not None and os.path.realpath(running) != os.path.realpath(vault) else None
    try:
        cfg = bootstrap.config_from_vault(
            vault,
            plugin_root=Path(__file__).parent.parent.parent,
            plugin_version=__version__,
            skip_jobs=not jobs or other is not None,
            managed_by=managed_by,
        )
        cfg.platform = {"Darwin": "macos", "Linux": "linux"}.get(platform.system(), cfg.platform)
        old = str(cfg.connector_inputs.get("claude_bin") or "")
        if claude_bin or not os.access(old, os.X_OK):  # the old computer's path
            cfg.connector_inputs = {**cfg.connector_inputs, "claude_bin": bootstrap.resolve_claude_bin(claude_bin)}
        bootstrap._stage_create_dirs(cfg)  # the caches' folders, which stay out of a backup
        return Activated(bootstrap.upgrade(cfg), other=other)
    except (OSError, RuntimeError, ValueError, yaml.YAMLError, ScoutError, LockBusyError, CrontabApplyError) as e:
        return Activated(None, problem=str(e), other=other)


_OWNER_CONFIG = (
    "scout-config.yaml",
    "connectors.custom.yaml",
    "connector-probes.local.yaml",
    ".scout-state/triggers.yaml",
    ".scout-state/connectors.local.yaml",
    ".scout-state/schedule.yaml",
    ".claude/settings.json",
)


def old_paths(vault: Path, manifest: Mapping[str, Any]) -> list[str]:
    """The settings files that still name a folder of the old computer, for the person to look at."""
    old = [str(manifest.get(key) or "") for key in ("vault", "home")]
    gone = [p for p in old if p.count("/") > 1 and not os.path.exists(p)]
    out = []
    for rel in _OWNER_CONFIG:
        with contextlib.suppress(OSError):
            text = (vault / rel).read_text(encoding="utf-8", errors="replace")
            if any(re.search(re.escape(p) + r"(?![\w.-])", text) for p in gone):
                out.append(rel)
    return out
