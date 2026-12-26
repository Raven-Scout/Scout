"""A scheduled reader's ``scoutctl kb`` never chooses its vault (the follow-up to #826's security review).

The vault frame decides the privacy policy (path defaults, sharing, the delegates' rights), the protected-write
roots and where the audit line goes. ``--repo`` at the vault's parent, or at a folder outside it, used to move all
three: a note private by its path was labelled ``normal``, and the audit left the vault. For a scheduled reader
(a run, a delegate, another person's agent) the frame is now ``SCOUT_DATA_DIR`` only. Over the privacy fixture
vault, with Alex / Priya / Sam.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit.privacy_vault_helpers import CANARIES, build_privacy_vault

runner = CliRunner()
RUN = {"SCOUT_MODE": "dreaming", "SCOUT_READER": "autonomous"}
AGENT = {"SCOUT_READER": "agent:person:priya@example.com"}
DELEGATE = {"SCOUT_READER": "delegate:grok-personal"}
SAM = "knowledge-base/people/sam.md"
GIFT = "knowledge-base/personal/task-buy-gift.md"  # an ordinary note
PERMIT = "knowledge-base/personal/task-renew-permit.md"  # private by its path alone
OPS = json.dumps([{"op": "append", "text": "x"}])

# Every command that resolves a reader and a vault (cli._kb_run), with arguments that reach a private note.
COMMANDS: dict[str, list[str]] = {
    "classify": ["classify", PERMIT],
    "policy": ["policy"],
    "shares": ["shares"],
    "files": ["files"],
    "search": ["search", "CANARY"],
    "read": ["read", PERMIT],
    "stat": ["stat", PERMIT],
    "edit": ["edit", PERMIT, "--ops", "-"],
    "delta": ["delta", "--since", "30d", "--diff"],
    "check-outbound": ["check-outbound", PERMIT, "--surface", "slack"],
    "check-query": ["check-query", "permit renewal", "--surface", "web_query"],
    "resolve": ["resolve", "sam"],
    "query": ["query"],
    "related": ["related", "priya"],
    "traverse": ["traverse", "priya"],
    "path": ["path", "priya", "sam"],
    "entity": ["entity", "sam"],
    "name-lookup": ["name-lookup", "Sam"],
    "export": ["export"],
    "stats": ["stats"],
    "validate": ["validate"],
    "structure": ["structure"],
}


@pytest.fixture(scope="module")
def shared_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    vault = build_privacy_vault(tmp_path_factory.mktemp("kb-frame"))
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + "  delegates:\n    grok-personal: {}\n", encoding="utf-8")
    # A frame above the vault and one beside it, each one a vault of its own as far as the old lookup could tell.
    (vault.parent / "scout-config.yaml").write_text("user: {}\n", encoding="utf-8")
    outside = vault.parent / "elsewhere"
    (outside / "knowledge-base" / "personal").mkdir(parents=True)
    (outside / "scout-config.yaml").write_text("user: {}\n", encoding="utf-8")
    (outside / PERMIT).write_text("# Permit\n\nplanted\n", encoding="utf-8")
    return vault.resolve()


@pytest.fixture
def vault(shared_vault: Path) -> Path:
    clear_frontmatter_cache()
    return shared_vault


def kb(vault: Path, *args: str, env: dict[str, str] = RUN, data_dir: Path | str | None = None) -> Result:
    full = {**env, "SCOUT_DATA_DIR": str(vault if data_dir is None else data_dir)}
    return runner.invoke(app, ["kb", *args], env=full, input=OPS if args[0] == "edit" else "hello\n")


def _audit(root: Path) -> list[dict]:
    log = root / ".scout-logs" / "kb-reads.jsonl"
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _refused(result: Result) -> None:
    assert result.exit_code == 3, result.output
    assert "refused" in result.output and "SCOUT_DATA_DIR" in result.output
    for canary in CANARIES.values():
        assert canary not in result.output


# ----- --repo at another frame ---------------------------------------------------------------


@pytest.mark.parametrize("command", list(COMMANDS))
@pytest.mark.parametrize("frame", ["parent", "outside"])
def test_a_scheduled_runs_repo_elsewhere_is_refused(vault: Path, command: str, frame: str) -> None:
    other = vault.parent if frame == "parent" else vault.parent / "elsewhere"
    before = len(_audit(vault))
    note = (vault / PERMIT).read_text(encoding="utf-8")
    _refused(kb(vault, *COMMANDS[command], "--repo", str(other)))
    assert not (other / ".scout-logs").exists(), "the audit line never leaves the run's vault"
    assert [r["command"] for r in _audit(vault)[before:]] == [command]
    assert (vault / PERMIT).read_text(encoding="utf-8") == note


@pytest.mark.parametrize("command", ["read", "files", "resolve", "delta", "edit"])
@pytest.mark.parametrize("env", [AGENT, DELEGATE, {"SCOUT_READER": ""}], ids=["agent", "delegate", "blank"])
@pytest.mark.parametrize("frame", ["parent", "outside"])
def test_every_scheduled_readers_repo_elsewhere_is_refused(vault: Path, command: str, env, frame: str) -> None:
    other = vault.parent if frame == "parent" else vault.parent / "elsewhere"
    _refused(kb(vault, *COMMANDS[command], "--repo", str(other), env=env))
    assert not (other / ".scout-logs").exists()


@pytest.mark.parametrize("reader", ["elsewhere", "delegate:grok-personal", "agent:person:priya@example.com"])
def test_a_run_narrowing_its_reader_is_refused_the_same(vault: Path, reader: str) -> None:
    """The parent frame labelled a path-private note normal, which a narrowed reader then got to read."""
    rel = f"vault/{PERMIT}"
    _refused(kb(vault, "read", rel, "--repo", str(vault.parent), "--reader", reader))
    _refused(kb(vault, "classify", rel, "--repo", str(vault.parent), "--reader", reader, "--json"))


def test_the_refusal_is_json_with_json(vault: Path) -> None:
    result = kb(vault, "read", PERMIT, "--repo", str(vault.parent), "--json")
    assert result.exit_code == 3 and set(json.loads(result.stdout)) == {"refused"}
    edit = kb(vault, "edit", PERMIT, "--ops", "-", "--repo", str(vault.parent), "--json")
    assert edit.exit_code == 3 and json.loads(edit.stdout)["written"] is False


# ----- the frame is SCOUT_DATA_DIR, whatever the cwd or --kb-root --------------------------------


def test_the_cwd_doesnt_choose_the_vault(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for cwd in (vault.parent, vault.parent / "elsewhere", vault / "knowledge-base"):
        monkeypatch.chdir(cwd)
        clear_frontmatter_cache()
        read = kb(vault, "read", PERMIT)
        assert read.exit_code == 0 and read.output.startswith("[private] ") and "planted" not in read.output
        (label,) = json.loads(kb(vault, "classify", PERMIT, "--json").stdout)
        assert label["visibility"] == "private"
    assert not (vault.parent / ".scout-logs").exists() and not (vault.parent / "elsewhere" / ".scout-logs").exists()


@pytest.mark.parametrize("spelling", ["{vault}", "{vault}/", "{vault}/knowledge-base", "{vault}/../vault"])
def test_a_repo_naming_the_runs_own_vault_passes(vault: Path, spelling: str) -> None:
    result = kb(vault, "read", PERMIT, "--repo", spelling.format(vault=vault))
    assert result.exit_code == 0 and result.output.startswith("[private] ")


def test_a_symlink_to_the_vault_is_the_vault(vault: Path, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(vault, target_is_directory=True)
    assert kb(vault, "read", PERMIT, "--repo", str(link)).exit_code == 0
    assert kb(vault, "read", PERMIT, data_dir=link).exit_code == 0


@pytest.mark.parametrize("command", ["resolve", "query", "related", "export", "stats", "validate"])
def test_a_kb_root_outside_the_vault_is_refused(vault: Path, command: str) -> None:
    """Without --repo, --kb-root used to pick the vault it sits in: a frame of the run's choosing again."""
    before = len(_audit(vault))
    for other in (vault.parent / "elsewhere" / "knowledge-base", vault.parent):
        _refused(kb(vault, *COMMANDS[command], "--kb-root", str(other)))
    assert not (vault.parent / "elsewhere" / ".scout-logs").exists()
    assert [r["command"] for r in _audit(vault)[before:]] == [command, command]


