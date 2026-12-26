"""``scoutctl uninstall``: take Scout off this computer and leave every note where it is.

:func:`plan` looks and changes nothing: what would be removed, what stays, what only a person can do, and what has
to happen first. :func:`carry_out` does the plan's steps in order and stops at the first that fails, so running the
command again picks up what is left.

The order is the point:

1. A pause in every vault, so no run can start halfway, then a second look that none just did.
2. The scheduled jobs (launchd's on a Mac, the crontab block on Linux), each checked gone. If one won't go, nothing
   else is touched: a job left behind with no engine would fail every five minutes.
3. What Scout put beside your notes and in your account: the vault's commit check, the stored Claude token, caches.
4. The plugin, Scout's settings on this computer, the ``scoutctl`` command and the engine this is running from.

**It never deletes a note, and has no option to.** The vault folder is not on the list, and :func:`_remove_tree`
refuses any folder that is a vault, is inside one or holds one, wherever the vault is. A checkout of Scout's code that
you work in stays too, and so does any git working copy in the engine's folder (:func:`_around`). In the vault only
two files change: the commit check in ``.git/hooks`` (without the engine it could only warn), and the pause file.
"""

from __future__ import annotations

import datetime as _dt
import os
import platform
import plistlib
import re
import shutil
import subprocess
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from scout import claude_auth, paths, pause, run_state
from scout.kb import hook as commit_hook
from scout.lab import runs as lab_runs
from scout.scripts import engine_pointer, install_cron, install_scoutctl_shim
from scout.scripts.self_update_run import MARKETPLACE, PLUGIN_ID, resolve_install_path

# launchd's labels Scout installs. Another com.scout.* agent is Scout's only when it points at Scout (_points_at):
# the prefix is anyone's to use, so the rest are named for the person to judge.
JOB_LABELS = ("com.scout.schedule-tick", "com.scout.heartbeat")
MCP_LABEL = "com.raven-scout.mcp"  # deploy/mcp/mac-setup.sh
JOB_GLOB = "com.scout.*.plist"
_GONE_TRIES = 20
_COMMAND_TIMEOUT_S = 120

Run = Callable[[list[str]], "subprocess.CompletedProcess[str]"]


class UninstallError(Exception):
    """A step that couldn't be done, in words for the person."""


@dataclass(frozen=True)
class Step:
    what: str  # what goes, for the list and the progress line
    do: Callable[[], None]


@dataclass(frozen=True)
class Stopped:
    """Why :func:`carry_out` stopped, what is left to remove, and whether Scout is still held by the pause."""

    why: str
    left: list[str]
    paused: bool


@dataclass
class Plan:
    vaults: list[Path] = field(default_factory=list)
    first: list[str] = field(default_factory=list)  # what must happen before anything is removed
    steps: list[Step] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)
    by_hand: list[str] = field(default_factory=list)
    jobs: int = 0  # how many of the first steps stop jobs
    before: Callable[[], None] = lambda: None
    after_jobs: Callable[[], None] = lambda: None


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    """``argv``'s result. A program that is missing or hangs is a failed one (127), never an exception."""
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=_COMMAND_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(argv, 127, "", f"{type(exc).__name__}: {exc}")


def _said(proc: subprocess.CompletedProcess[str]) -> str:
    return (proc.stderr or proc.stdout or "").strip() or f"exit {proc.returncode}"


def _tilde(path: Path, home: Path) -> str:
    try:
        return f"~/{path.relative_to(home)}"
    except ValueError:
        return str(path)


def _is_vault(path: Path) -> bool:
    return (path / "scout-config.yaml").is_file() and (path / ".scout-state").is_dir()


# ----- what must never be deleted -----------------------------------------


def _walk(folder: Path) -> Iterator[tuple[str, list[str], list[str]]]:
    """``os.walk``, but a folder that can't be read is an error: what it holds isn't known."""

    def unreadable(exc: OSError) -> None:
        raise UninstallError(f"can't look inside {folder} ({type(exc).__name__}), so it was left alone")

    return os.walk(folder, onerror=unreadable)


