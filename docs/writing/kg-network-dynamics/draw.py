#!/usr/bin/env python3
"""Lay the link graph out for drawing, at a few dates.

    python3 draw.py OUTDIR [YYYY-MM-DD ...]

Reads OUTDIR/snapshots.pkl (from replay.py) and writes OUTDIR/public_layout.json: for each
date, a position, a kind and an inbound-link count per note, and the links between them.
No names or paths are written, and notes are listed in shuffled order.
"""
from __future__ import annotations

import json
import os
import pickle
import random
import sys

import networkx as nx

from deep import grp

BOX_W, BOX_H = 1000, 640
STRAY_H = 46          # band under the drawing for notes outside the largest component
KIND = {"world": 0, "self": 1, "other": 2}


def layout(snap, seed=7):
    paths = sorted(snap["nodes"])
    random.Random(seed).shuffle(paths)
    idx = {p: i for i, p in enumerate(paths)}
    G = nx.Graph()
    G.add_nodes_from(paths)
    indeg = dict.fromkeys(paths, 0)
    pairs = set()
    for (a, b) in snap["edges"]:
        if a in idx and b in idx:
            indeg[b] += 1
            pairs.add((a, b) if idx[a] < idx[b] else (b, a))
    G.add_edges_from(pairs)
    giant = max(nx.connected_components(G), key=len)
    H = G.subgraph(giant)
    pos = nx.forceatlas2_layout(H, max_iter=400, scaling_ratio=2.0, gravity=1.0,
                                dissuade_hubs=False, linlog=False, seed=seed)
    xs = sorted(v[0] for v in pos.values())
    ys = sorted(v[1] for v in pos.values())
    q = lambda a, f: a[min(len(a) - 1, int(f * len(a)))]
    x0, x1, y0, y1 = q(xs, 0.005), q(xs, 0.995), q(ys, 0.005), q(ys, 0.995)
    clamp = lambda t: max(0.0, min(1.0, t))
    xy = {}
    for p, (x, y) in pos.items():
        xy[p] = (round(20 + clamp((x - x0) / (x1 - x0)) * (BOX_W - 40)),
                 round(20 + clamp((y - y0) / (y1 - y0)) * (BOX_H - 40)))
    stray = [p for p in paths if p not in giant]
    per_row = max(1, len(stray) // 2 + len(stray) % 2) if len(stray) > 40 else max(1, len(stray))
    for i, p in enumerate(stray):
        r, c = divmod(i, per_row)
        xy[p] = (round(30 + c * min(13, (BOX_W - 60) / per_row)), BOX_H + 16 + r * 16)
    nodes = [[xy[p][0], xy[p][1], KIND[grp(p)], indeg[p]] for p in paths]
    edges = []
    for a, b in sorted(pairs, key=lambda e: (idx[e[0]], idx[e[1]])):
        ga, gb = grp(a), grp(b)
        cat = 3 if "other" in (ga, gb) else 0 if ga == gb == "world" else 1 if ga == gb == "self" else 2
        edges.append([idx[a], idx[b], cat])
    return {"nodes": nodes, "edges": edges, "stray": len(stray), "w": BOX_W, "h": BOX_H + STRAY_H}


def main():
    outdir = sys.argv[1]
    snaps = pickle.load(open(os.path.join(outdir, "snapshots.pkl"), "rb"))
    days = sorted(snaps)
    want = sys.argv[2:] or ["2026-04-13", "2026-06-13", "2026-09-30", days[-1]]
    out = {}
    for d in want:
        day = max(x for x in days if x <= d)
        out[day] = layout(snaps[day])
        print(day, len(out[day]["nodes"]), "notes", len(out[day]["edges"]), "links", out[day]["stray"], "outside")
    json.dump(out, open(os.path.join(outdir, "public_layout.json"), "w"), separators=(",", ":"))


if __name__ == "__main__":
    main()
