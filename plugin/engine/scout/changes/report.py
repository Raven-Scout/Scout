"""The two JSON documents the macOS app reads: ``scoutctl changes --json`` and ``scoutctl engagement --json``.

Both carry ``schema_version`` (a client ignores unknown keys) and never an absolute path: change rows hold
vault-relative files only, and engagement rows hold no path at all. Readers never raise; rows they cannot parse
are counted in ``skipped_rows``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from scout.changes.backstop import bypasses, reason_words, summary_words, unstaged
from scout.changes.inline import InlineSource, inline_comments, merge_inline
from scout.changes.models import CHANGE_ID_RE, CHANGE_KINDS, SCHEMA_VERSION, Change, Signal
from scout.changes.scan import _git_bytes, _Runs, derive, known_name_status, name_status, name_statuses, own_paths
from scout.changes.store import read_changes, read_signals

if TYPE_CHECKING:
    from scout.changes.commit_cache import CommitCache

FEEDBACK_KINDS = frozenset({"dm-reply", "dm-reaction", "inline-comment", "app-edit", "verdict-wrong", "item-feedback"})
RELIANCE_KIND = "session-reliance"
ANSWER_KINDS = frozenset({"dm-reply", "dm-reaction"})
# A DM is noise once it has gone this long with no reply or reaction (the owner may still answer later; the answer
# still counts as feedback on its own day, but the DM stays noise).
DM_ANSWER_WINDOW = timedelta(hours=48)
# An unanswered dm-sent is noise too, but that rule needs the other rows, so daily_counts applies it separately.
NOISE_KINDS = frozenset({"red-carried"})
FIELDS = ("feedback", "reliance", "noise")
DEFAULT_LIMIT = 500


def changes_report(
    vault: Path,
    *,
    now: datetime,
    since: datetime,
    env: Mapping[str, str],
    tz: ZoneInfo,
    limit: int = DEFAULT_LIMIT,
    owner_vault: Path | None = None,
    bypass_since: datetime | None = None,
    cache: CommitCache | None = None,
    inline: InlineSource | None = None,
) -> dict:
    """Changes since ``since``, newest first, at most ``limit``; ``counts`` covers every in-range change.

    One entry per change ``id`` (the first row in the file wins): two scans that overlap can each append a row
    for the same commit, and the duplicate must not show twice or count twice.

    Each change carries its ``test`` (scout.changes.verdicts), computed now from both engagement stores, the same
    rows ``engagement_report`` reads; days are local dates in ``tz``. ``calibrating`` and ``auto_rollback`` come from
    the owner store's settings, which a run can't write. ``skipped_rows`` counts change rows only. ``needs_ok`` lists
    every readable ``governance-pending/`` file with the owner's decision on its current diff (``awaiting-ok``,
    ``approved`` or ``rejected``), that diff's ``diff_hash`` and whether applying it is a ``governance`` change, with
    ``why_gloss`` and ``targets_gloss`` (scout.changes.gloss; null where there is none) and the file's ``context``
    paragraph (null when it has none); ``needs_ok_skipped`` counts files that didn't fit. Each change's
    ``why.gloss`` is worked out the same way, never taken from the ledger. A row is a rollback, with ``reverts``,
    only when git shows its commit put the target's own lines back (scout.changes.scan, re-derived on every read). A
    row is ``governance`` only when its commit moved pending files to ``applied/`` that the owner approved, and
    applied their diffs and nothing else (scout.changes.governance.approved_application). While ``verified`` is
    false nothing is re-derived, so the ledger's own flag shows unconfirmed; nothing can be undone then either.

    ``governance_bypassed`` lists the run commits in range that touched a governance surface without the owner's OK
    (scout.changes.backstop), newest first, each with the change row it is (``change``, null for a config-only commit),
    its ``reasons``, the same in plain ``words``, a plain ``summary`` built from them and ``undone`` (a later commit
    put its lines back); each change row carries its own as ``governance_bypass`` (empty when none).
    ``governance_unstaged`` lists governance files hidden from git or edited and left uncommitted. Both are null while
    ``verified`` is false or when git couldn't be read: unknown, never "none". ``bypass_since`` (default ``since``)
    narrows that scan alone, for a caller that reads a long history but only acts on recent commits.

    Git and ``.scout-logs/`` are read from ``vault``; owner rows are keyed to ``owner_vault`` (default ``vault``),
    which the CLI sets to the installed vault, as ``engagement --json`` does, so a worktree cwd undercounts nothing.

    ``cache`` (scout.changes.commit_cache) keeps what each commit alone says between reads, and ``inline`` lists the
    vault's inline comments once for several reports (#938); neither changes the document."""
    from scout.changes.gloss import Glossary
    from scout.changes.governance import approved_application, read_pending, state_of
    from scout.changes.settings import read_settings
    from scout.changes.verdicts import (  # verdicts counts through daily_counts, below: import it late
        BASELINE_DAYS,
        evaluate,
        is_tested,
    )

    changes, skipped = read_changes(vault)
    signals, _ = read_signals(vault, env, owner_vault=owner_vault)
    unique: dict[str, Change] = {}
    for c in changes:
        unique.setdefault(c.id, c)
    # changes.jsonl is run-writable, so a row is only a pointer to a commit: what the report shows is what git says
    # that commit is now. A row whose id isn't its commit's, or whose commit isn't a self-change, is dropped.
    runs = _Runs(vault)  # the run-commit ledger, read once for every reader below
    if inline is not None:
        inline.share_ledger(vault, runs)
    derived = derive(vault, [c.commit for c in unique.values()], runs=runs, cache=cache)
    verified = derived is not None
    if derived is not None:
        kept: dict[str, Change] = {}
        moves = [row.commit for row in derived.values() if row is not None and row.governance]
        with known_name_status(vault, name_statuses(vault, moves, cache) if moves else {}):
            for cid, c in unique.items():
                row = derived.get(c.commit)
                if cid != f"chg-{c.commit[:12]}" or row is None:
                    skipped += 1
                    continue
                # The scanner calls a commit governance from its pending→applied move alone; it stays one only when
                # the owner approved what it applied. An unapproved move is an ordinary change: tested and undoable.
                if row.governance and not approved_application(vault, signals, row.commit):
                    row = replace(row, governance=False)
                kept[cid] = replace(row, backfilled=c.backfilled)
        unique = kept
    inside = sorted((c for c in unique.values() if since <= c.ts <= now), key=lambda c: c.ts, reverse=True)
    limit = max(1, limit)
    counts = {kind: 0 for kind in sorted(CHANGE_KINDS)}
    for c in inside:
        counts[c.kind] += 1
    settings = read_settings(env)
    # A shown change's overlap partners are at most review_days local dates from it (under review_days + 1 days of
    # clock, plus a DST hour), and what rolls it back comes after it, so older rows can't change what is shown.
    # Leaving them out bounds the work a stale or forged row can cause.
    floor = since - timedelta(days=settings.review_days + 2)
    evaluated = [c for c in unique.values() if floor <= c.ts <= now]
    # Inline comments only feed the verdicts, and a verdict reads no further back than its change's baseline: so git
    # is asked about the window from the oldest tested change's baseline (plus a day for the local-date boundary),
    # never the report's whole range, and not at all when nothing is tested.
    tested = [c.ts for c in evaluated if is_tested(c)]
    if tested:
        inline_since = min(tested) - timedelta(days=BASELINE_DAYS + 1)
        comments = (
            inline.comments(since=inline_since, now=now)
            if inline is not None
            else inline_comments(vault, since=inline_since, now=now, runs=runs, cache=cache)
        )
        signals = merge_inline(signals, comments)
    tests = evaluate(evaluated, signals, now=now, tz=tz, settings=settings)
    pending, pending_skipped = read_pending(vault)
    glossary = Glossary(vault)
    needs_ok = [
        {
            "id": p.id,
            "summary": p.summary,
            "why": p.why,
            "why_gloss": glossary.of_value(p.why),
            "targets": list(p.targets),
            "targets_gloss": [glossary.of_value(t) for t in p.targets],
            "context": p.context or None,
            "path": p.path,
            "state": state_of(vault, signals, p),
            "diff_hash": p.hash,
            "governance": p.governance,
        }
        for p in pending
    ]
    # Every why is glossed here, from the vault as it is now: the ledger is run-writable, so its own gloss is not shown.
    shown = [replace(c, why=replace(c.why, gloss=glossary.of_why(c.why))) for c in inside[:limit]]
    # The governance backstop reads git, never the ledger: unknown (null) whenever git couldn't confirm the history.
    found = (
        bypasses(vault, signals, since=max(since, bypass_since or since), now=now, runs=runs, cache=cache)
        if verified
        else None
    )
    flagged = {b.commit: b for b in found or ()}
    hidden = unstaged(vault) if verified else None
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "since": since.isoformat(),
        "truncated": len(inside) > limit,
        "skipped_rows": skipped,
        "verified": verified,
        "calibrating": settings.calibrated_on is None,
        "auto_rollback": settings.auto_rollback,
        "changes": [
            {
                **c.to_row(),
                "test": tests[c.id],
                "governance_bypass": list(flagged[c.commit].reasons) if c.commit in flagged else [],
            }
            for c in shown
        ],
        "counts": counts,
        "needs_ok": needs_ok,
        "needs_ok_skipped": pending_skipped,
        "governance_bypassed": None
        if found is None
        else [
            {
                "id": b.id,
                "commit": b.commit,
                "ts": b.ts.isoformat(),
                "lane": b.lane,
                # Plain words from the reasons, never the run's own commit subject (it can say anything).
                "summary": summary_words(b.reasons),
                "words": list(dict.fromkeys(reason_words(r) for r in b.reasons)),
                # The change row the app can open (and undo) for it; null for a commit with none (a config change).
                "change": b.id if b.id in unique else None,
                # A later commit put its lines back. Never true with a settings reason: an undo doesn't restore those.
                "undone": bool(
                    b.id in tests
                    and tests[b.id].get("rolled_back_by")
                    and not any(r.startswith("config:") for r in b.reasons)
                ),
                "files": list(b.files),
                "reasons": list(b.reasons),
            }
            for b in found
        ],
        # What no commit shows (scout.changes.backstop.unstaged): a governance file hidden from git or edited and
        # left uncommitted. Null when git couldn't say.
        "governance_unstaged": None
        if hidden is None
        else [{"path": u.path, "flag": u.flag, "reasons": list(u.reasons)} for u in hidden],
    }


