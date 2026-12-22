"""The scheduled runs' OS write sandbox: a macOS sandbox-exec profile built from hook_paths (Phase 1c).

Spec ``docs/superpowers/specs/2026-11-15-run-write-sandbox-design.md``. Scout's gates are
hooks (Claude Code's and git's) and the engine they run; #637's hook layer keeps a run's
tools from writing what decides whether they run, but a hook can't parse every shell or
inline program and a timed-out hook allows. Here the kernel refuses the write instead,
for ``claude`` and every process under it, whatever program makes it.

The profile is generated at each launch, outside the sandbox, from
:func:`scout.kb.hook_paths.protected_specs` (the one protected-path list both layers use),
plus the few kernel-only carve-outs trusted programs need (:data:`GIT_CARVE_DIRS`,
:data:`GIT_CARVE_FILES`, ``plugins/data``) and the ways around a sandbox (§3). SBPL is
last-match-wins, so the order of :func:`build_rules` is the design: deny the protected
roots, allow the carve-outs, deny again whatever protected root lies under a carve-out.

:func:`decide` is a Python model of the same rules; the replay
(:mod:`scout.sandbox.replay`) uses it, and a macOS test checks it against the kernel.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from scout.agent_runtimes.base import SandboxPaths
from scout.kb import hook_paths
from scout.sandbox import backend

# What git writes under the git dir for commit, checkout, switch, restore, stash, reset, fetch, push, tag, rm,
# mv, merge and gc (spec §6), plus git-lfs's object store. An allowlist: any other file git adds later stays
# denied. No rebase-merge/, rebase-apply/ or sequencer/: none of the last 50 scheduled runs used them (review of
# #642), so a rebase or a multi-commit cherry-pick inside a run fails and leaves the repo as it was.
GIT_CARVE_DIRS: tuple[str, ...] = ("objects", "refs", "logs", "rr-cache", "lfs")
GIT_CARVE_FILES: tuple[str, ...] = (
    "index",
    "HEAD",
    "ORIG_HEAD",
    "FETCH_HEAD",
    "MERGE_HEAD",
    "MERGE_MSG",
    "MERGE_MODE",
    "MERGE_RR",
    "AUTO_MERGE",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "REBASE_HEAD",
    "COMMIT_EDITMSG",
    "SQUASH_MSG",
    "TAG_EDITMSG",
    "packed-refs",
    "gc.pid",
    "gc.log",
    "shallow",
)
# Git's per-process temp files in the git dir: a partial commit's next index (`git commit <paths>`, what
# git-safe-commit.sh does) and stash's scratch index. Regexes, digits only: SBPL matches regexes
# case-insensitively here too (spec §5.4), which a digit can't exploit.
GIT_CARVE_REGEXES: tuple[str, ...] = (r"next-index-[0-9]+\.lock", r"index\.stash\.[0-9]+(\.lock)?")
# Under a carve-out but still denied: another object store git would read, and git's own pointers and config
# (belt: they're not in the carve-outs, but matching here is case-insensitive, spec §5.4).
GIT_REDENY: tuple[str, ...] = (
    "objects/info/alternates",
    "objects/info/http-alternates",
    "config",
    "config.lock",
    "config.worktree",
    "commondir",
    "gitdir",
)
# The engine-change flow's clones (phases/core/git-setup.md): the run broker makes ~/.scout-worktrees/<name>
# (scout.sandbox.engine_clone), and the run edits its work tree, runs `git switch -c scout/<name>` and `git commit`.
# In the clone's .git a run writes only what those two write (measured with git 2.52 under sandbox-exec: loose
# objects, the new ref and its reflog, HEAD, the index, the commit message, and the AUTO_MERGE and packed-refs locks
# `switch` takes to delete AUTO_MERGE) and `git commit <paths>`'s next index. Never the config, hooks, info/,
# objects/info/ (alternates), packed-refs itself, a linked worktree's pointers or a shallow file: the base deny
# keeps every other name. The folder of clones, a whole clone and any .git in one can't be made, moved or removed,
# so no prepared git dir is moved in. #817's write gate refuses a run's shell writes in the same places.
WORKTREES_DIR = ".scout-worktrees"
ENGINE_GIT_CARVE_DIRS: tuple[str, ...] = ("objects", "refs", "logs")
ENGINE_GIT_CARVE_FILES: tuple[str, ...] = (
    "HEAD",
    "HEAD.lock",
    "index",
    "index.lock",
    "COMMIT_EDITMSG",
    "AUTO_MERGE.lock",
    "packed-refs.lock",
)
ENGINE_GIT_CARVE_REGEXES: tuple[str, ...] = (r"next-index-[0-9]+\.lock",)
ENGINE_GIT_REDENY_DIRS: tuple[str, ...] = ("objects/info",)
# Claude Code's CLAUDE_PLUGIN_DATA: plugins and their MCP servers keep their state here (Q4, Jordan 2026-11-15).
PLUGIN_DATA = "data"
# ~/.claude (and $CLAUDE_CONFIG_DIR) is denied as a whole, like the git dir, and only what Claude Code writes for a
# session is allowed back (spec §5.2): its transcripts and per-session state, and the plugins' data dir (Q4). A
# file or folder Claude Code adds later stays denied until it is listed here.
CLAUDE_HOME_CARVE_DIRS: tuple[str, ...] = (
    "projects",
    "session-env",
    "sessions",
    "shell-snapshots",
    "backups",
    "todos",
    "file-history",
    "statsig",
    "debug",
    f"plugins/{PLUGIN_DATA}",
)
# The vault's own .claude/ is denied as a whole too (skills, commands, agents, hooks and settings alike), and so is one
# in any folder below it, where Claude Code reads that folder's own; a session writes nothing there.
VAULT_CLAUDE_DIR = ".claude"
# Any git repo's hooks and config and any project's agent settings, wherever they are (another repo, the dev
# checkout, a clone in a temp dir): literal suffixes, no character classes, so case-insensitive matching (§5.4)
# only ever widens them. Review of #642.
ANYWHERE_SUFFIXES: tuple[str, ...] = (
    r"/\.git/hooks/",
    r"/\.git/config$",
    r"/\.claude/settings\.json$",
    r"/\.claude/settings\.local\.json$",
    r"/\.mcp\.json$",
)
# Another agent CLI's home folder (hook_paths.AGENT_DIRS) is protected whole and holds its hooks and config. A
# runtime may carve out only these exact data folders there, by its registered id, each relative to every home
# (review of #806): its adapter can't choose, or a carve-out could re-open ~/.codex/hooks or ~/.gemini/settings.json.
AGENT_DATA_DIRS: Mapping[str, tuple[str, ...]] = {"antigravity": (".gemini/antigravity-cli",)}
# What a per-run-home runtime's runs can't read under the account's own home: every agent CLI's folder
# (hook_paths.AGENT_DIRS), not only the runtime's own, and Claude Code's (~/.claude, ~/.claude.json; and
# $CLAUDE_CONFIG_DIR, from hook_paths.claude_dirs) (#900 review, N1; #889 review, S1). Each holds that CLI's sign-in,
# sessions and transcripts (the IDE keeps its conversations in ~/.gemini/antigravity), and a run's CLI reads only its
# run home's folder ($HOME), never the account's. The one read allowed back is the engine the hooks run, when it is
# installed under a Claude Code plugins folder: a run's hooks start it from there (_engine_read_backs).
ACCOUNT_READ_DENY: tuple[str, ...] = (*hook_paths.AGENT_DIRS, ".claude", ".claude.json")
# Files next to ~/.claude.json with its name as their start (Claude Code's .claude.json.backup.<n>, a lock): each is a
# copy of it, so they are denied by that prefix too (#889 re-review, N4).
ACCOUNT_READ_DENY_PREFIXES: tuple[str, ...] = (".claude.json",)
# A runtime that runs in a per-run HOME (scout.agent_runtimes.run_home) gets its data-folder carve-out under that
# home only, never under the account's: a profile built with HOME set to anything else carves out nothing, so the
# adapter's writable path is refused and the run is skipped (findings §7.4.5). Its runs also can't read the
# account's own data folder (the owner's conversations and transcripts) or any other run's home.
# No loopback TCP for the whole run, agy included (b2, findings §7.4.3): agy's local server, its `agentapi` client
# and a discovery-file token all go through a loopback port. `localhost` doesn't cover an IPv4-mapped IPv6 address
# (`::ffff:127.0.0.1`, `::ffff:7f00:1`), and no host filter in SBPL does, so outbound IPv6 TCP is denied whole: agy
# reaches its model over IPv4 (#900 review). The IPv4 half must say `tcp4`: beside a `tcp6` deny, `(remote tcp
# "localhost:*")` stopped matching 127.0.0.1 (macOS 26). test_agy_run_cant_reach_loopback holds every spelling.
# Unix sockets stay as the base profile has them: denying them cut agy off from mDNSResponder, so DNS failed. UDP to
# loopback stays open too: agy's local server, its client and the token exchange are TCP only. With IPv6 TCP denied
# whole, an IPv6-only network (NAT64 included) can't reach agy's model. Claude runs' profile is
# unchanged.
NO_LOOPBACK_RUNTIMES: frozenset[str] = frozenset({"antigravity"})
NO_LOOPBACK = '(deny network-outbound\n  (remote tcp4 "localhost:*"))\n(deny network-outbound\n  (remote tcp6 "*:*"))'
# Folders inside a runtime's data dir that a run still can't write, by registered id, each relative to every home.
# agy unpacks its built-in skills and plugins into builtin/ at first start and loads them into every later session's
# prompt (findings §7.1), so a run's edit there would reach the owner's own sessions. That is vendor content outside
# review: Scout's skills reach agy through the vault and the plugin's reviewed path, generated at install time
# outside any run (Jordan, 2026-11-25). A warm start writes nothing there.
AGENT_DATA_REDENY: Mapping[str, tuple[str, ...]] = {"antigravity": (".gemini/antigravity-cli/builtin",)}
# Under such a carve-out but still denied, at any depth below an agent CLI's home folder: its hook and config files.
# Only what a case-insensitive match widens (spec §5.4): `[^/]` stays `[^/]`.
AGENT_CONFIG_REDENY: tuple[str, ...] = (
    r"settings[^/]*\.json$",
    r"config\.toml$",
    r"hooks\.json$",
    r"mcp[^/]*\.json$",
    r"hooks/",
    r"hooks$",
)
# ~/.ssh is protected (hook_paths); ssh itself records a new host's key here.
SSH_WRITABLE: tuple[str, ...] = ("known_hosts", "known_hosts.old")

# ~/.scout-secrets: no reads of the contents, no writes (#636's review). Metadata (stat, `test -s`) stays allowed.
# The Telegram wrap is sent from inside the session (phases/connectors/telegram.md, 18 of the last 50 runs), so
# its two files stay readable in this base profile. While the run's brokers are up, :func:`broker_rules` denies
# them too (Phase 1d): the send-only broker sends the wrap.
SECRETS_READABLE: tuple[str, ...] = hook_paths.TELEGRAM_SECRETS

# The ways out of a sandbox (spec §3): a daemon or service that runs a command for its client, outside it.
SPAWN_EXECS: tuple[str, ...] = ("/bin/launchctl", "/usr/bin/open", "/usr/bin/osascript")
SPAWN_MACH: tuple[str, ...] = ("com.apple.coreservices.launchservicesd",)
SPAWN_SOCKETS: tuple[str, ...] = (r"docker\.sock$", r"^/private/tmp/tmux-[0-9]+/", r"/\.?screens?/")
SPAWN_WRITE_TREES: tuple[str, ...] = ("/private/var/at", "/usr/lib/cron")
LOOPBACK_SSH = "localhost:22"
# macOS's system log, which every program on the Mac writes to: its files, and the services that replay it, stream it
# and manage it. No scheduled run reads it. Writing to it is another service, com.apple.logd, which stays open. A
# program hands its lines to diagnosticd only for a live stream, so a run's own show in `log show`, not `log stream`.
SYSTEM_LOG_TREES: tuple[str, ...] = ("/private/var/db/diagnostics", "/private/var/db/uuidtext")
SYSTEM_LOG_MACH: tuple[str, ...] = ("com.apple.diagnosticd", "com.apple.logd.admin", "com.apple.logd.events")

# A run never clones a whole folder. cp, ditto, rsync and Python copy one file by file, and a single file may still be
# cloned.
NO_FOLDER_CLONES = "(deny file-clone (vnode-type DIRECTORY))"

SELF_TEST_TIMEOUT_S = 10.0
MAX_LOCAL_ONLY_RULES = 256


class ProfileError(Exception):
    """The profile can't be built safely (a path SBPL can't carry, an unreadable list)."""


@dataclass(frozen=True)
class Rule:
    action: str  # "allow" | "deny"
    op: str  # "file-write*" | "file-write-unlink" | "file-read-data" | "file-read*"
    kind: str  # "subpath" | "literal" | "regex" (path is then an anchored SBPL regex)
    path: str


def _forms(path: str, env: Mapping[str, str]) -> list[str]:
    """``path`` resolved (what the kernel matches) and as spelled (a protected symlink itself), absolute."""
    expanded = hook_paths._expand(path, env)
    out: list[str] = []
    for form in (os.path.realpath(expanded), os.path.normpath(os.path.abspath(expanded))):
        if form not in out:
            out.append(form)
    return out


def _git_dirs(vault: Path) -> list[Path]:
    return hook_paths.git_dirs(vault)


def _claude_dirs(env: Mapping[str, str]) -> list[Path]:
    """~/.claude under $HOME and the account's home (:func:`scout.kb.hook_paths.homes`), and ``$CLAUDE_CONFIG_DIR``."""
    return hook_paths.claude_dirs(env)


