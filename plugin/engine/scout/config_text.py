"""The text of the vault's scout-config.yaml, even when some of it isn't valid UTF-8.

One bad byte (an editor that saved the file as Latin-1, a damaged disk) must not stop runs, and must not swap the
owner's settings for the defaults either: a lower budget would silently become the higher default. So a byte that
can't be decoded reads as U+FFFD: only the value it is in is damaged, and every other setting still applies.

For the readers that decide whether and how a run starts. A reader that needs the whole file reads it strictly: the
privacy settings (:mod:`scout.kb.privacy`), and anything that writes the file back.
"""

from __future__ import annotations

import sys
from pathlib import Path

# The files this process has warned about: one command reads the config many times.
_warned: set[str] = set()


def read_config_text(path: Path) -> str:
    """``path``'s text, with one warning per process on stderr when it isn't valid UTF-8. OSError as ``read_text``."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        text = path.read_text(encoding="utf-8", errors="replace")
    if str(path) not in _warned:
        _warned.add(str(path))
        # This goes into the run's log, where a failed run's lines are searched for the words and numbers of a rate
        # limit, such as 429 (scout.run_failure). So no line number and no path, and never the file's own text.
        print(
            f"scout-config: {path.name} isn't valid UTF-8: the settings that can be read still apply, "
            "a damaged one may not. Save the file as UTF-8 to fix it",
            file=sys.stderr,
        )
    return text


def is_utf8(path: Path) -> bool:
    """Whether every setting in ``path`` could be read: False when :func:`read_config_text` had to replace a byte.
    True for a file that isn't there; it has nothing to damage."""
    try:
        path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return False
    except OSError:
        return True
    return True


__all__ = ["is_utf8", "read_config_text"]
