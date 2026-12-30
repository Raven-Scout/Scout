"""Every visible `scoutctl` command and option describes itself in `--help` (#1135).

Walks the whole command tree, so a new command or option with no help text
fails here with its full path instead of waiting for someone to notice a blank
line in `--help`.
"""

from __future__ import annotations

import typer.main

from scout import cli


def _gaps() -> tuple[list[str], list[str]]:
    commands: list[str] = []
    options: list[str] = []

    def walk(cmd, path: list[str]) -> None:
        if getattr(cmd, "hidden", False):
            return
        if path and not ((cmd.help or "").strip() or (getattr(cmd, "short_help", None) or "").strip()):
            commands.append(" ".join(path))
        for param in cmd.params:
            if getattr(param, "hidden", False) or not param.opts or param.param_type_name != "option":
                continue
            if not (getattr(param, "help", None) or "").strip():
                options.append(f"{' '.join(path)} {param.opts[0]}".strip())
        for name, sub in getattr(cmd, "commands", {}).items():
            walk(sub, [*path, name])

    walk(typer.main.get_command(cli.app), [])
    return commands, options


def test_every_visible_command_has_help_text() -> None:
    commands, _ = _gaps()
    assert commands == [], f"commands with no help text: {commands}"


def test_every_visible_option_has_help_text() -> None:
    _, options = _gaps()
    assert options == [], f"options with no help text: {options}"
