"""A trading-looking file is asked about by what the commits hold, not only by what is on disk."""

# ruff: noqa: F811  (every test takes the vault and host fixtures imported below)

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest
import yaml

from scout import delegate_mirror as dm
from scout import repo_sync as rs

from .privacy_vault_helpers import git
from .test_repo_sync import FakeHost, _commit, _link, mirror_history_paths
from .test_repo_sync import host as host  # noqa: F401  (fixture)
from .test_repo_sync import vault as vault  # noqa: F401  (fixture)

FILES = [("BROKERAGE.md", "BROKERAGE.md"), ("notes/brokerage/q3.md", "notes/brokerage/**")]


def _off_disk(vault: Path, rel: str) -> None:
    (vault / rel).unlink()
    if "/" in rel:
        (vault / rel).parent.rmdir()


@pytest.mark.parametrize("committed", [True, False])
@pytest.mark.parametrize(("rel", "confirm"), FILES)
def test_a_sync_asks_about_a_file_since_deleted(
    vault: Path, host: FakeHost, rel: str, confirm: str, committed: bool
) -> None:
    _link(vault, host)
    _commit(vault, rel, "numbers\n", "oops")
    _off_disk(vault, rel)
    if committed:
        _commit(vault, "notes/plain.md", "Plain.\n", "take it out again")
    for _ in range(2):
        with pytest.raises(rs.RepoSyncError) as e:
            rs.sync(vault, host)
        assert e.value.code == "trading_paths_unconfirmed" and confirm in str(e.value)
    assert rel not in mirror_history_paths(host.bare)
    rs.sync(vault, host, confirm_sync=[confirm])
    assert rel in mirror_history_paths(host.bare)
    _commit(vault, "notes/later.md", "Later.\n", "more")
    rs.sync(vault, host)  # asked once


@pytest.mark.parametrize(("rel", "confirm"), FILES)
def test_keeping_it_home_lets_the_rest_go_up(vault: Path, host: FakeHost, rel: str, confirm: str) -> None:
    _link(vault, host)
    _commit(vault, rel, "numbers\n", "oops")
    _off_disk(vault, rel)
    config = vault / "scout-config.yaml"
    data = yaml.safe_load(config.read_text())
    data.setdefault("privacy", {}).setdefault("local_only_add", []).append(confirm)
    _commit(vault, "scout-config.yaml", yaml.safe_dump(data), "keep it home")
    rs.sync(vault, host)
    assert rel not in mirror_history_paths(host.bare) and "scout-config.yaml" in mirror_history_paths(host.bare)


@pytest.mark.parametrize(("rel", "confirm"), FILES)
def test_a_link_asks_about_a_file_deleted_but_still_in_head(
    vault: Path, host: FakeHost, rel: str, confirm: str
) -> None:
    _commit(vault, rel, "numbers\n", "oops")
    _off_disk(vault, rel)
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "trading_paths_unconfirmed" and rs.load_state(vault) is None
    _link(vault, host, confirm_sync=[confirm])
    assert rel in mirror_history_paths(host.bare)


def test_a_note_deeper_down_about_a_portfolio_is_no_question(vault: Path, host: FakeHost) -> None:
    _link(vault, host)
    _commit(vault, "notes/portfolio-of-projects.md", "Projects.\n", "a note")
    git(vault, "rm", "-q", "notes/portfolio-of-projects.md")
    rs.sync(vault, host)
    assert "notes/portfolio-of-projects.md" in mirror_history_paths(host.bare)


def test_a_folder_confirmed_in_another_spelling_is_not_asked_about_again(vault: Path, host: FakeHost) -> None:
    """A Mac's disk can hold a folder in another case or Unicode form than git does, and the disk's was asked about."""
    _link(vault, host)
    composed, decomposed = (unicodedata.normalize(form, "notes/Börse Trading") for form in ("NFC", "NFD"))
    _commit(vault, f"{composed}/q3.md", "numbers\n", "numbers")
    (vault / composed).rename(vault / decomposed.replace("Trading", "trading"))
    rs.sync(vault, host, confirm_sync=[f"{decomposed.replace('Trading', 'trading')}/**"])
    assert any("/q3.md" in path for path in mirror_history_paths(host.bare))  # git quotes the "ö" when it lists paths


def test_a_refusal_after_a_replay_leaves_a_sync_that_can_go_on(vault: Path, host: FakeHost, tmp_path: Path) -> None:
    _link(vault, host)
    clone = tmp_path / "agnes"
    git(tmp_path, "clone", "-q", str(host.bare), str(clone))
    _commit(clone, "notes/from-agnes.md", "Hello.\n", "on Agnes")
    git(clone, "push", "-q", "origin", "HEAD:main")
    _commit(vault, "BROKERAGE.md", "numbers\n", "oops")
    _off_disk(vault, "BROKERAGE.md")
    for _ in range(2):
        with pytest.raises(rs.RepoSyncError):
            rs.sync(vault, host)
    rs.sync(vault, host, confirm_sync=["BROKERAGE.md"])
    assert {"BROKERAGE.md", "notes/from-agnes.md"} <= mirror_history_paths(host.bare)
    assert git(vault, "log", "--format=%s").count("on Agnes") == 1


@pytest.mark.parametrize("rel", [rel for rel, _ in FILES])
def test_an_agents_mirror_refuses_a_file_deleted_but_still_in_head(vault: Path, tmp_path: Path, rel: str) -> None:
    config = vault / "scout-config.yaml"
    data = yaml.safe_load(config.read_text())
    data["privacy"]["delegates"] = {"helper": {}}
    config.write_text(yaml.safe_dump(data))
    _commit(vault, rel, "numbers\n", "oops")
    _off_disk(vault, rel)
    bare = tmp_path / "helper.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(bare))
    with pytest.raises(rs.RepoSyncError) as e:
        dm.link(vault, "helper", str(bare), account_unshared=True)
    assert e.value.code == "trading_paths_not_local_only"
    git(vault, "commit", "-qam", "take it out", "--no-verify")
    dm.link(vault, "helper", str(bare), account_unshared=True)
    assert rel not in mirror_history_paths(bare)
