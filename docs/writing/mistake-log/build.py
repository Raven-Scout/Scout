#!/usr/bin/env python3
"""Build the mistake-log article from its template and the published aggregate numbers.

    python3 build.py

Reads article.template.html beside this file and writes ../mistake-log-analysis.html.
Every number below is an aggregate already stated in the article. The classified log itself
holds names of colleagues and clients, so it isn't published.
"""
from __future__ import annotations

import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
W = 680
NARROW = False


def both(draw):
    """Draw a chart twice, at column width and at phone width. The page shows one of the two,
    so text never has to shrink below reading size."""
    global W, NARROW
    wide = draw()
    W, NARROW = 320, True
    try:
        small = draw()
    finally:
        W, NARROW = 680, False
    return f'<div class="on-wide">{wide}</div><div class="on-phone">{small}</div>'


CAUSES = [  # key, label, total entries
    ("ins", "Instructions", 109),
    ("code", "My own code", 66),
    ("judg", "Model judgment", 65),
    ("abs", "Reasoning from absence", 28),
    ("tool", "Tool or API surprises", 16),
    ("acc", "Accumulation", 16),
]
# Entries by the period they were caught in, per cause. Tools and accumulation are only
# published combined per period, so they share a colour in the period chart.
PERIODS = [
    ("April–May", {"ins": 43, "judg": 22, "code": 8, "abs": 3, "ta": 5}),
    ("June–July", {"ins": 15, "judg": 9, "code": 4, "abs": 3, "ta": 1}),
    ("August–September", {"ins": 34, "judg": 29, "code": 27, "abs": 18, "ta": 16, "none": 1}),
    ("October–December", {"ins": 17, "judg": 5, "code": 27, "abs": 4, "ta": 10}),
]
MONTHS = [  # month, entries, % caught by me, % caught by the agent's runs, % reached me
    ("Apr", 57, 91, 2, 98), ("May", 24, 92, 8, 96), ("Jun", 27, 85, 11, 89), ("Jul", 5, 60, 40, 80),
    ("Aug", 61, 23, 66, 70), ("Sep", 64, 16, 78, 58), ("Oct", 46, 11, 83, 35), ("Nov–Dec", 17, 59, 41, 71),
]
FIXES = [("A rule", 38, 13), ("Code", 51, 15), ("Both", 24, 13)]
VINTAGE = [("April–May", 16, 10), ("June–July", 14, 5), ("August–September", 35, 12), ("October–December", 48, 14)]
RECENT = [("1 to 22 November", 13, 6), ("23 November to 31 December", 4, 10)]  # new entries, repeats logged on older ones
SHIFT = [  # cause share (%) by period
    ("code", "My own code", [10, 12, 22, 43]),
    ("ins", "Instructions", [53, 47, 27, 27]),
    ("judg", "Model judgment", [27, 28, 23, 8]),
]
SILENT = [  # days unnoticed
    ("The evening self-review lane produced nothing", 64, "Its heartbeat kept updating"),
    ("A made-up purchase sat on my daily list", 51, "Model judgment, carried forward daily"),
    ("Logging of every connector call was off", 17, "One environment variable dropped"),
    ("Every scheduled run failed on an expired login", 3, "21 runs, no alert"),
    ("A stale git lock blocked every commit", 3, "Runs reported work that wasn't saved"),
]
SPREAD = [("abs", "Reasoning from absence", 54), ("judg", "Model judgment", 51),
          ("all", "All entries", 36), ("code", "My own code", 21)]
STATUS = [("Fixed", 53, "good"), ("Partly fixed", 69, "mid"), ("Open", 157, "bad"), ("Unclear", 22, "na")]
AGENT_CATCH = [("before it reached me", 40, "good"), ("after it had reached me", 61, "bad"), ("the entry doesn't say", 42, "na")]


