"""Helper for `scoutctl schedule install-cron [--uninstall]`.

Linux-side scheduling: writes a managed block (between
``# >>> scout-managed >>>`` and ``# <<< scout-managed <<<`` markers) to
the user's crontab. Atomic rewrite via NamedTemporaryFile so a failed
``crontab`` apply leaves the original crontab intact.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from pathlib import Path

from scout import config as scout_config
from scout import layout, paths, safe_write

TEMPLATE = Path(__file__).parent.parent / "defaults" / "cron-managed-block.tmpl"
BLOCK_OPEN = "# >>> scout-managed >>>"
BLOCK_CLOSE = "# <<< scout-managed <<<"


class CrontabApplyError(Exception):
    """Raised when `crontab <tmpfile>` returns nonzero, or there is no `crontab` command."""


NO_CRONTAB = (
    "there is no `crontab` command, and Scout's scheduled runs start from your crontab. Install cron "
    "(Debian, Ubuntu: `sudo apt install cron`; Fedora, RHEL, Arch: the `cronie` package), make sure its "
    "service is running, and try again"
)


def _run_crontab(arg: str) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(["crontab", arg], capture_output=True, text=True, check=False)
    except FileNotFoundError as e:
        raise CrontabApplyError(NO_CRONTAB) from e


def _list_crontab() -> str:
    """Return current crontab content, or "" if user has none."""
    proc = _run_crontab("-l")
    if proc.returncode == 0:
        return proc.stdout
    return ""


def _apply_crontab(content: str) -> None:
    """Apply the new crontab via temp-file. Atomic from user's perspective."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=".cron", delete=False, encoding="utf-8") as tf:
        tf.write(content)
        path = tf.name
    try:
        proc = _run_crontab(path)
        if proc.returncode != 0:
            raise CrontabApplyError(
                f"crontab apply failed (rc={proc.returncode}): {proc.stderr or proc.stdout or '(no output)'}"
            )
    finally:
        if os.path.exists(path):
            os.unlink(path)


def _strip_managed_block(text: str) -> str:
    """Remove existing ``# >>> scout-managed >>>`` ... ``# <<< scout-managed <<<`` block.

    If the close marker is missing (corrupt state), returns the original text
    unchanged rather than silently eating the rest of the file.
    """
    if BLOCK_OPEN in text and BLOCK_CLOSE not in text:
        # Corrupt managed block — leave crontab untouched rather than truncate.
        return text
    lines = text.splitlines()
    out: list[str] = []
    in_block = False
    for line in lines:
        if line.strip() == BLOCK_OPEN:
            in_block = True
            continue
        if line.strip() == BLOCK_CLOSE:
            in_block = False
            continue
        if not in_block:
            out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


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
        .replace("__HEARTBEAT__", _cron_word(vault / layout.for_vault(vault).script("heartbeat.sh")))
        .replace("__CRON_LOG__", _cron_word(vault / ".scout-logs" / "cron.log"))
        .replace("__SCOUT_DIR__", str(vault))
    )


def _backup(previous: str, backup_dir: Path) -> None:
    """Write the prior crontab to ~/.crontab.scout-bak.YYYY-MM-DD.

    Best-effort: failures here are logged but do not propagate, since the
    crontab has already been successfully applied by the time we get here.
    Same-day reruns overwrite the backup — only the most recent state is kept.
    """
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        # Configured-zone date (scout.config.today) so the backup suffix
        # agrees with every other daily stamp (#207).
        today = scout_config.today().isoformat()
        safe_write.atomic_write_text(backup_dir / f".crontab.scout-bak.{today}", previous)
    except OSError as e:
        # Best-effort — don't mask the successful crontab apply.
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
    _apply_crontab(new_content)
    _backup(previous, backup_dir)


def uninstall_cron(*, home: Path, backup_dir: Path | None = None) -> None:
    """Remove the scout-managed block from the user's crontab."""
    backup_dir = backup_dir or home
    previous = _list_crontab()
    stripped = _strip_managed_block(previous)
    if stripped == previous:
        return  # nothing to do
    _apply_crontab(stripped)
    _backup(previous, backup_dir)
