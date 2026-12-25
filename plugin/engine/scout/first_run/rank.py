"""Local, deterministic ranking for ``scoutctl try`` items (no model calls)."""

from __future__ import annotations

from datetime import datetime, timedelta

from scout.first_run.model import Item

KIND_WEIGHT = {
    "session_open": 3.0,
    "branch": 2.0,
    "session_ask": 1.5,
    "todo": 1.0,
    "checkbox": 0.9,
    "note_line": 0.8,
}
HALF_LIFE_DAYS = 3.0


def score(item: Item, now: datetime) -> float:
    age_days = max(0.0, (now - item.at).total_seconds() / 86400)
    return 0.5 ** (age_days / HALF_LIFE_DAYS) * KIND_WEIGHT[item.kind] * (1 + 0.5 * (max(1, item.repeats) - 1))


def ranked(items: list[Item], now: datetime) -> list[Item]:
    """Score descending, then newest first, then text for a stable order."""
    by_text = sorted(items, key=lambda i: (i.text, i.project, i.ref))
    by_at = sorted(by_text, key=lambda i: i.at, reverse=True)
    return sorted(by_at, key=lambda i: score(i, now), reverse=True)


def top_by_project(
    items: list[Item], now: datetime, projects: int = 6, per_project: int = 3
) -> list[tuple[str, list[Item]]]:
    """Group ranked items by project; projects ordered by their best item, capped."""
    groups: dict[str, list[Item]] = {}
    for item in ranked(items, now):  # dict preserves first-seen (= best-item) order
        groups.setdefault(item.project, []).append(item)
    return [(name, group[:per_project]) for name, group in list(groups.items())[:projects]]


def recent(items: list[Item], now: datetime, days: int = 7) -> list[Item]:
    cutoff = now - timedelta(days=days)
    return [i for i in items if i.at >= cutoff]
