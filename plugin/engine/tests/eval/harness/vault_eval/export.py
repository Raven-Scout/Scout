"""The raw-source export, run on the owner's computer (plan step 2).

Writes ``<out>/<source>.jsonl`` (one :class:`~.corpus.RawRecord` per line) into an
owner-only folder outside any repo. Two ways in:

- **GitHub** through ``gh api`` (no model): pull requests the owner was involved in during
  the window, as one record for the description and one per comment, grouped by PR.
- **Granola, Slack, Gmail, Linear** through one headless ``claude -p`` session per source and
  week, allowed only that connector's tools plus ``Write`` into a staging folder. The session
  copies each record's text verbatim and marks any it had to cut short. These sessions use
  the owner's Claude login, so the command prints the plan and waits before starting them.

``import`` reads JSONL in the same shape from any folder (for example a workspace export the
owner converted), validates it and files it.

Nothing here runs in CI or in a cloud session: it needs the owner's own connectors.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from scout import safe_write

from ..track_r_golden import refuse_public_repo_destination
from .config import RAW_SOURCES, VaultEvalConfig
from .corpus import RawRecord, parse_timestamp

CONNECTOR_SOURCES = ("granola", "slack", "gmail", "linear")
DEFAULT_SERVERS = {
    "granola": "claude_ai_Granola",
    "slack": "claude_ai_Slack",
    "gmail": "claude_ai_Gmail",
    "linear": "claude_ai_Linear",
}
DEFAULT_EXPORT_BUDGET = "2.00"
DEFAULT_EXPORT_TIMEOUT_S = 1800

_SHAPE = (
    '{"id": "<stable id>", "thread": "<conversation id, same for every message in it>", '
    '"timestamp": "<ISO-8601 time the record was written>", "title": "<subject, meeting or thread title>", '
    '"text": "<the original text, verbatim>", "url": "<link, if the connector gives one>", '
    '"channel": "<channel, mailbox or team>", "channel_type": "<slack only: public|private|self_dm|dm|group_dm>", '
    '"is_member": true, "participants": ["<names>"], "refs": ["<other ids or links for this record>"], '
    '"truncated": false}'
)

_SOURCE_ASK = {
    "granola": "every meeting with a transcript: one record per meeting, the full transcript as text, "
    "thread = the meeting id",
    "slack": "messages in the conversations allowed below: one record per message, thread = the thread's "
    "parent message id (a message with no thread is its own thread), channel = the channel name",
    "gmail": "mail threads the owner sent or received: one record per message, thread = the thread id, "
    "text = the message body without quoted earlier mail",
    "linear": "issues the owner created, was assigned or commented on: one record for each issue's "
    "description and one per comment, id = the issue key (for example PROJ-1234) or key plus comment id, "
    "thread = the issue key",
}


def weeks(since: str, until: str) -> list[tuple[str, str]]:
    """Week-long ``(start, end)`` date pairs covering ``since`` to ``until`` inclusive."""
    start = dt.date.fromisoformat(since)
    end = dt.date.fromisoformat(until)
    if end < start:
        raise ValueError("until is before since")
    out = []
    cur = start
    while cur <= end:
        stop = min(cur + dt.timedelta(days=6), end)
        out.append((cur.isoformat(), stop.isoformat()))
        cur = stop + dt.timedelta(days=1)
    return out


def export_prompt(source: str, start: str, end: str, out_file: Path, config: VaultEvalConfig) -> str:
    scope = ""
    if source == "slack":
        s = config.slack
        allowed = ["channels the owner is a member of" if s.channels_member_only else "all channels they can read"]
        if s.include_self_dm:
            allowed.append("the owner's own self-DM")
        if s.include_dms:
            allowed.append("direct messages")
        if s.include_group_dms:
            allowed.append("group direct messages")
        scope = f"\nOnly these conversations: {', '.join(allowed)}. Skip every other conversation.\n"
    return (
        f"Export raw {source} records for an evaluation of the owner's own knowledge base.\n"
        f"Window: {start} to {end} inclusive (by when each record was written).\n"
        f"Export {_SOURCE_ASK[source]}.{scope}\n"
        f"Write them to {out_file}, one JSON object per line, in this shape:\n{_SHAPE}\n\n"
        "Rules:\n"
        "- Copy text exactly as the connector returns it. Do not summarize, translate or tidy it.\n"
        "- If a record is too long to copy whole, copy as much as you can and set truncated to true.\n"
        "- Page through every result in the window; don't stop at the first page.\n"
        "- Read only. Don't send, post, reply, label, move or change anything.\n"
        "- When done, reply with one line: the number of records written.\n"
    )


def export_via_claude(
    source: str,
    out_dir: Path,
    *,
    since: str,
    until: str,
    config: VaultEvalConfig,
    real_claude: str,
    model: str,
    server: str | None = None,
    budget: str = DEFAULT_EXPORT_BUDGET,
    timeout_s: int = DEFAULT_EXPORT_TIMEOUT_S,
    progress: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Export one connector source week by week through headless sessions; returns a summary."""
    if source not in CONNECTOR_SOURCES:
        raise ValueError(f"{source} isn't exported through a connector session")
    server = server or DEFAULT_SERVERS[source]
    staging = out_dir / "_staging" / source
    staging.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(staging, 0o700)
    weeks_done = []
    records: list[RawRecord] = []
    problems: list[str] = []
    for start, end in weeks(since, until):
        week_file = staging / f"{start}.jsonl"
        log = staging / f"{start}.log"
        if week_file.is_file():
            progress(f"… {source} {start}: already exported, kept")
        else:
            progress(f"… {source} {start} to {end}")
            prompt = export_prompt(source, start, end, week_file, config)
            cmd = [
                real_claude,
                "-p",
                "--model",
                model,
                "--permission-mode",
                "dontAsk",
                "--allowedTools",
                f"mcp__{server}__*,Write({staging}/**),Read({staging}/**)",
                "--max-budget-usd",
                budget,
                "--output-format",
                "stream-json",
                "--verbose",
                "--no-session-persistence",
            ]
            with log.open("w", encoding="utf-8") as fh:
                os.chmod(log, 0o600)
                try:
                    subprocess.run(
                        cmd, input=prompt, cwd=staging, stdout=fh, stderr=subprocess.STDOUT, text=True,
                        timeout=timeout_s, check=False,
                    )  # fmt: skip
                except subprocess.TimeoutExpired:
                    problems.append(f"{source} {start}: timed out after {timeout_s}s")
        if week_file.is_file():
            os.chmod(week_file, 0o600)
            got, bad = _read_week(week_file, source, start, end)
            records.extend(got)
            problems.extend(bad)
            weeks_done.append(start)
        else:
            problems.append(f"{source} {start}: no records file was written (see {log.name})")
    written = _write_source(out_dir, source, records)
    return {"source": source, "weeks": len(weeks_done), "records": written, "problems": problems}


