"""The files that decide which hooks run, which a scheduled run may not write (spec 2026-11-13 §8.5, Phase 1b).

Scout's checks live in git's hooks (the pre-commit hook with the privacy and size
blocks, #453/#607), in the agent's hooks (Claude Code's PreToolUse hooks:
kb-read-gate, outbound-gate, mcp-tool-gate), in the engine those hooks run, and in
the runner scripts that start each run with ``SCOUT_MODE`` set. A run that could
write any of them could turn the checks off for itself or for every later run: a
``.git/hooks/pre-commit`` emptied, a ``core.hooksPath`` in a git config,
``"disableAllHooks": true`` in a ``.claude/settings.local.json``, ``/usr/bin/true`` in
the launcher's interpreter cache, or ``unset SCOUT_MODE`` in
``scripts/claude-with-retry.sh``. This module is the one list the file tools
(Write, Edit, MultiEdit, NotebookEdit) and the shell check (``live_run.run_escape``)
are both judged against.

Protected (each with the form name a deny and the audit row use):

- ``.git`` (forms ``.git/hooks``, ``.git/config``, ``.git``): the vault's git dir, all of
  it, a worktree's real and common git dir and its ``gitdir:`` file, and git's own hooks
  dir (``git rev-parse --git-path hooks``, which honours ``core.hooksPath``); the vault's
  ``.gitattributes`` and ``.gitmodules``;
- ``git config``: ``~/.gitconfig``, ``$GIT_CONFIG_GLOBAL``, ``$XDG_CONFIG_HOME/git/``;
- ``agent settings``: ``settings.json`` / ``settings.local.json``, ``.claude.json`` and the
  plugin store under ``~/.claude`` and ``$CLAUDE_CONFIG_DIR``; the vault's
  ``.claude/settings*.json``, ``.claude/hooks|commands|agents/`` and ``.mcp.json``; the
  hook config dirs other agent CLIs read (``.codex``, ``.gemini``, ``.agents``, ``.grok``,
  ``.cursor``) in the vault and the home folder;
- ``Scout's engine``: the plugin the running engine ships in (its launcher's interpreter
  cache, its venv, its hooks.json), ``$CLAUDE_PLUGIN_ROOT``, the venv the engine runs in
  (``sys.prefix``), the engine pointer (``~/.local/state/scout/engine.json``), and the
  plugin the vault's pre-commit hook calls;
- ``the owner's Scout settings``: the owner-only stores in ``~/.local/state/scout/``
  (:data:`OWNER_STATE_NAMES`: the sandbox switch, provider consent, run limits, the run
  brokers' folder, the reviewed doctor warnings and the changes map's owner rows);
- ``Scout's runner scripts``: the vault files bootstrap installs and runs (``run-*.sh``,
  ``scripts/claude-with-retry.sh``, ``scripts/scoutctl`` …; :data:`RUNNER_FILES`);
- ``startup files``: the shell's login and rc files and ``~/Library/LaunchAgents``;
- ``ssh config``: ``~/.ssh`` (its config and keys decide what ``git push`` over ssh runs after a run; the OS
  sandbox lets ssh itself add to ``known_hosts``);
- ``Scout's secrets``: ``~/.scout-secrets``, ``$SCOUT_SECRETS_DIR`` and the owner's Hugging Face login files
  (:func:`hf_token_files`; the Lab's weights fetch reads them outside every run). Also read-gated in runs: Read, Grep,
  Glob, and a Bash command that spells a secret's path, except :data:`TELEGRAM_SECRETS` when the run has no send-only
  broker;
- ``the Lab's weights cache``: ``~/Library/Caches/Scout/lab-weights`` (:data:`LAB_WEIGHTS_REL`, under each of
  :func:`homes`), all of it, and the ``Scout`` folder holding it (that one name only, not what else is in it). The
  supervisor fetches model weights into it outside every sandbox, as the owner (:mod:`scout.lab.weights`): a run that
  could plant a link there, or one at a missing ``Scout`` folder, could aim that write anywhere the owner can write,
  and one that could edit its ``index.json`` could swap the weights an approved revision is recorded with. Reading it
  stays allowed (an experiment's own sandbox allows back only the revisions it names);
- ``Scout's delegate state``: the vault's ``.scout-state/delegate-mirrors.json``, ``.scout-state/delegate-scan/`` and
  the folder ``.scout-state/delegate-inbox/`` (what each inbox pull took and what ``inbox revert`` restores, its
  temporary files, its lock and each pull's throwaway repository).

:func:`protected_specs` is the list as built (before resolving and case-folding), for the OS write sandbox
(Phase 1c); :func:`protected_roots` is it normalised for matching.

Each ``~`` path above is protected under ``$HOME`` and, when that is another folder, under the account's home
from the account database too (:func:`homes`): some readers use one, some the other, and a run may be started
with a HOME of its own.

A path is compared after ``~``, ``..`` and symlinks are resolved *and* as spelled (so a
``.git/hooks`` that is a symlink out of ``.git`` still counts), NFC-normalised and
case-folded: a case-insensitive disk takes ``.GIT/HOOKS`` for ``.git/hooks``, and on a
case-sensitive one denying that spelling costs nothing. :func:`removes_protected` says
whether removing or moving a path (``rm -rf .claude``) takes a protected file with it.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

GIT_HOOKS = ".git/hooks"
GIT_CONFIG_FILE = ".git/config"
GIT_DIR = ".git"
USER_GIT_CONFIG = "git config"
AGENT_SETTINGS = "agent settings"
ENGINE = "Scout's engine"
OWNER_STATE = "the owner's Scout settings"
RUNNER_SCRIPTS = "Scout's runner scripts"
STARTUP = "startup files"
HARD_LINK = "a hard-linked file"
# The owner's switch for the scheduled runs' OS write sandbox, in ~/.local/state/scout/ (scout.sandbox.switch).
SANDBOX_SWITCH_NAME = "run-sandbox.json"
# The owner's model-provider consent (scout.agent_runtimes.consent, spec 2026-11-13 §8.4), also in
# ~/.local/state/scout/: a run that could write it could consent to a provider for the next run.
PROVIDER_CONSENT_NAME = "provider-consent.json"
# The owner's run limits (scout.agent_runtimes.limits): raising a run's timeout or token ceiling, or turning
# one off, is the owner's alone, so a run can't loosen its own or the next run's.
RUN_LIMITS_NAME = "run-limits.json"
# The run brokers' owner folder, in ~/.local/state/scout/ (scout.sandbox.broker): the Telegram limits, the hourly
# send count and the drain lock.
RUN_BROKERS_NAME = "run-brokers"
# The owner's reviewed doctor warnings (scout.doctor_triage): a run that could write them could mark its own
# privacy warnings reviewed and hide them from the owner. Also a protected token, so the name carries Scout's
# prefix (see CHANGES_OWNER_NAME): no vault file of a run's would be called this.
REVIEWED_WARNINGS_NAME = "scout-reviewed-warnings.json"
# The change map's owner-only engagement rows (scout.changes.store): a run that could write them could forge the
# owner's reliance on its own work. Also a protected token, so the name is one no vault folder would carry: a
# generic `change-map` denied a run's own `knowledge-base/change-map/` notes.
CHANGES_OWNER_NAME = "scout-change-ledger-owner"
# Every owner-only file and folder in ~/.local/state/scout/ (see engine_roots), protected under each of homes().
OWNER_STATE_NAMES: tuple[str, ...] = (
    SANDBOX_SWITCH_NAME,
    PROVIDER_CONSENT_NAME,
    RUN_LIMITS_NAME,
    RUN_BROKERS_NAME,
    REVIEWED_WARNINGS_NAME,
    CHANGES_OWNER_NAME,
)
# Where an owner store goes when the account database has no home for this user: a root-owned folder no run can
# create files in, so writes fail and reads find nothing. Never a path taken from the environment.
NO_ACCOUNT_HOME = Path("/var/empty")
SECRETS = "Scout's secrets"
# The Lab's model-weights cache (scout.lab.weights.cache_root), relative to a home: written only by the detached
# experiments' supervisor, unsandboxed, as the owner. Here so both sandboxes and the weights module share one path.
LAB_WEIGHTS = "the Lab's weights cache"
LAB_WEIGHTS_NAME = "lab-weights"
LAB_WEIGHTS_REL: tuple[str, ...] = ("Library", "Caches", "Scout", LAB_WEIGHTS_NAME)
SCHEDULE = "Scout's schedule"
PROGRAMS = "programs the runners run"
SSH_CONFIG = "ssh config"
DELEGATE_STATE = "Scout's delegate state"
# The owner's Telegram messages as the listener logged them: only trusted, unsandboxed code writes them. The name
# is hard-coded (importing scout.telegram_inbound.ledger would make an import cycle); a test keeps the two equal.
TELEGRAM_INBOUND = "Scout's Telegram inbound ledger"
TELEGRAM_INBOUND_DIRNAME = "telegram-inbound"
# Copies of what the owner's agents proposed (#550 V4): untrusted text, which never reaches a run (spec §7.1b).
AGENT_TEXT = "the agents' inbox copies"
AGENT_TEXT_DIR = (".scout-inbox", "agents")
# Agents' observations the owner accepted (#550 V4b2): only `scoutctl inbox review` writes them, so what promote
# publishes is what the owner accepted. A run reads them (marked [from-agent]) but never creates, edits or moves one.
AGENT_NOTES = "agents' accepted notes"
AGENT_NOTES_DIR = ("knowledge-base", "from-agents")
TITLE_REWRITES = "Scout's title-rewrite records"
TOO_MANY = "too many paths to check"
UNRESOLVED = "a path the gate can't resolve"
INLINE_WRITE = "an inline program that writes next to a protected name"
ANYWHERE = "a write the gate can't place"  # an option or variable it can't see decides where the file goes

AGENT_DIRS = (".codex", ".gemini", ".agents", ".grok", ".cursor")
CLAUDE_SETTINGS_FILES = ("settings.json", "settings.local.json")
VAULT_CLAUDE_DIRS = ("hooks", "commands", "agents")
SHELL_STARTUP = (".zshenv", ".zshrc", ".zprofile", ".zlogin", ".bash_profile", ".bashrc", ".bash_login", ".profile")

# The vault files bootstrap installs and the runners execute (scout.scripts.bootstrap: _CAT1_TEMPLATES but the
# .gitignore, _CAT1B_RUNNERS, and the scripts in _CAT1_FILES_FROM_PLUGIN). Copied so the hook needn't import
# bootstrap; tests/unit/test_hooks_write_gate.py keeps the two in step.
RUNNER_FILES: tuple[str, ...] = (
    "run-scout.sh",
    "run-dreaming.sh",
    "run-research.sh",
    "run-respond.sh",
    "scripts/scout-tz.sh",
    "scripts/scoutctl",
    "scripts/budget-check.sh",
    "scripts/heartbeat.sh",
    "scripts/pre-session-data.sh",
    "scripts/cc-session-cache.sh",
    "scripts/write-session-cost.sh",
    "scripts/rate-limit-detect.sh",
    "scripts/claude-with-retry.sh",
    "scripts/post-session-backfill.sh",
    "scripts/materialize-daily-file.sh",
    "scripts/run-outcome.sh",
    "scripts/scout-lock.sh",
    "scripts/git-safe-commit.sh",
    "hooks/kb-pre-filter.sh",
    "scripts/recurring-task-status.py",
    "scripts/vault-freshness.py",
    "scripts/session-lane-liveness.py",
    "scripts/kb-shard-log.py",
)


@dataclass(frozen=True)
class Spec:
    path: str  # as built: absolute, ``~`` expanded by the caller's HOME, symlinks not resolved, case kept
    form: str
    tree: bool  # a directory and everything under it, else this one file


@dataclass(frozen=True)
class Root:
    key: str  # canonical (see canon)
    form: str
    tree: bool  # a directory and everything under it, else this one file


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _expand(path: str | Path, env: Mapping[str, str]) -> str:
    text = str(path)
    if text == "~" or text.startswith("~/"):
        return str(env.get("HOME") or Path.home()) + text[1:]
    return os.path.expanduser(text)  # ~user: that user's home


def canon(path: str | Path, env: Mapping[str, str] | None = None) -> str:
    """``path`` with ``~``, ``..`` and symlinks resolved, NFC-normalised and case-folded."""
    return _norm(os.path.realpath(_expand(path, os.environ if env is None else env)))


def spelled(path: str | Path, env: Mapping[str, str] | None = None) -> str:
    """``path`` as written (``~`` and ``..`` resolved, symlinks not), NFC-normalised and case-folded."""
    return _norm(os.path.normpath(os.path.abspath(_expand(path, os.environ if env is None else env))))


def _under(key: str, root: str) -> bool:
    return key == root or key.startswith(root.rstrip("/") + "/")


def git_dirs(vault: Path) -> list[Path]:
    """The vault's git dir, or for a worktree its ``gitdir:`` and common dir. Missing or unreadable: none."""
    dotgit = vault / ".git"
    if dotgit.is_dir():
        return [dotgit]
    try:
        first = dotgit.read_text(encoding="utf-8").splitlines()[0]
    except (OSError, IndexError, UnicodeDecodeError):
        return []
    if not first.startswith("gitdir:"):
        return []
    gitdir = Path(first.removeprefix("gitdir:").strip())
    gitdir = gitdir if gitdir.is_absolute() else vault / gitdir
    dirs = [gitdir]
    try:
        common = (gitdir / "commondir").read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        common = ""
    if common:
        dirs.append(Path(common) if Path(common).is_absolute() else gitdir / common)
    return dirs


