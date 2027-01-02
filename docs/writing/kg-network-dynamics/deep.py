#!/usr/bin/env python3
"""Third pass: the network-science measures. Centrality, the degree distribution's tail,
bow-tie and core structure, robustness to hub removal, how fast new notes get linked,
and how often notes are revised.

    python3 deep.py /path/to/vault OUTDIR --ref SHA

Writes OUTDIR/public_deep.json (roles, types and numbers only) and
OUTDIR/private_deep.json (real paths; never publish).
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import math
import os
import pickle
import random
import sys

import networkx as nx
import numpy as np
from scipy import optimize, special, stats

from replay import iter_commits, is_kb_note, run_kind
from extras import role

WORLD = {"work projects", "people", "owner's personal life", "topics and sources",
         "ontology entities"}
SELF = {"agent bookkeeping", "the agent itself (its project notes)"}


def grp(path: str) -> str:
    r = role(path)
    return "world" if r in WORLD else "self" if r in SELF else "other"


def graphs(s):
    D = nx.DiGraph()
    D.add_nodes_from(s["nodes"])
    D.add_edges_from(s["edges"])
    return D, D.to_undirected()


def giant_of(G):
    if G.number_of_nodes() == 0:
        return G
    return G.subgraph(max(nx.connected_components(G), key=len)).copy()


def fiedler(G):
    """Second-smallest eigenvalue of the normalized Laplacian of the giant component."""
    g = giant_of(G)
    if g.number_of_nodes() < 3:
        return 0.0
    L = nx.normalized_laplacian_matrix(g).toarray()
    return float(np.linalg.eigvalsh(L)[1])


def removal(G, order, fracs):
    """Giant-component share of the surviving notes after removing the first f of `order`."""
    out = {}
    n = G.number_of_nodes()
    for f in fracs:
        k = int(round(f * n))
        H = G.copy()
        H.remove_nodes_from(order[:k])
        out[f] = len(max(nx.connected_components(H), key=len)) / H.number_of_nodes()
    return out


def robustness(G, seed=7, fracs=(0.01, 0.05, 0.10, 0.20)):
    by_deg = [n for n, _ in sorted(G.degree, key=lambda x: -x[1])]
    targeted = removal(G, by_deg, fracs)
    rng = random.Random(seed)
    rand = collections.defaultdict(list)
    for _ in range(10):
        order = list(G.nodes)
        rng.shuffle(order)
        for f, v in removal(G, order, fracs).items():
            rand[f].append(v)
    return {"targeted": {str(f): v for f, v in targeted.items()},
            "random": {str(f): float(np.mean(v)) for f, v in rand.items()}}


def sampled_paths(g, seed=7, k=200):
    rng = random.Random(seed)
    nodes = list(g.nodes)
    d = []
    for src in rng.sample(nodes, min(k, len(nodes))):
        d.extend(v for v in nx.single_source_shortest_path_length(g, src).values() if v > 0)
    d = np.array(d)
    return {"mean": float(d.mean()), "p90": float(np.percentile(d, 90)), "max_seen": int(d.max())}


def snapshot_metrics(s, seed=7):
    D, G = graphs(s)
    n, e = D.number_of_nodes(), D.number_of_edges()
    g = giant_of(G)
    scc = max(nx.strongly_connected_components(D), key=len)
    pr = nx.pagerank(D, alpha=0.85)
    pr_mass = collections.Counter()
    for node, v in pr.items():
        pr_mass[grp(node)] += v
    indeg = dict(D.in_degree())
    core = nx.core_number(G)
    kmax = max(core.values()) if core else 0
    inner = [x for x, c in core.items() if c == kmax]
    bc = nx.betweenness_centrality(g, k=min(300, g.number_of_nodes()), seed=seed)
    tot_bc = sum(bc.values()) or 1
    top_bc = sorted(bc.items(), key=lambda x: -x[1])[:10]
    bc_mass = collections.Counter()
    for node, v in bc.items():
        bc_mass[grp(node)] += v / tot_bc
    top_in = sorted(indeg.items(), key=lambda x: -x[1])[:10]
    top10 = {x for x, _ in top_in}
    mix = collections.Counter()
    for a, b in D.edges:
        mix[grp(a) + ">" + grp(b)] += 1
    art = set(nx.articulation_points(g))
    bic = max(nx.biconnected_components(g), key=len) if g.number_of_edges() else set()
    # the owner's-world notes on their own: drop every note about the agent itself
    Hw = G.subgraph([x for x in G if grp(x) == "world"]).copy()
    gw = giant_of(Hw)
    Hn = G.copy()
    Hn.remove_nodes_from(top10)
    return {
        "N": n, "E": e, "density": e / (n * (n - 1)) if n > 1 else 0,
        "scc_frac": len(scc) / n,
        "pagerank_mass": dict(pr_mass),
        "pagerank_top10_share": sum(sorted(pr.values(), reverse=True)[:10]),
        "pagerank_indeg_spearman": float(stats.spearmanr(
            [pr[x] for x in D], [indeg[x] for x in D]).statistic),
        "kcore_max": kmax, "kcore_inner_n": len(inner),
        "kcore_inner_mix": dict(collections.Counter(grp(x) for x in inner)),
        "betweenness_top10_share": sum(v for _, v in top_bc) / tot_bc,
        "betweenness_mass": dict(bc_mass),
        "edges_into_top10_share": sum(1 for _, b in D.edges if b in top10) / e if e else 0,
        "edge_mix": {k: v / e for k, v in mix.items()} if e else {},
        "articulation_points": len(art), "articulation_frac": len(art) / g.number_of_nodes(),
        "biconnected_frac": len(bic) / g.number_of_nodes(),
        "leaf_frac": sum(1 for _, d in G.degree if d == 1) / n,
        "fiedler": fiedler(G),
        "paths": sampled_paths(g, seed),
        "robust_top5pct": removal(G, [x for x, _ in sorted(G.degree, key=lambda x: -x[1])], (0.05,))[0.05],
        "world_only": {"n": Hw.number_of_nodes(), "giant_frac": gw.number_of_nodes() / max(1, Hw.number_of_nodes()),
                       "isolates": sum(1 for _, d in Hw.degree if d == 0),
                       "mean_path": sampled_paths(gw, seed)["mean"] if gw.number_of_nodes() > 2 else 0},
        "no_top10_giant_frac": len(max(nx.connected_components(Hn), key=len)) / Hn.number_of_nodes(),
    }


# ---- degree-distribution tail -------------------------------------------------------------

def pl_fit(x, xmin):
    t = x[x >= xmin]
    nll = lambda a: len(t) * math.log(special.zeta(a, xmin)) + a * np.log(t).sum()
    r = optimize.minimize_scalar(nll, bounds=(1.05, 6), method="bounded")
    a = r.x
    ks_k = np.arange(xmin, t.max() + 1)
    cdf_model = 1 - special.zeta(a, ks_k + 1) / special.zeta(a, xmin)
    cdf_emp = np.array([(t <= k).mean() for k in ks_k])
    return a, float(np.abs(cdf_model - cdf_emp).max()), t


def ln_logpmf(t, xmin, mu, sg):
    c = lambda v: stats.norm.cdf((np.log(v) - mu) / sg)
    num = c(t + 0.5) - c(t - 0.5)
    den = 1 - c(xmin - 0.5)
    return np.log(np.maximum(num, 1e-300)) - math.log(max(den, 1e-300))


def tail_fit(values):
    """Discrete power-law fit to the tail (xmin by KS distance, after Clauset et al.), and a
    Vuong likelihood-ratio comparison against a discretized lognormal on the same tail."""
    x = np.array([v for v in values if v > 0], dtype=float)
    best = None
    for xmin in sorted(set(int(v) for v in x)):
        if (x >= xmin).sum() < 50:
            break
        a, ks, t = pl_fit(x, xmin)
        if best is None or ks < best[2]:
            best = (xmin, a, ks, t)
    xmin, a, ks, t = best
    ll_pl = -a * np.log(t) - math.log(special.zeta(a, xmin))
    r = optimize.minimize(lambda p: -ln_logpmf(t, xmin, p[0], abs(p[1]) + 1e-6).sum(),
                          [np.log(t).mean(), np.log(t).std() + 0.5], method="Nelder-Mead")
    ll_ln = ln_logpmf(t, xmin, r.x[0], abs(r.x[1]) + 1e-6)
    diff = ll_pl - ll_ln
    R = float(diff.sum())
    z = R / (diff.std() * math.sqrt(len(t))) if diff.std() > 0 else 0.0
    return {"xmin": int(xmin), "alpha": float(a), "ks": ks, "n_tail": int(len(t)), "n": int(len(x)),
            "llr_vs_lognormal": R, "vuong_z": float(z), "vuong_p": float(2 * stats.norm.sf(abs(z))),
            "max": int(x.max()), "median": float(np.median(x)), "mean": float(x.mean())}


# ---- typed layer ---------------------------------------------------------------------------

def typed_layer(s, seed=7):
    # Scout's own graph takes a note as an entity only when it has both a name and a type
    ents = {n for n, v in s["nodes"].items() if v["etype"] and v["name"]}
    G = nx.Graph()
    G.add_nodes_from(ents)
    for a, _r, b, _m in s["ont_edges"]:
        if b is not None and b in ents and a != b:
            G.add_edge(a, b)
    n, e = G.number_of_nodes(), G.number_of_edges()
    g = giant_of(G)
    et = lambda x: s["nodes"][x]["etype"]
    deg = sorted(G.degree, key=lambda x: -x[1])[:10]
    pr = sorted(nx.pagerank(G).items(), key=lambda x: -x[1])[:10]
    bc = sorted(nx.betweenness_centrality(g).items(), key=lambda x: -x[1])[:10]
    comms = nx.algorithms.community.louvain_communities(g, seed=seed)
    types = collections.Counter(et(x) for x in ents)
    pub = {"entities": n, "edges": e, "density": 2 * e / (n * (n - 1)) if n > 1 else 0,
           "components": nx.number_connected_components(G), "giant_frac": g.number_of_nodes() / n if n else 0,
           "communities": len(comms),
           "modularity": nx.algorithms.community.modularity(g, comms),
           "top_degree": [(et(x), d) for x, d in deg],
           "top_pagerank": [(et(x), round(v, 4)) for x, v in pr],
           "top_betweenness": [(et(x), round(v, 4)) for x, v in bc],
           "type_counts_top": types.most_common(6), "n_types": len(types)}
    priv = {"top_degree": deg, "top_pagerank": pr, "top_betweenness": bc}
    return pub, priv


def main():
    repo, outdir = sys.argv[1], sys.argv[2]
    ref = sys.argv[sys.argv.index("--ref") + 1]
    snaps = pickle.load(open(os.path.join(outdir, "snapshots.pkl"), "rb"))
    days = sorted(snaps)
    final = snaps[days[-1]]

    series = []
    for i, d in enumerate(days):
        if (i % 7 == 0 or d == days[-1]) and len(snaps[d]["nodes"]) > 20:
            m = snapshot_metrics(snaps[d])
            m["date"] = d
            series.append(m)
            print(d, m["N"], file=sys.stderr)

    D, G = graphs(final)
    g = giant_of(G)
    indeg, outdeg = dict(D.in_degree()), dict(D.out_degree())
    pr = nx.pagerank(D, alpha=0.85)
    bc = nx.betweenness_centrality(g, k=min(600, g.number_of_nodes()), seed=7)
    hubs, auths = nx.hits(D, max_iter=1000)
    top = lambda m, k=10: sorted(m.items(), key=lambda x: -x[1])[:k]
    ecc_sample = sampled_paths(g, k=g.number_of_nodes())
    scc = max(nx.strongly_connected_components(D), key=len)
    some = next(iter(scc))
    desc = nx.descendants(D, some) | {some}
    anc = nx.ancestors(D, some) | {some}
    bow = {"scc": len(scc), "in": len(anc - scc), "out": len(desc - scc),
           "other": D.number_of_nodes() - len(anc | desc)}
    bow_roles = {"in": dict(collections.Counter(role(x) for x in anc - scc)),
                 "out": dict(collections.Counter(role(x) for x in desc - scc))}
    comms = sorted(nx.algorithms.community.louvain_communities(g, seed=7), key=len, reverse=True)
    comm_pub, comm_priv = [], []
    for c in comms:
        sub = g.subgraph(c)
        cut = nx.cut_size(g, c)
        vol = sum(d for _, d in g.degree(c))
        rc = collections.Counter(role(x) for x in c)
        comm_pub.append({"n": len(c), "conductance": cut / vol if vol else 0,
                         "internal_density": nx.density(sub), "roles": rc.most_common(3)})
        comm_priv.append({"n": len(c), "hubs": [x for x, _ in sorted(sub.degree, key=lambda x: -x[1])[:6]]})

    # betweenness when links are followed in their own direction only
    bd = nx.betweenness_centrality(D, k=min(600, D.number_of_nodes()), seed=7)
    tot_bd = sum(bd.values()) or 1
    bd_mass = collections.Counter()
    for x, v in bd.items():
        bd_mass[grp(x)] += v / tot_bd
    und_mass = collections.Counter()
    tot_bc = sum(bc.values()) or 1
    for x, v in bc.items():
        und_mass[grp(x)] += v / tot_bc
    # who links to the biggest hubs
    hub_sources = []
    for hub, k in top(indeg, 6):
        src = collections.Counter(grp(a) for (a, b) in D.edges if b == hub)
        hub_sources.append({"role": role(hub), "in": k, "from": dict(src)})
    # the weakest seam in the graph: the two sides of the Fiedler vector
    Lm = nx.normalized_laplacian_matrix(g).toarray()
    w_eig, v_eig = np.linalg.eigh(Lm)
    gnodes = list(g.nodes)
    pos = [x for x, val in zip(gnodes, v_eig[:, 1]) if val > 0]
    small = pos if len(pos) <= len(gnodes) / 2 else [x for x in gnodes if x not in set(pos)]
    first_day = {}
    for d in days:
        for x in snaps[d]["nodes"]:
            first_day.setdefault(x, d)
    cutoff = (dt.date.fromisoformat(days[-1]) - dt.timedelta(days=14)).isoformat()
    seam = {"fiedler": float(w_eig[1]), "small_side": len(small),
            "small_side_roles": collections.Counter(role(x) for x in small).most_common(4),
            "small_side_created_last_14d": sum(1 for x in small if first_day[x] >= cutoff),
            "cut_edges": nx.cut_size(g, small)}

    # how fast a new note gets its first inbound link
    first_seen, first_linked = {}, {}
    for d in days:
        s = snaps[d]
        tg = {t for (_, t) in s["edges"]}
        for nnode in s["nodes"]:
            first_seen.setdefault(nnode, d)
            if nnode in tg:
                first_linked.setdefault(nnode, d)
    D0 = dt.date.fromisoformat
    last = D0(days[-1])
    absorb = {}
    for label, lo, hi in (("all", days[1], days[-1]), ("before_layers", days[1], "2026-10-03"),
                          ("since_layers", "2026-10-04", days[-1])):
        born = [x for x, d in first_seen.items() if lo <= d <= hi]
        same = [x for x in born if first_linked.get(x) == first_seen[x]]
        late = [x for x in born if x not in same]
        old = [x for x in late if (last - D0(first_seen[x])).days >= 28]
        lag = lambda x: (D0(first_linked[x]) - D0(first_seen[x])).days if x in first_linked else None
        w7 = sum(1 for x in old if lag(x) is not None and lag(x) <= 7)
        w28 = sum(1 for x in old if lag(x) is not None and lag(x) <= 28)
        never = [x for x in old if x not in first_linked]
        absorb[label] = {"born": len(born), "linked_same_day": len(same), "born_unlinked": len(late),
                         "unlinked_with_28d_followup": len(old), "linked_within_7d": w7,
                         "linked_within_28d": w28, "never_linked": len(never),
                         "never_linked_still_present": sum(1 for x in never if x in final["nodes"]),
                         "never_by_role": dict(collections.Counter(role(x) for x in never if x in final["nodes"]))}

    # how often a note is revised (continuity is by path: a moved note starts over)
    touches, last_touch, written_by = collections.Counter(), {}, {}
    for c in iter_commits(repo, ref):
        for status, path, _so, _sn, mode in c["changes"]:
            if status != "D" and is_kb_note(path, mode):
                touches[path] += 1
                written_by.setdefault(path, run_kind(c["subject"]))
                last_touch[path] = c["iso"][:10]
    rev = collections.defaultdict(lambda: collections.Counter())
    for x in final["nodes"]:
        for key in ("all", role(x)):
            rev[key]["n"] += 1
            rev[key]["once"] += int(touches[x] <= 1)
            rev[key]["stale90"] += int((last - D0(last_touch.get(x, days[-1]))).days > 90)
            rev[key]["touches"] += touches[x]

    # of the notes written since the article's first cut (24 Nov), which were linked the same day, by who wrote them
    writers = {"consolidation": "note runs", "dreaming": "note runs", "briefing": "note runs", "weekend": "note runs",
               "research": "research runs"}
    linked_by = collections.defaultdict(collections.Counter)
    for x, d in first_seen.items():
        if d >= "2026-11-25":
            row = linked_by[writers.get(written_by.get(x), "sessions and merges")]
            row["born"] += 1
            row["linked_same_day"] += int(first_linked.get(x) == d)
            row["never_linked"] += int(x not in first_linked)

    # is degree just age? (30 Sep: no note had moved for 15 weeks, so age-by-path is clean)
    pre = snaps[max(d for d in days if d <= "2026-09-30")]
    pin = collections.Counter(t for (_, t) in pre["edges"])
    ages = [(D0("2026-09-30") - D0(first_seen[x])).days for x in pre["nodes"]]
    age_rho = float(stats.spearmanr(ages, [pin[x] for x in pre["nodes"]]).statistic)

    typed_now, typed_priv = typed_layer(final)
    jun = snaps[max(d for d in days if d <= "2026-06-13")]
    typed_jun, _ = typed_layer(jun)

    rolemix = lambda items: [(role(x), round(float(v), 5)) for x, v in items]
    public = {
        "series": series,
        "final": {
            "diameter_exact": ecc_sample["max_seen"], "eff_diameter_p90": ecc_sample["p90"],
            "mean_path_exact": ecc_sample["mean"],
            "tail_in": tail_fit(indeg.values()), "tail_out": tail_fit(outdeg.values()),
            "top_indegree": [(role(x), v) for x, v in top(indeg)],
            "top_pagerank": rolemix(top(pr)), "top_betweenness": rolemix(top(bc)),
            "top_hits_hubs": rolemix(top(hubs)), "top_hits_authorities": rolemix(top(auths)),
            "top_outdegree": [(role(x), v) for x, v in top(outdeg)],
            "bowtie": bow, "bowtie_roles": bow_roles,
            "betweenness_mass_undirected": dict(und_mass), "betweenness_mass_directed": dict(bd_mass),
            "hub_sources": hub_sources, "seam": seam,
            "robustness": robustness(G),
            "communities": comm_pub,
            "zero_out": sum(1 for v in outdeg.values() if v == 0),
            "zero_in": sum(1 for v in indeg.values() if v == 0),
        },
        "absorption": absorb,
        "linked_by_writer_since_25nov": {k: dict(v) for k, v in linked_by.items()},
        "revision": {k: dict(v) for k, v in rev.items()},
        "age_indegree_spearman_30sep": age_rho,
        "typed": {"now": typed_now, "june": typed_jun},
    }
    private = {"top_pagerank": top(pr, 15), "top_betweenness": top(bc, 15), "top_hits_hubs": top(hubs, 10),
               "top_hits_authorities": top(auths, 10), "communities": comm_priv, "typed": typed_priv,
               "never_linked": [x for x in first_seen if x not in first_linked and x in final["nodes"]][:60]}
    json.dump(public, open(os.path.join(outdir, "public_deep.json"), "w"), indent=1)
    json.dump(private, open(os.path.join(outdir, "private_deep.json"), "w"), indent=1)
    print("ok")


if __name__ == "__main__":
    main()