def secrets_dirs(env: Mapping[str, str]) -> list[Path]:
    """~/.scout-secrets and ``$SCOUT_SECRETS_DIR``: :func:`scout.kb.hook_paths.secrets_dirs`, the one definition both
    layers use (it reads the variable :func:`scout.linear_activity.secrets_dir` reads)."""
    return hook_paths.secrets_dirs(env)


def _under(path: str, root: str) -> bool:
    p, r = path.casefold(), root.casefold().rstrip("/")
    return p == r or p.startswith(r + "/")


def kernel_trees(vault: Path | None, env: Mapping[str, str]) -> list[Path]:
    """The kernel's own, wider protected trees (the hook layer lists their parts): all of ~/.claude (and
    ``$CLAUDE_CONFIG_DIR``) and the vault's .claude/. Their carve-outs are in :func:`carve_outs`."""
    return [*_claude_dirs(env), *([vault / VAULT_CLAUDE_DIR] if vault is not None else [])]


def carve_outs(vault: Path | None, env: Mapping[str, str]) -> list[tuple[str, str]]:
    """(kind, path) of each kernel-only allow under a protected root (spec §5.3)."""
    out: list[tuple[str, str]] = []
    if vault is not None:
        for gitdir in _git_dirs(vault):
            for name in GIT_CARVE_DIRS:
                out.append(("subpath", str(gitdir / name)))
            for name in GIT_CARVE_FILES:
                out.append(("literal", str(gitdir / name)))
                out.append(("literal", str(gitdir / f"{name}.lock")))
            for rx in GIT_CARVE_REGEXES:
                for form in _forms(str(gitdir), env):
                    out.append(("regex", f"^{_rx_escape(form)}/{rx}$"))
    for base in _claude_dirs(env):
        for name in CLAUDE_HOME_CARVE_DIRS:
            out.append(("subpath", str(base / name)))
    for ssh in hook_paths.ssh_dirs(env):
        for name in SSH_WRITABLE:
            out.append(("literal", str(ssh / name)))
    return out


