"""The ``kb usage`` report: misses, unread important pages and page reads, from the ledger."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from scout import paths
from scout.kb.usage.catalogue import catalogue
from scout.kb.usage.extract import Read
from scout.kb.usage.ledger import Work, read_ledger
from scout.sessions.model import parse_iso

SCHEMA_VERSION = 1
SUMMARY_HEADING = "Summary"
MISSES_HEADING = "Misses: work on a project without reading its page"
UNREAD_HEADING = "Important pages not read"
PAGES_HEADING = "Important pages read"
PAGE_READS_HEADING = "Reads of the page"
UNKNOWN_KIND = "unknown"
MISS_EXAMPLES = 3  # sessions listed per (project, kind) group in the text report
_EPOCH = datetime.min.replace(tzinfo=UTC)


def _when(at: str) -> datetime:
    return parse_iso(at) or _EPOCH  # a ledger row's ``at`` always parses


def _in_window(at: str, since: datetime) -> bool:
    return _when(at) >= since


def _kind_bucket(kind: str | None) -> str | None:
    if kind is None:
        return None
    return kind.split(":", 1)[0] if kind.startswith(("run:", "owner:")) else None


def _misses(
    works: list[Work], reads: list[Read], kinds: dict[str, str], fronts: dict[str, str]
) -> list[dict[str, Any]]:
    """Per project (``fronts``: slug -> front page, important and visible only) the sessions that never read it."""
    read_pages: dict[str, set[str]] = {}
    for r in reads:
        read_pages.setdefault(r.session, set()).add(r.page)
    by_project: dict[str, list[dict[str, Any]]] = {}
    for w in works:
        front = fronts.get(w.project)
        if front is None or front in read_pages.get(w.session, set()):
            continue
        notes = str(PurePosixPath(front).parent / "knowledge") + "/"
        by_project.setdefault(w.project, []).append(
            {
                "session": w.session,
                "kind": kinds.get(w.session),
                "at": w.at,
                "did": w.how,
                "detail": list(w.detail),
                "read_notes": any(p.startswith(notes) for p in read_pages.get(w.session, set())),
            }
        )
    out: list[dict[str, Any]] = []
    for slug, sessions in by_project.items():
        sessions.sort(key=lambda s: (_when(s["at"]), s["session"], s["did"]))
        by_kind: dict[str, set[str]] = {}
        for s in sessions:
            by_kind.setdefault(s["kind"] or UNKNOWN_KIND, set()).add(s["session"])
        counts = {k: len(v) for k, v in sorted(by_kind.items(), key=lambda kv: (-len(kv[1]), kv[0]))}
        out.append({"project": slug, "page": fronts[slug], "sessions": sessions, "by_kind": counts})
    out.sort(key=lambda m: (-len({s["session"] for s in m["sessions"]}), m["project"]))
    return out


def _page_rows(reads: list[Read], kinds: dict[str, str], important: frozenset[str]) -> list[dict[str, Any]]:
    by_page: dict[str, list[Read]] = {}
    for r in reads:
        if r.page in important:
            by_page.setdefault(r.page, []).append(r)
    rows: list[dict[str, Any]] = []
    for page, rs in by_page.items():
        buckets = [_kind_bucket(kinds.get(r.session)) for r in rs]
        rows.append(
            {
                "page": page,
                "reads": len(rs),
                "sessions": len({r.session for r in rs}),
                "last_read": max(rs, key=lambda r: _when(r.at)).at,
                "by_kind": {"run": buckets.count("run"), "owner": buckets.count("owner")},
            }
        )
    rows.sort(key=lambda p: (-p["reads"], p["page"]))
    return rows


def usage_report(
    vault: Path, reader: str, *, since: datetime, now: datetime, page: str | None = None
) -> dict[str, Any]:
    """The report document. Pages ``reader`` can't see are dropped before any count.

    ``summary.sessions`` counts the distinct sessions with a read in the window or work on a catalogued
    project in it; ``summary.misses`` counts the distinct sessions per missed project, summed over projects.

    Windowing: ``summary``, ``important_unread``, ``pages`` and ``page_reads`` use reads with
    ``at >= since``; only work rows with ``at >= since`` can be a miss, but whether a session read the
    front page is judged over the whole ledger, before or after the work.
    """
    cat = catalogue(vault, reader)
    ledger = read_ledger(paths.cache_dir(vault))
    all_reads = [r for r in ledger.reads if r.page in cat.visible]
    reads = [r for r in all_reads if _in_window(r.at, since)]
    works = [w for w in ledger.works if _in_window(w.at, since)]
    fronts = {s: p.front for s, p in cat.projects.items() if p.front in cat.important}
    misses = _misses([w for w in works if w.project in fronts], all_reads, ledger.kinds, fronts)
    read_pages = {r.page for r in reads}
    unread = sorted(cat.important - read_pages)
    seen = {r.session for r in reads} | {w.session for w in works if w.project in cat.projects}
    pages = _page_rows(reads, ledger.kinds, cat.important)
    doc: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "since": since.isoformat(),
        "now": now.isoformat(),
        "skipped_rows": ledger.skipped,
        "summary": {
            "sessions": len(seen),
            "reads": len(reads),
            "misses": sum(len({s["session"] for s in m["sessions"]}) for m in misses),
            "important_unread": len(unread),
        },
        "misses": misses,
        "important_unread": unread,
        "pages": pages,
    }
    if page is not None:
        hits = sorted((r for r in reads if r.page == page), key=lambda r: (_when(r.at), r.session), reverse=True)
        doc["page_reads"] = [
            {
                "at": r.at,
                "session": r.session,
                "kind": ledger.kinds.get(r.session),
                "subagent": r.subagent,
                "reason": r.reason,
            }
            for r in hits
        ]
    return doc


def _did(entry: dict[str, Any]) -> str:
    what = ", ".join(entry["detail"])
    return f"wrote {what}" if entry["did"] == "wrote" else f"worked in repo {what}"


def _miss_groups(m: dict[str, Any]) -> list[str]:
    """One line per session kind (count, latest date), then its newest ``MISS_EXAMPLES`` sessions."""
    groups: dict[str, dict[str, list[dict[str, Any]]]] = {}
    for e in m["sessions"]:
        groups.setdefault(e["kind"] or UNKNOWN_KIND, {}).setdefault(e["session"], []).append(e)
    lines: list[str] = []
    for kind in m["by_kind"]:
        newest = sorted(groups[kind].values(), key=lambda es: max(_when(e["at"]) for e in es), reverse=True)
        n = len(newest)
        latest = max(_when(e["at"]) for e in newest[0]).date().isoformat()
        lines.append(f"    {kind}: {n} session{'s' if n != 1 else ''}, latest {latest}")
        for es in newest[:MISS_EXAMPLES]:
            last = max(es, key=lambda e: _when(e["at"]))
            note = " (read notes, not the page)" if any(e["read_notes"] for e in es) else ""
            lines.append(f"      {last['at']}  {last['session']}  {'; '.join(_did(e) for e in es)}{note}")
    return lines


def render_text(doc: dict[str, Any]) -> list[str]:
    """The report as plain text lines: summary, misses, unread pages, page table, then page reads."""
    s = doc["summary"]
    lines = [
        SUMMARY_HEADING,
        f"  since {doc['since']}: {s['sessions']} sessions, {s['reads']} reads, "
        f"{s['misses']} misses, {s['important_unread']} important pages unread",
        "",
        MISSES_HEADING,
    ]
    for m in doc["misses"]:
        lines.append(f"  {m['project']} ({m['page']})")
        lines += _miss_groups(m)
    if not doc["misses"]:
        lines.append("  none")
    lines += ["", UNREAD_HEADING]
    lines += [f"  {p}" for p in doc["important_unread"]] or ["  none"]
    lines += ["", PAGES_HEADING]
    for p in doc["pages"]:
        k = p["by_kind"]
        lines.append(
            f"  {p['page']}  reads {p['reads']}  sessions {p['sessions']}  last {p['last_read']}"
            f"  run {k['run']}  owner {k['owner']}"
        )
    if not doc["pages"]:
        lines.append("  none")
    if "page_reads" in doc:
        lines += ["", PAGE_READS_HEADING]
        for r in doc["page_reads"]:
            sub = " (subagent)" if r["subagent"] else ""
            lines.append(f"  {r['at']}  {r['kind'] or 'unknown'}  {r['session']}{sub}  {r['reason'] or '-'}")
        if not doc["page_reads"]:
            lines.append("  none")
    return lines