def _overlaps(real: Path, keep: Iterable[Path]) -> Path | None:
    """The first of ``keep`` that ``real`` is, is inside or has inside it, or None."""
    for path in keep:
        root = Path(os.path.realpath(path))
        if real.is_relative_to(root) or root.is_relative_to(real):
            return path
    return None


def _held_by(folder: Path, keep: Iterable[Path]) -> Path | None:
    """What of the person's would go with ``folder``, or None: one of ``keep`` (the known vaults, their own
    checkout), or any other vault, known by its two marker files anywhere below."""
    real = Path(os.path.realpath(folder))
    if (path := _overlaps(real, keep)) is not None:
        return path
    return next((Path(here) for here, _, _ in _walk(real) if _is_vault(Path(here))), None)


def _working_copies(folder: Path) -> list[Path]:
    """The git working copies in ``folder``: it may be one, and one may hold uncommitted work."""
    if folder.is_symlink() or not folder.is_dir():
        return []
    return [Path(here) for here, dirs, files in _walk(folder) if ".git" in dirs or ".git" in files]


def _around(folder: Path, keep: list[Path]) -> list[Path]:
    """What to delete so that ``folder`` goes and everything in ``keep`` stays: the folder itself when it holds none
    of them, else what lies beside them."""
    if folder.is_symlink():
        return [folder]
    real = Path(os.path.realpath(folder))
    if _overlaps(real, keep) is None:
        return [folder]
    if any(real.is_relative_to(os.path.realpath(path)) for path in keep):
        return []
    return [part for child in sorted(folder.iterdir()) for part in _around(child, keep)]


def _remove_tree(folder: Path, keep: Iterable[Path], *, copies: bool = False) -> None:
    """Delete ``folder``, unless a vault or something in ``keep`` would go with it, or (``copies``) a git working
    copy. A link is unlinked, never followed."""
    if folder.is_symlink():
        folder.unlink()
        return
    if not folder.exists():
        return
    held = _held_by(folder, keep) or next(iter(_working_copies(folder) if copies else []), None)
    if held is not None:
        raise UninstallError(f"{folder} was left alone: {held}, which is yours, would go with it")
    try:
        if folder.is_dir():
            shutil.rmtree(folder)
        else:
            folder.unlink()
    except OSError as exc:
        raise UninstallError(f"couldn't delete {folder}: {exc}") from None


# ----- the scheduled jobs -------------------------------------------------


@dataclass(frozen=True)
class Job:
    label: str
    plist: Path | None
    vault: Path | None = None
    ours: bool = True  # False: named like Scout's, with nothing in it that points at Scout


def _points_at(data: Mapping[str, object], ours: Iterable[Path]) -> bool:
    """Whether a launchd job's program, arguments or environment name one of Scout's own places."""
    env = data.get("EnvironmentVariables")
    env = env if isinstance(env, dict) else {}
    if env.get("SCOUT_DATA_DIR"):
        return True
    args = data.get("ProgramArguments")
    said = [data.get("Program"), *(args if isinstance(args, list) else []), *env.values()]
    places = [re.compile(re.escape(str(p)) + r"(?![\w.-])") for p in ours]
    return any(place.search(text) for text in said if isinstance(text, str) for place in places)


