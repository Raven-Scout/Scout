#!/usr/bin/env python3
"""Build the mistake-log article from its template and the published aggregate numbers.

    python3 build.py

Reads article.template.html beside this file and writes ../mistake-log-analysis.html.
Every number below is an aggregate already stated in the article. The classified log itself
holds names of colleagues and clients, so it isn't published. The per-period cause counts
are the only derived numbers: they are the unique integers that reproduce the published
totals per cause and the published, rounded shares per period.
"""
from __future__ import annotations

import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
W = 680

CAUSES = [  # key, label, total entries
    ("ins", "Instructions", 107),
    ("code", "My own code", 65),
    ("judg", "Model judgment", 64),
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
    ("October–November", {"ins": 15, "judg": 4, "code": 26, "abs": 4, "ta": 10}),
]
MONTHS = [  # month, entries, % caught by me, % caught by the agent's runs, % reached me (where published)
    ("Apr", 57, 91, 2, 98), ("May", 24, 92, 8, None), ("Jun", 27, 85, 11, 89), ("Jul", 5, 60, 40, None),
    ("Aug", 61, 23, 66, 70), ("Sep", 64, 16, 78, None), ("Oct", 46, 11, 83, 35), ("Nov", 13, 69, 31, 77),
]
FIXES = [("A rule", 35, 11), ("Code", 51, 15), ("Both", 23, 13)]
VINTAGE = [("April–May", 16, 10), ("June–July", 14, 4), ("August–September", 34, 12), ("October–November", 45, 13)]
SHIFT = [  # cause share (%) by period
    ("code", "My own code", [10, 12, 22, 44]),
    ("ins", "Instructions", [53, 47, 27, 25]),
    ("judg", "Model judgment", [27, 28, 23, 7]),
]
SILENT = [  # days unnoticed
    ("The evening self-review lane produced nothing", 64, "Its heartbeat kept updating"),
    ("A made-up purchase sat on my daily list", 51, "Model judgment, carried forward daily"),
    ("Logging of every connector call was off", 17, "One environment variable dropped"),
    ("Every scheduled run failed on an expired login", 3, "21 runs, no alert"),
    ("A stale git lock blocked every commit", 3, "Runs reported work that wasn't saved"),
]
SPREAD = [("abs", "Reasoning from absence", 54), ("judg", "Model judgment", 50),
          ("all", "All entries", 36), ("code", "My own code", 22)]
STATUS = [("Fixed", 54, "good"), ("Partly fixed", 67, "mid"), ("Open", 154, "bad"), ("Unclear", 22, "na")]
AGENT_CATCH = [("before it reached me", 40, "good"), ("after it had reached me", 60, "bad"), ("the entry doesn't say", 40, "na")]


def unit_periods():
    """297 squares, one per entry, in a column per period, coloured by root cause."""
    per_row, s, gap = 9, 13, 3
    col_w = per_row * (s + gap)
    space = (W - 4 * col_w) / 3
    rows_max = max(math.ceil(sum(p.values()) / per_row) for _, p in PERIODS)
    top = 8
    base = top + rows_max * (s + gap)
    h = base + 52
    out = [f'<svg class="chart units" viewBox="0 0 {W} {h}" role="img" aria-label="All 297 logged mistakes, one square each, '
           'grouped by the period they were caught and coloured by root cause">']
    order = ["ins", "judg", "code", "abs", "ta", "none"]
    for i, (lab, p) in enumerate(PERIODS):
        x0 = i * (col_w + space)
        seq = [k for k in order for _ in range(p.get(k, 0))]
        for j, k in enumerate(seq):
            r, c = divmod(j, per_row)
            out.append(f'<rect class="u c-{k}" x="{x0 + c*(s+gap):.1f}" y="{base - (r+1)*(s+gap):.1f}" width="{s}" height="{s}" rx="2.5"/>')
        out.append(f'<text class="ax strong" x="{x0:.1f}" y="{base + 20}">{lab}</text>')
        out.append(f'<text class="ax" x="{x0:.1f}" y="{base + 38}">{len(seq)} entries</text>')
    out.append("</svg>")
    return "\n".join(out)


def cause_bars():
    out = ['<div class="bars">']
    for k, lab, n in CAUSES:
        out.append(f'<div class="bar-row"><div class="lab">{lab}</div><div class="track"><div class="bseg c-{k}" '
                   f'style="width:{100*n/107:.1f}%"></div></div><div class="val">{100*n/297:.0f}%<small>{n} entries</small></div></div>')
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


