"""Item checks and the owner's two review sheets (plan: "Gold answers").

- :func:`check_items`: automatic checks on a drafted set: the answer given away in the
  question (gold path or title named, or a long phrase copied from the gold note), gold
  paths missing at ``as_of_sha``, and the mix by type, origin and probe.
- :func:`audit_sheet`: the stratified sample of items (plus every flagged one) for the owner
  to mark ``right``, ``wrong`` or ``fix``; :func:`apply_audit_labels` writes the marks back.
- :func:`answer_sheet`: blinded answers from a pilot run on the audited items, for the owner
  to mark pass or fail; the judge must agree with those marks before its scores count.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scout import safe_write

from ..checks.track_r import strip_backend_revealing_text
from ..checks.vault_eval import leakage_flags, stratified_sample
from ..track_r_golden import refuse_public_repo_destination
from .config import VaultEvalConfig
from .items import EvalItem, load_items, summarize_items, write_items

_TITLE = re.compile(r"^name:\s*(.+)$|^#\s+(.+)$", re.MULTILINE)


def _note_text(vault: Path, sha: str, rel: str) -> str | None:
    if (vault / ".git").exists() and sha and sha != "working-tree":
        proc = subprocess.run(
            ["git", "-C", str(vault), "show", f"{sha}:{rel}"], capture_output=True, text=True, check=False
        )
        return proc.stdout if proc.returncode == 0 else None
    path = vault / rel
    return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else None


def check_items(items: Sequence[EvalItem], vault: Path, *, config: VaultEvalConfig) -> dict[str, Any]:
    flagged: dict[str, list[str]] = {}
    for it in items:
        flags: list[str] = []
        texts, titles = [], []
        for rel in it.gold_paths:
            if any(
                Path(rel).match(g.replace("/**", "/*")) or rel.startswith(g.rstrip("*"))
                for g in config.question_scope_exclude
            ):
                flags.append(f"gold path {rel} is outside the question scope")
            text = _note_text(vault, it.as_of_sha, rel)
            if text is None:
                flags.append(f"gold path {rel} is missing at {it.as_of_sha[:12]}")
                continue
            texts.append(text)
            titles += [m.group(1) or m.group(2) for m in _TITLE.finditer(text)][:2]
        flags += leakage_flags(
            it.question, gold_paths=it.gold_paths, gold_titles=titles, gold_texts=texts, names_anchor=it.names_anchor
        )
        if it.qtype == "multi_hop" and not it.names_anchor and (it.hops or 0) < 3:
            flags.append("an unanchored multi-hop item should need three or more hops")
        if it.cut not in config.cut_points:
            flags.append(f"cut {it.cut} is not one of the configured cut points")
        if flags:
            flagged[it.id] = flags
    summary = summarize_items(items)
    mix: list[str] = []
    for qtype, n in summary["by_qtype"].items():
        if qtype not in ("abstention", "multi_hop") and n < 20:
            mix.append(f"only {n} {qtype} items (the plan wants at least 20)")
    return {"summary": summary, "flagged": flagged, "mix_warnings": mix}


def audit_sheet(items: Sequence[EvalItem], flagged: Sequence[str], *, config: VaultEvalConfig) -> list[dict[str, Any]]:
    strata = {it.id: f"{it.origin}/{it.qtype}" for it in items if not it.held_out}
    sample = set(stratified_sample(strata, config.audit.sample_size, seed=config.audit.seed))
    rows = []
    for it in items:
        if it.id in sample or it.id in flagged:
            rows.append(
                {
                    "id": it.id,
                    "why": "sample" if it.id in sample else "flagged",
                    "question": it.question,
                    "gold_facts": [f.text for f in it.gold_facts],
                    "superseded": list(it.superseded),
                    "gold_paths": list(it.gold_paths),
                    "source_refs": list(it.source_refs),
                    "label": "",
                    "comment": "",
                }
            )
    return rows


def write_sheet(path: Path, rows: Sequence[dict[str, Any]]) -> Path:
    refuse_public_repo_destination(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    safe_write.atomic_write_text(path, body, mode=0o600)
    return path


def apply_audit_labels(items_file: Path, sheet: Path) -> dict[str, int]:
    """Copy ``right``/``wrong``/``fix`` marks from a filled audit sheet onto the items."""
    labels: dict[str, str] = {}
    for line in sheet.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            label = str(row.get("label") or "").strip().lower()
            if label:
                if label not in ("right", "wrong", "fix"):
                    raise ValueError(f"{row.get('id')}: label must be right, wrong or fix, got {label!r}")
                labels[str(row["id"])] = label
    import dataclasses

    items = load_items(items_file, drop_wrong=False)
    updated = [dataclasses.replace(it, audit_label=labels.get(it.id, it.audit_label)) for it in items]
    write_items(items_file, updated)
    return {k: sum(1 for v in labels.values() if v == k) for k in ("right", "wrong", "fix")}


def answer_sheet(run_dir: Path, items: Sequence[EvalItem]) -> list[dict[str, Any]]:
    """Blinded answers on audited items from a run, for the owner's pass or fail."""
    by_id = {it.id: it for it in items if it.audit_label in ("right", "fix")}
    rows = []
    for line in (run_dir / "rows.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        it = by_id.get(row["id"])
        if it is None or not row.get("scored") or row.get("pass", 1) != 1:
            continue
        answer_path = run_dir / "samples" / f"{row['id']}-{row['arm']}-{row['model']}-p1" / "answer.txt"
        answer = answer_path.read_text(encoding="utf-8") if answer_path.is_file() else ""
        rows.append(
            {
                "sample": row["sample"],
                "question": it.question,
                "gold_facts": [f.text for f in it.gold_facts],
                "answer": strip_backend_revealing_text(answer),
                "pass": None,
            }
        )
    rows.sort(key=lambda r: r["sample"])
    return rows
