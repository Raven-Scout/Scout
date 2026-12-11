"""Raw-source records, the per-cut raw corpus and its reference index.

The raw export writes one JSONL file per source (``granola.jsonl``, ``slack.jsonl``,
``gmail.jsonl``, ``linear.jsonl``, ``github.jsonl``), one :class:`RawRecord` per line.
:func:`build_raw_corpus` turns that into the folder an arm mounts:

    raw-sources/
      README.md            what is here and how references map to files
      INDEX.jsonl          {"ref": ..., "path": ...} for every reference a note may cite
      granola/<id>.md      one file per conversation (a meeting, thread, issue or PR): a short
      slack/<thread>.md    header, then each record said by the cut, in time order
      ...

Only records at or before the cut moment, and only Slack conversations the config's
scope allows, go in. References are normalized with :func:`normalize_ref`, so a note's
Slack permalink, a Linear key and a GitHub URL all resolve to the record's file.
"""

from __future__ import annotations

import dataclasses
import datetime as dt
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from scout import safe_write

from ..track_r_golden import refuse_public_repo_destination
from .config import RAW_SOURCES, SLACK_CHANNEL_TYPES, VaultEvalConfig

RAW_DIR = "raw-sources"
INDEX_NAME = "INDEX.jsonl"

_SLACK_PERMALINK = re.compile(r"https?://[a-z0-9-]+\.slack\.com/archives/([A-Z0-9]+)/p(\d{16})")
_LINEAR_KEY = re.compile(r"\b([A-Z][A-Z0-9]{1,9}-\d{1,6})\b")
_LINEAR_URL = re.compile(r"https?://linear\.app/[^/\s]+/issue/([A-Z][A-Z0-9]{1,9}-\d{1,6})")
_GITHUB_URL = re.compile(r"https?://github\.com/([\w.-]+)/([\w.-]+)/(?:pull|issues)/(\d+)")
_GITHUB_SHORT = re.compile(r"\b([\w.-]+)/([\w.-]+)#(\d+)\b")
_PREFIXED = re.compile(r"^(granola|gmail|slack|linear|github):(.+)$")
_SAFE_ID = re.compile(r"[^A-Za-z0-9._-]+")


@dataclasses.dataclass(frozen=True)
class RawRecord:
    """One raw original: a meeting transcript, a Slack thread, a mail thread, an issue or a PR."""

    source: str
    id: str
    timestamp: str
    title: str
    text: str
    url: str = ""
    channel: str = ""
    channel_type: str = ""
    is_member: bool = True
    participants: tuple[str, ...] = ()
    refs: tuple[str, ...] = ()
    truncated: bool = False
    thread: str = ""

    def validate(self) -> None:
        if self.source not in RAW_SOURCES:
            raise ValueError(f"record {self.id!r}: unknown source {self.source!r}")
        if not self.id.strip():
            raise ValueError("record id must not be empty")
        parse_timestamp(self.timestamp)
        if self.source == "slack" and self.channel_type not in SLACK_CHANNEL_TYPES:
            raise ValueError(f"slack record {self.id!r}: channel_type must be one of {SLACK_CHANNEL_TYPES}")

    def to_dict(self) -> dict[str, Any]:
        out = dataclasses.asdict(self)
        out["participants"] = list(self.participants)
        out["refs"] = list(self.refs)
        return out

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> RawRecord:
        fields = {f.name for f in dataclasses.fields(cls)}
        data = {k: v for k, v in raw.items() if k in fields}
        data["participants"] = tuple(str(p) for p in raw.get("participants") or ())
        data["refs"] = tuple(str(r) for r in raw.get("refs") or ())
        for key in ("source", "id", "timestamp", "title", "text", "url", "channel", "channel_type", "thread"):
            if key in data:
                data[key] = str(data[key] or "")
        rec = cls(**data)
        rec.validate()
        return rec

    def canonical_ref(self) -> str:
        return f"{self.source}:{self.id}"

    def thread_key(self) -> str:
        """The conversation this record belongs to: a Slack thread, a mail thread, a PR, an issue."""
        return self.thread or self.id

    def all_refs(self) -> list[str]:
        refs = [self.canonical_ref()]
        for raw in (self.url, *self.refs):
            refs.extend(normalize_refs_in(raw))
        return list(dict.fromkeys(r for r in refs if r))


