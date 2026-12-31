"""Helper for `scoutctl schedule install-cron [--uninstall]`.

Linux-side scheduling: writes a managed block (between
``# >>> scout-managed >>>`` and ``# <<< scout-managed <<<`` markers) to
the user's crontab. Atomic rewrite via NamedTemporaryFile so a failed
``crontab`` apply leaves the original crontab intact, and nothing is written
unless the crontab that is there now could be read: installing replaces the
whole table, so an unread one would be lost.
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from scout import config as scout_config
from scout import paths, safe_write

TEMPLATE = Path(__file__).parent.parent / "defaults" / "cron-managed-block.tmpl"
BLOCK_OPEN = "# >>> scout-managed >>>"
BLOCK_CLOSE = "# <<< scout-managed <<<"


# The placeholders __LIKE_THIS__ of the template.
_PLACEHOLDER = re.compile(r"__[A-Z]+(?:_[A-Z]+)*__")

# What `crontab -l` prints for a user who has none (it exits 1, as it does for every other failure).
# Vixie cron, cronie, systemd-cron, macOS: "no crontab for alex". BusyBox: "can't open 'alex': No such file …".
_HAS_NO_CRONTAB = re.compile(r"\bno crontab for\b|\bcan't open '[^']*': No such file or directory", re.IGNORECASE)


class CrontabApplyError(Exception):
    """Raised when the crontab can't be read or replaced, or there is no `crontab` command."""


NO_CRONTAB = (
    "there is no `crontab` command, and Scout's scheduled runs start from your crontab. Install cron "
    "(Debian, Ubuntu: `sudo apt install cron`; Fedora, RHEL, Arch: the `cronie` package), make sure its "
    "service is running, and try again"
)


CRON_STOPPED = (
    "Cron is installed but doesn't seem to be running, so no scheduled run will start. Start it: "
    "`sudo systemctl enable --now cron` (`crond` on Fedora, `cronie` on Arch), or `sudo service cron start` "
    "where there is no systemd, as on some WSL setups."
)
_CRON_DAEMONS = frozenset({"cron", "crond", "fcron"})


def cron_service_running(proc: Path = Path("/proc"), usr: Path = Path("/usr")) -> bool | None:
    """Is a cron service running on this Linux computer? None when its processes can't be read.

    systemd-cron has no daemon of its own: systemd starts the jobs, from what its generator writes.
    """
    if any((usr / lib / "systemd/system-generators/systemd-crontab-generator").exists() for lib in ("lib", "libexec")):
        return None
    try:
        (proc / "1" / "comm").read_text(encoding="utf-8")  # hidden when /proc shows only one's own processes
        pids = [entry for entry in proc.iterdir() if entry.name.isdigit()]
    except OSError:
        return None
    for pid in pids:
        try:
            if (pid / "comm").read_text(encoding="utf-8").strip() in _CRON_DAEMONS:
                return True
        except OSError:  # it ended meanwhile
            continue
    return False


def _run_crontab(arg: str) -> subprocess.CompletedProcess[bytes]:
    # Bytes, not text: the user's own lines go back exactly as they came, whatever their encoding.
    # LC_ALL=C: the "no crontab" message is matched in English.
    try:
        return subprocess.run(["crontab", arg], capture_output=True, check=False, env={**os.environ, "LC_ALL": "C"})
    except OSError as e:
        if isinstance(e, FileNotFoundError):
            raise CrontabApplyError(NO_CRONTAB) from e
        raise CrontabApplyError(f"the `crontab` command could not run: {e}") from e


def _message(proc: subprocess.CompletedProcess[bytes]) -> str:
    """What ``crontab`` said, on one line."""
    return " ".join((proc.stderr or proc.stdout or b"").decode("utf-8", "replace").split())


def has_no_crontab(message: str) -> bool:
    """Does this output of a failed ``crontab -l`` say that the user has no crontab?

    Any other failure (cron.deny, a full disk, a broken install) says nothing about what the table holds.
    """
    return bool(_HAS_NO_CRONTAB.search(message))


def _list_crontab() -> str:
    """Return the current crontab, or "" if the user has none. Raises if it can't be read."""
    proc = _run_crontab("-l")
    if proc.returncode == 0:
        return proc.stdout.decode("utf-8", "surrogateescape")
    message = _message(proc)
    if has_no_crontab(message):
        return ""
    raise CrontabApplyError(
        f"could not read your crontab, so it was left as it is (`crontab -l` exited {proc.returncode}: "
        f"{message or 'no output'}). Once `crontab -l` works in a terminal, try again"
    )


def _apply_crontab(content: str) -> None:
    """Apply the new crontab via temp-file. Atomic from user's perspective."""
    with tempfile.NamedTemporaryFile(mode="wb", suffix=".cron", delete=False) as tf:
        tf.write(content.encode("utf-8", "surrogateescape"))
        path = tf.name
    try:
        proc = _run_crontab(path)
        if proc.returncode != 0:
            raise CrontabApplyError(f"crontab apply failed (rc={proc.returncode}): {_message(proc) or '(no output)'}")
    finally:
        if os.path.exists(path):
            os.unlink(path)


def _template_patterns() -> list[re.Pattern[str]]:
    """One pattern per line between the template's markers, matching that line for any home, vault and engine.

    The job lines also match the ones written before #271, which had no SCOUT_DATA_DIR line above them.
    """
    lines = TEMPLATE.read_text(encoding="utf-8").splitlines()
    inner = lines[lines.index(BLOCK_OPEN) + 1 : lines.index(BLOCK_CLOSE)]
    return [re.compile(".+".join(re.escape(part) for part in _PLACEHOLDER.split(line))) for line in inner]