def _launchd_jobs(home: Path, run: Run, places: list[Path]) -> list[Job]:
    agents = home / "Library" / "LaunchAgents"
    jobs: dict[str, Job] = {}
    for plist in [*sorted(agents.glob(JOB_GLOB)), agents / f"{MCP_LABEL}.plist"]:
        if not (plist.is_file() or plist.is_symlink()):
            continue
        try:
            data = plistlib.loads(plist.read_bytes())
        except Exception:  # noqa: BLE001 - a damaged file is judged by its name alone
            data = {}
        data = data if isinstance(data, dict) else {}
        label = data.get("Label")
        env = data.get("EnvironmentVariables")
        vault = env.get("SCOUT_DATA_DIR") if isinstance(env, dict) else None
        label = label if isinstance(label, str) and label else plist.stem
        ours = plist.stem in (*JOB_LABELS, MCP_LABEL) or _points_at(data, places)
        jobs[label] = Job(label, plist, Path(vault) if isinstance(vault, str) and vault else None, ours)
    for label in JOB_LABELS:  # loaded, though its file is gone
        if label not in jobs and _loaded(label, run):
            jobs[label] = Job(label, None)
    return list(jobs.values())


def _loaded(label: str, run: Run) -> bool:
    return run(["launchctl", "print", f"gui/{os.getuid()}/{label}"]).returncode == 0


def _stop_launchd_job(job: Job, run: Run, sleep: Callable[[float], None]) -> None:
    said = ""
    if _loaded(job.label, run):
        said = _said(run(["launchctl", "bootout", f"gui/{os.getuid()}/{job.label}"]))
        for _ in range(_GONE_TRIES):  # launchd lets a job's process end first
            if not _loaded(job.label, run):
                break
            sleep(0.5)
        else:
            raise UninstallError(f"launchd still has the job {job.label} ({said})")
    if job.plist is not None:
        job.plist.unlink(missing_ok=True)


def _cron_block() -> tuple[bool, Path | None, list[str]]:
    """Whether the crontab has Scout's block, the vault the block names, and the lines outside it."""
    if shutil.which("crontab") is None:
        return False, None, []
    inside, found, vault = False, False, None
    outside = []
    for line in install_cron._list_crontab().splitlines():
        if line.strip() == install_cron.BLOCK_OPEN:
            inside = found = True
        elif line.strip() == install_cron.BLOCK_CLOSE:
            inside = False
        elif not inside:
            outside.append(line)
        elif line.startswith("SCOUT_DATA_DIR="):
            vault = Path(line.partition("=")[2].strip())
    return found, vault, outside


def _strays(lines: Iterable[str], home: Path, vaults: Iterable[Path]) -> str | None:
    """What to say about crontab lines outside Scout's block that run Scout, or None. Without the engine each would
    fail every time it is due, and they aren't Scout's to delete: someone wrote or edited them."""
    places = [str(home / ".local" / "share" / "scout"), *(f"{v}/{d}" for v in vaults for d in ("scripts/", "run-"))]
    found = [
        line.strip()
        for line in lines
        if not re.match(r"\s*(#|\w+\s*=)", line)
        and (re.search(r"\bscoutctl\b", line) or any(place in line for place in places))
    ]
    if not found:
        return None
    return f"your crontab has lines of its own that run Scout. Remove them with `crontab -e`: {'; '.join(found)}"


def _remove_cron_block(home: Path, vaults: Iterable[Path]) -> None:
    try:
        install_cron.uninstall_cron(home=home)
        left, _, outside = _cron_block()
    except install_cron.CrontabApplyError as exc:
        raise UninstallError(f"couldn't change your crontab: {exc}") from None
    if left:
        raise UninstallError(
            f"your crontab still has Scout's block, maybe because its last line ({install_cron.BLOCK_CLOSE}) is "
            "missing. Remove the block with `crontab -e`"
        )
    # A block without its last line can lose its first and leave lines that someone had edited.
    if strays := _strays(outside, home, vaults):
        raise UninstallError(strays)


# ----- the vault's commit check -------------------------------------------


def _commit_check(vault: Path) -> Path | None:
    """Scout's own pre-commit hook in the vault's repository, or None (someone else's hook is not Scout's)."""
    try:
        file = commit_hook.hooks_dir(vault) / "pre-commit"
        return file if commit_hook.MARKER in file.read_text(encoding="utf-8", errors="replace") else None
    except Exception:  # noqa: BLE001 - no repository, no git, no hook: nothing of Scout's to remove
        return None


