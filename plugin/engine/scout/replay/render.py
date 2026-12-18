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
from typing import TextIO

from scout.replay.events import ReplayEvent
from scout.replay.pacing import HOLD_S, schedule

Span = tuple[str, str]  # (text, style)

TAGS = {
    "2+ sources": ("✓", "2+ sources", "verified"),
    "1 source": ("◐", "1 source", "single"),
    "single-source": ("◐", "single-source", "single"),
    "contradicted": ("✗", "contradicted", "contradicted"),
    "unverified": ("?", "unverified", "single"),
    "stale": ("…", "stale", "dim"),
    "speculative": ("~", "speculative", "single"),
}
ITEM_GLYPH = {"done": "✅"}

ANSI = {
    "dim": "2",
    "plain": "",
    "head": "1",
    "read": "38;5;75",
    "verified": "38;5;114",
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
    "verified": "#7ee787",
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


def _short_note(note: str) -> str:
    return note.rsplit("/", 1)[-1]


_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# C0/C1 control characters: invalid in XML, and terminal escapes when an events file is played.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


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
    except (TypeError, ValueError, AttributeError):  # a hand-edited or damaged events file
        spans = [(f" {_elapsed(event.t)}  ", "dim"), (event.kind, "dim")]
    return [(_CONTROL.sub("", text.replace("\t", " ").replace("\n", " ")), style) for text, style in spans]


def _layout(event: ReplayEvent) -> list[Span]:
    d = event.data
    at = (f" {_elapsed(event.t)}  ", "dim")
    if event.kind == "run":
        mode = str(d.get("mode", "run")).replace("-", " ")
        tail = " · ".join(x for x in (_date(str(d.get("date", ""))), str(d.get("label", ""))) if x)
        return [(" scout ▸ ", "head"), (mode, "head"), (f" · {tail}", "dim")]
    if event.kind in ("read", "send"):
        verb = "read " if event.kind == "read" else "sent "
        n = int(d.get("n", 1))
        what = str(d.get("what", "")) + (f" ×{n}" if n > 1 else "")
        style = "contradicted" if d.get("error") else "read"
        return [at, (f"{verb}  ", "dim"), (f"{d.get('connector', ''):<10} ", style), (what, "plain")]
    if event.kind == "claim":
        tag = str(d.get("tag"))
        if tag == "cited":
            n = int(d.get("sources", 0))
            glyph, word, style = ("✓", f"{n} sources", "verified") if n >= 2 else ("◐", "1 source", "single")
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
        return [at, (f"● commit {d.get('sha', '')}  ", "commit"), (str(d.get("subject", "")), "plain")]
    if event.kind == "end":
        claims = d.get("claims") or {}
        items = d.get("items") or {}
        tagged = " ".join(f"{n} {TAGS.get(t, ('·',))[0]}" for t, n in claims.items())
        parts = [
            _duration(float(d.get("duration_s", 0))),
            f"{d.get('connectors', 0)} connectors · {d.get('reads', 0)} reads",
            f"{sum(claims.values())} claims" + (f" ({tagged})" if tagged else ""),
            f"{d.get('queue', 0)} to review",
            f"{items.get('new', 0)} new · {items.get('done', 0)} done · {items.get('carried', 0)} carried",
            f"{d.get('commits', 0)} commit" + ("" if d.get("commits", 0) == 1 else "s"),
        ]
        return [(" " + " · ".join(parts), "head")]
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


def to_ansi(spans: Sequence[Span], *, color: bool, width: int) -> str:
    parts = []
    for text, style in _truncate(spans, width):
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
    width: int,
    sleep: Callable[[float], None] = time.sleep,
) -> None:
    at = 0.0
    for event, when in zip(events, schedule(events, seconds), strict=True):
        if when > at:
            sleep(when - at)
            at = when
        if _blank_before(event):
            out.write("\n")
        out.write(to_ansi(layout(event), color=color, width=width) + "\n")
        if event.kind == "run":
            out.write("\n")
        out.flush()


LINE_H = 20
PAD = 18
CHAR_W = 8.4  # 14px monospace


def to_svg(events: Sequence[ReplayEvent], *, seconds: float = 20.0, width_cols: int = 116) -> str:
    """The replay as one self-contained SVG: lines fade in at their playback time; the clip loops."""
    times = schedule(events, seconds)
    period = seconds + HOLD_S
    rows: list[tuple[int, list[Span], float]] = []
    y = 0
    for event, when in zip(events, times, strict=True):
        if _blank_before(event):
            y += 1
        rows.append((y, _truncate(layout(event), width_cols), when))
        y += 2 if event.kind == "run" else 1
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
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" '
        f'role="img" aria-label="A real Scout run, played back">\n'
        f"<style>{''.join(css)}</style>\n"
        f'<rect width="{width}" height="{height}" rx="10" fill="#0d1117"/>\n{dots}\n' + "\n".join(body) + "\n</svg>\n"
    )
