"""Release baselines: record, keep, compare (#945). No test starts a model: samples are built by hand, and
``baseline record`` runs with ``run_sample`` stood in."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from tests.eval.harness import runner as runner_mod
from tests.eval.harness.baseline import (
    BASELINES_DIR,
    baseline_path,
    compare_baselines,
    earlier_baselines,
    format_baseline_comparison,
    format_list,
    list_baselines,
    load_baseline,
    release_label,
    summarize,
    write_baseline,
)
from tests.eval.harness.checks import CheckResult
from tests.eval.harness.cli import main
from tests.eval.harness.metrics import SampleMetrics
from tests.eval.harness.runner import SampleResult

NOW = datetime(2026, 12, 13, 10, 0, tzinfo=UTC)
MODES = {"respond-telegram": "respond", "weekend-briefing": "weekend-briefing"}
CHECKOUT = {"commit": "a" * 40, "branch": "release/v0.19.0", "dirty": False}


def _metrics(calls: int) -> SampleMetrics:
    return SampleMetrics(
        calls=(), tool_call_count=calls, error_count=0, turns=calls // 2, input_tokens=1, output_tokens=1,
        cache_read_tokens=1000, cost_usd=0.5, duration_s=100.0 + calls, denials=(), model="m", mcp_servers=(),
        result_subtype="success", skipped_lines=0,
    )  # fmt: skip


def _sample(scenario: str, rep: int, passes: dict[str, bool | None], *, calls: int = 20,
            aborted: dict[str, Any] | None = None, model: str = "claude-sonnet-5") -> SampleResult:  # fmt: skip
    return SampleResult(
        scenario=scenario, rep=rep, result_dir=Path(f"/nowhere/{scenario}-{rep}"), aborted=aborted,
        metrics=None if aborted else _metrics(calls),
        checks=() if aborted else tuple(CheckResult(n, p, ()) for n, p in passes.items()),
        unstubbed=0, meta={"resolved_model": model, "started_at": "2026-12-13T10:00:00+0000"},
    )  # fmt: skip


def _doc(release: str, samples: list[SampleResult], *, cli: str = "9.9.9", dirty: bool = False) -> dict[str, Any]:
    return summarize(
        samples, release=release, engine_version=f"{release.lstrip('v')}.0", model="sonnet", cli_version=cli,
        checkout={**CHECKOUT, "dirty": dirty}, modes=MODES,
        now=NOW,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("version", "label"),
    [("0.18.32", "v0.18"), ("v0.19", "v0.19"), ("0.19.0-rc.1", "v0.19"), ("1.2.3+build", "v1.2"), (" 0.20 ", "v0.20")],
)
def test_release_label_is_the_minor_release(version: str, label: str) -> None:
    assert release_label(version) == label


def test_release_label_refuses_what_isnt_a_version() -> None:
    with pytest.raises(ValueError, match="MAJOR.MINOR"):
        release_label("main")


def test_summarize_counts_checks_and_keeps_metric_values_per_sample() -> None:
    samples = [
        _sample("respond-telegram", 1, {"respond_reply": True, "respond_commit": False}, calls=10),
        _sample("respond-telegram", 2, {"respond_reply": True, "respond_commit": None}, calls=14),
        _sample("respond-telegram", 3, {}, aborted={"reason": "error_max_budget_usd"}),
        _sample("respond-telegram", 4, {}, aborted={"reason": "api_error"}),
    ]
    doc = _doc("0.19.4", samples)
    assert (doc["release"], doc["engine_version"], doc["commit"]) == ("v0.19", "0.19.4.0", "a" * 40)
    assert doc["recorded_at"] == "2026-12-13T10:00:00Z" and doc["resolved_models"] == ["claude-sonnet-5"]
    s = doc["scenarios"]["respond-telegram"]
    assert (s["mode"], s["samples"], s["scored"], s["limit_hits"], s["aborted"]) == (
        "respond",
        4,
        2,
        1,
        {"api_error": 1},
    )
    assert s["checks"] == {
        "respond_reply": {"passed": 2, "failed": 0, "unknown": 0},
        "respond_commit": {"passed": 0, "failed": 1, "unknown": 1},
    }
    assert s["metrics"]["tool calls"] == [10.0, 14.0]
    assert "result_dir" not in json.dumps(doc) and "/nowhere" not in json.dumps(doc)  # counts, never paths


def test_a_releases_baseline_is_kept_unless_replaced(tmp_path: Path) -> None:
    doc = _doc("0.19", [_sample("respond-telegram", 1, {"respond_reply": True})])
    path = baseline_path("0.19.2", tmp_path)
    assert path == tmp_path / "v0.19.json"
    write_baseline(doc, path)
    with pytest.raises(FileExistsError, match="--replace"):
        write_baseline(doc, path)
    write_baseline({**doc, "model": "opus"}, path, replace=True)
    assert load_baseline(path)["model"] == "opus"


def test_an_interrupted_write_leaves_the_old_baseline_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "v0.19.json"
    write_baseline(_doc("0.19", [_sample("respond-telegram", 1, {"respond_reply": True})]), path)
    before = path.read_bytes()

    def interrupted(*_args: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr("tests.eval.harness.baseline.os.replace", interrupted)
    with pytest.raises(KeyboardInterrupt):
        write_baseline({**load_baseline(path), "model": "opus"}, path, replace=True)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["v0.19.json"]  # no temp file left behind


def test_earlier_baselines_are_older_releases_only(tmp_path: Path) -> None:
    for label in ("v0.17", "v0.18", "v0.19"):
        write_baseline(_doc(label, [_sample("respond-telegram", 1, {"a": True})]), tmp_path / f"{label}.json")
    assert [p.stem for p in earlier_baselines("0.18.4", tmp_path)] == ["v0.17"]
    assert [p.stem for p in earlier_baselines("0.20.0", tmp_path)] == ["v0.17", "v0.18", "v0.19"]
    assert earlier_baselines("0.17", tmp_path) == []


def test_load_refuses_what_isnt_a_baseline(tmp_path: Path) -> None:
    bad = tmp_path / "v0.1.json"
    bad.write_text(json.dumps({"schema_version": 99, "scenarios": {}}))
    with pytest.raises(ValueError, match="not a schema-1 eval baseline"):
        load_baseline(bad)


def test_list_orders_by_release_not_by_name(tmp_path: Path) -> None:
    for label in ("v0.9", "v0.18", "v0.10", "v1.0"):
        write_baseline(_doc(label, [_sample("respond-telegram", 1, {"a": True})]), tmp_path / f"{label}.json")
    (tmp_path / "notes.json").write_text("{}")
    assert [p.stem for p in list_baselines(tmp_path)] == ["v0.9", "v0.10", "v0.18", "v1.0"]
    assert list_baselines(tmp_path / "missing") == []
    (tmp_path / "v2.0.json").write_text("[]")
    listed = format_list(list_baselines(tmp_path))
    assert "v0.18  recorded 2026-12-13T10:00:00Z  engine 0.18.0  1 scenarios, 1 samples on sonnet" in listed
    assert "v2.0  unreadable" in listed
    assert format_list([]).startswith("no eval baselines recorded yet")


def _three(
    scenario: str, pattern: list[bool | None], check: str = "respond_reply", calls: int = 20
) -> list[SampleResult]:
    return [_sample(scenario, i + 1, {check: p}, calls=calls) for i, p in enumerate(pattern)]


def test_compare_flags_a_stable_check_that_now_misses_twice() -> None:
    old = _doc("v0.18", _three("respond-telegram", [True, True, True]) + _three("weekend-briefing", [True] * 3, "a"))
    new = _doc(
        "v0.19",
        _three("respond-telegram", [True, False, False], calls=60) + _three("weekend-briefing", [True] * 3, "a"),
    )
    cmp = compare_baselines(old, new)
    assert cmp.regressions == ["respond-telegram: respond_reply"]
    report = format_baseline_comparison(cmp)
    assert "== eval baselines: v0.19 vs v0.18 ==" in report and "regression" in report
    assert "WORSE" in report  # 60 calls median over an old max of 20
    assert "REGRESSION: respond-telegram: respond_reply" in report
    assert cmp.notes == []


def test_compare_reads_one_miss_as_flaky_and_names_new_and_dropped_things() -> None:
    old = _doc("v0.18", _three("respond-telegram", [True, True, True]) + _three("weekend-briefing", [True] * 3, "a"))
    new = _doc("v0.19", [
        _sample("respond-telegram", 1, {"respond_reply": True, "respond_commit": True}),
        _sample("respond-telegram", 2, {"respond_reply": False, "respond_commit": True}),
        _sample("respond-telegram", 3, {"respond_reply": True, "respond_commit": True}),
    ], cli="10.0.0", dirty=True)  # fmt: skip
    cmp = compare_baselines(old, new)
    rows = {r.name: r.verdict for r in cmp.scenarios[0].checks}
    assert rows == {"respond_reply": "flaky on head", "respond_commit": "new check"}
    assert cmp.only_old == ["weekend-briefing"] and cmp.only_new == [] and cmp.regressions == []
    assert any("Claude Code CLI: 9.9.9 → 10.0.0" in n for n in cmp.notes)
    assert any("uncommitted changes" in n for n in cmp.notes)
    report = format_baseline_comparison(cmp)
    assert "only in v0.18 (not recorded for v0.19): weekend-briefing" in report
    reverse = compare_baselines(new, old)
    assert {r.name: r.verdict for r in reverse.scenarios[0].checks}["respond_commit"] == "dropped check"
    assert "only in v0.18 (no earlier baseline): weekend-briefing" in format_baseline_comparison(reverse)


def test_compare_counts_checks_that_stopped_scoring_and_run_limits() -> None:
    old = _doc("v0.18", _three("respond-telegram", [True, True, True]))
    new = _doc("v0.19", _three("respond-telegram", [True, None, None]) + [
        _sample("respond-telegram", 4, {}, aborted={"reason": "runner_timeout"}),
        _sample("respond-telegram", 5, {}, aborted={"reason": "no_session"}),
    ])  # fmt: skip
    cmp = compare_baselines(old, new)
    rows = {r.name: r for r in cmp.scenarios[0].checks}
    assert rows["respond_reply"].verdict == "regression (new not evaluated)"
    assert rows["within limits"].new == (4, 5)
    assert any("aborted samples" in n and "no_session" in n for n in cmp.notes)


# ---- the CLI ----------------------------------------------------------------------------------------------------


def test_cli_compare_and_list(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["baseline", "compare", "--dir", str(tmp_path)]) == 2
    assert "a comparison needs two" in capsys.readouterr().err
    write_baseline(_doc("v0.18", _three("respond-telegram", [True] * 3)), tmp_path / "v0.18.json")
    write_baseline(_doc("v0.19", _three("respond-telegram", [True] * 3)), tmp_path / "v0.19.json")
    write_baseline(_doc("v0.20", _three("respond-telegram", [True, False, False])), tmp_path / "v0.20.json")
    assert main(["baseline", "compare", "--dir", str(tmp_path)]) == 1  # the two newest: v0.19 → v0.20 regressed
    assert "v0.20 vs v0.19" in capsys.readouterr().out
    assert main(["baseline", "compare", "--from", "0.18", "--to", "0.19.3", "--dir", str(tmp_path)]) == 0
    assert "v0.19 vs v0.18" in capsys.readouterr().out
    assert main(["baseline", "compare", "--from", "0.18", "--dir", str(tmp_path)]) == 2
    assert "both --from and --to" in capsys.readouterr().err
    assert main(["baseline", "compare", "--from", "0.18", "--to", "0.7", "--dir", str(tmp_path)]) == 2
    assert main(["baseline", "list", "--dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out.count("recorded 2026-12-13") == 3


def test_the_committed_baselines_folder_holds_only_baselines() -> None:
    for path in list_baselines(BASELINES_DIR):
        load_baseline(path)  # every committed one parses
    assert not [p for p in BASELINES_DIR.glob("*.json") if p not in list_baselines(BASELINES_DIR)]


@pytest.fixture
def stand_in(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """``run_sample`` stood in: a passing sample per call, with no runner and no session."""
    started: list[str] = []

    def fake_run_sample(scenario: Any, *, rep: int, arm: str, **_kw: Any) -> SampleResult:
        started.append(f"{scenario.name}:{rep}:{arm}")
        return _sample(scenario.name, rep, {c: True for c in scenario.checks})

    monkeypatch.setattr(runner_mod, "run_sample", fake_run_sample)
    return started


def _record(tmp_path: Path, *extra: str) -> int:
    fixed = ["--yes", "--dir", str(tmp_path / "b"), "--claude", "/usr/bin/true", "--cli-version", "9.9.9"]
    return main(
        ["baseline", "record", "respond-telegram", "--reps", "2", *fixed, "--results", str(tmp_path / "r"), *extra]
    )


def test_cli_record_writes_the_release_baseline_then_compares_with_the_last(
    tmp_path: Path, stand_in: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    write_baseline(_doc("v0.18", _three("respond-telegram", [True] * 3)), tmp_path / "b" / "v0.18.json")
    assert _record(tmp_path, "--release", "0.19.0") == 0
    out = capsys.readouterr().out
    assert stand_in == ["respond-telegram:1:baseline-v0.19", "respond-telegram:2:baseline-v0.19"]
    assert "Will start 2 sessions (respond-telegram ×2) on sonnet" in out
    assert "compared with v0.18 after" in out and "v0.19 vs v0.18" in out
    doc = load_baseline(tmp_path / "b" / "v0.19.json")
    assert doc["scenarios"]["respond-telegram"]["checks"]["respond_reply"] == {"passed": 2, "failed": 0, "unknown": 0}
    assert doc["cli_version"] == "9.9.9" and doc["scenarios"]["respond-telegram"]["mode"] == "respond"

    assert _record(tmp_path, "--release", "0.19.0") == 2  # never over the release's own baseline by accident
    assert "already recorded" in capsys.readouterr().err
    assert _record(tmp_path, "--release", "0.19.0", "--replace") == 0
    assert len(stand_in) == 4
    capsys.readouterr()
    # Re-recording an older release while a later one exists compares it with the release before it, never forwards.
    write_baseline(_doc("v0.17", _three("respond-telegram", [True] * 3)), tmp_path / "b" / "v0.17.json")
    assert _record(tmp_path, "--release", "0.18.0", "--replace") == 0
    out = capsys.readouterr().out
    assert "compared with v0.17 after" in out and "v0.18 vs v0.17" in out and "v0.19" not in out


def test_cli_record_refuses_a_bad_plan_before_any_session(
    tmp_path: Path, stand_in: list[str], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _record(tmp_path, "--release", "main") == 2
    assert _record(tmp_path, "--reps", "11") == 2
    assert "--many" in capsys.readouterr().err
    assert main(["baseline", "record", "no-such-scenario", "--yes", "--dir", str(tmp_path)]) == 2
    assert main(["baseline", "record", "busy-weekday", "--today", "2026-12-12", "--yes", "--dir", str(tmp_path)]) == 2
    assert "needs a weekday" in capsys.readouterr().err
    monkeypatch.setattr("shutil.which", lambda _name: None)
    assert main(["baseline", "record", "respond-telegram", "--yes", "--dir", str(tmp_path)]) == 2
    assert "no claude on PATH" in capsys.readouterr().err
    assert stand_in == []


def test_cli_record_stops_when_the_login_is_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_login(*_a: Any, **_k: Any) -> SampleResult:
        raise runner_mod.LoginRequired("Claude Code is not logged in")

    monkeypatch.setattr(runner_mod, "run_sample", no_login)
    assert _record(tmp_path) == 2
    assert not (tmp_path / "b").exists()