# ----- Claude Code's plugin -----------------------------------------------


def _claude(home: Path) -> str | None:
    found = shutil.which("claude")
    beside = home / ".local" / "bin" / "claude"
    return found or (str(beside) if os.access(beside, os.X_OK) else None)


def _claude_folder(home: Path, env: Mapping[str, str]) -> Path:
    given = env.get("CLAUDE_CONFIG_DIR")
    return Path(given) if given and os.path.isabs(given) else home / ".claude"


def _plugin_registered(claude: str, run: Run) -> bool:
    proc = run([claude, "plugin", "list", "--json"])
    return proc.returncode == 0 and resolve_install_path(proc.stdout) is not None


def _marketplace_added(folder: Path) -> bool:
    try:
        return f'"{MARKETPLACE}"' in (folder / "plugins" / "known_marketplaces.json").read_text(encoding="utf-8")
    except OSError:
        return False


def _remove_plugin(claude: str, folder: Path, run: Run) -> None:
    if _plugin_registered(claude, run):
        proc = run([claude, "plugin", "uninstall", PLUGIN_ID, "--scope", "user"])
        if proc.returncode != 0:
            raise UninstallError(f"`claude plugin uninstall {PLUGIN_ID}` failed: {_said(proc)}")
    if _marketplace_added(folder):
        proc = run([claude, "plugin", "marketplace", "remove", MARKETPLACE])
        if proc.returncode != 0:
            raise UninstallError(f"`claude plugin marketplace remove {MARKETPLACE}` failed: {_said(proc)}")


# ----- the plan -----------------------------------------------------------


def _vaults(home: Path, named: Iterable[Path | None]) -> list[Path]:
    """Every Scout folder this computer's Scout points at, once each."""
    pointer = engine_pointer.read_pointer(home=home)
    found: dict[str, Path] = {}
    for vault in [paths.data_dir(), Path(pointer.vault) if pointer and pointer.vault else None, *named]:
        if vault is not None and vault.is_dir():
            found.setdefault(os.path.realpath(vault), vault)
    return list(found.values())


def _going(vaults: Iterable[Path], env: Mapping[str, str], now: _dt.datetime) -> list[str]:
    """What Scout is doing right now that would lose its engine."""
    out = []
    for vault in vaults:
        state = run_state.run_state(vault, now=now)
        if state.busy:
            out.append(
                f"{state.describe()} in {vault}. Wait for it to finish (`scoutctl pause` keeps another from starting)"
            )
        if lab_runs.live(vault, env):
            out.append(f"a Lab experiment is running in {vault}. Wait for it, or stop it first")
    return out


