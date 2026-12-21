"""scoutctl replay: play a recorded run back in about 20 seconds, in the terminal or as an animated SVG.

A recording is an events file made from a run of the eval harness, which works on a vault of invented data; the
README's replay is one (docs/demo/record-replay.sh).

Top-level imports stay minimal (Typer + stdlib); the work is imported inside each command so scoutctl
startup is unaffected (tests/perf/test_no_heavy_imports.py).
"""

from __future__ import annotations

import math
import os
import shutil
import sys
from pathlib import Path
from typing import NoReturn

import typer

app = typer.Typer(
    help="Play a recorded demo run back in about 20 seconds: what it read, the claims it wrote, its commit.",
    no_args_is_help=True,
)


def _finite(value: float) -> float:
    if not math.isfinite(value):
        raise typer.BadParameter("must be a number of seconds")
    return value


SECONDS = typer.Option(20.0, "--seconds", min=1.0, callback=_finite, help="How long the playback takes.")
SVG = typer.Option(None, "--svg", help="Write the replay as an animated SVG here instead of playing it.")
FORCE = typer.Option(False, "--force", help="Replace the output file if it exists.")


def _fail(message: object, code: int = 1) -> NoReturn:
    typer.echo(f"scoutctl replay: {message}", err=True)
    raise typer.Exit(code) from None


def _check_output(path: Path, *, force: bool) -> None:
    """Replay files are made by the owner, not from inside a scheduled run, and never over another file."""
    from scout import paths
    from scout.kb import live_run
    from scout.scripts.privacy_migrate import headless_reason

    why = headless_reason(os.environ)
    if not why:
        for vault in {p.resolve() for p in (paths.data_dir(), paths.default_vault())}:
            source = live_run.commit_source_now(vault) if vault.is_dir() else None
            if source is not None and source.runs:
                why = "a scheduled run is in progress and this may be part of it"
                break
    if why:
        _fail(f"refused: {why}. Only the owner writes replay files.", 2)
    if path.is_dir():
        _fail(f"{path} is a folder")
    if not force and (path.exists() or path.is_symlink()):
        _fail(f"{path} exists; add --force to replace it")


@app.command("record")
def record(
    eval_result: Path = typer.Option(..., "--eval-result", help="A sample directory made by the eval harness."),
    output: Path = typer.Option(..., "-o", "--output", help="Where to write the events file (replay.jsonl)."),
    force: bool = FORCE,
) -> None:
    """Turn an eval-harness run into an events file."""
    from scout.replay.derive import derive_eval_result
    from scout.replay.events import write_events

    _check_output(output, force=force)
    try:
        events = derive_eval_result(eval_result)
    except (LookupError, OSError) as exc:
        _fail(exc)
    try:
        write_events(output, events)
    except OSError as exc:
        _fail(f"can't write {output}: {exc.strerror or exc}")
    typer.echo(f"wrote {len(events)} events to {output}")


@app.command("play")
def play_file(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, help="An events file from `scoutctl replay record`."),
    seconds: float = SECONDS,
    svg: Path | None = SVG,
    force: bool = FORCE,
) -> None:
    """Play an events file."""
    from scout import safe_write
    from scout.replay.events import read_events
    from scout.replay.render import play, to_svg

    if svg is not None:
        _check_output(svg, force=force)
        if svg.exists() and svg.samefile(file):
            _fail(f"{svg} is the recording itself; name another file for the SVG")
    try:
        events = read_events(file)
    except (ValueError, OSError) as exc:
        _fail(exc)
    if not events:
        _fail(f"{file} holds no replay events")
    if svg is not None:
        try:
            svg.parent.mkdir(parents=True, exist_ok=True)
            safe_write.atomic_write_text(svg, to_svg(events, seconds=seconds))
        except OSError as exc:
            _fail(f"can't write {svg}: {exc.strerror or exc}")
        typer.echo(f"wrote {svg}")
        return
    # Piped or redirected, the replay is text to keep: whole lines, no colour, no waiting.
    live = sys.stdout.isatty()
    color = live and not os.environ.get("NO_COLOR")
    width = shutil.get_terminal_size((100, 24)).columns if live else None
    try:
        play(events, seconds=seconds if live else 0.0, out=sys.stdout, color=color, width=width)
    except BrokenPipeError:
        # `scoutctl replay play FILE | head`: stop quietly, and keep Python from complaining on exit
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        raise typer.Exit(0) from None
