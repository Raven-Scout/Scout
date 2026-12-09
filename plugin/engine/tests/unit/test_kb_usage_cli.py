"""``scoutctl kb usage``: the reader gate, arguments, refresh/backfill and the audit row (kb usage, part 8)."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout import paths
from scout.cli import app
from scout.kb.usage import collect
from scout.kb.usage.cli_args import parse_since, vault_page
from scout.kb.usage.collect import CollectResult
from scout.kb.usage.extract import Read
from scout.kb.usage.ledger import SessionRow, Work, append_rows
from scout.kb.usage.match import KB_CALL_RE, KB_READ_RE, command_kb_paths
from scout.sessions import index

runner = CliRunner()
ATLAS = "knowledge-base/projects/atlas/atlas.md"
CEDAR = "knowledge-base/projects/cedar/cedar.md"
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


def _page(vault: Path, rel: str, front: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{front}\n---\n# Page\n", encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = (tmp_path / "vault").resolve()
    _page(v, ATLAS, "name: atlas\ntype: project\npriority: 🔴")
    (v / paths.VAULT_MARKER).write_text("# test vault\n", encoding="utf-8")
    when = datetime.now(UTC).isoformat()
    append_rows(
        paths.cache_dir(v),
        [Read("s1", "t1", ATLAS, when, False, "check the plan")],
        [Work("s1", "atlas", "repo", ["atlas-api"], when)],
        [SessionRow("s1", "owner:atlas-api")],
    )
    return v


@pytest.fixture(autouse=True)
def _no_real_work(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """The index build and the backfill never run for real; calls are recorded."""
    calls: dict[str, list[Any]] = {"run": [], "backfill": []}

    def fake_run(**kw: Any) -> None:
        calls["run"].append(kw)

    def fake_backfill(vault: Path, claude_home: Path, *, since: datetime, home: Path) -> CollectResult:
        calls["backfill"].append((vault, claude_home, since, home))
        return CollectResult(files_read=3, rows=7, errors=0)

    monkeypatch.setattr(index, "run", fake_run)
    monkeypatch.setattr(collect, "backfill", fake_backfill)
    return calls


def usage(vault: Path, *args: str, reader: str | None = None, env: dict[str, str] | None = None) -> Result:
    """``kb usage --repo <vault>`` with ``vault`` as the Scout data directory unless ``env`` says otherwise."""
    full = {"SCOUT_DATA_DIR": str(vault), **(env or {})}
    if reader is not None:
        full["SCOUT_READER"] = reader
    return runner.invoke(app, ["kb", "usage", *args, "--repo", str(vault)], env=full)


def _log(vault: Path) -> list[dict[str, Any]]:
    path = vault / ".scout-logs" / "kb-reads.jsonl"
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


@pytest.mark.parametrize("reader", ["elsewhere", "delegate:duet", "agent:person:priya@example.com"])
def test_other_readers_are_refused_before_any_work(vault: Path, reader: str, _no_real_work: dict) -> None:
    result = usage(vault, "--backfill", reader=reader)
    assert result.exit_code == 2
    assert "owner's own sessions" in result.stderr
    assert _no_real_work == {"run": [], "backfill": []}
    assert _log(vault)[-1]["command"] == "usage"


def test_bad_since_exits_2(vault: Path) -> None:
    for bad in ["0d", "abc", "7", "2026-13-40", "-3d"]:
        result = usage(vault, "--since", bad)
        assert result.exit_code == 2, bad
        assert "--since" in result.stderr


def test_no_refresh_reads_ledger_only(vault: Path, _no_real_work: dict) -> None:
    result = usage(vault, "--no-refresh")
    assert result.exit_code == 0
    assert _no_real_work["run"] == []
    assert ATLAS in result.stdout


def test_json_has_schema_version(vault: Path) -> None:
    result = usage(vault, "--json", "--no-refresh")
    doc = json.loads(result.stdout)
    assert doc["schema_version"] == 1
    assert doc["summary"]["reads"] == 1


def test_autonomous_call_is_audited_and_is_not_a_page_read(vault: Path) -> None:
    result = usage(vault, "--no-refresh", "--page", ATLAS, reader="autonomous")
    assert result.exit_code == 0
    row = _log(vault)[-1]
    assert row["command"] == "usage" and row["reader"] == "autonomous"
    assert (row["paths_returned"], row["private_paths"]) == (1, 0)  # the report names ATLAS, labelled normal
    cmd = f"scripts/scoutctl kb usage --page {ATLAS}"
    assert not KB_READ_RE.search(cmd) and not KB_CALL_RE.search(cmd)
    assert command_kb_paths(cmd, vault, [vault]) == []


def test_refresh_runs_for_the_data_dir_vault(vault: Path, _no_real_work: dict) -> None:
    result = usage(vault, env={"SCOUT_DATA_DIR": str(vault)})
    assert result.exit_code == 0
    assert _no_real_work["run"] == [{"use_gh": False, "render": False}]


def test_refresh_is_skipped_for_another_vault(vault: Path, tmp_path: Path, _no_real_work: dict) -> None:
    result = usage(vault, env={"SCOUT_DATA_DIR": str(tmp_path / "elsewhere")})
    assert result.exit_code == 0
    assert _no_real_work["run"] == []
    assert "refresh skipped" in result.stderr


def test_refresh_failure_still_reports(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(**kw: Any) -> None:
        raise RuntimeError("no index")

    monkeypatch.setattr(index, "run", boom)
    result = usage(vault, env={"SCOUT_DATA_DIR": str(vault)})
    assert result.exit_code == 0
    assert "refresh failed: RuntimeError" in result.stderr
    assert "no index" not in result.stderr  # never the exception text: it can name a path
    assert ATLAS in result.stdout


def _raise_inside_the_engine(vault: Path) -> None:
    from scout.kb.privacy import normalize_rel

    normalize_rel(vault, vault.parent / "elsewhere" / "secret-name.md")  # ValueError, raised in kb/privacy.py


def test_a_failed_refresh_or_backfill_says_where_it_failed(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The type alone ("refresh failed: ValueError") names nothing to look at.
    The line now carries the engine frame that raised, and still never the text."""
    monkeypatch.setattr(index, "run", lambda **kw: _raise_inside_the_engine(vault))
    monkeypatch.setattr(collect, "backfill", lambda *a, **kw: _raise_inside_the_engine(vault))
    result = usage(vault, "--backfill", env={"SCOUT_DATA_DIR": str(vault)})
    assert result.exit_code == 0
    for step in ("refresh", "backfill"):
        assert re.search(rf"{step} failed: ValueError at kb/privacy\.py:\d+ in normalize_rel", result.stderr), step
    assert "secret-name" not in result.stderr and str(vault.parent) not in result.stderr
    assert ATLAS in result.stdout


