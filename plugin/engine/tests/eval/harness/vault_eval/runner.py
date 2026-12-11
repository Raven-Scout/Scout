"""Run the vault eval: every item on every model and arm, interleaved per item, then judge and report.

The answering sessions reuse the Track R runner (:func:`~tests.eval.harness.track_r_runner.run_headless_session`
and its worktree preparation): no connectors under ``--strict-mcp-config``, read-only tools,
the ``kb-read-gate`` hook, a detached worktree at each item's ``as_of_sha``, a per-session budget
and timeout. Results go to an owner-only folder outside any repo.

Folders per ``(as_of_sha, exclude_paths, cut)``:

- ``notes/``: the vault worktree for N (no raw sources);
- ``both/``: a second vault worktree with ``raw-sources/`` for the cut copied in, for NS, G and K;
- ``sources/``: ``raw-sources/`` alone for S (plus ``knowledge-base/sources/`` when the config
  counts Scout's write-ups as sources).
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as dt
import hashlib
import json
import os
import random
import shutil
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from scout import safe_write
from scout.kb.read import visibility_map

from ..checks.vault_eval import (
    citation_check,
    cited_items,
    grade_answer,
    graph_use,
    stratified_sample,
)
from ..track_r_golden import refuse_public_repo_destination
from ..track_r_runner import (
    _cleanup_worktree,
    _prepare_worktree,
    _PreparedWorktree,
    _stage_arm_on_worktree,
    _with_extra_sys_path,
    run_headless_session,
    track_r_allowed_tools,
)
from .arms import NO_TOOLS, VaultArm, build_prompt, sources_allowed_tools
from .bm25 import format_passages, passages_for, rank_bm25
from .config import VaultEvalConfig
from .corpus import RAW_DIR, load_index, normalize_refs_in
from .items import EvalItem, item_file_sha256, load_items
from .judge import judge_answer
from .manifest import check_manifest
from .report import build_report, format_summary

DEFAULT_RESULTS = Path.home() / ".scout-worktrees" / "vault-eval-data" / "runs"
REPORT_NAME = "vault-eval-report.json"


@dataclasses.dataclass
class _Folders:
    notes: _PreparedWorktree | None
    both: _PreparedWorktree | None
    sources: Path | None
    k_passages: list[Any]


def plan_sessions(
    n_items: int,
    arms: Sequence[VaultArm],
    models: Sequence[str],
    *,
    repeat_items: int = 0,
    extra_passes: int = 0,
    judge_mode: str = "model",
    config: VaultEvalConfig,
) -> dict[str, Any]:
    """How many sessions a run starts and the most it can cost at the per-session caps."""
    answers = (n_items + repeat_items * extra_passes) * len(arms) * len(models)
    judges = answers if judge_mode == "model" else 0
    ceiling = answers * float(config.budget_usd) + judges * float(config.judge_budget_usd)
    return {
        "answer_sessions": answers,
        "judge_sessions": judges,
        "ceiling_usd": round(ceiling, 2),
        "spend_cap_usd": config.spend_cap_usd,
        "over_cap": ceiling > config.spend_cap_usd,
    }


def select_items(
    items: Sequence[EvalItem],
    *,
    ids: Sequence[str] | None = None,
    qtypes: Sequence[str] | None = None,
    held_out: str = "exclude",
    limit: int | None = None,
) -> list[EvalItem]:
    """Filter items. ``held_out``: ``exclude`` (scored set), ``only`` (the pilot extras) or ``include``."""
    out = list(items)
    if held_out == "exclude":
        out = [it for it in out if not it.held_out]
    elif held_out == "only":
        out = [it for it in out if it.held_out]
    elif held_out != "include":
        raise ValueError("held_out must be exclude, only or include")
    if ids:
        wanted = set(ids)
        out = [it for it in out if it.id in wanted]
    if qtypes:
        allowed = set(qtypes)
        out = [it for it in out if it.qtype in allowed]
    if limit is not None:
        out = out[: max(0, limit)]
    return out


def _copy_raw(raw_root: Path, cut: str, dest: Path) -> None:
    src = raw_root / cut / RAW_DIR
    if not src.is_dir():
        raise FileNotFoundError(f"no raw corpus for cut {cut} at {src}: run `eval.sh vault-eval-corpus` first")
    target = dest / RAW_DIR
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(src, target)
    for root, dirs, files in os.walk(target):
        os.chmod(root, 0o700)
        for name in files:
            os.chmod(Path(root) / name, 0o600)
        del dirs  # walk continues on its own


def _vault_documents(wt: Path, reader: str, exclude: Sequence[str]) -> list[tuple[str, str]]:
    """Notes the reader may see, as ``(path, text)``, for arm K's passages."""
    labels = visibility_map(wt, reader, ["knowledge-base/**", "action-items/**"], who="vault-eval")
    out = []
    for rel in sorted(labels):
        if rel in exclude or not rel.endswith(".md"):
            continue
        path = wt / rel
        if path.is_file():
            out.append((rel, path.read_text(encoding="utf-8", errors="replace")))
    return out


