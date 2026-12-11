"""``eval.sh vault-eval-*`` subcommands. Each prints its plan; commands that start sessions wait for Enter.

Order on the owner's computer (see the plan's "Steps and where they run"):

1. ``vault-eval-config``: write the settings file with the suggested defaults, then edit it.
2. ``vault-eval-export``: raw sources into an owner-only folder.
3. ``vault-eval-corpus``: one raw corpus per cut point.
4. Draft items (outside this harness for now), then ``vault-eval-check`` for the automatic
   checks and the audit sheet; ``vault-eval-apply-labels`` once the owner has marked it.
5. ``vault-eval-run --dry-run --held-out only``: the pilot on the extra items.
6. ``vault-eval-answer-sheet`` from the pilot, marked by the owner, for judge calibration.
7. ``vault-eval-freeze``, then ``vault-eval-run --manifest …`` for the full run.
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

DATA_ROOT = Path.home() / ".scout-worktrees" / "vault-eval-data"


def _err(msg: str) -> int:
    print(f"eval: {msg}", file=sys.stderr)
    return 2


def _config(args: argparse.Namespace):
    from .config import load_config

    return load_config(Path(args.config).expanduser() if getattr(args, "config", None) else None)


def cmd_config(args: argparse.Namespace) -> int:
    from scout import safe_write

    from .config import default_config_yaml

    text = default_config_yaml()
    if not args.out:
        print(text, end="")
        return 0
    out = Path(args.out).expanduser()
    if out.exists() and not args.force:
        return _err(f"{out} exists; pass --force to replace it")
    out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    safe_write.atomic_write_text(out, text, mode=0o600)
    print(f"Wrote the default settings to {out}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    from .export import CONNECTOR_SOURCES, export_github, export_via_claude, import_jsonl, prepare_out_dir

    try:
        cfg = _config(args)
        out = prepare_out_dir(Path(args.out))
    except (PermissionError, ValueError) as exc:
        return _err(str(exc))
    since = args.since or cfg.window_start
    until = args.until or cfg.window_end
    if args.import_dir:
        summary = import_jsonl(Path(args.import_dir).expanduser(), out, cfg.raw_sources)
        print(json.dumps({"imported": summary}, indent=2))
        return 0
    sources = [s.strip() for s in (args.sources or ",".join(cfg.raw_sources)).split(",") if s.strip()]
    unknown = sorted(set(sources) - set(cfg.raw_sources))
    if unknown:
        return _err(f"unknown or disabled source(s): {', '.join(unknown)}")
    connector = [s for s in sources if s in CONNECTOR_SOURCES]
    real_claude = args.claude or shutil.which("claude")
    if connector and not real_claude:
        return _err("no claude on PATH (or pass --claude PATH)")
    from .export import weeks

    n_weeks = len(weeks(since, until))
    print(f"Raw export {since} to {until} into {out} (owner-only).")
    if "github" in sources:
        print("- github: through gh api (no model).")
    if connector:
        n = n_weeks * len(connector)
        print(
            f"- {', '.join(connector)}: {n} headless sessions ({n_weeks} weeks each) on {args.model} via your Claude "
            f"login, each allowed only that connector and a staging folder, capped at ${args.budget} a session "
            f"(at most ${n * float(args.budget):.2f})."
        )
        print(f"- Slack scope: {cfg.slack}")
    if connector and not args.yes:
        input("Press Enter to start, Ctrl-C to cancel: ")
    results = []
    if "github" in sources:
        results.append(export_github(out, since=since, until=until, gh=args.gh))
    for source in connector:
        results.append(
            export_via_claude(
                source,
                out,
                since=since,
                until=until,
                config=cfg,
                real_claude=real_claude or "",
                model=args.model,
                budget=args.budget,
            )  # fmt: skip
        )
    print(json.dumps({"export": results}, indent=2))
    return 1 if any(r.get("problems") for r in results) else 0


def cmd_corpus(args: argparse.Namespace) -> int:
    from .corpus import build_raw_corpus, load_records

    try:
        cfg = _config(args)
        records = load_records(Path(args.export).expanduser().resolve(), cfg.raw_sources)
        out = Path(args.out).expanduser().resolve()
        cuts = [args.cut] if args.cut else list(cfg.cut_points)
        summaries = [build_raw_corpus(records, out / cut, cut=cut, config=cfg) for cut in cuts]
    except (PermissionError, ValueError, FileNotFoundError) as exc:
        return _err(str(exc))
    print(json.dumps({"corpora": summaries}, indent=2))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    from .check import audit_sheet, check_items, write_sheet
    from .items import load_items

    try:
        cfg = _config(args)
        items = load_items(Path(args.items).expanduser(), drop_wrong=False)
        result = check_items(items, Path(args.vault).expanduser().resolve(), config=cfg)
        if args.sheet:
            rows = audit_sheet(items, list(result["flagged"]), config=cfg)
            write_sheet(Path(args.sheet).expanduser(), rows)
            result["sheet"] = {"path": str(args.sheet), "rows": len(rows)}
    except (PermissionError, ValueError) as exc:
        return _err(str(exc))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result["flagged"] else 0


def cmd_apply_labels(args: argparse.Namespace) -> int:
    from .check import apply_audit_labels

    try:
        counts = apply_audit_labels(Path(args.items).expanduser(), Path(args.sheet).expanduser())
    except (PermissionError, ValueError) as exc:
        return _err(str(exc))
    print(json.dumps({"labels": counts}))
    return 0


def cmd_freeze(args: argparse.Namespace) -> int:
    from .manifest import freeze

    try:
        manifest = freeze(
            Path(args.items).expanduser().resolve(), Path(args.out).expanduser(), config=_config(args),
            allow_incomplete_audit=args.allow_incomplete_audit,
        )  # fmt: skip
    except (PermissionError, ValueError) as exc:
        return _err(str(exc))
    print(
        f"Froze {manifest['items']['total']} items ({manifest['items_sha256'][:12]}) with models {manifest['models']}"
    )
    return 0


def cmd_answer_sheet(args: argparse.Namespace) -> int:
    from .check import answer_sheet, write_sheet
    from .items import load_items

    try:
        rows = answer_sheet(Path(args.run).expanduser(), load_items(Path(args.items).expanduser()))
        write_sheet(Path(args.out).expanduser(), rows)
    except (PermissionError, ValueError, FileNotFoundError) as exc:
        return _err(str(exc))
    print(f"Wrote {len(rows)} answers to mark pass (true) or fail (false) to {args.out}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    from scout import safe_write

    from ..runner import LoginRequired
    from ..track_r_golden import refuse_public_repo_destination
    from .arms import parse_vault_arms
    from .items import load_items
    from .runner import DEFAULT_RESULTS, plan_sessions, run_vault_eval, select_items

    try:
        cfg = _config(args)
        arms = parse_vault_arms(args.arms)
        models = [m.strip() for m in args.models.split(",")] if args.models else list(cfg.models)
        results_root = Path(args.results).expanduser() if args.results else DEFAULT_RESULTS
        refuse_public_repo_destination(results_root)
        if args.report:
            refuse_public_repo_destination(Path(args.report))
        if not args.dry_run and not args.manifest:
            return _err("a full run needs --manifest (from vault-eval-freeze); use --dry-run for a trial")
        items_path = Path(args.items).expanduser()
        preview = select_items(
            load_items(items_path), ids=args.id, qtypes=args.qtype, held_out=args.held_out, limit=args.limit
        )
    except (PermissionError, ValueError) as exc:
        return _err(str(exc))
    if not preview:
        return _err("no vault eval items matched the filters")
    real_claude = args.claude or shutil.which("claude")
    if not real_claude:
        return _err("no claude on PATH (or pass --claude PATH)")
    repeat_items = min(cfg.repeats.subset_size, len(preview)) if args.repeats else 0
    plan = plan_sessions(
        len(preview), arms, models, repeat_items=repeat_items, extra_passes=cfg.repeats.extra_passes,
        judge_mode=args.judge, config=cfg,
    )  # fmt: skip
    print(
        f"Will start {plan['answer_sessions']} answer sessions ({len(preview)} items x arms "
        f"{','.join(a.id for a in arms)} x models {','.join(models)}, interleaved) and {plan['judge_sessions']} "
        f"judge sessions on your Claude login. Ceiling ${plan['ceiling_usd']:.2f} at the per-session caps."
    )
    if not args.yes:
        input("Press Enter to start, Ctrl-C to cancel: ")
    cli_version = args.cli_version or _cli_version(real_claude)
    try:
        report = run_vault_eval(
            items_path, config=cfg, vault_repo=Path(args.vault), raw_root=Path(args.raw), arms=arms, models=models,
            real_claude=real_claude, results_root=results_root, judge_mode=args.judge,
            manifest_path=Path(args.manifest).expanduser() if args.manifest else None,
            require_manifest=not args.dry_run, ids=args.id, qtypes=args.qtype, held_out=args.held_out,
            limit=args.limit, repeats=args.repeats,
            owner_labels_path=Path(args.owner_labels).expanduser() if args.owner_labels else None,
            allow_over_cap=args.allow_over_cap, extra_pythonpath=args.extra_pythonpath, cli_version=cli_version,
        )  # fmt: skip
    except LoginRequired as exc:
        return _err(str(exc))
    except (PermissionError, ValueError, FileNotFoundError, RuntimeError) as exc:
        return _err(str(exc))
    summary = report.pop("summary_text")
    if args.report:
        out = Path(args.report).expanduser()
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        safe_write.atomic_write_text(out, json.dumps(report, indent=2, ensure_ascii=False) + "\n", mode=0o600)
    print(summary)
    print(f"Report: {report['run_dir']}/vault-eval-report.json")
    return 0


def _cli_version(claude: str) -> str:
    done = subprocess.run([claude, "--version"], capture_output=True, text=True, timeout=60, check=False)
    return done.stdout.strip().splitlines()[0] if done.stdout.strip() else "unknown"


def add_parsers(sub: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Register the ``vault-eval-*`` subcommands on ``eval.sh``."""
    data = DATA_ROOT

    p = sub.add_parser("vault-eval-config", help="print or write the vault eval settings with their defaults")
    p.add_argument("--out", help="write the settings here instead of printing them")
    p.add_argument("--force", action="store_true", help="replace an existing file")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("vault-eval-export", help="export raw sources into an owner-only folder (your computer)")
    p.add_argument("--out", default=str(data / "export"), help="owner-only export folder outside any repo")
    p.add_argument("--config", help="settings YAML (default: built-in defaults)")
    p.add_argument("--since", help="first day (default: the window start)")
    p.add_argument("--until", help="last day (default: the window end)")
    p.add_argument("--sources", help="comma-separated: granola,slack,gmail,linear,github (default: all)")
    p.add_argument("--model", default="sonnet", help="model for the connector sessions (default sonnet)")
    p.add_argument("--budget", default="2.00", help="max USD per connector session (default 2.00)")
    p.add_argument("--gh", default="gh", help="the GitHub CLI binary")
    p.add_argument("--import", dest="import_dir", help="file <source>.jsonl records from this folder instead")
    p.add_argument("--yes", action="store_true", help="don't wait for Enter after printing the plan")
    p.add_argument("--claude", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("vault-eval-corpus", help="build one raw corpus per cut point from an export")
    p.add_argument("--export", default=str(data / "export"), help="the export folder")
    p.add_argument("--out", default=str(data / "raw"), help="owner-only corpus root (one folder per cut)")
    p.add_argument("--cut", help="build only this cut point")
    p.add_argument("--config", help="settings YAML")
    p.set_defaults(func=cmd_corpus)

    p = sub.add_parser("vault-eval-check", help="check drafted items and write the owner's audit sheet")
    p.add_argument("--items", required=True, help="owner-only items JSONL")
    p.add_argument("--vault", required=True, help="the Scout vault git repo")
    p.add_argument("--sheet", help="write the audit sheet (sample plus flagged items) here")
    p.add_argument("--config", help="settings YAML")
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("vault-eval-apply-labels", help="copy right/wrong/fix marks from the audit sheet")
    p.add_argument("--items", required=True)
    p.add_argument("--sheet", required=True)
    p.set_defaults(func=cmd_apply_labels)

    p = sub.add_parser("vault-eval-freeze", help="freeze items, models and thresholds before the full run")
    p.add_argument("--items", required=True)
    p.add_argument("--out", required=True, help="owner-only manifest path")
    p.add_argument("--config", help="settings YAML (models must be exact IDs)")
    p.add_argument("--allow-incomplete-audit", action="store_true", help="freeze before the audit sample is done")
    p.set_defaults(func=cmd_freeze)

    p = sub.add_parser("vault-eval-run", help="run the vault eval: items x models x arms, judged and reported")
    p.add_argument("--items", required=True, help="owner-only items JSONL")
    p.add_argument("--vault", required=True, help="the Scout vault git repo")
    p.add_argument("--raw", default=str(data / "raw"), help="corpus root from vault-eval-corpus")
    p.add_argument("--config", help="settings YAML")
    p.add_argument("--manifest", help="the frozen manifest (required unless --dry-run)")
    p.add_argument("--dry-run", action="store_true", help="a trial run without a manifest; its rules don't count")
    p.add_argument("--arms", default="N,S,NS,G,K", help="comma-separated arms (default N,S,NS,G,K)")
    p.add_argument("--models", help="comma-separated models (default: the settings' models)")
    p.add_argument("--judge", choices=("model", "heuristic"), default="model", help="judge mode (default model)")
    p.add_argument("--id", action="append", help="run only this item (repeatable)")
    p.add_argument("--qtype", action="append", help="run only this question type (repeatable)")
    p.add_argument("--held-out", choices=("exclude", "only", "include"), default="exclude",
                   help="the pilot's extra items: exclude (default), only or include")  # fmt: skip
    p.add_argument("--limit", type=int, help="run only the first N matching items")
    p.add_argument("--repeats", action="store_true", help="add the extra passes on the repeat subset")
    p.add_argument("--owner-labels", help="the owner's marked answer sheet, for judge agreement")
    p.add_argument("--results", help="owner-only results root (default ~/.scout-worktrees/vault-eval-data/runs)")
    p.add_argument("--report", help="also write the report JSON here (outside any repo)")
    p.add_argument("--allow-over-cap", action="store_true", help="start even if the ceiling passes the spend cap")
    p.add_argument("--yes", action="store_true", help="don't wait for Enter after printing the plan")
    p.add_argument("--extra-pythonpath", help="extra PYTHONPATH (e.g. relate-db site-packages) for arm G")
    p.add_argument("--claude", help=argparse.SUPPRESS)
    p.add_argument("--cli-version", help=argparse.SUPPRESS)
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("vault-eval-answer-sheet", help="blinded pilot answers for the owner to mark pass or fail")
    p.add_argument("--run", required=True, help="a vault-eval run folder")
    p.add_argument("--items", required=True)
    p.add_argument("--out", required=True, help="owner-only sheet path")
    p.set_defaults(func=cmd_answer_sheet)