def plan(
    *,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    system: str | None = None,
    run: Run = _run,
    sleep: Callable[[float], None] = time.sleep,
    now: _dt.datetime | None = None,
) -> Plan:
    """What an uninstall would do here. Changes nothing."""
    home = home or Path.home()
    env = os.environ if env is None else env
    mac = (system or platform.system()) == "Darwin"
    now = now or _dt.datetime.now(_dt.UTC)
    out = Plan()

    pointer = engine_pointer.read_pointer(home=home)
    shim = install_scoutctl_shim.shim_dir(home) / install_scoutctl_shim.SHIM_NAME
    share = home / ".local" / "share" / "scout"
    # Not the vault: a person's own job may well back it up, and it stays anyway.
    places = [share, shim]
    if pointer is not None and pointer.engine_root:
        places.append(Path(pointer.engine_root))
    named = _launchd_jobs(home, run, places) if mac else []
    jobs = [job for job in named if job.ours]
    try:
        cron, cron_vault, outside = (False, None, []) if mac else _cron_block()
    except install_cron.CrontabApplyError as exc:
        cron, cron_vault, outside = False, None, []
        out.first.append(f"your crontab can't be read, so Scout's jobs can't be found: {exc}")
    vaults = out.vaults = _vaults(home, [*(j.vault for j in jobs), cron_vault])
    out.first += _going(vaults, env, now)
    if strays := _strays(outside, home, vaults):
        out.first.append(strays)
    if mac and run(["pgrep", "-x", "Scout"]).returncode == 0:
        out.first.append("Scout.app is open, and would put the engine back. Quit it")

    # A checkout the person works on: never deleted, wherever it is.
    own = [Path(pointer.engine_root)] if pointer is not None and pointer.managed_by == "dev" else []

    def step(what: str, do: Callable[[], None]) -> None:
        out.steps.append(Step(what, do))

    def folder(what: str, where: Path) -> None:
        if where.is_symlink() or where.exists():
            step(f"{what} ({_tilde(where, home)})", lambda: _remove_tree(where, [*vaults, *own]))

    # 1. The jobs.
    for job in jobs:
        step(f"the scheduled job {job.label}", lambda job=job: _stop_launchd_job(job, run, sleep))  # type: ignore[misc]
    if cron:
        step("Scout's lines in your crontab", lambda: _remove_cron_block(home, vaults))

    out.jobs = len(out.steps)

    # 2. Beside your notes, and in your account.
    for vault in vaults:
        if (check := _commit_check(vault)) is not None:
            step(f"Scout's commit check ({_tilde(check, home)})", lambda check=check: check.unlink(missing_ok=True))  # type: ignore[misc]
    store = claude_auth.default_store(home)
    try:
        stored = store.exists()
    except OSError as exc:
        stored = False
        out.by_hand.append(f"Check for a stored Claude token: {exc}. `scoutctl auth clear` removes it, before this.")
    if stored:
        step(f"the Claude token stored for scheduled runs ({store.location})", lambda: _clear_token(store))
    if mac:
        folder("Scout's caches, the Lab's downloaded models too", home / "Library/Caches/Scout")

    # 3. The engine, last: the steps above need it.
    claude_folder = _claude_folder(home, env)
    claude = _claude(home)
    if claude is not None and (_marketplace_added(claude_folder) or _plugin_registered(claude, run)):
        step("the Scout plugin in Claude Code", lambda: _remove_plugin(claude, claude_folder, run))
    elif claude is None and _marketplace_added(claude_folder):
        out.first.append(
            "Claude Code isn't on your PATH, and it still has the Scout plugin, which would fail in every session "
            "without its engine. Put `claude` on your PATH"
        )
    folder("the plugin's files", claude_folder / "plugins" / "cache" / MARKETPLACE)
    state = engine_pointer.state_dir(home)
    if any(state.glob("run-brokers/**/staged/*.git")):
        out.kept.append(
            f"{_tilde(state, home)}: it holds changes to Scout itself that a run made and you haven't sent or "
            "discarded (`scoutctl engine list`)"
        )
        engine_file = engine_pointer.pointer_path(home)
        if engine_file.exists():
            step(
                f"the note of where the engine is ({_tilde(engine_file, home)})",
                lambda: engine_file.unlink(missing_ok=True),
            )
    else:
        folder("Scout's settings and records on this computer", state)
    if _is_our_shim(shim):
        step(f"the scoutctl command ({_tilde(shim, home)})", lambda: shim.unlink(missing_ok=True))
    try:
        copies = _working_copies(share)
        parts = _around(share, [*vaults, *own, *copies]) if share.is_symlink() or share.exists() else []
    except (UninstallError, OSError) as exc:
        copies, parts = [], []
        out.first.append(f"the engine's folder can't be read: {exc}")
    for part in parts:
        step(f"the engine ({_tilde(part, home)})", lambda part=part: _remove_tree(part, [*vaults, *own], copies=True))  # type: ignore[misc]

    if out.steps:
        out.before = lambda: _hold(vaults, env)
        out.after_jobs = lambda: _end_pauses(vaults)

    # What stays.
    for vault in vaults:
        out.kept.insert(0, f"{_tilde(vault, home)}: every note, its history and your settings in it")
    out.kept += [f"{_tilde(path, home)}: your own checkout of Scout" for path in own]
    out.kept += [
        f"{_tilde(path, home)}: a git working copy, which may hold work of yours"
        for path in copies
        if _overlaps(Path(os.path.realpath(path)), [*vaults, *own]) is None
    ]
    secrets = home / ".scout-secrets"
    if secrets.exists():
        out.kept.append(f"{_tilde(secrets, home)}: keys you gave Scout or that it made for your agents")
    mcp = home / ".scout-mcp"
    if mcp.exists():
        out.kept.append(f"{_tilde(mcp, home)}: the MCP server's tokens, log and inbox copy")

    # What only a person can do.
    for job in named:
        if not job.ours and job.plist is not None:
            out.by_hand.append(
                f"{job.label} is a scheduled job named like Scout's that nothing ties to it. If you set it up for "
                f'Scout: launchctl bootout gui/{os.getuid()}/{job.label}; rm "{job.plist}"'
            )
    if mac:
        for app in (Path("/Applications/Scout.app"), home / "Applications" / "Scout.app"):
            if app.exists():
                out.by_hand.append(f"Drag {app} to the Trash. Opening it again would offer to set Scout up again.")
        if "repeating power events" in run(["pmset", "-g", "sched"]).stdout.lower():
            out.by_hand.append(
                "Your Mac has a repeating wake time. If you set it up for Scout, cancel it: sudo pmset repeat cancel"
            )
    return out


