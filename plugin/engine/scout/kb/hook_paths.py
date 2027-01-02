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
  ``.gitattributes`` and ``.gitmodules``; the git dir a ``.git`` file names, and its common dir, for the engine's
  checkout and each folder in ``~/.scout-worktrees`` (:func:`linked_git_dirs`: a linked worktree's git dir is a
  bare repository's or ``<main>/.git/worktrees/<name>``, with no ``.git`` in its path); and, for the hooks only,
  any folder that looks like a git dir (:func:`looks_like_git_dir`), wherever it is;
- ``git config``: ``~/.gitconfig``, ``$GIT_CONFIG_GLOBAL``, ``$XDG_CONFIG_HOME/git/``;
- ``agent settings``: ``settings.json`` / ``settings.local.json``, ``.claude.json`` and the
  plugin store under ``~/.claude`` and ``$CLAUDE_CONFIG_DIR``; the vault's
  ``.claude/settings*.json``, ``.claude/scheduled_tasks.json``, ``.claude/hooks|commands|agents/`` and
  ``.mcp.json``; the hook config dirs other agent CLIs read (``.codex``, ``.gemini``, ``.agents``, ``.grok``,
  ``.cursor``) in the vault and the home folder;
- ``the folders Claude Code loads plugins from`` (:mod:`scout.kb.plugin_folders`): the ones outside its own plugin
  store, such as a marketplace kept in a folder on this machine;
- ``Scout's engine``: the plugin the running engine ships in (its launcher's interpreter
  cache, its venv, its hooks.json), ``$CLAUDE_PLUGIN_ROOT``, the venv the engine runs in
  (``sys.prefix``), the engine pointer (``~/.local/state/scout/engine.json``), and the
  plugin the vault's pre-commit hook calls;
- ``the owner's Scout settings``: the owner-only stores in ``~/.local/state/scout/``
  (:data:`OWNER_STATE_NAMES`: the sandbox switch, provider consent, run limits, the run
  brokers' folder, the reviewed doctor warnings, the changes map's owner rows, the
  agent runtimes' sign-in record, when the Claude login ends, the note index, the runners'
  last gate probe, and the last plugin folders read);
- ``Scout's runner scripts``: the vault files bootstrap installs and runs (``run-*.sh``,
  ``scripts/claude-with-retry.sh``, ``scripts/scoutctl`` …; :data:`RUNNER_FILES`);
- ``startup files``: the shell's login and rc files and ``~/Library/LaunchAgents``;
- ``ssh config``: ``~/.ssh`` (its config and keys decide what ``git push`` over ssh runs after a run; the OS
  sandbox lets ssh itself add to ``known_hosts``);
- ``GitHub CLI config``: ``~/.config/gh``, ``$XDG_CONFIG_HOME/gh`` and ``$GH_CONFIG_DIR`` (:func:`gh_config_dirs`): its
  ``config.yml`` holds the owner's aliases (``gh alias set --shell`` runs a shell command) and ``hosts.yml`` which
  account each ``gh`` call acts as, so a run that wrote them would choose what the owner's next ``gh`` runs. Reading
  stays allowed (every ``gh`` call reads ``hosts.yml``), and ``gh`` writes nothing there in read-only use (its
  ``device-id`` and update checks go to ``$XDG_STATE_HOME/gh``). If a future ``gh`` migrates its config on first use
  and a run's ``gh`` is the first call after the upgrade, that call may fail until the owner's own ``gh`` has migrated
  it. ``~/.config`` and ``$XDG_CONFIG_HOME`` themselves are protected by name (:func:`config_parent_folders`), so a run
  can't make a missing one a link to a folder of its own and plant ``gh/`` or ``git/`` config there;
- ``GitHub CLI extensions``: ``~/.local/share/gh`` and ``$XDG_DATA_HOME/gh`` (:func:`gh_data_dirs`), where ``gh
  extension install`` puts each extension's executable: the owner's next ``gh <extension>`` runs it. ``~/.local/share``
  and ``$XDG_DATA_HOME`` are protected by name, as above;