def parse_timestamp(value: str) -> dt.datetime:
    """Parse an ISO-8601 time; a bare date or a naive time is taken as UTC."""
    text = value.strip()
    if not text:
        raise ValueError("timestamp must not be empty")
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        stamp = dt.datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{value!r} is not an ISO-8601 time") from exc
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=dt.UTC)
    return stamp


def cut_moment(cut: str) -> dt.datetime:
    """The end of a cut day, in UTC: records at or before it are in that cut's corpus."""
    day = dt.date.fromisoformat(cut)
    return dt.datetime.combine(day, dt.time(23, 59, 59), tzinfo=dt.UTC)


def normalize_refs_in(text: str) -> list[str]:
    """Every raw-source reference spelled in ``text``, in canonical ``source:id`` form."""
    if not text:
        return []
    out: list[str] = []
    stripped = text.strip()
    m = _PREFIXED.match(stripped)
    if m and " " not in stripped:
        source, rest = m.group(1), m.group(2)
        if source == "linear":
            rest = rest.upper()
        out.append(f"{source}:{rest}")
    for ch, ts in _SLACK_PERMALINK.findall(text):
        out.append(f"slack:{ch}/p{ts}")
    for key in _LINEAR_URL.findall(text):
        out.append(f"linear:{key}")
    for owner, repo, num in _GITHUB_URL.findall(text):
        out.append(f"github:{owner}/{repo}#{num}")
    if not m:
        for owner, repo, num in _GITHUB_SHORT.findall(text):
            out.append(f"github:{owner}/{repo}#{num}")
        for key in _LINEAR_KEY.findall(text):
            out.append(f"linear:{key}")
    return list(dict.fromkeys(out))


def normalize_ref(ref: str) -> str:
    """One reference in canonical form, or the trimmed input when it matches no known shape."""
    found = normalize_refs_in(ref)
    return found[0] if found else ref.strip()


def load_records(export_dir: Path, sources: Sequence[str] = RAW_SOURCES) -> list[RawRecord]:
    """Read ``<source>.jsonl`` files from an export folder (missing sources are skipped)."""
    records: list[RawRecord] = []
    for source in sources:
        path = export_dir / f"{source}.jsonl"
        if not path.is_file():
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if not line.strip():
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{n}: not JSON ({exc.msg})") from exc
            rec = RawRecord.from_dict({"source": source, **raw})
            if rec.source != source:
                raise ValueError(f"{path}:{n}: record says source {rec.source!r}")
            records.append(rec)
    return records


def select_records(records: Iterable[RawRecord], *, cut: str, config: VaultEvalConfig) -> list[RawRecord]:
    """Records in the window, at or before the cut, from configured sources, in the Slack scope."""
    end = cut_moment(cut)
    start = parse_timestamp(config.window_start)
    keep: dict[str, RawRecord] = {}
    for rec in records:
        if rec.source not in config.raw_sources:
            continue
        stamp = parse_timestamp(rec.timestamp)
        if stamp > end or stamp < start:
            continue
        if rec.source == "slack" and not config.slack.allows(rec.channel_type, is_member=rec.is_member):
            continue
        keep[rec.canonical_ref()] = rec  # a re-exported record replaces the earlier copy
    return sorted(keep.values(), key=lambda r: (r.source, parse_timestamp(r.timestamp), r.id))


def record_relpath(source: str, thread: str) -> str:
    safe = _SAFE_ID.sub("_", thread).strip("._") or "record"
    return f"{RAW_DIR}/{source}/{safe}.md"


