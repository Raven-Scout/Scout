"""Event triggers when a connector or the disk fails: nothing is acted on twice, and run health says when they stop."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from scout import health, safe_write
from scout.triggers import engine
from scout.triggers.sources.slack import SlackSource

NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
MENTION = {"ts": f"{NOW.timestamp() - 60:.6f}", "user": "U2", "text": "hi", "channel": {"id": "C1", "name": "general"}}


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-state").mkdir(parents=True)
    (v / ".scout-state" / "triggers.yaml").write_text(
        "triggers:\n  - id: mentions\n    source: slack\n    match: {type: mention}\n"
        "    action: {kind: notify, via: [telegram]}\n    daily_fire_cap: 2\n",
        encoding="utf-8",
    )
    return v


def _answer(*matches: Any) -> dict[str, Any]:
    return {"ok": True, "messages": {"matches": list(matches)}}


def _tick(vault: Path, answer: Any, *, n: int = 0, sent: list[str] | None = None) -> engine.EvalResult:
    source = SlackSource(user_id="U1", token_reader=lambda: "x", http_get=lambda *_a, **_k: answer)
    return engine.evaluate(
        vault=vault,
        now=NOW + timedelta(minutes=5 * n),
        sources={"slack": source},
        send_telegram=lambda **kw: (sent if sent is not None else []).append(kw["body"]),
    )


def _finding(vault: Path) -> health.Finding | None:
    found = health.evaluate(vault, now=NOW, home=vault.parent).findings
    return next((f for f in found if f.id.startswith("triggers.failing")), None)


def test_a_fire_that_cannot_be_remembered_waits(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = safe_write.atomic_write_text

    def full(path: Path, text: str, **kw: Any) -> None:
        if Path(path).name == engine.DEDUP_FILENAME:
            raise OSError(28, "No space left on device")
        real(path, text, **kw)

    sent: list[str] = []
    with monkeypatch.context() as m:
        m.setattr(safe_write, "atomic_write_text", full)
        for n in range(3):
            result = _tick(vault, _answer(MENTION), n=n, sent=sent)
            assert result.errors == [{"source": "slack", "error": "trigger-fires.json can't be written"}]
    assert sent == []
    for n in (3, 4):
        _tick(vault, _answer(MENTION), n=n, sent=sent)
    assert len(sent) == 1  # once there is room again, and once only


@pytest.mark.parametrize("junk", ["text", None, {**MENTION, "ts": "nan"}, {**MENTION, "ts": "inf"}, {"ts": "x"}])
def test_a_garbled_message_hides_no_other(vault: Path, junk: Any) -> None:
    sent: list[str] = []
    result = _tick(vault, _answer(junk, MENTION), sent=sent)
    assert result.errors == [] and len(sent) == 1


def test_a_message_with_a_garbled_channel_still_counts(vault: Path) -> None:
    assert len(_tick(vault, _answer({**MENTION, "channel": "C1"})).fired) == 1


@pytest.mark.parametrize("answer", ["<html>", None, [], {"ok": True, "messages": {"matches": "none"}}, {"ok": False}])
def test_run_health_names_a_source_that_fails_for_an_hour_of_ticks(vault: Path, answer: Any) -> None:
    for n in range(health.TRIGGER_FAILING_TICKS):
        assert _finding(vault) is None
        assert "slack search.messages failed" in _tick(vault, answer, n=n).errors[0]["error"]
    finding = _finding(vault)
    assert finding is not None and finding.severity == "yellow" and finding.since == NOW
    assert "Scout can't check slack" in finding.summary
    _tick(vault, _answer(), n=20)
    assert _finding(vault) is None and engine.read_failures(vault) == {}


def test_run_health_names_a_triggers_file_with_a_mistake(vault: Path) -> None:
    config = vault / ".scout-state" / "triggers.yaml"
    config.write_text("triggers: [{id: x}]\n", encoding="utf-8")
    for n in range(health.TRIGGER_FAILING_TICKS):
        _tick(vault, _answer(), n=n)
    finding = _finding(vault)
    assert finding is not None and "triggers.yaml, has a mistake" in finding.summary
    config.unlink()
    assert _finding(vault) is None


def test_a_failures_file_that_cannot_be_read_or_written_is_no_failure(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = engine.failures_path(vault)
    path.parent.mkdir(parents=True)
    for text in ("not json", "[]", json.dumps({"slack": "x", "github": {"ticks": "many"}})):
        path.write_text(text, encoding="utf-8")
        assert engine.read_failures(vault) == {}

    def full(*_a: Any, **_k: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(safe_write, "atomic_write_text", full)
    assert _tick(vault, None).errors
