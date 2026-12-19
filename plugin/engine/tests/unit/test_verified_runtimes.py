"""Unit tests for real-login probe safety rules and verified.json generation (plan 2E.3, review #94)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import agy_probe
from scout.agent_runtimes.gate_probe import CANARY
from scout.scripts import verified_runtimes


def test_real_login_without_runner_reports_not_implemented(tmp_path: Path) -> None:
    res = agy_probe.probe_real_login(tmp_path / "agy", tmp_path / "vault", env={})
    assert not res.ok and res.real_login is True
    assert res.rows == {"real_login": "not_implemented"}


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


def test_verified_runtimes_write_probe_file_check_and_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base_probe = tmp_path / "base.json"
    base_probe.write_text(
        json.dumps(
            {
                "runtime": "antigravity",
                "version": "1.5.30",
                "ok": True,
                "proven": ["pre_tool_block"],
                "rows": {"canary": "clean"},
                "hooks_sha256": "abc",
                "gate_config_sha256": "def",
                "checked_at": "2026-12-19T12:00:00+00:00",
                "real_login": False,
            }
        ),
        encoding="utf-8",
    )
    rl_probe = tmp_path / "rl.json"
    rl_probe.write_text(
        json.dumps(
            {
                "runtime": "antigravity",
                "version": "1.5.30",
                "ok": True,
                "rows": {"real_login": "pass"},
                "hooks_sha256": "abc",
                "checked_at": "2026-12-19T12:05:00+00:00",
                "real_login": True,
            }
        ),
        encoding="utf-8",
    )
    out = tmp_path / "verified.json"

    # Missing file -> --check exits 1.
    assert verified_runtimes.main(["--check", "--out", str(out)]) == 1

    # --write with both probe files.
    assert (
        verified_runtimes.main(
            ["--write", "--probe-file", str(base_probe), "--probe-file", str(rl_probe), "--out", str(out)]
        )
        == 0
    )
    doc = verified_runtimes.load_verified(out)
    assert len(doc["runtimes"]["antigravity"]["entries"]) == 1
    assert doc["runtimes"]["antigravity"]["real_login"]["status"] == "pass"

    # --check WITHOUT --probe-file validates existing entries without wiping them.
    assert verified_runtimes.main(["--check", "--out", str(out)]) == 0
    # --write WITHOUT --probe-file preserves existing entries (matches --check).
    assert verified_runtimes.main(["--write", "--out", str(out)]) == 0
    assert verified_runtimes.main(["--check", "--out", str(out)]) == 0
    assert len(verified_runtimes.load_verified(out)["runtimes"]["antigravity"]["entries"]) == 1

    # --write --probe-file merges without duplicating existing entries; --replace overwrites from scratch.
    other_probe = tmp_path / "other.json"
    other_probe.write_text(
        json.dumps(
            {
                "runtime": "antigravity",
                "version": "1.5.31",
                "ok": True,
                "proven": ["pre_tool_block"],
                "rows": {"canary": "clean"},
                "hooks_sha256": "abc",
                "gate_config_sha256": "def",
                "checked_at": "2026-12-20T12:00:00+00:00",
                "real_login": False,
            }
        ),
        encoding="utf-8",
    )
    assert verified_runtimes.main(["--write", "--probe-file", str(other_probe), "--out", str(out)]) == 0
    assert len(verified_runtimes.load_verified(out)["runtimes"]["antigravity"]["entries"]) == 2
    assert verified_runtimes.main(["--write", "--probe-file", str(base_probe), "--out", str(out)]) == 0
    assert len(verified_runtimes.load_verified(out)["runtimes"]["antigravity"]["entries"]) == 2
    assert verified_runtimes.main(["--write", "--replace", "--probe-file", str(base_probe), "--out", str(out)]) == 0
    assert len(verified_runtimes.load_verified(out)["runtimes"]["antigravity"]["entries"]) == 1
    assert verified_runtimes.load_verified(out)["runtimes"]["antigravity"]["real_login"]["status"] == "pending"

    # --check WITH mismatched --probe-file flags drift.
    assert verified_runtimes.main(["--check", "--probe-file", str(other_probe), "--out", str(out)]) == 1

    # Hand-edited non-canonical formatting -> --check exits 1.
    out.write_text(out.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert verified_runtimes.main(["--check", "--out", str(out)]) == 1

    # Stdout mode.
    assert verified_runtimes.main(["--probe-file", str(base_probe)]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["runtimes"]["antigravity"]["entries"][0]["version"] == "1.5.30"

    # Non-object probe file raises ValueError.
    bad = tmp_path / "bad.json"
    bad.write_text("[]", encoding="utf-8")
    with pytest.raises(ValueError, match="JSON object"):
        verified_runtimes.main(["--probe-file", str(bad)])
