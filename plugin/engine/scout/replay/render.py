"""Draw replay events: one line layout, rendered as ANSI text or as an animated SVG.

``layout`` decides what every line says; ``to_ansi`` and ``to_svg`` only colour it, so the terminal
and the README asset can never disagree.
"""

from __future__ import annotations

import html
import re
import time
import unicodedata
from collections.abc import Callable, Sequence
from datetime import date
from typing import Any, TextIO

from scout.replay.events import ReplayEvent
from scout.replay.pacing import HOLD_S, schedule

Span = tuple[str, str]  # (text, style)

TAGS = {
    "single-source": ("◐", "single-source", "single"),
    "contradicted": ("✗", "contradicted", "contradicted"),
    "unverified": ("?", "unverified", "single"),
    "stale": ("…", "stale", "dim"),
    "speculative": ("~", "speculative", "single"),
}
ITEM_GLYPH = {"done": "✅"}
VERBS = {"read": "read", "send": "sent", "draft": "draft", "call": "call"}

ANSI = {
    "dim": "2",
    "plain": "",
    "head": "1",
    "read": "38;5;75",
    "single": "38;5;214",
    "contradicted": "38;5;203",
    "queue": "38;5;214",
    "item": "1",
    "commit": "1;38;5;78",
}
SVG = {
    "dim": "#8b949e",
    "plain": "#c9d1d9",
    "head": "#f0f6fc",
    "read": "#79c0ff",
    "single": "#e3b341",
    "contradicted": "#ff7b72",
    "queue": "#e3b341",
    "item": "#f0f6fc",
    "commit": "#56d364",
}
BOLD = {"head", "item", "commit"}
_BOLD_ATTR = ' font-weight="bold"'


def _elapsed(t: float) -> str:
    s = max(int(round(t)), 0)
    return f"+{s // 60:02d}:{s % 60:02d}"


def _duration(seconds: float) -> str:
    s = max(int(round(seconds)), 0)
    return f"{s // 60}m{s % 60:02d}s" if s >= 60 else f"{s}s"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _short_note(note: str) -> str:
    return note.rsplit("/", 1)[-1]


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# Never drawn: C0/C1 controls (terminal escapes when an events file is played), characters XML can't hold
# (surrogates, noncharacters), and the invisible ones that reorder or hide text (bidi marks, zero-width, soft
# hyphens, fillers, tag characters). The joiner and U+FE0F stay: emoji are made with them.
_CONTROL = re.compile(
    "[\\x00-\\x08\\x0b-\\x1f\\x7f-\\x9f\\xad\\u034f\\u061c\\u115f\\u1160\\u17b4\\u17b5\\u180b-\\u180f\\u200b\\u200e\\u200f\\u2028-\\u202e\\u2060-\\u206f\\u3164"
    "\\ufe00-\\ufe0e\\ufeff\\uffa0\\U0001d173-\\U0001d17a\\U000e0000-\\U000e0fff"
    "\\ud800-\\udfff\\ufdd0-\\ufdef\\ufff9-\\ufffb"
    + "".join(rf"\U{plane:04x}fffe\U{plane:04x}ffff" for plane in range(17))
    + "]"
)


def _date(day: str) -> str:
    """``Fri 18 Dec``, the same on every machine (strftime would follow the locale)."""
    try:
        d = date.fromisoformat(day)
    except ValueError:
        return day
    return f"{_DAYS[d.weekday()]} {d.day:02d} {_MONTHS[d.month - 1]}"


def layout(event: ReplayEvent) -> list[Span]:
    """The event's line as styled spans. Text from the events file never carries control characters."""
    try:
        spans = _layout(event)
    except (TypeError, ValueError, AttributeError, OverflowError):  # a hand-edited or damaged events file
        spans = [(f" {_elapsed(event.t)}  ", "dim"), (event.kind, "dim")]
    return [(_CONTROL.sub("", text.replace("\t", " ").replace("\n", " ")), style) for text, style in spans]


def _mode(run: ReplayEvent) -> str:
    return str(run.data.get("mode", "run")).replace("-", " ")


def _reads(end: dict[str, Any]) -> str:
    connectors, reads = int(end.get("connectors", 0)), int(end.get("reads", 0))
    if end.get("reads_known") == "none" or (end.get("reads_known") and not reads):
        return "what it read is unknown"
    least = "at least " if end.get("reads_known") else ""
    return f"{least}{_count(connectors, 'connector')} · {least}{_count(reads, 'read')}"