def cat_lines(xlabels, series, ymax=100, ticks=(0, 25, 50, 75, 100), pad_r=150, h=250, sub=None, aria=""):
    """Line chart over categories. series: (css class, [value or None], label 'line1|line2', dashed)."""
    pl, pt, pb = 40, 14, 44 if sub else 28
    xr = W - pad_r
    n = len(xlabels)
    px = lambda i: pl + 10 + i * (xr - pl - 20) / (n - 1)
    py = lambda v: pt + (h - pt - pb) * (1 - v / ymax)
    out = [f'<svg class="chart" viewBox="0 0 {W} {h}" role="img" aria-label="{aria}">']
    for t in ticks:
        out.append(f'<line class="grid" x1="{pl}" x2="{xr}" y1="{py(t):.1f}" y2="{py(t):.1f}"/>')
        out.append(f'<text class="ax" x="{pl-6}" y="{py(t)+4:.1f}" text-anchor="end">{t}%</text>')
    for i, lab in enumerate(xlabels):
        out.append(f'<text class="ax" x="{px(i):.1f}" y="{h-pb+18}" text-anchor="middle">{lab}</text>')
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
    for y, cls, lab in ends:
        for j, part in enumerate(lab.split("|")):
            out.append(f'<text class="lab {cls}{" sub2" if j else ""}" x="{xr+12}" y="{y + 15*j:.1f}">{part}</text>')
    out.append(f'<line class="base" x1="{pl}" x2="{xr}" y1="{py(0):.1f}" y2="{py(0):.1f}"/>')
    out.append("</svg>")
    return "\n".join(out)


def fix_units():
    """One square per shipped fix, in a block per kind of fix. Filled = the failure came back."""
    s, gap, per_row, lx = 15, 3, 24, 150
    blocks, y = [], 4
    for lab, n, back in FIXES:
        blocks.append((y, lab, n, back))
        y += math.ceil(n / per_row) * (s + gap) + 20
    h = y
    out = [f'<svg class="chart units" viewBox="0 0 {W} {h}" role="img" aria-label="109 shipped fixes, one square each; '
           'filled squares are fixes the failure came back after">']
    for y0, lab, n, back in blocks:
        out.append(f'<text class="ax strong" x="0" y="{y0 + 12}">{lab}</text>')
        out.append(f'<text class="ax" x="0" y="{y0 + 29}">{back} of {n} came back</text>')
        for j in range(n):
            r, c = divmod(j, per_row)
            cls = "back" if j < back else "held"
            out.append(f'<rect class="u {cls}" x="{lx + c*(s+gap)}" y="{y0 + r*(s+gap)}" width="{s}" height="{s}" rx="3"/>')
        out.append(f'<text class="lab bad" x="{lx + per_row*(s+gap) + 10}" y="{y0 + 13}">{100*back/n:.0f}%</text>')
    out.append("</svg>")
    return "\n".join(out)


def split_bar(parts, aria):
    tot = sum(n for _, n, _ in parts)
    segs = "".join(f'<div class="sseg {c}" style="flex:{n}"><b>{n}</b><span>{lab}</span></div>' for lab, n, c in parts)
    return f'<div class="split" role="img" aria-label="{aria}">{segs}</div><p class="split-total">{tot} entries in all</p>'


def main():
    figs = {
        "units": unit_periods(),
        "causes": cause_bars(),
        "silent": hbars([(f'{lab}<small class="note">{note}</small>', d, f"{d} days", "bad", None) for lab, d, note in SILENT], 64),
        "spread": hbars([(lab, v, f"{v}%", f"c-{k}" if k != "all" else "neutral", None) for k, lab, v in SPREAD], 60),
        "caught": cat_lines([m[0] for m in MONTHS],
                            [("me", [m[2] for m in MONTHS], f"{MONTHS[-1][2]}% caught by me", False),
                             ("agent", [m[3] for m in MONTHS], f"{MONTHS[-1][3]}% caught by|the agent's runs", False),
                             ("reach", [m[4] for m in MONTHS], f"{MONTHS[-1][4]}% had already|reached me", True)],
                            sub=[f"{m[1]} entries" for m in MONTHS], pad_r=160, h=270,
                            aria="Share of each month's mistakes caught by me and by the agent's runs"),
        "agentcatch": split_bar(AGENT_CATCH, "Of 140 mistakes the agent's runs caught, 40 before they reached me, 60 after, 40 unclear"),
        "shift": cat_lines([p[0] for p in PERIODS],
                           [(k, v, f"{v[-1]}% {lab.lower() if k != 'code' else lab}", False) for k, lab, v in SHIFT],
                           ymax=60, ticks=(0, 20, 40, 60), sub=[f"{sum(p[1].values())} entries" for p in PERIODS],
                           pad_r=170, h=260, aria="Share of mistakes from my code, instructions and model judgment, by period"),
        "fixes": fix_units(),
        "vintage": hbars([(lab, back / n, f"{100*back/n:.0f}%", "bad", f"{back} of {n}") for lab, n, back in VINTAGE], 1.0),
        "status": split_bar(STATUS, "Status of all 297 entries: 54 fixed, 67 partly fixed, 154 open, 22 unclear"),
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
