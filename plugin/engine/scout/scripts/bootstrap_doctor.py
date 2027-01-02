"""Read-only health check for the bootstrap pipeline.

Used as pipeline stage 8 (post-install/upgrade smoke) and as a standalone
diagnostic via `scoutctl bootstrap doctor`. Never mutates the vault.
"""

from __future__ import annotations

import json
import os
import platform
import plistlib
import re
import shlex
import stat
import subprocess
import xml.parsers.expat
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path

import yaml

from scout import jsonl_log
from scout.config import config_load_problem
from scout.config_text import read_config_text
from scout.doctor_triage import TriageEntry, WarningMeta
from scout.health import CLI_AUTH_FAILURE_ERE, RunHealth  # noqa: F401  (re-export; test_claude_with_retry pins it)
from scout.plural import count, noun, were
from scout.run_progress import ENGINE_WORD
from scout.schedule import schedule_load_problem
from scout.scripts.brain_merge import BRAIN_KINDS, PROPOSED_DIR, has_conflict_markers, pending_brain_sidecars
from scout.scripts.brain_merge import sidecar_name as sidecar_name_for
from scout.yaml_safe import load_yaml


class Severity(Enum):
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


@dataclass(frozen=True)
class WarningGroup:
    """Several findings of one kind, reported as ONE doctor warning (UI audit R1, #505).

    ``summary`` is that warning's text, verbatim as it appears in ``DoctorReport.warnings``;
    ``items`` names each file it stands for, so a client can show the list behind a
    disclosure instead of one warning per file.
    """

    kind: str  # e.g. "privacy.script-raw-kb-read"
    summary: str
    items: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        return {"kind": self.kind, "summary": self.summary, "count": len(self.items), "items": list(self.items)}


@dataclass(frozen=True)
class DoctorReport:
    severity: Severity
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # Worth knowing, not a health problem: never changes the severity.
    notes: list[str] = field(default_factory=list)
    # Run health (is Scout actually running?) is reported beside install health and
    # never changes `severity` or `exit_code` (D2): an expired login must not fail
    # an upgrade's post-upgrade check. None when the vault is missing or the
    # evaluator crashed.
    run_health: RunHealth | None = None
    # Warnings that stand for many files of one kind; each summary is also in `warnings`.
    warning_groups: list[WarningGroup] = field(default_factory=list)
    # Every warning ranked by risk, with the ones the owner reviewed (UI audit R13, scout.doctor_triage).
    # A reviewed warning is in neither `warnings` nor `warning_groups`, and doesn't count toward `severity`.
    warning_triage: list[TriageEntry] = field(default_factory=list)

    @property
    def exit_code(self) -> int:
        return {Severity.GREEN: 0, Severity.YELLOW: 1, Severity.RED: 2}[self.severity]


# Plugin-owned files an engine before .scout-state/last-rendered/ 3-way merged
# into a blocking sidecar (bootstrap._CAT_MERGE_FILES, which this module can't
# import). Upgrades no longer write one, but one left behind still blocks.
_LEGACY_SIDECAR_FILES = ("knowledge-base/ontology/parser.py",)

_REQUIRED_CAT1_FILES = (
    "scripts/heartbeat.sh",
    "knowledge-base/ontology/parser.py",
    "action-items/render.py",
    "hooks/kb-pre-filter.sh",
)

# macOS TCC-protected directories — launchd-spawned processes cannot read files
# inside these without Full Disk Access granted to the executable.
_MACOS_TCC_PROTECTED_DIRS = ("Documents", "Desktop", "Downloads")


def _git_deleted_in(vault: Path, rel: str) -> str | None:
    """The short SHA of the vault commit that last deleted ``rel``, or None (no git, never deleted)."""
    if not (vault / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(vault), "log", "-1", "--diff-filter=D", "--format=%h", "--", rel],
            capture_output=True,
            text=True,
            check=False,
            timeout=5,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip() or None


def _check_vault_history(*, vault: Path) -> list[str]:
    """The vault is no git repo: runs can't save what they write, and there is no history to undo from.

    Setup makes the repo (``bootstrap._stage_git_init``) but goes on without git, so this is where a
    vault made on a host with no git says so. A warning, not an error: an error would hold every
    self-update of a vault that has run like this for a while.
    """
    if (vault / ".git").exists():
        return []
    return [
        "the Scout folder keeps no history: it isn't a git repository, most likely because git was missing when it "
        "was set up. Runs can't save their changes, and nothing can be undone. Install git (on a Mac: "
        "xcode-select --install), then run `/scout-update` (or `scoutctl bootstrap upgrade`), which starts the history"
    ]


def _missing_brain_warning(vault: Path, name: str) -> str:
    """A live brain file is missing. Upgrades write it from the assembly, so say so, and say
    when the vault's git history shows someone deleted it (a deletion doesn't switch a run off)."""
    fix = "`/scout-update` (or `scoutctl bootstrap upgrade`) installs it"
    sha = _git_deleted_in(vault, name)
    if sha is None:
        return f"brain file missing: {name} — runs that use it go without their instructions; {fix}"
    return (
        f"brain file missing: {name} — deleted in vault commit {sha}. Deleting a brain file doesn't switch its "
        f"run off, the run goes without its instructions; turn the run off in `.scout-state/schedule.yaml` "
        f"(Telegram replies: `.scout-state/triggers.yaml`) instead. {fix} again"
    )


def _check_macos_plist_scoutctl_bin(*, home: Path, vault: Path | None = None) -> tuple[list[str], list[str]]:
    """Inspect the installed schedule-tick plist's scoutctl path.

    Reports as error if the file doesn't exist or isn't executable. Reports
    as error if the resolved path falls under a macOS TCC-protected directory
    (launchd cannot read those without Full Disk Access). Returns empty if
    the plist isn't installed — that case is already covered by the
    launchctl-list check upstream.
    """
    errors: list[str] = []
    warnings: list[str] = []
    plist_path = home / "Library" / "LaunchAgents" / "com.scout.schedule-tick.plist"
    if not plist_path.exists():
        return errors, warnings
    try:
        with plist_path.open("rb") as f:
            data = plistlib.load(f)
    except (plistlib.InvalidFileException, xml.parsers.expat.ExpatError, ValueError, OSError) as e:
        # launchd's parser is laxer than plistlib, so the job may still run. A
        # common cause is a plist from before #221 with a `--` path in its XML
        # comment (#249); reinstalling writes one without it.
        # install-plist takes its vault from SCOUT_DATA_DIR (else ~/Scout), so the
        # fix names the vault being checked; the app runs the doctor with it set.
        env = f"SCOUT_DATA_DIR={shlex.quote(str(vault))} " if vault is not None else ""
        warnings.append(
            f"could not parse {plist_path.name}: {e}. "
            f"Fix: {env}scoutctl schedule install-plist --force (rewrites it from the current template)"
        )
        return errors, warnings
    args = data.get("ProgramArguments") or []
    if not args:
        warnings.append(f"{plist_path.name}: ProgramArguments empty")
        return errors, warnings
    scoutctl_bin = Path(args[0])
    fix_hint = (
        "Fix: scoutctl schedule install-plist --force (re-derives the canonical path from the loaded plugin's venv)"
    )
    if not scoutctl_bin.exists():
        errors.append(f"plist references non-existent scoutctl: {scoutctl_bin}. {fix_hint}")
        return errors, warnings
    if not os.access(scoutctl_bin, os.X_OK):
        errors.append(f"plist references non-executable scoutctl: {scoutctl_bin}. {fix_hint}")
        return errors, warnings
    # TCC dir check: macOS sandbox blocks launchd-spawned processes from reading
    # files in protected dirs. We compare RESOLVED paths so a symlinked plugin
    # that lands in ~/Documents is still caught.
    resolved = scoutctl_bin.resolve()
    home_resolved = home.resolve()
    for protected in _MACOS_TCC_PROTECTED_DIRS:
        protected_path = home_resolved / protected
        try:
            resolved.relative_to(protected_path)
        except ValueError:
            continue
        errors.append(
            f"scoutctl resolves into ~/{protected} ({resolved}). macOS TCC blocks "
            f"launchd from reading this directory without Full Disk Access. Move the "
            f"plugin out of ~/{protected}, then re-install: "
            f"scoutctl schedule install-plist --force"
        )
        break
    return errors, warnings


