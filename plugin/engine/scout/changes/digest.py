"""``scoutctl changes digest``: the "What Scout is working on" document (spec §10).

Assembled deterministically from the two reports and the work queue; no model call, so it can't drift from the data.
``build_digest`` returns the v1 document the app's Changes tab and the weekly DM share; ``render_text`` is the plain
text layout, at most 12 lines, with empty sections left out. Readers never raise.

**The weekly message** (spec §9.2). ``weekly_digest`` is the same document over the last full Monday-to-Sunday week,
and only when a message is owed: Monday to Wednesday, not sent yet (``mark_weekly_sent``), and something to say. A
run sends it as its own Slack DM (phases/connectors/slack.md).

**Private notes.** The digest quotes text a run wrote (change summaries) and wishlist titles, and either can name a
private note. ``private_filter`` is what leaves those items out for a shared surface, silently: a place on a list goes
to the next item, and nothing says one was left out. It sees what ``kb check-outbound`` sees and no more, so whatever
sends the digest still runs that check (tests/unit/test_digest_outbound_guard.py)."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

from scout.changes.gloss import read_note
from scout.changes.models import SCHEMA_VERSION
from scout.changes.report import changes_report, engagement_report
from scout.changes.settings import read_settings
from scout.plural import count
from scout.yaml_safe import load_yaml

MAX_ITEMS = 3
MAX_LINES = 12
WEEK = 7
_PRIORITY = {"high": 0, "medium": 1, "low": 2}
_OPEN_STATES = frozenset({"open", "in-progress"})
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_BARS = "▁▂▃▄▅▆▇█"
# The weekly message is Monday's. A run that finds Monday's never went (a holiday, a laptop that was off) still sends
# it until Wednesday; after that the next Monday is closer than the last, so that week goes without.
WEEKLY_DAYS = 3
WEEKLY_NAME = "changes-weekly.json"
_WEEKLY_SCHEMA = 1


def _shown(_text: str) -> bool:
    return False


def _local_start(day: date, tz: ZoneInfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz)


def _wishlist(vault: Path, hide: Callable[[str], bool]) -> list[dict[str, str]]:
    """Open or in-progress items of ``docs/wishlist/*.md``, high priority first, then oldest; a file that doesn't parse,
    a symlink or an oversized file is skipped, and so is an item whose title or slug ``hide`` says to leave out."""
    items: list[tuple[int, str, str, str]] = []
    folder = vault / "docs" / "wishlist"
    for path in sorted(folder.glob("*.md")):
        text = read_note(path)  # never a symlink, a huge file or one that isn't UTF-8
        if text is None:
            continue
        parts = text.split("---\n", 2) if text.startswith("---\n") else []
        if len(parts) < 3:
            continue
        try:
            meta = load_yaml(parts[1])
        except yaml.YAMLError:
            continue
        if not isinstance(meta, dict) or str(meta.get("status", "")).lower() not in _OPEN_STATES:
            continue
        title = meta.get("title")
        rank = _PRIORITY.get(str(meta.get("priority", "")).lower(), len(_PRIORITY))
        items.append(
            (rank, str(meta.get("date", "")), path.stem, title if isinstance(title, str) and title else path.stem)
        )
    items.sort(key=lambda i: (i[0], i[1], i[2]))
    out: list[dict[str, str]] = []
    for _, _, slug, title in items:
        if len(out) == MAX_ITEMS:
            break
        if not hide(title) and not hide(slug):
            out.append({"slug": slug, "title": title})
    return out


def _covers_days(engagement: Mapping | None, first: date, last: date) -> bool:
    """Whether an engagement document holds every local day from ``first`` to ``last``."""
    if not engagement:
        return False
    have = {d.get("date") for d in engagement.get("days", ()) if isinstance(d, Mapping)}
    return all((first + timedelta(days=i)).isoformat() in have for i in range((last - first).days + 1))


def _covers_since(changes: Mapping | None, need: datetime) -> bool:
    """Whether a changes document holds every change since ``need``: its range starts no later, and when it was cut
    at its limit, it still shows a change older than ``need`` (rows are newest first)."""
    if not changes:
        return False
    try:
        if datetime.fromisoformat(changes["since"]) > need:
            return False
        if changes.get("truncated"):
            rows = changes["changes"]
            return bool(rows) and datetime.fromisoformat(rows[-1]["ts"]) < need
    except (KeyError, TypeError, ValueError):
        return False
    return True


def _monday(day: date) -> date:
    return day - timedelta(days=day.weekday())


def build_digest(
    vault: Path,
    env: Mapping[str, str],
    *,
    now: datetime,
    tz: ZoneInfo,
    owner_vault: Path | None = None,
    changes: Mapping | None = None,
    engagement: Mapping | None = None,
    last_day: date | None = None,
    hide: Callable[[str], bool] | None = None,
) -> dict:
    """The digest of the 7 local days ending ``last_day`` (default today, in ``tz``) against the 7 before; see the
    module docstring.

    Each report is read once. Engagement covers 14 local days; changes reach back far enough to hold a test that was
    reviewed in those 7 days (the review window plus 7 days), so "what it learned" can see it. What is being tested,
    a suspect change and what waits for the owner are as of ``now``, whatever ``last_day`` is.

    ``hide`` (:func:`private_filter`) says which texts to leave out; a hidden item takes no place on its list.

    ``changes`` and ``engagement`` are those reports already built for ``now`` (``scoutctl changes snapshot`` builds
    all three documents in one process): each is used when it covers the digest's range, rows outside the range are
    left out, and the digest is the same as one built from its own reads. One that doesn't cover it is read again."""
    today = now.astimezone(tz).date()
    end = today if last_day is None else min(last_day, today)
    hidden = hide or _shown
    week_start = end - timedelta(days=WEEK - 1)
    review_days = read_settings(env).review_days
    engagement_since = end - timedelta(days=2 * WEEK - 1)
    if not _covers_days(engagement, engagement_since, end):
        engagement = engagement_report(vault, env, now=now, since=_local_start(engagement_since, tz), tz=tz)
    assert engagement is not None
    changes_since = _local_start(end - timedelta(days=review_days + WEEK), tz)
    if not _covers_since(changes, changes_since):
        changes = changes_report(vault, now=now, since=changes_since, env=env, tz=tz, owner_vault=owner_vault)
    assert changes is not None

    by_date = {d["date"]: d for d in engagement["days"]}

    def total(first: date, field: str) -> int:
        return sum(by_date[(first + timedelta(days=i)).isoformat()][field] for i in range(WEEK))

    def worked(first: date) -> int:
        return total(first, "feedback") + total(first, "reliance")

    this, before = worked(week_start), worked(week_start - timedelta(days=WEEK))
    days = [
        {
            "date": (week_start + timedelta(days=i)).isoformat(),
            "engagement": by_date[(week_start + timedelta(days=i)).isoformat()]["feedback"]
            + by_date[(week_start + timedelta(days=i)).isoformat()]["reliance"],
            "noise": by_date[(week_start + timedelta(days=i)).isoformat()]["noise"],
        }
        for i in range(WEEK)
    ]

    def in_week(ts: str) -> bool:
        return week_start <= datetime.fromisoformat(ts).astimezone(tz).date() <= end

    # A wider document holds older rows too; the digest reads its own range only.
    rows = [c for c in changes["changes"] if datetime.fromisoformat(c["ts"]) >= changes_since]
    testing_rows = sorted(
        (c for c in rows if c["test"]["state"] == "testing"), key=lambda c: (c["test"]["review_on"], c["id"])
    )
    testing_ids = {c["id"] for c in testing_rows}
    shipped_rows = [
        c
        for c in rows  # newest first already
        if c["id"] not in testing_ids and in_week(c["ts"])
    ]

    first, last = week_start.isoformat(), end.isoformat()  # ISO dates compare as text
    learned_rows = [
        c
        for c in rows
        if c["test"]["suspect"] or (c["test"]["state"] == "done" and first <= c["test"]["review_on"] <= last)
    ]
    learned_rows.sort(key=lambda c: (c["test"]["review_on"] or "", c["ts"]), reverse=True)
    testing_rows, shipped_rows, learned_rows = (
        [c for c in found if not hidden(c["summary"])] for found in (testing_rows, shipped_rows, learned_rows)
    )

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "week_of": _monday(end).isoformat(),
        "verified": changes["verified"],
        "engagement": {
            "this_week": this,
            "last_week": before,
            "change_pct": round((this - before) * 100 / before) if before else None,
            "feedback": total(week_start, "feedback"),
            "reliance": total(week_start, "reliance"),
        },
        "noise": {
            "this_week": total(week_start, "noise"),
            "last_week": total(week_start - timedelta(days=WEEK), "noise"),
        },
        "days": days,
        "testing": [
            {
                "id": c["id"],
                "summary": c["summary"],
                "days_left": max(0, (date.fromisoformat(c["test"]["review_on"]) - today).days),
            }
            for c in testing_rows[:MAX_ITEMS]
        ],
        "shipped": [{"id": c["id"], "summary": c["summary"]} for c in shipped_rows[:MAX_ITEMS]],
        "learned": [
            {
                "id": c["id"],
                "summary": c["summary"],
                "verdict": c["test"]["verdict"],
                "suspect": bool(c["test"]["suspect"]),
            }
            for c in learned_rows[:MAX_ITEMS]
        ],
        "up_next": _wishlist(vault, hidden),
        "needs_ok": sum(1 for n in changes["needs_ok"] if n["state"] == "awaiting-ok"),
        # Governance changes a run made this week without the owner's OK and that still stand (scout.changes
        # .backstop; one a later commit undid is not counted, as the Changes tab leaves it out); null when git
        # couldn't say.
        "bypassed": None
        if changes.get("governance_bypassed") is None
        else sum(1 for b in changes["governance_bypassed"] if not b.get("undone") and in_week(b["ts"])),
    }


# --- the weekly message ----------------------------------------------------------------------------------------------


def private_filter(vault: Path, surface: str) -> Callable[[str], bool]:
    """Whether a text may not go to ``surface``: it names or links a private note, as ``kb check-outbound`` judges it.

    Nothing is hidden for an owner-only surface; an unknown one is shared. Raises ``SharedReadsUnreadable`` when the
    record of notes shared with the owner can't be read: the filter can't say what it covers."""
    from scout.kb.outbound import find_mentions, outbound_terms

    terms = outbound_terms(vault, surface)
    if terms is None:
        return _shown
    return lambda text: bool(find_mentions(text, terms, allow_markers=False))


def _weekly_path(vault: Path) -> Path:
    return vault / ".scout-logs" / WEEKLY_NAME


def weekly_week(now: datetime, tz: ZoneInfo) -> date:
    """The Monday of the last full week before ``now``: the week a message sent now is about."""
    return _monday(now.astimezone(tz).date()) - timedelta(days=WEEK)


def weekly_sent(vault: Path) -> date | None:
    """The Monday of the newest week whose message went out, or None. Never raises: unreadable is none."""
    try:
        data = json.loads(_weekly_path(vault).read_text(encoding="utf-8"))
        return date.fromisoformat(data["week_of"]) if data["schema"] == _WEEKLY_SCHEMA else None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


def mark_weekly_sent(vault: Path, *, now: datetime, tz: ZoneInfo) -> None:
    """Record that the last full week's message went out. Run-writable on purpose, as ``changes announced`` is: forging
    it only hides or repeats one message, and the Changes tab shows the same digest. OSError when it didn't save."""
    from scout.changes.store import atomic_write_json

    if not atomic_write_json(
        _weekly_path(vault), {"schema": _WEEKLY_SCHEMA, "week_of": weekly_week(now, tz).isoformat()}
    ):
        raise OSError(f"{WEEKLY_NAME}: could not save")


def _says_something(doc: Mapping) -> bool:
    """Whether the week holds anything but the queue and ignored messages: a DM that says only those is itself noise.
    An owner who stopped using Scout still gets one, since the week before had engagement."""
    eng = doc["engagement"]
    lists = (doc["testing"], doc["shipped"], doc["learned"])
    return bool(any(lists) or eng["this_week"] or eng["last_week"] or doc["needs_ok"] or doc["bypassed"])


def weekly_digest(
    vault: Path,
    env: Mapping[str, str],
    *,
    now: datetime,
    tz: ZoneInfo,
    owner_vault: Path | None = None,
    hide: Callable[[str], bool] | None = None,
) -> dict | None:
    """The digest of the last full Monday-to-Sunday week when its message is owed now, else None. Whether it went out
    is read from ``owner_vault``, the installed vault, where the runs keep ``.scout-logs/``.

    A DM sent in that week's last hours isn't ignored yet (48 h), so noise can still grow by it afterwards."""
    week = weekly_week(now, tz)
    if now.astimezone(tz).date().weekday() >= WEEKLY_DAYS or (weekly_sent(owner_vault or vault) or date.min) >= week:
        return None
    doc = build_digest(
        vault, env, now=now, tz=tz, owner_vault=owner_vault, last_day=week + timedelta(days=WEEK - 1), hide=hide
    )
    return doc if _says_something(doc) else None


def trend_report(vault: Path, env: Mapping[str, str], *, now: datetime, tz: ZoneInfo, weeks: int) -> dict:
    """An engagement document wide enough for ``weeks`` weeks of trend and for the digest itself (two weeks)."""
    first = now.astimezone(tz).date() - timedelta(days=max(weeks, 2) * WEEK - 1)
    return engagement_report(vault, env, now=now, since=_local_start(first, tz), tz=tz)


def weekly_trend(engagement: Mapping, *, weeks: int) -> list[int]:
    """Engagement in each of the last ``weeks`` 7-day spans of an engagement document, oldest first; the newest ends
    on the document's last day, so it is the digest's own "this week"."""
    days = [d["feedback"] + d["reliance"] for d in engagement["days"]][-weeks * WEEK :]
    return [sum(days[i : i + WEEK]) for i in range(0, len(days), WEEK)]


def trend_line(totals: list[int]) -> str:
    """One line under the digest: a bar per week, oldest first. "" when there was no engagement to draw."""
    return f"  {_sparkline(totals)}  your engagement, last {count(len(totals), 'week')}" if any(totals) else ""


# --- text ------------------------------------------------------------------------------------------------------------


def _arrow(delta: int) -> str:
    return "↑" if delta > 0 else "↓" if delta < 0 else "→"


def _sparkline(values: list[int]) -> str:
    top = max(values)
    return "".join(_BARS[min(len(_BARS) - 1, round(v * (len(_BARS) - 1) / top))] for v in values)


def _learned_line(row: dict) -> str:
    if row["suspect"]:
        return f"  • ⚠ Suspect: {row['summary']} (Undo in the Changes tab)"
    verdict = str(row["verdict"] or "").strip()
    if verdict == "helped":
        return f"  • ✅ Helped: {row['summary']}"
    return f"  • {verdict.capitalize()}: {row['summary']}"


def render_text(doc: dict) -> str:
    """The digest as plain text: at most 12 lines, empty sections omitted, no bare change ids (summaries only).

    When every section is full the lists are trimmed from the longest one's tail, so each section keeps a line."""
    day = date.fromisoformat(doc["week_of"])
    eng, noise = doc["engagement"], doc["noise"]
    if eng["change_pct"] is None:
        vs = "new this week" if eng["this_week"] else "nothing last week"
    else:
        vs = f"{_arrow(eng['change_pct'])} {abs(eng['change_pct'])}% vs last"
    delta = noise["this_week"] - noise["last_week"]
    noise_vs = "same" if delta == 0 else f"{_arrow(delta)} {abs(delta)}"
    head = [
        f"What Scout is working on — week of {_MONTHS[day.month - 1]} {day.day}",
        f"Your engagement: {eng['this_week']} this week ({vs}), noise {noise['this_week']} ({noise_vs})",
    ]
    if any(d["engagement"] for d in doc["days"]):
        spark = _sparkline([d["engagement"] for d in doc["days"]])
        head.append(f"  {spark}  feedback {eng['feedback']} · sessions that used Scout {eng['reliance']}")

    sections: list[tuple[str, list[str]]] = []

    def add(title: str, lines: list[str]) -> None:
        if lines:
            sections.append((title, lines))

    add(
        f"Testing now ({len(doc['testing'])})",
        [f"  • {t['summary']} — {t['days_left']} day{'' if t['days_left'] == 1 else 's'} left" for t in doc["testing"]],
    )
    add(f"Just shipped ({len(doc['shipped'])})", [f"  • {s['summary']}" for s in doc["shipped"]])
    # A suspect change leads, so trimming a full document never drops the one the owner may want to undo.
    add("What it learned", [_learned_line(row) for row in sorted(doc["learned"], key=lambda r: not r["suspect"])])
    add("Up next", [f"  • {w['title']}" for w in doc["up_next"]])
    tail = [f"Needs your OK ({doc['needs_ok']}) — open the Changes tab"] if doc["needs_ok"] else []
    if doc.get("bypassed"):
        tail.append(f"Changed its own rules without your OK ({doc['bypassed']}) — open the Changes tab")

    budget = MAX_LINES - len(head) - len(tail)
    while sum(1 + len(lines) for _, lines in sections) > budget:
        longest = max(len(lines) for _, lines in sections)
        next(lines for _, lines in reversed(sections) if len(lines) == longest).pop()
    out = list(head)
    for title, lines in sections:
        out.append(title)
        out.extend(lines)
    return "\n".join([*out, *tail])