def _raw_documents(folder: Path) -> list[tuple[str, str]]:
    root = folder / RAW_DIR
    out = []
    for path in sorted(root.rglob("*.md")):
        if path.name == "README.md":
            continue
        out.append((str(path.relative_to(folder)), path.read_text(encoding="utf-8", errors="replace")))
    return out


def _prepare_folders(
    *,
    vault: Path,
    raw_root: Path,
    base: Path,
    sha: str,
    exclude: tuple[str, ...],
    cut: str,
    arms: Sequence[VaultArm],
    config: VaultEvalConfig,
) -> _Folders:
    ids = {a.id for a in arms}
    need_relate = "G" in ids
    notes = both = None
    sources = None
    passages: list[Any] = []
    if "N" in ids:
        notes = _prepare_worktree(
            vault, base / "notes", as_of_sha=sha, exclude_paths=exclude, reader=config.reader,
            need_relate=False, need_arm_c=False,
        )  # fmt: skip
    if ids & {"NS", "G", "K"} or (ids & {"S"} and config.sources_definition == "raw+kb-sources"):
        both = _prepare_worktree(
            vault, base / "both", as_of_sha=sha, exclude_paths=exclude, reader=config.reader,
            need_relate=need_relate, need_arm_c=False,
        )  # fmt: skip
        _copy_raw(raw_root, cut, both.path)
    if "S" in ids:
        sources = base / "sources"
        sources.mkdir(mode=0o700, parents=True, exist_ok=True)
        _copy_raw(raw_root, cut, sources)
        if config.sources_definition == "raw+kb-sources" and both is not None:
            kb_src = both.path / "knowledge-base" / "sources"
            if kb_src.is_dir():
                shutil.copytree(kb_src, sources / "knowledge-base" / "sources")
    if "K" in ids and both is not None:
        docs = _vault_documents(both.path, config.reader, exclude) + _raw_documents(both.path)
        passages = passages_for(docs)
    return _Folders(notes=notes, both=both, sources=sources, k_passages=passages)


def _folder_for(arm: VaultArm, f: _Folders) -> tuple[Path, _PreparedWorktree | None]:
    if arm.id == "N":
        assert f.notes is not None
        return f.notes.path, f.notes
    if arm.id == "S":
        assert f.sources is not None
        return f.sources, None
    assert f.both is not None
    return f.both.path, f.both


def _resolve_citations(answer: str, folder: Path, *, has_sources: bool) -> tuple[list[str], dict[str, str | None]]:
    cited = cited_items(answer)
    index = load_index(folder) if has_sources else {}
    resolved: dict[str, str | None] = {}
    prefix = f"{folder.resolve()}/"
    for c in cited:
        rel = c.replace(prefix, "").replace(f"{folder}/", "").lstrip("./")
        if rel.endswith(".md") and (folder / rel).is_file():
            resolved[c] = rel
            continue
        hit = None
        for ref in normalize_refs_in(c) or [c]:
            if ref in index:
                hit = index[ref]
                break
        resolved[c] = hit
    return cited, resolved