def _check_linux_cron_scoutctl_bin() -> tuple[list[str], list[str]]:
    """Inspect the Linux scout-managed cron block for the scoutctl path."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        proc = subprocess.run(["crontab", "-l"], capture_output=True, text=True, check=False, timeout=5)
    except (subprocess.SubprocessError, FileNotFoundError):
        return errors, warnings
    if proc.returncode != 0:
        return errors, warnings
    in_block = False
    scoutctl_bin: Path | None = None
    for line in proc.stdout.splitlines():
        stripped = line.strip()
        if stripped == "# >>> scout-managed >>>":
            in_block = True
            continue
        if stripped == "# <<< scout-managed <<<":
            break
        if not in_block:
            continue
        if "scoutctl schedule tick" not in line:
            continue
        # Standard cron line: 5 time fields + command. Token at index 5 is the
        # executable path (assumes no whitespace in the path — same assumption
        # baked into install_cron's template). Defensive sanity check: the
        # token must look like a scoutctl path. If the user hand-edited the
        # managed block to use `@daily` shorthand (1 cron token instead of 5)
        # or otherwise broke the layout, parts[5] would point at the wrong
        # token — better to bail than to falsely accuse a different binary.
        parts = line.split()
        if len(parts) >= 6 and parts[5].endswith("/scoutctl"):
            scoutctl_bin = Path(parts[5])
        break
    if scoutctl_bin is None:
        return errors, warnings
    fix_hint = "Fix: scoutctl schedule install-cron (re-derives the canonical path from the loaded plugin's venv)"
    if not scoutctl_bin.exists():
        errors.append(f"crontab references non-existent scoutctl: {scoutctl_bin}. {fix_hint}")
    elif not os.access(scoutctl_bin, os.X_OK):
        errors.append(f"crontab references non-executable scoutctl: {scoutctl_bin}. {fix_hint}")
    return errors, warnings


def _check_launchd_jobs() -> tuple[list[str], list[str]]:
    """macOS: both scout LaunchAgents are loaded."""
    try:
        proc = subprocess.run(["launchctl", "list"], capture_output=True, text=True, check=False, timeout=5)
    except (subprocess.SubprocessError, OSError):
        # OSError: not found, or refused to start (PermissionError inside a scheduled run's write sandbox, which
        # denies executing launchctl, spec 2026-11-15 §3).
        return [], ["launchctl unavailable — skipped job registration check"]
    if proc.returncode != 0:
        # Not "no jobs": `launchctl list` itself was refused (inside a scheduled run's write sandbox, which denies
        # launchd job creation, spec 2026-11-15) or failed. Saying the jobs are missing would be a false alarm.
        return [], [f"launchctl list failed (exit {proc.returncode}) — skipped job registration check"]
    errors = [
        f"launchd: {label} not registered"
        for label in ("com.scout.schedule-tick", "com.scout.heartbeat")
        if label not in proc.stdout
    ]
    return errors, []


def _check_cron_jobs(*, home: Path, vault: Path) -> tuple[list[str], list[str]]:
    """Linux: the scout-managed crontab block runs the tick and the heartbeat for this vault.

    The block is the one `scoutctl schedule install-cron` writes
    (defaults/cron-managed-block.tmpl). Lines outside its markers don't count.
    A block without a SCOUT_DATA_DIR line (written before #271) runs ~/Scout.
    """
    try:
        proc = subprocess.run(
            ["crontab", "-l"],
            capture_output=True,
            text=True,
            errors="replace",
            check=False,
            timeout=5,
            env={**os.environ, "LC_ALL": "C"},  # the "no crontab" message is matched in English
        )
    except (subprocess.SubprocessError, OSError):
        return [], ["crontab unavailable — skipped job registration check"]
    from scout.scripts.install_cron import has_no_crontab

    message = " ".join((proc.stderr or proc.stdout or "").split())
    if proc.returncode != 0 and not has_no_crontab(message):
        # Not "no jobs": the table couldn't be read, and installing again would be refused for the same reason.
        return [], [
            f"crontab -l failed (exit {proc.returncode}: {message or 'no output'}) — skipped job registration check"
        ]
    block: list[str] = []
    in_block = False
    for line in proc.stdout.splitlines() if proc.returncode == 0 else []:
        stripped = line.strip()
        if stripped == "# >>> scout-managed >>>":
            in_block = True
        elif stripped == "# <<< scout-managed <<<":
            break
        elif in_block:
            block.append(stripped)
    fix = f"Fix: SCOUT_DATA_DIR={shlex.quote(str(vault))} scoutctl schedule install-cron"
    errors: list[str] = []
    jobs = [line for line in block if line and not line.startswith("#")]
    if not any(" schedule tick" in line for line in jobs):
        errors.append(f"cron: scout schedule tick not installed. {fix}")
    if not any("heartbeat.sh" in line for line in jobs):
        errors.append(f"cron: scout heartbeat not installed. {fix}")
    if errors:
        return errors, []
    data_dirs = [line.split("=", 1)[1] for line in block if line.startswith("SCOUT_DATA_DIR=")]
    from scout.paths import default_vault  # the one ~/Scout fallback (#946)

    scheduled = Path(data_dirs[-1]) if data_dirs else default_vault(home)
    if scheduled.resolve() != vault.resolve():
        errors.append(f"cron: the scout jobs run the vault at {scheduled}, not {vault}. {fix}")
    return errors, _check_cron_service()


def _check_cron_service() -> list[str]:
    """Linux: the jobs are in the crontab, but nothing here reads it. Usual in WSL without systemd."""
    from scout import linux_host
    from scout.sandbox.backend import in_linux_view

    # A sandboxed run has a process list of its own, with no cron in it.
    if in_linux_view() or linux_host.cron_running() is not False:
        return []
    hint = " (in WSL, systemd must be on: docs/windows-wsl.md)" if linux_host.in_wsl() else ""
    return [
        "cron: the scout jobs are installed, but the cron service isn't running, so no scheduled run will start. "
        f"Start it: `sudo systemctl enable --now cron` (`crond` on Fedora and Arch){hint}"
    ]


def _check_windows_drive(*, vault: Path) -> list[str]:
    """WSL: a vault on a Windows drive has no file permissions, and is slow."""
    from scout import linux_host

    if not linux_host.on_windows_drive(vault):
        return []
    return [
        f"the vault is on a Windows drive ({vault}): file permissions don't hold there, the Linux sandbox can't "
        "protect runs there, and it is slow. Keep it on the Linux disk, for example ~/Scout; Windows programs can "
        "open that folder under \\\\wsl.localhost"
    ]


def _check_scheduled_jobs(*, home: Path, vault: Path) -> tuple[list[str], list[str]]:
    """Dispatch to the platform's scheduler: launchd on macOS, cron on Linux, none elsewhere."""
    system = platform.system()
    if system == "Darwin":
        return _check_launchd_jobs()
    if system == "Linux":
        return _check_cron_jobs(home=home, vault=vault)
    return [], []


def _check_scheduler_bin_path(*, home: Path, vault: Path | None = None) -> tuple[list[str], list[str]]:
    """Dispatch to the platform-specific scoutctl-bin-path check."""
    system = platform.system()
    if system == "Darwin":
        return _check_macos_plist_scoutctl_bin(home=home, vault=vault)
    if system == "Linux":
        return _check_linux_cron_scoutctl_bin()
    return [], []


def _check_scoutctl_shim(*, home: Path) -> tuple[list[str], list[str]]:
    """Warn (never error) if the managed scoutctl shim is dangling.

    The SKILL.md-driven session relies on the ~/.local/bin shim to resolve
    bare `scoutctl` (#99). The realistic post-install failure is a shim left
    pointing at a plugin venv that a later update removed. We flag only that
    dangling case — deterministically, from the shim's own contents — rather
    than guessing reachability from the ambient PATH (which differs between
    the doctor process and the session, and would make the result
    environment-dependent). A missing shim isn't flagged: install and upgrade
    always (re)write it, so absence resolves itself on the next run.
    """
    from scout.scripts.install_scoutctl_shim import SHIM_MARKER

    warnings: list[str] = []
    shim = home / ".local" / "bin" / "scoutctl"
    if not shim.is_file():
        return [], []
    try:
        body = shim.read_text(encoding="utf-8")
    except OSError:
        return [], []
    if SHIM_MARKER in body:
        m = re.search(r'exec "([^"]+)"', body)
        if m and not Path(m.group(1)).exists():
            warnings.append(
                f"scoutctl shim at {shim} points at a missing target ({m.group(1)}) — "
                f"re-run `scoutctl bootstrap upgrade`."
            )
    return [], warnings


def _same_path(a: Path, b: Path) -> bool:
    try:
        return a.expanduser().resolve() == b.expanduser().resolve()
    except (OSError, RuntimeError):
        return a == b


def _shim_target(home: Path) -> Path | None:
    """What our ``~/.local/bin/scoutctl`` shim execs, or None.

    Only the shim bootstrap writes (it carries SHIM_MARKER) counts: a symlink or
    a foreign file there is the user's, bootstrap never rewrites it, so a
    warning about it could not be cleared by re-running bootstrap.
    """
    from scout.scripts.install_scoutctl_shim import SHIM_MARKER

    shim = home / ".local" / "bin" / "scoutctl"
    if shim.is_symlink() or not shim.is_file():
        return None
    try:
        body = shim.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    m = re.search(r'exec "([^"]+)"', body) if SHIM_MARKER in body else None
    return Path(m.group(1)) if m else None


def _check_engine_pointer(*, home: Path, vault: Path | None = None) -> tuple[list[str], list[str]]:
    """Warn (never error) when the engine pointer disagrees with reality.

    The pointer (~/.local/state/scout/engine.json) is how Scout.app and the
    docs find the engine, whose venv may live outside the plugin tree (#244).
    Bootstrap rewrites it together with the schedule-tick plist and the
    ``~/.local/bin/scoutctl`` shim (a ``--no-jobs`` run writes none of them),
    so any disagreement means they came from different engines or vaults —
    exactly the drift the pointer exists to make visible (#271). A missing
    pointer is not flagged (pre-pointer engines; the next bootstrap writes it).
    """
    from scout.scripts.engine_pointer import read_pointer

    pointer = read_pointer(home=home)
    if pointer is None:
        return [], []
    warnings: list[str] = []
    fix = "re-run `scoutctl bootstrap upgrade` so both track one engine"
    if not Path(pointer.scoutctl).exists():
        warnings.append(
            f"engine pointer names a missing scoutctl ({pointer.scoutctl}) — re-run `scoutctl bootstrap upgrade`."
        )
    shim_target = _shim_target(home)
    if shim_target is not None and not _same_path(shim_target, Path(pointer.scoutctl)):
        warnings.append(
            f"~/.local/bin/scoutctl runs {shim_target} but the engine pointer names {pointer.scoutctl} — {fix}."
        )
    pointer_vault = Path(pointer.vault) if pointer.vault else None
    if pointer_vault is not None and vault is not None and not _same_path(pointer_vault, vault):
        warnings.append(
            f"engine pointer is for {pointer_vault}, not the vault checked here ({vault}) — Scout.app follows "
            f"the pointer; run `scoutctl bootstrap upgrade` against the vault you use."
        )
    plist_path = home / "Library" / "LaunchAgents" / "com.scout.schedule-tick.plist"
    # Linux has no launchd: a plist there is left over from an upgrade that took the computer for a Mac.
    if platform.system() != "Linux" and plist_path.exists():
        try:
            with plist_path.open("rb") as f:
                data = plistlib.load(f)
        except (plistlib.InvalidFileException, xml.parsers.expat.ExpatError, ValueError, OSError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        args = data.get("ProgramArguments") or []
        if args and args[0] != pointer.scoutctl:
            warnings.append(
                f"engine pointer ({pointer.scoutctl}) and {plist_path.name} ({args[0]}) name different "
                f"scoutctl binaries — {fix}."
            )
        env = data.get("EnvironmentVariables")
        data_dir = env.get("SCOUT_DATA_DIR") if isinstance(env, dict) else None
        if pointer_vault is not None and isinstance(data_dir, str) and not _same_path(Path(data_dir), pointer_vault):
            warnings.append(
                f"{plist_path.name} runs the vault {data_dir} (SCOUT_DATA_DIR) but the engine pointer is for "
                f"{pointer_vault} — {fix}."
            )
    return [], warnings


_CLAUDE_BIN_LINE = re.compile(r'^CLAUDE_BIN="([^"]*)"\s*$', re.MULTILINE)


def _check_runner_claude_bin(*, vault: Path) -> tuple[list[str], list[str]]:
    """The rendered run-scout.sh must point CLAUDE_BIN at an executable claude.

    A dead path (e.g. the old /usr/local/bin/claude default on a machine using the
    native ~/.local/bin installer) makes every scheduled run fail before Claude
    starts, and nothing else surfaces it.
    """
    runner = vault / "run-scout.sh"
    if not runner.exists():
        return [], []  # missing runner is reported by the cat-1 file check
    match = _CLAUDE_BIN_LINE.search(runner.read_text(encoding="utf-8", errors="replace"))
    if match is None:
        return [], []
    claude_bin = match.group(1)
    if not claude_bin or not os.access(claude_bin, os.X_OK):
        return [
            f"run-scout.sh: CLAUDE_BIN={claude_bin or '(empty)'} is not an executable claude CLI — "
            "every scheduled run will fail. Fix: in scout-config.yaml set connectors.inputs.claude_bin "
            'to the output of `command -v claude` (or to "" to auto-detect), then run /scout-update.'
        ], []
    return [], []


_YEAR_RE = re.compile(r"\d{4}")


def _check_scout_tz(*, vault: Path) -> list[str]:
    """The brain dates through ``scripts/scout-tz.sh date '+FORMAT'``; an older copy prints the zone name for it.

    That exits 0, so every weekday and filename date a run writes would come out as a zone name and nothing would
    say so. An upgrade that kept an edited copy, or a vault restored from an old backup, leaves one.
    """
    script = vault / "scripts" / "scout-tz.sh"
    if not script.is_file():
        return []  # a missing script is reported by the cat-1 file check
    env = {**os.environ, "SCOUT_DATA_DIR": str(vault)}
    try:
        out = subprocess.run(
            ["bash", str(script), "date", "+%Y"],
            capture_output=True, text=True, timeout=10, env=env, stdin=subprocess.DEVNULL, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as e:
        return [f"scripts/scout-tz.sh date +%Y could not run ({e}): runs can't date anything in your timezone."]
    printed = out.stdout.strip()
    if out.returncode == 0 and _YEAR_RE.fullmatch(printed):
        return []
    shown = printed[:40] or f"nothing, exit {out.returncode}"
    return [
        f"scripts/scout-tz.sh date +%Y printed {shown!r}, not a year: it is older than this plugin or edited, so "
        "the dates and weekdays runs write come out wrong. Run /scout-update (`scoutctl bootstrap drift` shows a "
        "kept edit)."
    ]


_UNDO_TMP_FOLDERS = ("", "scripts", "docs/wishlist", "knowledge-base")  # "" is the vault root (not recursive)
_UNDO_TMP_STALE = timedelta(minutes=10)
_UNDO_TMP_SHOWN = 5


def _check_undo_leftovers(*, vault: Path, now: datetime | None = None) -> list[str]:
    """Warn about ``.<name>.<hex>.scout-undo`` files a crashed undo left beside their targets.

    The undo write path stages one next to each file it replaces and removes it on success, so one older than
    ten minutes is a crash's leftover. The name test matches ``scout.changes.actions._sweep``. Read-only: it
    never deletes, never follows a link, and an unreadable entry is skipped.
    """
    cutoff = (now or datetime.now(UTC)).timestamp() - _UNDO_TMP_STALE.total_seconds()
    found: set[str] = set()

    def visit(folder: Path, *, recurse: bool) -> None:
        try:
            entries = list(os.scandir(folder))
        except OSError:
            return
        for entry in entries:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISDIR(st.st_mode):
                if recurse:
                    visit(Path(entry.path), recurse=True)
            elif stat.S_ISREG(st.st_mode):
                name = entry.name
                if name.startswith(".") and name.endswith(".scout-undo") and st.st_mtime < cutoff:
                    found.add(Path(entry.path).relative_to(vault).as_posix())

    for rel in _UNDO_TMP_FOLDERS:
        visit(vault / rel if rel else vault, recurse=rel in ("knowledge-base",))
    if not found:
        return []
    paths = sorted(found)
    shown = ", ".join(paths[:_UNDO_TMP_SHOWN]) + (", ..." if len(paths) > _UNDO_TMP_SHOWN else "")
    return [
        f"{len(paths)} leftover undo temp file{'' if len(paths) == 1 else 's'} from an interrupted undo: {shown}. "
        "Nothing reads them; delete them."
    ]


def _scheduled_runtimes(*, vault: Path) -> tuple[dict[str, list[str]], list[str], list[str]]:
    """The agent runtimes the schedule uses, each with its slot keys, plus warnings and notes (spec 2026-11-13 §8.9).

    A slot runs on its own ``agent_runtime:``, else ``agent_runtimes.default``, else ``claude-code``
    (``scout.agent_runtimes.resolve``). ``SCOUT_AGENT_RUNTIME`` in this shell is left out: scheduled runs
    don't inherit it. Claude Code comes first. When the schedule or the config can't be resolved, the answer
    is Claude Code alone, so the doctor checks what it checked before the loop. A ConfigError (an unknown
    ``agent_runtime:`` or ``agent_runtimes.default``, or a schedule the engine rejects) is a warning: the
    same load refuses the run. A schedule the engine rejects is an error of its own too. Any other failure is a note.
    """
    from scout.agent_runtimes import registry
    from scout.agent_runtimes.resolve import default_runtime, slot_runtimes
    from scout.errors import ConfigError

    try:
        fallback = default_runtime(vault).runtime
        used: dict[str, list[str]] = {}
        for key, runtime in sorted(slot_runtimes(vault).items()):
            used.setdefault(runtime or fallback, []).append(key)
    except ConfigError as e:
        return (
            {registry.BUILTIN_DEFAULT: []},
            [
                f"scheduled runs can't resolve their agent runtime ({e}); a run that loads this refuses to start. "
                "Fix the schedule or scout-config.yaml, then re-check with `scoutctl agent-runtime show`. "
                "Until then the doctor checked Claude Code only"
            ],
            [],
        )
    except Exception as e:  # noqa: BLE001 - a doctor check never breaks the doctor
        return (
            {registry.BUILTIN_DEFAULT: []},
            [],
            [f"could not read which agent runtimes the schedule uses ({e}); checked Claude Code only"],
        )
    if not used:
        return {fallback: []}, [], []
    order = sorted(used, key=lambda rid: (rid != registry.BUILTIN_DEFAULT, rid))
    return {rid: used[rid] for rid in order}, [], []


def _slot_list(slots: list[str]) -> str:
    return ", ".join(repr(s) for s in slots) if slots else "(none)"


def _check_runtime_bin(*, runtime: str, slots: list[str]) -> tuple[list[str], list[str]]:
    """A non-Claude runtime's CLI must be installed where scheduled runs look: (errors, warnings).

    Claude Code's check is ``_check_runner_claude_bin``, which reads the runner's ``CLAUDE_BIN``.
    Without the CLI, ``scoutctl agent-runtime check`` refuses each run (``version_unverified``).
    """
    from scout.agent_runtimes import registry

    adapter = registry.get(runtime)
    name = adapter.display_name
    fix = f"`scoutctl agent-runtime check --slot {slots[0]}`" if slots else "`scoutctl agent-runtime show`"
    try:
        found = adapter.locate(None)
        version = adapter.version(found) if found is not None else None
    except Exception as e:  # noqa: BLE001 - a doctor check never breaks the doctor
        return [], [f"could not look for the {name} CLI ({runtime}): {e}"]
    if found is None:
        return [
            f"{name} ({runtime}) isn't installed, or isn't on the PATH scheduled runs see — the runs of "
            f"{noun(len(slots), 'slot')} {_slot_list(slots)} on it are skipped. Fix: install it, then re-check "
            f"with {fix}."
        ], []
    if version is None:
        return [], [
            f"{name} ({runtime}) at {found}: can't read its version, so the runs of "
            f"{noun(len(slots), 'slot')} {_slot_list(slots)} on it are skipped. Re-check with {fix}."
        ]
    return [], []


def _check_runtime_auth(*, runtime: str, slots: list[str]) -> tuple[list[str], list[str]]:
    """How a non-Claude runtime signs in for scheduled runs: (warnings, notes).

    Claude Code's is ``_check_claude_auth``.
    """
    from scout.agent_runtimes import registry

    adapter = registry.get(runtime)
    name = adapter.display_name
    binary = adapter.locate(None)
    if binary is None:
        return [], []  # _check_runtime_bin reported it
    from scout.agent_runtimes import auth_cache, run_home

    # The doctor checks for real once the record is stale and records the answer, which health and the runners'
    # check read (#904 review). Not on every run: the app runs the doctor every 10 minutes (#904 re-review, N2).
    auth = auth_cache.status(adapter, binary)

    if auth.signed_in is False and (how := run_home.SIGN_IN.get(runtime)):
        # Each run gets its own HOME, cloned from a template the owner signs in once (#889).
        return [
            f"{name} runs each scheduled run in a HOME of its own, cloned from Scout's template, and that template "
            f"isn't signed in ({auth.detail}); the runs of {noun(len(slots), 'slot')} {_slot_list(slots)} on it are "
            f"refused until it is. Signing in to your own {name} doesn't reach it. Fix: {how}."
        ], []
    if auth.signed_in is False and run_home.uses_run_home(runtime):
        # Each run gets its own HOME (findings §7.4.5): signing in to the owner's own CLI doesn't reach a run.
        return [
            f"{name} runs each scheduled run in a HOME of its own, cloned from a template that isn't signed in "
            f"({auth.detail}); the runs of {noun(len(slots), 'slot')} {_slot_list(slots)} on it are refused until it "
            f"is. Signing in to your own {name} doesn't reach it. Fix: scoutctl agent-runtime signin {runtime}"
        ], []
    if auth.signed_in is False:
        return [
            f"{name} isn't signed in for scheduled runs ({auth.mode}: {auth.detail}); the runs of "
            f"{noun(len(slots), 'slot')} {_slot_list(slots)} on it fail until it is. Sign in to {name}, then "
            "start one of them to check."
        ], []
    notes = [f"{name} signs in by {auth.mode} ({auth.detail})"]
    if auth.signed_in is None:
        notes = [f"{name} signs in by {auth.mode} ({auth.detail}); only a run can tell whether that still works"]
    if run_home.uses_run_home(runtime):
        notes.append(_RUN_HOME_TOKEN_RISK.format(name=name))
    return [], notes


# Plan 2C.5 (the owner's decision): the residual risk of a sign-in each run's HOME carries, said where the owner
# looks. Never the account or the token.
_RUN_HOME_TOKEN_RISK = (
    "Each {name} run gets its own copy of your {name} sign-in, because {name} needs it to work. Scout blocks the "
    "usual ways a run could read or copy that file, but a run that sets out to can still get at its own copy, for "
    "example with a program that builds the file's name from pieces. That is the risk you accepted for {name} runs"
)


def _check_runtime_modes(*, vault: Path, runtime: str, slots: list[str]) -> list[str]:
    """A slot on a runtime that isn't Anthropic's whose runs read claude.ai connectors, or whose kind can't be told:
    each of its runs is refused (``mode_needs_connectors``). One warning per slot, worded as the refusal is."""
    from scout.agent_runtimes import check, consent, limits, registry

    adapter = registry.get(runtime)
    if adapter.provider == consent.ALWAYS:
        return []
    warnings = []
    for slot in slots:
        kind = limits.proven_kind(vault, slot)
        if kind not in limits.CONNECTOR_FREE_KINDS:
            warnings.append(f"{check.needs_connectors(adapter, slot, kind)}; until then its runs are skipped.")
    return warnings


def _in_run() -> bool:
    """Whether this doctor runs inside a scheduled run's sandbox (the runner exports its status)."""
    import os

    return os.environ.get("SCOUT_SANDBOX_STATUS") == "enforced"


def _uses_run_home(runtime: str) -> bool:
    from scout.agent_runtimes import run_home

    return run_home.uses_run_home(runtime)


def _check_runtime_install(*, runtime: str, slots: list[str]) -> list[str]:
    """For a runtime whose runs start in a clone of its template (``run_home``): how that template differs from
    what ``scoutctl agent-runtime install`` writes (plan 2C.4). Each run on it is refused until it doesn't (check
    rule 4b, and the first start)."""
    from scout.agent_runtimes import install, registry, run_home

    if not run_home.uses_run_home(runtime) or runtime not in install.INSTALLABLE:
        return []
    report = install.install(runtime, binary=None, check=True)
    if not report.drift:
        return []
    name = registry.get(runtime).display_name
    return [
        f"{name}'s run template isn't as Scout writes it ({report.drift[0]}), so the runs of "
        f"{noun(len(slots), 'slot')} {_slot_list(slots)} on it are refused. Fix: scoutctl agent-runtime install "
        f"{runtime}"
    ]


MAX_PLUGIN_FOLDER_LINES = 5


def _check_run_sandbox(*, vault: Path, home: Path | None = None) -> tuple[list[str], list[str]]:
    """Whether the next scheduled run would run in the write sandbox (spec 2026-11-15 §8): (warnings, notes).

    Builds and self-tests the profile (one short sandbox-exec), never starts claude. Inside a sandboxed run
    the self-test can't nest, so the runner's own status is reported instead. The switch is judged as the
    scheduler sees it: ``SCOUT_RUN_SANDBOX`` in this shell is left out (scheduled runs don't inherit it), and
    whether the last run had it off, and from where, comes from that run's run-outcome row.
    """
    import os

    from scout import health
    from scout.sandbox import launch

    if os.environ.get("SCOUT_SANDBOX_STATUS") == "enforced":
        return [], ["run sandbox: enforced (this session runs inside it)"]
    warnings: list[str] = []
    notes: list[str] = []
    shell_switch = os.environ.get(launch.ENV_SWITCH, "").strip()
    env = {k: v for k, v in os.environ.items() if k != launch.ENV_SWITCH}
    if home is not None:
        env["HOME"] = str(home)
    status = "unknown"
    if shell_switch.lower() in launch.OFF_VALUES:
        # This shell (a test, the eval harness) runs without the sandbox; building and self-testing the profile here
        # says nothing about the scheduler's runs, so only the owner's switch is reported.
        on, source = launch.switch(env)
        status = "on" if on else "off"
        notes.append(
            f"run sandbox: not checked here ({launch.ENV_SWITCH}={shell_switch} in this shell, which scheduled runs "
            f"don't inherit); the owner's switch says {status} ({source})"
        )
    else:
        try:
            result = launch.prepare(vault, env)
        except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
            return [f"run sandbox: couldn't check ({e}); see `scoutctl sandbox status`"], []
        status = result.status
        line = f"run sandbox: {result.status} ({result.reason})"
        if result.status == "failed":
            warnings.append(f"{line}. Scheduled runs are skipped until `scoutctl sandbox status` says enforced.")
        elif result.status == "conflict":
            warnings.append(f"{line}. Scheduled runs go ahead under Claude Code's sandbox only.")
        elif result.status == "off":
            notes.append(f"{line}; turn it back on with `scoutctl sandbox on`")
        else:
            notes.append(line)
        if shell_switch:
            notes.append(f"this shell has {launch.ENV_SWITCH}={shell_switch}, which scheduled runs don't inherit")
    try:
        rows = health.read_outcomes(vault)
    except Exception:  # noqa: BLE001 - a bug here must not break the doctor
        rows = []
    last = next((r for r in reversed(rows) if r.outcome not in health.SKIP_OUTCOMES and r.sandbox), None)
    if last is not None and last.sandbox == "off" and last.sandbox_source == "env":
        warnings.append(
            f"the last scheduled run ran without the write sandbox: {launch.ENV_SWITCH}=off was in the environment "
            "the scheduler started it with. Remove it from the LaunchAgent, crontab or shell that starts the tick "
            "(it is meant for tests and the eval harness)."
        )
    elif last is not None and last.sandbox == "off" and last.sandbox_source == "switch" and status != "off":
        notes.append("the last scheduled run ran with the write sandbox turned off (`scoutctl sandbox off`)")
    notes.extend(_run_broker_notes(vault))
    return warnings, notes


def _check_plugin_folders(*, vault: Path, home: Path | None = None) -> tuple[list[str], list[str]]:
    """The folders Claude Code loads plugins from: (what couldn't be read, what each link of the owner's means for
    where runs write). The owner may mark the second kind reviewed: its text names the link and where it leads, so it
    is back when either changes."""
    import os

    def shown(found: list[str], *, name_all: bool = False) -> list[str]:
        out = [f"plugin folders: {note}" for note in found[:MAX_PLUGIN_FOLDER_LINES]]
        if rest := found[len(out) :]:  # named when they can be reviewed: a review holds for the text it was given
            out.append(
                f"plugin folders: and {len(rest)} more like these" + (f": {'; '.join(rest)}" if name_all else "")
            )
        return out

    try:
        from scout.kb import hook_paths

        scan = hook_paths.plugin_scan(vault, {**os.environ, "HOME": str(home)} if home is not None else os.environ)
        scan.places()  # its own limit is said too
        return shown(scan.notes), shown(scan.on_links, name_all=True)
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        return [f"plugin folders: couldn't check ({e})"], []


def _run_broker_notes(vault: Path) -> list[str]:
    """One line on the last run's commit and Telegram broker (Phase 1d), and the queue it left, if any."""
    try:
        from scout.sandbox import broker

        status = broker.read_status(vault)
        waiting, failed = broker.pending(vault), len(broker.failed_entries(vault))
    except Exception:  # noqa: BLE001 - a bug here must not break the doctor
        return []
    out: list[str] = []
    if status is not None:
        out.append(f"run brokers: {status['status']} on the last run ({status.get('reason') or 'no reason given'})")
    if waiting or failed:
        out.append(
            f"run broker queue: {waiting} waiting for the next drain, {failed} failed "
            "(.scout-state/broker-queue/failed/; `scoutctl broker drain` retries the waiting ones)"
        )
    return out


LAB_MIGRATION_STALE_DAYS = 3
_LAB_MIGRATION_SECTION = "Lab migration check"


def _check_lab_migration(*, vault: Path, now: datetime | None = None) -> list[str]:
    """The Lab migration's grouping that cannot finish (Lab plan 4): warnings, silent when it can or is done.

    The grouping is a research run's job, and while it is pending ``research_wanted`` fires every heartbeat. A
    ``RESEARCH.md`` without its "Lab migration check" section never runs it, so that run loops without a report.
    Warns when the marker cannot be read, when the grouping has been pending for more than
    ``LAB_MIGRATION_STALE_DAYS`` days (by the marker's own ``started``), and, while it is pending, when the vault's
    ``RESEARCH.md`` lacks the section.
    """
    from scout.errors import LabError
    from scout.lab import migration

    try:
        state = migration.read_state(vault)
    except LabError as e:
        return [f"{e}; until then the Lab migration cannot be checked or finished"]
    if state is None or state.state != "grouping-pending":
        return []
    fix = (
        "run a research run to do the grouping, or `scoutctl lab migration finish` to give it up "
        "(`scoutctl lab migration status` shows where it stands)"
    )
    research = vault / "RESEARCH.md"
    if not research.exists():
        return [
            f"RESEARCH.md is missing, so the Lab migration's grouping (pending since {state.started[:10]}) never runs "
            f"and research is wanted every heartbeat: restore it with `scoutctl bootstrap upgrade`, or {fix}"
        ]
    try:
        lacks_section = research.is_file() and _LAB_MIGRATION_SECTION not in research.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        lacks_section = False
    if lacks_section:
        return [
            f'RESEARCH.md has no "{_LAB_MIGRATION_SECTION}" section, so the Lab migration\'s grouping (pending since '
            f"{state.started[:10]}) never runs and research is wanted every heartbeat: add that section from the "
            f"plugin's phases/research/research-targets.md, or `scoutctl lab migration finish` to give up the grouping"
        ]
    try:
        started = datetime.fromisoformat(state.started)
    except ValueError:
        return [f"the Lab migration's marker has an unreadable start time ({state.started!r}); {fix}"]
    moment = now or datetime.now(UTC)
    if started.tzinfo is None:
        started = started.replace(tzinfo=moment.tzinfo)
    days = (moment - started).days
    if days > LAB_MIGRATION_STALE_DAYS:
        return [
            f"the Lab migration's grouping has been pending for {count(days, 'day')} (since {state.started[:10]}) "
            f"and research is wanted every heartbeat until it finishes: check RESEARCH.md has the "
            f'"{_LAB_MIGRATION_SECTION}" section, then {fix}'
        ]
    return []


def _check_gate_probe(*, vault: Path) -> tuple[list[str], list[str]]:
    """The last gate probe the runners ran (spec 2026-11-13 §3.5): (warnings, notes). Reads the cache only.

    A failed probe means scheduled runs are being skipped because claude doesn't load
    Scout's privacy hooks. No cache (no run since the probe shipped) says nothing.
    """
    from scout.agent_runtimes.gate_probe import read_cache

    cached = read_cache(vault)
    if cached is None:
        return [], []
    version = cached.claude_version or "an unknown version"
    if not cached.ok:
        return [
            f"gate probe failed ({cached.checked_at}, claude {version}): {cached.reason}. Scheduled runs are "
            "skipped until it passes. Run `scoutctl gates probe` to re-check; update Scout, or pin Claude Code "
            "to the last version that passed."
        ], []
    return [], [f"gate probe passed for claude {version} at {cached.checked_at}: Scout's privacy hooks load."]


RUN_TIMEOUT_WINDOW_DAYS = 30
RUN_TIMEOUT_MIN_RUNS = 5


def _check_run_timeouts(*, vault: Path, now: datetime | None = None) -> tuple[list[str], list[str]]:
    """Slots whose runs usually take longer than their run timeout, in awake time (spec 2026-11-13 §8.6): a warning.

    Reads the run-outcome rows' ``awake_s`` (runs from Phase 1 PR D on) over the last 30 days, per slot, with at
    least 5 runs. A slot whose runtime has a timeout and whose 90th-percentile awake length is above it gets a
    warning. While Claude Code's timeout is off (Jordan, 2026-11-16: it comes on at 45 minutes, 90 for research,
    once runs fit), a note says how its slots compare with those values. Silent with no awake lengths yet.
    """
    import json as _json
    import math

    from scout.agent_runtimes import limits as _limits
    from scout.agent_runtimes import registry
    from scout.agent_runtimes.resolve import default_runtime
    from scout.schedule import load_default_schedule, load_schedule

    ledger = vault / ".scout-logs" / "run-outcomes.jsonl"
    if not ledger.exists():
        return [], []
    since = (now or datetime.now(UTC)).timestamp() - RUN_TIMEOUT_WINDOW_DAYS * 86400
    lengths: dict[str, list[int]] = {}
    timeouts: dict[str, int] = {}
    unmeasured = 0  # rows from runners that record awake_s, without one (no python3 where the runner ran)
    try:
        for line in ledger.read_text(encoding="utf-8").splitlines():
            try:
                row = _json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict) or row.get("outcome", "ok") not in ("ok", "failed"):
                continue
            awake_s, finished = row.get("awake_s"), row.get("finished_at")
            if not isinstance(finished, int | float) or finished < since:
                continue
            if row.get("failure_class") == "timeout":
                timeouts[str(row.get("slot"))] = timeouts.get(str(row.get("slot")), 0) + 1
            if not isinstance(awake_s, int):
                if "agent_runtime" in row:
                    unmeasured += 1
                continue
            lengths.setdefault(str(row.get("slot")), []).append(awake_s)
        schedule_path = vault / ".scout-state" / "schedule.yaml"
        schedule = load_schedule(schedule_path) if schedule_path.exists() else load_default_schedule()
        fallback = default_runtime(vault).runtime
    except Exception as e:  # noqa: BLE001 - a doctor check never breaks the doctor
        return [], [f"could not compare run lengths with run timeouts: {e}"]

    warnings: list[str] = []
    readiness: list[str] = []
    # A run cut off at its timeout ran at least that long, so the 90th percentile under-counts such slots:
    # any timed-out run is worth a warning of its own (review of #653).
    for key, n in sorted(timeouts.items()):
        warnings.append(
            f"slot {key!r}: {count(n, 'run')} in {RUN_TIMEOUT_WINDOW_DAYS} days {were(n)} stopped at the run timeout "
            "(failure_class timeout). Raise it if the work needs longer: scoutctl agent-runtime set-limit "
            "<runtime> --run-timeout-minutes <minutes>"
        )
    for key, slot in sorted(schedule.items()):
        runs = lengths.get(key, [])
        if len(runs) < RUN_TIMEOUT_MIN_RUNS:
            continue
        ordered = sorted(runs)
        p90 = ordered[max(1, math.ceil(len(ordered) * 0.9)) - 1]
        runtime = slot.agent_runtime or fallback
        try:
            adapter = registry.get(runtime)
        except KeyError:
            continue
        lim = _limits.limits_for(vault, adapter, key, slot.type.value)
        if lim.run_timeout_s is not None:
            if p90 > lim.run_timeout_s:
                warnings.append(
                    f"slot {key!r}: its runs usually take {p90 // 60} min awake (90th percentile of {len(runs)} runs "
                    f"in {RUN_TIMEOUT_WINDOW_DAYS} days), above its {lim.run_timeout_s // 60}-min run timeout on "
                    f"{runtime}, so some runs are stopped. Raise it: scoutctl agent-runtime set-limit {runtime} "
                    "--run-timeout-minutes <minutes>"
                )
        else:
            planned = _limits.default_timeout_minutes(slot.type.value)
            verdict = "fits" if p90 <= planned * 60 else "would be stopped"
            readiness.append(f"{key} {p90 // 60} min p90 vs {planned} ({verdict})")
    notes = []
    if unmeasured and not lengths:
        notes.append(
            f"{count(unmeasured, 'recent run')} recorded no awake length, so run lengths can't be compared with run "
            "timeouts: the runners measure it with python3, which wasn't found where they ran"
        )
    if readiness:
        notes.append(
            "run timeout off; awake run lengths vs the planned timeout (45 min, 90 for research): "
            + "; ".join(readiness)
        )
    return warnings, notes


def _check_run_limits(*, vault: Path, now: datetime | None = None) -> list[str]:
    """Run-limit inputs a run could have tampered with (spec 2026-11-13 §8.6), as warnings. Needs no run history.

    - scout-config.yaml ``budget.per_runtime`` values the limits ignore: ones that would loosen a limit, turn one
      on, go under a floor, or aren't whole numbers. Each scheduled slot is checked with its own kind, so a value
      looser than a briefing's 45 minutes but under research's 90 is named for the slots it is ignored on.
    - usage-tracker rows dated in the future, which the daily token ceiling skips (review of #654).
    """
    from scout.agent_runtimes import limits as _limits
    from scout.agent_runtimes import registry
    from scout.agent_runtimes.resolve import default_runtime
    from scout.schedule import load_default_schedule, load_schedule

    warnings: list[str] = []
    try:
        schedule_path = vault / ".scout-state" / "schedule.yaml"
        schedule = load_schedule(schedule_path) if schedule_path.exists() else load_default_schedule()
        fallback = default_runtime(vault).runtime
        # runtime -> ignored value -> the slots it was ignored on
        ignored: dict[str, dict[str, list[str]]] = {}
        for key, slot in sorted(schedule.items()):
            runtime = slot.agent_runtime or fallback
            try:
                adapter = registry.get(runtime)
            except KeyError:
                continue
            for value in _limits.limits_for(vault, adapter, key, slot.type.value).ignored:
                ignored.setdefault(runtime, {}).setdefault(value, []).append(key)
        for runtime, values in sorted(ignored.items()):
            parts = [f"{value} (slots: {', '.join(slots)})" for value, slots in values.items()]
            warnings.append(
                f"scout-config.yaml budget.per_runtime.{runtime}: ignored {'; '.join(parts)}. Only the owner can "
                f"loosen a run limit or turn one on: scoutctl agent-runtime set-limit {runtime} …"
            )
    except Exception as e:  # noqa: BLE001 - a doctor check never breaks the doctor
        warnings.append(f"could not check scout-config.yaml run limits: {e}")
    if n := _limits.future_rows(vault, now=now):
        warnings.append(
            f".scout-logs/usage-tracker.jsonl has {count(n, 'row')} dated in the future. The daily token ceiling "
            "skips those; a run, or a wrong clock, wrote them. Remove them if nothing explains them."
        )
    return warnings


def _check_claude_auth(*, home: Path, vault: Path, now: datetime | None = None) -> tuple[list[str], list[str]]:
    """How scheduled runs sign in to Claude (#267), as (warnings, notes).

    The mode is a note. A token readable by others, one about to lapse (it lasts a
    year and the CLI can't say when it ends), or one this vault's runner predates
    and so never exports, is a warning.
    """
    from scout import claude_auth
    from scout.scripts.engine_pointer import read_pointer

    st = claude_auth.status(claude_auth.default_store(home=home), now=now)
    ptr = read_pointer(home=home)
    # The setup token is offered to non-app engines only (run-health spec Q6).
    notes = [st.describe(offer_setup=ptr is None or ptr.managed_by != "scout-app")]
    last = claude_auth.last_sign_in(vault)
    if last is not None:
        notes.append(last.describe())
    warnings = list(st.problems)
    if st.mode != "token":
        return warnings, notes
    expiry = st.expiry_text()
    if st.expiring and expiry:
        warnings.append(
            f"the long-lived Claude token scheduled runs use {expiry}; renew it: {claude_auth.SETUP_COMMAND}"
        )
    wrapper = vault / "scripts" / "claude-with-retry.sh"
    try:
        exports = "claude-oauth-token" in wrapper.read_text(encoding="utf-8", errors="replace")
    except OSError:
        exports = True  # a missing runner is the cat-1 check's to report
    if not exports:
        warnings.append(
            "a long-lived Claude token is stored, but this vault's scripts/claude-with-retry.sh predates it "
            "and never passes it to Claude; run /scout-update (or scoutctl bootstrap upgrade)"
        )
    return warnings, notes


def _has_markers(path: Path) -> bool:
    """True if ``path`` holds a conflict-marker line. Missing or unreadable
    files don't (other checks report those)."""
    try:
        return has_conflict_markers(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return False


# One grouped warning per privacy-drift rule (#505): what the files do, and the fix, once.
_PRIVACY_GROUP_TEXT = {
    "runner-no-reader": (
        "vault runners don't export SCOUT_READER=autonomous or SCOUT_MODE, so their sessions' reads "
        "aren't marked as unattended",
        'add `export SCOUT_DATA_DIR="<this vault>"`, `export SCOUT_MODE="<run-name>"` and '
        "`export SCOUT_READER=autonomous` before each launches claude",
    ),
    "script-raw-kb-read": (
        "vault scripts read the knowledge base directly, not through `scoutctl kb`, so what they produce "
        "carries no privacy labels",
        "make them read through `scoutctl kb files` (and `scoutctl kb read`), and send an item from a private file "
        "only to an owner-only channel, never Slack (#453)",
    ),
    # The same rule's low-risk scripts (UI audit R13): nothing in them sends what they read anywhere.
    "script-raw-kb-read.internal": (
        "vault scripts read the knowledge base directly, not through `scoutctl kb`, but mention no way to send "
        "what they read and no other vault script runs them, so their output likely stays in the vault",
        "check they only feed checks inside the vault, then mark this warning reviewed; or make them read through "
        "`scoutctl kb files`",
    ),
}
_RUNNER_RISK = ("high", "it starts Claude without marking its reads as unattended")


def _privacy_drift_warnings(vault: Path) -> tuple[list[str], list[WarningGroup], dict[str, WarningMeta]]:
    """Privacy drift as warnings: a rule one file breaks keeps its own message; a rule several
    files break is one warning with a count and the first two names (#505), plus a group listing
    them all. A KB-reading script is ranked by risk first (scout.doctor_triage.script_risk): the
    ones that could send what they read and the ones that can't are separate warnings (R13)."""
    from scout import doctor_triage
    from scout.scripts import vault_drift

    findings = vault_drift.privacy_drift(vault)
    ranks = doctor_triage.rank_vault_scripts(vault, [f.path for f in findings if f.rule == "script-raw-kb-read"])
    by_rule: dict[str, list[tuple[vault_drift.PrivacyDrift, str, str, dict[str, str]]]] = {}
    for finding in findings:
        rule = finding.rule
        if rule == "script-raw-kb-read":
            risk, why = ranks[finding.path]
            if risk == "low":
                rule += doctor_triage.INTERNAL_SUFFIX
        else:
            risk, why = _RUNNER_RISK
        # Any edit to a file brings its review back (vault scripts are run-writable).
        digests = {finding.path: doctor_triage.file_digest(vault / finding.path)}
        by_rule.setdefault(rule, []).append((finding, risk, why, digests))
    warnings: list[str] = []
    groups: list[WarningGroup] = []
    meta: dict[str, WarningMeta] = {}
    for rule, rows in by_rule.items():
        kind = f"privacy.{rule}"
        if len(rows) == 1 or rule not in _PRIVACY_GROUP_TEXT:
            for f, risk, why, digests in rows:
                text = f"privacy: {f.message}"
                warnings.append(text)
                meta[text] = WarningMeta(
                    kind=kind, risk=risk, reason=why, id=f"{kind}:{f.path}", items=(f.path,), digests=digests
                )
            continue
        what, fix = _PRIVACY_GROUP_TEXT[rule]
        paths = [f.path for f, *_ in rows]
        named = ", ".join(paths[:2]) + (f" and {len(paths) - 2} more" if len(paths) > 2 else "")
        summary = f"privacy: {len(paths)} {what}: {named}. To fix, {fix}; `scoutctl bootstrap drift` lists them all."
        warnings.append(summary)
        groups.append(WarningGroup(kind=kind, summary=summary, items=tuple(paths)))
        risk, why = rows[0][1], rows[0][2]
        if rule == "script-raw-kb-read":
            why = "what they read can leave the vault: each sends it, uses a script that does, or is run by one"
        elif rule.endswith(doctor_triage.INTERNAL_SUFFIX):
            why = "they mention no way to send anything, so their output likely stays in the vault"
        merged = {k: v for *_, d in rows for k, v in d.items()}
        meta[summary] = WarningMeta(kind=kind, risk=risk, reason=why, id=kind, items=tuple(paths), digests=merged)
    return warnings, groups, meta


def _check_vault_drift(*, vault: Path) -> tuple[list[str], list[str], list[WarningGroup], dict[str, WarningMeta]]:
    """Vault edits to plugin-owned files (:func:`_check_plugin_drift`), then privacy drift
    (:func:`_privacy_drift_warnings`), as (warnings, notes, groups, meta). The doctor runs the two apart,
    so a scan that fails can't take the privacy findings with it."""
    warnings, notes = _check_plugin_drift(vault=vault)
    privacy_warnings, groups, meta = _privacy_drift_warnings(vault)
    return warnings + privacy_warnings, notes, groups, meta


def _check_plugin_drift(*, vault: Path) -> tuple[list[str], list[str]]:
    """Vault edits to plugin-owned files, as (warnings, notes).

    A conflict is a warning: the vault runs an older version of a plugin-owned
    file until it is resolved. An edit upgrades keep, and a copy the first
    baseline parked, are notes: deliberate state, so they must not hold the
    doctor yellow forever.
    """
    from scout.scripts import vault_drift

    warnings: list[str] = []
    notes: list[str] = []
    edited: list[str] = []
    parked: list[str] = []
    for entry in vault_drift.scan(vault):
        if entry.status == "conflict":
            warnings.append(
                f"vault edit to {entry.path} conflicts with a plugin update — your version is still "
                f"running and the update is parked at {entry.parked[0]}. Merge by hand, then "
                f"`scoutctl bootstrap drift --resolve {entry.path}` (or copy the parked file over yours "
                f"to take the plugin's version)"
            )
        elif entry.status == "edited":
            edited.append(entry.path)
        elif entry.status == "replaced":
            parked += entry.parked
    if edited:
        # A vault-developed file (parser.py) is grown in the vault on purpose:
        # its edits are vault content, not a fix to send upstream.
        upstreamable = [p for p in edited if p not in vault_drift.VAULT_DEVELOPED_FILES]
        hint = " — `scoutctl bootstrap drift --patch` turns them into a plugin PR" if upstreamable else ""
        notes.append(
            f"{count(len(edited), 'plugin-owned file')} {'carries' if len(edited) == 1 else 'carry'} vault edits "
            f"that upgrades keep: {', '.join(edited)}{hint}"
        )
    if parked:
        notes.append(
            f"an upgrade replaced {count(len(parked), 'vault file')} and parked the previous "
            f"{noun(len(parked), 'copy', 'copies')}: "
            f"{', '.join(parked)} — compare with `scoutctl bootstrap drift --diff`, dismiss "
            f"with `scoutctl bootstrap drift --resolve <file>`"
        )
    return warnings, notes


def _check_brain_drift(*, vault: Path) -> tuple[list[str], list[str]]:
    """How far each live brain file has drifted from its assembly plus ``phases.local/`` (#929), as (warnings, notes).

    One note with every known figure, when any file has drifted at all; a warning per file at or above
    ``brain_overlay.DRIFT_WARN_SHARE``; a warning when ``phases.local/`` holds rules its brain file doesn't carry
    yet, or a local rule file was left out.
    """
    from scout.scripts import brain_overlay

    warnings: list[str] = []
    notes: list[str] = []
    report = brain_overlay.brain_drift(vault)
    known = [d for d in report if d.share is not None]
    if any(d.drift_bytes for d in known):
        figures = ", ".join(f"{d.name} {d.percent()}" for d in known)
        notes.append(
            f"brain drift (share of each brain file not from its assembly plus phases.local/): {figures} — "
            "`scoutctl phases drift` for the figures"
        )
    for d in report:
        if d.warns:
            warnings.append(
                f"{d.name}: {d.percent()} of it ({d.drift_bytes} of {d.live_bytes} bytes) was edited in place, not "
                f"assembled from the plugin's phases or phases.local/, so runs follow rules no eval tests — move the "
                f"rules to keep into phases.local/{d.name.removesuffix('.md')}/ (then `scoutctl phases apply-local`) "
                "and offer the rest upstream with `scoutctl phases backport`"
            )
        if d.overlay_pending:
            warnings.append(
                f"phases.local/{d.name.removesuffix('.md')}/ has rules {d.name} doesn't carry yet — "
                "run `scoutctl phases apply-local`"
            )
        warnings += [f"{p} — it is left out of {d.name}" for p in d.problems]
    uncommitted = _uncommitted_overlay(vault)
    if uncommitted:
        shown = ", ".join(uncommitted[:3]) + (f" and {len(uncommitted) - 3} more" if len(uncommitted) > 3 else "")
        it = "it" if len(uncommitted) == 1 else "them"
        warnings.append(
            f"{count(len(uncommitted), 'phases.local/ path')} not committed ({shown}) — assembly folds a rule into "
            "the brain files all the same, but the Changes tab shows one only once it's committed: commit "
            f"{it}, or delete {it} and run `scoutctl phases apply-local`"
        )
    return warnings, notes


def _uncommitted_overlay(vault: Path) -> list[str]:
    """``phases.local/`` paths git doesn't hold as they are: untracked, ``.gitignore``'d or changed and left
    uncommitted, in any case of the folder's name, a nested repository included (listed as its folder). Assembly
    reads rules all the same, so without this a rule no commit shows reaches the brain files unseen. A repository the
    vault records is always listed: the vault's commits hold its commit's id, never its rules, and git never looks for
    edits inside it (:func:`scout.changes.scan._run`). Empty when the vault isn't a git repository or git can't say."""
    from scout.changes.backstop import OVERLAY_PATHSPEC
    from scout.changes.scan import _git, is_overlay_path

    args = ("--porcelain=v1", "-z", "--untracked-files=all", "--ignored=traditional")
    raw = _git(vault, "status", *args, "--", OVERLAY_PATHSPEC)
    listed = (_git(vault, "ls-files", "-s", "-z", "--", OVERLAY_PATHSPEC) or "").split("\0")
    out = {entry.partition("\t")[2] for entry in listed if entry.startswith("160000 ")}
    fields = iter((raw or "").split("\0"))
    for entry in fields:
        code, path = entry[:2], entry[3:]
        if code[:1] in "RC":
            next(fields, None)  # a rename or copy names its source next
        if is_overlay_path(path):
            out.add(path.rstrip("/"))
    return sorted(out)


def _check_lab_unverified_comments(*, vault: Path) -> list[str]:
    """A warning when a lab thread holds comments attributed to the owner that the owner's record doesn't vouch for
    (:mod:`scout.lab.vouch`, review of #831): a line a run wrote by hand, or one the owner typed in an editor. Runs
    treat them as plain text, so the owner's steering in them is lost until it is posted again. Names the threads
    whose front page isn't private, and counts the private ones without naming them."""
    from scout.lab import ops, vouch

    vouches = vouch.load()
    named: list[tuple[str, int]] = []
    private = 0
    for thread in ops._threads(vault):
        n = len(vouch.annotate(thread, vouches).unverified_owner_comments())
        if n and thread.visibility == "private":
            private += n
        elif n:
            named.append((thread.slug, n))
    total = private + sum(n for _, n in named)
    if not total:
        if vouches.error:
            return [
                f"the Lab's record of the owner's comments can't be trusted: {vouches.error}, so every owner comment "
                "reads as unverified and runs treat it as plain text. Move the file aside (a new one is made at the "
                "next `scoutctl lab comment`) and post the comments that matter again"
            ]
        return []
    parts = [f"{slug} ({n})" for slug, n in named] + ([f"{private} in private threads"] if private else [])
    them = "them" if total != 1 else "it"
    why = f" (the record can't be trusted: {vouches.error})" if vouches.error else ""
    return [
        f"unverified owner-attributed comment{'s' if total != 1 else ''} in the Lab: {', '.join(parts)}. The owner's "
        f"record of comments doesn't vouch for {them}{why}, so runs treat {them} as plain text, not steering. For "
        "each one that is yours, post it again through the app or `scoutctl lab comment` and delete the hand-typed "
        "line (the new comment gets a new stamp, so the old line stays unverified); delete any that isn't "
        "(`scoutctl lab show <slug>` lists them)"
    ]


def _check_custom_connectors(*, vault: Path) -> list[str]:
    """One warning per problem in connectors.custom.yaml, or in a custom connector's input
    stored in scout-config.yaml (#344); that connector is skipped until fixed. And one
    when the tool gate blocks every MCP tool because of the file (#564)."""
    from scout.custom_connectors import CUSTOM_FILE, load, stored_input_issues, tool_gate_problem

    custom = load(vault)
    warnings = [f"{CUSTOM_FILE}: {i.path}: {i.message} (skipped until fixed)" for i in custom.issues]
    if problem := tool_gate_problem(vault):
        warnings.append(
            f"{problem}, so Scout can't tell whether a connector there restricts its tools "
            "and may block every MCP tool in this vault's sessions until it is fixed"
        )
    try:
        cfg = load_yaml((vault / "scout-config.yaml").read_text(encoding="utf-8"))
        inputs = cfg["connectors"]["inputs"]
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError):
        inputs = None  # a missing or malformed scout-config.yaml is not this check's to report
    if isinstance(inputs, dict):
        issues = stored_input_issues(custom.connectors, inputs)
        warnings += [f"scout-config.yaml: {i.path}: {i.message} (skipped until fixed)" for i in issues]
    return warnings


def _check_wrap_channels(*, vault: Path) -> list[str]:
    """A warning when notify.wrap_channels names no enabled connector, so runs send no wrap (#559).

    Until now only a stderr line of whichever command loaded the config said so. A missing,
    unreadable or malformed scout-config.yaml, and a bad wrap_channels value, are not this
    check's to report: `bootstrap upgrade` fails on those by name.
    """
    from scout.scripts.phase_assembly import parse_wrap_channels, wrap_channels_problem

    try:
        cfg = load_yaml((vault / "scout-config.yaml").read_text(encoding="utf-8"))
        wrap_channels = parse_wrap_channels(cfg["notify"]["wrap_channels"])
        enabled = cfg.get("connectors", {}).get("enabled") or []
        problem = wrap_channels_problem(wrap_channels, {k for k in enabled if isinstance(k, str)})
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError, AttributeError, ValueError):
        return []
    if problem is None:
        return []
    return [
        f"{problem}. Add the channel's connector to connectors.enabled or change notify.wrap_channels, "
        "then run `scoutctl bootstrap upgrade`"
    ]


def _check_connectors_enabled(*, vault: Path) -> list[str]:
    """A warning when connectors.enabled isn't a list of names: ``bootstrap upgrade`` refuses it, so no update
    installs, a self-update included. A file that doesn't load is not this check's to report."""
    from scout.scripts.bootstrap import connectors_enabled_problem

    try:
        value = load_yaml((vault / "scout-config.yaml").read_text(encoding="utf-8"))["connectors"]["enabled"]
    except (OSError, UnicodeDecodeError, yaml.YAMLError, KeyError, TypeError):
        return []
    problem = connectors_enabled_problem(value)
    return [f"scout-config.yaml: {problem}. Until it is fixed, updates are refused"] if problem else []


def _check_heartbeat_config(*, vault: Path) -> list[str]:
    """One warning per bad value or unknown key in the heartbeat's config (#231).

    The heartbeat keeps the default for each one and logs it every tick; the
    doctor surfaces it so it is not only in heartbeat.log.
    """
    from scout.scripts.heartbeat import load_config_with_issues

    return load_config_with_issues(vault / "scout-config.yaml")[1]


def _check_config_settings(*, vault: Path) -> tuple[list[str], list[str]]:
    """What scout.typed_config finds wrong in scout-config.yaml (#943), as (warnings, notes).

    Runs never print these (setting names hold the words the rate-limit check reads in a failed run's log), so the
    doctor is where they show.

    - Warnings: a bad value of a key every reader takes from typed_config.load() (the hook budgets,
      ``budget.per_runtime``, ``kb_structure``, ``agent_sessions``): its default is in use, whatever the file says.
    - Notes, which change neither the status nor the exit code: an unknown key, a section that isn't a mapping, and
      a bad value of a key whose reader still applies its own fallback, which may accept it.
    - Nothing for a key a line scanner or another check reads and judges itself (the budget gate's, the
      heartbeat's, the log cap, vault maintenance): that reader decides what it accepts, and a value it takes
      (``budget.daily_usd: "50"``) is no problem. Nor for ``kb_lint`` and ``kb_budgets``, which
      :func:`_check_kb_lint_config` reports, or for a file that doesn't load, which the doctor reports already.
    """
    from scout import typed_config
    from scout.scripts.budget_check import _SETTINGS as gate_settings
    from scout.scripts.heartbeat import _SETTINGS as heartbeat_settings

    own_judges = {s.key for s in (*gate_settings.values(), *heartbeat_settings.values())} | {"logs.max_mb"}
    theirs = own_judges | {k for s in typed_config.SCHEMA if s.key in own_judges for k in s.aliases}
    theirs |= {s.key for s in typed_config.SCHEMA if s.key.startswith("vault_maintenance.")}
    warnings: list[str] = []
    notes: list[str] = []
    for p in typed_config.load(vault).problems:
        if p.key == typed_config.THE_FILE or p.setting in theirs or p.key in theirs or p.key.startswith("heartbeat."):
            continue
        if p.key.split(".")[0] in ("kb_lint", "kb_budgets"):
            continue
        line = f"scout-config.yaml: {p.key}: {p.message}"
        if p.default_in_use:
            warnings.append(line)
        else:
            notes.append(line)
    return warnings, notes


BUDGET_SKIPS_WINDOW = timedelta(days=7)


def _check_budget_limits(*, vault: Path, now: datetime | None = None) -> tuple[list[str], list[str]]:
    """The owner's spending limit, as (warnings, notes): a value the budget check can't use, runs it held back lately,
    and what a limit set in the file comes to.

    A skip for the limit is the owner's own choice, so the run ledger shows it and run health stays green. But a limit
    can start to count long after it was typed (an upgrade learned to read it, #1248), and then runs only go missing.
    """
    from scout.config_text import read_config_text
    from scout.health import BUDGET_SKIP, read_outcomes
    from scout.scripts import budget_check

    config = vault / "scout-config.yaml"
    if not config.exists():
        return [], []
    text = read_config_text(config)
    cfg, source = budget_check.config_from_text(text)
    warnings = [
        f"scout-config.yaml: {key} isn't a value Scout can use, so its default ({getattr(cfg, field):g}) applies. "
        "Write a plain number, such as 50 or 7.50, with no currency sign or comma"
        for field, key in budget_check.unusable_settings(text).items()
    ]
    if source == budget_check.SOURCE_DEFAULTS:
        return warnings, []
    limit = (
        f"${cfg.daily_budget_usd:.2f} a day, which is ${cfg.window_budget_usd:.2f} for any {cfg.window_hours} hours. "
        f"Scout starts no scheduled run once runs have used ${cfg.skip_threshold_usd:.2f} in that time"
    )
    change = "To change it: `scoutctl budget set --daily-usd <dollars>`"
    since = (now or datetime.now(UTC)) - BUDGET_SKIPS_WINDOW
    skipped = sum(
        1
        for r in read_outcomes(vault)
        if r.outcome == BUDGET_SKIP and r.skip_reason == budget_check.COST_CAP and r.finished_at >= since
    )
    if cfg.skip_threshold_usd <= 0:
        warnings.append(f"the spending limit in scout-config.yaml stops every scheduled run: it is {limit}. {change}")
    elif skipped:
        warnings.append(
            f"{count(skipped, 'scheduled run')} in the last {BUDGET_SKIPS_WINDOW.days} days "
            f"{'was' if skipped == 1 else 'were'} skipped to stay within the spending limit in scout-config.yaml: "
            f"{limit}. {change}"
        )
    else:
        return warnings, [f"spending limit from scout-config.yaml: {limit}. {change}"]
    return warnings, []


PRIVACY_WINDOW = timedelta(days=7)


UNCHECKED_EVENT = "privacy.check_unavailable"


def privacy_audit_counts(vault: Path, *, now: datetime) -> tuple[int, int]:
    """``(blocked or denied, unchecked commits)`` in ``.scout-logs/kb-reads.jsonl`` over the last 7 days.

    #453, spec §7.4 and §8.3. A row is *blocked or denied* when it is
    ``blocked`` or denied at least one path, and an *unchecked commit* when its
    ``event`` is ``privacy.check_unavailable`` (the owner committed while the
    privacy check couldn't run). Unreadable or malformed rows are skipped; a
    timestamp without a zone is taken as UTC.
    """
    log = vault / ".scout-logs" / "kb-reads.jsonl"
    cutoff = now - PRIVACY_WINDOW
    if cutoff.tzinfo is None:
        cutoff = cutoff.replace(tzinfo=UTC)
    blocked = unchecked = 0
    for part in (jsonl_log.rotated(log), log):  # the copy moved aside at the cap can hold some of the week
        try:
            with part.open(encoding="utf-8", errors="replace") as fh:
                for line in fh:  # streamed: up to twice the log's cap
                    # Cheap pre-filter on the sorted-key rows: nothing to count → skip unparsed.
                    if '"blocked": true' not in line and '"paths_denied": 0,' in line and UNCHECKED_EVENT not in line:
                        continue
                    try:
                        row = json.loads(line)
                        ts = datetime.fromisoformat(row["ts"])
                        hit = row.get("blocked") is True or int(row.get("paths_denied") or 0) > 0
                        gap = row.get("event") == UNCHECKED_EVENT
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
                    if ts.tzinfo is None:
                        ts = ts.replace(tzinfo=UTC)
                    if ts < cutoff:
                        continue
                    blocked += hit
                    unchecked += gap
        except OSError:
            continue
    return blocked, unchecked


def privacy_blocked_count(vault: Path, *, now: datetime) -> int:
    """Every row :func:`privacy_audit_counts` counts, of both kinds."""
    return sum(privacy_audit_counts(vault, now=now))


def _check_privacy_config(*, vault: Path) -> list[str]:
    """A scout-config.yaml that loads but whose ``privacy:`` settings can't be used in full (a YAML merge key):
    every scheduled run's commit is refused, so say which line. One that doesn't load is an error of its own.
    Also one line per protecting list with the wrong shape, which is ignored."""
    from scout.kb.privacy import ignored_protections, privacy_config_problem

    if config_load_problem(vault) is not None:
        return []
    if (problem := privacy_config_problem(vault)) is None:
        return [
            f"scout-config.yaml: {key} can't be used in full as written, so what it should keep home or private isn't "
            "all protected. Write it once, as a list: each entry on its own `- ` line, in quotes"
            for key in ignored_protections(vault)
        ]
    return [
        f"scout-config.yaml's privacy settings can't be read in full ({problem}). Until then scheduled runs' "
        "commits, sync and sharing are refused"
    ]


def _check_kb_lint_config(*, vault: Path) -> list[str]:
    """A lint config mistake falls back to report, which enforces nothing and fails
    nothing: this is where the owner hears about it, since runs commit unattended."""
    from scout.kb.lint import config_problems
    from scout.kb.lint_config import load_lint_config

    try:
        return [f"kb-lint: {problem}" for problem in config_problems(vault, load_lint_config(vault))]
    except Exception as e:  # noqa: BLE001 - the doctor reports it; the hook fails open on the same error
        return [f"kb-lint: the kb_lint config can't be read ({type(e).__name__}), so no size or line check blocks"]


def _check_kb_interactive(*, vault: Path) -> list[str]:
    """Front pages the nightly KB pass left for an interactive session (a full rebuild over
    ``kb_structure.nightly_max_bytes``) and how long each has waited: no run will do them.
    A note, not a warning; nothing when there are none or the check can't run."""
    from scout.config import today
    from scout.kb.structure import interactive_waits, load_structure_config, structure_rows

    try:
        if not (vault / load_structure_config(vault).projects_dir).is_dir():
            return []
        waiting = interactive_waits(structure_rows(vault), today(vault))
    except Exception:  # noqa: BLE001 - informational: `kb structure` reports its own errors
        return []
    if not waiting:
        return []
    listed = ", ".join(f"{path} ({'?' if days is None else days} d)" for path, days in waiting[:5])
    more = f" and {len(waiting) - 5} more" if len(waiting) > 5 else ""
    return [
        f"kb: {count(len(waiting), 'project page')} {'waits' if len(waiting) == 1 else 'wait'} for an interactive "
        f"rebuild, too big for the nightly pass: {listed}{more}. Rebuild them in a session "
        "(`scoutctl kb structure` marks them [interactive])."
    ]


def _scheduled_path(home: Path) -> str | None:
    """The PATH the schedule-tick plist gives scheduled runs, or None without a readable one."""
    plist_path = home / "Library" / "LaunchAgents" / "com.scout.schedule-tick.plist"
    try:
        with plist_path.open("rb") as f:
            data = plistlib.load(f)
    except (plistlib.InvalidFileException, xml.parsers.expat.ExpatError, ValueError, OSError):
        return None
    env = data.get("EnvironmentVariables") if isinstance(data, dict) else None
    path = env.get("PATH") if isinstance(env, dict) else None
    return path if isinstance(path, str) else None


def _check_kb_search_rg(*, home: Path) -> list[str]:
    """``kb search`` runs ``rg`` when an ``rg`` binary is on PATH, else a slower Python scan (#926).

    Looks on the PATH scheduled runs get, the schedule-tick plist's; nothing without one (a
    shell's PATH says nothing about the runs'). Claude Code's shell function named ``rg``
    doesn't count. A note, not a warning: the matches are the same either way.
    """
    import shutil

    path = _scheduled_path(home)
    if path is None or shutil.which("rg", path=path) is not None:
        return []
    return [
        "kb search: no rg (ripgrep) binary on the PATH scheduled runs get, so every search reads the vault "
        "in Python, which is slower on a large vault (Claude Code's shell function named rg doesn't count). "
        "Install it: `brew install ripgrep`."
    ]


def _check_engine_errors(*, vault: Path, now: datetime | None) -> list[str]:
    """Exceptions the engine caught and went on from in the last days (``scout.error_log``, #941): a note with how
    many, and when, where and what the newest was. Never the exception's text: the log keeps none."""
    from scout import error_log

    found = error_log.summary(vault, now=now)
    if not found.recent or found.newest is None:
        return []
    newest = found.newest
    return [
        f"engine: {count(found.recent, 'caught error')} in the last {error_log.RECENT_DAYS} days "
        f"(.scout-logs/{error_log.FILENAME}); the newest at {newest['ts']}, a {newest['type']} in {newest['where']}"
    ]


def _check_fact_check_skips(*, vault: Path, now: datetime | None) -> list[str]:
    """The dreaming fact-check pass skipped (``kb check-fact-check --skipped``) again and again:
    a connector the pass needs is probably down. A note, not a warning."""
    from scout.kb.fact_check import SKIP_NOTE_AT, SKIP_WINDOW_DAYS, recent_skips

    try:
        skips = recent_skips(vault, now or datetime.now(UTC))
    except Exception:  # noqa: BLE001 - informational
        return []
    if skips < SKIP_NOTE_AT:
        return []
    return [
        f"kb: the dreaming fact-check pass was skipped {count(skips, 'time')} in the last {SKIP_WINDOW_DAYS} days "
        "(no live source reached): check the connectors it verifies against"
    ]


def _check_action_items_size(*, vault: Path) -> list[str]:
    """The newest daily action-items file past its hard limit (``action_items.budget``).

    Runs only warn about it (``check-size``, a Run notes line), and a file this
    size is hard to read, so the owner hears about it here too. Never an error."""
    from scout import paths
    from scout.action_items.budget import load_settings, measure

    folder = paths.action_items_dir(vault)
    try:
        newest = max(folder.glob("action-items-????-??-??.md"), default=None)
        if newest is None:
            return []
        text = newest.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []
    budget = load_settings(vault).budget
    report = measure(text, budget)
    if report.level(budget) != "hard":
        return []
    return [
        f"action items: {newest.name} is past its hard limit — " + "; ".join(report.problems(budget)) + ". "
        "Run `scoutctl action-items fit --dry-run` to see what would move, and set `action_items.fit: apply` "
        "in scout-config.yaml to let materialize keep it to its budget"
    ]


def _check_action_items_conflicts(*, vault: Path) -> list[str]:
    """Tags the last ``fit`` left open twice with different text: a person has to merge them.

    ``fit`` never guesses which wording stands; it keeps both copies (bringing the
    first that is due back to the daily file) and names them in its report, which
    otherwise only the CLI shows. Read from ``.scout-logs/action-items-fit.json``
    when that report is from the last two days."""
    import datetime as _dt

    from scout.action_items.fit import read_report

    report = read_report(vault)
    if report is None or not isinstance(report.get("conflicts"), list) or not report["conflicts"]:
        return []
    try:
        day = _dt.date.fromisoformat(str(report.get("day")))
    except ValueError:
        return []
    if (_dt.date.today() - day).days > 2:
        return []
    tags = ", ".join(f"[#{t}]" for t in report["conflicts"])
    return [
        f"action items: {tags} open twice with different text (daily file and/or backlog.md, fit {day}); "
        "merge each into one row by hand"
    ]


def _check_backlog_lint(*, vault: Path) -> list[str]:
    """A vault whose own kb_lint lists still budget ``action-items/backlog.md``.

    The packaged defaults give the backlog no size budget and keep it out of the
    shrink pass, but a vault that overrides ``kb_lint.budgets`` (lists replace the
    defaults) or sets ``kb_budgets`` can bring one back: then a growing backlog is
    a size finding, and in block mode a refused commit a run might "fix" by
    dropping tasks."""
    from scout.kb.lint_config import load_lint_config

    rel = "action-items/backlog.md"
    try:
        cfg = load_lint_config(vault)
    except Exception:  # noqa: BLE001 - _check_kb_lint_config reports an unreadable config
        return []
    out: list[str] = []
    budget = cfg.budget_for(rel)
    if budget is not None:
        out.append(
            f"kb-lint: {rel} has a {budget // 1024} KB size budget (your kb_lint.budgets or kb_budgets): a backlog "
            f'grows with your open tasks; add {{glob: "{rel}", bytes: null}} before any action-items/** budget'
        )
    if not cfg.report_excluded(rel):
        out.append(
            f"kb-lint: {rel} is missing from your kb_lint.report_exclude_globs, so the dreaming shrink pass may "
            f'rank it: add "{rel}" to that list'
        )
    return out


def _check_privacy_audit(*, vault: Path, now: datetime | None) -> list[str]:
    blocked, unchecked = privacy_audit_counts(vault, now=now or datetime.now(UTC))
    out: list[str] = []
    if blocked:
        what = count(blocked, "blocked outbound check or denied read", "blocked outbound checks or denied reads")
        out.append(
            f"privacy: {what} in the last 7 days "
            "(.scout-logs/kb-reads.jsonl) — a run reached for a shared surface with private content; "
            "the content was held back, but check what the runs were trying to send"
        )
    if unchecked:
        out.append(
            f"privacy: {count(unchecked, 'commit')} in the last 7 days {were(unchecked)} made while the privacy "
            "check could not run (.scout-logs/kb-reads.jsonl) — they were NOT checked for private links in shared "
            "files; fix what this doctor reports about scoutctl, then review drafts/ and other shared files"
        )
    return out


def _check_repo_sync_host_cache(*, vault: Path, now: datetime | None) -> list[str]:
    """A linked vault whose cached Agnes Local-Only list is missing or stale (#596).

    The commit hook checks a run's moves against that cache, offline; without a
    current one it can only warn. Each linked run refreshes it when it takes the
    lease, so a stale one means runs aren't reaching Agnes. ``repo sync`` still
    refuses such a move against the list it fetches.
    """
    from scout.repo_sync import RepoSyncError, host_cache_problem, load_host_cache, load_state

    try:
        state = load_state(vault)
    except RepoSyncError:
        return []  # repo sync refuses this state, so it uploads nothing
    if state is None:
        return []
    problem = host_cache_problem(load_host_cache(vault, agnes_url=state.agnes_url), now=now)
    if problem is None:
        return []
    return [
        f"repo sync: {problem}, so the commit hook can't block a scheduled run's move out of a path only Agnes "
        "keeps local-only (it warns instead). Scheduled runs refresh it when they take the Agnes lease, so check "
        "their logs for a lease or Agnes error; scoutctl repo sync refreshes it too"
    ]


def _age(delta: timedelta) -> str:
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 0)} min"
    if minutes < 48 * 60:
        return f"{minutes // 60} h"
    return f"{minutes // (24 * 60)} days"


