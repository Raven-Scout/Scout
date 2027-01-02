"""The briefing runner ends its prompt with what `scoutctl pre-session where-to-look` prints, and runs without it."""

from __future__ import annotations

from pathlib import Path

import pytest

from .test_runner_model import TEMPLATES, _log, _render, _run, _stub_claude


@pytest.mark.parametrize("works", [True, False])
def test_the_prompt_ends_with_where_to_look(tmp_path: Path, works: bool) -> None:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    scoutctl = tmp_path / "scoutctl"
    answer = "echo '- read from Friday on'; " + ("exit 0" if works else "exit 2")
    scoutctl.write_text(f'#!/bin/bash\nif [ "$2" = where-to-look ]; then {answer}; fi\nexit 0\n', encoding="utf-8")
    scoutctl.chmod(0o755)
    argv_file, _ = _stub_claude(scout_dir)

    result = _run(_render(TEMPLATES / "run-scout.sh.tmpl", scout_dir, str(scoutctl)), "morning-briefing")

    assert result.returncode == 0, result.stderr + _log(scout_dir)
    lines = argv_file.read_text(encoding="utf-8").splitlines()
    assert ("- read from Friday on" in lines) is works, "an answer from a command that failed is not used"
    assert lines[-1] == "- read from Friday on" if works else lines[-1].startswith("- ")