def render_thread(records: Sequence[RawRecord]) -> str:
    """One file for a conversation: its header, then each record in time order."""
    head = records[0]
    lines = [
        f"# {head.title or head.thread_key()}",
        "",
        f"- Source: {head.source}",
        f"- Reference: {head.source}:{head.thread_key()}",
        f"- Time: {head.timestamp}" + (f" to {records[-1].timestamp}" if len(records) > 1 else ""),
    ]
    if head.channel:
        lines.append(f"- Channel: {head.channel}")
    people = list(dict.fromkeys(p for r in records for p in r.participants))
    if people:
        lines.append(f"- People: {', '.join(people)}")
    if head.url:
        lines.append(f"- Link: {head.url}")
    if any(r.truncated for r in records):
        lines.append("- Note: the export cut part of this short")
    for rec in records:
        lines += ["", f"## {rec.timestamp}" + (f" ({', '.join(rec.participants)})" if rec.participants else ""), ""]
        lines.append(rec.text.rstrip())
    return "\n".join(lines) + "\n"


_README = """# Raw sources

The raw originals behind the notes, cut at {cut}: meeting transcripts, Slack threads,
mail threads, Linear issues and GitHub pull requests. One file per conversation, holding
only what was said by the cut.

- `INDEX.jsonl` maps every reference a note may carry (a Slack permalink, a Linear key
  like PROJ-1234, a GitHub link, a `granola:`, `gmail:` or `slack:` id) to its file.
- Each file starts with its source, reference and time.

Cite a raw record by its reference (for example `linear:PROJ-1234`) or its path here.
"""


def build_raw_corpus(
    records: Iterable[RawRecord],
    dest: Path,
    *,
    cut: str,
    config: VaultEvalConfig,
) -> dict[str, Any]:
    """Write ``dest/raw-sources/`` for one cut and return a summary. ``dest`` is owner-only."""
    refuse_public_repo_destination(dest)
    selected = select_records(records, cut=cut, config=config)
    root = dest / RAW_DIR
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    dest.chmod(0o700)
    root.chmod(0o700)
    threads: dict[tuple[str, str], list[RawRecord]] = {}
    for rec in selected:
        threads.setdefault((rec.source, rec.thread_key()), []).append(rec)
    index_rows: list[str] = []
    by_source: dict[str, int] = {}
    seen_paths: dict[str, tuple[str, str]] = {}
    for (source, thread), recs in sorted(threads.items()):
        recs.sort(key=lambda r: (parse_timestamp(r.timestamp), r.id))
        rel = record_relpath(source, thread)
        if rel in seen_paths and seen_paths[rel] != (source, thread):
            raise ValueError(f"two conversations map to {rel}: {seen_paths[rel]} and {(source, thread)}")
        seen_paths[rel] = (source, thread)
        target = dest / rel
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        safe_write.atomic_write_text(target, render_thread(recs), mode=0o600)
        refs = [f"{source}:{thread}", *(ref for r in recs for ref in r.all_refs())]
        for ref in dict.fromkeys(refs):
            index_rows.append(json.dumps({"ref": ref, "path": rel}, ensure_ascii=False))
        by_source[source] = by_source.get(source, 0) + 1
    safe_write.atomic_write_text(root / INDEX_NAME, "\n".join(index_rows) + ("\n" if index_rows else ""), mode=0o600)
    safe_write.atomic_write_text(root / "README.md", _README.format(cut=cut), mode=0o600)
    return {
        "cut": cut,
        "records": len(selected),
        "files": len(threads),
        "by_source": dict(sorted(by_source.items())),
        "refs": len(index_rows),
    }


def load_index(corpus_root: Path) -> dict[str, str]:
    """``ref -> relpath`` for a built corpus (``corpus_root`` holds ``raw-sources/``)."""
    path = corpus_root / RAW_DIR / INDEX_NAME
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            out.setdefault(str(row["ref"]), str(row["path"]))
    return out


def resolve_ref(ref: str, index: Mapping[str, str]) -> str | None:
    """The corpus path a reference points at, or ``None``."""
    canon = normalize_ref(ref)
    if canon in index:
        return index[canon]
    if ref.strip() in index.values():
        return ref.strip()
    return None