def _layout(event: ReplayEvent) -> list[Span]:
    d = event.data
    at = (f" {_elapsed(event.t)}  ", "dim")
    if event.kind == "run":
        tail = " · ".join(x for x in (_date(str(d.get("date", ""))), str(d.get("label", ""))) if x)
        some = "some of " if d.get("guess") == "some" else ""
        guess = [(f" · {some}its commits are a guess", "single")] if d.get("guess") else []
        return [(" scout ▸ ", "head"), (_mode(event), "head"), *guess, (f" · {tail}", "dim")]
    if event.kind in VERBS:
        error = d.get("error") or ""
        verb = "send" if error and event.kind == "send" else VERBS[event.kind]  # a failed send sent nothing
        n = int(d.get("n", 1))
        what = str(d.get("what", "")) + (f" ×{n}" if n > 1 else "")
        # How it failed comes before what it was, so a narrow terminal can't cut it off.
        said = f"{error if isinstance(error, str) else 'failed'}{': ' if d.get('what') else ''}"
        failure = [(said, "contradicted")] if error else []
        return [at, (f"{verb:<5}  ", "dim"), (f"{d.get('connector', ''):<10} ", "read"), *failure, (what, "plain")]
    if event.kind == "claim":
        tag = str(d.get("tag"))
        if tag == "cited":
            # A count is not a check, so it gets no tick and no colour, however many sources there are.
            glyph, word, style = "•", _count(int(d.get("sources", 0)), "source"), "plain"
        else:
            glyph, word, style = TAGS.get(tag, ("·", tag, "plain"))
        return [
            at,
            (f"{glyph} {word:<14} ", style),
            (str(d.get("text", "")), "plain"),
            (f"  {_short_note(str(d.get('note', '')))}", "dim"),
        ]
    if event.kind == "queue":
        if d.get("tag"):
            glyph, word, style = TAGS.get(str(d["tag"]), ("·", str(d["tag"]), "queue"))
            return [
                at,
                (f"{glyph} {word:<14} ", style),
                ("→ review queue: ", "queue"),
                (str(d.get("text", "")), "plain"),
            ]
        return [at, ("⚑ review queue   ", "queue"), (str(d.get("text", "")), "plain")]
    if event.kind == "item":
        change = str(d.get("change", ""))
        glyph = ITEM_GLYPH.get(change, str(d.get("priority") or "·"))
        return [at, (f"{glyph} {change:<6}  ", "item"), (str(d.get("title", "")), "plain")]
    if event.kind == "commit":
        guess = [("a guess: ", "single")] if d.get("guess") else []
        return [at, (f"● commit {d.get('sha', '')}  ", "commit"), *guess, (str(d.get("subject", "")), "plain")]
    if event.kind == "end":
        items = d.get("items") or "no list to compare"
        marked = ", ".join(f"{int(n)} {tag}" for tag, n in (d.get("marked") or {}).items())
        status, failed, unclear = str(d.get("status", "ok")), int(d.get("failed", 0)), int(d.get("unclear", 0))
        commits, guessed = int(d.get("commits", 0)), int(d.get("guess", 0))
        parts = [
            _duration(float(d.get("duration_s", 0))),
            _reads(d),
            _count(int(d.get("claims", 0)), "claim") + (f" ({marked})" if marked else ""),
            f"{int(d.get('queue', 0))} to review",
            f"{items.get('new', 0)} new · {items.get('done', 0)} done · {items.get('carried', 0)} carried"
            if not isinstance(items, str)
            else items,  # why there is nothing to count
            _count(commits, "commit")
            + (f" ({'a guess' if guessed == commits else f'{guessed} a guess'})" if guessed else ""),
        ]
        parts += ["some left out"] if d.get("left_out") else []
        wrong = [f"run {status.replace('_', ' ')}"] if status != "ok" else []
        wrong += [f"{_count(failed, 'call')} failed"] if failed else []
        wrong += [f"{_count(unclear, 'call')} unclear"] if unclear else []
        trouble = [(" " + " · ".join(wrong) + " ·", "contradicted")] if wrong else []
        return [*trouble, (" " + " · ".join(parts), "head")]
    return [at, (event.kind, "dim")]


def _width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 0 if unicodedata.combining(c) else 1 for c in text)


def _truncate(spans: Sequence[Span], width: int) -> list[Span]:
    out: list[Span] = []
    used = 0
    for text, style in spans:
        room = width - used
        if room <= 0:
            break
        if _width(text) <= room:
            out.append((text, style))
            used += _width(text)
            continue
        cut = ""
        for ch in text:
            if _width(cut + ch) > room - 1:
                break
            cut += ch
        out.append((cut + "…", style))
        break
    return out


