"""``scoutctl kb undo … --json`` is a contract with the macOS app's "New and changed" list.

``tests/fixtures/contract/kb-undo.json`` is the only copy; the app's tests read it from their bundle (#944). Set
``SCOUT_REGEN_CONTRACT=1`` to rewrite it from the deterministic vault below, never by hand, and update what
``apps/macos/ScoutTests/KnowledgeBase/KBUndoTests.swift`` expects in the same commit.

One document holds each answer the app reads:

- ``preview``: ``--dry-run --json`` of one save that edited, moved, added and deleted a note, with one note already
  back as it was and a log outside the knowledge base.
- ``blocked``: the same save after someone edited one note in the same place, one note has unsaved edits, and one
  undo would open a private note up.
- ``done``: ``--yes --json``.
- ``refusal``: a refused command (a commit id that isn't one).

All text is stand-in text. A new field or state goes into the builder, never the JSON.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import delegate_apply as da
from scout.cli import app
from scout.kb import undo as ku

from .privacy_vault_helpers import git

# Read at import: tests/conftest.py scrubs SCOUT_* from the environment before each test runs.
REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "kb-undo.json"

KB = "knowledge-base/"
BODY = "# {}\n\nThe first line.\n\nThe second line.\n\nThe third line.\n\nThe last line.\n"
NOTES = {name: f"{KB}{name}.md" for name in ("topics/garden", "projects/shelf", "people/alex", "topics/boat")}


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "vault"
    root.mkdir()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(root))
    for who in ("AUTHOR", "COMMITTER"):  # fixed times, so the commit ids are the same on every machine
        monkeypatch.setenv(f"GIT_{who}_DATE", "2026-12-15T09:00:00+00:00")
    git(root, "init", "-q")
    return root


def _save(vault: Path, subject: str, files: dict[str, str | None]) -> str:
    for rel, text in files.items():
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            path.unlink()
        else:
            path.write_text(text, encoding="utf-8")
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject)
    return git(vault, "rev-parse", "HEAD").strip()


def _ask(vault: Path, *args: str) -> dict[str, Any]:
    res = CliRunner().invoke(app, ["kb", "undo", *args, "--json", "--repo", str(vault)])
    doc: dict[str, Any] = json.loads(res.stdout)
    # A commit id depends on the author the machine's git fills in: stand-ins, each as long as the real one.
    for key in ("commits", "commit"):
        if doc.get(key):
            doc[key] = ["a" * 40 for _ in doc[key]] if key == "commits" else "b" * 12
    return doc


def _document(vault: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    def commit(root: Path, message: str, rels: list[str]) -> str:
        git(root, "add", "-A", "--", *rels)
        git(root, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, "--", *rels)
        return git(root, "rev-parse", "--short=12", "HEAD").strip()

    monkeypatch.setattr(da, "_default_commit", commit)
    garden, shelf, alex, boat = NOTES.values()
    texts = {rel: BODY.format(Path(rel).stem.title()) for rel in NOTES.values()}
    new, moved, secret = f"{KB}topics/new-idea.md", f"{KB}archive/shelf.md", f"{KB}people/priya.md"
    open_text = BODY.format("Priya")
    _save(vault, "seed", {**texts, secret: open_text})
    sha = _save(
        vault,
        "dreaming [21:04]: tidied the notes",
        {
            garden: texts[garden].replace("second", "2nd"),
            shelf: None,
            moved: texts[shelf],
            alex: None,
            boat: texts[boat].replace("first", "1st"),
            new: "# New idea\n",
            ".scout-logs/run.md": "log\n",
        },
    )
    _save(vault, "app: put the boat back", {boat: texts[boat]})
    named = [part for rel in (garden, moved, alex, boat, new) for part in ("--note", rel)]
    preview = _ask(vault, sha, "--dry-run")
    assert _ask(vault, sha, *named, "--dry-run")["files"] == preview["files"]

    private = _save(vault, "dreaming [22:04]: private", {secret: f"---\nvisibility: private\n---\n{open_text}"})
    _save(vault, "app: my words", {garden: texts[garden].replace("second", "very best")})
    (vault / moved).write_text(texts[shelf] + "A draft.\n", encoding="utf-8")
    blocked = _ask(vault, sha, private, "--dry-run")

    done = _ask(vault, sha, "--note", alex, "--yes")
    refusal = _ask(vault, "not-a-save", "--yes")
    return {"preview": preview, "blocked": blocked, "done": done, "refusal": refusal}


def test_the_fixture_is_what_the_command_prints(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _document(vault, monkeypatch)
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    if REGEN:
        CANONICAL.write_text(text, encoding="utf-8")
    assert CANONICAL.read_text(encoding="utf-8") == text, "regenerate with SCOUT_REGEN_CONTRACT=1"


def test_it_shows_every_state_the_app_words(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    doc = _document(vault, monkeypatch)
    assert {f["action"] for f in doc["preview"]["files"]} == {"edited", "moved", "restored", "removed"}
    assert doc["preview"]["already"] and doc["preview"]["other_files"]
    assert {r["reason"] for r in doc["blocked"]["refused"]} == {"edited-since", "unsaved-edits", "would-open-up"}
    assert all(r["message"] == ku.WHY[r["reason"]] for r in doc["blocked"]["refused"])
    refused = {r["path"] for r in doc["blocked"]["refused"]}
    assert not refused & {f["path"] for f in doc["blocked"]["files"]}
    assert doc["done"]["undone"] and doc["done"]["commit"]
