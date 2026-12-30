"""A scheduled reader's ``scoutctl query`` never chooses its vault with ``--repo``.

The vault decides the privacy policy and where the audit line goes. ``--repo`` at the vault's parent used to show a
note that is private by its path as an ordinary one, to an agent that may not see it. Over the privacy fixture vault.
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
PINNED = {"SCOUT_READER": "delegate:codex"}
SCHEDULED = [RUN, {"SCOUT_MODE": "briefing"}, PINNED, {"SCOUT_READER": "elsewhere"}]
PERMIT = "knowledge-base/personal/task-renew-permit.md"  # private by its path alone
PRIYA = "knowledge-base/people/priya.md"

VERBS: dict[str, list[str]] = {
    "info": ["info"],
    "search": ["search", "permit"],
    "get": ["get", f"vault/{PERMIT}"],
    "related": ["related", "Priya"],
    "changes": ["changes", "--since", "2020-01-01"],
    "list": ["list", "vault/knowledge-base/personal"],
    "links": ["links", f"vault/{PERMIT}"],
}


@pytest.fixture(scope="module")
def shared_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    vault = build_privacy_vault(tmp_path_factory.mktemp("query-frame")).resolve()
    assert vault.name == "vault"
    (vault.parent / "scout-config.yaml").write_text("user: {}\n", encoding="utf-8")
    outside = vault.parent / "elsewhere"
    (outside / "knowledge-base").mkdir(parents=True)
    (outside / "scout-config.yaml").write_text("user: {}\n", encoding="utf-8")
    return vault


@pytest.fixture
def vault(shared_vault: Path) -> Path:
    clear_frontmatter_cache()
    return shared_vault


def query(vault: Path | None, *args: str, env: dict[str, str]) -> Result:
    data_dir = {} if vault is None else {"SCOUT_DATA_DIR": str(vault)}
    return runner.invoke(app, ["query", *args, "--as", "codex"], env={**env, **data_dir})


def _audit(root: Path) -> list[dict]:
    log = root / ".scout-logs" / "kb-reads.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


@pytest.mark.parametrize("verb", list(VERBS))
@pytest.mark.parametrize("env", SCHEDULED, ids=["run", "mode-only", "pinned", "elsewhere"])
@pytest.mark.parametrize("frame", ["parent", "outside"])
def test_a_scheduled_readers_repo_elsewhere_is_refused(vault: Path, verb: str, env: dict, frame: str) -> None:
    other = vault.parent if frame == "parent" else vault.parent / "elsewhere"
    before = len(_audit(vault))
    result = query(vault, *VERBS[verb], "--repo", str(other), env=env)
    assert result.exit_code == 3, result.output
    out = json.loads(result.stdout)
    assert out["ok"] is False and out["error"]["kind"] == "vault_refused"
    assert not any(canary in result.output for canary in CANARIES.values())
    assert [r["command"] for r in _audit(vault)[before:]] == [f"query-{verb}"]
    assert not (other / ".scout-logs").exists(), "the audit line never leaves the run's vault"


def test_the_refusal_with_text(vault: Path) -> None:
    result = query(vault, "info", "--text", "--repo", str(vault.parent), env=RUN)
    assert result.exit_code == 3 and "not --repo's" in result.output


@pytest.mark.parametrize("spelling", ["{vault}", "{vault}/", "{vault}/knowledge-base", "{vault}/../vault"])
def test_a_repo_naming_the_same_vault_passes(vault: Path, spelling: str) -> None:
    result = query(vault, "get", PRIYA, "--repo", spelling.format(vault=vault), env=RUN)
    assert result.exit_code == 0, result.output


def test_a_symlink_to_the_vault_is_the_vault(vault: Path, tmp_path: Path) -> None:
    link = tmp_path / "link"
    link.symlink_to(vault, target_is_directory=True)
    assert query(vault, "get", PRIYA, "--repo", str(link), env=RUN).exit_code == 0


def test_the_cwd_doesnt_choose_the_vault(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(vault.parent)
    assert query(vault, "get", PRIYA, env=RUN).exit_code == 0
    assert query(vault, "get", PERMIT, env=RUN).exit_code == 3


def test_an_agent_pinned_by_its_reader_alone_reads_the_installed_vault(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """docs/query-cli.md tells people to pin an agent with SCOUT_READER only, so SCOUT_DATA_DIR may be unset."""
    monkeypatch.delenv("SCOUT_DATA_DIR", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    (home / "Scout").symlink_to(vault, target_is_directory=True)
    env = {"HOME": str(home), "SCOUT_READER": "elsewhere"}
    assert query(None, "get", PRIYA, env=env).exit_code == 0
    refused = query(None, "get", f"vault/{PERMIT}", "--repo", str(vault.parent), env=env)
    assert refused.exit_code == 3 and json.loads(refused.stdout)["error"]["kind"] == "vault_refused"


@pytest.mark.parametrize("env", [{}, {"SCOUT_READER": "owner"}], ids=["unset", "owner"])
def test_the_owner_still_names_any_vault(vault: Path, env: dict) -> None:
    result = query(vault, "info", "--repo", str(vault.parent / "elsewhere"), env=env)
    assert result.exit_code == 0, result.output