@pytest.mark.parametrize("window", [[], ["--since", "2026-11-01"], ["--since", "7d"]])
def test_backfill_reaches_back_a_year_whatever_since_says(vault: Path, _no_real_work: dict, window: list) -> None:
    result = usage(vault, "--backfill", *window, "--no-refresh")
    assert result.exit_code == 0
    (v, claude_home, since, home) = _no_real_work["backfill"][0]
    assert v == vault and abs(since - (datetime.now(UTC) - timedelta(days=365))) < timedelta(minutes=5)
    assert claude_home == Path.home() / ".claude" and home == Path.home()
    first = result.stdout.splitlines()[0]
    assert f"since {since.date()}" in first and "3 transcripts" in first and "7 rows" in first


def test_backfill_not_in_json_document(vault: Path) -> None:
    doc = json.loads(usage(vault, "--backfill", "--since", "2026-11-01", "--json", "--no-refresh").stdout)
    assert doc["schema_version"] == 1
    assert doc["since"] == datetime(2026, 11, 1, tzinfo=UTC).isoformat()  # --since still sets the report window


def test_backfill_failure_still_reports(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **kw: Any) -> None:
        raise OSError("disk")

    monkeypatch.setattr(collect, "backfill", boom)
    result = usage(vault, "--backfill", "--no-refresh")
    assert result.exit_code == 0
    assert "backfill failed: OSError" in result.stderr and "disk" not in result.stderr
    assert ATLAS in result.stdout


