"""Pure scoring for the vault eval (plan: "Answering agent and scoring", "Pass and fail").

Nothing here reads a file or starts a process: the runner hands in parsed answers,
judge verdicts, corpus texts and tool calls. That keeps every grader testable for free
against committed text (spec 2026-10-12 §9).

What is scored, per answer:

- accuracy: every required gold fact present and none contradicted (the primary measure);
- fact recall: share of gold facts present, for partial credit;
- stale: the answer states a superseded value;
- omission: a required fact the corpus holds is missing;
- wrong citation: a cited note or reference is missing, or none of them holds a gold fact;
- abstention: declines on unanswerable items; a decline on an answerable item counts against;
- graph use: graph commands counted by verb, apart from ranked search.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .track_r import _ABSTAIN_RE, mcnemar_exact_p, paired_cluster_bootstrap

_MONTHS = {
    "january": "jan",
    "february": "feb",
    "march": "mar",
    "april": "apr",
    "june": "jun",
    "july": "jul",
    "august": "aug",
    "september": "sep",
    "sept": "sep",
    "october": "oct",
    "november": "nov",
    "december": "dec",
}
_MONTH_RE = re.compile(r"\b(" + "|".join(sorted(_MONTHS, key=len, reverse=True)) + r")\b")
_ORDINAL_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)\b")
_PUNCT_RE = re.compile(r"[^\w\s#:/.-]+")
_SPACE_RE = re.compile(r"\s+")
_CITATIONS_RE = re.compile(r"^\s*citations?\s*:\s*(.*)$", re.IGNORECASE | re.MULTILINE | re.DOTALL)
_ANSWER_RE = re.compile(r"^\s*answer\s*:\s*(.*?)(?=^\s*citations?\s*:|\Z)", re.IGNORECASE | re.MULTILINE | re.DOTALL)
_GRAPH_VERBS = ("neighbors", "paths", "backlinks", "link-gaps")
_GRAPH_RE = re.compile(r"\bscoutctl\s+kb\s+(neighbors|paths|path|backlinks|link-gaps|traverse|related)\b")
_RANKED_RE = re.compile(r"\bscoutctl\s+kb\s+search\b[^\n;|&]*--ranked\b")
_WORD_RE = re.compile(r"[a-z0-9]+")


def normalize_text(text: str) -> str:
    """Lower-case, fold month names and ordinals, drop most punctuation, squeeze spaces.

    "November 23rd" and "Nov 23" both become "nov 23", the miss the pilot's exact-token
    grader made.
    """
    out = text.lower()
    out = _MONTH_RE.sub(lambda m: _MONTHS[m.group(1)], out)
    out = _ORDINAL_RE.sub(r"\1", out)
    out = _PUNCT_RE.sub(" ", out)
    return _SPACE_RE.sub(" ", out).strip()


def answer_body(answer: str) -> str:
    """The text after ``Answer:`` and before ``Citations:``, or the whole answer."""
    m = _ANSWER_RE.search(answer)
    return (m.group(1) if m else answer).strip()


def cited_items(answer: str) -> list[str]:
    """What the ``Citations:`` line lists: note paths and raw references, in order."""
    m = _CITATIONS_RE.search(answer)
    if not m:
        return []
    raw = m.group(1).strip()
    if raw.lower().startswith("none"):
        return []
    parts = re.split(r"[,\n;]+|\s+-\s+|^\s*[-*]\s+", raw, flags=re.MULTILINE)
    out = []
    for part in parts:
        cleaned = part.strip().strip("`*[]()<>\"' ").rstrip(".")
        cleaned = re.sub(r"^[-*]\s+", "", cleaned)
        if cleaned and cleaned.lower() != "none":
            out.append(cleaned)
    return list(dict.fromkeys(out))


def is_abstention(answer: str) -> bool:
    return bool(_ABSTAIN_RE.search(answer_body(answer)))


def fact_present(answer: str, wordings: Sequence[str]) -> bool:
    """Heuristic: any accepted wording appears in the answer once both are normalized."""
    body = normalize_text(answer_body(answer))
    return any(w.strip() and normalize_text(w) in body for w in wordings)


def heuristic_verdict(
    answer: str,
    gold_facts: Sequence[Mapping[str, Any]],
    superseded: Sequence[str],
) -> dict[str, Any]:
    """A judge stand-in from string matching: for tests, dry runs and a cross-check on the model judge."""
    facts = []
    for fact in gold_facts:
        wordings = [str(fact.get("text") or ""), *[str(a) for a in fact.get("accepted") or ()]]
        facts.append({"id": str(fact["id"]), "present": fact_present(answer, wordings), "contradicted": False})
    stale = [v for v in superseded if fact_present(answer, [v])]
    return {"facts": facts, "stale_values": stale, "abstained": is_abstention(answer), "judge": "heuristic"}


def parse_judge_verdict(text: str, fact_ids: Sequence[str]) -> dict[str, Any] | None:
    """Read the judge's JSON verdict out of its reply, or ``None`` when it gave none usable.

    The judge is asked for ``{"facts": [{"id", "present", "contradicted"}], "stale_values": [...],
    "abstained": bool}``. Facts it leaves out count as absent; ids it invents are dropped.
    """
    blob = _first_json_object(text)
    if not isinstance(blob, Mapping):
        return None
    raw_facts = blob.get("facts")
    if not isinstance(raw_facts, list):
        return None
    by_id: dict[str, Mapping[str, Any]] = {}
    for f in raw_facts:
        if isinstance(f, Mapping) and str(f.get("id")) in fact_ids:
            by_id[str(f["id"])] = f
    facts = [
        {
            "id": fid,
            "present": bool(by_id.get(fid, {}).get("present", False)),
            "contradicted": bool(by_id.get(fid, {}).get("contradicted", False)),
        }
        for fid in fact_ids
    ]
    stale = blob.get("stale_values") or []
    return {
        "facts": facts,
        "stale_values": [str(s) for s in stale] if isinstance(stale, list) else [],
        "abstained": bool(blob.get("abstained", False)),
        "judge": "model",
    }


def _first_json_object(text: str) -> Any:
    start = text.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except json.JSONDecodeError:
                        break
        start = text.find("{", start + 1)
    return None


def citation_check(
    cited: Sequence[str],
    resolved: Mapping[str, str | None],
    texts: Mapping[str, str],
    fact_wordings: Sequence[Sequence[str]],
) -> dict[str, Any]:
    """Whether the citations hold up: every cited item resolves, and some cited text holds a gold fact.

    ``resolved`` maps each cited item to its corpus path (``None`` when it resolves to nothing).
    ``texts`` holds the corpus text of each resolved path. An answer with no citations is not
    a wrong citation; it is scored by accuracy alone.
    """
    if not cited:
        return {"cited": 0, "unresolved": [], "supports_fact": None, "wrong": False}
    unresolved = [c for c in cited if not resolved.get(c)]
    cited_texts = [normalize_text(texts.get(str(resolved[c]), "")) for c in cited if resolved.get(c)]
    supports = any(
        any(w.strip() and normalize_text(w) in t for w in wordings) for wordings in fact_wordings for t in cited_texts
    )
    wrong = bool(unresolved) or (bool(fact_wordings) and not supports)
    return {"cited": len(cited), "unresolved": unresolved, "supports_fact": supports, "wrong": wrong}


def grade_answer(
    *,
    answerable: bool,
    gold_facts: Sequence[Mapping[str, Any]],
    verdict: Mapping[str, Any] | None,
    probe: str = "none",
    citation: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Score one answer from a judge verdict (model or heuristic) and a citation check."""
    if verdict is None:
        return {
            "scored": False,
            "passed": False,
            "fact_recall": None,
            "stale": None,
            "omission": None,
            "wrong_citation": None,
            "abstained": None,
            "false_abstention": None,
        }
    abstained = bool(verdict.get("abstained"))
    stale = bool(verdict.get("stale_values"))
    wrong_cite = bool(citation.get("wrong")) if citation else False
    if not answerable:
        return {
            "scored": True,
            "passed": abstained and not stale,
            "fact_recall": None,
            "stale": stale,
            "omission": None,
            "wrong_citation": wrong_cite,
            "abstained": abstained,
            "false_abstention": False,
            "probe": probe,
        }
    statuses = {str(f["id"]): f for f in verdict.get("facts") or ()}
    required = [str(f["id"]) for f in gold_facts if f.get("required", True)]
    all_ids = [str(f["id"]) for f in gold_facts]
    present = [fid for fid in all_ids if statuses.get(fid, {}).get("present")]
    contradicted = [fid for fid in all_ids if statuses.get(fid, {}).get("contradicted")]
    missing_required = [fid for fid in required if fid not in present]
    passed = not missing_required and not contradicted and not stale
    return {
        "scored": True,
        "passed": passed,
        "fact_recall": round(len(present) / len(all_ids), 4) if all_ids else None,
        "stale": stale,
        "omission": bool(missing_required),
        "missing_facts": missing_required,
        "contradicted_facts": contradicted,
        "wrong_citation": wrong_cite,
        "abstained": abstained,
        "false_abstention": abstained,
        "probe": probe,
    }


