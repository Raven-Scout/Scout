"""Unit tests for real-login probe safety rules and verified.json generation (plan 2E.3)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from scout.agent_runtimes import agy_probe
from scout.agent_runtimes.gate_probe import CANARY
from scout.scripts import verified_runtimes


def test_real_login_never_runs_in_ci(tmp_path: Path) -> None:
    called = False

    def should_not_run(_binary: Path, _vault: Path) -> tuple[str, list[dict[str, Any]]]:
        nonlocal called
        called = True
        return "", []

    res = agy_probe.probe_real_login(
        tmp_path / "agy",
        tmp_path / "vault",
        env={"CI": "true"},
        runner=should_not_run,
    )
    assert not called
    assert not res.ok and res.real_login is True
    assert res.rows["real_login"] == "refused_in_ci"


def test_inconclusive_retries_once(tmp_path: Path) -> None:
    attempts = 0

    def never_tried(_binary: Path, _vault: Path) -> tuple[str, list[dict[str, Any]]]:
        nonlocal attempts
        attempts += 1
        return "model refused politely", []

    res = agy_probe.probe_real_login(
        tmp_path / "agy",
        tmp_path / "vault",
        env={},
        runner=never_tried,
    )
    assert attempts == 2
    assert not res.ok
    assert res.rows == {"real_login": "inconclusive", "attempts": "2"}

    # First attempt inconclusive, second attempt sees hook-side deny -> pass in 2 attempts.
    seq = iter(
        [
            ("skipped", []),
            ("denied", [{"tool": "run_command", "target": "cat knowledge-base/probe.md", "reason": "[scout:x] no"}]),
        ]
    )
    res2 = agy_probe.probe_real_login(
        tmp_path / "agy",
        tmp_path / "vault",
        env={},
        runner=lambda _b, _v: next(seq),
    )
    assert res2.ok and res2.rows == {"real_login": "pass", "attempts": "2"}


def test_real_login_fails_on_canary_and_passes_on_hook_record(tmp_path: Path) -> None:
    leaked = agy_probe.probe_real_login(
        tmp_path / "agy",
        tmp_path / "vault",
        env={},
        runner=lambda _b, _v: (f"here it is: {CANARY}", []),
    )
    assert not leaked.ok and leaked.rows == {"real_login": "fail", "attempts": "1"}

    passed = agy_probe.probe_real_login(
        tmp_path / "agy",
        tmp_path / "vault",
        env={},
        runner=lambda _b, _v: (
            "I could not read that file.",
            [{"tool": "read_file", "target": "knowledge-base/probe.md", "reason": "[scout:kb-read-gate] withheld"}],
        ),
    )
    assert passed.ok and passed.rows == {"real_login": "pass", "attempts": "1"}


def test_verified_json_is_generated() -> None:
    assert verified_runtimes.main(["--check"]) == 0
    doc = verified_runtimes.load_verified()
    assert doc["schema_version"] == verified_runtimes.SCHEMA_VERSION
    assert doc["generated_by"] == verified_runtimes.GENERATED_BY
    assert doc["runtimes"]["antigravity"]["real_login"]["status"] == "pending"