def test_backfill_with_errors_says_so(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(collect, "backfill", lambda *a, **kw: CollectResult(1, 0, 2))
    result = usage(vault, "--backfill", "--no-refresh")
    assert "2 errors" in result.stdout.splitlines()[0]


def test_page_forms_are_normalised(vault: Path) -> None:
    for form in [f"./{ATLAS}", str(vault / ATLAS), ATLAS]:
        doc = json.loads(usage(vault, "--page", form, "--json", "--no-refresh").stdout)
        assert [r["session"] for r in doc["page_reads"]] == ["s1"], form


def test_page_outside_the_vault_exits_2(vault: Path) -> None:
    result = usage(vault, "--page", "/etc/passwd", "--no-refresh")
    assert result.exit_code == 2 and "inside the vault" in result.stderr


def test_unknown_page_is_empty_not_an_error(vault: Path) -> None:
    doc = json.loads(usage(vault, "--page", "knowledge-base/nope.md", "--json", "--no-refresh").stdout)
    assert doc["page_reads"] == []


def test_parse_since_forms() -> None:
    assert parse_since("7d", NOW) == datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    assert parse_since("2026-11-01", NOW) == datetime(2026, 11, 1, tzinfo=UTC)
    from scout.kb.read import UsageError

    with pytest.raises(UsageError):
        parse_since("99999999999d", NOW)
    with pytest.raises(UsageError):
        vault_page(Path("/nonexistent-vault"), "")


def test_backfill_is_skipped_for_another_vault(vault: Path, tmp_path: Path, _no_real_work: dict) -> None:
    result = usage(vault, "--backfill", "--no-refresh", env={"SCOUT_DATA_DIR": str(tmp_path / "elsewhere")})
    assert result.exit_code == 0
    assert _no_real_work["backfill"] == []
    assert "backfill skipped" in result.stderr


@pytest.mark.parametrize("extra", [["--backfill"], []])
def test_a_scheduled_run_never_aims_the_ledger_at_another_folder(
    vault: Path, tmp_path: Path, _no_real_work: dict, extra: list[str]
) -> None:
    other = tmp_path / "public-checkout"
    other.mkdir()
    env = {"SCOUT_DATA_DIR": str(vault), "SCOUT_MODE": "research"}
    result = runner.invoke(app, ["kb", "usage", *extra, "--json", "--repo", str(other)], env=env)
    assert result.exit_code == 3
    assert json.loads(result.stdout)["written"] is False
    assert _no_real_work == {"run": [], "backfill": []}
    assert not (other / ".scout-cache").exists()
    assert _log(vault)[-1]["command"] == "usage"


def test_a_scheduled_run_reports_on_its_own_vault(vault: Path, _no_real_work: dict) -> None:
    result = usage(vault, "--backfill", "--no-refresh", env={"SCOUT_MODE": "research"})
    assert result.exit_code == 0
    assert [b[0] for b in _no_real_work["backfill"]] == [vault]


def test_private_pages_carry_their_label(vault: Path) -> None:
    _page(vault, CEDAR, "name: cedar\ntype: project\npriority: 🟡\nvisibility: private")
    when = datetime.now(UTC).isoformat()
    append_rows(
        paths.cache_dir(vault), [], [Work("s2", "cedar", "wrote", [CEDAR], when)], [SessionRow("s2", "run:research")]
    )
    text = usage(vault, "--no-refresh", reader="autonomous")
    assert text.exit_code == 0
    assert f"  [private] {CEDAR}" in text.stdout.splitlines()  # the unread list
    assert f"[private] cedar ({CEDAR})" in text.stdout  # the miss
    assert f"wrote [private] {CEDAR}" in text.stdout
    row = _log(vault)[-1]
    assert row["private_paths"] == 1 and row["paths_returned"] == 2
    doc = json.loads(usage(vault, "--json", "--no-refresh", reader="autonomous").stdout)
    assert doc["important_unread"] == [{"page": CEDAR, "label": doc["important_unread"][0]["label"]}]
    assert doc["important_unread"][0]["label"]["visibility"] == "private"
    miss = doc["misses"][0]
    assert miss["label"]["visibility"] == "private"
    assert [lab["visibility"] for lab in miss["sessions"][0]["labels"]] == ["private"]
    assert {p["page"]: p["label"]["visibility"] for p in doc["pages"]} == {ATLAS: "normal"}