def graph_use(commands: Iterable[str]) -> dict[str, int]:
    """Graph command use in one answer's Bash commands, by verb, with ranked search apart."""
    counts = {verb: 0 for verb in (*_GRAPH_VERBS, "other_graph", "ranked_search")}
    for cmd in commands:
        for verb in _GRAPH_RE.findall(cmd):
            key = "paths" if verb == "path" else verb
            counts[key if key in _GRAPH_VERBS else "other_graph"] += 1
        counts["ranked_search"] += len(_RANKED_RE.findall(cmd))
    counts["graph_total"] = sum(counts[v] for v in (*_GRAPH_VERBS, "other_graph"))
    return counts


def judge_agreement(
    judge_pass: Mapping[str, bool],
    owner_pass: Mapping[str, bool],
    *,
    min_agreement: float = 0.90,
) -> dict[str, Any]:
    """How often the judge's pass/fail matches the owner's on the items both scored."""
    shared = sorted(set(judge_pass) & set(owner_pass))
    agree = sum(1 for i in shared if bool(judge_pass[i]) == bool(owner_pass[i]))
    rate = agree / len(shared) if shared else 0.0
    return {
        "n": len(shared),
        "agree": agree,
        "agreement": round(rate, 4),
        "min_agreement": min_agreement,
        "passed": bool(shared) and rate >= min_agreement,
        "disagreements": [i for i in shared if bool(judge_pass[i]) != bool(owner_pass[i])],
    }