- ``Scout's secrets``: ``~/.scout-secrets``, ``$SCOUT_SECRETS_DIR`` and the owner's Hugging Face login files
  (:func:`hf_token_files`; the Lab's weights fetch reads them outside every run). Also read-gated in runs: Read, Grep,
  Glob, and a Bash command that spells a secret's path, except :data:`TELEGRAM_SECRETS` when the run has no send-only
  broker;
- ``the owner's credential files`` (:func:`credential_paths`) are read-gated as Scout's secrets are, and the OS
  sandbox denies their reads too: ``~/.ssh`` but its config, known hosts and public keys (:data:`SSH_READABLE`),
  ``~/.aws``, ``~/.gnupg``, ``~/.kube``, ``~/.config/gcloud``, ``~/.netrc``, ``~/.docker/config.json``,
  ``~/.git-credentials`` and ``~/.config/git/credentials``, and where ``$AWS_CONFIG_FILE``, ``$DOCKER_CONFIG``,
  ``$GNUPGHOME``, ``$KUBECONFIG`` and the rest move them (:data:`CREDENTIAL_ENV`). A run has network access, so a key
  it could read it could send. Their writes are protected as ``ssh config`` above, ``git config``, or:
- ``the owner's cloud, container and signing config`` (:func:`credential_config`): ``~/.aws``, ``~/.gnupg``,
  ``~/.docker``, ``~/.kube``, ``~/.config/gcloud``, ``~/.netrc`` and ``~/.git-credentials`` (and where their variables
  move them). What's there runs as the owner on the next ``aws``, ``docker``, ``gpg``, ``kubectl`` or ``gcloud``: an
  aws ``credential_process``, docker's ``credsStore``/``credHelpers``/``cliPluginsExtraDirs`` and cli-plugins, gpg's
  ``pinentry-program``, a kubeconfig ``exec`` plugin;
- ``the owner's keychains``: ``~/Library/Keychains`` (:func:`keychain_dirs`), for the hooks only: a run's Bash
  command, file tool or inline program that names it neither reads nor writes it. The OS sandbox leaves it alone,
  as ``security`` (``gh``'s login, Claude Code's interactive login) reads and updates it in its own process;
- ``the Lab's weights cache``: ``~/Library/Caches/Scout/lab-weights`` (:data:`LAB_WEIGHTS_REL`, under each of
  :func:`homes`), all of it, and the ``Scout`` folder holding it (that one name only, not what else is in it). The
  supervisor fetches model weights into it outside every sandbox, as the owner (:mod:`scout.lab.weights`): a run that
  could plant a link there, or one at a missing ``Scout`` folder, could aim that write anywhere the owner can write,
  and one that could edit its ``index.json`` could swap the weights an approved revision is recorded with. Reading it
  stays allowed (an experiment's own sandbox allows back only the revisions it names);
- ``Scout's delegate state``: the vault's ``.scout-state/delegate-mirrors.json``, ``.scout-state/delegate-scan/``,
  the folder ``.scout-state/delegate-inbox/`` (what each inbox pull took and what ``inbox revert`` restores, its
  temporary files, its lock and each pull's throwaway repository), ``.scout-state/research-pull.json`` (whether
  research from Agnes comes home on the tick, and how the last pull went), the research pull's two locks beside it
  and ``.scout-cache/research-history.json`` (whether the vault's history holds a note);
- ``the owner's session briefs``: the vault's ``.scout-state/session-briefs/`` (:mod:`scout.session_briefs`), all of
  it. A hook puts these files into the owner's interactive sessions, so a run that could write one could speak there.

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

import itertools
import json
import operator
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scout.kb import plugin_folders

GIT_HOOKS = ".git/hooks"
GIT_CONFIG_FILE = ".git/config"
GIT_DIR = ".git"
USER_GIT_CONFIG = "git config"
AGENT_SETTINGS = "agent settings"
PLUGIN_FOLDERS = "a folder Claude Code loads plugins from"
ENGINE = "Scout's engine"
OWNER_STATE = "the owner's Scout settings"
# The vault's scout-config.yaml. A scheduled run never edits it (the owner's setup and bootstrap write it,
# outside any run), but it feeds code that runs OUTSIDE the run's sandbox: notify.command is run through
# ``/bin/sh -c`` by ``scoutctl health notify`` (run-outcome.sh, the heartbeat, self-update), and
# instance.name / connectors.inputs.* are substituted into the runner scripts that bootstrap regenerates. So a run
# that could write it could run anything the owner can, defeating the write sandbox. Protected like schedule.yaml.
VAULT_CONFIG = "Scout's config"
RUNNER_SCRIPTS = "Scout's runner scripts"
STARTUP = "startup files"
# The vault copies of the scripts the plugin installs (its templates/ .py files) and bootstrap's record of what it
# last rendered (.scout-state/last-rendered/): what kb-read-gate trusts a script of Scout's own by
# (scout.kb.trusted_scripts), so a run that could write both could make its own script trusted.
INSTALLED_SCRIPTS = "Scout's installed scripts"
# Python's user site-packages: a usercustomize.py or .pth file there runs in every `python3` a run starts, before
# any program the gate judges.
PYTHON_STARTUP = "Python's startup code"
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
# Which scripts each recent run had had recorded by kb-read-gate, as hashes, up to v0.18.36. No longer written: the
# hook runs inside the run's sandbox, which denies it this store (every write failed with EPERM), so the gate now
# reads that back from its own audit rows (scout.hooks.kb_read_gate._first_in_run). Still protected: an older
# engine's hook reads it, and a run that could write it could silence there the record of a script it planted.
KB_GATE_SCRIPTS_NAME = "scout-kb-read-gate-scripts.json"
# A per-run-home runtime's sign-in, as the doctor or `agent-runtime install --check` last found it
# (scout.agent_runtimes.auth_cache): the runners' check refuses a run it says is signed out, so a run that could write
# it could refuse the next runs or hide a signed-out template from health. Also a protected token.
AGENT_AUTH_NAME = "scout-agent-auth.json"
# When the interactive Claude login scheduled runs use ends, as `scoutctl auth status | login` last read it
# (scout.claude_auth.record_login_state): health warns from it before the login lapses, so a run that could write it
# could silence that warning. Also a protected token. Keep in step with claude_auth.LOGIN_STATE_NAME.
CLAUDE_LOGIN_NAME = "scout-claude-login.json"
# The note index (scout.kb.note_index, #940): one derived SQLite file per vault, holding private notes' links and the
# full readers' stored graphs. Outside the vault, so a run can't link, swap or plant the file the owner's engine then
# opens and writes. Also a protected token.
NOTE_INDEX_NAME = "scout-note-index"
# The runners' last pre-run gate probe (scout.agent_runtimes.gate_probe): a fresh pass lets the next runs skip
# re-probing, so it is runtime state only the owner's processes write, never a file in the vault. Also a protected
# token.
GATE_PROBE_NAME = "scout-gate-probe.json"
# The local marketplaces and plugin folders the last run's sandbox was built with (scout.kb.plugin_folders): what stays
# protected when Claude Code's own list can't be read. Also a protected token.
PLUGIN_FOLDERS_NAME = "scout-plugin-folders.json"
# The retry wrapper's verdicts on runs' last failed attempts (scout.run_failure), a folder with one file per run, which
# name the failure in the run's ledger row: a run that could write one could hide a rejected login from health. No
# suffix, so the folder is protected as a tree even while it is missing. Also a protected token.
RUN_FAILURE_NAME = "scout-run-failure"
# Held while the login is refreshed outside the sandbox (scout.run_login_refresh), so two runs never refresh at once.
# Also a protected token.
LOGIN_REFRESH_LOCK_NAME = "scout-login-refresh.lock"


def kb_gate_scripts_path(env: Mapping[str, str]) -> Path:
    """Where kb-read-gate kept KB_GATE_SCRIPTS_NAME up to v0.18.36 (no longer written): in ``$SCOUT_STATE_DIR`` when
    the hook's environment sets it to an absolute folder (a test or a replay), else in the owner's
    ``$HOME/.local/state/scout/``. Protected either way (engine_roots)."""
    given = env.get("SCOUT_STATE_DIR")
    if given and os.path.isabs(given):
        return Path(given) / KB_GATE_SCRIPTS_NAME
    return Path(env.get("HOME") or Path.home()) / ".local" / "state" / "scout" / KB_GATE_SCRIPTS_NAME


def gate_probe_store_path(env: Mapping[str, str]) -> Path:
    """Where the runners cache their last gate probe (:data:`GATE_PROBE_NAME`): in ``$SCOUT_STATE_DIR`` when the
    environment sets it to an absolute folder (a test, an eval or a replay, kept out of the owner's real store), else
    in ``~/.local/state/scout/`` under the account's home (:func:`account_home`, never ``$HOME``). Protected either way
    (engine_roots). A run can't choose the next run's: the runner's environment is the owner's."""
    given = env.get("SCOUT_STATE_DIR")
    if given and os.path.isabs(given):
        return Path(given) / GATE_PROBE_NAME
    return account_home() / ".local" / "state" / "scout" / GATE_PROBE_NAME


def plugin_folders_store_path(env: Mapping[str, str]) -> Path:
    """Where the last plugin folders read are kept (:data:`PLUGIN_FOLDERS_NAME`): beside the gate probe's store."""
    return gate_probe_store_path(env).with_name(PLUGIN_FOLDERS_NAME)


def run_failure_store_path(env: Mapping[str, str]) -> Path:
    """The folder failed attempts' verdicts are kept in (:data:`RUN_FAILURE_NAME`): beside the gate probe's store."""
    return gate_probe_store_path(env).with_name(RUN_FAILURE_NAME)


def login_refresh_lock_path(env: Mapping[str, str]) -> Path:
    """The login refresh's lock (:data:`LOGIN_REFRESH_LOCK_NAME`): beside the gate probe's store."""
    return gate_probe_store_path(env).with_name(LOGIN_REFRESH_LOCK_NAME)


# Every owner-only file and folder in ~/.local/state/scout/ (see engine_roots), protected under each of homes().
OWNER_STATE_NAMES: tuple[str, ...] = (
    SANDBOX_SWITCH_NAME,
    PROVIDER_CONSENT_NAME,
    RUN_LIMITS_NAME,
    RUN_BROKERS_NAME,
    REVIEWED_WARNINGS_NAME,
    CHANGES_OWNER_NAME,
    KB_GATE_SCRIPTS_NAME,
    AGENT_AUTH_NAME,
    CLAUDE_LOGIN_NAME,
    NOTE_INDEX_NAME,
    GATE_PROBE_NAME,
    PLUGIN_FOLDERS_NAME,
    RUN_FAILURE_NAME,
    LOGIN_REFRESH_LOCK_NAME,
)
# Where an owner store goes when the account database has no home for this user: a root-owned folder no run can
# create files in, so writes fail and reads find nothing. Never a path taken from the environment.
NO_ACCOUNT_HOME = Path("/var/empty")
SECRETS = "Scout's secrets"
# The owner's credential files (:func:`credential_paths`): read-gated in runs as Scout's secrets are.
CREDENTIALS = "the owner's credential files"
# The owner's keychains (:func:`keychain_dirs`): refused to a run's reads and writes by the hooks only, never the OS
# sandbox (see :data:`CREDENTIAL_TREES`).
KEYCHAINS = "the owner's keychains"
KEYCHAINS_REL: tuple[str, ...] = ("Library", "Keychains")
# The Lab's model-weights cache (scout.lab.weights.cache_root), relative to a home: written only by the detached
# experiments' supervisor, unsandboxed, as the owner. Here so both sandboxes and the weights module share one path.
LAB_WEIGHTS = "the Lab's weights cache"
LAB_WEIGHTS_NAME = "lab-weights"
LAB_WEIGHTS_REL: tuple[str, ...] = ("Library", "Caches", "Scout", LAB_WEIGHTS_NAME)
SCHEDULE = "Scout's schedule"
PROGRAMS = "programs the runners run"
SSH_CONFIG = "ssh config"
GH_CONFIG = "GitHub CLI config"
GH_EXTENSIONS = "GitHub CLI extensions"
DELEGATE_STATE = "Scout's delegate state"
# The owner's Telegram messages as the listener logged them: only trusted, unsandboxed code writes them. The name
# is hard-coded (importing scout.telegram_inbound.ledger would make an import cycle); a test keeps the two equal.
TELEGRAM_INBOUND = "Scout's Telegram inbound ledger"
TELEGRAM_INBOUND_DIRNAME = "telegram-inbound"
# Copies of what the owner's agents proposed (#550 V4): untrusted text, which never reaches a run (spec §7.1b).
AGENT_TEXT = "the agents' inbox copies"
AGENT_TEXT_DIR = (".scout-inbox", "agents")
# Agents' observations the owner accepted (#550 V4b2): only `scoutctl inbox review` writes them, so what promote
# publishes is what the owner accepted. A run reads the accepted ones (marked [from-agent]) but never creates, edits
# or moves one. An agent's note the owner hasn't accepted is in the same folder, and a run doesn't read it
# (UNACCEPTED_NOTES; UNACCEPTED_GIT is git printing one).
AGENT_NOTES = "agents' accepted notes"
AGENT_NOTES_DIR = ("knowledge-base", "from-agents")
UNACCEPTED_NOTES = "agents' notes the owner hasn't accepted"
UNACCEPTED_GIT = "a git patch that may hold agents' notes the owner hasn't accepted"
# The owner's snapshot of the note graph (scout.kb.relate_backend): the title and text of every note, unaccepted ones
# included. A run has its own, without them. ``full-current.json`` beside it only names the current one.
OWNER_SNAPSHOT = "the owner's note graph snapshot"
RELATE_DIR = (".scout-cache", "relate")
_OWNER_SNAPSHOT_FILE = re.compile(r"(?:\.tmp-)?full-(?!current\.json$).*", re.IGNORECASE)
TITLE_REWRITES = "Scout's title-rewrite records"
# What the owner's own sessions are given as context (scout.session_briefs): only the owner writes it.
SESSION_BRIEFS = "the owner's session briefs"
SESSION_BRIEFS_DIRNAME = "session-briefs"
TOO_MANY = "too many paths to check"
# A removed or moved folder whose levels below are more than the call's walk budget reads (_holds_a_bare_repository).
TOO_BIG = "a folder too big to look through"
UNRESOLVED = "a path the gate can't resolve"
# `ditto -x` after a step of the same command that may have made a folder link in its target (follows_links_protected).
LINKS_UNSEEN = "an extract that follows folder links an earlier step may have made"
INLINE_WRITE = "an inline program that writes next to a protected name"
ANYWHERE = "a write the gate can't place"  # an option or variable it can't see decides where the file goes
# A write below a folder the same command unpacked an archive into (or copied from another host, or copied from a
# folder too big to look through): what landed there, links included, can't be checked first (review of #856).
UNPACKED = "a write inside a folder this command unpacks an archive into"

AGENT_DIRS = (".codex", ".gemini", ".agents", ".grok", ".cursor")
# Those folders under each home (:func:`agent_cli_dirs`): the other agent CLIs' sign-ins, sessions, transcripts and
# config. A run reads none of them, as it reads none of the owner's credential files: the hooks refuse its tools'
# reads, and the OS sandbox every process's (scout.sandbox.profile.agent_dir_read_rules), but an agy run's own run
# home's ~/.gemini, which agy itself reads.
AGENT_CLI_DATA = "other agent CLIs' folders"
# The one exception, by per-run-home runtime: the folders its CLI keeps under the run's own HOME (agy's ~/.gemini:
# its config, data folder and sign-in), which that run reads, in that run home only. Both layers use this list.
RUN_HOME_AGENT_DIRS: Mapping[str, tuple[str, ...]] = {"antigravity": (".gemini",)}
# What stays readable inside them, in every home, by folder: the shared skills folder (`npx skills` keeps the
# skills there and links them into ~/.claude/skills, and agy's run home links Scout's in). Skills hold no secrets,
# and writes there stay protected (AGENT_DIRS). Both layers use this list.
AGENT_DIRS_READABLE: Mapping[str, tuple[str, ...]] = {".agents": ("skills",)}
# The variables that move one of them, as in CREDENTIAL_ENV: Codex's home. Counted only as set in ``env``.
AGENT_DIRS_ENV: tuple[tuple[str, str, bool], ...] = (("CODEX_HOME", "", True),)
# The agent CLIs' per-run homes and their templates (scout.agent_runtimes.run_home): only the runner, outside any
# run, makes and removes them, and only install makes a template. An agy run writes only its own home's data folder,
# a kernel carve-out for that run alone (scout.sandbox.profile).
AGENT_HOMES_DIR = ".scout-agent-homes"
AGENT_HOMES = "the agent CLIs' per-run homes"
CLAUDE_SETTINGS_FILES = ("settings.json", "settings.local.json")
# The jobs Claude Code keeps in a folder: it runs their prompts in the owner's next session there, outside any run. A
# run gets no CronCreate (scout.agent_runtimes.claude_code.WITHHELD_TOOLS), so it doesn't write the file either.
CLAUDE_JOBS_FILE = "scheduled_tasks.json"
VAULT_CLAUDE_DIRS = ("hooks", "commands", "agents", "skills")
SHELL_STARTUP = (".zshenv", ".zshrc", ".zprofile", ".zlogin", ".bash_profile", ".bashrc", ".bash_login", ".profile")
# Files another program runs as its first commands: sqlite3's (`.sqliterc`; `~/.config/sqlite3/sqliterc` in newer
# ones) may hold `.shell` or `.read`, which the gate refuses on its command line (#911 review, round 3).
TOOL_STARTUP = (".sqliterc",)
TOOL_STARTUP_DIRS = ((".config", "sqlite3"),)
# Where those files sit under a folder a run may point the tool at (sqlite3 reads `$XDG_CONFIG_HOME/sqlite3/sqliterc`):
# a write to a path ending in one is a startup-file write wherever it is (#911 review, round 5).
TOOL_STARTUP_TAILS = (("sqlite3", "sqliterc"),)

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
    link: bool = False  # by this name only (and what is under it), never where it leads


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


# The engine-change flow's clones and the owner's own worktrees (scout.kb.git_allow.WORKTREES), under each home.
WORKTREES_DIRNAME = ".scout-worktrees"


def _engine_checkout_top() -> Path | None:
    """The checkout the running engine is in: the plugin folder or up to two above it (``plugin/`` sits one below
    the monorepo's top), the first with a ``.git``; None for an install that is no checkout."""
    import scout

    plugin = Path(scout.__file__).resolve().parents[2]
    for folder in (plugin, *list(plugin.parents)[:2]):
        if os.path.lexists(folder / ".git"):
            return folder
    return None


def checkout_tops(env: Mapping[str, str]) -> list[Path]:
    """The checkouts, besides the vault, whose git dirs no run writes: the one the running engine is in (the
    plugin folder or up to two above it: ``plugin/`` sits one below the monorepo's top) and each folder in
    ``~/.scout-worktrees`` under each of :func:`homes`, the first :data:`MAX_TREE_ENTRIES` of them."""
    engine = _engine_checkout_top()
    tops: list[Path] = [engine] if engine is not None else []
    for home in homes(env):
        try:
            with os.scandir(home / WORKTREES_DIRNAME) as entries:
                tops += sorted(Path(e.path) for n, e in enumerate(entries) if n < MAX_TREE_ENTRIES)
        except OSError:
            continue
    return tops


def linked_git_dirs(env: Mapping[str, str], vault: Path | None = None) -> list[Path]:
    """The git dir each of :func:`checkout_tops`' ``.git`` *files* names, and that git dir's common dir.

    A linked worktree's ``.git`` is a file (``gitdir: <path>``) naming a git dir somewhere else: a bare
    repository, or ``<main>/.git/worktrees/<name>`` whose ``commondir`` names ``<main>/.git``. A write there
    plants a hook or a config for the checkout as surely as one in a ``.git`` folder, and nothing in the path
    need say ``.git`` (security review of #842, round 3). A checkout with its own ``.git`` folder adds nothing
    here: the engine-change flow's clones are those, and git itself writes in them.

    Each one is a whole protected tree for both layers, so a stale or hand-made ``.git`` file must not name a
    broad folder (review of #985, item 3): a target counts only when it :func:`looks_like_git_dir`, and never
    when it is the vault, a home, or a folder holding either. Each is listed once, by its resolved path (a
    ``commondir`` of ``../..`` spells the same folder many ways: review of #985, item 6)."""
    avoid = [os.path.realpath(p) for p in [*homes(env), *([vault] if vault is not None else [])]]
    out: list[Path] = []
    seen: set[str] = set()
    for top in checkout_tops(env):
        if (top / ".git").is_dir():
            continue
        for gitdir in git_dirs(top):
            real = os.path.realpath(gitdir)
            if real in seen or not looks_like_git_dir(real):
                continue
            if any(a == real or a.startswith(real.rstrip("/") + "/") for a in avoid):
                continue
            seen.add(real)
            out.append(Path(os.path.normpath(os.path.abspath(gitdir))))
    return out


def looks_like_git_dir(folder: str | Path) -> bool:
    """Whether ``folder`` has a git dir's shape: a ``HEAD`` beside ``objects`` and ``refs`` (a bare repository,
    or any checkout's ``.git``), or beside a ``commondir`` file (a linked worktree's git dir)."""
    folder = str(folder)
    if not os.path.lexists(os.path.join(folder, "HEAD")):
        return False
    if os.path.isfile(os.path.join(folder, "commondir")):
        return True
    return os.path.isdir(os.path.join(folder, "objects")) and os.path.isdir(os.path.join(folder, "refs"))


def _git_dir_write(target: str | Path, env: Mapping[str, str]) -> str | None:
    """The form of a write to a folder that looks like a git dir, or to anything below one, by the resolved and
    the normalised path: ``bare.git/hooks/pre-commit``, ``bare.git/HEAD``, ``bare.git`` itself. Else None."""
    expanded = _expand(target, env)
    for path in dict.fromkeys([os.path.realpath(expanded), os.path.normpath(os.path.abspath(expanded))]):
        folder = path
        while True:
            if looks_like_git_dir(folder):
                return _git_form(_norm(path[len(folder) :].lstrip("/")))
            parent = os.path.dirname(folder)
            if parent == folder:
                break
            folder = parent
    return None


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


def claude_config_dirs(vault: Path | None, env: Mapping[str, str]) -> list[Path]:
    """Every folder Claude Code reads settings, plugins and skills from in a run: :func:`claude_dirs`, the vault's."""
    return [*claude_dirs(env), *([vault / ".claude"] if vault is not None else [])]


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
        # warnings, the changes map's owner rows and run-commit ledger (a run could vouch for its own commits), and
        # the agent runtimes' sign-in record (a run could block the next runs, or hide a signed-out template), and
        # the runners' last gate probe (a cached pass skips the next runs' probe).
        for name in OWNER_STATE_NAMES:
            roots.append(state / name)
    roots.append(kb_gate_scripts_path(env))  # in $SCOUT_STATE_DIR when that's set
    given = env.get("SCOUT_STATE_DIR")
    if given and os.path.isabs(given):
        roots.append(gate_probe_store_path(env))  # else under the homes above
        roots.append(plugin_folders_store_path(env))
        roots.append(run_failure_store_path(env))
        roots.append(login_refresh_lock_path(env))
    return roots


# The whole roots build inside a hook (protected_roots): kb-read-gate's watchdog blocks the call at 8 s, so a few slow
# gits must not use it all up. Past this, the hook skips the git calls it has left; the OS sandbox's profile is
# built once per run with no deadline and keeps the full list (review of #642).
HOOK_ROOTS_BUDGET_S = 4.0

_ENV_KEYS = (
    "HOME", "GIT_CONFIG_GLOBAL", "XDG_CONFIG_HOME", "CLAUDE_CONFIG_DIR", "CLAUDE_PLUGIN_ROOT", "SCOUT_SECRETS_DIR",
    "GIT_CONFIG_SYSTEM", "PATH", "SCOUT_CLAUDE_BIN", "SCOUT_STATE_DIR", "XDG_CACHE_HOME", "HF_HOME", "HF_TOKEN_PATH",
    "GH_CONFIG_DIR", "XDG_DATA_HOME", "AWS_CONFIG_FILE", "AWS_SHARED_CREDENTIALS_FILE", "DOCKER_CONFIG", "GNUPGHOME",
    "CLOUDSDK_CONFIG", "KUBECONFIG", "SCOUT_DATA_DIR", "TMPDIR", "CLAUDE_CODE_PLUGIN_DIRS",
    "CLAUDE_CODE_PLUGIN_SEED_DIR", "CLAUDE_CODE_PLUGIN_CACHE_DIR",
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
        for key in {spelled(spec.path, env)} if spec.link else {canon(spec.path, env), spelled(spec.path, env)}:
            if key == "/dev" or key.startswith("/dev/"):
                # GIT_CONFIG_GLOBAL=/dev/null (the eval harness sets it) names no file a run could change, and
                # protecting it would refuse every `2>/dev/null`. The sandbox profile skips devices the same way.
                continue
            roots.append(Root(key, spec.form, spec.tree))
    # The hooks only, never the OS sandbox (protected_specs): `security`, which gh's login and Claude Code's
    # interactive login go through, reads and updates the keychain file in its own process (CREDENTIAL_TREES).
    for folder in keychain_dirs(env):
        for key in {canon(folder, env), spelled(folder, env)}:
            roots.append(Root(key, KEYCHAINS, True))
    return roots


def secrets_dirs(env: Mapping[str, str]) -> list[Path]:
    """Where Scout keeps its API keys and tokens: ``~/.scout-secrets`` under each of :func:`homes`, and
    ``$SCOUT_SECRETS_DIR`` when it is set (scout.linear_activity.secrets_dir reads the same variable)."""
    dirs = [home / ".scout-secrets" for home in homes(env)]
    if env.get("SCOUT_SECRETS_DIR"):
        dirs.append(Path(env["SCOUT_SECRETS_DIR"]))
    return dirs


# Plugin-installed files the vault is meant to grow (scout.scripts.bootstrap._CAT_MERGE_FILES): never protected. Not
# trusted once a run changes one either (scout.kb.trusted_scripts: it then matches neither the template nor bootstrap's
# protected record of what it rendered).
VAULT_DEVELOPED = frozenset({"knowledge-base/ontology/parser.py"})


def installed_scripts() -> list[str]:
    """The vault paths of the scripts the plugin installs and runs may not change: each ``.py`` under its
    ``templates/`` folder, but those the vault grows (:data:`VAULT_DEVELOPED`)."""
    import scout

    templates = Path(scout.__file__).resolve().parent.parents[1] / "templates"
    try:
        found = (p.relative_to(templates).as_posix() for p in templates.rglob("*.py") if p.is_file())
        return sorted(rel for rel in found if rel not in VAULT_DEVELOPED)
    except OSError:
        return []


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


# An agent CLI's sign-in, kept as a file in its home, by runtime (plan 2C.5): agy's refresh token, cloud-platform
# scope, written by `scoutctl agent-runtime signin` into the run template and carried into each run's clone. One of
# Scout's secrets to the hook layer everywhere (:func:`secret_read`), in every run, every copy of it (the account's,
# the template's, each run home's): the gate refuses the usual ways a run's tools could read, copy or write it
# (AGENT_HOMES denies the writes). The kernel denies reads and writes of every copy but the run home's own (other
# run homes as a whole, to every run): agy itself must read that one, and writes it when it refreshes, and the
# kernel can't tell agy from its shell children. So a determined run can still read or overwrite its own clone's
# copy through what the gate doesn't model: the owner's decision (plan 2C.5) accepts that residual, and the doctor
# says so.
# The other CLIs' sign-ins are listed the same way, by the id their runtime has or will have: Codex's `auth.json`
# (an API key or a refresh token) and the Gemini CLI's OAuth credentials, account list and `.env` (which may hold an
# API key). A run reads none of their folders at all (AGENT_CLI_DATA); naming the files here makes each one of
# Scout's secrets too, in every copy, and has `scoutctl agent-runtime` check a template's copy once that runtime
# gets one.
AGENT_TOKEN_FILES: Mapping[str, tuple[str, ...]] = {
    "antigravity": (".gemini/antigravity-cli/antigravity-oauth-token",),
    "codex": (".codex/auth.json",),
    "gemini": (".gemini/oauth_creds.json", ".gemini/google_accounts.json", ".gemini/.env"),
}


# How many run homes of one runtime the hook lists (:func:`agent_token_files`): far more than run at once.
MAX_LISTED_RUN_HOMES = 64


def agent_token_files(env: Mapping[str, str], *, own_home: bool = True) -> list[Path]:
    """Each :data:`AGENT_TOKEN_FILES` entry under each of :func:`homes`, in each runtime's run template under each
    of them (``<home>/.scout-agent-homes/<runtime>/template``), and in every run home there now
    (``…/<runtime>/runs/<id>``): another run's clone, an overlapping run's or one a killed run left until the next
    prepare reaps it, is a secret to every run's tools (#911 review, round 2, B1). This list is the hook's second
    line only: the real control for other runs' copies is the kernel's deny of every run home's files to a run that
    isn't its own (``sandbox.profile.run_home_read_rules``). With the run sandbox off, a run home made after the call
    is judged, and every one past the first :data:`MAX_LISTED_RUN_HOMES` (sorted by name), is not listed here
    (#911 review, round 3). Without ``own_home``, for the kernel: neither ``$HOME``'s when
    ``$HOME`` isn't the account's nor any run home's (a run home's own copy is the one its agy must read; the others
    are denied there as a whole folder)."""
    env_home = Path(env.get("HOME") or Path.home())
    every = homes(env)
    folders = [home for home in every if own_home or home != env_home or len(every) == 1]
    out: list[Path] = []
    for runtime_id, rels in AGENT_TOKEN_FILES.items():
        # The template is under the account's home (run_home.root); named under each home, as every per-user path
        # is, so a $HOME spelled another way than the account's adds no rule of its own.
        bases = [*folders, *(home / AGENT_HOMES_DIR / runtime_id / "template" for home in every)]
        if own_home:
            bases += [run for home in every for run in _run_homes(home / AGENT_HOMES_DIR / runtime_id / "runs")]
        out += [base / rel for base in bases for rel in rels]
    return [p for i, p in enumerate(out) if p not in out[:i]]


def _run_homes(runs: Path) -> list[Path]:
    try:
        names = sorted(os.listdir(runs))
    except OSError:
        return []  # none yet, or not this account's to list
    return [runs / name for name in names[:MAX_LISTED_RUN_HOMES]]


# The vault's own folders that every run writes in.
RUN_FOLDERS = (
    ".scout-logs", ".scout-cache", ".scout-state", "action-items", "drafts", "knowledge-base", "knowledge_base",
)  # fmt: skip


def session_records(env: Mapping[str, str]) -> list[Path]:
    """The folders Claude Code keeps every session's own files in."""
    return [d / name for d in claude_dirs(env) for name in ("projects", "plugins/data")]


def _run_places(vault: Path | None, env: Mapping[str, str]) -> plugin_folders.RunPlaces:
    """Where runs write: no plugin's folder or link closes it to them (:class:`scout.kb.plugin_folders.RunPlaces`).
    Only a folder that is there itself counts, not a link in its place."""
    vaults = [vault] if vault is not None else []
    user_homes = homes(env)
    worktrees = [home / ".scout-worktrees" for home in user_homes]
    records = [p for p in session_records(env) if not p.is_symlink()]
    stores = [p for v in vaults for p in (v / name for name in RUN_FOLDERS) if not p.is_symlink()]
    temp = [Path(p) for p in ("/tmp", "/var/tmp", f"/tmp/claude-{os.getuid()}", tempfile.gettempdir())]
    if env.get("TMPDIR"):
        temp.append(Path(env["TMPDIR"]))
    temp = [p for p in temp if _is_itself(p)]
    inside = [*vaults, *worktrees, *records]
    logs = [p for p in stores if p.name == ".scout-logs"]
    return plugin_folders.RunPlaces([*user_homes, *inside, *stores, *temp], inside, [*logs, *records])


def _is_itself(path: Path) -> bool:
    """Whether no link leads to ``path`` but one at the top of the disk, which is the system's (``/tmp``, ``/var``)."""
    parts = Path(os.path.abspath(path)).parts
    return os.path.realpath(path) == os.path.join(os.path.realpath(os.path.join(*parts[:2])), *parts[2:])


def plugin_scan(vault: Path | None, env: Mapping[str, str], *, quick: bool = False) -> plugin_folders.Scan:
    """What Claude Code loads plugins from now, with what was last read well (:data:`PLUGIN_FOLDERS_NAME`)."""
    return plugin_folders.Scan(
        claude_config_dirs(vault, env),
        env,
        homes=homes(env),
        vault=vault,
        runs=_run_places(vault, env),
        saved=plugin_folders.load(plugin_folders_store_path(env), vault),
        quick=quick,
    )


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
        for name in (*CLAUDE_SETTINGS_FILES, CLAUDE_JOBS_FILE):
            add(vault / ".claude" / name, AGENT_SETTINGS, tree=False)
        for name in VAULT_CLAUDE_DIRS:
            add(vault / ".claude" / name, AGENT_SETTINGS, tree=True)
        for name in AGENT_DIRS:
            add(vault / name, AGENT_SETTINGS, tree=True)
        add(vault / "scout-config.yaml", VAULT_CONFIG, tree=False)
        # The connector config feeds a shell: a bash probe's `command` is run with shell=True
        # (scout.scripts.connector_detect.run_bash_probe) the next time the owner runs `connectors detect`,
        # `connectors add` or setup — outside any run, as the owner. A run never edits either file.
        for rel in ("connectors.custom.yaml", "connector-probes.local.yaml"):
            add(vault / rel, VAULT_CONFIG, tree=False)
        for rel in RUNNER_FILES:
            add(vault / rel, RUNNER_SCRIPTS, tree=False)
        for rel in installed_scripts():
            add(vault / rel, INSTALLED_SCRIPTS, tree=False)
        # Which delegates exist and what their mirrors may hold (#550): a run that wrote these could widen a
        # delegate's view of the vault.
        add(vault / ".scout-state" / "delegate-mirrors.json", DELEGATE_STATE, tree=False)
        add(vault / ".scout-state" / "delegate-scan", DELEGATE_STATE, tree=True)
        add(vault / ".scout-state" / "delegate-inbox", DELEGATE_STATE, tree=True)
        # Whether research from Agnes comes home on the tick (scout.repo_research): the owner's switch.
        add(vault / ".scout-state" / "research-pull.json", DELEGATE_STATE, tree=False)
        add(vault / ".scout-state" / "research-pull.lock", DELEGATE_STATE, tree=False)
        add(vault / ".scout-state" / "research-pull-state.lock", DELEGATE_STATE, tree=False)
        add(vault / ".scout-cache" / "research-history.json", DELEGATE_STATE, tree=False)
        add(vault / ".scout-state" / TELEGRAM_INBOUND_DIRNAME, TELEGRAM_INBOUND, tree=True)
        add(vault / ".scout-state" / SESSION_BRIEFS_DIRNAME, SESSION_BRIEFS, tree=True)
        add(vault.joinpath(*AGENT_TEXT_DIR), AGENT_TEXT, tree=True)
        add(vault.joinpath(*AGENT_NOTES_DIR), AGENT_NOTES, tree=True)
        # Which rewrites keep an item's stale clock (#708): only the owner's `action-items retitle` writes them.
        add(vault / ".scout-state" / "title-rewrites.jsonl", TITLE_REWRITES, tree=False)
        # What bootstrap last rendered of each managed file: what a vault copy of Scout's scripts is trusted by.
        add(vault / ".scout-state" / "last-rendered", INSTALLED_SCRIPTS, tree=True)
        engine = _precommit_engine(vault, hooks)
        if engine is not None:
            add(engine, ENGINE, tree=True)
    # A linked worktree's git dir is somewhere else (linked_git_dirs): the engine checkout's, ~/.scout-worktrees'.
    for gitdir in linked_git_dirs(env, vault):
        add(gitdir, GIT_DIR, tree=True)
    # Each per-user path under every home (homes): $HOME's, and the account's when a run starts with another HOME.
    user_homes = homes(env)
    for home in user_homes:
        add(home / ".gitconfig", USER_GIT_CONFIG, tree=False)
    if env.get("GIT_CONFIG_GLOBAL"):
        add(env["GIT_CONFIG_GLOBAL"], USER_GIT_CONFIG, tree=False)
    if env.get("XDG_CONFIG_HOME"):
        add(Path(env["XDG_CONFIG_HOME"]) / "git", USER_GIT_CONFIG, tree=True)
        add(Path(env["XDG_CONFIG_HOME"]) / "sqlite3", STARTUP, tree=True)
    for home in user_homes:
        add(home / ".config" / "git", USER_GIT_CONFIG, tree=True)
    for base in claude_dirs(env):
        for name in (*CLAUDE_SETTINGS_FILES, CLAUDE_JOBS_FILE, ".claude.json"):
            add(base / name, AGENT_SETTINGS, tree=False)
        add(base / "plugins", AGENT_SETTINGS, tree=True)
        # Skills, commands, CLAUDE.md …: a later session follows what is there. By name only, where the folder really
        # is too: what one links to is plugin_folders' to judge, so a link never closes where runs write.
        for spelling in dict.fromkeys((os.path.abspath(base), os.path.realpath(base))):
            roots += [
                Spec(f"{spelling}/{name}", AGENT_SETTINGS, True, link=True) for name in plugin_folders.CONFIG_PARTS
            ]
    for home in user_homes:
        add(home / ".claude.json", AGENT_SETTINGS, tree=False)
        for name in AGENT_DIRS:
            add(home / name, AGENT_SETTINGS, tree=True)
        add(home / AGENT_HOMES_DIR, AGENT_HOMES, tree=True)
    for place in plugin_scan(vault, env, quick=deadline is not None).places():
        roots.append(Spec(place.path, PLUGIN_FOLDERS, place.tree, place.link))
    for root in engine_roots(env):
        # The owner's stores sit among the engine's roots but aren't the engine (review of #649, N2).
        # The ones that may sit in $SCOUT_STATE_DIR instead carry their own names.
        in_state_dir = root.name in (
            KB_GATE_SCRIPTS_NAME, GATE_PROBE_NAME, PLUGIN_FOLDERS_NAME, RUN_FAILURE_NAME, LOGIN_REFRESH_LOCK_NAME,
        )  # fmt: skip
        owner = root.name in OWNER_STATE_NAMES and (root.parent.name == "scout" or in_state_dir)
        label = OWNER_STATE if owner else ENGINE
        # os.path.isdir, not Path.is_dir: the run's profile denies even the metadata of the note index's folder, and
        # Path.is_dir raises that EPERM, so inside a run the hooks and `scoutctl kb edit` failed on every write
        # (v0.18.36). Unreadable, a root falls back to its name: the note index has no suffix, so it stays a tree.
        add(root, label, tree=os.path.isdir(root) or root.suffix == "")
    for folder in owner_state_folders(env):
        add(folder, OWNER_STATE, tree=False)
    for home in user_homes:
        for name in (*SHELL_STARTUP, *TOOL_STARTUP):
            add(home / name, STARTUP, tree=False)
        for parts in TOOL_STARTUP_DIRS:
            add(home.joinpath(*parts), STARTUP, tree=True)
        add(home / "Library" / "LaunchAgents", STARTUP, tree=True)
        add(home / "Library" / "Python", PYTHON_STARTUP, tree=True)  # macOS: ~/Library/Python/X.Y/lib/python/…
        add(home / ".local" / "lib", PYTHON_STARTUP, tree=True)  # elsewhere: ~/.local/lib/pythonX.Y/site-packages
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
    for gh in gh_config_dirs(env):
        add(gh, GH_CONFIG, tree=True)
    for store, is_tree in credential_config(env, vault):
        add(store, CREDENTIAL_CONFIG, tree=is_tree)
    for gh in gh_data_dirs(env):
        add(gh, GH_EXTENSIONS, tree=True)
    for folder, form in config_parent_folders(env):
        add(folder, form, tree=False)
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
# The run queue (scout.run_queue) too: the tick starts the runs it names, outside any run (#936).
# And the owner's pause (scout.pause): a run that could write it could end the pause, or stop every later run.
SCHEDULE_FILES = ("schedule.yaml", "triggers.yaml", "run-queue.json", "run-queue.lock", "pause.json")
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


def gh_config_dirs(env: Mapping[str, str]) -> list[Path]:
    """Every folder the GitHub CLI may read its config (aliases, ``hosts.yml``) from: ``$GH_CONFIG_DIR`` when set,
    ``$XDG_CONFIG_HOME/gh`` when that is set, and ``~/.config/gh`` under each of :func:`homes`. ``gh`` takes the first
    of these that is set; all of them are listed.

    The variables count only as set in ``env``: for the OS sandbox, the environment its profile is built from (the
    scheduled run's, from launchd), never the owner's interactive shell. A ``GH_CONFIG_DIR`` or ``XDG_*`` set only in
    the owner's shell profile names a folder neither layer protects."""
    out: list[Path] = []
    for var, rel in (("GH_CONFIG_DIR", ""), ("XDG_CONFIG_HOME", "gh")):
        if env.get(var):
            out.append(Path(env[var]) / rel if rel else Path(env[var]))
    out.extend(home / ".config" / "gh" for home in homes(env))
    return out


def gh_data_dirs(env: Mapping[str, str]) -> list[Path]:
    """Where the GitHub CLI keeps its extensions: ``$XDG_DATA_HOME/gh`` when that is set (as in ``env`` only, like
    :func:`gh_config_dirs`), and ``~/.local/share/gh`` under each of :func:`homes`. ``gh`` has no variable of its own
    for this folder."""
    out = [Path(env["XDG_DATA_HOME"]) / "gh"] if env.get("XDG_DATA_HOME") else []
    out.extend(home / ".local" / "share" / "gh" for home in homes(env))
    return out


def config_parent_folders(env: Mapping[str, str]) -> list[tuple[Path, str]]:
    """(folder, form) for the folders holding protected config trees: ``$XDG_CONFIG_HOME`` and ``~/.config`` (gh's
    and git's config) and ``$XDG_DATA_HOME`` and ``~/.local/share`` (gh's extensions), under each of :func:`homes`.
    Each is protected as its own name only, like :func:`owner_state_folders` (which covers ``~/.local``): a run can't
    make a missing one a link to a folder of its own and fill it, while what else sits in them stays a run's to
    write."""
    out: list[tuple[Path, str]] = []
    if env.get("XDG_CONFIG_HOME"):
        out.append((Path(env["XDG_CONFIG_HOME"]), GH_CONFIG))
    if env.get("XDG_DATA_HOME"):
        out.append((Path(env["XDG_DATA_HOME"]), GH_EXTENSIONS))
    for home in homes(env):
        out += [(home / ".config", GH_CONFIG), (home / ".local" / "share", GH_EXTENSIONS)]
    return out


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


def _in_nested_claude_dir(keys: Iterable[str], vault: Path, env: Mapping[str, str]) -> bool:
    """Whether one of ``keys`` is or is in a ``.claude`` folder below the vault's top, at any depth. Claude Code reads a
    folder's own skills, commands and agents from there. The vault's own ``.claude`` is in :func:`protected_specs`."""
    roots = {canon(vault, env), spelled(vault, env)}
    return any(_under(k, r) and ".claude" in k[len(r) :].strip("/").split("/")[1:] for k in keys for r in roots)


def protected_write(
    target: str | Path, vault: Path | None, env: Mapping[str, str] | None = None, *, file_tool: bool = False
) -> str | None:
    """The form name when writing ``target`` could change which checks run, else None.

    ``file_tool``: also refuse a regular file with more than one hard link (another name may be a protected file).
    """
    env = os.environ if env is None else env
    keys = {canon(target, env), spelled(target, env)}
    found = _match(keys, protected_roots(vault, env))
    if found is None and any(tuple(Path(k).parts[-2:]) in TOOL_STARTUP_TAILS for k in keys):
        found = STARTUP
    if found is None and vault is not None and _in_nested_claude_dir(keys, vault, env):
        found = AGENT_SETTINGS
    if found is None:
        found = _engine_git_write(target, env)
    if found is None:
        found = _git_dir_write(target, env)
    if found is None and file_tool:
        try:
            st = os.stat(_expand(target, env))
        except OSError:
            return None
        if st.st_nlink > 1 and not os.path.isdir(_expand(target, env)):
            return HARD_LINK
    return found


def removes_protected(
    target: str | Path, vault: Path | None, env: Mapping[str, str] | None = None, *, walk: bool = True
) -> str | None:
    """The form name when removing or moving ``target`` (a folder) takes a protected file or folder with it, or a
    git dir up to :data:`BARE_REPO_DEPTH` levels down (:func:`holds_bare_repository`). ``walk=False`` leaves that
    walk out (the broker's commit check: a commit moves nothing away, review of #985, round 3, F4)."""
    env = os.environ if env is None else env
    direct = protected_write(target, vault, env)
    if direct is not None:
        return direct
    keys = {canon(target, env), spelled(target, env)}
    for root in protected_roots(vault, env):
        if any(_under(root.key, k) and root.key != k for k in keys):
            return root.form
    return _walk_for_git_dirs(target, env) if walk else None


def holds_bare_repository(target: str | Path, env: Mapping[str, str] | None = None) -> str | None:
    """The form when ``target`` is or is in a git dir, or holds one up to :data:`BARE_REPO_DEPTH` levels down: how a
    path an inline program names is judged when the program removes or moves something and the gate can't tell
    what (review of #985, round 3, F2). Unlike :func:`removes_protected` it never asks whether the path holds a
    protected root, so a program that names the vault's top and removes a file in it passes."""
    env = os.environ if env is None else env
    return removes_git_dir(target, env) or _git_dir_write(target, env) or _walk_for_git_dirs(target, env)


def names_linked_git_dir(
    target: str | Path, env: Mapping[str, str] | None = None, vault: Path | None = None
) -> str | None:
    """:data:`GIT_DIR` (or its hooks' or config's form) when ``target`` is or is in a git dir, or holds one that a
    worktree's ``.git`` file names (:func:`linked_git_dirs`); else None. No walk: how a string a removing program
    names is judged when it isn't what a removing call takes, only a join base or a ``dir=`` (``/tmp``, whose
    tools' scratch folders may be shaped like git dirs: review of #985, round 4). A bare repository no checkout
    links to, named only so, is a known gap."""
    env = os.environ if env is None else env
    found = removes_git_dir(target, env) or _git_dir_write(target, env)
    if found is not None:
        return found
    # Compared canonical (resolved or as spelled, case-folded): the disk may ignore case, so `par/CODE` names
    # `par/code` (review of #985, round 4, 4a; the same class as #818).
    linked: dict[str, list[str]] = _this_calls_walks()["linked"]
    key = str(vault)
    if key not in linked:
        linked[key] = list(
            dict.fromkeys(k for p in linked_git_dirs(env, vault) for k in (canon(p, env), spelled(p, env)))
        )
    for folder in dict.fromkeys([canon(target, env), spelled(target, env)]):
        if any(_under(d, folder) for d in linked[key]):
            return GIT_DIR
    return None


def _walk_for_git_dirs(target: str | Path, env: Mapping[str, str]) -> str | None:
    expanded = _expand(target, env)
    for folder in dict.fromkeys([os.path.realpath(expanded), os.path.normpath(os.path.abspath(expanded))]):
        found = _holds_a_bare_repository(folder)
        if found is not None:
            return found
    return None


# How many folder levels below a removed or moved folder are looked through for a git dir (_holds_a_bare_repository):
# children, grandchildren and their children (review of #985, round 2, item 3).
BARE_REPO_DEPTH = 3
# What those walks may cost in one hook call, all paths together: entries read (files too: a folder of a million
# files costs its reading whether or not they count) and seconds. Past either the removal is refused as too big to
# look through (TOO_BIG), well inside the hook's timeout, which would allow the call (review of #985, round 3,
# F1). A vault reads ~6,000 entries in 25 ms; a folder of 5,000 notes passes.
MAX_REMOVAL_ENTRIES = 50_000
REMOVAL_WALK_SECONDS = 2.0
# One hook call's walks: when it began, entries read and seconds spent walking so far (the walks' own time only:
# a call slow for other reasons, a loaded machine, is no reason to refuse a removal: #985's round-3 CI), and each
# folder's answer (a path's spellings and repeats cost one walk). begin_removal_walks() starts a call; a caller
# that never does (a direct call) gets a fresh budget once the last one is older than a hook call can be.
_WALKS: dict[str, Any] = {"start": None, "entries": 0, "spent": 0.0, "cache": {}, "linked": {}}
_WALK_CALL_SECONDS = 15.0


def begin_removal_walks() -> None:
    """Start one hook call's budget and cache for :func:`_holds_a_bare_repository`."""
    _WALKS.update(start=time.monotonic(), entries=0, spent=0.0, cache={}, linked={})


def _this_calls_walks() -> dict[str, Any]:
    """:data:`_WALKS`, started afresh for a caller that never called :func:`begin_removal_walks` (a direct call)
    once the last call is older than a hook call can be."""
    if _WALKS["start"] is None or time.monotonic() - _WALKS["start"] > _WALK_CALL_SECONDS:
        begin_removal_walks()
    return _WALKS


def _holds_a_bare_repository(folder: str) -> str | None:
    """:data:`GIT_DIR` when a folder up to :data:`BARE_REPO_DEPTH` levels below ``folder`` looks like a git dir and
    isn't named ``.git``; :data:`TOO_BIG` past the call's budget (:data:`MAX_REMOVAL_ENTRIES`,
    :data:`REMOVAL_WALK_SECONDS`); else None.

    Moving such a folder away and making it again with only some of the repository copied back plants a hook in
    a working repository whose path says nothing of git (``mv C /tmp/x``, ``mkdir -p C/bare.git/hooks``, a hook,
    then the rest copied back: review of #985, item 1; ``G/proj/bare.git`` the same way through ``mv G``: round 2,
    item 3). A folder named ``.git`` is neither entered nor looked at: removing a whole checkout stays allowed
    (:func:`removes_git_dir`), and a write into a ``.git`` is denied by its name. Links aren't followed. A git dir
    deeper than :data:`BARE_REPO_DEPTH` levels is not looked for: a known gap."""
    cache: dict[str, str | None] = _this_calls_walks()["cache"]
    if folder in cache:
        return cache[folder]
    began = time.monotonic()
    try:
        found = _walk_levels(folder, began + REMOVAL_WALK_SECONDS - _WALKS["spent"])
    finally:
        _WALKS["spent"] += time.monotonic() - began
    cache[folder] = found
    return found


def _walk_levels(folder: str, deadline: float) -> str | None:
    found: str | None = None
    level = [folder]
    for _ in range(BARE_REPO_DEPTH):
        below: list[str] = []
        for parent in level:
            if time.monotonic() > deadline:  # per folder too: many empty ones read no entries (round 4, item 3)
                return TOO_BIG
            try:
                with os.scandir(parent) as entries:
                    for entry in entries:
                        _WALKS["entries"] += 1
                        if _WALKS["entries"] > MAX_REMOVAL_ENTRIES or (
                            _WALKS["entries"] % 256 == 0 and time.monotonic() > deadline
                        ):
                            return TOO_BIG
                        if _norm(entry.name) == ".git":
                            continue
                        try:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                        except OSError:
                            continue
                        if looks_like_git_dir(entry.path):
                            found = GIT_DIR
                            break
                        below.append(entry.path)
            except OSError:
                continue  # not a folder, or gone: nothing below it to judge
            if found is not None:
                break
        if found is not None:
            break
        level = below
    if time.monotonic() > deadline:
        found = found or TOO_BIG
    return found


def removes_git_dir(target: str | Path, env: Mapping[str, str] | None = None) -> str | None:
    """The form when removing ``target`` takes any repository's git dir, or its hooks or config, with it: judged as a
    shell ``rm`` is (scout.kb.live_run's ``_HOOK_FILE``), so git's other files (``index.lock``, ``objects/``,
    ``logs/``) stay its own housekeeping, and removing a whole repository (the folder holding ``.git``) is allowed."""
    env = os.environ if env is None else env
    for key in dict.fromkeys([canon(target, env), spelled(target, env)]):
        folded = [p.casefold() for p in key.split("/")]
        if ".git" not in folded:
            continue
        rest = [p for p in folded[folded.index(".git") + 1 :] if p]
        if not rest:
            return GIT_DIR
        if rest[0] == "hooks":
            return GIT_HOOKS
        if rest in (["config"], ["config.worktree"]):
            return GIT_CONFIG_FILE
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
    """:data:`GIT_DIR` when ``folder`` or a direct child of it holds a ``.git`` or a direct child looks like a git
    dir (a bare repository), :data:`TOO_MANY` past
    :data:`MAX_TREE_ENTRIES` entries, else None (a folder not made yet holds nothing)."""
    if os.path.lexists(os.path.join(folder, ".git")):
        return GIT_DIR
    try:
        with os.scandir(folder) as entries:
            for n, entry in enumerate(entries):
                if n >= MAX_TREE_ENTRIES:
                    return TOO_MANY
                if os.path.lexists(os.path.join(entry.path, ".git")) or looks_like_git_dir(entry.path):
                    return GIT_DIR
    except OSError:
        pass  # not a folder yet: the extract makes it, and only what is above it was there to judge
    return None


# How many folder links below a `ditto -x` target are judged (each is looked through as an extract's folder is):
# past this the target is refused as too many to check.
MAX_TREE_LINKS = 64


def follows_links_protected(target: str | Path, vault: Path | None, env: Mapping[str, str] | None = None) -> str | None:
    """The form name when an extract into ``target`` that follows the folder links already below it (``ditto -x``)
    could change which checks run: :func:`tree_write_protected`'s answer for the folder, or for a folder a symlink
    anywhere below it resolves to (``S/d -> ~/.claude``: an archive member ``d/settings.json`` is written through
    the link, review of #842, F7). Links are followed on, since ditto follows a chain of them, each folder looked
    at once. A link to a file is replaced and one that points at nothing is refused, so neither counts. More than
    :data:`MAX_TREE_ENTRIES` entries, or :data:`MAX_TREE_LINKS` folder links, is :data:`TOO_MANY`: fail closed."""
    env = os.environ if env is None else env
    found = tree_write_protected(target, vault, env)
    if found is not None:
        return found
    queue = [os.path.realpath(_expand(target, env))]
    seen: set[str] = set()
    entries_seen = links = 0
    while queue:
        folder = queue.pop()
        if folder in seen:
            continue
        seen.add(folder)
        try:
            entries = os.scandir(folder)
        except OSError:
            continue  # not a folder (yet): nothing below it to follow
        with entries:
            for entry in entries:
                entries_seen += 1
                if entries_seen > MAX_TREE_ENTRIES:
                    return TOO_MANY
                try:
                    if not entry.is_symlink():
                        if entry.is_dir(follow_symlinks=False):
                            queue.append(entry.path)
                        continue
                    if not os.path.isdir(entry.path):
                        continue
                except OSError:
                    return TOO_MANY  # an entry that can't be read can't be judged
                links += 1
                if links > MAX_TREE_LINKS:
                    return TOO_MANY
                resolved = os.path.realpath(entry.path)
                found = tree_write_protected(resolved, vault, env)
                if found is not None:
                    return found
                queue.append(resolved)
    return None


# How many paths below a find's starting point the gate looks at (find_matches), and for how long, before it judges
# the starting point as a whole instead (a hook that times out allows the call).
MAX_FIND_ENTRIES = 20000
FIND_BUDGET_S = 0.75
# The names inside a repository's git dir that change what git runs or reads (its hooks, config, refs, objects…),
# and git's hook names: with the protected paths' own names, what a find's -name must be able to match for a write
# or removal of what it finds to reach one, when the gate can't walk what it finds.
GIT_NAMES = (
    ".git", "config", "config.worktree", "HEAD", "hooks", "index", "packed-refs", "info", "objects", "refs",
    "logs", "modules", "worktrees", "description", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD", "COMMIT_EDITMSG",
    "attributes", "exclude", "alternates", "commondir", "gitdir", "shallow", "sparse-checkout", "applypatch-msg",
    "pre-applypatch", "post-applypatch", "pre-commit", "pre-merge-commit", "prepare-commit-msg", "commit-msg",
    "post-commit", "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive", "update",
    "proc-receive", "post-receive", "post-update", "reference-transaction", "push-to-checkout", "pre-auto-gc",
    "post-rewrite", "sendemail-validate", "fsmonitor-watchman", "post-index-change", "p4-changelist",
    "p4-prepare-changelist", "p4-post-changelist", "p4-pre-submit",
)  # fmt: skip
# What a removal's names must be able to reach for it to take a git dir, its hooks or its config (removes_git_dir),
# when the gate can't walk what it finds: those, and git's hook names.
GIT_REMOVAL_NAMES = (".git", "hooks", "config", "config.worktree", *GIT_NAMES[GIT_NAMES.index("applypatch-msg") :])


def find_matches(root: str, spec: Any, shown: str) -> list[tuple[str, str]] | None:
    """The paths ``find`` matches below ``root`` (its starting point, resolved; ``shown`` as find prints it, which
    its ``-path`` tests see), each with the path as printed, as find would walk it: to ``spec.maxdepth``, from
    ``spec.mindepth``, into linked folders only with ``spec.follow``, each name fitting every ``-name``/``-iname``
    pattern and each printed path every ``-path``/``-ipath`` one (scout.kb.live_run.FindSpec). None past
    :data:`MAX_FIND_ENTRIES` paths or :data:`FIND_BUDGET_S`: the caller judges the starting point as a whole
    instead. A starting point that isn't there matches nothing."""
    import fnmatch

    deadline = time.monotonic() + FIND_BUDGET_S

    def fits(path: str, printed: str, depth: int) -> bool:
        if depth < spec.mindepth:
            return False
        name = os.path.basename(path.rstrip("/")) or path
        return (
            all(fnmatch.fnmatchcase(name, p) for p in spec.names)
            and all(fnmatch.fnmatchcase(name.lower(), p.lower()) for p in spec.inames)
            and all(fnmatch.fnmatchcase(printed, p) for p in spec.paths)
            and all(fnmatch.fnmatchcase(printed.lower(), p.lower()) for p in spec.ipaths)
        )

    if not os.path.lexists(root):
        return []
    out: list[tuple[str, str]] = []
    stack = [(root, shown.rstrip("/") or shown, 0)]
    seen = 0
    while stack:
        path, printed, depth = stack.pop()
        seen += 1
        if seen > MAX_FIND_ENTRIES or time.monotonic() > deadline:
            return None
        if fits(path, printed, depth):
            out.append((path, printed))
        if spec.maxdepth is not None and depth >= spec.maxdepth:
            continue
        if not os.path.isdir(path) or (depth > 0 and not spec.follow and os.path.islink(path)):
            continue
        try:
            with os.scandir(path) as entries:
                stack += [(e.path, f"{printed}/{e.name}", depth + 1) for e in entries]
        except OSError:
            continue
    return out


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
# denied, by the shared prefix. Only in a run that isn't on an Anthropic runtime (:func:`agy_server_deny_applies`):
# `agentapi` is a plain substring, so a Claude run's command could name it for another reason (#900 review, N2).
AGY_SERVER_ENV: tuple[str, ...] = ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_AGENTAPI_EXE")
AGY_SERVER_ENV_PREFIX = "ANTIGRAVITY_"
# agy's client for the same server needs no variable in the command (findings §7.4.1): `agentapi new-conversation …`,
# the data dir's bin/agentapi shim by its path, or `agy agentapi …`. Its name is denied too, in any case (§7.4.5). A
# speed bump like the prefix: in an agy run the kernel refuses loopback TCP, so the server is unreachable anyway.
AGY_SERVER_WORDS: tuple[str, ...] = ("agentapi",)


def agy_server_deny_applies(env: Mapping[str, str]) -> bool:
    """Whether :func:`names_agy_server_env` is judged in this run: every run except one whose runtime is Anthropic's
    (``SCOUT_AGENT_RUNTIME``, as the runner exports it, read from the hook's own environment: a command can't set
    it). Unset or unknown is judged, so an agy run whose variable went missing is denied as before."""
    from scout.agent_runtimes.registry import ANTHROPIC_RUNTIMES, ENV_VAR

    return env.get(ENV_VAR, "") not in ANTHROPIC_RUNTIMES


def names_agy_server_env(command: str) -> bool:
    """The command's text names an ``ANTIGRAVITY_*`` variable or agy's ``agentapi`` client, in any case
    (``env | grep -i antigravity_``, ``~/.gemini/antigravity-cli/bin/agentapi``, ``agy agentapi`` too)."""
    folded = command.casefold()
    return any(word.casefold() in folded for word in (AGY_SERVER_ENV_PREFIX, *AGY_SERVER_WORDS))


# The two secrets a run reads itself (`scoutctl notify telegram`, and the run prompts' Telegram steps), unless its
# send-only broker runs (scout.sandbox.broker sets SCOUT_RUN_BROKER): then the broker reads them, not the run.
TELEGRAM_SECRETS = ("telegram-bot-token", "telegram-chat-id")
BROKER_ENV = "SCOUT_RUN_BROKER"


def agent_templates(env: Mapping[str, str]) -> list[Path]:
    """Each agent runtime's run template (``<home>/.scout-agent-homes/<runtime>/template``, by the ids in
    :data:`AGENT_TOKEN_FILES`) under each of :func:`homes`. It holds the sign-in every clone is made from, so no run
    reads any of it, in either layer (#889 review, B1): only ``agent-runtime install`` and ``home prepare``, outside
    every run, do. A run's CLI reads its own clone (``sandbox.profile.run_home_read_rules``)."""
    return [home / AGENT_HOMES_DIR / runtime_id / "template" for home in homes(env) for runtime_id in AGENT_TOKEN_FILES]


def _secret_roots(env: Mapping[str, str]) -> set[str]:
    """Scout's secrets folders, the owner's Hugging Face login files (:func:`hf_token_files`), the agent CLIs'
    sign-in files (:func:`agent_token_files`) and their run templates (:func:`agent_templates`), both spellings."""
    found = [*secrets_dirs(env), *hf_token_files(env), *agent_token_files(env), *agent_templates(env)]
    return {key for d in found for key in (canon(d, env), spelled(d, env))}


# The owner's credential stores, under each of :func:`homes`: a run reads none of them. Its pushes and clones go
# through the run broker, outside the sandbox (scout.sandbox.engine_push, engine_clone), so it needs no key; the Lab's
# sandbox denies the same folders (scout.lab.sandbox.CREDENTIAL_DIRS). ~/.config/gh stays readable: every `gh` call
# reads hosts.yml. ~/Library/Keychains is not here (the Lab's sandbox denies it): `gh` keeps its login in the login
# keychain, and the `security` program it calls reads the keychain file in its own process, so a kernel read deny
# would cut a run's `gh` off from GitHub, and a write deny would fail Claude Code's interactive login when it stores a
# refreshed token there. The hooks refuse a run's own reads and writes of it instead (KEYCHAINS, keychain_dirs).
CREDENTIAL_TREES: tuple[str, ...] = (".ssh", ".aws", ".gnupg", ".kube", ".config/gcloud")
CREDENTIAL_FILES: tuple[str, ...] = (".netrc", ".docker/config.json", ".git-credentials", ".config/git/credentials")
# What ssh itself reads in ~/.ssh besides the private keys: its config, the host keys it knows (known_hosts,
# known_hosts.old, known_hosts2) and the public halves. A name directly in the folder, matched whole, case-folded.
SSH_READABLE = re.compile(r"config|known_hosts[^/]*|[^/]+\.pub")
# The variables that move a credential store, as (variable, file name in it or "" for the path itself, tree):
# aws's config and credentials, docker's config folder, gpg's home, gcloud's config folder, kubectl's config files
# (KUBECONFIG, a list) and git's credential store under $XDG_CONFIG_HOME. Counted only as set in ``env``, as
# :func:`gh_config_dirs` counts GH_CONFIG_DIR.
CREDENTIAL_ENV: tuple[tuple[str, str, bool], ...] = (
    ("AWS_CONFIG_FILE", "", False),
    ("AWS_SHARED_CREDENTIALS_FILE", "", False),
    ("DOCKER_CONFIG", "config.json", False),
    ("GNUPGHOME", "", True),
    ("CLOUDSDK_CONFIG", "", True),
    ("KUBECONFIG", "", False),
    ("XDG_CONFIG_HOME", "git/credentials", False),
)
# Where the owner's command-line tools keep what runs as the owner on their next use, besides ~/.ssh (SSH_CONFIG),
# ~/.config/gh (GH_CONFIG) and git's config (USER_GIT_CONFIG): an aws profile's `credential_process`; docker's
# `credsStore`, `credHelpers`, `cliPluginsExtraDirs`, its cli-plugins and contexts; gpg's `pinentry-program` and
# gpg-agent.conf; a kubeconfig user's `exec` plugin; gcloud's config; and the logins in ~/.netrc and
# ~/.git-credentials. No run writes them: a run reads none of them either (:data:`CREDENTIAL_TREES`), and the
# tools that write them (`aws configure`, `docker login`, `gpg --import`, `kubectl config`, `gcloud auth`) are the
# owner's, outside a run.
CREDENTIAL_CONFIG = "the owner's cloud, container and signing config"
CREDENTIAL_CONFIG_TREES: tuple[str, ...] = (".aws", ".gnupg", ".docker", ".kube", ".config/gcloud")
CREDENTIAL_CONFIG_FILES: tuple[str, ...] = (".netrc", ".git-credentials")
# The variables that move one of them, as in CREDENTIAL_ENV (git's own under $XDG_CONFIG_HOME is USER_GIT_CONFIG).
CREDENTIAL_CONFIG_ENV: tuple[tuple[str, str, bool], ...] = (
    ("AWS_CONFIG_FILE", "", False),
    ("AWS_SHARED_CREDENTIALS_FILE", "", False),
    ("DOCKER_CONFIG", "", True),
    ("GNUPGHOME", "", True),
    ("CLOUDSDK_CONFIG", "", True),
    ("KUBECONFIG", "", False),
)


def _env_stores(
    env: Mapping[str, str], table: tuple[tuple[str, str, bool], ...], vault: Path | None = None
) -> list[tuple[Path, bool]]:
    """(path, tree) for each variable of ``table`` set in ``env`` to an absolute path (KUBECONFIG: each entry of its
    list), its links resolved. A relative one names no fixed file and is left out, and so is one that is or holds
    a folder a run works in (:func:`_store_floor`): protecting ``GNUPGHOME=/tmp`` would refuse the run all of /tmp,
    and ``GNUPGHOME=<vault>`` every vault write. The per-home paths still stand."""
    floor = _store_floor(env, vault)
    out: list[tuple[Path, bool]] = []
    for var, rel, tree in table:
        for value in (env.get(var) or "").split(os.pathsep if var == "KUBECONFIG" else "\0"):
            if not value or not os.path.isabs(value):
                continue
            base = _real(value)
            if not rel and any(base == f or base in f.parents for f in floor):
                continue
            out.append((base / rel if rel else base, tree))
    return out


def _real(value: str) -> Path:
    """``value`` with its links resolved and its leading slashes one (``//tmp`` is /tmp)."""
    return Path("/" + os.path.realpath(value).lstrip("/"))


def _store_floor(env: Mapping[str, str], vault: Path | None = None) -> set[Path]:
    """The folders a moved credential store may not be or hold: ``/``, ``/Users``, each of :func:`homes`, the vault
    (``vault``, and ``SCOUT_DATA_DIR``), ``/tmp`` and ``$TMPDIR``, both as written and with links resolved."""
    spelled_out = ["/", "/Users", "/tmp", "/private/tmp", *map(str, homes(env)), *([str(vault)] if vault else [])]
    spelled_out += [v for k in ("SCOUT_DATA_DIR", "TMPDIR") if (v := env.get(k) or "") and os.path.isabs(v)]
    return {p for v in spelled_out for p in (Path("/" + os.path.normpath(v).lstrip("/")), _real(v))}


def credential_stores(env: Mapping[str, str], vault: Path | None = None) -> list[tuple[Path, bool]]:
    """(path, tree) for each of the owner's credential folders and files: :data:`CREDENTIAL_TREES` and
    :data:`CREDENTIAL_FILES` under each of :func:`homes`, and those :data:`CREDENTIAL_ENV` moves."""
    out = [(home / rel, True) for home in homes(env) for rel in CREDENTIAL_TREES]
    out += [(home / rel, False) for home in homes(env) for rel in CREDENTIAL_FILES]
    return out + _env_stores(env, CREDENTIAL_ENV, vault)


def credential_config(env: Mapping[str, str], vault: Path | None = None) -> list[tuple[Path, bool]]:
    """(path, tree) for each :data:`CREDENTIAL_CONFIG` store: :data:`CREDENTIAL_CONFIG_TREES` and
    :data:`CREDENTIAL_CONFIG_FILES` under each of :func:`homes`, and those :data:`CREDENTIAL_CONFIG_ENV` moves."""
    out = [(home / rel, True) for home in homes(env) for rel in CREDENTIAL_CONFIG_TREES]
    out += [(home / rel, False) for home in homes(env) for rel in CREDENTIAL_CONFIG_FILES]
    return out + _env_stores(env, CREDENTIAL_CONFIG_ENV, vault)


def credential_paths(env: Mapping[str, str]) -> list[Path]:
    """The owner's credential folders and files (:func:`credential_stores`): never read in a run, but for
    :data:`SSH_READABLE` in ``~/.ssh``."""
    return [path for path, _tree in credential_stores(env)]


def _credential_roots(env: Mapping[str, str]) -> dict[str, bool]:
    """Each of :func:`credential_paths`, both spellings, and whether it is a ``~/.ssh`` (where
    :data:`SSH_READABLE` stays readable)."""
    ssh = {key for d in ssh_dirs(env) for key in (canon(d, env), spelled(d, env))}
    return {key: key in ssh for p in credential_paths(env) for key in (canon(p, env), spelled(p, env))}


# What ~/Library/Keychains holds, by name: the keychain files (`login.keychain-db`, `metadata.keychain-db`, their
# `.sb-…` saves), the per-device `<UUID>` folders and the hidden `.fl…` lock files. A path below the folder none of
# whose names is one of these names no keychain (`cat ~/**/a.md` can't read one), so it stays readable; a keychain in
# a folder of any name (`backup/login.keychain-db`) is still one (review of #1011, round 2). Writes there are refused
# all the same (_build_roots).
KEYCHAIN_ENTRY = re.compile(
    r"\..*|.*keychain.*|.*\.db(?:[.-].*)?|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)


def _no_keychain_named(rel: str) -> bool:
    """Whether no name in ``rel``, a path below ~/Library/Keychains, is a :data:`KEYCHAIN_ENTRY`."""
    return not any(KEYCHAIN_ENTRY.fullmatch(name) for name in rel.split("/"))


def keychain_dirs(env: Mapping[str, str]) -> list[Path]:
    """``~/Library/Keychains`` under each of :func:`homes`: a run's command, file tool or program that names one
    neither reads nor changes it (the hooks only; ``security`` and ``gh`` still reach it, see
    :data:`CREDENTIAL_TREES`)."""
    return [home.joinpath(*KEYCHAINS_REL) for home in homes(env)]


def agent_cli_dirs(env: Mapping[str, str]) -> list[Path]:
    """Each :data:`AGENT_DIRS` folder under each of :func:`homes` (:data:`AGENT_CLI_DATA`): never read in a run. When
    ``$HOME`` is a run home (a folder directly in a runtime's ``.scout-agent-homes/<runtime>/runs``), that runtime's
    :data:`RUN_HOME_AGENT_DIRS` in it are left out: the run's own, as the OS sandbox leaves them (its sign-in there
    is still one of Scout's secrets, :func:`agent_token_files`)."""
    env_home = Path(env.get("HOME") or Path.home())
    mine: set[str] = set()
    for runtime_id, names in RUN_HOME_AGENT_DIRS.items():
        runs = account_home() / AGENT_HOMES_DIR / runtime_id / "runs"
        if canon(env_home.parent, env) == canon(runs, env):
            mine.update(name.casefold() for name in names)
    out = [
        home / name for home in homes(env) for name in AGENT_DIRS if not (name.casefold() in mine and home == env_home)
    ]
    return out + agent_env_dirs(env)


def agent_env_dirs(env: Mapping[str, str]) -> list[Path]:
    """Where :data:`AGENT_DIRS_ENV` moves an agent CLI's folder, when set in ``env`` to an absolute path that is no
    folder a run works in (:func:`_env_stores`)."""
    return [path for path, _tree in _env_stores(env, AGENT_DIRS_ENV)]


def _agent_dir_readable(root: Path) -> Callable[[str], bool]:
    """Which paths below ``root``, one of :func:`agent_cli_dirs`, stay readable (:data:`AGENT_DIRS_READABLE`)."""
    names = {n.casefold() for n in AGENT_DIRS_READABLE.get(root.name.casefold(), ())}
    return lambda rest: rest.split("/", 1)[0] in names


def _read_roots(env: Mapping[str, str]) -> list[tuple[str, str, Callable[[str], bool]]]:
    """Every root a run doesn't read, with its label and which name directly below it stays readable."""
    readable = () if env.get(BROKER_ENV) else TELEGRAM_SECRETS
    out: list[tuple[str, str, Callable[[str], bool]]] = [
        (root, SECRETS, lambda name: name in readable) for root in sorted(_secret_roots(env))
    ]
    out += [
        (root, CREDENTIALS, (lambda name: SSH_READABLE.fullmatch(name) is not None) if ssh else (lambda _name: False))
        for root, ssh in sorted(_credential_roots(env).items())
    ]
    agent_dirs = {key: _agent_dir_readable(d) for d in agent_cli_dirs(env) for key in (canon(d, env), spelled(d, env))}
    out += [(root, AGENT_CLI_DATA, readable_below) for root, readable_below in sorted(agent_dirs.items())]
    keychains = {key for d in keychain_dirs(env) for key in (canon(d, env), spelled(d, env))}
    out += [(root, KEYCHAINS, _no_keychain_named) for root in sorted(keychains)]
    return out


def secret_read(target: str | Path, env: Mapping[str, str] | None = None) -> str | None:
    """:data:`SECRETS` when reading ``target`` reads one of Scout's secrets, :data:`CREDENTIALS` when it reads one of
    the owner's credential files (:func:`credential_paths`; :data:`SSH_READABLE` excepted), :data:`AGENT_CLI_DATA`
    when it reads in another agent CLI's folder (:func:`agent_cli_dirs`), :data:`KEYCHAINS` for a keychain, else None.

    The Telegram token and chat id are a run's to read, unless the run's send-only broker runs (``SCOUT_RUN_BROKER``
    in the environment Claude Code hands its hooks, which a run can't change). Both spellings are judged, so a link
    named like one of them that points at another secret is still a secret.
    """
    env = os.environ if env is None else env
    roots = _read_roots(env)
    for key in (canon(target, env), spelled(target, env)):
        for root, label, readable in roots:
            if _under(key, root) and not readable(key[len(root) :].lstrip("/")):
                return label
    return None


# A run's glob, one component at a time, as the gate reads it. `*`, `?` and `[…]` are wildcards. A `(`, `|` or `)`
# that reaches here was quoted or escaped: live_run writes each bare zsh group as a brace list (`_zsh_groups`), which
# the secret check expands first, so here each is the character itself. extendedglob's `^`, `~`, `#` and `<…>` are
# syntax only when the command may change the shell's glob options (:func:`glob_options`); the gate doesn't model
# them, so a component with one may be any name.
_MAYBE_GLOB = re.compile(r"[*?\[^~#<{]")
_EXTENDED = "^~#<{"  # `{` too: a brace list the gate couldn't expand (BRACE_CCL's `{a-z}`)
# POSIX classes in a bracket. Any other class matches any one character (a superset of it).
_CLASSES = {
    "upper": "A-Z", "lower": "a-z", "alpha": "A-Za-z", "digit": "0-9", "alnum": "A-Za-z0-9", "word": "A-Za-z0-9_",
    "xdigit": "0-9A-Fa-f", "space": " \t\n\r\f\v", "blank": " \t",
}  # fmt: skip
# The longest a pattern match may take before the check stops and counts it a secret read: the hook itself times out
# at 15 s, and a hook that times out allows the call (review of #861, B1). Counted in the hook thread's CPU time
# (time.thread_time), not the wall clock: the match does no I/O, so only its own work can run long, and a busy machine
# that pauses the hook for a second mustn't turn a search of ~/repo into a secret read (#830's macOS CI).
SECRET_GLOB_BUDGET_S = 1.0

_Token = tuple[str, "str | re.Pattern[str] | None"]


def _bracket(part: str, at: int) -> tuple[re.Pattern[str] | None, int] | None:
    """The one-character class zsh reads in ``part`` from the ``[`` at ``at`` and the index after it, or None when
    it never closes (the ``[`` is itself). Its pattern is None when it may be any one character."""
    j = at + 1
    negate = j < len(part) and part[j] in "^!"
    j += negate
    body: list[str] = []
    if j < len(part) and part[j] == "]":
        body.append("\\]")
        j += 1
    unknown = False
    while j < len(part) and part[j] != "]":
        if part.startswith("[:", j):
            k = part.find(":]", j + 2)
            if k < 0:
                return None
            name = part[j + 2 : k]
            unknown = unknown or name not in _CLASSES
            body.append(re.escape(_CLASSES.get(name, "")).replace("\\-", "-"))
            j = k + 2
            continue
        if part[j] == "\\" and j + 1 < len(part):
            j += 1
        body.append("-" if part[j] == "-" and part[j - 1] != "\\" else re.escape(part[j]))
        j += 1
    if j >= len(part):
        # `[!]` or `[^]` that never closes: bash reads it as itself, zsh as any one character, so it is the second
        # (review of #861, round 2).
        return (None, at + 3) if negate and part[at + 2 : at + 3] == "]" else None
    if unknown and not negate:
        return None, j + 1
    try:
        return re.compile("[" + ("^" if negate else "") + "".join(body) + "]", re.IGNORECASE), j + 1
    except re.error:
        return None, j + 1


def _glob_tokens(part: str, extended: bool) -> list[_Token] | None:
    """``part`` as tokens: ``("lit", c)``, ``("star", None)``, ``("one", None)`` or ``("set", class)``; None for
    syntax the gate doesn't model (``extended``: extendedglob's), which may be any name."""
    out: list[_Token] = []
    i, n = 0, len(part)
    while i < n:
        c = part[i]
        if c == "\\" and i + 1 < n:
            out.append(("lit", part[i + 1]))
            i += 2
            continue
        if c == "[":
            found = _bracket(part, i)
            if found is not None:
                out.append(("set", found[0]))
                i = found[1]
                continue
            out.append(("lit", c))
        elif c == "*":
            if not out or out[-1][0] != "star":
                out.append(("star", None))
        elif c == "?":
            out.append(("one", None))
        elif extended and c in _EXTENDED:
            return None
        else:
            out.append(("lit", c))
        i += 1
    return out


def _fits(tokens: list[_Token], name: str) -> bool:
    """Whether ``tokens`` match all of ``name``: one pass per token over the name, so no pattern backtracks."""
    reach = [True] + [False] * len(name)  # reach[j]: the tokens so far can match name[:j]
    for kind, value in tokens:
        if kind == "star":
            reach = list(itertools.accumulate(reach, operator.or_))
        else:
            nxt = [False]
            for j, ch in enumerate(name):
                if not reach[j]:
                    nxt.append(False)
                elif kind == "lit":
                    nxt.append(ch == value)
                elif kind == "one" or value is None:
                    nxt.append(True)
                else:
                    assert isinstance(value, re.Pattern)
                    nxt.append(value.fullmatch(ch) is not None)
            reach = nxt
        if not any(reach):
            return False
    return reach[-1]


def _literal(tokens: list[_Token] | None) -> str | None:
    """The one name ``tokens`` match, when they are all literal characters."""
    if tokens is None or any(kind != "lit" for kind, _v in tokens):
        return None
    return "".join(str(value) for _k, value in tokens)


class _OverBudget(Exception):
    pass


def secret_glob(
    pattern: str, env: Mapping[str, str] | None = None, *, options: bool = False, covers: bool = False
) -> str | None:
    """:data:`SECRETS` (:data:`CREDENTIALS`) when the shell glob ``pattern`` (absolute, ``~`` expanded; a backslash
    keeps the next character literal) could name one of Scout's secrets (the owner's credential files), matched as a
    pattern against every secrets path rather than against the disk, else None. The disk misses a secret that isn't
    there yet (``~/.scout-secr*/new-key``), and Python's glob reads ``[^x]`` as ``^`` or ``x`` where the shell reads
    "not x" (security re-check of #831).

    Each component is matched as zsh would: ``*``, ``?``, brackets with ``^``/``!`` and POSIX classes, case ignored
    (as the disk does), with no backtracking; ``**`` is any run of folders. A wildcard doesn't match a name's leading
    ``.`` (the shell's default) unless ``options``: the command may change the shell's glob options
    (:func:`glob_options`), and then extendedglob's ``^``, ``~``, ``#`` and ``<…>`` may be any name too. The pattern
    is matched as spelled and with the folders before its first wildcard resolved, so a link on the way counts. A
    pattern that names a secrets folder, or anything below it, is a secret read, as its literal spelling is
    (:func:`secret_read`); only the Telegram two, spelled whole below the folder, are a run's to read. A match that
    takes longer than :data:`SECRET_GLOB_BUDGET_S` counts as a secret read. With ``covers`` (the read takes in every
    file below what the pattern names: ``grep -r``, the Grep tool), a pattern that names a folder above one counts too
    (:func:`held_secrets`)."""
    env = os.environ if env is None else env
    if not _MAYBE_GLOB.search(pattern):
        return None
    spelled_ = os.path.normpath(_expand(pattern, env))
    parts = spelled_.split("/")

    def tokens(part: str) -> list[_Token] | None:
        return _glob_tokens(part, options)

    def wild(part: str) -> bool:
        return _literal(tokens(part)) is None

    first = next((i for i, p in enumerate(parts) if wild(p)), None)
    if first is None:  # no wildcard left (`x*/..` is gone): the literal spelling is what's left to judge
        return held_secrets(spelled_, env) if covers else None
    resolved = "/".join([os.path.realpath("/".join(parts[:first]) or "/").rstrip("/"), *parts[first:]])
    roots = [(r.split("/"), label, ok) for r, label, ok in _read_roots(env)]
    deadline = time.thread_time() + SECRET_GLOB_BUDGET_S

    def matches(toks: list[_Token] | None, name: str) -> bool:
        if time.thread_time() > deadline:
            raise _OverBudget
        if toks is None:
            return True  # syntax the gate doesn't model: any name, a leading `.` too
        if name.startswith(".") and not options and toks[:1] != [("lit", ".")]:
            return False
        return _fits(toks, name)

    def reaches(p: list[str], r: list[str], readable: Callable[[str], bool]) -> bool:
        toks = [tokens(part) for part in p]
        memo: dict[tuple[int, int], bool] = {}

        def walk(i: int, j: int) -> bool:
            """Whether ``p[i:]`` could name ``r[j:]``'s last entry or something below it."""
            if (i, j) in memo:
                return memo[i, j]
            if j == len(r):  # the secrets path itself, or below it
                name = _literal(toks[i]) if i == len(p) - 1 else None
                found = not (name is not None and readable(name))
            elif i == len(p):
                found = covers  # stops above it: names a folder holding the secrets, which only a recursive read reads
            elif p[i] in ("**", "***"):  # any run of folders, dot folders only with the options
                found, k = False, j
                while not found:
                    found = walk(i + 1, k)
                    if found or k == len(r) or (r[k].startswith(".") and not options):
                        break
                    k += 1
            else:
                found = matches(toks[i], r[j]) and walk(i + 1, j + 1)
            memo[i, j] = found
            return found

        return walk(0, 0)

    try:
        for form in dict.fromkeys([spelled_, resolved]):
            p = _norm(form).split("/")
            for r, label, ok in roots:
                if reaches(p, r, ok):
                    return label
    except _OverBudget:
        return SECRETS  # fail closed: a hook that times out allows the call
    return None


def secret_pattern(
    pattern: str, env: Mapping[str, str] | None = None, *, options: bool = False, covers: bool = False
) -> str | None:
    """:data:`SECRETS` when ``pattern`` (absolute, ``~`` expanded or not; a glob or a plain path, a backslash keeping
    the next character literal) can name one of Scout's secrets: :func:`secret_read` for a plain path, and with
    ``covers`` :func:`held_secrets` too; :func:`secret_glob` for a glob."""
    env = os.environ if env is None else env
    if pattern.startswith("~"):
        pattern = _expand(pattern, env)  # a leading `~` is no wildcard
    if _literal(_glob_tokens(pattern, options)) is None:
        return secret_glob(pattern, env, options=options, covers=covers)
    path = re.sub(r"\\(.)", r"\1", pattern)
    return secret_read(path, env) or (held_secrets(path, env) if covers else None)


_GLOB_SPECIAL = re.compile(r"([*?\[\]()|^#~<>{}\\])")


def glob_escape(path: str) -> str:
    """``path`` with each character :func:`secret_glob` reads as pattern syntax backslash-escaped: a folder
    named ``a[1]`` names itself."""
    return _GLOB_SPECIAL.sub(r"\\\1", path)


# A command that may change the shell's glob options, read fail-closed (review of #861, B2 and round 2). It counts
# when, in any of its simple commands:
# - the command word isn't a literal name (`$c -4`, `${c}t`, `"${a[@]}"`): it may be any builtin;
# - it is `emulate`, `eval`, `source`, `.`, `alias` or `autoload`, whose effect the gate can't read;
# - `setopt`, `unsetopt`, `shopt` or `set` names any option but those that leave dot matching and pattern syntax
#   alone (:data:`_SAFE_OPTIONS`), or an argument that isn't a literal flag or name (`set $x`, `setopt $o`);
# - it starts a shell that reads its commands from stdin or a script (`… | zsh`, `zsh <<< …`, `zsh file`), a shell
#   with any flag but `-c` and the usual ones, or any ksh, which has extended patterns on;
# - it sets a variable that changes options or what a starting shell reads (`options`, `GLOBIGNORE`, `BASHOPTS`,
#   `SHELLOPTS`, `BASH_ENV`, `ENV`, `ZDOTDIR`, `fpath`), or the command names `.zshenv`;
# - it is a program the gate doesn't know and a word of it names a glob option, however it is quoted or spelled
#   (`glob''dots`, `GLOBIGN\ORE`, `glob_dots`), or its quoted text, read as shell text, counts.
# A parameter expansion that assigns (`${options[globdots]::=on}`, `${(P)n::=on}`) runs in the outer shell whatever
# the program, so it counts anywhere outside single quotes. A known plain program's arguments (git, grep, echo…)
# are text, but a command substitution in them is still read.
_OPTION_COMMANDS = {"emulate", "eval", "source", ".", "alias", "autoload"}
_OPTION_BUILTINS = {"setopt", "unsetopt", "shopt", "set"}
_OPTION_TEXT = re.compile(
    r"(?<![\w.-])(?:setopt|unsetopt|emulate|shopt)(?![\w.-])|globdots|dotglob|globignore|bashopts|shellopts|kshglob|extglob|extendedglob|bareglobqual|globstar|nocaseglob"
    r"|caseglob|braceccl|options\s*(?:\[|\+?=)"
)
# A variable that changes the options or what a starting shell reads, or that defines a function or an alias
# (`functions[f]='set -4'` makes `f` run it), by its name with `_` taken out and case ignored.
_OPTION_NAMES = (
    r"(?:options|globignore|bashopts|shellopts|bashenv|env|zdotdir|fpath|modulepath"
    r"|functions|disfunctions|aliases|disaliases|galiases|saliases)(?:\[[^\]]*\])?"
)
# A word assigning one (`fpath+=`, `options[x]=`, `functions[f]=`).
_OPTION_VARIABLE = re.compile(_OPTION_NAMES + r"\+?=")
# A word naming one, for a builtin that assigns the variable it names (`read BASH_ENV`, `printf -v ENV …`).
_OPTION_NAME = re.compile(_OPTION_NAMES)
_ASSIGNERS = {"read", "vared", "getopts", "mapfile", "readarray", "print", "printf", "for", "select"}
_ASSIGNERS |= {"typeset", "declare", "local", "export", "integer", "float", "readonly"}
# Options that change neither which names a wildcard matches nor the pattern syntax, by their names with `_` taken
# out and case ignored; each may also be spelt with `no` before it. Any other name counts, known or not.
_SAFE_OPTIONS = {
    "nullglob", "nomatch", "cshnullglob", "failglob", "glob", "markdirs", "numericglobsort", "errexit", "errreturn",
    "unset", "xtrace", "verbose", "pipefail", "clobber", "interactivecomments", "localoptions", "localtraps",
    "printexitvalue", "checkwinsize", "histappend",
}  # fmt: skip
_SHELLS = {"zsh", "bash", "sh", "dash", "ash", "yash", "busybox"}
_KSH = re.compile(r"(?:[mo]?|pd|lo)ksh\d*")
_SET_FLAGS = set("euxvk")  # errexit, nounset, xtrace, verbose, and keyword (bash) or interactive comments (zsh)
_SHELL_FLAGS = set("ceuxv")
# Programs that never run their arguments as shell text in this shell, so an option's name in them is text.
_PLAIN_PROGRAMS = {
    "echo", "print", "printf", "git", "gh", "grep", "egrep", "fgrep", "rg", "ag", "curl", "wget", "cat", "head",
    "tail", "wc", "sort", "uniq", "cut", "tr", "ls", "jq", "diff", "touch", "mkdir", "cp", "mv", "rm", "ln", "test",
    "[", "[[", "true", "false", ":",
}  # fmt: skip
_NOT_LITERAL = re.compile(r"[$`*?\[\]{}()<>\0]")
# A glob qualifier with `D` (GLOB_DOTS for that glob: `*(D)`, `*(#qND)`) glued to a word, outside quotes. The run's
# shell has BARE_GLOB_QUAL off, but a command may turn it on.
_QUALIFIER = re.compile(r"(?<=[^\s\0;&|(])\([^()\s\0]*D[^()\s\0]*\)")
# Words before a command's own: precommand modifiers and reserved words (`if setopt x; then …`, `! setopt x`).
_PREFIXES = {"builtin", "command", "noglob", "exec", "nocorrect", "-", "if", "then", "else", "elif", "do", "while"}
_PREFIXES |= {"until", "!", "time", "coproc", "nohup", "sudo", "env"}
# A backtick substitution in the command word, after any assignments and precommand modifiers.
_BACKTICK_COMMAND = re.compile(
    r"(?:^|[;&|\n(){}])\s*(?:(?:[A-Za-z_]\w*=\S*|-\S*|" + "|".join(map(re.escape, sorted(_PREFIXES))) + r")\s+)*`"
)


def _plain(text: str) -> str:
    return re.sub(r"[\\'\"_]", "", text).casefold()


def _safe_option(name: str) -> bool:
    return name in _SAFE_OPTIONS or (name[:2] == "no" and name[2:] in _SAFE_OPTIONS)


def _closing(text: str, at: int, opening: str, closing: str) -> int:
    """The index after the bracket that closes the one at ``at``, or the end of ``text`` when none does."""
    depth = 0
    for i in range(at, len(text)):
        depth += (text[i] == opening) - (text[i] == closing)
        if depth == 0:
            return i + 1
    return len(text)


def _assigning_expansion(command: str, quoted: list[tuple[int, int]]) -> bool:
    """Whether a parameter expansion outside single quotes assigns or names an option (``${options[x]::=on}``)."""
    text = list(command)
    for a, b in quoted:
        if command[a] == "'":
            text[a:b] = " " * (b - a)
    flat = "".join(text)
    for m in re.finditer(r"\$\{", flat):
        body = flat[m.end() : _closing(flat, m.start() + 1, "{", "}") - 1]
        if "=" in body or _OPTION_TEXT.search(_plain(body)):
            return True
    return False


def _substitutions(command: str, quoted: list[tuple[int, int]]) -> list[str]:
    """The command substitutions (``$(…)`` and backquotes) inside the double-quoted strings among ``quoted``."""
    out: list[str] = []
    for a, b in quoted:
        if command[a] != '"':
            continue
        text = command[a + 1 : b - 1]
        for m in re.finditer(r"\$\(", text):
            out.append(text[m.end() : _closing(text, m.start() + 1, "(", ")") - 1])
        out += re.findall(r"`([^`]*)`", text)
    return out


def glob_options(command: str) -> bool:
    """Whether ``command`` may change the shell's glob options (see :func:`secret_glob`). The run's shell has none
    of them on: no GLOB_DOTS, EXTENDED_GLOB, KSH_GLOB or BARE_GLOB_QUAL."""
    from scout.kb.live_run import _mask_quoted, _quoted_spans, zsh_ended_tests

    command = zsh_ended_tests(command)[0]  # `if [[ -n x ]] setopt globdots`
    masked = _mask_quoted(command)
    quoted = _quoted_spans(command)
    if _QUALIFIER.search(masked) or "zshenv" in _plain(command) or _assigning_expansion(command, quoted):
        return True
    if _BACKTICK_COMMAND.search(masked):
        return True  # `` `echo set` -4 ``: the segments below split at the backtick, so its output is the command word
    for seg in re.finditer(r"[^;&|\n(){}`]+", masked):
        spans = [(seg.start() + m.start(), seg.start() + m.end()) for m in re.finditer(r"\S+", seg[0])]
        words = [_plain(command[a:b]) for a, b in spans]
        inside = [(a, b) for a, b in quoted if seg.start() <= a < seg.end()]
        while words and (words[0] in _PREFIXES or "=" in words[0]):
            if _OPTION_VARIABLE.match(words[0]) or _OPTION_TEXT.search(words[0]):
                return True  # `GLOBIGNORE=… cmd`, `BASH_ENV=~/e bash -c …`, `options[globdots]=on`
            words, spans = words[1:], spans[1:]  # a precommand modifier or an assignment before the command
        if words and words[0] not in ("[", "[[") and _expands(command, *spans[0], inside):
            return True  # the command word is an expansion: it may be `set` or `setopt`
        if not words or (words[0] in _PLAIN_PROGRAMS and not _assigns_text(words)):
            if any(glob_options(part) for part in _substitutions(command, inside)):
                return True
            continue
        if words[0] in _OPTION_COMMANDS:
            return True
        if words[0] in _OPTION_BUILTINS:
            if _option_builtin(words):
                return True
            continue
        if any(_OPTION_VARIABLE.match(w) for w in words) or _shell_flags(words):
            return True
        if words[0] in _ASSIGNERS and any(_OPTION_NAME.fullmatch(w) for w in _assigned(words)):
            return True
        # A word that is one quoted string is read below as shell text of its own (`bash -c '…'`, `trap '…' x`).
        text = " ".join(w for w, span in zip(words, spans, strict=True) if span not in inside)
        if _OPTION_TEXT.search(text):
            return True
        if any(glob_options(command[a : b - 1].lstrip("$")[1:]) for a, b in inside):
            return True
    return False


def _expands(command: str, start: int, end: int, quoted: list[tuple[int, int]]) -> bool:
    """Whether the word ``command[start:end]`` holds an expansion or a pattern. Quoted text is literal
    (``print('(Done)')`` read as shell text names a program), but ``$`` and a backtick inside double quotes still
    expand (``"${a[@]}"``)."""
    parts, at = [], start
    for a, b in sorted(span for span in quoted if start <= span[0] < end):
        parts.append(command[at:a])  # a `$'…'` keeps its `$`: it is literal, but rare enough to read fail-closed
        if command[a] == '"':
            parts.append("".join(ch for ch in command[a:b] if ch in "$`"))
        at = max(at, b)
    parts.append(command[at:end])
    return bool(_NOT_LITERAL.search("".join(parts)))


def _assigned(words: list[str]) -> list[str]:
    """The words an assigning builtin may name a variable with: for ``print`` and ``printf``, the one after ``-v``."""
    if words[0] not in ("print", "printf"):
        return words[1:]
    return [b for a, b in zip(words[1:], words[2:], strict=False) if re.fullmatch(r"-\w*v", a)]


def _assigns_text(words: list[str]) -> bool:
    """``print -v name`` and ``printf -v name`` assign their text to a parameter."""
    return words[0] in ("print", "printf") and any(re.fullmatch(r"-\w*v\w*", w) for w in words[1:])


def _option_builtin(words: list[str]) -> bool:
    """Whether an option builtin's arguments may turn on an option that changes dot matching or the pattern syntax.
    A bare ``setopt``, ``shopt`` or ``set -o`` only lists them."""
    command, args = words[0], words[1:]
    if command == "set":
        return _set_options(args)
    if command == "shopt":
        return any(not _safe_option(a) for a in args if not re.fullmatch(r"-[supqo]+", a))
    return any(not _safe_option(a) for a in args)  # setopt, unsetopt: a flag (`-m`) or an expansion is no name


def _set_options(args: list[str]) -> bool:
    rest = iter(args)
    for arg in rest:
        if _NOT_LITERAL.search(arg):
            return True  # `set $x`, `set -$o`, `set "$@"`: may be any flag
        if arg in ("--", "-") or arg[:1] not in "-+":
            return False  # the rest are positional parameters
        letters = set(arg[1:])
        if "o" in letters:
            name = next(rest, None)
            if name is not None and not _safe_option(name):
                return True
            letters.discard("o")
        if not letters <= _SET_FLAGS:
            return True
    return False


def _shell_flags(words: list[str]) -> bool:
    """Another shell started with any flag but ``-c`` (which takes the command) and the usual ones, or any ksh, or,
    as the command itself, one that reads its commands from stdin or a script file."""
    for i, word in enumerate(words):
        name = word.rsplit("/", 1)[-1]
        if _KSH.fullmatch(name):
            return True
        if name not in _SHELLS:
            continue
        rest = iter(words[i + 1 :])
        command = False
        for arg in rest:
            if arg[:1] not in "-+" or arg in ("-", "--"):
                break
            if arg[:2] == "--" or arg[0] == "+":
                return True  # a long option (`--rcfile`, `--globdots`) or an option turned off
            letters = set(arg[1:])
            if "o" in letters:
                if not _safe_option(next(rest, "")):
                    return True
                letters.discard("o")
            if letters - _SHELL_FLAGS:
                return True
            command = command or "c" in letters
        if i == 0 and not command:
            return True  # `… | zsh`, `zsh <<< …`, `bash script`: commands the gate doesn't see
    return False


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


def owner_snapshot_read(
    target: str | Path, vault: Path, env: Mapping[str, str] | None = None, *, covers: bool = False
) -> str | None:
    """:data:`OWNER_SNAPSHOT` when reading ``target`` reads one: the file, or the folder while it holds one; with
    ``covers`` (every file below ``target`` is read) a folder above that one too. Else None."""
    env = os.environ if env is None else env
    folder = vault.joinpath(*RELATE_DIR)
    roots = {canon(folder, env), spelled(folder, env)}
    for key in (canon(target, env), spelled(target, env)):
        for root in roots:
            if _under(key, root) and key != root:
                if _OWNER_SNAPSHOT_FILE.fullmatch(key[len(root) + 1 :].split("/")[0]):
                    return OWNER_SNAPSHOT
            elif key == root or (covers and _under(root, key)):
                try:
                    if any(_OWNER_SNAPSHOT_FILE.fullmatch(name) for name in os.listdir(folder)):
                        return OWNER_SNAPSHOT
                except OSError:
                    continue
    return None


def held_secrets(target: str | Path, env: Mapping[str, str] | None = None) -> str | None:
    """:data:`SECRETS`, :data:`CREDENTIALS` or another read root's label (:func:`_read_roots`) when a folder searched
    from ``target`` takes in one of them (Scout's secrets first: ``~`` holds them all), else None."""
    env = os.environ if env is None else env
    keys = {canon(target, env), spelled(target, env)}
    for root, label, _readable in _read_roots(env):
        if any(_under(root, key) for key in keys):
            return label
    return None


# Names only the protected files carry (no generic word like ``config`` or ``hooks``). A program that writes files
# and names one of these is denied even when the gate can't follow how it builds the path (os.path.join,
# Path / "…", string concatenation). scoutctl and git-safe-commit.sh are left out: runs call them all the time.
PROTECTED_TOKENS: tuple[str, ...] = (
    ".claude",
    "settings.local.json",
    CLAUDE_JOBS_FILE,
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
    KB_GATE_SCRIPTS_NAME,
    AGENT_AUTH_NAME,
    CLAUDE_LOGIN_NAME,
    NOTE_INDEX_NAME,
    GATE_PROBE_NAME,
    PLUGIN_FOLDERS_NAME,
    RUN_FAILURE_NAME,
    LOGIN_REFRESH_LOCK_NAME,
    "last-rendered",
    LAB_WEIGHTS_NAME,
    "hooks.json",
    "pyvenv.cfg",
    ".scout-secrets",
    "delegate-mirrors.json",
    "delegate-scan",
    "delegate-inbox",
    "research-pull.json",
    "LaunchAgents",
    *AGENT_DIRS,
    *SHELL_STARTUP,
    *TOOL_STARTUP,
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