def _agent_homes(env: Mapping[str, str]) -> list[str]:
    """Every form of each other agent CLI's home folder (``hook_paths.AGENT_DIRS`` under each of ``homes``)."""
    return [
        form
        for home in hook_paths.homes(env)
        for name in hook_paths.AGENT_DIRS
        for form in _forms(str(home / name), env)
    ]


def _run_home(runtime_id: str, env: Mapping[str, str]) -> Path | None:
    """``$HOME`` when it is one of ``runtime_id``'s run homes (callers check the runtime uses one), else None."""
    from scout.agent_runtimes import run_home

    try:
        return run_home.check(env.get("HOME", ""), runtime_id)
    except run_home.RunHomeError:
        return None


def _data_dir_homes(runtime_id: str | None, env: Mapping[str, str]) -> list[Path]:
    """Where the runtime's :data:`AGENT_DATA_DIRS` apply: under its run home alone for a per-run-home runtime (none
    when ``$HOME`` isn't one), else under each of ``homes``."""
    from scout.agent_runtimes import run_home

    if runtime_id and run_home.uses_run_home(runtime_id):
        home = _run_home(runtime_id, env)
        return [home] if home is not None else []
    return hook_paths.homes(env)


def _agent_data_dirs(runtime_id: str | None, env: Mapping[str, str]) -> set[str]:
    """The runtime's :data:`AGENT_DATA_DIRS`, under each form of each home it applies under (:func:`_data_dir_homes`).
    Only the home is resolved: a data dir that is itself a symlink resolves elsewhere, so it matches none of these
    and is refused."""
    rels = AGENT_DATA_DIRS.get(runtime_id or "", ())
    return {
        os.path.join(home, rel).casefold()
        for h in _data_dir_homes(runtime_id, env)
        for home in _forms(str(h), env)
        for rel in rels
    }


def _engine_plugin_root(start: Path | None = None) -> Path | None:
    """The plugin folder this engine ships in: the nearest folder above this file (or ``start``) that holds the
    plugin manifest (``.claude-plugin/plugin.json``), whether the package runs from the checkout
    (``<plugin>/engine/scout``) or is installed into the plugin's venv (``<plugin>/.venv/lib/…/site-packages/scout``);
    None when there is none."""
    for parent in (start or Path(__file__)).resolve().parents:
        if (parent / ".claude-plugin" / "plugin.json").is_file():
            return parent
    return None


def _claude_read_denies(env: Mapping[str, str], keep: Sequence[Path]) -> list[Path]:
    """Claude Code's folders a per-run-home run may not read: ``~/.claude`` under each of ``homes``, and
    ``$CLAUDE_CONFIG_DIR`` unless it is unset, relative, a home, ``/``, a temp folder or the vault (the floor a moved
    credential store has, ``hook_paths._store_floor``), or is or holds one of ``keep`` (the run home) or the vault
    (``SCOUT_DATA_DIR``): a deny that
    broad, placed after the run home's allow, would keep the run from its own files (#889 re-review, N3)."""
    dirs = [home / ".claude" for home in hook_paths.homes(env)]
    moved = env.get("CLAUDE_CONFIG_DIR") or ""
    if not moved or not os.path.isabs(moved):
        return dirs
    floor = hook_paths._store_floor(env)
    forms = {Path("/" + os.path.normpath(moved).lstrip("/")), Path(os.path.realpath(moved))}
    if forms & floor:
        return dirs
    vault = env.get("SCOUT_DATA_DIR") or ""
    kept = [os.path.realpath(k) for k in [*keep, *([Path(vault)] if os.path.isabs(vault) else [])]]
    if any(_under(k, str(form)) for k in kept for form in forms):
        return dirs
    return [*dirs, Path(moved)]


