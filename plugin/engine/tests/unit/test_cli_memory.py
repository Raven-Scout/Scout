"""``scoutctl memory``: what the commands print, and their exit codes. Stand-ins only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.cli import app, delegate_write_refusal

from .privacy_vault_helpers import git
from .test_memory_stores import PLAIN, folder, vault  # noqa: F401 - fixtures
from .test_memory_stores_letta import repo  # noqa: F401 - fixtures

runner = CliRunner()


def _run(*args: str, code: int = 0) -> str:
    result = runner.invoke(app, ["memory", *args])
    assert result.exit_code == code, result.output
    return result.output


def test_bind_sync_status_and_unbind(vault: Path, folder: Path) -> None:  # noqa: F811
    assert "No memory stores" in _run("status")
    out = _run("bind", "helper", "--delegate", "grok-personal", "--folder", str(folder))
    assert "scoutctl memory sync helper --dry-run" in out
    assert "never synced" in _run("status")
    assert "Add them with --add-ids" in _run("sync", "helper", "--dry-run")
    out = _run("sync", "helper", "--add-ids")
    assert "helper: holds" in out and "a scout_id in the vault" in out

    (folder / "scout/notes" / PLAIN).write_text("the agent's", encoding="utf-8")
    assert f"Would put back notes/{PLAIN}" in _run("sync", "helper", "--dry-run")
    out = _run("sync", "helper")
    assert f"Put back notes/{PLAIN}" in out and "is kept in" in out
    assert "grok-personal in" in _run("status") and "behind" not in _run("status")

    (folder / "scout/notes" / PLAIN).write_text("the agent's", encoding="utf-8")
    out = _run("unbind", "helper")
    assert "helper: unbound" in out and "are kept in" in out
    assert not list((folder / "scout").glob("notes/**/*.md"))


def test_json_says_the_same(vault: Path, folder: Path) -> None:  # noqa: F811
    bound = json.loads(_run("bind", "helper", "--delegate", "grok-personal", "--folder", str(folder), "--json"))
    assert bound["ok"] and bound["delegate"] == "grok-personal"
    synced = json.loads(_run("sync", "helper", "--add-ids", "--json"))
    assert synced["ok"] and synced["notes"] == synced["ids_added"]
    (store,) = json.loads(_run("status", "--json"))["stores"]
    assert store["notes"] == synced["notes"] and not store["behind"]
    assert json.loads(_run("unbind", "helper", "--keep-files", "--json"))["ok"]
    failed = json.loads(_run("sync", "helper", "--json", code=2))
    assert (failed["ok"], failed["code"]) == (False, "not_bound")


def test_what_goes_wrong_is_said_and_exits_2(vault: Path, folder: Path) -> None:  # noqa: F811
    assert "no memory store is bound as nope" in _run("unbind", "nope", code=2)
    assert "isn't listed" in _run("bind", "helper", "--delegate", "nobody", "--folder", str(folder), code=2)
    assert "--dry-run writes nothing" in _run("sync", "helper", "--dry-run", "--add-ids", code=2)
    _run("bind", "helper", "--delegate", "grok-personal", "--folder", str(folder))
    (vault / PLAIN).write_text("---\nscout_id: mine\n---\n", encoding="utf-8")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-am", "edit")
    assert f"Left out {PLAIN}" in _run("sync", "helper")
    assert "behind" not in _run("status")
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8").replace("    grok-personal: {}\n", ""), encoding="utf-8")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-am", "drop the delegate")
    assert "behind the vault" in _run("status")
    assert "is no longer listed" in _run("sync", "helper")
    ledger = vault / ".scout-state/memory-stores/helper.json"
    ledger.write_text(ledger.read_text(encoding="utf-8").replace('"helper"', '"other"'), encoding="utf-8")
    assert "wasn't written by Scout" in _run("status")
    assert "its files are still there" not in _run("unbind", "helper", code=2)


@pytest.mark.parametrize("command", ["bind", "sync", "import", "status", "unbind"])
def test_a_delegate_reader_cant_run_them(command: str) -> None:
    assert delegate_write_refusal(["memory", command], {"SCOUT_READER": "delegate:duet"}) is not None


def test_import_says_what_waits_and_what_was_left_out(vault: Path, folder: Path) -> None:  # noqa: F811
    _run("bind", "helper", "--delegate", "grok-personal", "--folder", str(folder))
    (folder / "a.md").write_text("Tea is best.\n", encoding="utf-8")
    (folder / "b.md").write_text("See https://example.com/x\n", encoding="utf-8")
    (folder / "c.md").symlink_to(folder / "a.md")
    assert "would propose 1 new piece of text" in _run("import", "helper", "--dry-run")
    out = _run("import", "helper")
    assert "proposed 1 new piece" in out and "Left out b.md, from line 1" in out and "Not read c.md: a symlink" in out
    assert "scoutctl inbox review" in out
    (folder / "a.md").write_text("Coffee is best.\n", encoding="utf-8")
    assert "Took back 1 proposal" in _run("import", "helper")
    assert json.loads(_run("import", "helper", "--json"))["known"] == 1
    assert json.loads(_run("import", "nope", "--json", code=2))["code"] == "not_bound"


def test_a_letta_repository_is_named_with_what_its_history_means(vault: Path, repo: Path) -> None:  # noqa: F811
    who = ("--delegate", "grok-personal", "--folder", str(repo))
    assert "--hosted goes with --letta" in _run("bind", "letta", *who, "--hosted", code=2)
    git(repo, "remote", "add", "origin", "https://example.com/x.git")
    assert "--hosted" in _run("bind", "letta", *who, "--letta", code=2)
    out = _run("bind", "letta", *who, "--letta", "--hosted")
    assert "git history keeps" in out and "another computer" in out
    _run("sync", "letta", "--add-ids")
    git(vault, "rm", "-q", PLAIN)
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "drop")
    assert "still in that repository's git history" in _run("sync", "letta")
    assert "(Letta)" in _run("status")