def _check_delegate_mirrors(*, vault: Path, now: datetime | None) -> tuple[list[str], list[str]]:
    """Each delegate mirror's age, as (warnings, notes) (#550 V2c). Nothing for a vault that links none.

    Warns on a failed last sync, a push that didn't finish, and a mirror behind
    HEAD that no sync has tried for an hour (the schedule tick tries every 15 min).
    """
    if not (vault / ".scout-state" / "delegate-mirrors.json").exists():
        return [], []
    from scout.health import delegate_state_unchecked

    if delegate_state_unchecked():
        return [], ["delegate mirrors: checked outside runs (a run can't read the state's signing key)"]
    from scout.delegate_mirror import load_links
    from scout.repo_sync import RepoSyncError, git

    try:
        links = load_links(vault)
    except RepoSyncError as e:
        return [f"delegate mirrors: {e.message}"], []
    now = now or datetime.now(UTC)
    head = git(vault, "rev-parse", "--verify", "-q", "HEAD", check=False).stdout.strip() or None

    def when(stamp: str | None) -> datetime | None:
        try:
            return datetime.fromisoformat(stamp.replace("Z", "+00:00")) if stamp else None
        except ValueError:
            return None

    warnings: list[str] = []
    notes: list[str] = []
    for key, link in sorted(links.items()):
        synced = when(link.last_sync)
        notes.append(
            f"delegate mirror {key}: last synced {_age(now - synced)} ago"
            if synced
            else f"delegate mirror {key}: never synced"
        )
        if link.last_error is not None:
            warnings.append(
                f"delegate mirror {key}: the last sync failed ({link.last_error.get('code', 'unknown')}); "
                f"see why with: scoutctl delegate sync {key}"
            )
        elif link.pending_mirror is not None:
            warnings.append(f"delegate mirror {key}: a push didn't finish; the next sync checks the remote")
        else:
            tried = when(link.last_attempt) or synced
            if head is not None and link.last_vault != head and (tried is None or now - tried > timedelta(hours=1)):
                warnings.append(
                    f"delegate mirror {key}: behind HEAD, and no sync has tried for over an hour; is the schedule "
                    "tick running? (scoutctl delegate sync --all syncs now)"
                )
    return warnings, notes


