"""A headless run's events file, and what it adds up to (plan 2F.1).

``scoutctl agent-runtime exec`` copies the stdout of a runtime that isn't Claude Code to
``.scout-logs/<run name>.events.jsonl`` as well as to the run log (:func:`events_path`), one file per run: every
retry attempt appends to it, as the retry wrapper reuses the run's name. :func:`summarize` reads it through the
runtime's :meth:`~scout.agent_runtimes.base.AgentRuntime.parse_events`. ``scoutctl budget record-run`` writes the
run's usage row from it, and the runner's run-outcome row takes its denied calls.

The file is the run's own output, written inside the run's sandbox, so a run could rewrite it. It is trusted as far
as Claude Code's transcripts are, which a run can write too: for counting, never for a gate.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path

from scout import paths
from scout.agent_runtimes.base import AgentRuntime, RunEvent

EVENTS_SUFFIX = ".events.jsonl"
# The runners' --name: "<instance>-<mode>-<yyyymmdd>-<hhmm>". Anything else gets no events file.
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,150}$")
# A run's events are kilobytes to a few megabytes; past this the rest of the file is left unread.
MAX_READ_BYTES = 64 * 1024 * 1024


def events_path(vault: Path | None, run_name: str) -> Path | None:
    """``<vault>/.scout-logs/<run_name>.events.jsonl``; None for a name that isn't a plain file name."""
    if not _NAME_RE.match(run_name) or ".." in run_name:
        return None
    return paths.logs_dir(vault) / f"{run_name}{EVENTS_SUFFIX}"


def open_for_append(path: Path) -> int:
    """An append-only descriptor on ``path`` (created 0600), never through a link at its name."""
    path.parent.mkdir(parents=True, exist_ok=True)
    return os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)


def read_lines(path: Path) -> Iterator[str]:
    """The file's lines, never through a link, at most :data:`MAX_READ_BYTES`; nothing when it can't be read."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return
    with os.fdopen(fd, "rb") as f:
        read = 0
        for raw in f:
            read += len(raw)
            if read > MAX_READ_BYTES:
                return
            yield raw.decode("utf-8", errors="replace")


@dataclass(frozen=True)
class RunSummary:
    """What a run's events add up to, every attempt together.

    ``tokens`` and its parts are None when no attempt reported usage. An attempt's tokens are its final usage when
    it reached one, else the sum of its steps' (an attempt stopped mid-run). ``denied`` counts the calls Scout's
    pre-tool gate refused plus those the runtime's own permission engine refused. ``unparsed`` counts lines that
    weren't the runtime's events (spec §9, ``agent_runtime.unparsed``).
    """

    attempts: int = 0
    finished: int = 0
    ok: bool | None = None
    tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    tool_calls: int = 0
    denied: int = 0
    unparsed: int = 0

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


_PARTS = ("tokens", "input_tokens", "output_tokens", "cache_read_tokens")


def _attempt_usage(steps: list[RunEvent], final: RunEvent | None) -> dict[str, int | None]:
    if final is not None:
        return {k: getattr(final, k) for k in _PARTS}
    out: dict[str, int | None] = {}
    for k in _PARTS:
        values = [v for v in (getattr(e, k) for e in steps) if v is not None]
        out[k] = sum(values) if values else None
    return out


def summarize_events(events: Iterable[RunEvent]) -> RunSummary:
    attempts: list[tuple[list[RunEvent], RunEvent | None]] = []
    steps: list[RunEvent] = []
    final_usage: RunEvent | None = None
    seen = False
    finished = denied = calls = unparsed = 0
    ok: bool | None = None

    def close() -> None:
        if seen:
            attempts.append((steps.copy(), final_usage))

    for event in events:
        if event.type == "unparsed":
            unparsed += 1
            continue
        if event.type == "init":
            close()
            steps.clear()
            final_usage = None
        seen = True
        if event.type == "usage":
            if event.final_usage:
                final_usage = event
            else:
                steps.append(event)
        elif event.type == "tool_call":
            calls += 1
        elif event.type in ("tool_result", "final"):
            denied += event.denied
            if event.type == "final":
                finished += 1
                ok = event.ok
    close()
    totals: dict[str, int | None] = dict.fromkeys(_PARTS)
    for attempt_steps, attempt_final in attempts:
        for k, v in _attempt_usage(attempt_steps, attempt_final).items():
            if v is not None:
                totals[k] = (totals[k] or 0) + v
    return RunSummary(
        attempts=len(attempts),
        finished=finished,
        ok=ok,
        tool_calls=calls,
        denied=denied,
        unparsed=unparsed,
        **totals,
    )


def summarize(runtime: AgentRuntime, lines: Iterable[str]) -> RunSummary:
    return summarize_events(runtime.parse_events(lines))


def summarize_run(runtime: AgentRuntime, vault: Path | None, run_name: str) -> RunSummary | None:
    """The run's summary from its events file; None when it has none (or a name that can't have one)."""
    path = events_path(vault, run_name)
    if path is None or not (path.is_file() and not path.is_symlink()):
        return None
    return summarize(runtime, read_lines(path))


__all__ = [
    "EVENTS_SUFFIX",
    "MAX_READ_BYTES",
    "RunSummary",
    "events_path",
    "open_for_append",
    "read_lines",
    "summarize",
    "summarize_events",
    "summarize_run",
]