def _engine_read_backs(env: Mapping[str, str], claude: Sequence[Path]) -> list[str]:
    """The engine the hooks run (``hook_paths.engine_roots``: the package, its venv, ``$CLAUDE_PLUGIN_ROOT``) and the
    plugin it ships in (:func:`_engine_plugin_root`), each where it lies strictly under a ``plugins`` folder of one
    of ``claude`` (where Claude Code installs plugins): what a per-run-home run reads back from Claude Code's denied
    folders, so its hooks can start (#889 re-review, N2). Resolved; folders only."""
    plugins = [os.path.realpath(c / "plugins") for c in claude]
    root = _engine_plugin_root()
    out: list[str] = []
    for path in [*hook_paths.engine_roots(env), *([root] if root is not None else [])]:
        real = os.path.realpath(path)
        if not os.path.isdir(real) or real in out:
            continue
        if any(_under(real, p) and real.casefold() != p.casefold() for p in plugins):
            out.append(real)
    return out


def run_home_read_rules(runtime_id: str | None, env: Mapping[str, str]) -> list[Rule]:
    """No reads in any per-run-home runtime's run homes (each holds a clone of that CLI's sign-in: #911 review, round
    2, B1) or in its run template (which holds the sign-in every clone is made from: #889 review, B1), for every run.
    For a per-run-home runtime: its own home excepted, and none in the account's own agent folders or Claude Code's
    (:data:`ACCOUNT_READ_DENY` under the account home, and ``$CLAUDE_CONFIG_DIR``), but for the plugin this engine
    ships in when it is installed there (:func:`_engine_plugin_root`)."""
    from scout.agent_runtimes import run_home

    account = hook_paths.account_home()
    if account == hook_paths.NO_ACCOUNT_HOME:
        return []  # with no account home there is no run home either, so the carve-out check refuses the profile
    # Only `agent-runtime install` and `home prepare` read a template, outside every run; a run's own check reads its
    # clone instead (check.evaluate).
    rules = [
        Rule("deny", "file-read-data", "subpath", f)
        for rt in run_home.PRUNE
        for f in _forms(str(run_home.template_dir(rt)), env)
    ]
    every = [rt for rt in run_home.PRUNE if rt != runtime_id]
    rules += [
        Rule("deny", "file-read-data", "subpath", f) for rt in every for f in _forms(str(run_home.runs_dir(rt)), env)
    ]
    if not runtime_id or not run_home.uses_run_home(runtime_id):
        return rules
    rules += [Rule("deny", "file-read-data", "subpath", f) for f in _forms(str(run_home.runs_dir(runtime_id)), env)]
    own = _run_home(runtime_id, env)
    if own is not None:
        rules += [Rule("allow", "file-read-data", "subpath", f) for f in _forms(str(own), env)]
    claude = _claude_read_denies(env, [own] if own is not None else [])
    denied = [account / rel for rel in ACCOUNT_READ_DENY]
    denied += [d for d in claude if d not in denied]
    rules += [Rule("deny", "file-read-data", "subpath", f) for d in denied for f in _forms(str(d), env)]
    rules += [
        Rule("deny", "file-read-data", "regex", f"^{_rx_escape(form)}/{_rx_any_case(prefix)}[^/]*(/.*)?$")
        for prefix in ACCOUNT_READ_DENY_PREFIXES
        for form in _forms(str(account), env)
    ]
    rules += [Rule("allow", "file-read-data", "subpath", path) for path in _engine_read_backs(env, claude)]
    return rules


def agent_dir_read_rules(runtime_id: str | None, env: Mapping[str, str]) -> list[Rule]:
    """No reads in any other agent CLI's folder (``hook_paths.AGENT_DIRS``) under each of ``homes``, for every run:
    their sign-ins (Codex's ``auth.json``, the Gemini CLI's OAuth credentials), sessions, transcripts and config,
    which a run never needs. The one exception is a per-run-home runtime's own run home, where its CLI reads its
    ``hook_paths.RUN_HOME_AGENT_DIRS`` (agy's ``~/.gemini``: its config, its data folder and its sign-in) as
    :func:`run_home_read_rules` allows; another runtime's folders there stay denied. The account's copy of the
    sign-in and the template's stay denied as well (``hook_paths.agent_token_files``). The shared skills folder
    (``hook_paths.AGENT_DIRS_READABLE``: ``~/.agents/skills``) is read back in every home, and a folder a variable
    moves one to (``hook_paths.AGENT_DIRS_ENV``: ``$CODEX_HOME``) is denied too."""
    from scout.agent_runtimes import run_home

    own = _run_home(runtime_id, env) if runtime_id and run_home.uses_run_home(runtime_id) else None
    own_tops = {name.casefold() for name in hook_paths.RUN_HOME_AGENT_DIRS.get(runtime_id or "", ())}
    rules: list[Rule] = []
    for home in hook_paths.homes(env):
        mine = own is not None and hook_paths._same_folder(home, own)
        for name in hook_paths.AGENT_DIRS:
            if mine and name.casefold() in own_tops:
                continue
            rules += [Rule("deny", "file-read-data", "subpath", form) for form in _forms(str(home / name), env)]
            rules += [
                Rule("allow", "file-read-data", "subpath", form)
                for sub in hook_paths.AGENT_DIRS_READABLE.get(name, ())
                for form in _forms(str(home / name / sub), env)
            ]
    for moved in hook_paths.agent_env_dirs(env):
        rules += [Rule("deny", "file-read-data", "subpath", form) for form in _forms(str(moved), env)]
    return rules


def _check_runtime_paths(
    extra: SandboxPaths, base: Sequence[str], env: Mapping[str, str], runtime_id: str | None = None
) -> None:
    """Refuse (:class:`ProfileError`) a runtime's paths that could re-open what Scout protects (review of #806).

    Every path must be absolute and normalised, and a writable one must not be a file. Inside another agent
    CLI's home folder (``hook_paths.AGENT_DIRS``) a writable folder must be exactly one of the runtime's
    :data:`AGENT_DATA_DIRS`, whatever the adapter says. Anywhere else it must lie strictly under one of the
    runtime's own protected trees and outside Scout's protected paths. No writable folder may hold (or be) one
    of Scout's protected paths or secrets dirs. Each check holds for the path both as spelled and resolved.
    """
    for path in (*extra.protected, *extra.writable):
        text = str(path)
        if not os.path.isabs(text) or os.path.normpath(text) != text:
            raise ProfileError(f"the runtime's sandbox path {text!r} isn't absolute and normalised")
    agent_homes = _agent_homes(env)
    data_dirs = _agent_data_dirs(runtime_id, env)
    owned = _owned(extra, env)
    for path in extra.writable:
        for form in _forms(str(path), env):
            if os.path.lexists(form) and not os.path.isdir(form):
                raise ProfileError(f"the runtime's writable path {form!r} is a file, not a folder")
            for root in base:
                if _under(root, form):
                    raise ProfileError(f"the runtime's writable path {form!r} would re-open {root!r}")
            if any(_under(form, a) for a in agent_homes):
                if form.casefold() not in data_dirs:
                    raise ProfileError(
                        f"the runtime's writable path {form!r} is inside another agent CLI's home folder and isn't "
                        f"one of the {runtime_id or 'claude-code'!r} runtime's data folders (profile.AGENT_DATA_DIRS)"
                    )
                continue
            if not any(_under(form, own) and form.casefold() != own.casefold() for own in owned):
                raise ProfileError(f"the runtime's writable path {form!r} isn't under one of its own protected trees")
            for root in base:
                if _under(form, root):
                    raise ProfileError(f"the runtime's writable path {form!r} is inside Scout's protected {root!r}")