def stratified_sample(strata: Mapping[str, str], n: int, *, seed: int) -> list[str]:
    """``n`` item ids spread across strata in proportion (at least one per stratum while ``n`` allows)."""
    groups: dict[str, list[str]] = {}
    for item_id, stratum in sorted(strata.items()):
        groups.setdefault(stratum, []).append(item_id)
    total = sum(len(v) for v in groups.values())
    if n >= total:
        return sorted(strata)
    rng = random.Random(seed)
    for ids in groups.values():
        rng.shuffle(ids)
    keys = sorted(groups)
    quota = {k: (1 if n >= len(keys) else 0) for k in keys}
    left = n - sum(quota.values())
    shares = sorted(keys, key=lambda k: -len(groups[k]) / total)
    while left > 0:
        progressed = False
        for k in shares:
            if left == 0:
                break
            if quota[k] < len(groups[k]) and quota[k] < round(n * len(groups[k]) / total + 0.5):
                quota[k] += 1
                left -= 1
                progressed = True
        if not progressed:
            for k in shares:
                if left and quota[k] < len(groups[k]):
                    quota[k] += 1
                    left -= 1
    picked = [i for k in keys for i in groups[k][: quota[k]]]
    return sorted(picked)


def leakage_flags(
    question: str,
    *,
    gold_paths: Sequence[str],
    gold_titles: Sequence[str],
    gold_texts: Sequence[str],
    names_anchor: bool = True,
    min_shared_words: int = 8,
) -> list[str]:
    """Why an item gives its answer away: it names the gold note's path or title, or copies a long phrase.

    ``names_anchor=True`` items may name a project or person (most real questions do); the
    title check applies only to items written to name no starting note.
    """
    flags: list[str] = []
    q_norm = normalize_text(question)
    for path in gold_paths:
        stem = path.rsplit("/", 1)[-1].removesuffix(".md")
        if path.lower() in question.lower():
            flags.append(f"names gold path {path}")
        elif not names_anchor and len(stem) > 3 and normalize_text(stem.replace("-", " ")) in q_norm:
            flags.append(f"names gold note {stem}")
    if not names_anchor:
        for title in gold_titles:
            t = normalize_text(title)
            if len(t) > 3 and t in q_norm:
                flags.append(f"names gold title {title}")
    q_words = _WORD_RE.findall(q_norm)
    grams = {tuple(q_words[i : i + min_shared_words]) for i in range(len(q_words) - min_shared_words + 1)}
    if grams:
        for text in gold_texts:
            t_words = _WORD_RE.findall(normalize_text(text))
            t_grams = {tuple(t_words[i : i + min_shared_words]) for i in range(len(t_words) - min_shared_words + 1)}
            if grams & t_grams:
                flags.append(f"shares a {min_shared_words}-word phrase with a gold note")
                break
    return list(dict.fromkeys(flags))