def _sent_dms(signals: Sequence[Signal]) -> list[Signal]:
    """Each ``slack-dm`` ``dm-sent`` row with a ref, once per ref (a duplicated row never counts twice)."""
    seen: set[str] = set()
    out = []
    for s in signals:
        if s.kind == "dm-sent" and s.surface == "slack-dm" and s.ref and s.ref not in seen:
            seen.add(s.ref)
            out.append(s)
    return out


def _is_answered(sent: Signal, signals: Sequence[Signal]) -> bool:
    prefix = f"{sent.ref}/"
    return any(
        r.kind in ANSWER_KINDS
        and r.ref is not None
        and r.ref.startswith(prefix)
        and sent.ts <= r.ts <= sent.ts + DM_ANSWER_WINDOW
        for r in signals
    )


def _unanswered_dms(signals: Sequence[Signal], since: datetime, now: datetime) -> list[Signal]:
    """DMs sent inside [since, now] with no reply or reaction within 48 h of the send."""
    return [s for s in _sent_dms(signals) if since <= s.ts <= now and not _is_answered(s, signals)]


def pending_dm_count(signals: Sequence[Signal], *, since: datetime, now: datetime) -> int:
    """Unanswered DMs still younger than 48 h: not noise yet, because the owner may yet answer."""
    return sum(1 for s in _unanswered_dms(signals, since, now) if now - s.ts < DM_ANSWER_WINDOW)