def _texts(folder: Path, paths: Sequence[str | None]) -> dict[str, str]:
    out: dict[str, str] = {}
    for rel in paths:
        if rel and (folder / rel).is_file():
            out[rel] = (folder / rel).read_text(encoding="utf-8", errors="replace")
    return out


def _sample_key(item_id: str, arm: str, model: str, pass_no: int) -> str:
    return hashlib.sha256(f"{item_id}|{arm}|{model}|{pass_no}".encode()).hexdigest()[:12]


def run_vault_eval(
    items_path: Path,
    *,
    config: VaultEvalConfig,
    vault_repo: Path,
    raw_root: Path,
    arms: Sequence[VaultArm],
    models: Sequence[str],
    real_claude: str,
    results_root: Path = DEFAULT_RESULTS,
    judge_mode: str = "model",
    manifest_path: Path | None = None,
    require_manifest: bool = True,
    ids: Sequence[str] | None = None,
    qtypes: Sequence[str] | None = None,
    held_out: str = "exclude",
    limit: int | None = None,
    repeats: bool = False,
    owner_labels_path: Path | None = None,
    allow_over_cap: bool = False,
    extra_pythonpath: str | None = None,
    cli_version: str = "",
    progress: bool = True,
) -> dict[str, Any]:
    """Run the eval and return the report (also written owner-only under the run folder)."""
    refuse_public_repo_destination(results_root)
    items_file = items_path.expanduser().resolve()
    manifest = None
    if manifest_path is not None:
        manifest = check_manifest(manifest_path, items_file=items_file, config=config, models=models)
    elif require_manifest:
        raise ValueError("a full run needs the frozen manifest (--manifest); pass --dry-run for a trial")

    items = select_items(load_items(items_file), ids=ids, qtypes=qtypes, held_out=held_out, limit=limit)
    if not items:
        raise ValueError("no vault eval items matched the filters")
    repeat_ids: list[str] = []
    if repeats and config.repeats.extra_passes > 0:
        repeat_ids = stratified_sample(
            {it.id: it.qtype for it in items}, config.repeats.subset_size, seed=config.repeats.seed
        )
    plan = plan_sessions(
        len(items), arms, models, repeat_items=len(repeat_ids),
        extra_passes=config.repeats.extra_passes if repeat_ids else 0, judge_mode=judge_mode, config=config,
    )  # fmt: skip
    if plan["over_cap"] and not allow_over_cap:
        raise ValueError(
            f"this run could cost up to ${plan['ceiling_usd']:.2f}, over the ${config.spend_cap_usd:.0f} cap; "
            "narrow it or pass --allow-over-cap"
        )

    results = results_root.expanduser().resolve()
    results.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(results, 0o700)
    run_dir = results / f"vault-eval-{time.strftime('%Y%m%d-%H%M%S')}"
    run_dir.mkdir(mode=0o700, parents=True, exist_ok=False)
    vault = vault_repo.expanduser().resolve()
    raw = raw_root.expanduser().resolve()

    folders: dict[tuple[str, tuple[str, ...], str], _Folders] = {}
    rows: list[dict[str, Any]] = []
    started = dt.datetime.now(dt.UTC)
    rng = random.Random(config.repeats.seed)
    try:
        with _with_extra_sys_path(extra_pythonpath):
            keys = list(dict.fromkeys((it.as_of_sha, it.exclude_paths, it.cut) for it in items))
            for n, (sha, excl, cut) in enumerate(keys):
                folders[(sha, excl, cut)] = _prepare_folders(
                    vault=vault, raw_root=raw, base=run_dir / "_folders" / f"f-{n:03d}-{sha[:12]}-{cut}",
                    sha=sha, exclude=excl, cut=cut, arms=arms, config=config,
                )  # fmt: skip
            passes = [(1, items)]
            for p in range(config.repeats.extra_passes if repeat_ids else 0):
                passes.append((p + 2, [it for it in items if it.id in set(repeat_ids)]))
            for pass_no, pass_items in passes:
                for idx, item in enumerate(pass_items, start=1):
                    f = folders[(item.as_of_sha, item.exclude_paths, item.cut)]
                    order = list(arms)
                    rng.shuffle(order)  # arm order varies per item so drift doesn't favour one arm
                    for model in models:
                        for arm in order:
                            if progress:
                                print(
                                    f"… pass {pass_no} [{idx}/{len(pass_items)}] {item.id} {model} arm {arm.id}",
                                    flush=True,
                                )
                            rows.append(
                                _run_sample(
                                    item,
                                    arm,
                                    model,
                                    pass_no=pass_no,
                                    folders=f,
                                    run_dir=run_dir,
                                    config=config,
                                    real_claude=real_claude,
                                    judge_mode=judge_mode,
                                    extra_pythonpath=extra_pythonpath,
                                )  # fmt: skip
                            )
    finally:
        for f in folders.values():
            for prep in (f.notes, f.both):
                if prep is not None:
                    _cleanup_worktree(vault, prep)
            if f.sources is not None:
                shutil.rmtree(f.sources, ignore_errors=True)

    owner_labels = _load_owner_labels(owner_labels_path) if owner_labels_path else None
    report = build_report(
        rows,
        items=items,
        config=config,
        models=models,
        arms=[a.id for a in arms],
        owner_labels=owner_labels,
        meta={
            "run_dir": str(run_dir),
            "started_at": started.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "items_sha256": item_file_sha256(items_file),
            "manifest": manifest,
            "dry_run": manifest is None,
            "judge_mode": judge_mode,
            "cli_version": cli_version,
            "plan": plan,
            "settings": config.to_dict(),
        },
    )
    safe_write.atomic_write_text(
        run_dir / "rows.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), mode=0o600
    )
    safe_write.atomic_write_text(
        run_dir / REPORT_NAME, json.dumps(report, indent=2, ensure_ascii=False) + "\n", mode=0o600
    )
    report["summary_text"] = format_summary(report)
    return report