def _count_leading_managed(lines: list[str], patterns: list[re.Pattern[str]]) -> int:
    """How many of the first ``lines`` are Scout's: the template's lines, in its order, some possibly missing."""
    count = 0
    left = list(patterns)
    for line in lines:
        hit = next((i for i, pattern in enumerate(left) if pattern.fullmatch(line.strip())), None)
        if hit is None:
            break
        del left[: hit + 1]
        count += 1
    return count


def _strip_managed_block(text: str) -> str:
    """Remove every ``# >>> scout-managed >>>`` ... ``# <<< scout-managed <<<`` block.

    A marker without its partner (a hand edit) says nothing about where the
    block ended, so only the lines next to it that Scout itself writes go with
    it. Every other line stays: a user's job is never removed on a guess.
    """
    # Not splitlines(): that also breaks a user's line at a form feed or a Unicode line separator.
    lines = text.split("\n")
    marks = [line.strip() for line in lines]
    patterns = _template_patterns()
    out: list[str] = []
    i = 0
    while i < len(lines):
        if marks[i] == BLOCK_OPEN:
            end = next((j for j in range(i + 1, len(lines)) if marks[j] in (BLOCK_OPEN, BLOCK_CLOSE)), len(lines))
            if end < len(lines) and marks[end] == BLOCK_CLOSE:
                i = end + 1
            else:
                i += 1 + _count_leading_managed(lines[i + 1 : end], patterns)
            continue
        if marks[i] == BLOCK_CLOSE:
            managed = _count_leading_managed(out[::-1], patterns[::-1])
            del out[len(out) - managed :]
        else:
            out.append(lines[i])
        i += 1
    return "\n".join(out)


def _cron_word(path: Path) -> str:
    """``path`` as one word of a cron command.

    cron hands the command to the shell, so a space would split it; before
    that, cron itself turns an unescaped ``%`` into a newline.
    """
    return shlex.quote(str(path)).replace("%", "\\%")


def _render_block(home: Path, vault: Path) -> str:
    """Render the cron-managed-block template for ``home`` and ``vault``.

    The scoutctl path is the console script beside the interpreter running
    this command (see ``install_schedule_plist.resolve_scoutctl_bin`` for
    details) — same single source of truth as the macOS plist. Like the plists,
    the block points at the bootstrapped vault and exports it as
    ``SCOUT_DATA_DIR`` (#271); an env line takes its value verbatim. The
    scoutctl path stays unquoted: the doctor reads it as the command's first
    field (no whitespace in it, as before).
    """
    from scout.scripts.install_schedule_plist import resolve_scoutctl_bin

    return (
        TEMPLATE.read_text(encoding="utf-8")
        .replace("__USER_HOME__", str(home))
        .replace("__SCOUTCTL_BIN__", str(resolve_scoutctl_bin()))
        .replace("__HEARTBEAT__", _cron_word(vault / "scripts" / "heartbeat.sh"))
        .replace("__CRON_LOG__", _cron_word(vault / ".scout-logs" / "cron.log"))
        .replace("__SCOUT_DIR__", str(vault))
    )


def _backup(previous: str, backup_dir: Path) -> None:
    """Write the prior crontab to ~/.crontab.scout-bak.YYYY-MM-DD.

    Written before the new one is applied, so a crash between the two never
    leaves a replaced crontab without its backup. Best-effort: failures here are
    logged but do not propagate.
    Same-day reruns overwrite the backup — only the most recent state is kept.
    An empty crontab is not backed up: there is nothing to restore, and the file
    may hold an earlier table from the same day.
    """
    if not previous.strip():
        return
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        # Configured-zone date (scout.config.today) so the backup suffix
        # agrees with every other daily stamp (#207).
        today = scout_config.today().isoformat()
        safe_write.atomic_write_bytes(
            backup_dir / f".crontab.scout-bak.{today}", previous.encode("utf-8", "surrogateescape")
        )
    except OSError as e:
        # Best-effort — don't stop the install over the backup.
        import sys

        print(f"warning: failed to write crontab backup: {e}", file=sys.stderr)


def install_cron(*, home: Path, backup_dir: Path | None = None, vault: Path | None = None) -> None:
    """Install or replace the scout-managed block in the user's crontab."""
    backup_dir = backup_dir or home
    previous = _list_crontab()
    stripped = _strip_managed_block(previous)
    block = _render_block(home, vault or paths.default_vault(home))
    if stripped.strip():
        # Has user content — ensure trailing newline before the block.
        if not stripped.endswith("\n"):
            stripped += "\n"
        new_content = stripped + block
    else:
        # No user content — just write the block clean.
        new_content = block
    if not new_content.endswith("\n"):
        new_content += "\n"
    _backup(previous, backup_dir)
    _apply_crontab(new_content)


def uninstall_cron(*, home: Path, backup_dir: Path | None = None) -> None:
    """Remove the scout-managed block from the user's crontab."""
    backup_dir = backup_dir or home
    previous = _list_crontab()
    stripped = _strip_managed_block(previous)
    if stripped == previous:
        return  # nothing to do
    _backup(previous, backup_dir)
    _apply_crontab(stripped)
