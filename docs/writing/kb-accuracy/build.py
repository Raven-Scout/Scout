#!/usr/bin/env python3
"""Build the knowledge-base accuracy article from its template and the study's aggregate numbers.

    python3 build.py

Reads article.template.html beside this file and writes ../knowledge-base-accuracy.html.
Every number below is an aggregate from the study. The sampled claims and the verdicts quote
colleagues, clients and private messages, so they aren't published.
"""
from __future__ import annotations

import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# Verdicts per last-edited age band: fully right, partly right, wrong, can't verify, not checkable.
BANDS = [
    ("Last week", {"right": 46, "partly": 1, "wrong": 0, "cant": 4, "nc": 9}),
    ("1–4 weeks", {"right": 39, "partly": 7, "wrong": 0, "cant": 5, "nc": 9}),
    ("1–3 months", {"right": 38, "partly": 11, "wrong": 0, "cant": 7, "nc": 4}),
    ("Older", {"right": 30, "partly": 10, "wrong": 0, "cant": 7, "nc": 13}),
]
STALE = [0, 0, 4, 5]           # verified claims out of date today, per band
FRAME_SHARE = [12, 46, 27, 15]  # % of all 7,834 claims in each band
ERRORS = [  # what was wrong in the 29 partly right claims
    ("Has a detail with no source found", 11),
    ("Said it more strongly than the source", 7),
    ("Wrong person, place or title", 4),
    ("Wrong date or time", 4),
    ("Wrong number", 2),
    ("Said something was missing when it wasn't", 1),
]
KINDS = [  # label, verified, fully right
    ("Numbers", 32, 30), ("Public facts", 37, 31), ("Events", 56, 45),
    ("Current status", 14, 10), ("Who did or said what", 19, 13),
]
WRITERS = [  # by the session that FIRST wrote the claim, not git blame: label, small note, verified, fully right
    ("Interactive working sessions", "me at the keyboard, with the agent", 50, 46),
    ("Overnight research runs", "public papers and products", 29, 25),
    ("Daytime update runs", "the five weekday runs", 37, 31),
    ("Interactive edits and rebuilds", "includes bulk restructuring", 44, 36),
    ("Evening review runs", "tidy and consolidate the notes", 16, 11),
]
CITES = [  # label, checkable, couldn't verify, verified, fully right
    ("Cites its source", 75, 3, 72, 59),
    ("No citation", 130, 20, 110, 94),
]
LASTV = [  # label, checkable, couldn't verify, verified, fully right
    ("Checked in the last two weeks", 62, 5, 57, 51),
    ("No date", 96, 8, 88, 73),
    ("Checked longer ago", 47, 10, 37, 29),
]
VERDICT_ORDER = ["right", "partly", "wrong", "cant", "nc"]


def units(narrow=False):
    """240 squares, one per claim, a column per age band, coloured by verdict."""
    W, per_row, s, gap = (320, 6, 9, 2.4) if narrow else (680, 6, 16, 4)
    col_w = per_row * (s + gap)
    space = (W - 4 * col_w) / 3
    rows_max = math.ceil(60 / per_row)
    top = 6
    base = top + rows_max * (s + gap)
    h = base + 54
    out = [f'<svg class="chart units" viewBox="0 0 {W} {h}" role="img" aria-label="240 sampled claims, one square each, '
           'in a column per age band, coloured by verdict">']
    for i, (lab, v) in enumerate(BANDS):
        x0 = i * (col_w + space)
        seq = [k for k in VERDICT_ORDER for _ in range(v[k])]
        for j, k in enumerate(seq):
            r, c = divmod(j, per_row)
            out.append(f'<rect class="u v-{k}" x="{x0 + c*(s+gap):.1f}" y="{base - (r+1)*(s+gap):.1f}" '
                       f'width="{s}" height="{s}" rx="{2 if narrow else 3}"/>')
        ver = v["right"] + v["partly"] + v["wrong"]
        out.append(f'<text class="ax strong" x="{x0:.1f}" y="{base + 20}">{lab}</text>')
        note = f'{100*v["right"]/ver:.0f}%{" right" if narrow else f" of {ver} fully right"}'
        out.append(f'<text class="ax" x="{x0:.1f}" y="{base + 38}">{note}</text>')
    out.append("</svg>")
    return "\n".join(out)


def age_bars():
    """Per band: one bar split into fully right / partly / wrong, as a share of verified claims."""
    out = ['<div class="stack">']
    for (lab, v), stale, share in zip(BANDS, STALE, FRAME_SHARE):
        ver = v["right"] + v["partly"] + v["wrong"]
        segs = "".join(f'<div class="sg v-{k}" style="flex:{v[k]}" title="{v[k]} {k}"></div>'
                       for k in ("right", "partly", "wrong") if v[k])
        note = f"{stale} now out of date" if stale else "none out of date"
        out.append(f'<div class="srow"><div class="lab">{lab}<small>{share}% of all claims</small></div>'
                   f'<div class="strack">{segs}</div><div class="val">{100*v["right"]/ver:.0f}%'
                   f'<small>{note}</small></div></div>')
    out.append("</div>")
    return "\n".join(out)


def hbars(rows, vmax=100):
    """rows: (label, value, value_text, css class, small under value, note under label)."""
    out = ['<div class="bars">']
    for lab, v, vt, cls, small, note in rows:
        sm = f"<small>{small}</small>" if small else ""
        nt = f'<small class="note">{note}</small>' if note else ""
        out.append(f'<div class="bar-row"><div class="lab">{lab}{nt}</div><div class="track"><div class="bseg {cls}" '
                   f'style="width:{100*v/vmax:.1f}%"></div></div><div class="val">{vt}{sm}</div></div>')
    out.append("</div>")
    return "\n".join(out)


def pct(a, b):
    return 100 * a / b


def main():
    figs = {
        "units": f'<div class="on-wide">{units()}</div><div class="on-phone">{units(narrow=True)}</div>',
        "age": age_bars(),
        "errors": hbars([(lab, n, str(n), "v-partly", None, None) for lab, n in ERRORS], 11),
        "kinds": hbars([(lab, pct(r, v), f"{pct(r, v):.0f}%", "v-right", f"{r} of {v}", None) for lab, v, r in KINDS]),
        "writers": hbars([(lab, pct(r, v), f"{pct(r, v):.0f}%", "v-right",
                           f"{r} of {v}", note) for lab, note, v, r in WRITERS]),
        "cite_check": hbars([(lab, pct(c, k), f"{pct(c, k):.0f}%", "v-cant", f"{c} of {k}", None)
                             for lab, k, c, _v, _r in CITES], 25),
        "cite_right": hbars([(lab, pct(r, v), f"{pct(r, v):.0f}%", "v-right", f"{r} of {v}", None)
                             for lab, _k, _c, v, r in CITES]),
        "lastv": hbars([(lab, pct(r, v), f"{pct(r, v):.0f}%", "v-right", f"{r} of {v}",
                         f"{pct(c, k):.0f}% couldn't be verified") for lab, k, c, v, r in LASTV]),
    }
    tpl = open(os.path.join(HERE, "article.template.html")).read()
    html = re.sub(r"\{\{fig:(\w+)\}\}", lambda m: figs[m.group(1)], tpl)
    left = re.findall(r"\{\{[^}]+\}\}", html)
    if left:
        sys.exit(f"unfilled placeholders: {left}")
    outp = os.path.join(HERE, "..", "knowledge-base-accuracy.html")
    open(outp, "w").write(html)
    print("wrote", os.path.normpath(outp), f"{len(html)/1024:.0f} KB")


if __name__ == "__main__":
    main()
