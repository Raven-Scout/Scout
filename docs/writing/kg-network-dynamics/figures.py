#!/usr/bin/env python3
"""Render the article's figures as inline SVG / HTML from the aggregate JSON.

    python3 figures.py DATADIR TEMPLATE OUT

Replaces every {{fig:NAME}} and {{n:NAME}} placeholder in TEMPLATE. Colours are CSS
custom properties defined in the page, so every chart follows the light/dark theme.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import sys

W, H = 680, 230
PAD_L, PAD_R, PAD_T, PAD_B = 46, 14, 14, 26
NARROW = False


def both(draw):
    """Draw a chart twice: at column width, and at phone width with its labels listed underneath.

    The page shows one of the two, so text never has to shrink below reading size."""
    global W, PAD_L, NARROW
    wide = draw()
    W, PAD_L, NARROW = 320, 34, True
    try:
        small = draw()
    finally:
        W, PAD_L, NARROW = 680, 46, False
    return f'<div class="on-wide">{wide}</div><div class="on-phone">{small}</div>'


def key_list(series):
    """The labels of a phone-width chart, in reading order, as text under it."""
    rows = "".join(f'<li class="{cls}">{lab.replace("|", " ")}</li>' for cls, lab in series if lab)
    return f'<ul class="keys">{rows}</ul>'


def fmt(v):
    if v >= 1000:
        return f"{v/1000:.0f}k" if v >= 10000 else f"{v/1000:.1f}k"
    if v < 1 and v != 0:
        return f"{v*100:.0f}%"
    return f"{v:.0f}" if v == int(v) else f"{v:.1f}"


def line_chart(series, d0, d1, ymax, label, ticks, events=(), pct=False, height=H, aria="", pad_r=PAD_R, ev_low=False):
    """series: list of (css_class, [(date, value)], label_text or None).

    A labelled series gets its label in the right margin, level with its last point, so
    give the chart a pad_r wide enough for the longest label."""
    h = height
    plot_h = h - PAD_T - PAD_B
    xr = W - (8 if NARROW else pad_r)
    dx = lambda d: PAD_L + (dt.date.fromisoformat(d) - d0).days / max(1, (d1 - d0).days) * (xr - PAD_L)
    y = lambda v: PAD_T + plot_h * (1 - v / ymax)
    out = [f'<svg class="chart" viewBox="0 0 {W} {h}" role="img" aria-label="{aria}">']
    for t in ticks:
        out.append(f'<line class="grid" x1="{PAD_L}" x2="{xr}" y1="{y(t):.1f}" y2="{y(t):.1f}"/>')
        txt = f"{t*100:.0f}%" if pct else fmt(t)
        out.append(f'<text class="ax" x="{PAD_L-6}" y="{y(t)+4:.1f}" text-anchor="end">{txt}</text>')
    m = dt.date(d0.year, d0.month, 1)
    while m <= d1:
        if m >= d0:
            x = dx(m.isoformat())
            out.append(f'<line class="tick" x1="{x:.1f}" x2="{x:.1f}" y1="{h-PAD_B}" y2="{h-PAD_B+4}"/>')
            if x + 24 < W:
                out.append(f'<text class="ax" x="{x+3:.1f}" y="{h-8}">{m.strftime("%b")}</text>')
        m = dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    for i, (d, txt) in enumerate(events):
        x = dx(d)
        out.append(f'<line class="ev" x1="{x:.1f}" x2="{x:.1f}" y1="{PAD_T}" y2="{h-PAD_B}"/>')
        if txt and NARROW and i and not ev_low:   # the first label fills the space to the left
            out.append(f'<text class="evt" x="{x+5:.1f}" y="{PAD_T+10}">{txt.replace("vault ", "")}</text>')
        elif txt:
            out.append(f'<text class="evt" x="{x-5:.1f}" y="{h-PAD_B-8 if ev_low else PAD_T+10}" text-anchor="end">{txt}</text>')
    ends = []
    for cls, pts, lab in series:
        path = " ".join(f"{'M' if i == 0 else 'L'}{dx(d):.1f},{y(v):.1f}" for i, (d, v) in enumerate(pts))
        out.append(f'<path class="ln {cls}" d="{path}"/>')
        d, v = pts[-1]
        out.append(f'<circle class="pt {cls}" cx="{dx(d):.1f}" cy="{y(v):.1f}" r="3"/>')
        if lab and not NARROW:
            ends.append([y(v) + 4, cls, lab])
    ends.sort()
    for i in range(1, len(ends)):                      # keep margin labels from colliding
        ends[i][0] = max(ends[i][0], ends[i - 1][0] + 15 * (1 + ends[i - 1][2].count("|")))
    over = (ends[-1][0] + 15 * ends[-1][2].count("|")) - (h - PAD_B) if ends else 0
    for yy, cls, lab in ends:
        yy -= max(0, over)
        for j, part in enumerate(lab.split("|")):
            out.append(f'<text class="lab {cls}{" sub2" if j else ""}" x="{xr+9}" y="{yy + 15*j:.1f}">{part}</text>')
    out.append(f'<line class="base" x1="{PAD_L}" x2="{xr}" y1="{h-PAD_B}" y2="{h-PAD_B}"/>')
    if label:
        out.append(f'<text class="ax" x="{PAD_L}" y="{PAD_T-2}">{label}</text>')
    out.append("</svg>")
    if NARROW:
        out.append(key_list((cls, lab) for cls, _, lab in series))
    return "\n".join(out)


def bars(rows, vmax, cls="one", unit=""):
    """rows: (label, value, value_text, small)."""
    out = ['<div class="bars">']
    for lab, v, vt, small in rows:
        w = 100 * v / vmax if vmax else 0
        sm = f"<small>{small}</small>" if small else ""
        out.append(f'<div class="bar-row"><div class="lab">{lab}</div><div class="track plain">'
                   f'<div class="bseg {cls}" style="width:{w:.2f}%"></div></div>'
                   f'<div class="val">{vt}{sm}</div></div>')
    out.append("</div>")
    return "\n".join(out)


def bars_kind(rows, vmax):
    """rows: (label, value, value_text, css_class)."""
    out = ['<div class="bars">']
    for lab, v, vt, cls in rows:
        out.append(f'<div class="bar-row"><div class="lab">{lab}</div><div class="track plain">'
                   f'<div class="bseg {cls}" style="width:{100*v/vmax:.2f}%"></div></div>'
                   f'<div class="val">{vt}</div></div>')
    out.append("</div>")
    return "\n".join(out)


def net(panel, rs=1.0, aria=""):
    """Draw one laid-out graph. Links are grouped by what they join so the page can hide a
    group: e0 world-world, e1 agent-agent, e2 between the two, e3 touching an index."""
    w, h = panel["w"], panel["h"]
    nodes, edges = panel["nodes"], panel["edges"]
    out = [f'<svg class="net" viewBox="0 0 {w} {h}" role="img" aria-label="{aria}">']
    for cat in (3, 2, 1, 0):
        d = "".join(f'M{nodes[a][0]} {nodes[a][1]}L{nodes[b][0]} {nodes[b][1]}' for a, b, c in edges if c == cat)
        if d:
            out.append(f'<path class="e e{cat}" d="{d}"/>')
    for kind in (2, 1, 0):
        pts = sorted((n for n in nodes if n[2] == kind), key=lambda n: n[3])
        out.append(f'<g class="n n{kind}">' + "".join(
            f'<circle cx="{x}" cy="{y}" r="{rs*min(15, 1.7 + 0.6*math.sqrt(k)):.1f}"/>' for x, y, _, k in pts) + "</g>")
    out.append("</svg>")
    return "\n".join(out)


def xy_chart(series, xmax, xticks, aria=""):
    """series: (css_class, [(x, y)], label). x and y are shares, y from 0 to 1."""
    h, pad_r = 250, 168
    xr = W - (22 if NARROW else pad_r)
    px = lambda v: PAD_L + v / xmax * (xr - PAD_L)
    py = lambda v: PAD_T + (h - PAD_T - PAD_B) * (1 - v)
    out = [f'<svg class="chart" viewBox="0 0 {W} {h}" role="img" aria-label="{aria}">']
    for t in (0, 0.25, 0.5, 0.75, 1.0):
        out.append(f'<line class="grid" x1="{PAD_L}" x2="{xr}" y1="{py(t):.1f}" y2="{py(t):.1f}"/>')
        out.append(f'<text class="ax" x="{PAD_L-6}" y="{py(t)+4:.1f}" text-anchor="end">{100*t:.0f}%</text>')
    for t, txt in xticks:
        out.append(f'<line class="tick" x1="{px(t):.1f}" x2="{px(t):.1f}" y1="{h-PAD_B}" y2="{h-PAD_B+4}"/>')
        out.append(f'<text class="ax" x="{px(t):.1f}" y="{h-8}" text-anchor="middle">{txt.split()[0] if NARROW else txt}</text>')
    for cls, pts, lab in series:
        out.append(f'<path class="ln {cls}" d="' + " ".join(
            f"{'M' if i == 0 else 'L'}{px(a):.1f},{py(b):.1f}" for i, (a, b) in enumerate(pts)) + '"/>')
        for a, b in pts:
            out.append(f'<circle class="pt {cls}" cx="{px(a):.1f}" cy="{py(b):.1f}" r="3.2"/>')
        a, b = pts[-1]
        for j, part in enumerate([] if NARROW else lab.split("|")):
            out.append(f'<text class="lab {cls}{" sub2" if j else ""}" x="{xr+9}" y="{py(b)+4+15*j:.1f}">{part}</text>')
    out.append(f'<line class="base" x1="{PAD_L}" x2="{xr}" y1="{h-PAD_B}" y2="{h-PAD_B}"/>')
    out.append("</svg>")
    if NARROW:
        out.append(key_list((cls, lab) for cls, _, lab in series))
    return "\n".join(out)


def flow(mix, aria=""):
    p = lambda k: 100 * mix[k]
    w = lambda k: max(1.5, 0.6 * p(k))
    f = lambda k: f"{p(k):.0f}%" if p(k) >= 10 else f"{p(k):.1f}%"
    other = 100 - sum(p(k) for k in ("world>world", "self>world", "self>self", "world>self"))
    if NARROW:
        return f'''<svg class="chart diagram" viewBox="0 0 320 440" role="img" aria-label="{aria}">
<path class="arc a" style="stroke-width:{w("self>self"):.1f}" d="M110,88 C110,28 210,28 210,88"/>
<path class="arc b" style="stroke-width:{w("world>world"):.1f}" d="M110,312 C110,392 210,392 210,312"/>
<path class="arc a" style="stroke-width:{w("self>world"):.1f}" d="M78,160 L78,228"/><path class="head a" d="M64,226 L78,248 L92,226 Z"/>
<path class="arc b" style="stroke-width:{w("world>self"):.1f}" d="M216,250 L216,172"/><path class="head b" d="M210,172 L216,160 L222,172 Z"/>
<rect class="box a" x="40" y="86" width="240" height="72" rx="12"/>
<rect class="box b" x="40" y="250" width="240" height="72" rx="12"/>
<text class="dg big" x="160" y="118" text-anchor="middle">The agent's own notes</text>
<text class="dg" x="160" y="138" text-anchor="middle">logs, queues, audits</text>
<text class="dg big" x="160" y="282" text-anchor="middle">Notes about my world</text>
<text class="dg" x="160" y="302" text-anchor="middle">projects, people, topics, sources</text>
<text class="dg num a" x="160" y="22" text-anchor="middle">{f("self>self")} stay among themselves</text>
<text class="dg num b" x="160" y="402" text-anchor="middle">{f("world>world")} stay within my world</text>
<text class="dg num a" x="98" y="200">{f("self>world")} cite the</text><text class="dg num a" x="98" y="217">knowledge</text>
<text class="dg num b" x="230" y="200">{f("world>self")}</text><text class="dg num b" x="230" y="217">cite back</text>
<text class="dg" x="160" y="426" text-anchor="middle">The other {other:.0f}% touch an index or an archive.</text>
</svg>'''
    return f'''<svg class="chart diagram" viewBox="0 0 680 290" role="img" aria-label="{aria}">
<path class="arc a" style="stroke-width:{w("self>self"):.1f}" d="M96,120 C96,36 214,36 214,120"/>
<path class="arc b" style="stroke-width:{w("world>world"):.1f}" d="M452,120 C452,20 598,20 598,120"/>
<path class="arc a" style="stroke-width:{w("self>world"):.1f}" d="M250,150 L402,150"/><path class="head a" d="M400,136 L424,150 L400,164 Z"/>
<path class="arc b" style="stroke-width:{w("world>self"):.1f}" d="M424,196 L262,196"/><path class="head b" d="M262,190 L250,196 L262,202 Z"/>
<rect class="box a" x="60" y="118" width="190" height="104" rx="12"/>
<rect class="box b" x="424" y="118" width="210" height="104" rx="12"/>
<text class="dg big" x="155" y="164" text-anchor="middle">The agent's own notes</text>
<text class="dg" x="155" y="186" text-anchor="middle">logs, queues, audits</text>
<text class="dg big" x="529" y="164" text-anchor="middle">Notes about my world</text>
<text class="dg" x="529" y="186" text-anchor="middle">projects, people, topics, sources</text>
<text class="dg num a" x="155" y="34" text-anchor="middle">{f("self>self")} stay among themselves</text>
<text class="dg num b" x="525" y="14" text-anchor="middle">{f("world>world")} stay within my world</text>
<text class="dg num a" x="328" y="134" text-anchor="middle">{f("self>world")} cite the knowledge</text>
<text class="dg num b" x="337" y="216" text-anchor="middle">{f("world>self")} cite back</text>
<text class="dg" x="340" y="278" text-anchor="middle">Share of all {mix["_E"]:,} links. The other {other:.0f}% touch an index or an archived copy.</text>
</svg>'''


def main():
    data, tpl, outp = sys.argv[1:4]
    p = json.load(open(os.path.join(data, "public.json")))
    x = json.load(open(os.path.join(data, "public_extra.json")))
    q = json.load(open(os.path.join(data, "public_deep.json")))
    lay = json.load(open(os.path.join(data, "public_layout.json")))
    s = p["series"]
    ds, qf = q["series"], q["final"]
    d0 = dt.date.fromisoformat(s[0]["date"])
    d1 = dt.date.fromisoformat(s[-1]["date"])
    ev_restr = ("2026-10-04", "vault split into layers")
    ev_drop = ("2026-07-28", "29 scans imported")
    figs, nums = {}, {}
    pc = lambda v: f"{100*v:.0f}%"
    nice = lambda d: dt.date.fromisoformat(d).strftime("%-d %B")

    # the graph itself
    days = sorted(lay)
    figs["net"] = net(lay[days[-1]], aria="The link graph on 31 December: every note as a dot, coloured by kind")
    panels = []
    for d in days[:-1]:
        n_notes, n_links = len(lay[d]["nodes"]), len(lay[d]["edges"])
        panels.append(f'<div class="panel">{net(lay[d], rs=2.6, aria=f"The link graph on {nice(d)}")}'
                      f'<p><b>{nice(d)}</b><br>{n_notes:,} notes · {n_links:,} linked pairs</p></div>')
    figs["netpanels"] = '<div class="panels">' + "".join(panels) + "</div>"

    # preferential attachment
    t = p["pref_attachment"]["table"]
    labs = {(0, 0): "0", (1, 1): "1", (2, 3): "2–3", (4, 7): "4–7", (8, 15): "8–15", (16, 31): "16–31",
            (32, 63): "32–63", (64, 127): "64–127", (128, 255): "128–255", (256, 10**9): "256+"}
    rows = [(f'{labs[(r["k_lo"], r["k_hi"])]} links in', r["mean_gain"], f'+{r["mean_gain"]:.1f}', None) for r in t]
    figs["pa"] = bars(rows, max(r[1] for r in rows), "agent")
    alphas = sorted(w["alpha"] for w in p["pref_attachment"]["windows"] if w["alpha"] is not None)
    nums["alpha_med"] = f"{alphas[len(alphas)//2]:.1f}"
    nums["alpha_lo"] = f"{alphas[0]:.1f}"
    nums["alpha_hi"] = f"{alphas[-1]:.1f}"
    nums["alpha_n"] = str(len(alphas))

    # robustness
    rb = qf["robustness"]
    g0 = s[-1]["giant_frac"]
    fr = ("0.01", "0.05", "0.1", "0.2")
    figs["robust"] = both(lambda: xy_chart(
        [("c", [(0, g0)] + [(float(f), rb["random"][f]) for f in fr], f'{pc(rb["random"]["0.2"])} left together|removing notes at random'),
         ("b", [(0, g0)] + [(float(f), rb["targeted"][f]) for f in fr], f'{pc(rb["targeted"]["0.2"])} left together|removing the biggest first')],
        0.2, [(0, "none removed"), (0.05, "5%"), (0.1, "10%"), (0.2, "20% of notes removed")],
        aria="Share of remaining notes in one component as notes are removed"))

    # centrality by kind of note
    world = {"work projects", "people", "owner's personal life", "topics and sources", "ontology entities"}
    selfk = ("agent bookkeeping", "the agent itself (its project notes)")
    cls = lambda r: "me" if r in world else "agent" if r in selfk else "unclear"
    short = {"agent bookkeeping": "an agent log or queue", "the agent itself (its project notes)": "the agent's own project",
             "work projects": "a work project", "people": "the people index", "owner's personal life": "my own note",
             "topics and sources": "a topic or source", "ontology entities": "an entity note",
             "other index / reference": "an index", "archived copy": "an archived copy"}
    tb = qf["top_betweenness"]
    figs["between"] = bars_kind([(f'{i+1}. {short[r]}', v, pc(v), cls(r)) for i, (r, v) in enumerate(tb)], tb[0][1])
    figs["flow"] = both(lambda: flow({**ds[-1]["edge_mix"], "_E": s[-1]["E"]},
                                     "Which way links run between the agent's notes and the knowledge"))
    nums["world_n"] = f'{ds[-1]["world_only"]["n"]:,}'
    nums["seam_side"] = str(qf["seam"]["small_side"])
    nums["seam_new"] = str(qf["seam"]["small_side_created_last_14d"])
    nums["seam_cut"] = f'{qf["seam"]["cut_edges"]:,}'

    # the freeze
    figs["survival"] = both(lambda: line_chart_offset(p["survival"], d0, d1))
    ren = [("April", 7), ("May", 4), ("June", 14), ("July", 0), ("August", 0), ("September", 0), ("October", 155), ("November", 86), ("December", 2)]
    figs["renames"] = bars([(m, v, str(v), None) for m, v in ren], 155, "agent")

    # churn by run type
    bk = p["by_kind"]
    order = [("research", "Research runs"), ("consolidation", "Consolidation runs"), ("briefing", "Morning briefings"),
             ("dreaming", "Evening review (“dreaming”)"), ("scout:", "Sessions I directed"), ("work", "Work sessions I directed")]
    rows = []
    for k, lab in order:
        v = bk[k]
        rows.append((lab, v["links_removed"] / v["links_added"], f'{100*v["links_removed"]/v["links_added"]:.0f}',
                     f'{v["links_added"]:,} added'))
    figs["churn"] = bars(rows, 1.0, "agent")
    sched = ["consolidation", "research", "dreaming", "briefing", "weekend", "other-scheduled"]
    inter = ["scout:", "work"]
    tot = lambda ks, f: sum(bk[k][f] for k in ks if k in bk)
    allc = sum(v["commits"] for v in bk.values())
    nums["inter_commit_share"] = pc(tot(inter, "commits") / allc)
    nums["inter_add_share"] = pc(tot(inter, "links_added") / sum(v["links_added"] for v in bk.values()))
    nums["inter_rem_share"] = pc(tot(inter, "links_removed") / sum(v["links_removed"] for v in bk.values()))
    nums["sched_commits"] = f'{tot(sched,"commits"):,}'

    # hygiene
    figs["hygiene"] = both(lambda: line_chart(
        [("a", [(m["date"], m["dangling_rate"]) for m in s], f'{100*s[-1]["dangling_rate"]:.1f}% of links|point at nothing'),
         ("b", [(m["date"], m["orphan_frac"]) for m in s], f'{100*s[-1]["orphan_frac"]:.1f}% of notes|have no link in')],
        d0, d1, 0.25, "", [0, 0.05, 0.10, 0.15, 0.20, 0.25], [ev_drop, ev_restr], pct=True, pad_r=150,
        aria="Dangling links and notes with no inbound link"))
    ab = q["absorption"]["all"]
    n_ab = ab["unlinked_with_28d_followup"]
    later = n_ab - ab["linked_within_28d"] - ab["never_linked"]
    rows = [("within a week", ab["linked_within_7d"]), ("in 8 to 28 days", ab["linked_within_28d"] - ab["linked_within_7d"]),
            ("later than that", later), ("never", ab["never_linked"])]
    figs["absorb"] = bars([(lab, v / n_ab, f"{v} notes", pc(v / n_ab)) for lab, v in rows], 0.5, "agent")
    nums["born"] = f'{ab["born"]:,}'
    nums["born_linked_pct"] = pc(ab["linked_same_day"] / ab["born"])

    lw = q["linked_by_writer_since_25nov"]
    rows = []
    for k, lab in (("note runs", "Consolidation, evening and morning runs"), ("research runs", "Research runs"),
                   ("sessions and merges", "Sessions I directed, and merges")):
        b, sd = lw[k]["born"], lw[k]["linked_same_day"]
        rows.append((lab, sd / b, pc(sd / b), f"{sd} of {b} notes"))
    figs["linkedby"] = bars(rows, 1.0, "agent")

    # typed layer
    on = x["ontology"]
    figs["ont"] = both(lambda: line_chart(
        [("c", [(m["date"], m["N"]) for m in s], f'{s[-1]["N"]:,} notes in all'),
         ("b", [(o["date"], o["typed_edges"]) for o in on], f'{on[-1]["typed_edges"]:,} typed relationships'),
         ("a", [(o["date"], o["entities"]) for o in on], f'{on[-1]["entities"]:,} typed notes')],
        d0, d1, 2000, "", [0, 500, 1000, 1500, 2000], [ev_restr], pad_r=180, aria="All notes against notes in the typed layer"))

    html = open(tpl).read()
    html = re.sub(r"\{\{fig:(\w+)\}\}", lambda m: figs[m.group(1)], html)
    html = re.sub(r"\{\{n:(\w+)\}\}", lambda m: nums[m.group(1)], html)
    left = re.findall(r"\{\{[^}]+\}\}", html)
    if left:
        sys.exit(f"unfilled placeholders: {left}")
    open(outp, "w").write(html)
    print("wrote", outp, f"{len(html)/1024:.0f} KB", nums)


def line_chart_offset(sv, d0, d1):
    lo = 0.6
    pts_a = [(w["start"], (w["edge_survival"] - lo) / (1 - lo)) for w in sv]
    pts_b = [(w["start"], (w["node_survival"] - lo) / (1 - lo)) for w in sv]
    svg = line_chart([("a", pts_a, "links still there|four weeks later"), ("b", pts_b, "notes still at|the same path")],
                     d0, d1, 1.0, "", [0, 0.25, 0.5, 0.75, 1.0],
                     [("2026-06-16", "last move"), ("2026-10-10", "moves allowed")], pct=True, pad_r=140, ev_low=True,
                     aria="Four-week survival of links and notes")
    # relabel the y axis to the true range (60%..100%)
    for frac, true in [(0, 60), (0.25, 70), (0.5, 80), (0.75, 90), (1.0, 100)]:
        svg = svg.replace(f'>{frac*100:.0f}%</text>', f'>{true}%</text>', 1)
    return svg


if __name__ == "__main__":
    main()