def daily_counts(signals: Sequence[Signal], *, since: datetime, now: datetime, tz: ZoneInfo) -> dict[str, dict]:
    """Per-local-day buckets (keyed by ISO date, every day in the range present, zeros included).

    Each bucket is ``{"date", "feedback", "reliance", "noise", "by_surface"}``. An unanswered DM is noise on the local
    day it was sent, once 48 h have passed. The verdict engine counts through this function, so it sees what the
    report shows."""
    first, last = since.astimezone(tz).date(), now.astimezone(tz).date()
    days: dict[str, dict] = {}
    day = first
    while day <= last:
        days[day.isoformat()] = {
            "date": day.isoformat(),
            **dict.fromkeys(FIELDS, 0),
            "by_surface": {f: {} for f in FIELDS},
        }
        day += timedelta(days=1)

    def add(bucket: dict, field: str, surface: str) -> None:
        bucket[field] += 1
        tally = bucket["by_surface"][field]
        tally[surface] = tally.get(surface, 0) + 1

    seen: set[tuple[str, str, str]] = set()
    for s in signals:
        if not since <= s.ts <= now:
            continue
        date = s.ts.astimezone(tz).date().isoformat()
        bucket = days[date]  # in [since, now], so its local date is one of the days built above
        if s.kind in FEEDBACK_KINDS:
            field = "feedback"
        elif s.kind == RELIANCE_KIND:
            field = "reliance"
            if s.session is not None:
                key = (s.session, s.surface, date)
                if key in seen:
                    continue
                seen.add(key)
        elif s.kind in NOISE_KINDS:
            field = "noise"
        else:
            continue
        add(bucket, field, s.surface)
    for sent in _unanswered_dms(signals, since, now):
        if now - sent.ts >= DM_ANSWER_WINDOW:
            add(days[sent.ts.astimezone(tz).date().isoformat()], "noise", sent.surface)
    for r in days.values():
        r["by_surface"] = {f: dict(sorted(r["by_surface"][f].items())) for f in FIELDS}
    return days


