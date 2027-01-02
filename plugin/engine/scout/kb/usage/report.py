"""The ``kb usage`` report: misses, unread important pages and page reads, from the ledger."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from scout import paths
from scout.kb.usage.catalogue import catalogue
from scout.kb.usage.extract import Read
from scout.kb.usage.ledger import Work, read_ledger
from scout.sessions.model import parse_iso

if TYPE_CHECKING:
    from scout.kb.privacy import Label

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


def _detail(w: Work, labels: Mapping[str, Label]) -> tuple[list[str], list[dict[str, Any]]]:
    """A work row's detail and its labels: a written path the reader can't see is left out; a repo has none."""
    if w.how != "wrote":
        return list(w.detail), []
    shown = [p for p in w.detail if p in labels]
    return shown, [labels[p].to_json() for p in shown]


def _misses(
    works: list[Work],
    reads: list[Read],
    kinds: dict[str, str],
    fronts: dict[str, str],
    labels: Mapping[str, Label],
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
        detail, detail_labels = _detail(w, labels)
        by_project.setdefault(w.project, []).append(
            {
                "session": w.session,
                "kind": kinds.get(w.session),
                "at": w.at,
                "did": w.how,
                "detail": detail,
                "labels": detail_labels,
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
        page = fronts[slug]
        out.append(
            {"project": slug, "page": page, "label": labels[page].to_json(), "sessions": sessions, "by_kind": counts}
        )
    out.sort(key=lambda m: (-len({s["session"] for s in m["sessions"]}), m["project"]))
    return out


def _page_rows(
    reads: list[Read], kinds: dict[str, str], important: frozenset[str], labels: Mapping[str, Label]
) -> list[dict[str, Any]]:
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
                "label": labels[page].to_json(),
                "reads": len(rs),
                "sessions": len({r.session for r in rs}),
                "last_read": max(rs, key=lambda r: _when(r.at)).at,
                "by_kind": {"run": buckets.count("run"), "owner": buckets.count("owner")},
            }
        )
    rows.sort(key=lambda p: (-p["reads"], p["page"]))
    return rows


def _written_labels(vault: Path, reader: str, works: list[Work], known: Mapping[str, Label]) -> dict[str, Label]:
    """``known`` plus the labels of written paths it lacks (a project's other files, action-item context notes).

    Only when some work row names such a path: the extra lookup lists the project and context folders."""
    from scout.kb.read import visible_files
    from scout.kb.structure import load_structure_config
    from scout.kb.usage.sessions import CONTEXT_PREFIX

    out = dict(known)
    if any(p not in out for w in works if w.how == "wrote" for p in w.detail):
        projects_dir = load_structure_config(vault).projects_dir
        out.update(visible_files(vault, reader, [f"{projects_dir}/**", f"{CONTEXT_PREFIX}**"]))
    return out


def usage_report(
    vault: Path, reader: str, *, since: datetime, now: datetime, page: str | None = None
) -> dict[str, Any]:
    """The report document. Pages ``reader`` can't see are dropped before any count, and every page it names
    carries its privacy label (``label``; a miss's written paths: ``labels``, in ``detail``'s order).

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
    missed = [w for w in works if w.project in fronts]
    labels = _written_labels(vault, reader, missed, cat.labels)
    misses = _misses(missed, all_reads, ledger.kinds, fronts, labels)
    read_pages = {r.page for r in reads}
    unread = [{"page": p, "label": cat.labels[p].to_json()} for p in sorted(cat.important - read_pages)]
    seen = {r.session for r in reads} | {w.session for w in works if w.project in cat.projects}
    pages = _page_rows(reads, ledger.kinds, cat.important, cat.labels)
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
        doc["page_label"] = cat.labels[page].to_json() if page in cat.labels else None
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


def doc_labels(doc: dict[str, Any]) -> list[Mapping[str, Any]]:
    """Every label the report carries, for the audit log's counts."""
    out: list[Mapping[str, Any]] = []
    for m in doc["misses"]:
        out.append(m["label"])
        out += [lab for s in m["sessions"] for lab in s["labels"]]
    out += [u["label"] for u in doc["important_unread"]]
    out += [p["label"] for p in doc["pages"]]
    if doc.get("page_label"):
        out.append(doc["page_label"])
    return out


def _did(entry: dict[str, Any]) -> str:
    from scout.kb.read import _mark

    if entry["did"] != "wrote":
        return f"worked in repo {', '.join(entry['detail'])}"
    if not entry["detail"]:
        return "wrote pages this reader can't see"
    return "wrote " + ", ".join(f"{_mark(lab)}{p}" for p, lab in zip(entry["detail"], entry["labels"], strict=True))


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
    """The report as plain text lines: summary, misses, unread pages, page table, then page reads.

    A private page's line starts ``[private] ``, as ``kb files`` marks it."""
    from scout.kb.read import _mark

    s = doc["summary"]
    lines = [
        SUMMARY_HEADING,
        f"  since {doc['since'].partition('T')[0]}: {s['sessions']} sessions, {s['reads']} reads, "
        f"{s['misses']} misses, {s['important_unread']} important pages unread",
        "",
        MISSES_HEADING,
    ]
    for m in doc["misses"]:
        lines.append(f"  {_mark(m['label'])}{m['project']} ({m['page']})")
        lines += _miss_groups(m)
    if not doc["misses"]:
        lines.append("  none")
    lines += ["", UNREAD_HEADING]
    lines += [f"  {_mark(u['label'])}{u['page']}" for u in doc["important_unread"]] or ["  none"]
    lines += ["", PAGES_HEADING]
    for p in doc["pages"]:
        k = p["by_kind"]
        lines.append(
            f"  {_mark(p['label'])}{p['page']}  reads {p['reads']}  sessions {p['sessions']}  last {p['last_read']}"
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