def _load_owner_labels(path: Path) -> dict[str, bool]:
    """The owner's pass/fail on answers, ``{"sample": <key>, "pass": bool}`` per line."""
    out: dict[str, bool] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            out[str(row["sample"])] = bool(row["pass"])
    return out


def _run_sample(
    item: EvalItem,
    arm: VaultArm,
    model: str,
    *,
    pass_no: int,
    folders: _Folders,
    run_dir: Path,
    config: VaultEvalConfig,
    real_claude: str,
    judge_mode: str,
    extra_pythonpath: str | None,
) -> dict[str, Any]:
    key = _sample_key(item.id, arm.id, model, pass_no)
    sdir = run_dir / "samples" / f"{item.id}-{arm.id}-{model}-p{pass_no}"
    folder, prep = _folder_for(arm, folders)
    gold = [f.to_dict() for f in item.gold_facts]
    retrieved: list[str] = []
    if arm.agentic:
        prompt = build_prompt(arm, item.id, item.question)
        if prep is not None:
            _stage_arm_on_worktree(prep, arm.track_r_spec())
            tools = track_r_allowed_tools(folder)
            env = {
                "SCOUT_MODE": "research",
                "SCOUT_READER": config.reader,
                "SCOUT_DATA_DIR": str(folder),
                "SCOUT_KB_BACKEND": arm.track_r_spec().backend_kind,
                "SCOUT_KB_GRAPH_CONTEXT": "0",
                "SCOUT_EVAL_EXTRA_ALLOW_WRITE": os.pathsep.join(
                    [str(folder / ".scout-cache"), str(folder / ".scout-logs")]
                ),
            }
        else:
            tools = sources_allowed_tools(folder)
            env = {"SCOUT_MODE": "research", "SCOUT_READER": config.reader}
        cwd = folder
    else:
        ranked = rank_bm25(item.question, folders.k_passages, k=config.bm25_top_k)
        retrieved = list(dict.fromkeys(p.path for p, _ in ranked))
        prompt = build_prompt(arm, item.id, item.question, passages=format_passages(ranked))
        tools = list(NO_TOOLS)
        env = {}
        cwd = sdir / "cwd"
        cwd.mkdir(mode=0o700, parents=True, exist_ok=True)
    answer, _lines, metrics, aborted = run_headless_session(
        prompt=prompt, cwd=cwd, sample_dir=sdir, session_name=f"vault-eval-{item.id}-{arm.id}",
        allowed_tools=tools, real_claude=real_claude, model=model, budget=config.budget_usd,
        timeout_s=config.timeout_s, extra_env=env, extra_pythonpath=extra_pythonpath,
    )  # fmt: skip
    commands = [str(c.input.get("command", "")) for c in (metrics.calls if metrics else ()) if c.name == "Bash"]
    total_tokens = (
        metrics.input_tokens + metrics.output_tokens + metrics.cache_read_tokens + (metrics.cache_creation_tokens or 0)
        if metrics is not None
        else 0
    )
    row: dict[str, Any] = {
        "sample": key,
        "id": item.id,
        "arm": arm.id,
        "model": model,
        "pass": pass_no,
        "qtype": item.qtype,
        "origin": item.origin,
        "probe": item.probe,
        "cut": item.cut,
        "project": item.project,
        "answerable": item.answerable,
        "names_anchor": item.names_anchor,
        "aborted": aborted,
        "tool_calls": metrics.tool_call_count if metrics is not None else 0,
        "total_tokens": total_tokens,
        "cost_usd": metrics.cost_usd if metrics is not None else None,
        "duration_s": metrics.duration_s if metrics is not None else None,
        "served_model": metrics.model if metrics is not None else None,
        "graph_use": graph_use(commands),
        "k_retrieved": retrieved,
    }
    if aborted is not None:
        row.update(grade_answer(answerable=item.answerable, gold_facts=gold, verdict=None, probe=item.probe))
        _write_row(sdir, row)
        return row
    cited, resolved = _resolve_citations(answer, folder if arm.agentic else folders.both.path, has_sources=arm.sources)  # type: ignore[union-attr]
    texts = _texts(folder if arm.agentic else folders.both.path, list(resolved.values()))  # type: ignore[union-attr]
    wordings = [[f["text"], *f.get("accepted", [])] for f in gold if f.get("required", True)]
    citation = citation_check(cited, resolved, texts, wordings)
    verdict, judge_cost = judge_answer(
        mode=judge_mode, question=item.question, gold_facts=gold, superseded=item.superseded, answer=answer,
        answerable=item.answerable, sample_dir=sdir / "judge", real_claude=real_claude,
        model=config.judge_model, budget=config.judge_budget_usd,
    )  # fmt: skip
    row.update(
        grade_answer(answerable=item.answerable, gold_facts=gold, verdict=verdict, probe=item.probe, citation=citation)
    )
    row["citation"] = {**citation, "resolved": resolved}
    row["judge"] = judge_cost
    row["verdict"] = verdict
    with contextlib.suppress(OSError):
        safe_write.atomic_write_text(sdir / "answer.txt", answer, mode=0o600)
    _write_row(sdir, row)
    return row


def _write_row(sdir: Path, row: Mapping[str, Any]) -> None:
    sdir.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_write.atomic_write_text(sdir / "row.json", json.dumps(row, indent=2, ensure_ascii=False) + "\n", mode=0o600)