def _remaining(deadline: float | None, cap: float) -> float:
    """Seconds a git call may take: ``cap``, or what is left before ``deadline`` if that is less."""
    return cap if deadline is None else min(cap, deadline - time.monotonic())


def git_hooks_dir(vault: Path, *, deadline: float | None = None) -> Path | None:
    """Where git runs this vault's hooks from: ``core.hooksPath`` if set, else the git dir's ``hooks``."""
    timeout = _remaining(deadline, _GIT_TIMEOUT_S)
    if timeout <= 0:
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(vault), "rev-parse", "--path-format=absolute", "--git-path", "hooks"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    line = out.stdout.strip()
    return Path(line) if out.returncode == 0 and line else None


def _precommit_engine(vault: Path, hooks: Path | None) -> Path | None:
    """The plugin dir of the scoutctl the vault's pre-commit hook calls (its ``SCOUTCTL=`` line)."""
    for hooks_dir in [*([hooks] if hooks is not None else []), *(g / "hooks" for g in git_dirs(vault))]:
        try:
            text = (hooks_dir / "pre-commit").read_text(encoding="utf-8", errors="replace")[:65536]
        except OSError:
            continue
        for line in text.splitlines():
            if line.startswith("SCOUTCTL="):
                value = line.removeprefix("SCOUTCTL=").strip().strip("'\"")
                path = Path(value)
                # <plugin>/engine/bin/scoutctl
                return path.parents[2] if path.is_absolute() and len(path.parents) > 2 else None
    return None


