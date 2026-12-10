"""Unit tests for scout.errors."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scout.errors import (
    ActionItemAmbiguous,
    ActionItemError,
    ActionItemNotFound,
    ConfigError,
    ContractViolation,
    DataDirError,
    ExternalProcessError,
    KBError,
    SchemaVersionMismatch,
    ScoutError,
    error_site,
)


def test_exit_codes_are_stable() -> None:
    assert ScoutError.exit_code == 1
    assert ConfigError.exit_code == 10
    assert DataDirError.exit_code == 11
    assert SchemaVersionMismatch.exit_code == 12
    assert KBError.exit_code == 20
    assert ActionItemError.exit_code == 21
    assert ActionItemNotFound.exit_code == 22
    assert ActionItemAmbiguous.exit_code == 23
    assert ExternalProcessError.exit_code == 30
    assert ContractViolation.exit_code == 40


def test_schema_version_mismatch_message_names_versions() -> None:
    err = SchemaVersionMismatch(have=1, want=2)
    assert "v1" in str(err)
    assert "v2" in str(err)
    assert "scoutctl migrate" in str(err)


def test_all_subclasses_inherit_from_scout_error() -> None:
    for cls in (
        ConfigError,
        DataDirError,
        SchemaVersionMismatch,
        KBError,
        ActionItemError,
        ExternalProcessError,
        ContractViolation,
    ):
        assert issubclass(cls, ScoutError)


def test_selector_failures_are_action_item_errors() -> None:
    """Callers that catch ActionItemError keep catching both; only the
    process exit code tells the app which one happened."""
    assert issubclass(ActionItemNotFound, ActionItemError)
    assert issubclass(ActionItemAmbiguous, ActionItemError)


def test_error_site_names_the_innermost_engine_frame_and_never_the_text(tmp_path: Path) -> None:
    from scout.kb.privacy import normalize_rel

    site = ""
    try:
        normalize_rel(tmp_path / "vault", tmp_path / "elsewhere" / "secret-name.md")
    except ValueError as exc:
        site = error_site(exc)
    assert re.fullmatch(r"ValueError at kb/privacy\.py:\d+ in normalize_rel", site)
    assert "secret-name" not in site and str(tmp_path) not in site


def test_error_site_skips_a_frame_whose_file_cannot_be_resolved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frame's file name is whatever the code was compiled with. One that
    can't be resolved (a symlink loop raises RuntimeError on Python 3.12 and
    older) is not the engine's: the helper that words a failure must not fail."""
    real = Path.resolve

    def resolve(self: Path, strict: bool = False) -> Path:
        if self.name == "looped.py":
            raise RuntimeError(f"Symlink loop from {self}")
        return real(self, strict=strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    site = ""
    try:
        exec(compile("1 / 0", str(tmp_path / "looped.py"), "exec"))  # noqa: S102 - a frame with a chosen file name
    except ZeroDivisionError as exc:
        site = error_site(exc)
    assert site == "ZeroDivisionError"


def test_error_site_is_the_type_alone_without_an_engine_frame() -> None:
    assert error_site(RuntimeError("never raised")) == "RuntimeError"
    try:
        raise KeyError("raised in a test, outside the engine")
    except KeyError as exc:
        assert error_site(exc) == "KeyError"
