"""The README's replay (docs/demo/replay, docs/assets/scout-replay.svg) names no real person or org,
and the committed SVG is exactly what the renderer makes from the committed events.

Both come from one real eval run (docs/demo/record-replay.sh); the events file is the record of what
that run did, so a change to the renderer re-renders the SVG from it, never the other way round.
"""

from __future__ import annotations

from pathlib import Path

from scout.replay.events import read_events
from scout.replay.render import to_svg
from scout.replay.saved import DEMO_SHA256, is_demo
from tests.eval.harness.scrub import EVAL_ROOT, load_allowlist, scan

REPO = Path(__file__).resolve().parents[4]
REPLAY_DIR = REPO / "docs" / "demo" / "replay"
EVENTS = REPLAY_DIR / "replay-demo.jsonl"
SVG = REPO / "docs" / "assets" / "scout-replay.svg"


def test_demo_events_exist_and_tell_the_story() -> None:
    events = read_events(EVENTS)
    kinds = {e.kind for e in events}
    assert {"run", "read", "claim", "commit", "end"} <= kinds
    assert events[0].data["label"] == "demo vault · invented data"


def test_the_demo_is_known_by_its_bytes() -> None:
    """Only the committed demo plays with its text (`scoutctl replay play`), so a new one needs its new hash."""
    import hashlib

    now = hashlib.sha256(EVENTS.read_bytes()).hexdigest()
    assert is_demo(EVENTS.read_bytes()), f'docs/demo/replay/replay-demo.jsonl changed: set DEMO_SHA256 = "{now}"'
    assert DEMO_SHA256 == now


def test_demo_events_scan_clean() -> None:
    findings = scan(REPLAY_DIR, load_allowlist(EVAL_ROOT / "allowlist.txt"))
    assert findings == [], "\n".join(f"{f.path}:{f.line}: {f.kind} {f.token!r}" for f in findings)


def test_demo_svg_matches_events() -> None:
    assert SVG.read_text(encoding="utf-8") == to_svg(read_events(EVENTS)), (
        "docs/assets/scout-replay.svg is stale: from the repo root run "
        "`PYTHONPATH=plugin/engine plugin/engine/.venv/bin/python -m scout replay play "
        "docs/demo/replay/replay-demo.jsonl --svg docs/assets/scout-replay.svg`"
    )