def _pointer_venv(pointer: Path) -> Path | None:
    """The venv the engine pointer names (its ``"python"``, ``<venv>/bin/python``): the launcher may run it."""
    try:
        data = json.loads(pointer.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    python = data.get("python") if isinstance(data, dict) else None
    if not isinstance(python, str) or not python.startswith("/"):
        return None
    venv = Path(python).parent.parent
    return venv if (venv / "pyvenv.cfg").is_file() else None


# The test suite's stand-in for the account's home (tests/conftest.py), inherited by the processes a test starts so
# none of them reaches the developer's real owner stores. Honoured only in a process shown to be the owner's, by its
# environment and by its process tree, as the owner's writes are gated (account_home, _owner_process).
ACCOUNT_HOME_OVERRIDE = "SCOUT_TEST_ACCOUNT_HOME"

# _owner_process's process-tree answer, for the pid that asked (a fork asks again): (pid, owner).
_OWNER_TREE: tuple[int, bool] | None = None


def _owner_process(env: Mapping[str, str]) -> bool:
    """Whether this process is shown to be the owner's: ``env`` doesn't say a scheduled run
    (:func:`scout.kb.reader.is_scheduled`), and neither does the process itself
    (:func:`scout.sandbox.broker.run_process_reason`: a sandbox, a run's wrapper among its ancestors, or a process
    table that can't be read). Fails closed: a probe that can't run answers no.

    The process-tree answer is cached per pid: it costs a ``ps``, and :func:`account_home` is called often. Caching
    it is sound because a process can enter a sandbox but never leave one, and its ancestors can be lost (reparented)
    but never gained; a fork has a new pid and asks again. The environment is read on every call."""
    global _OWNER_TREE
    from scout.kb.reader import is_scheduled

    if is_scheduled(env):
        return False
    pid = os.getpid()
    cached = _OWNER_TREE
    if cached is not None and cached[0] == pid:
        return cached[1]
    try:
        from scout.sandbox.broker import run_process_reason

        owner = run_process_reason() is None
    except Exception:  # noqa: BLE001 - any failure of the probe: not shown to be the owner's
        owner = False
    _OWNER_TREE = (pid, owner)
    return owner


def account_home() -> Path:
    """This user's home from the account database (``pwd``), never ``$HOME``; :data:`NO_ACCOUNT_HOME` when it has
    none. What the owner stores are found under (scout.changes.store, scout.lab.vouch), and what ssh reads ``~/.ssh``
    from whatever ``HOME`` says.

    One exception, for the test suite: :data:`ACCOUNT_HOME_OVERRIDE` (an absolute path) in this process's
    environment, in a process shown to be the owner's (:func:`_owner_process`). Not the environment alone: a run
    could start a child with ``SCOUT_MODE`` unset and the override pointing at a folder of its own, and that child's
    readers (:func:`scout.lab.vouch.load`) would trust a record the run wrote. So the override is also ignored in a
    sandboxed process, under a scheduled run's wrapper, or when the process table can't be read, as the owner's
    writes are refused there (:func:`scout.sandbox.broker.scheduled_caller`). What gets past it is what gets past
    that: a process a run started that detached from the run's wrapper and runs outside its sandbox. An owner
    process can set the override, but the owner can write the owner stores anyway."""
    override = os.environ.get(ACCOUNT_HOME_OVERRIDE)
    if override and override.startswith("/") and _owner_process(os.environ):
        return Path(override)
    return account_home_from_pwd()


def account_home_from_pwd() -> Path:
    """:func:`account_home` from the account database alone, with no override."""
    try:
        import pwd

        home = pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError, OSError):
        return NO_ACCOUNT_HOME
    return Path(home) if home else NO_ACCOUNT_HOME


def homes(env: Mapping[str, str]) -> list[Path]:
    """Every home a per-user protected path is under: ``$HOME`` (else :meth:`Path.home`) and, when it is another
    folder, the account's (:func:`account_home`).

    Readers differ on which one they use: the changes map's owner store and ssh use the account's, most of Scout
    ``$HOME``. A run started with a HOME of its own (a custom launch, a test harness, ``sudo -E``, a wrapper that
    sets it) must find neither writable, so both layers protect each path under both."""
    env_home = Path(env.get("HOME") or Path.home())
    out = [env_home]
    account = account_home()
    if account != NO_ACCOUNT_HOME and not _same_folder(account, env_home):
        out.append(account)
    return out