N = sum(sum(p.values()) for _, p in PERIODS)
assert N == sum(n for *_, n in CAUSES) + 1 == sum(n for _, n, _ in STATUS) == sum(m[1] for m in MONTHS)
N_FIX, N_BACK = sum(n for _, n, _ in FIXES), sum(b for *_, b in FIXES)
assert (N_FIX, N_BACK) == (sum(n for _, n, _ in VINTAGE), sum(b for *_, b in VINTAGE))


def unit_periods():
    """One square per entry, in a column per period, coloured by root cause."""
    per_row, s, gap = (9, 6, 1.6) if NARROW else (9, 13, 3)
    col_w = per_row * (s + gap)
    space = (W - 4 * col_w) / 3
    rows_max = max(math.ceil(sum(p.values()) / per_row) for _, p in PERIODS)
    top = 8
    base = top + rows_max * (s + gap)
    h = base + 52
    out = [f'<svg class="chart units" viewBox="0 0 {W} {h}" role="img" aria-label="All {N} logged mistakes, one square each, '
           'grouped by the period they were caught and coloured by root cause">']
    order = ["ins", "judg", "code", "abs", "ta", "none"]
    for i, (lab, p) in enumerate(PERIODS):
        x0 = i * (col_w + space)
        seq = [k for k in order for _ in range(p.get(k, 0))]
        for j, k in enumerate(seq):
            r, c = divmod(j, per_row)
            out.append(f'<rect class="u c-{k}" x="{x0 + c*(s+gap):.1f}" y="{base - (r+1)*(s+gap):.1f}" width="{s}" height="{s}" rx="{1.5 if NARROW else 2.5}"/>')
        if NARROW:
            lab = "–".join(m[:3] for m in lab.split("–"))
        out.append(f'<text class="ax strong" x="{x0:.1f}" y="{base + 20}">{lab}</text>')
        out.append(f'<text class="ax" x="{x0:.1f}" y="{base + 38}">{len(seq)} entries</text>')
    out.append("</svg>")
    return "\n".join(out)


def cause_bars():
    out = ['<div class="bars">']
    for k, lab, n in CAUSES:
        out.append(f'<div class="bar-row"><div class="lab">{lab}</div><div class="track"><div class="bseg c-{k}" '
                   f'style="width:{100*n/CAUSES[0][2]:.1f}%"></div></div><div class="val">{100*n/N:.0f}%<small>{n} entries</small></div></div>')
    out.append("</div>")
    return "\n".join(out)


def hbars(rows, vmax):
    """rows: (label, value, value_text, css class, small)."""
    out = ['<div class="bars">']
    for lab, v, vt, cls, small in rows:
        sm = f"<small>{small}</small>" if small else ""
        out.append(f'<div class="bar-row"><div class="lab">{lab}</div><div class="track"><div class="bseg {cls}" '
                   f'style="width:{100*v/vmax:.1f}%"></div></div><div class="val">{vt}{sm}</div></div>')
    out.append("</div>")
    return "\n".join(out)


def xshort(lab):
    """April–May -> Apr–May; the single-month labels are short already."""
    return "–".join(m[:3] for m in lab.split("–"))