def _check_delegate_markup_parser(*, vault: Path) -> list[str]:
    """A vault with a delegate inbox needs markdown-it-py with linkify-it-py in the engine's venv: without them
    every agent note edit is refused at accept ("can't be read here", #1043). An editable venv never picks up a
    dependency a `git pull` adds, so name the fix."""
    if not (vault / ".scout-state" / "delegate-inbox" / "state.json").exists():
        return []
    from scout.delegate_markup import parser_missing

    missing = parser_missing()
    if not missing:
        return []
    root = Path(__file__).resolve().parents[3]  # <plugin-root>/engine/scout/scripts/bootstrap_doctor.py
    return [
        f"delegate inboxes: the engine's venv lacks {' and '.join(missing)} (markdown-it-py[linkify]), which "
        "checks an agent's note edit, so every note edit is refused at accept. Install the engine's "
        f"dependencies: bash {root / 'scripts' / 'install-venv.sh'} --if-stale (Scout.app: update the app)"
    ]


def _check_delegate_inboxes(*, vault: Path, now: datetime | None) -> tuple[list[str], list[str]]:
    """Each delegate inbox at a glance, as (warnings, notes) (#550 V4b1). Nothing for a vault with no inbox."""
    if not (vault / ".scout-state" / "delegate-inbox" / "state.json").exists():
        return [], []
    from scout.health import delegate_state_unchecked

    if delegate_state_unchecked():
        return [], ["delegate inboxes: checked outside runs (a run can't read the state's signing key)"]
    from scout.delegate_inbox_sync import summary
    from scout.repo_sync import RepoSyncError

    try:
        inboxes = summary(vault, now=now)
    except RepoSyncError as e:
        return [f"delegate inboxes: {e.message}"], []
    now = now or datetime.now(UTC)
    warnings: list[str] = []
    notes: list[str] = []
    for key, box in inboxes.items():
        pulled = box["last_pull"]
        when = datetime.fromisoformat(pulled.replace("Z", "+00:00")) if pulled else None
        counts = ", ".join(f"{k} {v}" for k, v in box["outcomes"].items()) or "nothing applied yet"
        notes.append(
            f"delegate inbox {key}: last pulled {_age(now - when)} ago; {box['waiting']} wait; {counts}"
            if when
            else f"delegate inbox {key}: never pulled; {box['waiting']} wait"
        )
        if box["last_error"]:
            warnings.append(f"delegate inbox {key}: the last pull failed ({box['last_error']}); see why with: "
                            f"scoutctl inbox pull {key}")  # fmt: skip
        elif when is not None and now - when > timedelta(days=1):
            warnings.append(f"delegate inbox {key}: not pulled for over a day; is the schedule tick running? "
                            "(scoutctl inbox sync pulls now)")  # fmt: skip
        if box["untaken"]:
            warnings.append(f"delegate inbox {key}: {count(box['untaken'], 'file')} in its copies folder "
                            f"{were(box['untaken'])} never taken by a pull; ignored")  # fmt: skip
    from scout.repo_sync import git

    tracked = git(vault, "ls-files", "--", ".scout-inbox/agents", check=False).stdout.split()
    stray = [t for t in tracked if t != ".scout-inbox/agents/.gitignore" and not t.endswith("/taken.ledger")]
    if stray:
        warnings.append(
            f"delegate inboxes: {count(len(stray), 'copy file')} of what agents wrote "
            f"{'is' if len(stray) == 1 else 'are'} committed (from before V4b), "
            "and stay in the vault's git history even once untracked; untrack them, keeping the files: "
            "git rm -r -q --cached .scout-inbox/agents && git add .scout-inbox/agents && "
            "git commit -m 'inbox: untrack the copies'"
        )
    return warnings, notes


