"""A per-run ``HOME`` for an agent CLI that keeps its sessions under ``$HOME`` (findings §7.4.3, variant a).

agy keeps every conversation, transcript and its local server's state in ``$HOME/.gemini/antigravity-cli``, and
no variable moves that folder (a′ isn't honoured in 1.5.17, findings §7.4.3). A run started with the owner's
``HOME`` could read, rename or delete the owner's own conversations through that server or the files. So each
scheduled agy run gets a ``HOME`` of its own: an APFS clone of a template made outside any run, with no
conversation in it, removed when the runner exits. Codex CLI and Gemini CLI runs get one the same way (#889): both
keep their sign-in, sessions and transcripts under ``$HOME`` (``~/.codex``, ``~/.gemini``), so a run started with the
owner's ``HOME`` would read the owner's sessions and use the owner's own config.

Where they live: ``~/.scout-agent-homes/<runtime>/template`` and ``…/runs/<owner pid>-<random>``, under the
account's home (:func:`scout.kb.hook_paths.account_home`, never ``$HOME``), outside every temp dir (so the run
profile's PATH rule holds) and outside Scout's state folder (so the run's one writable folder there isn't a
carve-out under one of Scout's protected roots). The whole folder is a protected tree for every run, in both
layers (:data:`scout.kb.hook_paths.AGENT_HOMES_DIR`): a Claude run can't edit the template's hooks either. An agy
run writes only its own clone's data folder (:mod:`scout.sandbox.profile`).

The template is made by ``scoutctl agent-runtime install`` (plan 2C.4, :mod:`scout.agent_runtimes.install`; with
no template :func:`prepare` finds none and the run is skipped), which prunes it (:func:`prune`) after agy's first
start. Each clone is pruned again, in case a template wasn't, and refused if it holds what no run home may
(:data:`FORBIDDEN`). Signing a per-run home in is still open (findings §7.4.5): until it is, the doctor and
``install --check`` record it as signed out (:mod:`scout.agent_runtimes.auth_cache`), and the runners' check refuses
each agy run (``signed_out``).
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from scout.kb import hook_paths

ENV = "SCOUT_AGENT_HOME"
TEMPLATE = "template"
RUNS = "runs"
CLONE_TIMEOUT_S = 60.0

# What a template must not hold, by runtime, relative to the home: every conversation and what lists them. agy's
# first start is a `-p` turn, so without this every clone's ListConversations shows that turn (findings §7.4.3).
# Also what the first start leaves that a run has no use for (2C.4 spike, agy 1.5.25): its logs and crash logs, the
# summary database's journal files, and `implicit/` (written on a start that waits on a sign-in). The template is
# made by the owner's agy, so a clone shouldn't start with its log either.
PRUNE: Mapping[str, tuple[str, ...]] = {
    "antigravity": (
        ".gemini/antigravity-cli/conversations",
        ".gemini/antigravity-cli/brain",
        ".gemini/antigravity-cli/conversation_summaries.db",
        ".gemini/antigravity-cli/conversation_summaries.db-shm",
        ".gemini/antigravity-cli/conversation_summaries.db-wal",
        ".gemini/antigravity-cli/cache/last_conversations.json",
        ".gemini/antigravity-cli/implicit",
        ".gemini/antigravity-cli/log",
        ".gemini/antigravity-cli/cli.log",
        ".gemini/antigravity-cli/crashes",
        # What the owner typed in `agent-runtime signin`'s session (plan 2C.5).
        ".gemini/antigravity-cli/history.jsonl",
    ),
    # Codex keeps its sessions, their index and its log under CODEX_HOME (a run's is ``<home>/.codex``). Nothing
    # starts in the template (codex needs no first start), so these are there only if the owner ran codex in it.
    "codex": (
        ".codex/sessions",
        ".codex/archived_sessions",
        ".codex/history.jsonl",
        ".codex/log",
    ),
    # Gemini CLI keeps chat checkpoints and transcripts in tmp/ and shell history in history/ (findings §8.2).
    "gemini": (
        ".gemini/tmp",
        ".gemini/history",
    ),
}
# Removed from each clone, never from the template: what agy's updater writes even with auto-update off
# (`update_status.json`, `update.lock`; 2C.4 v2 spike, agy 1.5.26). The template's is the owner's to see
# (install.UPDATER's note); a run has no use for it, and a stale lock shouldn't reach the next run (plan 2C.5).
CLONE_PRUNE: Mapping[str, tuple[str, ...]] = {"antigravity": (".gemini/antigravity-cli/updater",)}
# What a template may never hold, by runtime: install, `install --check` and prepare refuse it. agy rewrites
# `bin/agentapi` (`exec <agy> agentapi "$@"`) before a shell call, so a template with it would hand every clone a shim
# a run could have planted. A first start doesn't write it (2C.4 spike, agy 1.5.25), and each run's clone is thrown
# away after it, so refusing it here replaces recording and restoring the shim (Jordan, 2026-12-08; supersedes the
# 2026-11-25 record-and-restore decision). A folder, a file or a link all count.
FORBIDDEN: Mapping[str, tuple[str, ...]] = {"antigravity": (".gemini/antigravity-cli/bin",)}
# The owner's own config files a runtime's runs may see through its environment, by registered id (2C.4, B1/B2).
# HOME is the run's own, so without these git and gh would find no config. Never links in the template: the run
# profile judges the real paths. Only these: the last 50 scheduled runs used git locally (identity only) and gh for
# reads, and nothing of ssh, npm or uv (coordinator's replay corpus, 2026-12-07). Jordan chose the same GitHub
# access as Claude runs (2026-12-08).
ACCOUNT_CONFIG: Mapping[str, tuple[str, ...]] = {
    "antigravity": ("git", "gh"),
    # The same as agy's: Jordan decided codex and gemini runs get git and gh config by default (2026-12-19, #889).
    "codex": ("git", "gh"),
    "gemini": ("git", "gh"),
}
# How the owner signs a runtime's template in, by registered id, for the doctor's and health's fix; a runtime with
# none here can't be signed in yet (agy: findings §7.4.5).
SIGN_IN: Mapping[str, str] = {
    # `install` after a sign-in, before `--check`: it removes what the sign-in left in the template (codex's log or
    # history, a PRUNE entry `--check` would count as drift, and skip recording the sign-in for) and makes the
    # sign-in files readable by the owner only.
    "codex": (
        "sign the template in once with your ChatGPT account: CODEX_HOME=~/.scout-agent-homes/codex/template/.codex "
        "codex login (an API key works too: see docs/runtimes.md), then scoutctl agent-runtime install codex, then "
        "scoutctl agent-runtime install codex --check"
    ),
    "gemini": (
        "sign the template in once: a sign-in method in ~/.scout-agent-homes/gemini/template/.gemini/settings.json "
        "and its key in that folder's .env (see docs/runtimes.md), then scoutctl agent-runtime install gemini, then "
        "scoutctl agent-runtime install gemini --check"
    ),
}


def sign_in_how(runtime_id: str) -> str:
    """How the owner signs ``runtime_id``'s template in, lower case and without a full stop: :data:`SIGN_IN`'s steps,
    else ``scoutctl agent-runtime signin`` (agy's, plan 2C.5)."""
    return SIGN_IN.get(runtime_id) or f"run scoutctl agent-runtime signin {runtime_id}"


_GIT_CONFIG = ".gitconfig"  # git's own, read before the config folder's git/config
# The XDG config and data folders every run home starts with, empty and private (#906 review). The run sandbox
# protects ~/.config and ~/.local/share (and $XDG_CONFIG_HOME, $XDG_DATA_HOME) by name, so a run can't make them in
# its own home: a CLI that reads them finds real, empty folders, never a missing one it would try to create.
# ``install`` makes them in the template and :func:`prepare` in each clone, in case the template lacks them.
XDG_FOLDERS: tuple[str, ...] = (".config", ".local/share")
# A run home's name: the runner's pid (so a dead runner's leftover can be told) and a random part.
_NAME_RE = re.compile(r"^([1-9][0-9]{0,9})-[0-9a-f]{12}$")


class RunHomeError(Exception):
    """A per-run home couldn't be made, found or removed. The run is skipped, never started with the owner's."""


def uses_run_home(runtime_id: str) -> bool:
    """Whether runs of ``runtime_id`` get a per-run ``HOME`` (and need one: a profile without it fails)."""
    return runtime_id in PRUNE


def root(runtime_id: str, base: Path | None = None) -> Path:
    """``<account home>/.scout-agent-homes/<runtime_id>``. ``base`` replaces the account home (tests)."""
    if not uses_run_home(runtime_id):
        raise RunHomeError(f"the {runtime_id!r} runtime doesn't run in a per-run home")
    home = base if base is not None else hook_paths.account_home()
    if home == hook_paths.NO_ACCOUNT_HOME:
        raise RunHomeError("this account has no home folder for per-run homes")
    return home / hook_paths.AGENT_HOMES_DIR / runtime_id


def template_dir(runtime_id: str, base: Path | None = None) -> Path:
    return root(runtime_id, base) / TEMPLATE


def runs_dir(runtime_id: str, base: Path | None = None) -> Path:
    return root(runtime_id, base) / RUNS


def _make_private(path: Path, runtime_id: str, base: Path | None = None) -> None:
    """Make ``path`` and every folder between the account home and it a real folder of this account's, mode 0700
    (#900 review, N4: a run home holds the account's agy sign-in once it has one).

    Each level is made if missing; one another runner made first is fine (two runs starting together, #900 follow-up
    nit 2). Then it is opened without following a link and must be a folder this account owns, and its mode is set
    to 0700 through that open folder, so a link swapped in meanwhile is refused, never followed. A folder made
    before this rule (an older engine's 0755 ``~/.scout-agent-homes``) is tightened the same way (nit 3): every
    level here is Scout's own, under ``~/.scout-agent-homes``, and nothing else reads it. Any failure is a
    :class:`RunHomeError`."""
    home = root(runtime_id, base).parent.parent
    try:
        rel = path.relative_to(home)
    except ValueError:
        raise RunHomeError(f"{path} isn't under {home}") from None
    folder = home
    for part in rel.parts:
        folder = folder / part
        try:
            folder.mkdir(mode=0o700, exist_ok=True)
        except OSError as e:
            if not folder.is_symlink():  # a link is refused below, with the reason
                raise RunHomeError(f"couldn't make {folder}: {e}") from e
        try:
            fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as e:
            raise RunHomeError(f"{folder} is a link or isn't a folder: {e}") from e
        try:
            if os.fstat(fd).st_uid != os.getuid():
                raise RunHomeError(f"{folder} belongs to another account")
            os.fchmod(fd, 0o700)  # whatever the umask, and whatever an older engine left
        except OSError as e:
            raise RunHomeError(f"couldn't make {folder} private: {e}") from e
        finally:
            os.close(fd)


def make_template(runtime_id: str, base: Path | None = None) -> Path:
    """An empty template folder for ``runtime_id``, made private (:func:`_make_private`).

    For ``agent-runtime install`` (plan 2C.4, :mod:`scout.agent_runtimes.install`), which fills it outside any run."""
    template = template_dir(runtime_id, base)
    _make_private(template, runtime_id, base)
    if template.is_symlink() or not template.is_dir():
        raise RunHomeError(f"{template} isn't a folder")
    return template


def _inside(home: Path, rel: str) -> Path:
    """``home / rel`` when no folder between ``home`` and it is a link and its parent resolves under ``home``; else
    :class:`RunHomeError`. A linked ``.gemini`` or ``cache/`` would have prune remove what it points at (#900
    review, S1), so a template or clone shaped like that is refused, not pruned."""
    path = home / rel
    real_home = os.path.realpath(home)
    parent = home
    for part in Path(rel).parent.parts:
        parent = parent / part
        if parent.is_symlink():
            raise RunHomeError(f"{parent} is a link: refusing to prune or write through it")
    real_parent = os.path.realpath(path.parent)
    if os.path.commonpath([real_home, real_parent]) != real_home:
        raise RunHomeError(f"{path.parent} resolves outside {home}: refusing to prune through it")
    return path


def prune(home: Path, runtime_id: str, *, clone: bool = False) -> list[str]:
    """Remove :data:`PRUNE`'s entries from ``home`` (a template or a clone), and with ``clone``
    :data:`CLONE_PRUNE`'s; the ones that were there, relative. :class:`RunHomeError` when a folder on the way to one
    is a link (:func:`_inside`), before removing anything."""
    rels = (*PRUNE.get(runtime_id, ()), *(CLONE_PRUNE.get(runtime_id, ()) if clone else ()))
    paths = [(rel, _inside(home, rel)) for rel in rels]
    removed: list[str] = []
    for rel, path in paths:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            continue
        removed.append(rel)
    return removed


def xdg_links(home: Path) -> list[str]:
    """Each folder of :data:`XDG_FOLDERS` (or one on the way to it) in ``home`` that is a link: a CLI would read or
    write through it, outside the home."""
    found: list[str] = []
    for rel in XDG_FOLDERS:
        path = home
        for part in Path(rel).parts:
            path = path / part
            if path.is_symlink() and f"{path} is a link" not in found:
                found.append(f"{path} is a link")
    return found


def make_xdg_folders(home: Path) -> list[str]:
    """Make each of :data:`XDG_FOLDERS` missing from ``home`` (a template or a clone), mode 0700; the ones made,
    relative. One already there is kept as it is. :class:`RunHomeError` when one, or a folder on the way to it, is a
    link or not a folder: it is never written through."""
    if found := xdg_links(home):
        raise RunHomeError(f"{found[0]}: refusing to make the XDG folders through it")
    made: list[str] = []
    for rel in XDG_FOLDERS:
        path = home
        for part in Path(rel).parts:
            path = path / part
            try:
                path.mkdir(mode=0o700)
            except FileExistsError:
                pass
            except OSError as e:
                raise RunHomeError(f"couldn't make {path}: {e}") from e
            else:
                path.chmod(0o700)  # whatever the umask
                if path == home / rel:
                    made.append(rel)
            if path.is_symlink() or not path.is_dir():
                raise RunHomeError(f"{path} is a link or isn't a folder")
    return made


def forbidden(home: Path, runtime_id: str) -> list[str]:
    """Each :data:`FORBIDDEN` entry ``home`` holds (a folder, a file or a link, even a dangling one), relative."""
    return [rel for rel in FORBIDDEN.get(runtime_id, ()) if (home / rel).exists() or (home / rel).is_symlink()]


def _transient(path: Path) -> bool:
    return hook_paths._transient(str(path))


def check(path: Path | str, runtime_id: str, base: Path | None = None) -> Path:
    """``path`` when it is one of ``runtime_id``'s run homes: an absolute, normalised, real folder named like one,
    directly in :func:`runs_dir` (as spelled and resolved), outside every temp dir. Else :class:`RunHomeError`."""
    text = str(path)
    if not os.path.isabs(text) or os.path.normpath(text) != text:
        raise RunHomeError(f"a per-run home must be an absolute, normalised path: {text!r}")
    home = Path(text)
    runs = runs_dir(runtime_id, base)
    if not _NAME_RE.match(home.name):
        raise RunHomeError(f"{text!r} isn't named like a per-run home")
    if home.is_symlink() or not home.is_dir():
        raise RunHomeError(f"{text!r} isn't a folder")
    # Not a link itself, and its parent is the runs folder as spelled and resolved: so it resolves there too.
    if home.parent != runs or os.path.realpath(home.parent) != os.path.realpath(runs):
        raise RunHomeError(f"{text!r} isn't in {runs}")
    if _transient(home):
        raise RunHomeError(f"{text!r} is in a temp folder")
    return home


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def reap(runtime_id: str, base: Path | None = None) -> list[Path]:
    """Remove the run homes a runner that is no longer running left behind (killed before its EXIT trap)."""
    runs = runs_dir(runtime_id, base)
    removed: list[Path] = []
    if not runs.is_dir():
        return removed
    for entry in runs.iterdir():
        m = _NAME_RE.match(entry.name)
        if m is None or entry.is_symlink() or not entry.is_dir() or _alive(int(m.group(1))):
            continue
        shutil.rmtree(entry, ignore_errors=True)
        removed.append(entry)
    return removed


def _clone(src: Path, dest: Path) -> None:
    """An APFS clone (``cp -c``: near constant time, no second copy on disk) on macOS; a plain copy elsewhere."""
    if sys.platform == "darwin":
        try:
            proc = subprocess.run(
                ["/bin/cp", "-c", "-R", str(src), str(dest)],
                capture_output=True,
                text=True,
                timeout=CLONE_TIMEOUT_S,
                check=False,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as e:
            raise RunHomeError(f"cloning the template failed: {e}") from e
        if proc.returncode != 0:
            raise RunHomeError(f"cloning the template failed (cp exit {proc.returncode}): {proc.stderr.strip()[-200:]}")
        return
    try:
        shutil.copytree(src, dest, symlinks=True)
    except OSError as e:
        raise RunHomeError(f"copying the template failed: {e}") from e


def prepare(runtime_id: str, *, owner_pid: int | None = None, base: Path | None = None) -> Path:
    """A fresh run home for ``runtime_id``: the template cloned into :func:`runs_dir` and pruned, after removing
    any a dead runner left. ``owner_pid`` is the runner's (default: this process's parent). Raises
    :class:`RunHomeError`, leaving nothing behind, when there is no template or the clone fails."""
    template = template_dir(runtime_id, base)
    if template.is_symlink() or not template.is_dir():
        raise RunHomeError(
            f"no {runtime_id} template home at {template} (made by `scoutctl agent-runtime install`, outside any run)"
        )
    if held := forbidden(template, runtime_id):
        raise RunHomeError(
            f"the {runtime_id} template holds {held[0]}, which no run home may start with "
            f"(remove it, then scoutctl agent-runtime install {runtime_id} --check)"
        )
    runs = runs_dir(runtime_id, base)
    if _transient(runs):
        raise RunHomeError(f"{runs} is in a temp folder")
    _make_private(runs, runtime_id, base)
    if runs.is_symlink() or not runs.is_dir():
        raise RunHomeError(f"{runs} is a link")
    reap(runtime_id, base)
    pid = owner_pid if owner_pid is not None else os.getppid()
    dest = runs / f"{pid}-{secrets.token_hex(6)}"
    try:
        _clone(template, dest)
        # Again in the clone: the template may have gained one since the check above (#904 review).
        if held := forbidden(dest, runtime_id):
            raise RunHomeError(
                f"the {runtime_id} template holds {held[0]}, which no run home may start with "
                f"(remove it, then scoutctl agent-runtime install {runtime_id} --check)"
            )
        # `cp -R` copies a link as a link: a linked .gemini/config would have agy (a run, or the doctor's sign-in
        # check, which runs unsandboxed) write outside the clone. prune's own check covers only its entries'
        # folders (#904 re-review, S1).
        if links := _clone_links(runtime_id, dest):
            raise RunHomeError(
                f"the {runtime_id} template has a link agy would write through ({links[0]}): "
                f"scoutctl agent-runtime install {runtime_id} --check"
            )
        # A sign-in file that is a link, has another name or others can read: the CLI (a run, or the doctor's
        # sign-in check, which runs unsandboxed) would read or refresh it outside the clone (#889 review, B1).
        if problems := _sign_in_problems(runtime_id, dest):
            raise RunHomeError(problems[0])
        prune(dest, runtime_id, clone=True)
        make_xdg_folders(dest)  # a template an older install made has none (#906 review)
        return check(dest, runtime_id, base)
    except BaseException:
        shutil.rmtree(dest, ignore_errors=True)
        raise


def _clone_links(runtime_id: str, home: Path) -> list[str]:
    from scout.agent_runtimes import install

    return install.links(runtime_id, home)


def _sign_in_problems(runtime_id: str, home: Path) -> list[str]:
    from scout.agent_runtimes import install

    return install.sign_in_file_problems(runtime_id, home)[1]


def remove(path: Path | str, runtime_id: str, base: Path | None = None) -> None:
    """Remove one run home, after :func:`check` says it is one."""
    shutil.rmtree(check(path, runtime_id, base))


def account_config_env(
    runtime_id: str, base: Path | None = None, *, environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The variables that point a run's git and gh at the owner's own config (:data:`ACCOUNT_CONFIG`): for git,
    ``GIT_CONFIG_GLOBAL`` (``~/.gitconfig``, else ``$XDG_CONFIG_HOME/git/config``); for gh, ``GH_CONFIG_DIR``
    (``$XDG_CONFIG_HOME/gh``). ``$XDG_CONFIG_HOME`` is the owner's (from *environ*, the runner's), as git and gh
    read it, and ``~/.config`` when it isn't set. Runs unset ``XDG_*``, so without this an owner who sets it gets
    no config (#904 re-review, N5). Each only when it is there, under the account home, never ``$HOME``: an
    ``$XDG_CONFIG_HOME`` that is relative or outside the account home counts as unset. ``{}`` for a runtime with
    none, and for an account with no home."""
    home = base if base is not None else hook_paths.account_home()
    if home == hook_paths.NO_ACCOUNT_HOME:
        return {}
    config = _config_home(home, os.environ if environ is None else environ)
    env: dict[str, str] = {}
    for name in ACCOUNT_CONFIG.get(runtime_id, ()):
        if name == "git":
            found = next((p for p in (home / _GIT_CONFIG, config / "git" / "config") if p.is_file()), None)
            if found is not None:
                env["GIT_CONFIG_GLOBAL"] = str(found)
        elif name == "gh" and (config / "gh").is_dir():
            env["GH_CONFIG_DIR"] = str(config / "gh")
    return env


def _config_home(home: Path, environ: Mapping[str, str]) -> Path:
    """The owner's config folder: ``$XDG_CONFIG_HOME`` when it is absolute and inside *home*, else
    ``home/.config``."""
    raw = environ.get("XDG_CONFIG_HOME", "")
    if raw and os.path.isabs(raw):
        try:
            Path(raw).resolve().relative_to(home.resolve())
        except (OSError, ValueError):
            pass
        else:
            return Path(raw)
    return home / ".config"


def from_env(runtime_id: str, env: Mapping[str, str], base: Path | None = None) -> Path:
    """The run home :data:`ENV` names, checked; :class:`RunHomeError` when it's missing or isn't one."""
    raw = env.get(ENV, "")
    if not raw:
        raise RunHomeError(f"{ENV} isn't set: a {runtime_id} run needs its per-run home")
    return check(raw, runtime_id, base)


__all__ = [
    "ACCOUNT_CONFIG",
    "CLONE_PRUNE",
    "SIGN_IN",
    "ENV",
    "sign_in_how",
    "FORBIDDEN",
    "PRUNE",
    "account_config_env",
    "forbidden",
    "RunHomeError",
    "check",
    "from_env",
    "make_template",
    "prepare",
    "prune",
    "reap",
    "remove",
    "root",
    "runs_dir",
    "template_dir",
    "uses_run_home",
]