def engagement_report(
    vault: Path,
    env: Mapping[str, str],
    *,
    now: datetime,
    since: datetime,
    tz: ZoneInfo,
    cache: CommitCache | None = None,
    inline: InlineSource | None = None,
) -> dict:
    """Per-calendar-day engagement in ``tz``, every day in the range present (zeros included).

    ``by_surface`` splits each of feedback, reliance and noise by surface (``{"feedback": {surface: n}, ...}``), so
    an ignored 🔴 on ``action-items`` never reads as engagement there; each field's surfaces sum to its count. A
    session's reliance on one surface counts once per local day, so a duplicated row never inflates the rate.
    ``pending.dm_sent`` counts DMs under 48 h old with no answer yet; they are not noise until the window closes.
    ``cache`` and ``inline`` are :func:`changes_report`'s."""
    signals, skipped = read_signals(vault, env)
    comments = (
        inline.comments(since=since, now=now)
        if inline is not None
        else inline_comments(vault, since=since, now=now, cache=cache)
    )
    signals = merge_inline(signals, comments)
    rows = list(daily_counts(signals, since=since, now=now, tz=tz).values())
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "since": since.isoformat(),
        "skipped_rows": skipped,
        "days": rows,
        "totals": {f: sum(r[f] for r in rows) for f in FIELDS},
        "pending": {"dm_sent": pending_dm_count(signals, since=since, now=now)},
    }


DIFF_MAX_BYTES = 256 * 1024
DIFF_CUT_NOTE = "… (diff cut at 256 KB)"


def change_diff(vault: Path, change_id: str) -> str | None:
    """What the change's commit did to its own paths (``scan.own_paths``), as ``git show`` prints it, cut at 256 KiB.

    None unless ``change_id`` is a ledger row's id and git confirms that row's commit is still a self-change (the same
    check :func:`changes_report` makes), or when git can't read the commit."""
    if not isinstance(change_id, str) or not CHANGE_ID_RE.match(change_id):
        return None
    shas = [c.commit for c in read_changes(vault)[0] if c.id == change_id and change_id == f"chg-{c.commit[:12]}"]
    if not shas:
        return None
    sha = shas[0]
    derived = derive(vault, [sha])
    entries = name_status(vault, sha)
    if not derived or derived.get(sha) is None or entries is None:
        return None
    paths = own_paths(entries)
    if not paths:
        return ""  # an empty pathspec would print every file the commit touched, which is never shown
    raw = _git_bytes(vault, "--literal-pathspecs", "show", "--format=", "-M", sha, "--", *paths)
    if raw is None:
        return None
    if len(raw) <= DIFF_MAX_BYTES:
        return raw.decode("utf-8", errors="replace")
    cut = raw[:DIFF_MAX_BYTES].decode("utf-8", errors="replace").rstrip("\n")
    return f"{cut}\n{DIFF_CUT_NOTE}"
