"""Freeze the item file, models and thresholds before the first full run.

The plan's rules are set before the run and applied as written. :func:`freeze` writes a
manifest with the item file's SHA-256, the whole config (thresholds included) and the exact
model IDs; a full run refuses to start unless the manifest still matches.

Freezing also applies the gold-answer rule: if more than ``audit.max_wrong_share`` of the
owner's audit sample is marked ``wrong``, the set must be redrafted before any run.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scout import safe_write

from ..track_r_golden import refuse_public_repo_destination
from .config import VaultEvalConfig
from .items import item_file_sha256, load_items, summarize_items

_EXACT_MODEL = re.compile(r"^claude-[a-z0-9][a-z0-9.\-]*$")


def _require_exact(model: str, what: str) -> None:
    if not _EXACT_MODEL.match(model):
        raise ValueError(f"{what} {model!r} must be an exact model ID (claude-…), not an alias, at the freeze")


def audit_outcome(items_file: Path, config: VaultEvalConfig) -> dict[str, Any]:
    items = load_items(items_file, drop_wrong=False)
    labelled = [it for it in items if it.audit_label is not None]
    wrong = sum(1 for it in labelled if it.audit_label == "wrong")
    share = wrong / len(labelled) if labelled else None
    return {
        "labelled": len(labelled),
        "wrong": wrong,
        "fix": sum(1 for it in labelled if it.audit_label == "fix"),
        "wrong_share": round(share, 4) if share is not None else None,
        "max_wrong_share": config.audit.max_wrong_share,
        "redraft_needed": share is not None and share > config.audit.max_wrong_share,
        "sample_complete": len(labelled) >= min(config.audit.sample_size, len(items)),
    }


def freeze(
    items_file: Path, out: Path, *, config: VaultEvalConfig, allow_incomplete_audit: bool = False
) -> dict[str, Any]:
    refuse_public_repo_destination(out)
    for m in config.models:
        _require_exact(m, "model")
    _require_exact(config.judge_model, "judge_model")
    audit = audit_outcome(items_file, config)
    if audit["redraft_needed"]:
        raise ValueError(
            f"{audit['wrong']} of {audit['labelled']} audited items are wrong (over "
            f"{100 * config.audit.max_wrong_share:.0f}%): redraft the set before any run"
        )
    if not audit["sample_complete"] and not allow_incomplete_audit:
        raise ValueError(
            f"only {audit['labelled']} items carry the owner's audit label; the sample is "
            f"{config.audit.sample_size}. Finish it, or pass --allow-incomplete-audit"
        )
    items = load_items(items_file)
    manifest = {
        "schema_version": 1,
        "frozen_at": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "items_sha256": item_file_sha256(items_file),
        "items": summarize_items(items),
        "audit": audit,
        "models": list(config.models),
        "judge_model": config.judge_model,
        "config": config.to_dict(),
    }
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_write.atomic_write_text(out, json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", mode=0o600)
    return manifest


def check_manifest(path: Path, *, items_file: Path, config: VaultEvalConfig, models: Sequence[str]) -> dict[str, Any]:
    """The manifest, after checking that the items, config and models are the frozen ones."""
    manifest = json.loads(path.read_text(encoding="utf-8"))
    problems = []
    if manifest.get("items_sha256") != item_file_sha256(items_file):
        problems.append("the item file changed since the freeze")
    if manifest.get("config") != config.to_dict():
        problems.append("the settings changed since the freeze")
    if list(models) != list(manifest.get("models") or []):
        problems.append(f"models {list(models)} differ from the frozen {manifest.get('models')}")
    if problems:
        raise ValueError("the run doesn't match the frozen manifest: " + "; ".join(problems))
    return manifest
