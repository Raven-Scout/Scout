"""The session-tokens Stop hook runs after every turn of every Claude Code session on the machine (#924).

Before #924 each Stop read the whole transcript and appended another row. A long
session paid for its whole history on every turn, and the rows file grew by a row
per turn. These pin the shape that replaced it: a later Stop costs a fraction of
the first, however long the transcript, and a rows file full of old duplicates is
healed once and stays small. Budgets are generous for CI; the ratio is the point.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

import pytest

from scout.hooks import session_tokens

pytestmark = pytest.mark.perf

MESSAGES = 3000  # a long session: about 25 MB of transcript
SESSIONS = 3000
STOPS_PER_SESSION = 10  # what the old hook left: a row per Stop
LATER_STOP_BUDGET_S = 0.5
HEAL_BUDGET_S = 5.0
MODEL = "claude-opus-5"


def _message(n: int) -> str:
    usage = {
        "input_tokens": 12,
        "output_tokens": 900,
        "cache_read_input_tokens": 40000,
        "cache_creation_input_tokens": 800,
    }
    rows = [
        {
            "type": "assistant",
            "message": {
                "id": f"msg_{n:08d}",
                "role": "assistant",
                "model": MODEL,
                "content": [{"type": block, "text": "x" * 300}],
                "usage": usage,
            },
        }
        for block in ("thinking", "text", "tool_use")
    ]
    result = [{"type": "tool_result", "content": "line of tool output\n" * 300}]
    rows.append({"type": "user", "message": {"role": "user", "content": result}})
    return "".join(json.dumps(row) + "\n" for row in rows)


def _old_rows(sessions: int, stops: int) -> str:
    lines = []
    for stop in range(stops):
        for s in range(sessions):
            row = {
                "ts": f"2026-11-{1 + stop:02d}T10:{s // 60 % 60:02d}:{s % 60:02d}Z",
                "ts_et": f"2026-11-{1 + stop:02d} 06:00 EDT",
                "session_id": f"00000000-0000-4000-8000-{s:012d}",
                "scout_mode": "manual",
                "cwd": "/work/project-a/some/folder",
                "primary_model": MODEL,
                "input_tokens": 1000 * (stop + 1),
                "output_tokens": 2000 * (stop + 1),
                "cache_read_input_tokens": 300000 * (stop + 1),
                "cache_creation_input_tokens": 4000,
                "cost_usd": 1.25 * (stop + 1),
                "num_turns": 10 * (stop + 1),
                "duration_ms": 0,
                "error": None,
            }
            lines.append(json.dumps(row, separators=(",", ":")) + "\n")
    return "".join(lines)


@pytest.fixture
def tracker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "logs" / "session-tokens.jsonl"
    path.parent.mkdir()
    monkeypatch.setenv("SCOUT_MODE", "manual")
    monkeypatch.setenv("SESSION_TOKENS_TRACKER", str(path))
    return path


def _stop(transcript: Path) -> float:
    body = json.dumps({"session_id": "sess-long", "transcript_path": str(transcript), "cwd": "/work"})
    start = time.perf_counter()
    assert session_tokens.run(stdin=io.StringIO(body)) is not None
    return time.perf_counter() - start


def _rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def test_a_later_stop_does_not_pay_for_the_whole_transcript(tracker: Path, tmp_path: Path) -> None:
    transcript = tmp_path / "t.jsonl"
    with transcript.open("w", encoding="utf-8") as f:
        for n in range(MESSAGES):
            f.write(_message(n))

    first = _stop(transcript)
    later = []
    for n in range(MESSAGES, MESSAGES + 5):
        with transcript.open("a", encoding="utf-8") as f:
            f.write(_message(n))
        later.append(_stop(transcript))

    [row] = _rows(tracker)
    assert row["num_turns"] == MESSAGES + 5
    assert min(later) < LATER_STOP_BUDGET_S, f"a later Stop took {min(later):.3f}s (budget {LATER_STOP_BUDGET_S}s)"
    assert min(later) < first / 2, (
        f"a later Stop took {min(later):.3f}s against {first:.3f}s for the first: "
        "it should read only the transcript's new rows"
    )


def test_a_rows_file_full_of_duplicates_heals_once_and_stays_small(tracker: Path, tmp_path: Path) -> None:
    tracker.write_text(_old_rows(SESSIONS, STOPS_PER_SESSION), encoding="utf-8")
    bloated = tracker.stat().st_size
    transcript = tmp_path / "t.jsonl"
    transcript.write_text("".join(_message(n) for n in range(20)), encoding="utf-8")

    heal = _stop(transcript)
    assert len(_rows(tracker)) == SESSIONS + 1
    assert tracker.stat().st_size < bloated / (STOPS_PER_SESSION - 1)
    assert heal < HEAL_BUDGET_S, (
        f"healing {SESSIONS * STOPS_PER_SESSION} rows took {heal:.2f}s (budget {HEAL_BUDGET_S}s)"
    )

    later = []
    for n in range(20, 25):
        with transcript.open("a", encoding="utf-8") as f:
            f.write(_message(n))
        later.append(_stop(transcript))
    assert len(_rows(tracker)) == SESSIONS + 1
    assert min(later) < LATER_STOP_BUDGET_S, (
        f"a Stop beside {SESSIONS} sessions' rows took {min(later):.3f}s (budget {LATER_STOP_BUDGET_S}s)"
    )
