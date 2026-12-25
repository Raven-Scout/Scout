"""`scoutctl inbox review research … --json` is a contract with the app's inbox review.

``tests/fixtures/contract/research-review.json`` is the only copy (#944). Set ``SCOUT_REGEN_CONTRACT=1`` to rewrite it
from the deterministic vault below, never by hand.

One document holds each output, under a key per command:

- ``research``: ``inbox review research --json``, newest first: a note with a no-break space in its title (shown as
  ``\\u{00A0}``), a plain one, and one whose frontmatter doesn't parse (its file name for a title, the whole file
  for its text, the rest empty). ``sha256`` is the file's, for ``--previewed``.
- ``accept``: ``inbox review research-accept <id> --confirm <id> --previewed <sha256> --json``, with the note's new
  path.
- ``reject``: ``inbox review research-reject <id> --json``.
- ``refusal``: a refused command's ``--json`` (accepting the note that doesn't parse).

The values come from the CLI itself, with a fixed clock and fixed git dates. All text is stand-in text. A new field
goes into the builder, never the JSON.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shlex
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import delegate_apply as da
from scout import research_review as rr
from scout.cli import app

from .privacy_vault_helpers import git
from .test_research_review import NAME, A, T, add_note, commit, research_note

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "research-review.json"
STAMP = "2026-12-16T09:00:00Z"
VAULT = "/Users/alex/Scout"  # stands for the vault's own path, in the command that reject prints
B, C, D = "b" * 32, "c" * 32, "d" * 32


def document(root: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    vault = root / "Scout"
    vault.mkdir()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    for name in ("GIT_AUTHOR_DATE", "GIT_COMMITTER_DATE"):
        monkeypatch.setenv(name, STAMP)
    monkeypatch.setattr(da, "_default_commit", commit)
    monkeypatch.setattr(rr, "accept", functools.partial(rr.accept, now=T))
    git(vault, "init", "-q", "-b", "main")
    add_note(vault, NAME("a"), research_note("How solar\u00a0tariffs work", "a", created="11:30:00"))
    add_note(vault, NAME("b"), research_note("Which heat pumps are quiet", "b"))
    add_note(vault, NAME("c"), '---\ntitle: Broken: "title\n---\n\nText.\n')
    add_note(vault, NAME("d"), research_note("A question nobody asked", "d"))

    def run(*args: str, code: int = 0) -> Any:
        result = CliRunner().invoke(app, ["inbox", "review", *args, "--json"])
        assert result.exit_code == code, result.output
        return json.loads(result.output)

    rejected = run("research-reject", D)
    listed = run("research")
    read = {i["note_id"]: i["sha256"] for i in listed}
    return {
        "research": listed,
        "reject": rejected,
        "accept": run("research-accept", A, "--confirm", A, "--previewed", read[A]),
        "refusal": run("research-accept", C, "--confirm", C, "--previewed", read[C], code=2),
    }


def render(root: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    text = json.dumps(document(root, monkeypatch), indent=2, sort_keys=True) + "\n"
    return text.replace(shlex.quote(str((root / "Scout").resolve())), VAULT)


def test_research_review_matches_the_shared_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    text = render(tmp_path, monkeypatch)
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, "regenerate it with SCOUT_REGEN_CONTRACT=1 (never by hand)"
    assert str(tmp_path) not in text


def test_the_fixture_exercises_every_shape() -> None:
    doc = json.loads(CANONICAL.read_text(encoding="utf-8"))
    first, second, broken = doc["research"]
    assert all(re.fullmatch("[0-9a-f]{64}", i["sha256"]) for i in doc["research"])
    assert [i["note_id"] for i in doc["research"]] == [A, B, C]
    assert first["title"] == "How solar\\u{00A0}tariffs work" and first["agent_name"] and first["agnes_run"]
    assert first["created_at"] > second["created_at"] and "## Sources" in second["text"]
    assert broken["title"] == Path(NAME("c")).name and broken["created_at"] == ""
    assert broken["text"].startswith("---\ntitle: Broken:") and broken["text"].endswith("\n\nText.")
    assert doc["accept"]["path"].endswith("/2026-12-15-how-solar-tariffs-work.md") and doc["accept"]["commit"]
    assert doc["reject"]["outcome"] == "rejected" and doc["reject"]["path"] == NAME("d")
    assert doc["refusal"]["ok"] is False and doc["refusal"]["code"] == "note_unreadable"
