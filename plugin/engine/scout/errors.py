"""Scout engine exception hierarchy and exit code contract.

Each ScoutError subclass maps to a specific exit code. The CLI
layer converts exceptions to exit codes + stderr messages.
Scout-app decodes exit codes back into specific Swift error cases.
"""

from __future__ import annotations

import traceback
from pathlib import Path


class ScoutError(Exception):
    """Base for all scout-specific errors."""

    exit_code = 1


class ConfigError(ScoutError):
    """Invalid or missing configuration."""

    exit_code = 10


class DataDirError(ScoutError):
    """SCOUT_DATA_DIR unset, invalid, or inaccessible."""

    exit_code = 11


class SchemaVersionMismatch(ScoutError):
    """Data dir schema version does not match engine expectation."""

    exit_code = 12

    def __init__(self, have: int, want: int) -> None:
        super().__init__(
            f"Data dir at schema v{have}; engine expects v{want}. "
            f"Run: scoutctl migrate data-dir --from {have} --to {want}"
        )
        self.have = have
        self.want = want


class KBError(ScoutError):
    """Knowledge-base query failure."""

    exit_code = 20


class KBSchemaError(KBError):
    """Raised when the knowledge-base schema YAML is missing or malformed."""


class ActionItemError(ScoutError):
    """Action-item operation failure: bad arguments, a write error, or a
    comment selector that matches no comment or several. A stale comment
    selector stays here (exit 21): backfilling prefixes can't fix it."""

    exit_code = 21


class ActionItemNotFound(ActionItemError):
    """No task matched the --subject or --by-id selector."""

    exit_code = 22


class ActionItemAmbiguous(ActionItemError):
    """The --subject or --by-id selector matched more than one task."""

    exit_code = 23


class LabError(ScoutError):
    """Lab operation failure: a malformed or hand-edited front page, an
    unknown thread, question or experiment ID, or an argument the format
    can't carry. The message names the heading or ID so the owner can fix
    the file; the lab never rewrites a page it can't parse."""

    exit_code = 2


class QuestionError(ScoutError):
    """Questions failure: an unreadable state file, an answers inbox the engine will not write (layout v1),
    or an unknown question id. The message says what to fix; nothing is overwritten."""

    exit_code = 2


class ExternalProcessError(ScoutError):
    """Subprocess (git, claude, launchctl) failed."""

    exit_code = 30


class ContractViolation(ScoutError):
    """Manifest missing a required feature flag."""

    exit_code = 40


_PACKAGE_DIR = Path(__file__).resolve().parent


def error_site(exc: BaseException) -> str:
    """Where ``exc`` was raised, for a log line that must not carry its text.

    ``RuntimeError at kb/usage/match.py:20 in vault_rel``: the type, then the innermost frame inside
    the engine as a package-relative path, line and function. The type alone when no frame is the
    engine's. Never the message, which can name a file or a person, and never a directory outside
    the package.
    """
    name = type(exc).__name__
    for frame in reversed(traceback.extract_tb(exc.__traceback__)):
        try:
            rel = Path(frame.filename).resolve().relative_to(_PACKAGE_DIR)
        except (OSError, ValueError, RuntimeError):  # RuntimeError: a symlink loop, Python 3.12 and older
            continue
        return f"{name} at {rel.as_posix()}:{frame.lineno} in {frame.name}"
    return name