# --- long-running scoutctl processes (#928) -------------------------------------------

# A scoutctl process older than this is listed. The sign-ins (`auth setup-token | sign-in | login`) stop on
# their own long before it, so one this old was left by an engine without that limit, or its limit was
# raised; it holds the sign-in lock, so a new sign-in reports busy. Others (`mcp serve`) may run for days.
LONG_RUNNING_SCOUTCTL = timedelta(hours=2)
_SIGN_IN_VERBS = frozenset({"setup-token", "sign-in", "login"})
# The engine itself: its argv STARTS with scoutctl (or `-m scout[.cli]`), alone or after an interpreter or a
# shell and its flags (group 1; `-W ignore` and `-X utf8` take a value), as `run_progress` anchors its
# helpers. Python matches in any case: macOS's framework build runs as `…/Python.app/Contents/MacOS/Python`.
# A program that only mentions it (claude's prompt naming the fix, `bash -c 'until scoutctl …'`,
# `less …/scoutctl`) is not the engine. Groups 2 and 3 are the next two words, which may be anything.
_SCOUTCTL_RE = re.compile(
    r"^(?:(?:\S*/)?((?i:python)[0-9.]*|(?:ba|z|da|k)?sh)\s+(?:-[WX]\s+\S+\s+|-\S+\s+){0,4})?"
    + ENGINE_WORD
    + r"(?=\s|$)(?:\s+(\S+))?(?:\s+(\S+))?"
)
# `claude setup-token`, which takes no arguments: the CLI by name, a native build named by its version, or
# node/bun running its script. `claude "setup-token is stuck …"` is an interactive session given a prompt,
# not a sign-in, so it is left out.
_CLAUDE_SETUP_RE = re.compile(
    r"^(?:(?:\S*/)?(?:node|bun)\s+(?:-\S+\s+)*\S*claude\S*\s+|(?:\S*/)?(?:claude|[0-9]+\.[0-9]+\.[0-9]+)\s+)"
    r"setup-token\s*$"
)