def cat_lines(xlabels, series, ymax=100, ticks=(0, 25, 50, 75, 100), pad_r=150, h=250, sub=None, aria=""):
    """Line chart over categories. series: (css class, [value or None], label 'line1|line2', dashed)."""
    pl, pt, pb = 40, 14, 44 if sub else 28
    if NARROW:
        sub, pb = [x.split()[0] for x in sub] if sub else None, 44 if sub else 28
    xr = W - (4 if NARROW else pad_r)
    n = len(xlabels)
    px = lambda i: pl + 10 + i * (xr - pl - (36 if NARROW else 20)) / (n - 1)
    py = lambda v: pt + (h - pt - pb) * (1 - v / ymax)
    out = [f'<svg class="chart" viewBox="0 0 {W} {h}" role="img" aria-label="{aria}">']
    for t in ticks:
        out.append(f'<line class="grid" x1="{pl}" x2="{xr}" y1="{py(t):.1f}" y2="{py(t):.1f}"/>')
        out.append(f'<text class="ax" x="{pl-6}" y="{py(t)+4:.1f}" text-anchor="end">{t}%</text>')
    for i, lab in enumerate(xlabels):
        last = NARROW and i == n - 1   # pushed to the edge so it clears its neighbour
        out.append(f'<text class="ax" x="{W if last else px(i):.1f}" y="{h-pb+18}" text-anchor="{"end" if last else "middle"}">{xshort(lab) if NARROW else lab}</text>')
        if sub:
            out.append(f'<text class="ax faint" x="{px(i):.1f}" y="{h-pb+34}" text-anchor="middle">{sub[i]}</text>')
    ends = []
    for cls, vals, lab, dashed in series:
        pts = [(px(i), py(v)) for i, v in enumerate(vals) if v is not None]
        d = " ".join(f"{'M' if j == 0 else 'L'}{x:.1f},{y:.1f}" for j, (x, y) in enumerate(pts))
        out.append(f'<path class="ln {cls}{" dash" if dashed else ""}" d="{d}"/>')
        for x, y in pts:
            out.append(f'<circle class="pt {cls}" cx="{x:.1f}" cy="{y:.1f}" r="3.4"/>')
        ends.append([pts[-1][1] + 4, cls, lab])
    ends.sort()
    for i in range(1, len(ends)):
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 15 * (1 + ends[i - 1][2].count("|")) + 4)
    for y, cls, lab in [] if NARROW else ends:
        for j, part in enumerate(lab.split("|")):
            out.append(f'<text class="lab {cls}{" sub2" if j else ""}" x="{xr+12}" y="{y + 15*j:.1f}">{part}</text>')
    out.append(f'<line class="base" x1="{pl}" x2="{xr}" y1="{py(0):.1f}" y2="{py(0):.1f}"/>')
    out.append("</svg>")
    if NARROW:
        out.append('<ul class="keys">' + "".join(f'<li class="k-{cls}">{lab.replace("|", " ")}{" (dashed)" if dashed else ""}</li>'
                                                 for cls, _, lab, dashed in series) + "</ul>")
    return "\n".join(out)


def fix_units():
    """One square per shipped fix, in a block per kind of fix. Filled = the failure came back."""
    s, gap, per_row, lx = (15, 3, 17, 0) if NARROW else (15, 3, 24, 150)
    head = 24 if NARROW else 0   # on a phone the label sits above its squares
    blocks, y = [], 4
    for lab, n, back in FIXES:
        blocks.append((y, lab, n, back))
        y += head + math.ceil(n / per_row) * (s + gap) + 20
    h = y
    out = [f'<svg class="chart units" viewBox="0 0 {W} {h}" role="img" aria-label="{N_FIX} shipped fixes, one square each; '
           'filled squares are fixes the failure came back after">']
    for y0, lab, n, back in blocks:
        out.append(f'<text class="ax strong" x="0" y="{y0 + 12}">{lab}</text>')
        out.append(f'<text class="ax" x="{54 if NARROW else 0}" y="{y0 + (12 if NARROW else 29)}">{back} of {n} came back</text>')
        for j in range(n):
            r, c = divmod(j, per_row)
            cls = "back" if j < back else "held"
            out.append(f'<rect class="u {cls}" x="{lx + c*(s+gap)}" y="{y0 + head + r*(s+gap)}" width="{s}" height="{s}" rx="3"/>')
        out.append(f'<text class="lab bad" x="{W - 32 if NARROW else lx + per_row*(s+gap) + 10}" y="{y0 + 13}">{100*back/n:.0f}%</text>')
    out.append("</svg>")
    return "\n".join(out)