def _read_week(path: Path, source: str, start: str, end: str) -> tuple[list[RawRecord], list[str]]:
    lo = parse_timestamp(start)
    hi = parse_timestamp(end) + dt.timedelta(days=1)
    out: list[RawRecord] = []
    bad: list[str] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rec = RawRecord.from_dict({**json.loads(line), "source": source})
        except (ValueError, TypeError, KeyError) as exc:
            bad.append(f"{path.name}:{n}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        stamp = parse_timestamp(rec.timestamp)
        if not lo <= stamp < hi:
            bad.append(f"{path.name}:{n}: {rec.id} is outside the week ({rec.timestamp})")
            continue
        out.append(rec)
    return out, bad


def _write_source(out_dir: Path, source: str, records: Sequence[RawRecord]) -> int:
    path = out_dir / f"{source}.jsonl"
    merged: dict[str, RawRecord] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = RawRecord.from_dict({**json.loads(line), "source": source})
                merged[rec.id] = rec
    for rec in records:
        merged[rec.id] = rec
    rows = [json.dumps(r.to_dict(), ensure_ascii=False, sort_keys=True) for r in merged.values()]
    safe_write.atomic_write_text(path, "\n".join(rows) + ("\n" if rows else ""), mode=0o600)
    return len(merged)


def _gh_json(gh: str, path: str, params: Mapping[str, str] | None = None) -> Any:
    cmd = [gh, "api", "-X", "GET", path]
    for k, v in (params or {}).items():
        cmd += ["-f", f"{k}={v}"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(f"gh api {path} failed: {proc.stderr.strip()[:200]}")
    return json.loads(proc.stdout or "null")


def export_github(
    out_dir: Path,
    *,
    since: str,
    until: str,
    gh: str = "gh",
    query: str = "involves:@me type:pr",
    max_pages: int = 10,
    progress: Callable[[str], None] = print,
) -> dict[str, Any]:
    """Pull requests the owner was involved in, updated in the window, through ``gh api`` (REST only)."""
    if not shutil.which(gh) and not Path(gh).is_file():
        raise FileNotFoundError(f"{gh} not found: install the GitHub CLI and sign in")
    records: list[RawRecord] = []
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        found = _gh_json(
            gh, "search/issues", {"q": f"{query} updated:{since}..{until}", "per_page": "100", "page": str(page)}
        )
        batch = (found or {}).get("items") or []
        for pr in batch:
            url = str(pr.get("html_url") or "")
            parts = url.split("/")
            if len(parts) < 7:
                continue
            owner, repo, number = parts[3], parts[4], parts[6]
            thread = f"{owner}/{repo}#{number}"
            if thread in seen:
                continue
            seen.add(thread)
            progress(f"… github {thread}")
            title = str(pr.get("title") or thread)
            records.append(
                RawRecord(
                    source="github",
                    id=thread,
                    thread=thread,
                    timestamp=str(pr.get("created_at")),
                    title=title,
                    text=str(pr.get("body") or ""),
                    url=url,
                    participants=(str((pr.get("user") or {}).get("login") or ""),),
                    refs=(url,),
                )  # fmt: skip
            )
            for kind, path in (
                ("comment", f"repos/{owner}/{repo}/issues/{number}/comments"),
                ("review", f"repos/{owner}/{repo}/pulls/{number}/comments"),
            ):
                for c in _gh_json(gh, path, {"per_page": "100"}) or []:
                    records.append(
                        RawRecord(
                            source="github",
                            id=f"{thread}-{kind}-{c.get('id')}",
                            thread=thread,
                            timestamp=str(c.get("created_at")),
                            title=title,
                            text=str(c.get("body") or ""),
                            url=str(c.get("html_url") or url),
                            participants=(str((c.get("user") or {}).get("login") or ""),),
                        )  # fmt: skip
                    )
        if len(batch) < 100:
            break
    lo, hi = parse_timestamp(since), parse_timestamp(until) + dt.timedelta(days=1)
    kept = [r for r in records if lo <= parse_timestamp(r.timestamp) < hi]
    written = _write_source(out_dir, "github", kept)
    return {"source": "github", "records": written, "pull_requests": len(seen), "problems": []}


def import_jsonl(src_dir: Path, out_dir: Path, sources: Sequence[str] = RAW_SOURCES) -> dict[str, Any]:
    """Validate and file ``<source>.jsonl`` files the owner already has."""
    summary: dict[str, Any] = {}
    for source in sources:
        path = src_dir / f"{source}.jsonl"
        if not path.is_file():
            continue
        recs = [
            RawRecord.from_dict({**json.loads(line), "source": source})
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        summary[source] = _write_source(out_dir, source, recs)
    return summary


def prepare_out_dir(out_dir: Path) -> Path:
    refuse_public_repo_destination(out_dir)
    out = out_dir.expanduser().resolve()
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    return out