def _owned(extra: SandboxPaths, env: Mapping[str, str]) -> list[str]:
    return [form for tree in extra.protected for form in _forms(str(tree), env)]


def local_only_read_rules(vault: Path | None, env: Mapping[str, str], runtime_id: str | None) -> list[Rule]:
    """``file-read-data`` denies for local-only vault paths in non-Anthropic runs (Phase 2D.4, findings §7.4.6).

    Returns ``[]`` for Anthropic runtimes (or when *vault* or *runtime_id* is None) so Claude Code's profile is
    byte-identical. Unknown runtime ids fail closed as non-Anthropic. Raises :class:`ProfileError` if more than
    :data:`MAX_LOCAL_ONLY_RULES` logical rules would be emitted (never silently drops rules).
    """
    if vault is None or runtime_id is None:
        return []
    from scout.agent_runtimes.registry import ANTHROPIC_RUNTIMES

    if runtime_id in ANTHROPIC_RUNTIMES:
        return []
    from scout.kb import privacy

    policy = privacy.load_policy(vault)
    covered_folders: list[str] = []
    out: list[Rule] = []
    logical = 0

    def record(rule_count_bump: int = 1) -> None:
        nonlocal logical
        logical += rule_count_bump
        if logical > MAX_LOCAL_ONLY_RULES:
            raise ProfileError(
                f"too many local-only sandbox rules ({logical} > {MAX_LOCAL_ONLY_RULES}): "
                "use folder globs in local_only_add instead of listing individual files"
            )

    def covered(rel_path: str) -> bool:
        return any(rel_path == f or rel_path.startswith(f + "/") for f in covered_folders)

    # 1. Folder-level globs (`<prefix>/**` with no wildcards in <prefix>) become subpath denies.
    for raw_glob in (*policy.local_only, *policy.local_only_always):
        norm = raw_glob.lstrip("/")
        if norm.endswith("/**"):
            prefix = norm[:-3].rstrip("/")
            if prefix and not any(ch in prefix for ch in "*?[") and prefix not in covered_folders:
                covered_folders.append(prefix)
                record()
                for form in _forms(str(vault / prefix), env):
                    out.append(Rule("deny", "file-read-data", "subpath", form))

    # Carve sync_allow literals back out of local_only_always folders (`schedule.yaml`, `privacy-policy.json`, ...).
    for sa in policy.sync_allow:
        sa_rel = sa.lstrip("/")
        if sa_rel and not any(ch in sa_rel for ch in "*?[") and not privacy.path_is_local_only(sa_rel, policy):
            if covered(sa_rel):
                kind = "subpath" if os.path.isdir(vault / sa_rel) else "literal"
                for form in _forms(str(vault / sa_rel), env):
                    out.append(Rule("allow", "file-read-data", kind, form))

    # 2. Explicit non-wildcard paths and root `<prefix>*` patterns (e.g. `.env*`) not covered by a folder subpath.
    for raw_glob in (*policy.local_only, *policy.local_only_always):
        norm = raw_glob.lstrip("/")
        if not norm or norm.endswith("/**"):
            continue
        if not any(ch in norm for ch in "*?["):
            if not covered(norm) and privacy.path_is_local_only(norm, policy):
                record()
                kind = "subpath" if os.path.isdir(vault / norm) else "literal"
                for form in _forms(str(vault / norm), env):
                    out.append(Rule("deny", "file-read-data", kind, form))
            continue
        if "/" not in norm and norm.endswith("*"):
            stem = norm[:-1]
            if not any(ch in stem for ch in "*?["):
                record()
                for form in _forms(str(vault), env):
                    out.append(Rule("deny", "file-read-data", "regex", f"^{_rx_escape(form)}/{_rx_escape(stem)}[^/]*$"))

    # 3. Any remaining matching local-only files on disk (e.g. wildcard note patterns or `notes/*.secret.md`).
    resolved_vault = os.path.realpath(vault)
    if os.path.isdir(resolved_vault):
        seen_paths: set[str] = set()
        for folder, dirs, files in os.walk(resolved_vault):
            rel_dir = os.path.relpath(folder, resolved_vault)
            norm_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
            if norm_dir and (norm_dir == ".git" or covered(norm_dir)):
                dirs[:] = []
                continue
            dirs[:] = [d for d in dirs if d != ".git" and not covered(f"{norm_dir}/{d}" if norm_dir else d)]
            for name in sorted(files):
                rel_file = f"{norm_dir}/{name}" if norm_dir else name
                if rel_file in seen_paths or covered(rel_file):
                    continue
                if privacy.path_is_local_only(rel_file, policy):
                    # Root `.env*` regex already covers root files starting with `.env`.
                    if "/" not in rel_file and rel_file.startswith(".env"):
                        continue
                    seen_paths.add(rel_file)
                    record()
                    for form in _forms(os.path.join(vault, rel_file), env):
                        out.append(Rule("deny", "file-read-data", "literal", form))
    return out