def lines_of(event: ReplayEvent, width: int | None) -> list[list[Span]]:
    """The event as it is drawn at ``width`` columns (None: as wide as it is). The last line holds the totals, so it
    goes on below instead of being cut."""
    spans = layout(event)
    if width is None or sum(_width(text) for text, _ in spans) <= width:
        return [spans]
    if event.kind != "end":
        return [_truncate(spans, width)]
    lines: list[list[Span]] = [[]]
    used = 0
    for text, style in spans:
        for part in re.findall(r".+?(?: · | ·$|$)", text):
            if used and used + _width(part.rstrip()) > width:
                lines.append([(" ", style)])
                part, used = part.lstrip(), 1
            lines[-1].append((part, style))
            used += _width(part)
    for line in lines:  # a line ends at its last word, not at the space after it
        line[-1] = (line[-1][0].rstrip(), line[-1][1])
    return [_truncate(line, width) for line in lines]


def to_ansi(spans: Sequence[Span], *, color: bool) -> str:
    parts = []
    for text, style in spans:
        code = ANSI.get(style, "")
        parts.append(f"\x1b[{code}m{text}\x1b[0m" if color and code else text)
    return "".join(parts)


def _blank_before(event: ReplayEvent) -> bool:
    return event.kind in ("end",)


def play(
    events: Sequence[ReplayEvent],
    *,
    seconds: float,
    out: TextIO,
    color: bool,
    width: int | None,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    """Print the replay over ``seconds``. ``width`` cuts long lines (None: leave them whole)."""
    at = 0.0
    for event, when in zip(events, schedule(events, seconds), strict=True):
        if when > at:
            sleep(when - at)
            at = when
        if _blank_before(event):
            out.write("\n")
        for line in lines_of(event, width):
            out.write(to_ansi(line, color=color).rstrip(" ") + "\n")
        if event.kind == "run":
            out.write("\n")
        out.flush()


LINE_H = 20
PAD = 18
CHAR_W = 8.4  # 14px monospace


def to_svg(events: Sequence[ReplayEvent], *, seconds: float = 20.0, width_cols: int = 116) -> str:
    """The replay as one self-contained SVG: lines fade in at their playback time; the clip loops every
    ``seconds``, its last line held for a moment first."""
    period = seconds
    times = schedule(events, max(period - HOLD_S, period / 2))
    rows: list[tuple[int, list[Span], float]] = []
    y = 0
    for event, when in zip(events, times, strict=True):
        if _blank_before(event):
            y += 1
        for line in lines_of(event, width_cols):
            rows.append((y, line, when))
            y += 1
        y += event.kind == "run"
    width = int(width_cols * CHAR_W + 2 * PAD)
    height = (y + 1) * LINE_H + 2 * PAD + 18
    css = [
        "text{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,'Liberation Mono',monospace;"
        "font-size:14px;white-space:pre}",
    ]
    body = []
    for i, (row, spans, when) in enumerate(rows):
        show = 100 * when / period
        on = min(show + 0.4, 96.0)
        css.append(
            f"@keyframes k{i}{{0%,{show:.2f}%{{opacity:0}}{on:.2f}%,97%{{opacity:1}}100%{{opacity:0}}}}"
            f".l{i}{{opacity:0;animation:k{i} {period:.1f}s linear infinite}}"
        )
        tspans = "".join(
            f'<tspan fill="{SVG.get(style, SVG["plain"])}"{_BOLD_ATTR if style in BOLD else ""}>'
            f"{html.escape(text, quote=False)}</tspan>"
            for text, style in spans
        )
        body.append(f'<text class="l{i}" x="{PAD}" y="{PAD + 30 + row * LINE_H}">{tspans}</text>')
    dots = "".join(
        f'<circle cx="{PAD + 6 + 18 * k}" cy="{PAD}" r="5.5" fill="{c}"/>'
        for k, c in enumerate(("#ff5f57", "#febc2e", "#28c840"))
    )
    run = next((e for e in events if e.kind == "run"), None)
    title = _CONTROL.sub("", "Replay of a Scout run" + (f": {_mode(run)}, {run.data.get('label', '')}" if run else ""))
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="{html.escape(title)}">\n'
        f"<style>{''.join(css)}</style>\n"
        f'<rect width="{width}" height="{height}" rx="10" fill="#0d1117"/>\n{dots}\n' + "\n".join(body) + "\n</svg>\n"
    )
