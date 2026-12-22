"""``scoutctl try`` never uses a private note, whichever source comes across it, nor text from a folder Scout wrote."""

from __future__ import annotations

import io
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout.first_run.claude import Briefing, Entry
from scout.first_run.model import Item
from scout.first_run.run import TryOptions, run_try
from tests.unit.first_run_helpers import git, own_repo
from tests.unit.sessions_helpers import write_transcript

NOW = datetime.now(UTC)
SECRETS = ("SECRET-FOLDER", "SECRET-BOX", "SECRET-MARKED", "SECRET-CODE", "SECRET-TEXT")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _session(cwd: Path, prompt: str) -> None:
    row = {"type": "user", "cwd": str(cwd), "message": {"role": "user", "content": prompt}}
    write_transcript(Path.home() / ".claude", "-session", "11111111-1111-4111-8111-111111111111", [row])


def _notes_repo(folder: Path) -> Path:
    """A notes folder that is also a git repo the user commits to, with private notes in every form."""
    own_repo(folder)
    _write(folder / "ok.md", "TODO: PUBLIC-NOTE\n")
    _write(folder / "Private" / "diary.md", "TODO: SECRET-FOLDER\n- [ ] SECRET-BOX\n")
    _write(folder / "marked.md", "---\nprivate: true\n---\nTODO: SECRET-MARKED\n")
    _write(folder / "Private" / "tool.py", "# TODO: SECRET-CODE\n")
    _write(folder / "plan.txt", "---\nprivate: yes\n---\nTODO: SECRET-TEXT\n")
    _write(folder / "tool.py", "# TODO: PUBLIC-CODE\n")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "notes")
    return folder


def _run(sent: list[Item]) -> str:
    def ask(items: list[Item], _now: datetime, **_: object) -> Briefing:
        sent.extend(items)
        entries = [Entry(i.text, "", (i.id,)) for i in items[:5]]
        return Briefing(entries, [], [], {i.project: f"About {i.text}." for i in items}, "claude")

    out = io.StringIO()
    home = Path.home()
    opts = TryOptions(vault=home / "Scout", home=home, claude_home=home / ".claude", now=NOW, ask=ask)
    assert run_try(opts, out) == 0
    return out.getvalue()


@pytest.mark.parametrize("layout", ["notes-with-a-session", "vault-in-projects", "vault-with-a-session"])
def test_a_private_note_in_a_repo_is_never_used(layout: str) -> None:
    home = Path.home()
    where = {
        "notes-with-a-session": "notes",
        "vault-in-projects": "projects/vault",
        "vault-with-a-session": "Vaults/main",
    }
    folder = _notes_repo(home / where[layout])
    if layout != "vault-in-projects":
        _session(folder, "please tidy the notes in this folder")
    if layout != "notes-with-a-session":
        registry = {"vaults": {"a": {"path": str(folder)}}}
        _write(home / "Library" / "Application Support" / "obsidian" / "obsidian.json", json.dumps(registry))
    sent: list[Item] = []
    shown = _run(sent)
    pages = "".join(p.read_text() for p in (home / "Scout").rglob("*.md"))
    marker = (home / "Scout" / ".scout-try.json").read_text()
    for where in (" ".join(i.text for i in sent), shown, pages, marker):
        assert not any(secret in where for secret in SECRETS)
    assert "PUBLIC-NOTE" in shown and "PUBLIC-NOTE" in pages
    # A TODO in a note is the notes source's: the git source never finds it a second time. Code is still the git's.
    assert [i.kind for i in sent if i.text == "PUBLIC-NOTE"] == ["note_line"]
    assert [i.kind for i in sent if i.text == "PUBLIC-CODE"] == ["todo"]


def test_a_repo_in_a_private_folder_is_not_read() -> None:
    repo = own_repo(Path.home() / "Private" / "code" / "app")
    _write(repo / "a.py", "# TODO: SECRET-CODE\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    _write(repo / "b.py", "x\n")
    git(repo, "checkout", "-q", "-b", "SECRET-BRANCH")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "x")
    _session(repo, "please tidy the code in this folder")
    sent: list[Item] = []
    _run(sent)
    assert not any("SECRET" in i.text for i in sent)


@pytest.mark.parametrize("where", ["inside-notes", "registered-vault"])
def test_text_in_an_earlier_seed_folder_is_not_read_again(where: str) -> None:
    home = Path.home()
    _write(home / "notes" / "a.md", "- [ ] still open\n")
    seed = home / "notes" / "seed" if where == "inside-notes" else home / "Other"
    _write(seed / ".scout-try.json", json.dumps({"schema_version": 1, "files": {}}))
    _write(seed / "action-items" / "action-items-2026-12-20.md", "- [ ] OLD-BRIEFING-LINE\n")
    _session(seed, "a session that ran in the earlier seed folder")
    if where == "registered-vault":
        registry = {"vaults": {"a": {"path": str(seed)}}}
        _write(home / "Library" / "Application Support" / "obsidian" / "obsidian.json", json.dumps(registry))
    sent: list[Item] = []
    _run(sent)
    assert [i.text for i in sent] == ["still open"]


def test_one_bad_vault_path_costs_only_that_vault() -> None:
    home = Path.home()
    _write(home / "Vault" / "a.md", "- [ ] from the good vault\n")
    registry = {"vaults": {"a": {"path": "bad\u0000path"}, "b": {"path": "\ud800"}, "c": {"path": str(home / "Vault")}}}
    _write(
        home / "Library" / "Application Support" / "obsidian" / "obsidian.json",
        json.dumps(registry),  # json escapes the lone surrogate, as Obsidian would write it
    )
    sent: list[Item] = []
    _run(sent)
    assert [i.text for i in sent] == ["from the good vault"]