def build_rules(
    vault: Path | None,
    env: Mapping[str, str] | None = None,
    *,
    runtime_paths: SandboxPaths | None = None,
    runtime_id: str | None = None,
) -> list[Rule]:
    """The file rules, in profile order (last match wins). Raises :class:`ProfileError`.

    ``runtime_paths`` is what the run's agent runtime adds (its adapter's ``sandbox_paths``, #652 S6): its
    protected trees join the kernel's own, and its writable folders join the carve-outs, so a protected tree
    of either kind under one of them is denied again. :func:`_check_runtime_paths` refuses any that could
    re-open one of Scout's own, judging a carve-out in another agent CLI's home folder by ``runtime_id`` (the
    registered id the run asked for, never the adapter's own). With any carve-out, every agent CLI's hook and
    config files (:data:`AGENT_CONFIG_REDENY`) and the runtime's :data:`AGENT_DATA_REDENY` folders are denied
    again after it."""
    env = os.environ if env is None else env
    extra = runtime_paths or SandboxPaths()
    try:
        specs = hook_paths.protected_specs(vault, env)
    except Exception as e:  # noqa: BLE001 - no list, no profile: the run is skipped, never run unprotected
        raise ProfileError(f"couldn't build the protected-path list: {e}") from e
    if not specs:
        raise ProfileError("the protected-path list is empty")
    rules: list[Rule] = []
    protected: list[Rule] = []
    for spec in specs:
        for form in [os.path.abspath(spec.path)] if spec.link else _forms(spec.path, env):
            if _device(form):
                # GIT_CONFIG_GLOBAL=/dev/null names no file a run could change; denying it breaks `> /dev/null`.
                continue
            protected.append(Rule("deny", "file-write*", "subpath" if spec.tree else "literal", form))
    for tree in kernel_trees(vault, env):
        for form in _forms(str(tree), env):
            protected.append(Rule("deny", "file-write*", "subpath", form))
    secrets: list[Rule] = []
    readable: list[Rule] = []
    for d in secrets_dirs(env):
        for form in _forms(str(d), env):
            secrets.append(Rule("deny", "file-write*", "subpath", form))
            secrets.append(Rule("deny", "file-read-data", "subpath", form))
            # The allow names the deny's own operation: sandbox-exec doesn't let a broader file-read* allow
            # override a file-read-data deny (tests/integration/test_run_sandbox_kernel.py).
            readable += [Rule("allow", "file-read-data", "literal", f"{form}/{name}") for name in SECRETS_READABLE]
            # Listing the folder shows names, not secrets: runs check `ls ~/.scout-secrets/ | grep telegram`.
            readable.append(Rule("allow", "file-read-data", "literal", form))
    for token in hook_paths.hf_token_files(env):
        # The owner's Hugging Face login (review of #831): the Lab's weights fetch reads it outside every run.
        # Writes are denied above (a protected spec); this adds the kernel's read deny.
        for form in _forms(str(token), env):
            secrets.append(Rule("deny", "file-read-data", "literal", form))
    # The other agent CLIs' folders (hook_paths.AGENT_CLI_DATA): no reads, not even a listing, but a per-run-home
    # runtime's own (agent_dir_read_rules). A run has network access, so a sign-in it could read it could send.
    secrets += agent_dir_read_rules(runtime_id, env)
    for token in hook_paths.agent_token_files(env, own_home=False):
        # An agent CLI's sign-in (plan 2C.5): the template's and the account's copies, which no run's agy reads.
        # A run home's own copy stays readable: agy reads it there (the hook layer denies it to the run's tools).
        for form in _forms(str(token), env):
            secrets.append(Rule("deny", "file-read-data", "literal", form))
    # The owner's credential files (hook_paths.credential_paths): no reads. A run has network access, so a key it
    # could read it could send; its pushes and clones go through the broker, outside the sandbox. ssh still reads
    # its config, known hosts and the public keys, allowed back below (after the carve-outs, with the deny's own
    # operation, as the secrets' are). ~/.config/gh stays readable: every `gh` call reads hosts.yml.
    # Also where a variable in the run's environment moves one ($AWS_CONFIG_FILE, $GNUPGHOME, $KUBECONFIG …).
    for store, is_tree in hook_paths.credential_stores(env, vault):
        if not is_tree:
            secrets += [Rule("deny", "file-read-data", "literal", form) for form in _forms(str(store), env)]
            continue
        secrets += [Rule("deny", "file-read-data", "subpath", form) for form in _forms(str(store), env)]
        # Listing the folder itself shows names, not keys, as the hook layer allows (`ls ~/.ssh`, `find ~/.ssh`
        # without -exec): the ~/.scout-secrets pattern. A folder below it (~/.gnupg/private-keys-v1.d) stays
        # unlistable, which only fails closed.
        readable += [Rule("allow", "file-read-data", "literal", form) for form in _forms(str(store), env)]
    for ssh in hook_paths.ssh_dirs(env):
        readable += [
            Rule("allow", "file-read-data", "regex", f"^{_rx_escape(form)}/({hook_paths.SSH_READABLE.pattern})$")
            for form in _forms(str(ssh), env)
        ]
    if vault is not None:
        # What the owner's agents proposed (#550 V4b): untrusted text a run never reads (spec §7.1b). Writes are
        # already denied above (hook_paths.AGENT_TEXT is a protected tree); this adds the kernel's read deny.
        for form in _forms(str(vault.joinpath(*hook_paths.AGENT_TEXT_DIR)), env):
            secrets.append(Rule("deny", "file-read-data", "subpath", form))
    # The note index (scout.kb.note_index): every note's links and frontmatter, private ones included, which runs
    # never use. A run reading it would see private rows past the KB read gate, and its read lock would stall the
    # owner's writes. Writes are denied above (an owner store); this denies every read, listing included, with both
    # operations: a file-read-data allow earlier in the profile would win over a file-read* deny alone.
    for home in hook_paths.homes(env):
        for form in _forms(str(home.joinpath(".local", "state", "scout", hook_paths.NOTE_INDEX_NAME)), env):
            secrets += [Rule("deny", op, "subpath", form) for op in ("file-read*", "file-read-data")]
    _check_runtime_paths(extra, [r.path for r in (*protected, *secrets)], env, runtime_id)
    for tree in extra.protected:
        for form in _forms(str(tree), env):
            protected.append(Rule("deny", "file-write*", "subpath", form))
    # A per-run-home runtime's read rules go before the secrets', so a run home's own ~/.scout-secrets stays denied.
    rules += protected + run_home_read_rules(runtime_id, env) + secrets + local_only_read_rules(vault, env, runtime_id)
    # 2. the carve-outs
    allows: list[Rule] = []
    for kind, path in [*carve_outs(vault, env), *(("subpath", str(p)) for p in extra.writable)]:
        for form in [path] if kind == "regex" else _forms(path, env):
            allows.append(Rule("allow", "file-write*", kind, form))
    rules += allows
    # 3. deny again: git's own pointers and config, and every protected root under a carve-out
    redeny: list[Rule] = []
    if vault is not None:
        for gitdir in _git_dirs(vault):
            for rel in GIT_REDENY:
                for form in _forms(str(gitdir / rel), env):
                    redeny.append(Rule("deny", "file-write*", "literal", form))
            # objects/ is carved out, but the folder holding alternates can't be removed or renamed either.
            for form in _forms(str(gitdir / "objects" / "info"), env):
                redeny.append(Rule("deny", "file-write-unlink", "literal", form))
        for form in _forms(str(vault), env):
            redeny.append(Rule("deny", "file-write*", "regex", f"^{_rx_escape(form)}/(.*/)?{_CLAUDE_DIR_RX}(/|$)"))
    redeny += [Rule("deny", "file-write*", "regex", rx) for rx in ANYWHERE_SUFFIXES]
    if extra.writable:
        redeny += [
            Rule("deny", "file-write*", "regex", f"^{_rx_escape(home)}/(.*/)?{rx}")
            for home in _agent_homes(env)
            for rx in AGENT_CONFIG_REDENY
        ]
        redeny += [
            Rule("deny", "file-write*", "subpath", form)
            for h in hook_paths.homes(env)
            for rel in AGENT_DATA_REDENY.get(runtime_id or "", ())
            for form in _forms(str(h / rel), env)
        ]
    for rule in protected:
        if any(
            a.kind != "regex"
            and _under(rule.path, a.path)
            and (a.kind == "subpath" or a.path.casefold() == rule.path.casefold())
            for a in allows
        ):
            redeny.append(rule)
    rules += redeny + engine_clone_rules(env) + readable
    # 4. ancestors: no rename or unlink of a folder that holds a protected root (or the secrets)
    ancestors: dict[str, None] = {}  # in order, without repeats
    for rule in [*protected, *secrets]:
        parent = os.path.dirname(rule.path.rstrip("/"))
        while parent and parent != "/":
            ancestors.setdefault(parent)
            parent = os.path.dirname(parent)
    # Every run's records are kept in these: written in, never moved or replaced.
    kept = [*hook_paths.session_records(env), *([vault / ".scout-logs"] if vault is not None else [])]
    ancestors.update(dict.fromkeys(form for p in kept for form in _forms(str(p), env)))
    rules += [Rule("deny", "file-write-unlink", "literal", a) for a in ancestors]
    rules += [Rule("deny", "file-write*", "subpath", p) for p in SPAWN_WRITE_TREES]
    # 5. the PATH the runners start programs from: no new or changed entry (a `date` that runs before any
    # sandbox), and the folder can't be swapped. Its own entries only: a tool's store below stays writable.
    for path_dir in hook_paths.path_dirs(env):
        rules.append(Rule("deny", "file-write*", "regex", f"^{_rx_escape(path_dir)}/[^/]+$"))
        rules.append(Rule("deny", "file-write-unlink", "literal", path_dir))
    rules += [Rule("deny", "file-read-data", "subpath", p) for p in SYSTEM_LOG_TREES]
    # Drop repeats, keeping each rule's LAST copy: with last-match-wins only that one decides (a protected root
    # denied again after a carve-out must stay after it).
    seen: set[Rule] = set()
    ordered: list[Rule] = []
    for rule in reversed(rules):
        _check_path(rule.path)
        if rule not in seen:
            seen.add(rule)
            ordered.append(rule)
    return ordered[::-1]


