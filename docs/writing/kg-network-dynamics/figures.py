#!/usr/bin/env python3
"""Render the article's figures as inline SVG / HTML from the aggregate JSON.

    python3 figures.py DATADIR TEMPLATE OUT

Replaces every {{fig:NAME}} and {{n:NAME}} placeholder in TEMPLATE. Colours are CSS
custom properties defined in the page, so every chart follows the light/dark theme.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import math
import os
import re
import sys

W, H = 680, 230
PAD_L, PAD_R, PAD_T, PAD_B = 46, 14, 14, 26


def d2x(d, d0, d1):
    t = (dt.date.fromisoformat(d) - d0).days / max(1, (d1 - d0).days)
    return PAD_L + t * (W - PAD_L - PAD_R)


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
    xr = W - pad_r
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
            out.append(f'<text class="ax" x="{x+3:.1f}" y="{h-8}">{m.strftime("%b")}</text>')
        m = dt.date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    for d, txt in events:
        x = dx(d)
        out.append(f'<line class="ev" x1="{x:.1f}" x2="{x:.1f}" y1="{PAD_T}" y2="{h-PAD_B}"/>')
        if txt:
            out.append(f'<text class="evt" x="{x-5:.1f}" y="{h-PAD_B-8 if ev_low else PAD_T+10}" text-anchor="end">{txt}</text>')
    ends = []
    for cls, pts, lab in series:
        path = " ".join(f"{'M' if i == 0 else 'L'}{dx(d):.1f},{y(v):.1f}" for i, (d, v) in enumerate(pts))
        out.append(f'<path class="ln {cls}" d="{path}"/>')
        d, v = pts[-1]
        out.append(f'<circle class="pt {cls}" cx="{dx(d):.1f}" cy="{y(v):.1f}" r="3"/>')
        if lab:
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


def stacked(rows, keys):  # unused by the current article, kept for reuse
    """rows: (label, {key: share}, value_text); keys: [(key, css_class)]."""
    out = ['<div class="bars">']
    for lab, parts, vt in rows:
        segs = "".join(f'<div class="bseg {c}" style="width:{100*parts.get(k,0):.2f}%" title="{k}: {100*parts.get(k,0):.0f}%"></div>'
                       for k, c in keys if parts.get(k, 0) > 0)
        out.append(f'<div class="bar-row"><div class="lab">{lab}</div><div class="track">{segs}</div>'
                   f'<div class="val">{vt}</div></div>')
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


def net(panel, rs=1.0, aria="", label_stray=True):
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
    if panel["stray"] and label_stray:
        xs = max(n[0] for n in nodes if n[1] > h - 46)
        out.append(f'<text class="ax" x="{xs+16}" y="{h-25}" style="font-size:15px">{panel["stray"]} notes linked to nothing in the main component</text>')
    out.append("</svg>")
    return "\n".join(out)


def xy_chart(series, xmax, xticks, aria=""):
    """series: (css_class, [(x, y)], label). x and y are shares, y from 0 to 1."""
    h, pad_r = 250, 150
    xr = W - pad_r
    px = lambda v: PAD_L + v / xmax * (xr - PAD_L)
    py = lambda v: PAD_T + (h - PAD_T - PAD_B) * (1 - v)
    out = [f'<svg class="chart" viewBox="0 0 {W} {h}" role="img" aria-label="{aria}">']
    for t in (0, 0.25, 0.5, 0.75, 1.0):
        out.append(f'<line class="grid" x1="{PAD_L}" x2="{xr}" y1="{py(t):.1f}" y2="{py(t):.1f}"/>')
        out.append(f'<text class="ax" x="{PAD_L-6}" y="{py(t)+4:.1f}" text-anchor="end">{100*t:.0f}%</text>')
    for t, txt in xticks:
        out.append(f'<line class="tick" x1="{px(t):.1f}" x2="{px(t):.1f}" y1="{h-PAD_B}" y2="{h-PAD_B+4}"/>')
        out.append(f'<text class="ax" x="{px(t):.1f}" y="{h-8}" text-anchor="middle">{txt}</text>')
    for cls, pts, lab in series:
        out.append(f'<path class="ln {cls}" d="' + " ".join(
            f"{'M' if i == 0 else 'L'}{px(a):.1f},{py(b):.1f}" for i, (a, b) in enumerate(pts)) + '"/>')
        for a, b in pts:
            out.append(f'<circle class="pt {cls}" cx="{px(a):.1f}" cy="{py(b):.1f}" r="3.2"/>')
        a, b = pts[-1]
        for j, part in enumerate(lab.split("|")):
            out.append(f'<text class="lab {cls}{" sub2" if j else ""}" x="{xr+9}" y="{py(b)+4+15*j:.1f}">{part}</text>')
    out.append(f'<line class="base" x1="{PAD_L}" x2="{xr}" y1="{h-PAD_B}" y2="{h-PAD_B}"/>')
    out.append("</svg>")
    return "\n".join(out)


def bowtie(b, aria=""):
    n = sum(b.values())
    pc = lambda k: f"{100*b[k]/n:.0f}%" if b[k] / n >= 0.1 else f"{100*b[k]/n:.1f}%"
    return f'''<svg class="chart diagram" viewBox="0 0 680 250" role="img" aria-label="{aria}">
<path class="wing" d="M150,70 L262,96 L262,154 L150,180 Z"/>
<path class="wing" d="M530,62 L418,96 L418,154 L530,188 Z"/>
<circle class="core" cx="340" cy="125" r="92"/>
<text class="dg big" x="340" y="118" text-anchor="middle">{b["scc"]:,} notes</text>
<text class="dg" x="340" y="140" text-anchor="middle">{pc("scc")}: every one can reach</text>
<text class="dg" x="340" y="157" text-anchor="middle">every other</text>
<text class="dg big" x="140" y="120" text-anchor="end">{b["in"]}</text>
<text class="dg" x="140" y="138" text-anchor="end">link in, and nothing</text>
<text class="dg" x="140" y="154" text-anchor="end">links to them</text>
<text class="dg big" x="540" y="120">{b["out"]}</text>
<text class="dg" x="540" y="138">are linked to, and</text>
<text class="dg" x="540" y="154">link nowhere further</text>
<path class="flow" d="M176,125 L236,125"/><path class="head" d="M236,118 L250,125 L236,132 Z"/>
<path class="flow" d="M444,125 L504,125"/><path class="head" d="M504,118 L518,125 L504,132 Z"/>
<text class="dg" x="340" y="240" text-anchor="middle">{b["other"]} more notes are cut off entirely</text>
</svg>'''


def flow(mix, aria=""):
    p = lambda k: 100 * mix[k]
    w = lambda k: max(1.5, 0.6 * p(k))
    f = lambda k: f"{p(k):.0f}%" if p(k) >= 10 else f"{p(k):.1f}%"
    other = 100 - sum(p(k) for k in ("world>world", "self>world", "self>self", "world>self"))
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


def loglog(points, fit=None, xmax=1000, ymin=1e-3, aria=""):
    """points: [(k, share of notes with at least k)]; fit: (xmin, share_at_xmin, alpha, label)."""
    h = 260
    lx = lambda k: PAD_L + math.log10(k) / math.log10(xmax) * (W - PAD_L - PAD_R)
    ly = lambda v: PAD_T + (h - PAD_T - PAD_B) * (math.log10(v) / math.log10(ymin))
    out = [f'<svg class="chart" viewBox="0 0 {W} {h}" role="img" aria-label="{aria}">']
    v = 1.0
    while v >= ymin * 0.999:
        out.append(f'<line class="grid" x1="{PAD_L}" x2="{W-PAD_R}" y1="{ly(v):.1f}" y2="{ly(v):.1f}"/>')
        out.append(f'<text class="ax" x="{PAD_L-6}" y="{ly(v)+4:.1f}" text-anchor="end">{100*v:g}%</text>')
        v /= 10
    k = 1
    while k <= xmax:
        out.append(f'<line class="tick" x1="{lx(k):.1f}" x2="{lx(k):.1f}" y1="{h-PAD_B}" y2="{h-PAD_B+4}"/>')
        out.append(f'<text class="ax" x="{lx(k):.1f}" y="{h-8}" text-anchor="middle">{k}</text>')
        k *= 10
    if fit:
        xmin, c, alpha, lab = fit
        k1 = max(kk for kk, _ in points)
        y1 = max(ymin, c * (k1 / xmin) ** (-(alpha - 1)))
        out.append(f'<path class="ln c" d="M{lx(xmin):.1f},{ly(c):.1f} L{lx(k1):.1f},{ly(y1):.1f}"/>')
        out.append(f'<text class="ax" x="{lx(xmin)+10:.1f}" y="{ly(c)-10:.1f}">{lab}</text>')
    for kk, vv in points:
        if vv >= ymin:
            out.append(f'<circle class="pt a" cx="{lx(kk):.1f}" cy="{ly(vv):.1f}" r="2.6"/>')
    out.append(f'<line class="base" x1="{PAD_L}" x2="{W-PAD_R}" y1="{h-PAD_B}" y2="{h-PAD_B}"/>')
    out.append(f'<text class="ax" x="{W-PAD_R}" y="{h-PAD_B-6}" text-anchor="end">inbound links (k)</text>')
    out.append("</svg>")
    return "\n".join(out)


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
    figs["net"] = net(lay[days[-1]], aria="The link graph on 24 November: every note as a dot, coloured by kind")
    panels = []
    for d in days[:-1]:
        n_notes, n_links = len(lay[d]["nodes"]), len(lay[d]["edges"])
        panels.append(f'<div class="panel">{net(lay[d], rs=2.6, aria=f"The link graph on {nice(d)}", label_stray=False)}'
                      f'<p><b>{nice(d)}</b><br>{n_notes:,} notes · {n_links:,} linked pairs</p></div>')
    figs["netpanels"] = '<div class="panels">' + "".join(panels) + "</div>"

    # growth
    figs["growth"] = (
        '<div class="small-mult"><div>' + line_chart(
            [("a", [(m["date"], m["N"]) for m in s], f'{s[-1]["N"]:,} notes')], d0, d1, 1600,
            "", [0, 400, 800, 1200, 1600], [ev_restr], height=170, pad_r=120, aria="Notes over time") +
        '</div><div>' + line_chart(
            [("b", [(m["date"], m["E"]) for m in s], f'{s[-1]["E"]:,} links')], d0, d1, 14000,
            "", [0, 3500, 7000, 10500, 14000], [ev_restr], height=170, pad_r=120, aria="Links over time") +
        '</div></div>')
    figs["bowtie"] = bowtie(qf["bowtie"], "The bow-tie structure of the directed graph")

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

    # concentration
    figs["conc"] = line_chart(
        [("b", [(m["date"], m["top10_in_share"]) for m in s], f'{pc(s[-1]["top10_in_share"])} go to the|ten biggest notes'),
         ("a", [(m["date"], m["gini_in"]) for m in s], f'{s[-1]["gini_in"]:.2f} inequality|across all notes (Gini)')],
        d0, d1, 1.0, "", [0, 0.25, 0.5, 0.75, 1.0], [ev_restr], pct=True, pad_r=170, aria="Concentration of inbound links")
    cc = p["final"]["ccdf"][s[-1]["date"]]
    ti = qf["tail_in"]
    c_at = next(v for k, v in cc if k >= ti["xmin"])
    figs["ccdf"] = loglog(cc, (ti["xmin"], c_at, ti["alpha"], f'power law, exponent {ti["alpha"]:.2f}'),
                          aria="Share of notes with at least k inbound links, log-log")

    # robustness
    rb = qf["robustness"]
    g0 = s[-1]["giant_frac"]
    fr = ("0.01", "0.05", "0.1", "0.2")
    figs["robust"] = xy_chart(
        [("c", [(0, g0)] + [(float(f), rb["random"][f]) for f in fr], f'{pc(rb["random"]["0.2"])} left together|removing notes at random'),
         ("b", [(0, g0)] + [(float(f), rb["targeted"][f]) for f in fr], f'{pc(rb["targeted"]["0.2"])} left together|removing the biggest first')],
        0.2, [(0, "none removed"), (0.05, "5%"), (0.1, "10%"), (0.2, "20% of notes removed")],
        aria="Share of remaining notes in one component as notes are removed")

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
    node_self = {r["date"]: sum(r["nodes"].get(k, 0) for k in selfk) / sum(r["nodes"].values()) for r in x["roles"]}
    last_ns = node_self[max(node_self)]
    figs["selfshare"] = line_chart(
        [("c", [(m["date"], node_self[m["date"]]) for m in ds if m["date"] in node_self], f'{pc(last_ns)} of the notes'),
         ("a", [(m["date"], m["pagerank_mass"].get("self", 0)) for m in ds], f'{pc(ds[-1]["pagerank_mass"]["self"])} of PageRank'),
         ("b", [(m["date"], m["betweenness_mass"].get("self", 0)) for m in ds], f'{pc(ds[-1]["betweenness_mass"]["self"])} of betweenness')],
        d0, d1, 0.7, "", [0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7], [ev_restr], pct=True, pad_r=150,
        aria="Share of notes, PageRank and betweenness held by the agent's own notes")
    figs["flow"] = flow({**ds[-1]["edge_mix"], "_E": s[-1]["E"]}, "Which way links run between the agent's notes and the knowledge")
    nums["world_n"] = f'{ds[-1]["world_only"]["n"]:,}'
    nums["seam_side"] = str(qf["seam"]["small_side"])
    nums["seam_new"] = str(qf["seam"]["small_side_created_last_14d"])
    nums["seam_cut"] = f'{qf["seam"]["cut_edges"]:,}'

    # the freeze
    figs["survival"] = line_chart_offset(p["survival"], d0, d1)
    ren = [("April", 7), ("May", 4), ("June", 14), ("July", 0), ("August", 0), ("September", 0), ("October", 169), ("November", 86)]
    figs["renames"] = bars([(m, v, str(v), None) for m, v in ren], 169, "agent")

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
    figs["hygiene"] = line_chart(
        [("a", [(m["date"], m["dangling_rate"]) for m in s], f'{100*s[-1]["dangling_rate"]:.1f}% of links|point at nothing'),
         ("b", [(m["date"], m["orphan_frac"]) for m in s], f'{100*s[-1]["orphan_frac"]:.1f}% of notes|have no link in')],
        d0, d1, 0.25, "", [0, 0.05, 0.10, 0.15, 0.20, 0.25], [ev_drop, ev_restr], pct=True, pad_r=150,
        aria="Dangling links and notes with no inbound link")
    ab = q["absorption"]["all"]
    n_ab = ab["unlinked_with_28d_followup"]
    later = n_ab - ab["linked_within_28d"] - ab["never_linked"]
    rows = [("within a week", ab["linked_within_7d"]), ("in 8 to 28 days", ab["linked_within_28d"] - ab["linked_within_7d"]),
            ("later than that", later), ("never", ab["never_linked"])]
    figs["absorb"] = bars([(lab, v / n_ab, f"{v} notes", pc(v / n_ab)) for lab, v in rows], 0.5, "agent")
    nums["born"] = f'{ab["born"]:,}'
    nums["born_linked_pct"] = pc(ab["linked_same_day"] / ab["born"])

    # folders against communities
    hv = p["heavy"]
    figs["comm"] = line_chart(
        [("a", [(h["date"], h["modularity_louvain"]) for h in hv], f'{hv[-1]["modularity_louvain"]:.2f} for the best|grouping an algorithm finds'),
         ("b", [(h["date"], h["modularity_folders"]) for h in hv], f'{hv[-1]["modularity_folders"]:.2f} for the folders')],
        d0, d1, 0.5, "", [0, 0.1, 0.2, 0.3, 0.4, 0.5], [ev_restr], pad_r=180, aria="Modularity: communities against folders")

    # typed layer
    on = x["ontology"]
    figs["ont"] = line_chart(
        [("b", [(o["date"], o["typed_edges"]) for o in on], f'{on[-1]["typed_edges"]:,} typed relationships'),
         ("a", [(o["date"], o["entities"]) for o in on], f'{on[-1]["entities"]:,} typed notes'),
         ("c", [(o["date"], o["isolated_entities"]) for o in on], f'{on[-1]["isolated_entities"]:,} with no relationships')],
        d0, d1, 1000, "", [0, 250, 500, 750, 1000], [ev_restr], pad_r=180, aria="The typed layer over time")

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
