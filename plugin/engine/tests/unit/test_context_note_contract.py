"""Synthetic context note contract. Regenerate only with SCOUT_REGEN_CONTRACT=1."""

from __future__ import annotations

import json
import os
from pathlib import Path

REGEN = os.environ.get("SCOUT_REGEN_CONTRACT") == "1"
CANONICAL = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "context-note.json"


def entry(date: str, text: str, time: str | None = None, run: str | None = None) -> dict:
    return {"date": date, "time": time, "run": run, "text": text}


def case(
    markdown: str,
    timeline: list[dict],
    *,
    facts: list[dict] | None = None,
    prose: str = "",
    carried: list[str] | None = None,
) -> dict:
    return {
        "markdown": markdown,
        "keyFacts": facts or [],
        "timeline": timeline,
        "prose": prose,
        "carried": carried or [],
    }


def contract() -> dict:
    canonical = case(
        "## Key facts\n- **Owner:** [[people/priya|Priya]]\n- **Reference:** PROJ-1234\n"
        "- **Due:** 2026-12-18\n\n## Timeline\n"
        "- 2026-12-11 14:15 (research): Checked PROJ-1234.\n"
        "- 2026-12-11 (briefing): Priya replied.\n"
        "- 2026-12-10 (consolidation): stepped down, past due with no news\n"
        "- 2026-12-09 (dreaming): still waiting\n"
        "- 2026-12-08 (Alex): Please ask Sam.\n\n## Background\nUnclassified background.\n\n"
        "## Carried detail\n- 2026-12-01 (briefing): Sam linked [[people/priya]].\n"
        "- 2026-11-30 (consolidation): stepped down, past due with no news\n",
        [
            entry("2026-12-11", "Checked PROJ-1234.", "14:15", "research"),
            entry("2026-12-11", "Priya replied.", run="briefing"),
            entry("2026-12-10", "stepped down, past due with no news", run="consolidation"),
            entry("2026-12-09", "still waiting", run="dreaming"),
            entry("2026-12-08", "Please ask Sam.", run="Alex"),
        ],
        facts=[
            {"label": "Owner", "value": "[[people/priya|Priya]]"},
            {"label": "Reference", "value": "PROJ-1234"},
            {"label": "Due", "value": "2026-12-18"},
        ],
        prose="## Background\nUnclassified background.",
        carried=[
            "2026-12-01 (briefing): Sam linked [[people/priya]].",
            "2026-11-30 (consolidation): stepped down, past due with no news",
        ],
    )
    rows = [
        ("- 2026-12-11 (briefing): Priya replied.", "2026-12-11", None, "briefing", "Priya replied."),
        ("- 2026-12-11 14:15 (research): Checked PROJ-1234.", "2026-12-11", "14:15", "research", "Checked PROJ-1234."),
        (
            "- 2026-12-10 14:15 CET (consolidation): Sam confirmed.",
            "2026-12-10",
            "14:15 CET",
            "consolidation",
            "Sam confirmed.",
        ),
        (
            "- 2026-12-10 18:3x CET (dreaming): Linked [[people/priya]].",
            "2026-12-10",
            "18:3x CET",
            "dreaming",
            "Linked [[people/priya]].",
        ),
        ("- 2026-12-09 19:1x: Alex replied.", "2026-12-09", "19:1x", None, "Alex replied."),
        ("- 2026-12-09: Sam sent the draft.", "2026-12-09", None, None, "Sam sent the draft."),
        ("- Dec 8: Priya reviewed.", "2026-12-08", None, None, "Priya reviewed."),
        ("- **2026-12-08** (briefing): Found the thread.", "2026-12-08", None, "briefing", "Found the thread."),
        ("- 2026-12-08 (Alex): Please ask Sam.", "2026-12-08", None, "Alex", "Please ask Sam."),
        (
            "- 2026-12-08 (legacy-run): Kept for compatibility.",
            "2026-12-08",
            None,
            "legacy-run",
            "Kept for compatibility.",
        ),
        ("## 2026-12-07\n- Sam sent a quote.", "2026-12-07", None, None, "Sam sent a quote."),
        (
            "## 2026-12-07\n14:15 CET (research): Checked the quote.",
            "2026-12-07",
            "14:15 CET",
            "research",
            "Checked the quote.",
        ),
    ]
    legacy = [case(md, [entry(date, text, time, run)]) for md, date, time, run, text in rows]
    for prose in (
        "- Waiting for Priya.",
        "  - 2026-12-11: Nested background.",
        "```\n- 2026-12-11: Code only.\n```",
        "- 2026-02-30: Invalid date.",
    ):
        legacy.append(case(prose, [], prose=prose))
    legacy.append(
        case(
            "## 2026-12-07\nFirst paragraph.\n\nSecond [[people/sam|paragraph]].\n## Background\n- Waiting for Priya.",
            [entry("2026-12-07", "First paragraph.\n\nSecond [[people/sam|paragraph]].")],
            prose="## Background\n- Waiting for Priya.",
        )
    )
    legacy.append(
        case(
            "## Carried detail\n- 2026-12-01 (legacy-run): Kept [[people/sam]].",
            [],
            carried=["2026-12-01 (legacy-run): Kept [[people/sam]]."],
        )
    )
    return {"canonical": canonical, "legacy": legacy}


def test_context_note_contract() -> None:
    generated = (json.dumps(contract(), indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    if REGEN:
        CANONICAL.write_bytes(generated)
    assert CANONICAL.read_bytes() == generated, "regenerate with SCOUT_REGEN_CONTRACT=1, then cp the app fixture"
