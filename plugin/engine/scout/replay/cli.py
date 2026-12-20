"""scoutctl replay: play a real run back in about 20 seconds, in the terminal or as an animated SVG.

Top-level imports stay minimal (Typer + stdlib); the work is imported inside each command so scoutctl
startup is unaffected (tests/perf/test_no_heavy_imports.py).
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import typer

app = typer.Typer(
    help="Play a real run back in about 20 seconds: what it read, the claims it wrote, its commit.",
    invoke_without_command=True,
)

SHARE_NOTICE = (
    "This replay holds text from your vault: claim lines, note names, item titles and commit subjects. "
    "Read it before you share it."
)

SECONDS = typer.Option(20.0, "--seconds", min=1.0, help="How long the playback takes.")
SVG = typer.Option(None, "--svg", help="Write the replay as an animated SVG here instead of playing it.")


def _out(events: list, seconds: float, svg: Path | None) -> None:
    from scout import safe_write
    from scout.replay.render import play, to_svg

    if svg is not None:
        svg.parent.mkdir(parents=True, exist_ok=True)
        safe_write.atomic_write_text(svg, to_svg(events, seconds=seconds))
        typer.echo(f"wrote {svg}")
        return
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    width = shutil.get_terminal_size((100, 24)).columns
    try:
        play(events, seconds=seconds, out=sys.stdout, color=color, width=width)
    except BrokenPipeError:
        # `scoutctl replay | head`: stop quietly, and keep Python from complaining on exit
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        raise typer.Exit(0) from None


def _latest(data_dir: Path | None, run_id: str | None) -> list:
    from scout import paths
    from scout.replay.derive import derive_latest_run

    try:
        return derive_latest_run(paths.data_dir(data_dir), run_id)
    except (LookupError, OSError) as exc:
        typer.echo(f"scoutctl replay: {exc}", err=True)
        raise typer.Exit(1) from None


@app.callback()
def replay(
    ctx: typer.Context,
    run_id: str | None = typer.Option(None, "--run", help="Replay this run (a run id from `scoutctl runs`)."),
    seconds: float = SECONDS,
    svg: Path | None = SVG,
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
) -> None:
    """Replay the vault's latest run that finished and made a commit."""
    if ctx.invoked_subcommand is None:
        _out(_latest(data_dir, run_id), seconds, svg)
        if svg is not None:
            typer.echo(SHARE_NOTICE, err=True)


@app.command("record")
def record(
    output: Path = typer.Option(..., "-o", "--output", help="Where to write the events file (replay.jsonl)."),
    eval_result: Path | None = typer.Option(None, "--eval-result", help="An eval-harness sample directory."),
    run_id: str | None = typer.Option(None, "--run", help="A run of the vault (default: the latest with a commit)."),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
) -> None:
    """Write a run's replay events to a file, to play later or commit."""
    from scout.replay.derive import derive_eval_result
    from scout.replay.events import write_events

    if eval_result is not None:
        try:
            events = derive_eval_result(eval_result)
        except (LookupError, OSError) as exc:
            typer.echo(f"scoutctl replay: {exc}", err=True)
            raise typer.Exit(1) from None
    else:
        events = _latest(data_dir, run_id)
    write_events(output, events)
    typer.echo(f"wrote {len(events)} events to {output}")
    if eval_result is None:
        typer.echo(SHARE_NOTICE, err=True)


@app.command("play")
def play_file(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, help="An events file from `scoutctl replay record`."),
    seconds: float = SECONDS,
    svg: Path | None = SVG,
) -> None:
    """Play an events file."""
    from scout.replay.events import read_events

    try:
        events = read_events(file)
    except (ValueError, OSError) as exc:
        typer.echo(f"scoutctl replay: {exc}", err=True)
        raise typer.Exit(1) from None
    _out(events, seconds, svg)