def recent():
    """New entries against repeats of older ones, one square each, in two windows."""
    s, gap, lx = (13.6, 3, 0) if NARROW else (18, 4, 230)
    head = 24 if NARROW else 0
    step = head + s + 24
    h = step * len(RECENT) - 10
    out = [f'<svg class="chart units" viewBox="0 0 {W} {h}" role="img" aria-label="'
           + "; ".join(f"{lab}: {new} new entries, {rep} repeats" for lab, new, rep in RECENT) + '">']
    for i, (lab, new, rep) in enumerate(RECENT):
        y0 = i * step + 2
        out.append(f'<text class="ax strong" x="0" y="{y0 + 13}">{lab}</text>')
        for j in range(new + rep):
            x = lx + j * (s + gap) + (10 if j >= new and not NARROW else 0)
            out.append(f'<rect class="u {"new" if j < new else "back"}" x="{x:.1f}" y="{y0 + head}" width="{s}" height="{s}" rx="3"/>')
    out.append("</svg>")
    return "\n".join(out)


def split_bar(parts, aria):
    tot = sum(n for _, n, _ in parts)
    segs = "".join(f'<div class="sseg {c}" style="flex:{n}"><b>{n}</b><span>{lab}</span></div>' for lab, n, c in parts)
    return f'<div class="split" role="img" aria-label="{aria}">{segs}</div><p class="split-total">{tot} entries in all</p>'


def main():
    figs = {
        "units": both(unit_periods),
        "causes": cause_bars(),
        "silent": hbars([(f'{lab}<small class="note">{note}</small>', d, f"{d} days", "bad", None) for lab, d, note in SILENT], 64),
        "spread": hbars([(lab, v, f"{v}%", f"c-{k}" if k != "all" else "neutral", None) for k, lab, v in SPREAD], 60),
        "caught": both(lambda: cat_lines([m[0] for m in MONTHS],
                            [("me", [m[2] for m in MONTHS], f"{MONTHS[-1][2]}% caught by me", False),
                             ("agent", [m[3] for m in MONTHS], f"{MONTHS[-1][3]}% caught by|the agent's runs", False),
                             ("reach", [m[4] for m in MONTHS], f"{MONTHS[-1][4]}% had already|reached me", True)],
                            sub=[f"{m[1]} entries" for m in MONTHS], pad_r=160, h=270,
                            aria="Share of each month's mistakes caught by me and by the agent's runs")),
        "agentcatch": split_bar(AGENT_CATCH, "Of 143 mistakes the agent's runs caught, 40 before they reached me, 61 after, 42 unclear"),
        "shift": both(lambda: cat_lines([p[0] for p in PERIODS],
                           [(k, v, f"{v[-1]}% {lab.lower() if k != 'code' else lab}", False) for k, lab, v in SHIFT],
                           ymax=60, ticks=(0, 20, 40, 60), sub=[f"{sum(p[1].values())} entries" for p in PERIODS],
                           pad_r=170, h=260, aria="Share of mistakes from my code, instructions and model judgment, by period")),
        "fixes": both(fix_units),
        "recent": both(recent),
        "vintage": hbars([(lab, back / n, f"{100*back/n:.0f}%", "bad", f"{back} of {n}") for lab, n, back in VINTAGE], 1.0),
        "status": split_bar(STATUS, "Status of all 301 entries: 53 fixed, 69 partly fixed, 157 open, 22 unclear"),
    }
    tpl = open(os.path.join(HERE, "article.template.html")).read()
    html = re.sub(r"\{\{fig:(\w+)\}\}", lambda m: figs[m.group(1)], tpl)
    left = re.findall(r"\{\{[^}]+\}\}", html)
    if left:
        sys.exit(f"unfilled placeholders: {left}")
    outp = os.path.join(HERE, "..", "mistake-log-analysis.html")
    open(outp, "w").write(html)
    print("wrote", os.path.normpath(outp), f"{len(html)/1024:.0f} KB")


if __name__ == "__main__":
    main()
