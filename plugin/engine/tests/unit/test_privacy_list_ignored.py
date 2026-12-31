"""A ``privacy:`` list that should keep files home but has the wrong shape: sync refuses and the doctor says so."""

# ruff: noqa: F811  (tests take the vault and host fixtures imported below)

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from scout import repo_sync as rs
from scout.kb.privacy import ignored_protections
from scout.scripts.bootstrap_doctor import _check_privacy_config

from .test_repo_sync import FakeHost, _link
from .test_repo_sync import host as host  # noqa: F401  (fixture)
from .test_repo_sync import vault as vault  # noqa: F401  (fixture)
from .test_repo_sync_only import _set_privacy, _tip_paths

NOTE = "knowledge-base/topics/misc/plain.md"
KEEP = "knowledge-base/topics/**"


@pytest.mark.parametrize("value", [KEEP, [KEEP, 2024]])
def test_sync_refuses_instead_of_uploading_what_the_list_names(vault: Path, host: FakeHost, value: Any) -> None:
    _set_privacy(vault, local_only_add=value)
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "privacy_list_invalid"
    assert "privacy.local_only_add" in str(e.value)
    (warning,) = _check_privacy_config(vault=vault)
    assert "privacy.local_only_add" in warning


def test_sync_refuses_a_list_written_twice(vault: Path, host: FakeHost) -> None:
    """Only the last one is loaded, so what the first names would upload."""
    _set_privacy(vault, local_only_add=["trading/**"])
    config = vault / "scout-config.yaml"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("privacy:\n", f'privacy:\n  local_only_add: ["{KEEP}"]\n', 1), encoding="utf-8")
    with pytest.raises(rs.RepoSyncError) as e:
        _link(vault, host)
    assert e.value.code == "privacy_list_invalid"


def test_a_proper_list_keeps_the_note_home(vault: Path, host: FakeHost) -> None:
    _set_privacy(vault, local_only_add=["trading/**", KEEP])
    _link(vault, host)
    assert NOTE not in _tip_paths(host)
    assert _check_privacy_config(vault=vault) == []


@pytest.mark.parametrize(
    ("body", "want"),
    [
        ("privacy: people\n", ("privacy",)),
        ("privacy:\n  visibility_defaults:\n    - notes/**\n", ("privacy.visibility_defaults",)),
        ("privacy:\n  shared_files_add: outbox/**\n", ("privacy.shared_files_add",)),
        ("privacy:\n  local_only_add: [a/**]\n  local_only_add: [b/**]\n", ("privacy.local_only_add",)),
        ("privacy:\n  local_only_add: [a/**]\nprivacy:\n  sync_only: [b/**]\n", ("privacy",)),
        ("privacy:\n  delegates: {}\n  delegates: {}\n", ()),
        ("privacy:\n  local_only_add:\n", ()),
        ("privacy:\n", ()),
        ("privacy: [\n", ()),
    ],
)
def test_which_lists_are_ignored(tmp_path: Path, body: str, want: tuple[str, ...]) -> None:
    (tmp_path / "scout-config.yaml").write_text(body, encoding="utf-8")
    assert ignored_protections(tmp_path) == want


@pytest.mark.parametrize("value", ['""', "{}", "[]"])
def test_an_empty_value_names_nothing_and_is_not_refused(tmp_path: Path, value: str) -> None:
    lists = "".join(f"  {k}: {value}\n" for k in ("local_only_add", "shared_files_add", "visibility_defaults"))
    for body in (f"privacy: {value}\n", f"privacy:\n{lists}"):
        (tmp_path / "scout-config.yaml").write_text(body, encoding="utf-8")
        assert ignored_protections(tmp_path) == ()
