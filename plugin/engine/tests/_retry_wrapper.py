"""The retry wrapper as an installed vault has it: the template with every placeholder filled in."""

from __future__ import annotations

import re
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "templates" / "scripts"


def fill(text: str, values: dict[str, str]) -> str:
    """``text`` with each ``{{NAME}}`` of ``values`` filled in; fails when a placeholder is left over.

    One left in a shell default (``${SCOUT_DATA_DIR:-{{SCOUT_DIR}}}``) is no error to bash: it ends the expansion at the
    first brace and puts the other two in the value, so the vault path ends in two stray braces.
    """
    for name, value in values.items():
        text = text.replace("{{" + name + "}}", value)
    left = sorted(set(re.findall(r"\{\{[A-Za-z_]+\}\}", text)))
    assert not left, f"placeholders not filled in: {', '.join(left)}"
    return text


def write_retry_wrapper(path: Path, vault: Path) -> Path:
    """``path``, the executable retry wrapper of ``vault``."""
    text = (SCRIPTS / "claude-with-retry.sh.tmpl").read_text(encoding="utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(fill(text, {"SCOUT_DIR": str(vault), "INSTANCE_NAME": "Scout"}), encoding="utf-8")
    path.chmod(0o755)
    return path