def _is_our_shim(shim: Path) -> bool:
    try:
        return not shim.is_symlink() and install_scoutctl_shim.SHIM_MARKER in shim.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False


def _hold(vaults: Iterable[Path], env: Mapping[str, str]) -> None:
    """Pause every vault, so no run starts between here and the last job's end, then look again for one that did."""
    now = _dt.datetime.now(_dt.UTC)
    held = []
    try:
        for vault in vaults:
            if (vault / ".scout-state").is_dir() and pause.active(vault, now) is None:
                pause.start(vault, now=now, until=None)
                held.append(vault)
        going = _going(vaults, env, _dt.datetime.now(_dt.UTC))
        if going:
            raise UninstallError(going[0])
    except BaseException as exc:  # Ctrl-C too: nothing has been removed, so nothing stays paused
        _end_pauses(held)
        if isinstance(exc, OSError):
            raise UninstallError(f"couldn't pause Scout first: {exc}") from None
        raise


def _end_pauses(vaults: Iterable[Path]) -> None:
    """So a Scout set up on this folder again isn't silently paused. The jobs are gone by now."""
    for vault in vaults:
        try:
            pause.resume(vault, now=_dt.datetime.now(_dt.UTC))
        except OSError as exc:
            raise UninstallError(f"couldn't end the pause in {vault}: {exc}") from None


def _clear_token(store: claude_auth.TokenStore) -> None:
    try:
        claude_auth.clear_token(store)
    except OSError as exc:
        raise UninstallError(f"couldn't remove the stored Claude token: {exc}") from None


def carry_out(todo: Plan, *, say: Callable[[str], None]) -> Stopped | None:
    """Do the steps in order, saying each as it is done. None when all are, else why it stopped and what is left."""
    done, paused = 0, False
    try:
        todo.before()
        paused = True
        for step in todo.steps:
            if paused and done == todo.jobs:
                todo.after_jobs()
                paused = False
            step.do()
            say(f"removed {step.what}")
            done += 1
        if paused:
            todo.after_jobs()
    except (UninstallError, OSError, KeyboardInterrupt) as exc:
        why = "you stopped it" if isinstance(exc, KeyboardInterrupt) else str(exc)
        return Stopped(why=why, left=[s.what for s in todo.steps[done:]], paused=paused)
    return None