def engine_clone_rules(env: Mapping[str, str]) -> list[Rule]:
    """The engine-change clones' rules (:data:`ENGINE_GIT_CARVE_FILES`), in order, for every form of each home's
    ``~/.scout-worktrees``: deny the folder of clones, a whole clone and any ``.git`` in one (at any depth, the
    folder or file itself and all inside it); allow back what ``switch -c`` and ``commit`` write in a clone's own
    ``.git`` (inside the carved folders, never the folders themselves); deny ``objects/info`` again. A clone's name
    is ``[^/]+`` here: the profile is built before the run picks one."""
    files = "|".join([*(_rx_escape(f) for f in ENGINE_GIT_CARVE_FILES), *ENGINE_GIT_CARVE_REGEXES])
    dirs = "|".join(_rx_escape(d) for d in ENGINE_GIT_CARVE_DIRS)
    denies: list[Rule] = []
    allows: list[Rule] = []
    redeny: list[Rule] = []
    for h in hook_paths.homes(env):
        for form in _forms(str(h / WORKTREES_DIR), env):
            w = _rx_escape(form)
            denies.append(Rule("deny", "file-write*", "literal", form))
            denies.append(Rule("deny", "file-write*", "regex", f"^{w}/[^/]+$"))
            denies.append(Rule("deny", "file-write*", "regex", f"^{w}/[^/]+/(.*/)?\\.git(/|$)"))
            allows.append(Rule("allow", "file-write*", "regex", f"^{w}/[^/]+/\\.git/({dirs})/"))
            allows.append(Rule("allow", "file-write*", "regex", f"^{w}/[^/]+/\\.git/({files})$"))
            redeny += [
                Rule("deny", "file-write*", "regex", f"^{w}/[^/]+/\\.git/{_rx_escape(d)}(/|$)")
                for d in ENGINE_GIT_REDENY_DIRS
            ]
    return denies + allows + redeny


def _device(path: str) -> bool:
    return path == "/dev" or path.startswith("/dev/")


_RX_META = set("\\.^$*+?()[]{}|")


def _rx_escape(path: str) -> str:
    if '"' in path:
        raise ProfileError(f"a git dir path SBPL can't carry in a regex: {path!r}")
    return "".join("\\" + c if c in _RX_META else c for c in path)


def _rx_any_case(name: str) -> str:
    """``name`` as an SBPL regex that matches it in any case (the kernel's regexes are case-sensitive; APFS isn't)."""
    return "".join(f"[{c.lower()}{c.upper()}]" if c.lower() != c.upper() else _rx_escape(c) for c in name)


_CLAUDE_DIR_RX = _rx_any_case(VAULT_CLAUDE_DIR)


def _check_path(path: str) -> None:
    if path.startswith("^"):
        path = path[1:]
    if not path.startswith("/"):
        raise ProfileError(f"not an absolute path: {path!r}")
    if any(ord(c) < 0x20 or c == "\x7f" for c in path):
        raise ProfileError(f"a protected path holds a control character: {path!r}")


