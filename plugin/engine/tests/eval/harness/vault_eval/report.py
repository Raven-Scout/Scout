"""Summaries, paired comparisons and the pre-registered rules for a vault eval run.

Accuracy is on answerable items, per model, from the first pass. Extra passes on the
repeat subset measure run-to-run noise. Comparisons are paired by item, with the Track R
cluster bootstrap (clustered by project) and McNemar.
"""

from __future__ import annotations

import dataclasses
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

from ..checks.vault_eval import evaluate_rules, judge_agreement, paired_compare, rate
from .config import VaultEvalConfig
from .items import EvalItem

COMPARISONS = {
    "NS_vs_S": ("S", "NS", None),
    "G_vs_NS": ("NS", "G", None),
    "G_vs_NS_multihop_people": ("NS", "G", ("multi_hop", "people")),
    "N_vs_NS": ("NS", "N", None),
    "K_vs_NS": ("NS", "K", None),
}


def _median(vals: Sequence[float]) -> float | None:
    return float(statistics.median(vals)) if vals else None


def arm_stats(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    scored = [r for r in rows if r.get("scored")]
    ans = [r for r in scored if r["answerable"]]
    unans = [r for r in scored if not r["answerable"]]
    stale_probes = [r for r in ans if r.get("probe") == "stale"]
    omission_probes = [r for r in ans if r.get("probe") == "omission"]
    mh = [r for r in ans if r["qtype"] == "multi_hop"]
    recalls = [float(r["fact_recall"]) for r in ans if r.get("fact_recall") is not None]

    def by(key: str) -> dict[str, Any]:
        groups: dict[str, list[Mapping[str, Any]]] = {}
        for r in ans:
            groups.setdefault(str(r[key]), []).append(r)
        return {k: {"n": len(v), "accuracy": rate(v, "passed")} for k, v in sorted(groups.items())}

    def used_graph(rs: Sequence[Mapping[str, Any]]) -> float | None:
        if not rs:
            return None
        return round(sum(1 for r in rs if (r.get("graph_use") or {}).get("graph_total", 0) > 0) / len(rs), 4)

    verbs = ("neighbors", "paths", "backlinks", "link-gaps", "other_graph", "ranked_search")
    return {
        "n": len(rows),
        "scored": len(scored),
        "aborted": sum(1 for r in rows if r.get("aborted") is not None),
        "unscored": sum(1 for r in rows if r.get("aborted") is None and not r.get("scored")),
        "accuracy": rate(ans, "passed"),
        "n_answerable": len(ans),
        "fact_recall_mean": round(sum(recalls) / len(recalls), 4) if recalls else None,
        "stale_rate": rate(ans, "stale"),
        "stale_rate_probes": rate(stale_probes, "stale"),
        "omission_probe_accuracy": rate(omission_probes, "passed"),
        "wrong_citation_rate": rate(scored, "wrong_citation"),
        "abstention_rate_unanswerable": rate(unans, "abstained"),
        "false_abstention_rate": rate(ans, "false_abstention"),
        "graph_use": used_graph(ans),
        "graph_use_multihop": used_graph(mh),
        "graph_calls_by_verb": {v: sum(int((r.get("graph_use") or {}).get(v, 0)) for r in scored) for v in verbs},
        "median_tokens": _median([float(r["total_tokens"]) for r in scored]),
        "median_tool_calls": _median([float(r["tool_calls"]) for r in scored]),
        "median_duration_s": _median([float(r["duration_s"]) for r in scored if r.get("duration_s") is not None]),
        "total_cost_usd": round(sum(float(r["cost_usd"]) for r in rows if r.get("cost_usd") is not None), 4),
        "by_origin": by("origin"),
        "by_qtype": by("qtype"),
    }


def _noise(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Share of repeated (item, arm, model) cells whose pass/fail changed between passes."""
    cells: dict[tuple[str, str, str], set[bool]] = {}
    passes: dict[tuple[str, str, str], int] = {}
    for r in rows:
        if r.get("scored"):
            k = (r["id"], r["arm"], r["model"])
            cells.setdefault(k, set()).add(bool(r["passed"]))
            passes[k] = passes.get(k, 0) + 1
    repeated = [k for k, n in passes.items() if n > 1]
    flips = sum(1 for k in repeated if len(cells[k]) > 1)
    return {
        "repeated_cells": len(repeated),
        "flipped": flips,
        "flip_rate": round(flips / len(repeated), 4) if repeated else None,
    }


def build_report(
    rows: Sequence[Mapping[str, Any]],
    *,
    items: Sequence[EvalItem],
    config: VaultEvalConfig,
    models: Sequence[str],
    arms: Sequence[str],
    owner_labels: Mapping[str, bool] | None = None,
    meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    first = [r for r in rows if r.get("pass", 1) == 1]
    stats: dict[str, dict[str, Any]] = {}
    for arm in arms:
        stats[arm] = {m: arm_stats([r for r in first if r["arm"] == arm and r["model"] == m]) for m in models}

    comps: dict[str, dict[str, Any]] = {}
    for name, (ref, cand, qtypes) in COMPARISONS.items():
        if ref not in arms or cand not in arms:
            continue
        comps[name] = {}
        for m in models:
            ref_rows = {r["id"]: r for r in first if r["arm"] == ref and r["model"] == m and r["answerable"]}
            cand_rows = {r["id"]: r for r in first if r["arm"] == cand and r["model"] == m and r["answerable"]}
            ids = sorted(i for i, r in ref_rows.items() if qtypes is None or r["qtype"] in qtypes)
            comps[name][m] = paired_compare(ref_rows, cand_rows, ids=ids)

    judge = None
    judge_counts = True
    model_judged = (meta or {}).get("judge_mode") == "model"
    if owner_labels:
        jp = {r["sample"]: bool(r["passed"]) for r in rows if r.get("scored") and r["sample"] in owner_labels}
        judge = judge_agreement(jp, owner_labels, min_agreement=config.audit.judge_min_agreement)
        judge_counts = bool(judge["passed"])
    elif model_judged:
        judge_counts = False

    strong = models[0] if models else None
    small = models[1] if len(models) > 1 else None
    rules = evaluate_rules(comps, stats, dataclasses.asdict(config.thresholds), small_model=small, strong_model=strong)
    return {
        "schema_version": 1,
        **dict(meta or {}),
        "models": list(models),
        "arms": list(arms),
        "n_items": len(items),
        "n_rows": len(rows),
        "arm_stats": stats,
        "comparisons": comps,
        "noise": _noise(rows),
        "judge_agreement": judge,
        "judge_scores_count": judge_counts,
        "rules_count": judge_counts and not (meta or {}).get("dry_run", False),
        "rules": rules,
        "thresholds": dataclasses.asdict(config.thresholds),
    }


def _pct(v: Any) -> str:
    return "n/a" if v is None else f"{100 * float(v):.1f}%"


def format_summary(report: Mapping[str, Any]) -> str:
    lines = [
        f"Vault eval report ({report['n_items']} items, {len(report['models'])} model(s), arms "
        f"{','.join(report['arms'])}{', dry run' if report.get('dry_run') else ''})"
    ]
    for arm, by_model in report["arm_stats"].items():
        for m, s in by_model.items():
            lines.append(
                f"  {arm:<3} {m}: acc={_pct(s['accuracy'])} (n={s['n_answerable']}) "
                f"recall={_pct(s['fact_recall_mean'])} "
                f"stale-probes={_pct(s['stale_rate_probes'])} wrong-cite={_pct(s['wrong_citation_rate'])} "
                f"abstain={_pct(s['abstention_rate_unanswerable'])} tokens~{s['median_tokens']} aborted={s['aborted']}"
            )
    for name, by_model in report["comparisons"].items():
        for m, c in by_model.items():
            if c.get("n"):
                lines.append(
                    f"  {name} {m}: {c['diff_pts']:+.1f} pts [{c['ci_low_pts']:+.1f}, {c['ci_high_pts']:+.1f}] "
                    f"n={c['n']} tokens {c['token_ratio']}x"
                )
    if not report.get("judge_scores_count", True):
        lines.append("  The judge isn't calibrated against the owner's labels yet, so these scores don't count.")
    if report.get("dry_run"):
        lines.append("  Dry run: no frozen manifest, so the rules below are a preview and decide nothing.")
    for rule in report["rules"]:
        mark = {True: "MET", False: "not met", None: "n/a"}[rule["met"]]
        lines.append(f"  [{mark}] {rule['rule']} -> {rule['then']} ({rule['detail']})")
    return "\n".join(lines)