def test_a_kb_root_inside_the_vault_passes(vault: Path) -> None:
    result = kb(vault, "resolve", "sam", "--kb-root", str(vault / "knowledge-base"), "--json")
    assert result.exit_code == 0 and SAM in result.stdout


@pytest.mark.parametrize("command", list(COMMANDS))
def test_no_vault_in_scout_data_dir_is_refused(vault: Path, tmp_path: Path, command: str) -> None:
    """Unset, blank or not a vault: no fall back to --repo or the cwd, and nowhere to write an audit line."""
    for data_dir in ("", tmp_path):
        result = kb(vault, *COMMANDS[command], "--repo", str(vault), data_dir=data_dir)
        _refused(result)
    assert not (tmp_path / ".scout-logs").exists()


def test_a_delegate_reads_the_clone_its_environment_names(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``delegate init`` exports SCOUT_DATA_DIR (the mirror clone) beside SCOUT_READER: that is the frame."""
    monkeypatch.chdir(vault.parent)
    before = len(_audit(vault))
    result = kb(vault, "delta", "--since", "1d", env=DELEGATE)  # served from the vault's history, not a view
    assert "SCOUT_DATA_DIR" not in result.output
    assert len(_audit(vault)) == before + 1 and not (vault.parent / ".scout-logs").exists()


# ----- the owner's own sessions are as they were -------------------------------------------------


def test_the_owner_still_names_any_vault(vault: Path) -> None:
    other = vault.parent / "elsewhere"
    result = runner.invoke(app, ["kb", "read", PERMIT, "--repo", str(other)], env={"SCOUT_DATA_DIR": str(vault)})
    assert result.exit_code == 0 and "planted" in result.output
    narrowed = runner.invoke(app, ["kb", "read", GIFT, "--repo", str(vault), "--reader", "elsewhere"], env={})
    assert narrowed.exit_code == 0