def _quote(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_rules(rules: Sequence[Rule]) -> list[str]:
    """``rules`` as SBPL forms, in order; runs of one action+op share a form."""
    lines: list[str] = []
    i = 0
    while i < len(rules):
        j = i
        while j < len(rules) and (rules[j].action, rules[j].op) == (rules[i].action, rules[i].op):
            j += 1
        filters = "\n".join(
            f'  (regex #"{r.path}")' if r.kind == "regex" else f"  ({r.kind} {_quote(r.path)})" for r in rules[i:j]
        )
        lines.append(f"({rules[i].action} {rules[i].op}\n{filters})")
        i = j
    return lines


def render(rules: Sequence[Rule], *, network: str = "") -> str:
    """The SBPL text: ``(allow default)``, ``rules`` in order (runs of one action+op share a form), the spawn denies."""
    lines = [
        "(version 1)",
        ";; Scout scheduled-run write sandbox (scout.sandbox.profile; spec 2026-11-15). Generated: don't edit.",
        "(allow default)",
        *render_rules(rules),
    ]
    lines += [
        "(deny file-mount)",
        NO_FOLDER_CLONES,
        "(deny job-creation)",
        "(deny appleevent-send)",
        "(deny process-exec\n" + "\n".join(f"  (literal {_quote(p)})" for p in SPAWN_EXECS) + ")",
        "(deny mach-lookup\n"
        + "\n".join(f"  (global-name {_quote(n)})" for n in (*SPAWN_MACH, *SYSTEM_LOG_MACH))
        + ")",
        "(deny network-outbound\n"
        + "\n".join(f'  (remote unix-socket (path-regex #"{rx}"))' for rx in SPAWN_SOCKETS)
        + f"\n  (remote tcp {_quote(LOOPBACK_SSH)}))",
    ]
    if network:
        lines.append(network)
    return "\n".join(lines) + "\n"


def build_profile(
    vault: Path | None,
    env: Mapping[str, str] | None = None,
    *,
    network: str = "",
    runtime_paths: SandboxPaths | None = None,
    runtime_id: str | None = None,
) -> str:
    if runtime_id in NO_LOOPBACK_RUNTIMES:
        network = "\n".join(part for part in (network, NO_LOOPBACK) if part)
    return render(build_rules(vault, env, runtime_paths=runtime_paths, runtime_id=runtime_id), network=network)


def broker_rules(vault: Path, broker_dir: Path, env: Mapping[str, str] | None = None) -> list[Rule]:
    """What a run's profile adds while its brokers run (Phase 1d, spec 2026-11-16 §5.4), to go after the rest.

    The broker commits for the run, so every write in the vault's git dirs is denied, the 1c carve-outs
    included; it sends the Telegram wrap, so every read in the secrets dirs is denied, the Telegram files and the
    folder listing included; and the broker's own folder (its socket) can't be changed.
    """
    env = os.environ if env is None else env
    rules: list[Rule] = []
    for gitdir in [vault / ".git", *_git_dirs(vault)]:
        for form in _forms(str(gitdir), env):
            rules.append(Rule("deny", "file-write*", "subpath", form))
    for d in secrets_dirs(env):
        for form in _forms(str(d), env):
            rules.append(Rule("deny", "file-read-data", "subpath", form))
    for form in _forms(str(broker_dir), env):
        rules.append(Rule("deny", "file-write*", "subpath", form))
    out: list[Rule] = []
    for rule in rules:
        _check_path(rule.path)
        if rule not in out:
            out.append(rule)
    return out


def with_broker_rules(base: str, rules: Sequence[Rule]) -> str:
    """``base`` (a profile :func:`render` made) with ``rules`` appended last, where they win."""
    head = ";; Phase 1d (scout.sandbox.broker; spec 2026-11-16): the brokers commit and send for the run."
    return base.rstrip("\n") + "\n" + "\n".join([head, *render_rules(rules)]) + "\n"


# -- the model -----------------------------------------------------------------------------------------------------

_OPS = {
    "write": ("file-write*",),
    "unlink": ("file-write*", "file-write-unlink"),
    "read": ("file-read-data",),
}


def _matches(rule: Rule, path: str) -> bool:
    if rule.kind == "regex":
        return re.search(rule.path, path, re.IGNORECASE) is not None
    if rule.kind == "literal":
        return path.casefold() == rule.path.casefold()
    return _under(path, rule.path)


def decide(rules: Iterable[Rule], path: str, op: str = "write") -> str:
    """ "allow" or "deny" for ``op`` ("write", "unlink", "read") on the resolved absolute ``path``: last match wins,
    case-insensitively (APFS), the default is allow. Models the file rules only, not the spawn denies."""
    verdict = "allow"
    ops = _OPS[op]
    for rule in rules:
        if rule.op in ops and _matches(rule, path):
            verdict = rule.action
    return verdict


# -- applying it -----------------------------------------------------------------------------------------------------


def available() -> bool:
    """Whether this platform's sandbox backend (:func:`scout.sandbox.backend.current`) can run a command now."""
    return backend.current().available()


def self_test(profile: str, *, timeout_s: float = SELF_TEST_TIMEOUT_S) -> str | None:
    """None when ``profile`` applies and refuses a write it denies while allowing an ordinary one, else why not."""
    with tempfile.TemporaryDirectory(prefix="scout-sandbox-selftest-") as tmp:
        root = os.path.realpath(tmp)
        canary, ordinary = f"{root}/canary", f"{root}/ordinary"
        probe = profile + f"(deny file-write* (literal {_quote(canary)}))\n"
        script = 'echo x > "$1" 2>/dev/null && exit 9; echo y > "$2" || exit 8; exit 0'
        box = backend.current()
        try:
            argv = box.wrap(probe, ["/bin/sh", "-c", script, "sh", canary, ordinary])
        except backend.SandboxUnavailable as e:
            return str(e)  # no backend here: the profile is never taken as tested
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return f"{box.name} didn't run: {e}"
        stderr = proc.stderr.strip()[-300:]
        detail = f": {stderr}" if stderr else ""
        if proc.returncode == 9 or os.path.exists(canary):
            return "the sandbox let through a write its profile denies"
        if proc.returncode == 8:
            return f"the sandbox refused an ordinary temp-file write{detail}"
        if proc.returncode != 0:
            # The script never ran: a profile sandbox-exec can't parse, or a sandbox it can't start (inside
            # another sandbox: `sandbox_apply: Operation not permitted`, exit 71).
            return f"{box.name} failed (exit {proc.returncode}){detail}"
        if not os.path.exists(ordinary):
            return "the sandbox refused an ordinary temp-file write"
    return None


# -- Claude Code's own Bash sandbox (can't nest inside this one, spec §4) -------------------------------------------


def claude_sandbox_enabled(vault: Path | None, env: Mapping[str, str] | None = None) -> bool:
    """Whether the effective Claude Code settings turn on its Bash sandbox (user < project < local < managed)."""
    from scout.agent_runtimes import gate_probe

    env = os.environ if env is None else env
    config = gate_probe.claude_config_dir(env)
    files = [config / "settings.json"]
    if vault is not None:
        files += [vault / ".claude" / "settings.json", vault / ".claude" / "settings.local.json"]
    files += gate_probe.managed_files()
    enabled = False
    for path in files:
        data = gate_probe._load_settings(path)
        block = data.get("sandbox") if data is not None else None
        if isinstance(block, Mapping) and isinstance(block.get("enabled"), bool):
            enabled = block["enabled"]
    return enabled


def to_json(rules: Sequence[Rule]) -> str:
    return json.dumps([r.__dict__ for r in rules], indent=2)