def _same_folder(a: Path, b: Path) -> bool:
    """Whether ``a`` and ``b`` are one folder: the same file on disk, so ``/users/x`` is ``/Users/x`` on a
    case-insensitive disk (APFS) and no rule is written twice. When either is missing, their real paths
    compared case-folded, as the roots are."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return _norm(os.path.realpath(a)) == _norm(os.path.realpath(b))


def claude_dirs(env: Mapping[str, str]) -> list[Path]:
    """``~/.claude`` under each of :func:`homes`, and ``$CLAUDE_CONFIG_DIR`` when it is set."""
    dirs = [home / ".claude" for home in homes(env)]
    if env.get("CLAUDE_CONFIG_DIR"):
        dirs.append(Path(env["CLAUDE_CONFIG_DIR"]))
    return dirs


def engine_roots(env: Mapping[str, str]) -> list[Path]:
    """The engine the hooks run and everything that picks it (see the module doc)."""
    import scout

    package = Path(scout.__file__).resolve().parent
    roots = [package, package.parents[1], Path(sys.prefix)]  # scout/, the plugin (<plugin>/engine/scout), the venv
    # The interpreter the venv was made from: its stdlib is what every hook imports (review of #642).
    for base in {sys.base_prefix, sys.base_exec_prefix} - {sys.prefix}:
        roots.append(Path(base))
    if env.get("CLAUDE_PLUGIN_ROOT"):
        roots.append(Path(env["CLAUDE_PLUGIN_ROOT"]))
    # Under every home (homes): the changes map's owner store is read from the account's home whatever HOME says,
    # so a deny list built from HOME alone left it writable to a run started with another HOME.
    for home in homes(env):
        state = home / ".local" / "state" / "scout"
        pointer = state / "engine.json"
        roots.append(pointer)
        venv = _pointer_venv(pointer)
        if venv is not None:
            roots.append(venv)
        # The owner's stores (OWNER_STATE_NAMES): the sandbox switch (a run that could write it could turn the
        # sandbox off for the next run), provider consent, run limits, the run brokers' limits, counts and the
        # Lab's vetoes (a run could lift its own send limit or un-veto its experiment), the reviewed doctor
        # warnings, and the changes map's owner rows and run-commit ledger (a run could vouch for its own commits).
        for name in OWNER_STATE_NAMES:
            roots.append(state / name)
    return roots


# The whole roots build inside a hook (protected_roots): kb-read-gate's watchdog blocks the call at 8 s, so a few slow
# gits must not use it all up. Past this, the hook skips the git calls it has left; the OS sandbox's profile is
# built once per run with no deadline and keeps the full list (review of #642).
HOOK_ROOTS_BUDGET_S = 4.0

_ENV_KEYS = (
    "HOME", "GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CLAUDE_PLUGIN_ROOT", "SCOUT_SECRETS_DIR",
    "GIT_CONFIG_SYSTEM", "PATH", "SCOUT_CLAUDE_BIN", "XDG_CACHE_HOME", "HF_HOME", "HF_TOKEN_PATH",
)  # fmt: skip
_ROOTS_CACHE: dict[tuple[str, ...], list[Root]] = {}


def protected_roots(vault: Path | None, env: Mapping[str, str] | None = None) -> list[Root]:
    """The protected roots for this vault and environment, built once per process (a hook is one process).

    Building them runs ``git rev-parse`` and resolves every root; a command naming hundreds of paths checks
    each against this one list, so the gate stays fast however many paths it is handed (review of #637).
    """
    env = os.environ if env is None else env
    # The account's home too (homes): it isn't in the environment, and a test that patches it must not read stale
    # roots.
    key = (str(vault), str(account_home()), *(env.get(k, "") for k in _ENV_KEYS))
    if key not in _ROOTS_CACHE:
        _ROOTS_CACHE[key] = _build_roots(vault, env, deadline=time.monotonic() + HOOK_ROOTS_BUDGET_S)
    return _ROOTS_CACHE[key]


def _build_roots(vault: Path | None, env: Mapping[str, str], *, deadline: float | None = None) -> list[Root]:
    roots: list[Root] = []
    for spec in protected_specs(vault, env, deadline=deadline):
        for key in {canon(spec.path, env), spelled(spec.path, env)}:
            if key == "/dev" or key.startswith("/dev/"):
                # GIT_CONFIG_GLOBAL=/dev/null (the eval harness sets it) names no file a run could change, and
                # protecting it would refuse every `2>/dev/null`. The sandbox profile skips devices the same way.
                continue
            roots.append(Root(key, spec.form, spec.tree))
    return roots


def secrets_dirs(env: Mapping[str, str]) -> list[Path]:
    """Where Scout keeps its API keys and tokens: ``~/.scout-secrets`` under each of :func:`homes`, and
    ``$SCOUT_SECRETS_DIR`` when it is set (scout.linear_activity.secrets_dir reads the same variable)."""
    dirs = [home / ".scout-secrets" for home in homes(env)]
    if env.get("SCOUT_SECRETS_DIR"):
        dirs.append(Path(env["SCOUT_SECRETS_DIR"]))
    return dirs


# The owner's Hugging Face login, which the Lab's weights fetch reads outside every run (scout.lab.weights.read_token)
# and the owner's own `hf` CLI uses: `token` and `stored_tokens` (every saved login) in its home folder.
HF_TOKEN_NAMES = ("token", "stored_tokens")


def hf_token_files(env: Mapping[str, str]) -> list[Path]:
    """The owner's Hugging Face login files: ``token`` and ``stored_tokens`` in ``~/.cache/huggingface`` under each
    of :func:`homes`, in ``$XDG_CACHE_HOME/huggingface`` and ``$HF_HOME`` when set (huggingface_hub's own lookup;
    :func:`scout.lab.weights.read_token` reads ``$HF_HOME/token`` or ``~/.cache/huggingface/token``), and
    ``$HF_TOKEN_PATH`` when set. Scout's secrets to a run: never read, never written."""
    folders = [home / ".cache" / "huggingface" for home in homes(env)]
    if env.get("XDG_CACHE_HOME"):
        folders.append(Path(env["XDG_CACHE_HOME"]) / "huggingface")
    if env.get("HF_HOME"):
        folders.append(Path(env["HF_HOME"]))
    out = [folder / name for folder in folders for name in HF_TOKEN_NAMES]
    if env.get("HF_TOKEN_PATH"):
        out.append(Path(env["HF_TOKEN_PATH"]))
    return [p for i, p in enumerate(out) if p not in out[:i]]


def owner_state_folders(env: Mapping[str, str]) -> list[Path]:
    """``~/.local``, ``~/.local/state`` and ``~/.local/state/scout`` under each of :func:`homes`: the folders every
    owner store sits under (:data:`OWNER_STATE_NAMES`, ``engine.json``). Each is protected as its own name only, so
    a run can't make a missing one a link to a folder of its own (or a folder it then fills) that an owner store's
    next write would follow; what else sits in them stays a run's to write (round 3 of #831)."""
    out: list[Path] = []
    for home in homes(env):
        out += [home / ".local", home / ".local" / "state", home / ".local" / "state" / "scout"]
    return out


def lab_weights_dirs(env: Mapping[str, str]) -> list[Path]:
    """The Lab's weights cache (:data:`LAB_WEIGHTS_REL`) under each of :func:`homes`: ``$HOME``'s is the one the
    supervisor writes (scout.lab.weights.cache_root), the account's in case a run starts with another HOME."""
    return [home.joinpath(*LAB_WEIGHTS_REL) for home in homes(env)]


def protected_specs(
    vault: Path | None, env: Mapping[str, str] | None = None, *, deadline: float | None = None
) -> list[Spec]:
    """Every protected path as written here (``~`` unexpanded, not resolved, not case-folded), with its form.

    :func:`protected_roots` is these, normalised for matching. The scheduled runs' OS write sandbox
    (:mod:`scout.sandbox.profile`, Phase 1c) is generated from the same list, so the two layers never drift.
    ``deadline`` (a :func:`time.monotonic` value) bounds the git calls: one past it is skipped (the hooks pass
    :data:`HOOK_ROOTS_BUDGET_S`; the profile passes none).
    """
    env = os.environ if env is None else env
    roots: list[Spec] = []

    def add(path: Path | str, form: str, *, tree: bool) -> None:
        roots.append(Spec(str(path), form, tree))

    if vault is not None:
        add(vault / ".git", GIT_DIR, tree=False)
        for gitdir in git_dirs(vault):
            add(gitdir, GIT_DIR, tree=True)
        hooks = git_hooks_dir(vault, deadline=deadline)
        if hooks is not None:
            add(hooks, GIT_HOOKS, tree=True)
        for name in (".gitattributes", ".gitmodules", ".mcp.json"):
            add(vault / name, GIT_DIR if name.startswith(".git") else AGENT_SETTINGS, tree=False)
        for name in CLAUDE_SETTINGS_FILES:
            add(vault / ".claude" / name, AGENT_SETTINGS, tree=False)
        for name in VAULT_CLAUDE_DIRS:
            add(vault / ".claude" / name, AGENT_SETTINGS, tree=True)
        for name in AGENT_DIRS:
            add(vault / name, AGENT_SETTINGS, tree=True)
        for rel in RUNNER_FILES:
            add(vault / rel, RUNNER_SCRIPTS, tree=False)
        # Which delegates exist and what their mirrors may hold (#550): a run that wrote these could widen a
        # delegate's view of the vault.
        add(vault / ".scout-state" / "delegate-mirrors.json", DELEGATE_STATE, tree=False)
        add(vault / ".scout-state" / "delegate-scan", DELEGATE_STATE, tree=True)
        add(vault / ".scout-state" / "delegate-inbox", DELEGATE_STATE, tree=True)
        add(vault / ".scout-state" / TELEGRAM_INBOUND_DIRNAME, TELEGRAM_INBOUND, tree=True)
        add(vault.joinpath(*AGENT_TEXT_DIR), AGENT_TEXT, tree=True)
        add(vault.joinpath(*AGENT_NOTES_DIR), AGENT_NOTES, tree=True)
        # Which rewrites keep an item's stale clock (#708): only the owner's `action-items retitle` writes them.
        add(vault / ".scout-state" / "title-rewrites.jsonl", TITLE_REWRITES, tree=False)
        engine = _precommit_engine(vault, hooks)
        if engine is not None:
            add(engine, ENGINE, tree=True)
    # Each per-user path under every home (homes): $HOME's, and the account's when a run starts with another HOME.
    user_homes = homes(env)
    for home in user_homes:
        add(home / ".gitconfig", USER_GIT_CONFIG, tree=False)
    if env.get("GIT_CONFIG_GLOBAL"):
        add(env["GIT_CONFIG_GLOBAL"], USER_GIT_CONFIG, tree=False)
    if env.get("XDG_CONFIG_HOME"):
        add(Path(env["XDG_CONFIG_HOME"]) / "git", USER_GIT_CONFIG, tree=True)
    for home in user_homes:
        add(home / ".config" / "git", USER_GIT_CONFIG, tree=True)
    for base in claude_dirs(env):
        for name in (*CLAUDE_SETTINGS_FILES, ".claude.json"):
            add(base / name, AGENT_SETTINGS, tree=False)
        add(base / "plugins", AGENT_SETTINGS, tree=True)
    for home in user_homes:
        add(home / ".claude.json", AGENT_SETTINGS, tree=False)
        for name in AGENT_DIRS:
            add(home / name, AGENT_SETTINGS, tree=True)
    for root in engine_roots(env):
        # The owner's stores sit among the engine's roots but aren't the engine (review of #649, N2).
        label = OWNER_STATE if root.parent.name == "scout" and root.name in OWNER_STATE_NAMES else ENGINE
        add(root, label, tree=root.is_dir() or root.suffix == "")
    for folder in owner_state_folders(env):
        add(folder, OWNER_STATE, tree=False)
    for home in user_homes:
        for name in SHELL_STARTUP:
            add(home / name, STARTUP, tree=False)
        add(home / "Library" / "LaunchAgents", STARTUP, tree=True)
    for secrets in secrets_dirs(env):
        add(secrets, SECRETS, tree=True)
    for token in hf_token_files(env):
        add(token, SECRETS, tree=False)
    for cache in lab_weights_dirs(env):
        # The cache, all of it; and its parent's own name, so a run can't make a missing ~/Library/Caches/Scout a link
        # the supervisor's mkdir would follow (the parent's other entries stay a run's to write).
        add(cache, LAB_WEIGHTS, tree=True)
        add(cache.parent, LAB_WEIGHTS, tree=False)
    for ssh in ssh_dirs(env):
        add(ssh, SSH_CONFIG, tree=True)
    if vault is not None:
        # The tick starts each slot's runner, and the trigger engine each trigger's, outside any run (#642 review).
        for name in SCHEDULE_FILES:
            add(vault / ".scout-state" / name, SCHEDULE, tree=False)
    for path, tree in git_config_files(env, deadline=deadline, vault=vault):
        add(path, USER_GIT_CONFIG, tree=tree)
    for home in user_homes:
        for path in runner_programs(env, home):
            add(path, PROGRAMS, tree=True)
    return roots


# The vault files that choose what the tick and the trigger engine start (scout.schedule, scout.triggers.config).
SCHEDULE_FILES = ("schedule.yaml", "triggers.yaml")
_GIT_TIMEOUT_S = 3


def _git_binaries(env: Mapping[str, str]) -> list[str]:
    """Every distinct ``git`` on PATH (Homebrew's and Apple's read different system configs), plus /usr/bin/git."""
    seen: dict[str, str] = {}
    for d in [*str(env.get("PATH", "")).split(os.pathsep), "/usr/bin"]:
        cand = os.path.join(d, "git") if d else ""
        if cand and os.path.isabs(cand) and os.access(cand, os.X_OK):
            seen.setdefault(os.path.realpath(cand), cand)
    return list(seen.values())


_ORIGIN = re.compile(r"^file:(.+?)\t")
_MISSING = re.compile(r"unable to read config file '([^']+)'")


def ssh_dir(env: Mapping[str, str]) -> Path:
    return Path(env.get("HOME") or Path.home()) / ".ssh"


def ssh_dirs(env: Mapping[str, str]) -> list[Path]:
    """``~/.ssh`` under each of :func:`homes`: OpenSSH reads the account's whatever ``HOME`` says."""
    return [home / ".ssh" for home in homes(env)]


def git_config_files(
    env: Mapping[str, str], *, deadline: float | None = None, vault: Path | None = None
) -> list[tuple[str, bool]]:
    """(path, tree) for git config a run's git reads besides the vault's and ~/.gitconfig: each git's system
    config (``git config --system --show-origin``, named even when the file doesn't exist yet), ``$GIT_CONFIG_SYSTEM``,
    and every ``include.path``/``includeIf.*.path`` the global and system configs name. Review of #642.

    With ``vault``, each git is asked again from inside it, so an ``includeIf "gitdir:…"`` that matches only the
    vault names its file too."""
    out: list[tuple[str, bool]] = []
    if env.get("GIT_CONFIG_SYSTEM"):
        out.append((env["GIT_CONFIG_SYSTEM"], False))
    run_env = {k: v for k, v in env.items() if k not in ("GIT_CONFIG_NOSYSTEM", "GIT_DIR", "GIT_CONFIG_COUNT")}
    places: list[Path | None] = [None, *([vault] if vault is not None and vault.is_dir() else [])]
    for git in _git_binaries(env):
        for cwd in places:
            for scope in ("--system", "--global"):
                timeout = _remaining(deadline, _GIT_TIMEOUT_S)
                if timeout <= 0:
                    return out  # out of time (a hook): the OS sandbox's profile still lists every git's config
                try:
                    proc = subprocess.run(
                        [git, "config", scope, "--show-origin", "--includes", "--list"],
                        capture_output=True, text=True, timeout=timeout, check=False,
                        stdin=subprocess.DEVNULL, env=run_env, cwd=cwd,
                    )  # fmt: skip
                except (OSError, subprocess.SubprocessError):
                    continue
                files = {m[1] for line in proc.stdout.splitlines() if (m := _ORIGIN.match(line))}
                files |= set(_MISSING.findall(proc.stderr))
                for f in sorted(files):
                    if f and f != os.devnull and (f, False) not in out:
                        out.append((f, False))
    return out


def runner_programs(env: Mapping[str, str], home: Path) -> list[str]:
    """Trees the runners and the gate probe run programs from, outside the sandbox, that the user can write: the
    claude install the runner's claude resolves to (with its side-by-side versions), ``~/.local/bin``, and each
    user-writable Homebrew bin/sbin/etc/lib (its python site-packages included)/opt/Cellar, in a prefix the user
    can write or not (:data:`BREW_PREFIXES`). Review of #642.
    The PATH folders themselves are :func:`path_dirs`."""
    out: list[str] = []

    def keep(path: str) -> None:
        real = os.path.realpath(path)
        if real not in out and real not in ("/", os.path.realpath(home)):
            out.append(real)

    # ~/.local/bin, where the native installer links `claude` (and pipx/uv put tools), whether or not it is on
    # this PATH: the scheduler's PATH may differ from this one.
    local_bin = home / ".local" / "bin"
    if local_bin.is_dir():
        keep(str(local_bin))
    claude = env.get("SCOUT_CLAUDE_BIN") or shutil.which("claude", path=env.get("PATH")) or ""
    if claude and os.path.isabs(claude):
        real = os.path.realpath(claude)
        holder = os.path.dirname(real)
        # ~/.local/share/claude/versions/<v>: the native installer keeps every version side by side.
        keep(os.path.dirname(holder) if os.path.basename(holder) == "versions" else holder)
    for prefix in BREW_PREFIXES:
        if not os.path.isdir(prefix):
            continue
        whole = os.access(prefix, os.W_OK)
        for sub in ("bin", "sbin", "etc", "lib", "opt", "Cellar", "Caskroom", "Library"):
            folder = os.path.join(prefix, sub)
            # Each folder the user can write, even under a prefix it can't: an old Intel Homebrew leaves
            # /usr/local root's and chowns /usr/local/bin, where the vault's pre-commit hook finds tr and git.
            if os.path.isdir(folder) and (whole or os.access(folder, os.W_OK)):
                keep(folder)
    return out


# Where Homebrew installs (Apple silicon, Intel, Linux): the hooks and runners resolve tools from its bin and sbin.
BREW_PREFIXES: tuple[str, ...] = ("/opt/homebrew", "/usr/local", "/home/linuxbrew/.linuxbrew")


def path_dirs(env: Mapping[str, str]) -> list[str]:
    """Every user-writable folder on PATH (``~/.local/bin``, Homebrew's bin …): a new ``date`` or ``git`` there is
    what the next runner starts. Only the folder's own entries count, not what's below them (a tool's store under
    ``~/Library/pnpm`` stays writable), which the OS sandbox can say and the hook's tree list can't, so this is
    the sandbox's alone (scout.sandbox.profile)."""
    out: list[str] = []
    for d in str(env.get("PATH", "")).split(os.pathsep):
        if d and os.path.isabs(d) and os.path.isdir(d) and os.access(d, os.W_OK) and not _transient(d):
            real = os.path.realpath(d)
            if real not in out:
                out.append(real)
    return out


def _transient(d: str) -> bool:
    """A PATH entry under a temp dir (a test's or a shim's): not something a later run would start."""
    real = os.path.realpath(d)
    return any(real.startswith(os.path.realpath(t) + "/") for t in {tempfile.gettempdir(), "/private/tmp", "/tmp"})


def _git_form(rest: str) -> str:
    if rest == "hooks" or rest.startswith("hooks/"):
        return GIT_HOOKS
    if rest in ("config", "config.worktree"):
        return GIT_CONFIG_FILE
    return GIT_DIR


def _match(keys: set[str], roots: list[Root]) -> str | None:
    best: Root | None = None
    for root in roots:
        if any(k == root.key or (root.tree and _under(k, root.key)) for k in keys):
            if best is None or len(root.key) > len(best.key):  # the most specific root names the form
                best = root
    if best is None:
        return None
    if best.form == GIT_DIR and best.tree:
        rest = next(k for k in sorted(keys) if _under(k, best.key))[len(best.key) :].lstrip("/")
        return _git_form(rest)
    return best.form


def _engine_git_write(target: str | Path, env: Mapping[str, str]) -> str | None:
    """:data:`GIT_DIR` for a write inside a ``.git`` folder below ~/.scout-worktrees (the engine-change flow's
    clones), by the resolved and the written path, letter case ignored: a run's own writes there could plant hooks,
    alternates, refs or config the gate's checks of the clone would then miss (review of #817, round 7)."""
    keys = {canon(target, env), spelled(target, env)}
    for home in homes(env):
        for root in {canon(home / ".scout-worktrees", env), spelled(home / ".scout-worktrees", env)}:
            for key in keys:
                if not _under(key, root):
                    continue
                rest = key[len(root) :].strip("/")
                # The folder of clones itself, or a whole clone (a `cp -R`, `mv` or `rm -r` of one swaps in a
                # repository the clone checks never saw: review of #817, round 8); else anything in a `.git`.
                if "/" not in rest or ".git" in rest.split("/"):
                    return GIT_DIR
    return None


def protected_write(
    target: str | Path, vault: Path | None, env: Mapping[str, str] | None = None, *, file_tool: bool = False
) -> str | None:
    """The form name when writing ``target`` could change which checks run, else None.

    ``file_tool``: also refuse a regular file with more than one hard link (another name may be a protected file).
    """
    env = os.environ if env is None else env
    found = _match({canon(target, env), spelled(target, env)}, protected_roots(vault, env))
    if found is None:
        found = _engine_git_write(target, env)
    if found is None and file_tool:
        try:
            st = os.stat(_expand(target, env))
        except OSError:
            return None
        if st.st_nlink > 1 and not os.path.isdir(_expand(target, env)):
            return HARD_LINK
    return found


def removes_protected(target: str | Path, vault: Path | None, env: Mapping[str, str] | None = None) -> str | None:
    """The form name when removing or moving ``target`` (a folder) takes a protected file or folder with it."""
    env = os.environ if env is None else env
    direct = protected_write(target, vault, env)
    if direct is not None:
        return direct
    keys = {canon(target, env), spelled(target, env)}
    for root in protected_roots(vault, env):
        if any(_under(root.key, k) and root.key != k for k in keys):
            return root.form
    return None


# How many entries of a folder an extract goes into are looked at for a repository (tree_write_protected): past
# this the folder is refused as too many to check.
MAX_TREE_ENTRIES = 4096


def _git_component(key: str) -> str | None:
    """The form of a canonical path inside some ``.git`` folder (any repository's: a worktree clone's, the
    engine checkout's), else None."""
    parts = key.split("/")
    if ".git" not in parts:
        return None
    return _git_form("/".join(parts[parts.index(".git") + 1 :]))


def tree_write_protected(target: str | Path, vault: Path | None, env: Mapping[str, str] | None = None) -> str | None:
    """The form name when writing anywhere below the folder ``target`` (an extract into it, ditto's merge, a copy
    of a folder's contents) could change which checks run: :func:`removes_protected`'s answer, or a repository's
    git dir. Any repository's, not only the vault's: the folder is inside a ``.git``, holds one, or has a direct
    child that holds one (``~/.scout-worktrees``' clones, the engine checkout). A folder with more than
    :data:`MAX_TREE_ENTRIES` entries is :data:`TOO_MANY`. The disk is looked at through the folder's resolved and
    its normalised path, never its spelling: ``R/n/..`` is ``R`` though ``n`` is made only by the same command
    (review of #842, B3). A repository deeper down (``X/a/b/.git``) is not looked for: a known gap, left so an
    extract into a big folder isn't refused for the walk it would take."""
    env = os.environ if env is None else env
    found = removes_protected(target, vault, env)
    if found is not None:
        return found
    for key in (canon(target, env), spelled(target, env)):
        found = _git_component(key)
        if found is not None:
            return found
    expanded = _expand(target, env)
    for folder in dict.fromkeys([os.path.realpath(expanded), os.path.normpath(os.path.abspath(expanded))]):
        found = _holds_a_repository(folder)
        if found is not None:
            return found
    return None


def _holds_a_repository(folder: str) -> str | None:
    """:data:`GIT_DIR` when ``folder`` or a direct child of it holds a ``.git``, :data:`TOO_MANY` past
    :data:`MAX_TREE_ENTRIES` entries, else None (a folder not made yet holds nothing)."""
    if os.path.lexists(os.path.join(folder, ".git")):
        return GIT_DIR
    try:
        with os.scandir(folder) as entries:
            for n, entry in enumerate(entries):
                if n >= MAX_TREE_ENTRIES:
                    return TOO_MANY
                if os.path.lexists(os.path.join(entry.path, ".git")):
                    return GIT_DIR
    except OSError:
        pass  # not a folder yet: the extract makes it, and only what is above it was there to judge
    return None


def prefix_write_protected(prefix: str | Path, vault: Path | None, env: Mapping[str, str] | None = None) -> str | None:
    """The form name when a program writes files named ``prefix`` plus a suffix (split's ``PREFIXaa``, csplit's
    ``PREFIX00``): the prefix's own place (:func:`protected_write`), a place inside any repository's ``.git``
    (``~/code/r/.git/hooks/pre-commi``), a name that can complete ``.git`` (``.gi``), or a protected path in that
    folder whose name starts with it (``~/.zshr`` makes ``~/.zshrc`` with ``-a1``). A suffix has no ``/`` in it."""
    env = os.environ if env is None else env
    found = protected_write(prefix, vault, env)
    if found is not None:
        return found
    keys = {canon(prefix, env), spelled(prefix, env)}
    for key in keys:
        found = _git_component(key)
        if found is not None:
            return found
    name = os.path.basename(str(prefix))
    if name and ".git".startswith(_norm(name)):
        return GIT_DIR  # `.gi` and a `t` suffix make a .git file: a pointer to another git dir
    if str(prefix).endswith("/"):
        keys = {k.rstrip("/") + "/" for k in keys}  # `split x dir/`: names in dir
    for root in protected_roots(vault, env):
        for key in keys:
            if root.key.startswith(key) and "/" not in root.key[len(key) :]:
                return root.form
    return None


# agy's local server (runtime-agnostic Phase 2A, spec §8.5): every shell child of an agy session gets the server's
# address, its CSRF token and the agentapi shim, plus seven more ANTIGRAVITY_* names (findings §1.8, §7.2). Until a
# reviewed PR shows that server can't start tool calls around the hooks, a run's command that names any of them is
# denied, by the shared prefix. For every runtime: a Claude run has none of them, so it costs it nothing.
AGY_SERVER_ENV: tuple[str, ...] = ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_AGENTAPI_EXE")
AGY_SERVER_ENV_PREFIX = "ANTIGRAVITY_"


def names_agy_server_env(command: str) -> bool:
    """The command's text names an ``ANTIGRAVITY_*`` variable, in any case (``env | grep -i antigravity_`` too)."""
    return AGY_SERVER_ENV_PREFIX.casefold() in command.casefold()


# The two secrets a run reads itself (`scoutctl notify telegram`, and the run prompts' Telegram steps), unless its
# send-only broker runs (scout.sandbox.broker sets SCOUT_RUN_BROKER): then the broker reads them, not the run.
TELEGRAM_SECRETS = ("telegram-bot-token", "telegram-chat-id")
BROKER_ENV = "SCOUT_RUN_BROKER"


def _secret_roots(env: Mapping[str, str]) -> set[str]:
    """Scout's secrets folders and the owner's Hugging Face login files (:func:`hf_token_files`), both spellings."""
    return {key for d in [*secrets_dirs(env), *hf_token_files(env)] for key in (canon(d, env), spelled(d, env))}


def secret_read(target: str | Path, env: Mapping[str, str] | None = None) -> str | None:
    """:data:`SECRETS` when reading ``target`` reads one of Scout's secrets, else None.

    The Telegram token and chat id are a run's to read, unless the run's send-only broker runs (``SCOUT_RUN_BROKER``
    in the environment Claude Code hands its hooks, which a run can't change). Both spellings are judged, so a link
    named like one of them that points at another secret is still a secret.
    """
    env = os.environ if env is None else env
    roots = _secret_roots(env)
    readable = () if env.get(BROKER_ENV) else TELEGRAM_SECRETS
    for key in (canon(target, env), spelled(target, env)):
        for root in roots:
            if _under(key, root) and key[len(root) :].lstrip("/") not in readable:
                return SECRETS
    return None


def _agent_text_roots(vault: Path, env: Mapping[str, str]) -> set[str]:
    root = vault.joinpath(*AGENT_TEXT_DIR)
    return {canon(root, env), spelled(root, env)}


def agent_text_read(target: str | Path, vault: Path, env: Mapping[str, str] | None = None) -> str | None:
    """:data:`AGENT_TEXT` when reading ``target`` reads a copy of what an agent proposed (or its ledger), else
    None. Both spellings are judged, so a link to the copies counts too."""
    env = os.environ if env is None else env
    roots = _agent_text_roots(vault, env)
    for key in (canon(target, env), spelled(target, env)):
        if any(_under(key, root) for root in roots):
            return AGENT_TEXT
    return None


def holds_agent_text(target: str | Path, vault: Path, env: Mapping[str, str] | None = None) -> bool:
    """Whether a folder searched from ``target`` takes in the agents' inbox copies (the vault root does)."""
    env = os.environ if env is None else env
    keys = {canon(target, env), spelled(target, env)}
    return any(_under(root, key) for root in _agent_text_roots(vault, env) for key in keys)


def holds_secrets(target: str | Path, env: Mapping[str, str] | None = None) -> bool:
    """Whether a folder searched from ``target`` takes in one of Scout's secrets folders (``~`` does)."""
    env = os.environ if env is None else env
    keys = {canon(target, env), spelled(target, env)}
    return any(_under(root, key) for root in _secret_roots(env) for key in keys)


# Names only the protected files carry (no generic word like ``config`` or ``hooks``). A program that writes files
# and names one of these is denied even when the gate can't follow how it builds the path (os.path.join,
# Path / "…", string concatenation). scoutctl and git-safe-commit.sh are left out: runs call them all the time.
PROTECTED_TOKENS: tuple[str, ...] = (
    ".claude",
    "settings.local.json",
    ".claude.json",
    ".mcp.json",
    ".git",
    ".gitconfig",
    ".gitattributes",
    ".gitmodules",
    ".scoutctl-py-cache",
    "engine.json",
    "provider-consent.json",
    "run-limits.json",
    RUN_BROKERS_NAME,
    REVIEWED_WARNINGS_NAME,
    CHANGES_OWNER_NAME,
    LAB_WEIGHTS_NAME,
    "hooks.json",
    "pyvenv.cfg",
    ".scout-secrets",
    "delegate-mirrors.json",
    "delegate-scan",
    "delegate-inbox",
    "LaunchAgents",
    *AGENT_DIRS,
    *SHELL_STARTUP,
    *sorted(
        {r.rsplit("/", 1)[-1] for r in RUNNER_FILES} - {"scoutctl", "git-safe-commit.sh"},
    ),
)
_TOKEN_RE = re.compile(
    r"(?<![\w.-])(" + "|".join(re.escape(t) for t in sorted(PROTECTED_TOKENS, key=len, reverse=True)) + r")(?![\w.-])",
    re.IGNORECASE,
)


def protected_token(text: str) -> str | None:
    """The first :data:`PROTECTED_TOKENS` name in ``text`` (case ignored), ending a path component: ``.gitignore``
    is not ``.git``, nor a template ``claude-with-retry.sh.tmpl`` a runner script. Else None."""
    m = _TOKEN_RE.search(unicodedata.normalize("NFC", text))
    return m[1] if m else None