@dataclass(frozen=True)
class ProcessRow:
    pid: int
    age: timedelta
    command: str
    ppid: int = 0


def _parse_etime(text: str) -> timedelta:
    """``ps``'s elapsed time, ``[[dd-]hh:]mm:ss``, as a timedelta. ValueError on anything else."""
    days = 0
    if "-" in text:
        head, text = text.split("-", 1)
        days = int(head)
    fields = text.split(":")
    if not 1 <= len(fields) <= 3 or not all(f.isdigit() for f in fields):
        raise ValueError(f"not a ps elapsed time: {text!r}")
    seconds = 0
    for f in fields:
        seconds = seconds * 60 + int(f)
    return timedelta(days=days, seconds=seconds)


def _list_processes() -> list[ProcessRow] | None:
    """Every process's pid, parent, age and command line, from ``ps`` (macOS and Linux); None when ps can't
    say. Pure read: nothing is signalled."""
    try:
        done = subprocess.run(
            ["ps", "-A", "-ww", "-o", "pid=,ppid=,etime=,command="],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    rows: list[ProcessRow] = []
    for line in done.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            rows.append(ProcessRow(int(parts[0]), _parse_etime(parts[2]), parts[3], ppid=int(parts[1])))
        except ValueError:
            continue
    return rows


def _engine_commands() -> dict[str, frozenset[str]]:
    """This engine's commands: each top-level name with the names under it (empty for a plain command).
    Built from the live Typer app, as ``manifest`` lists them; empty when it can't be built."""
    try:
        import typer.main

        from scout.cli import app as cli_app

        root = typer.main.get_command(cli_app)
        ctx = typer.Context(root)
        list_names, get_one = getattr(root, "list_commands", None), getattr(root, "get_command", None)
        if list_names is None or get_one is None:
            return {}
        tree: dict[str, frozenset[str]] = {}
        for name in list_names(ctx):
            command = get_one(ctx, name)
            under = getattr(command, "list_commands", None)
            tree[name] = frozenset(under(typer.Context(command)) if command is not None and under else ())
        return tree
    except Exception:  # noqa: BLE001 - only the words shown shrink to "scoutctl"
        return {}


def _shown_engine_command(m: re.Match[str], commands: dict[str, frozenset[str]]) -> str:
    """`scoutctl <command> [<subcommand>]`, naming only words that are this engine's commands: the rest of
    the line (paths, a note's name, a question for `ask`, a token) never reaches the doctor's output."""
    sub, verb = m.group(2), m.group(3)
    if sub not in commands:
        return "scoutctl"
    if verb in commands[sub]:
        return f"scoutctl {sub} {verb}"
    return f"scoutctl {sub}"


def _check_long_running_scoutctl(
    *,
    list_processes: Callable[[], list[ProcessRow] | None] | None = None,
    own_pid: int | None = None,
    threshold: timedelta = LONG_RUNNING_SCOUTCTL,
    commands: dict[str, frozenset[str]] | None = None,
) -> tuple[list[str], list[str]]:
    """scoutctl processes running longer than ``threshold``, oldest first, as (warnings, notes).

    A sign-in that old is a warning; any other scoutctl is a note with its pid, age and command name, never
    the rest of its command line. A shell or python that runs the same scoutctl command as its child (a
    wrapper that didn't exec) is left out for that child; any other scoutctl parent is listed on its own. A
    `claude setup-token` that old with no scoutctl as its parent (a setup whose scoutctl is gone, or one run
    by hand) is a note too. Read-only: it names the pid for the owner and never stops anything.
    """
    rows = (list_processes or _list_processes)()
    if rows is None:
        return [], ["couldn't list running processes to look for long-running scoutctl commands"]
    own = os.getpid() if own_pid is None else own_pid
    engine: dict[int, re.Match[str]] = {}
    for row in rows:
        if row.pid != own and (m := _SCOUTCTL_RE.match(row.command)):
            engine[row.pid] = m
    wrappers = {
        row.ppid
        for row in rows
        if row.pid in engine
        and (parent := engine.get(row.ppid)) is not None
        and parent.group(1) is not None
        and parent.group(2, 3) == engine[row.pid].group(2, 3)
    }
    names = _engine_commands() if commands is None else commands
    warnings: list[str] = []
    notes: list[str] = []
    for row in sorted(rows, key=lambda r: r.age, reverse=True):
        if row.pid == own or row.age < threshold:
            continue
        m = engine.get(row.pid)
        if m is None:
            if row.ppid not in engine and _CLAUDE_SETUP_RE.match(row.command):
                notes.append(
                    f"a claude setup-token has been waiting {_age(row.age)} with no scoutctl around it (pid "
                    f"{row.pid}: claude setup-token): a sign-in left open. Close its terminal tab, or stop pid "
                    f"{row.pid} yourself"
                )
            continue
        if row.pid in wrappers:
            continue
        shown = _shown_engine_command(m, names)
        if m.group(2) == "auth" and m.group(3) in _SIGN_IN_VERBS:
            warnings.append(
                f"a scoutctl sign-in has been waiting {_age(row.age)} (pid {row.pid}: {shown}). It holds the "
                "sign-in lock, so a new sign-in reports busy: finish it or close its terminal tab, or stop "
                f"pid {row.pid} yourself"
            )
        else:
            notes.append(f"long-running scoutctl process: pid {row.pid}, running {_age(row.age)}: {shown}")
    return warnings, notes


def run_doctor(
    *, vault: Path, check_jobs: bool = True, home: Path | None = None, now: datetime | None = None
) -> DoctorReport:
    """Run all doctor checks against ``vault``. Pure read.

    ``now`` pins the run-health clock (tests and the contract fixture); default is the real time.
    """
    errors: list[str] = []
    warnings: list[str] = []
    notes: list[str] = []
    home = home or Path.home()

    if not vault.is_dir():
        if vault.exists():
            errors.append(f"vault path is not a directory: {vault}")
        else:
            errors.append(f"vault directory missing: {vault}")
        return DoctorReport(severity=Severity.RED, errors=errors)

    # schedule.yaml must exist and parse.
    schedule_path = vault / ".scout-state" / "schedule.yaml"
    if not schedule_path.exists():
        errors.append(f"missing schedule.yaml at {schedule_path}")
    else:
        # As the tick loads it: one slot it refuses stops every schedule, though the YAML parses.
        schedule_problem = schedule_load_problem(schedule_path)
        if schedule_problem is not None:
            errors.append(f"schedule.yaml invalid: {schedule_problem}")

    # scout-config.yaml must record version stamps.
    config_path = vault / "scout-config.yaml"
    if not config_path.exists():
        errors.append(f"missing scout-config.yaml at {config_path}")
    elif problem := config_load_problem(vault):
        errors.append(f"scout-config.yaml invalid: {problem}")
    else:
        cfg = yaml.safe_load(read_config_text(config_path)) or {}
        plugin = cfg.get("plugin")
        if not isinstance(plugin, dict):
            plugin = {}
        if not plugin.get("version_at_last_setup"):
            errors.append("scout-config.yaml: plugin.version_at_last_setup missing")
        if not plugin.get("version_at_last_update"):
            errors.append("scout-config.yaml: plugin.version_at_last_update missing")

    # Cat-1 files must exist with non-zero content.
    for rel in _REQUIRED_CAT1_FILES:
        path = vault / rel
        if not path.exists():
            errors.append(f"cat-1 file missing: {rel}")
        elif path.stat().st_size == 0:
            errors.append(f"cat-1 file empty: {rel}")

    warnings.extend(_check_vault_history(vault=vault))

    # Snapshots present?
    snapshot_dir = vault / ".scout-state" / "last-assembled"
    for name in BRAIN_KINDS:
        snap = snapshot_dir / f"{name}.md"
        if not snap.exists():
            warnings.append(f"snapshot missing: {snap.relative_to(vault)}")
    # A live brain file missing (yellow): the runs it drives go without their
    # instructions. Engines up to v0.18.22 recorded a brain kind new to the vault
    # (RESPOND.md) as installed without writing it; the next upgrade installs it.
    for name in BRAIN_KINDS:
        if not (vault / f"{name}.md").exists():
            warnings.append(_missing_brain_warning(vault, f"{name}.md"))

    # Pending brain-file sidecars (yellow): upgrades skip that file, so it is
    # not receiving plugin changes until the sidecar is resolved.
    pending = pending_brain_sidecars(vault)
    for sidecar_name in pending:
        live_name = sidecar_name.removesuffix(".proposed-merge")
        if _has_markers(vault / sidecar_name):
            # A merge with conflicts: it already holds the vault's version.
            how = f"(e.g. `mv {sidecar_name} {live_name}` and remove any conflict markers)"
        else:
            # The plugin's whole version, proposed because live wasn't the
            # plugin's: moving it into place drops the vault's brain.
            how = (
                f"(review `diff {live_name} {sidecar_name}` and copy in what you want; "
                f"`mv` would replace the vault's {live_name} with the plugin's version)"
            )
        warnings.append(
            f"{sidecar_name} pending — upgrades leave {live_name} as is until it is resolved: "
            f"make {live_name} the version you want {how}, then `scoutctl bootstrap resolve {live_name}`"
        )
    # A live brain file with conflict markers: an unfinished merge is running,
    # and upgrades hold the file until the markers are gone.
    for kind in BRAIN_KINDS:
        live_name = f"{kind}.md"
        if _has_markers(vault / live_name):
            warnings.append(
                f"{live_name} has conflict markers (<<<<<<< / >>>>>>>) from an unfinished merge — "
                f"upgrades leave {live_name} as is until they are removed"
            )
    # A sidecar removed without `bootstrap resolve`: the proposal behind it is
    # still on record, so the next upgrade merges or proposes from the old base.
    for kind in BRAIN_KINDS:
        live_name = f"{kind}.md"
        proposed = snapshot_dir / PROPOSED_DIR / live_name
        live = vault / live_name
        if sidecar_name_for(kind) in pending or not proposed.exists() or not live.exists():
            continue
        if proposed.read_bytes() != live.read_bytes():
            warnings.append(
                f"{sidecar_name_for(kind)} was removed without `scoutctl bootstrap resolve {live_name}` — "
                f"if {live_name} is your resolution, run it; otherwise the next upgrade proposes the change again"
            )
    # A parser.py sidecar an older engine left (yellow) still blocks the next upgrade.
    for rel in _LEGACY_SIDECAR_FILES:
        sidecar = vault / f"{rel}.proposed-merge"
        if sidecar.exists():
            warnings.append(
                f"unresolved merge conflict in {rel}.proposed-merge — resolve and "
                f"`mv {rel}.proposed-merge {rel}` before re-running /scout-update"
            )

    # Hand-edit backups (yellow but informational). Upgrades no longer write
    # them — vault edits are kept or parked under .scout-state/drift/ — but a
    # vault can still hold ones an older engine left.
    for bak in vault.glob("run-*.sh.bak.*"):
        warnings.append(f"runner backup present: {bak.name} (hand-edit detected on prior update)")

    try:  # brain drift and the phases.local/ overlay (#929)
        brain_warnings, brain_notes = _check_brain_drift(vault=vault)
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        brain_warnings, brain_notes = [], [f"could not measure brain drift: {e}"]
    warnings.extend(brain_warnings)
    notes.extend(brain_notes)

    warnings.extend(_check_custom_connectors(vault=vault))
    warnings.extend(_check_connectors_enabled(vault=vault))
    warnings.extend(_check_wrap_channels(vault=vault))
    warnings.extend(_check_heartbeat_config(vault=vault))
    try:
        config_warnings, config_notes = _check_config_settings(vault=vault)
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        config_warnings, config_notes = [], [f"could not check scout-config.yaml's settings: {type(e).__name__}"]
    warnings.extend(config_warnings)
    notes.extend(config_notes)
    try:
        budget_warnings, budget_notes = _check_budget_limits(vault=vault, now=now)
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        budget_warnings, budget_notes = [], [f"could not check the spending limit: {type(e).__name__}"]
    warnings.extend(budget_warnings)
    notes.extend(budget_notes)
    warnings.extend(_check_action_items_size(vault=vault))
    warnings.extend(_check_backlog_lint(vault=vault))
    warnings.extend(_check_action_items_conflicts(vault=vault))
    warnings.extend(_check_scout_tz(vault=vault))
    warnings.extend(_check_windows_drive(vault=vault))
    warnings.extend(_check_lab_migration(vault=vault, now=now))
    warnings.extend(_check_undo_leftovers(vault=vault))
    try:  # the vault's git store and Scout's own state folders, each against a threshold (#923)
        from scout import vault_maintenance

        warnings.extend(vault_maintenance.doctor_warnings(vault, now=now))
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        notes.append(f"could not check the size of the vault's git store and Scout's state folders: {e}")
    try:  # each JSONL log under .scout-logs and .scout-state against a threshold (#939)
        from scout import log_retention

        log_warnings, log_notes = log_retention.doctor_report(vault, now=now)
        warnings.extend(log_warnings)
        notes.extend(log_notes)
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        notes.append(f"could not check the size of Scout's logs: {e}")
    meta: dict[str, WarningMeta] = {}

    def protection(found: list[str]) -> list[str]:
        """Warnings about run protection itself (scout.doctor_triage.PROTECTION): never reviewable."""
        from scout.doctor_triage import PROTECTION

        meta.update(dict.fromkeys(found, PROTECTION))
        return found

    warnings.extend(protection(_check_privacy_config(vault=vault)))
    warnings.extend(protection(_check_privacy_audit(vault=vault, now=now)))
    for line in _check_kb_lint_config(vault=vault):
        # A lint config that can't be read blocks nothing: a run could break it on purpose (#717 review).
        warnings.extend(protection([line]) if "can't be read" in line else [line])
    warnings.extend(protection(_check_repo_sync_host_cache(vault=vault, now=now)))
    try:
        warnings.extend(protection(_check_lab_unverified_comments(vault=vault)))
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        notes.append(f"could not check the Lab's owner comments: {e}")
    notes.extend(_check_kb_interactive(vault=vault))
    notes.extend(_check_kb_search_rg(home=home))
    try:  # the MCP server's engine against the vault's (#946)
        from scout import mcp_handshake

        mcp_warnings, mcp_notes = mcp_handshake.doctor_check(home=home, vault=vault)
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        mcp_warnings, mcp_notes = [], [f"MCP server: could not compare its engine with the vault's: {e}"]
    warnings.extend(mcp_warnings)
    notes.extend(mcp_notes)
    notes.extend(_check_fact_check_skips(vault=vault, now=now))
    try:
        notes.extend(_check_engine_errors(vault=vault, now=now))
    except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
        notes.append(f"could not read the engine error log: {type(e).__name__}")
    delegate_warnings, delegate_notes = _check_delegate_mirrors(vault=vault, now=now)
    warnings.extend(delegate_warnings)
    notes.extend(delegate_notes)
    inbox_warnings, inbox_notes = _check_delegate_inboxes(vault=vault, now=now)
    warnings.extend(inbox_warnings)
    notes.extend(inbox_notes)
    warnings.extend(_check_delegate_markup_parser(vault=vault))
    timeout_warnings, timeout_notes = _check_run_timeouts(vault=vault, now=now)
    warnings.extend(timeout_warnings)
    notes.extend(timeout_notes)
    warnings.extend(protection(_check_run_limits(vault=vault, now=now)))

    # Plugin-file drift and privacy drift apart (#717 review): a run can make the drift scan fail (chmod 000 on
    # a managed file), and that must neither take the privacy findings with it nor leave a line a review hides.
    try:
        drift_warnings, drift_notes = _check_plugin_drift(vault=vault)
    except OSError as e:
        drift_warnings, drift_notes = protection([f"could not check vault drift: {e}"]), []
    warnings.extend(drift_warnings)
    notes.extend(drift_notes)
    # Vault-local runners and scripts that read around the privacy labels (#453), grouped by rule (#505).
    groups: list[WarningGroup] = []
    try:
        privacy_warnings, groups, privacy_meta = _privacy_drift_warnings(vault)
        meta.update(privacy_meta)
    except OSError as e:
        privacy_warnings = protection([f"privacy: could not check the vault's scripts and runners: {e}"])
    warnings.extend(privacy_warnings)

    # Live scheduled jobs: launchd on macOS, the scout-managed crontab block on
    # Linux (#449; launchctl on Linux only ever warned, so every Linux install was yellow).
    if check_jobs:
        job_errors, job_warnings = _check_scheduled_jobs(home=home, vault=vault)
        errors.extend(job_errors)
        warnings.extend(job_warnings)

    # Scheduler scoutctl path — verify the path baked into the installed plist
    # (macOS) or cron block (Linux) actually points to an executable scoutctl
    # and isn't trapped in a TCC-protected directory.
    if check_jobs:
        bin_errors, bin_warnings = _check_scheduler_bin_path(home=home, vault=vault)
        errors.extend(bin_errors)
        warnings.extend(bin_warnings)
        # Interactive/session scoutctl reachability (separate from the plist).
        _, shim_warnings = _check_scoutctl_shim(home=home)
        warnings.extend(shim_warnings)
        # Engine pointer vs. what's actually installed (plist, on-disk scoutctl).
        _, pointer_warnings = _check_engine_pointer(home=home, vault=vault)
        warnings.extend(pointer_warnings)
        # scoutctl commands left running for hours (#928): pid, age and command, read from ps; nothing is stopped.
        try:
            long_warnings, long_notes = _check_long_running_scoutctl()
        except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
            long_warnings, long_notes = [], [f"couldn't look for long-running scoutctl commands: {e}"]
        warnings.extend(long_warnings)
        notes.extend(long_notes)
        # The agent CLIs the runners launch, one per runtime the schedule uses (spec 2026-11-13 §8.9).
        # Gated with the other host-runtime checks: they inspect this machine's binaries, not the vault's content.
        runtimes, runtime_warnings, runtime_notes = _scheduled_runtimes(vault=vault)
        warnings.extend(runtime_warnings)
        notes.extend(runtime_notes)
        for runtime_id, slots in runtimes.items():
            if runtime_id == "claude-code":
                bin_errors, bin_warnings = _check_runner_claude_bin(vault=vault)
            else:
                bin_errors, bin_warnings = _check_runtime_bin(runtime=runtime_id, slots=slots)
            errors.extend(bin_errors)
            warnings.extend(bin_warnings)
        # Whether that claude loads Scout's privacy hooks, from the runners' last gate probe.
        probe_warnings, probe_notes = _check_gate_probe(vault=vault)
        warnings.extend(protection(probe_warnings))
        notes.extend(probe_notes)
        # Which programs Claude Code's shell snapshot runs for a run's grep and find, against what the gate models.
        if "claude-code" in runtimes:
            from scout.kb import shell_shadows

            shadow_warnings, shadow_notes = shell_shadows.check(home)
            warnings.extend(protection(shadow_warnings))
            notes.extend(shadow_notes)
        # Whether those runs are kept from writing what decides which gates run (OS write sandbox, Phase 1c).
        sandbox_warnings, sandbox_notes = _check_run_sandbox(vault=vault, home=home)
        warnings.extend(protection(sandbox_warnings))
        notes.extend(sandbox_notes)
        if "claude-code" in runtimes:
            folder_warnings, link_warnings = _check_plugin_folders(vault=vault, home=home)
            warnings.extend(protection(folder_warnings))
            warnings.extend(link_warnings)
        # How those runs sign in, per runtime. Claude Code: the interactive login or a stored long-lived token.
        for runtime_id, slots in runtimes.items():
            if runtime_id == "claude-code":
                try:
                    auth_warnings, auth_notes = _check_claude_auth(home=home, vault=vault, now=now)
                except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
                    auth_warnings, auth_notes = [], [f"could not check how scheduled runs sign in to Claude: {e}"]
            elif _in_run() and _uses_run_home(runtime_id):
                # A run can't read any run template (#889 review, B1): the doctor checks it outside runs.
                auth_notes = [f"{runtime_id}'s run template isn't checked inside a run, which can't read it"]
                try:
                    auth_warnings = _check_runtime_modes(vault=vault, runtime=runtime_id, slots=slots)
                except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
                    auth_warnings = []
                    auth_notes.append(f"could not check which kinds of run {runtime_id} has: {e}")
            else:
                try:
                    auth_warnings, auth_notes = _check_runtime_auth(runtime=runtime_id, slots=slots)
                except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
                    auth_warnings, auth_notes = [], [f"could not check how scheduled runs sign in to {runtime_id}: {e}"]
                try:
                    auth_warnings = _check_runtime_install(runtime=runtime_id, slots=slots) + auth_warnings
                except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
                    auth_notes = [*auth_notes, f"could not check {runtime_id}'s run template: {e}"]
                try:
                    auth_warnings = _check_runtime_modes(vault=vault, runtime=runtime_id, slots=slots) + auth_warnings
                except Exception as e:  # noqa: BLE001 - a bug here must not break the doctor
                    auth_notes = [*auth_notes, f"could not check which kinds of run {runtime_id} has: {e}"]
            warnings.extend(auth_warnings)
            notes.extend(auth_notes)

    # Run health sits beside the install verdict, never inside it (D2).
    from scout import health

    try:
        run_health: RunHealth | None = health.evaluate(vault, now=now, home=home)
    except Exception as e:  # noqa: BLE001 - a health-evaluator bug must not break the doctor
        run_health = None
        notes.append(f"run health could not be evaluated: {e}")

    # Rank every warning by risk and set aside the ones the owner reviewed (R13): those count for nothing.
    from scout import doctor_triage

    triage = doctor_triage.apply(vault, warnings, meta, home=home)
    open_set = set(triage.open_warnings)
    warnings = triage.open_warnings
    groups = [g for g in groups if g.summary in open_set]
    if errors:
        return DoctorReport(
            severity=Severity.RED,
            errors=errors,
            warnings=warnings,
            notes=notes,
            run_health=run_health,
            warning_groups=groups,
            warning_triage=triage.entries,
        )
    if warnings:
        return DoctorReport(
            severity=Severity.YELLOW,
            warnings=warnings,
            notes=notes,
            run_health=run_health,
            warning_groups=groups,
            warning_triage=triage.entries,
        )
    return DoctorReport(severity=Severity.GREEN, notes=notes, run_health=run_health, warning_triage=triage.entries)