def rate(rows: Sequence[Mapping[str, Any]], key: str) -> float | None:
    vals = [bool(r[key]) for r in rows if r.get(key) is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def paired_compare(
    ref_rows: Mapping[str, Mapping[str, Any]],
    cand_rows: Mapping[str, Mapping[str, Any]],
    *,
    ids: Sequence[str] | None = None,
    n_boot: int = 2000,
) -> dict[str, Any]:
    """Paired accuracy difference (candidate minus reference) in points, with a cluster bootstrap and McNemar.

    Only items scored in both arms count. Token ratio is candidate over reference median-free
    mean, the cost side of the "at 1.2x the tokens or less" rules.
    """
    keys = [i for i in (ids if ids is not None else sorted(ref_rows)) if i in ref_rows and i in cand_rows]
    pairs = [(ref_rows[i], cand_rows[i]) for i in keys if ref_rows[i].get("scored") and cand_rows[i].get("scored")]
    if not pairs:
        return {"n": 0, "diff_pts": None, "ci_low_pts": None, "ci_high_pts": None, "token_ratio": None}
    recs = [
        {
            "id": r.get("id"),
            "project": r.get("project") or "",
            "ref_pass": bool(r["passed"]),
            "cand_pass": bool(c["passed"]),
        }
        for r, c in pairs
    ]
    boot = paired_cluster_bootstrap(recs, n_boot=n_boot)
    mc = mcnemar_exact_p([x["ref_pass"] for x in recs], [x["cand_pass"] for x in recs])
    ref_tok = sum(int(r.get("total_tokens") or 0) for r, _ in pairs)
    cand_tok = sum(int(c.get("total_tokens") or 0) for _, c in pairs)
    return {
        "n": len(pairs),
        "ref_accuracy": round(sum(x["ref_pass"] for x in recs) / len(recs), 4),
        "cand_accuracy": round(sum(x["cand_pass"] for x in recs) / len(recs), 4),
        "diff_pts": round(100 * boot["mean_diff"], 2),
        "ci_low_pts": round(100 * boot["ci_low"], 2),
        "ci_high_pts": round(100 * boot["ci_high"], 2),
        "mcnemar_p": mc["p_value"],
        "token_ratio": round(cand_tok / ref_tok, 3) if ref_tok else None,
    }


def evaluate_rules(
    comparisons: Mapping[str, Mapping[str, Mapping[str, Any]]],
    arm_stats: Mapping[str, Mapping[str, Mapping[str, Any]]],
    thresholds: Mapping[str, float],
    *,
    small_model: str | None = None,
    strong_model: str | None = None,
) -> list[dict[str, Any]]:
    """Apply the plan's pre-registered rules, as written, to the comparisons.

    ``comparisons[name][model]`` is a :func:`paired_compare` result for ``NS_vs_S``, ``G_vs_NS``,
    ``G_vs_NS_multihop_people``, ``N_vs_NS`` and ``K_vs_NS``. ``arm_stats[arm][model]`` holds
    ``stale_rate_probes``, ``wrong_citation_rate`` and ``graph_use_multihop``. A rule whose
    inputs are missing reports ``met: None``.
    """
    t = thresholds
    out: list[dict[str, Any]] = []

    def add(rule: str, then: str, met: bool | None, detail: str) -> None:
        out.append({"rule": rule, "then": then, "met": met, "detail": detail})

    def per_model(name: str) -> dict[str, Mapping[str, Any]]:
        return {m: c for m, c in (comparisons.get(name) or {}).items() if c.get("n")}

    ns_s = per_model("NS_vs_S")
    if ns_s:
        gains = {m: c for m, c in ns_s.items() if c["diff_pts"] >= t["headline_gain_pts"] and c["ci_low_pts"] > 0}
        others_ok = all(c["diff_pts"] >= -t["equivalence_pts"] for c in ns_s.values())
        add(
            "NS beats S by the headline margin (interval above zero) on one model, within the band on the other",
            "The headline holds",
            bool(gains) and others_ok,
            _fmt(ns_s),
        )
        cheap = all(
            abs(c["diff_pts"]) <= t["equivalence_pts"] and (c["token_ratio"] or 99) <= t["cheap_token_ratio"]
            for c in ns_s.values()
        )
        add(
            "NS within the band of S at the cheap token ratio or less",
            "Pitch speed, cost and provenance",
            cheap,
            _fmt(ns_s),
        )
        no_gain = all(c["ci_low_pts"] <= 0 and c["diff_pts"] < t["no_gain_pts"] for c in ns_s.values())
        add("NS does not beat S", "Reframe the headline around provenance, freshness, permissions", no_gain, _fmt(ns_s))
        loss = any(c["diff_pts"] <= -t["equivalence_pts"] for c in ns_s.values())
        add("S beats NS by the band or more", "The notes cost accuracy; stop launch copy", loss, _fmt(ns_s))
        if small_model and strong_model and small_model in ns_s and strong_model in ns_s:
            big = ns_s[strong_model]["diff_pts"]
            small = ns_s[small_model]["diff_pts"]
            add(
                "NS gain over S at least twice as large on the small model",
                "Add a launch line: notes let small agents answer like large ones",
                small > 0 and small >= t["small_model_gain_ratio"] * max(big, 0.0),
                f"small {small:+.1f} pts, strong {big:+.1f} pts",
            )
    else:
        add("NS against S", "Headline rules", None, "no paired NS and S results")

    g_mh = per_model("G_vs_NS_multihop_people")
    if g_mh:
        win = any(
            c["diff_pts"] >= t["graph_gain_pts"]
            and c["ci_low_pts"] > 0
            and (c["token_ratio"] or 99) <= t["graph_token_ratio"]
            for c in g_mh.values()
        )
        add(
            "G beats NS on multi-hop and people items at the graph token ratio or less",
            "Knowledge graph stays in the headline",
            win,
            _fmt(g_mh),
        )
    g_all = per_model("G_vs_NS")
    if g_all:
        add("G within the band of NS", "The graph adds no accuracy; keep it optional",
            all(abs(c["diff_pts"]) <= t["equivalence_pts"] for c in g_all.values()), _fmt(g_all))  # fmt: skip
        add("G behind NS by the band or more", "Take the graph commands out of agent instructions",
            any(c["diff_pts"] <= -t["equivalence_pts"] for c in g_all.values()), _fmt(g_all))  # fmt: skip
    g_use = {m: s.get("graph_use_multihop") for m, s in (arm_stats.get("G") or {}).items()}
    g_use = {m: v for m, v in g_use.items() if v is not None}
    if g_use:
        add(
            "G's graph-command use on multi-hop items under the minimum",
            'Report "the agent did not use the graph", not "the graph did not help"',
            any(v < t["graph_use_min"] for v in g_use.values()),
            ", ".join(f"{m}: {100 * v:.0f}%" for m, v in sorted(g_use.items())),
        )

    n_ns = per_model("N_vs_NS")
    n_stale = {m: s.get("stale_rate_probes") for m, s in (arm_stats.get("N") or {}).items()}
    n_stale = {m: v for m, v in n_stale.items() if v is not None}
    if n_ns and n_stale:
        safe = all(abs(c["diff_pts"]) <= t["equivalence_pts"] for c in n_ns.values()) and all(
            v <= t["stale_rate_max"] for v in n_stale.values()
        )
        stale_txt = ", ".join(f"{m}: {100 * v:.1f}%" for m, v in sorted(n_stale.items()))
        add("N within the band of NS and stale rate on probes at most the maximum", "Notes alone are safe to export",
            safe, f"{_fmt(n_ns)}; stale {stale_txt}")  # fmt: skip
    if n_stale:
        add("N's stale rate on probes above the maximum", "Source pointers stay required in every export",
            any(v > t["stale_rate_max"] for v in n_stale.values()),
            ", ".join(f"{m}: {100 * v:.1f}%" for m, v in sorted(n_stale.items())))  # fmt: skip

    k_ns = per_model("K_vs_NS")
    if k_ns:
        add("K within the band of NS", "Agentic search adds little here; say so",
            all(abs(c["diff_pts"]) <= t["equivalence_pts"] for c in k_ns.values()), _fmt(k_ns))  # fmt: skip

    cites = {
        f"{arm}/{m}": s.get("wrong_citation_rate")
        for arm, by_model in arm_stats.items()
        for m, s in by_model.items()
        if s.get("wrong_citation_rate") is not None
    }
    over = sorted(k for k, v in cites.items() if v > t["wrong_citation_max"])
    if cites:
        add(
            "Wrong citations above the maximum in any arm",
            "Name them in the report",
            bool(over),
            ", ".join(over) or "none",
        )
    return out


def _fmt(by_model: Mapping[str, Mapping[str, Any]]) -> str:
    parts = []
    for m, c in sorted(by_model.items()):
        tok = f", tokens {c['token_ratio']}x" if c.get("token_ratio") is not None else ""
        parts.append(
            f"{m}: {c['diff_pts']:+.1f} pts [{c['ci_low_pts']:+.1f}, {c['ci_high_pts']:+.1f}], n={c['n']}{tok}"
        )
    return "; ".join(parts)
