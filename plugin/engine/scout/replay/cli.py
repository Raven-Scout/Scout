"""scoutctl replay: play a run back in about 20 seconds, in the terminal or as an animated SVG.

On its own it plays the vault's latest run. A recording is an events file made from a run of the vault, or of the eval
harness, which works on a vault of invented data; the README's replay is one of those (docs/demo/record-replay.sh).

Top-level imports stay minimal (Typer + stdlib); the work is imported inside each command so scoutctl
startup is unaffected (tests/perf/test_no_heavy_imports.py).
"""

from __future__ import annotations

import math
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn

import typer

if TYPE_CHECKING:
    from scout.replay.events import ReplayEvent

app = typer.Typer(
    help="Play a run back in about 20 seconds: what it read, the claims it wrote, its commit.",
    invoke_without_command=True,
)

SHARE_NOTICE = (
    "This replay holds text from your vault: claim lines, note names, item titles and commit subjects, with the people "
    "they name, and any channel names and ids, repo names, issue keys and thread ids in them or in the run's calls. "
    "Private notes are left out, but no check sees a paraphrase, and an edit of yours that the run committed counts as "
    "the run's. Read it all before you share it."
)


def _finite(value: float) -> float:
    if not math.isfinite(value):
        raise typer.BadParameter("must be a number of seconds")
    return value


SECONDS = typer.Option(20.0, "--seconds", min=1.0, callback=_finite, help="How long the playback takes.")
SVG = typer.Option(None, "--svg", help="Write the replay as an animated SVG here instead of playing it.")
FORCE = typer.Option(False, "--force", help="Replace the output file if it exists.")
RUN = typer.Option(None, "--run", help="The id of the run to replay. One that isn't in the log lists the latest ids.")
DATA_DIR = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout).")


def _fail(message: object, code: int = 1) -> NoReturn:
    typer.echo(f"scoutctl replay: {message}", err=True)
    raise typer.Exit(code) from None


def _check_owner() -> None:
    """A replay of the vault is for the owner, not for a scheduled run."""
    from scout.scripts.privacy_migrate import headless_reason

    if why := headless_reason(os.environ):
        _refuse(why, "Only the owner replays a run")


def _refuse(why: str, who: str) -> NoReturn:
    _fail(f"refused: {why}. {who}{'; try again after the run' if 'scheduled run' in why else ''}.", 2)


def _check_output(path: Path, *, force: bool, data_dir: Path | None = None) -> None:
    """Replay files are made by the owner, not from inside a scheduled run, never over another file, and never in a
    vault, where the next run would commit and sync them."""
    from scout import paths
    from scout.kb import live_run
    from scout.scripts.privacy_migrate import headless_reason

    vaults = {p.resolve() for p in (paths.data_dir(data_dir), paths.data_dir(), paths.default_vault())}
    why = headless_reason(os.environ)
    if not why:
        for vault in vaults:
            source = live_run.commit_source_now(vault) if vault.is_dir() else None
            if source is not None and source.runs:
                why = "a scheduled run is in progress and this may be part of it"
                break
    if why:
        _refuse(why, "Only the owner writes replay files")
    if path.is_dir():
        _fail(f"{path} is a folder")
    folders = [p for p in path.parent.resolve().joinpath(path.name).parents if p.exists()]
    if any(v.exists() and p.samefile(v) for v in vaults for p in folders):
        _fail(f"{path} is inside your vault; write the replay somewhere else")
    if not force and (path.exists() or path.is_symlink()):
        _fail(f"{path} exists; add --force to replace it")


def _own_run(data_dir: Path | None, run_id: str | None) -> list[ReplayEvent]:
    from scout import paths
    from scout.replay.own import derive_own_run

    _check_owner()
    try:
        return derive_own_run(paths.data_dir(data_dir), run_id)
    except (LookupError, OSError) as exc:
        _fail(exc)


def _show(events: list[ReplayEvent], *, seconds: float, svg: Path | None) -> None:
    """Play the events, or write them as an SVG. What comes from somebody's vault goes out with the notice."""
    from scout import safe_write
    from scout.replay.derive import EVAL_LABEL
    from scout.replay.render import play, to_svg

    own = next((e.data.get("label") for e in events if e.kind == "run"), None) != EVAL_LABEL
    if svg is not None:
        try:
            svg.parent.mkdir(parents=True, exist_ok=True)
            safe_write.atomic_write_text(svg, to_svg(events, seconds=seconds), mode=0o600)
        except OSError as exc:
            _fail(f"can't write {svg}: {exc.strerror or exc}")
        typer.echo(f"wrote {svg}")
        if own:
            typer.echo(SHARE_NOTICE, err=True)
        return
    # Piped or redirected, the replay is text to keep: whole lines, no colour, no waiting.
    live = sys.stdout.isatty()
    if own and not live:
        typer.echo(SHARE_NOTICE, err=True)
    color = live and not os.environ.get("NO_COLOR")
    width = shutil.get_terminal_size((100, 24)).columns if live else None
    try:
        play(events, seconds=seconds if live else 0.0, out=sys.stdout, color=color, width=width)
    except BrokenPipeError:
        # `scoutctl replay | head`: stop quietly, and keep Python from complaining on exit
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        raise typer.Exit(0) from None


@app.callback()
def replay(
    ctx: typer.Context,
    run_id: str | None = RUN,
    seconds: float = SECONDS,
    svg: Path | None = SVG,
    force: bool = FORCE,
    data_dir: Path | None = DATA_DIR,
) -> None:
    """Play a run back in about 20 seconds: what it read, the claims it wrote, its commit. On its own, `scoutctl
    replay` plays your vault's latest run that made a commit. Private notes are left out."""
    if ctx.invoked_subcommand is not None:
        if run_id or svg or force or data_dir or seconds != 20.0:
            _fail(f"put the options after `{ctx.invoked_subcommand}`", 2)
        return
    if svg is not None:
        _check_output(svg, force=force, data_dir=data_dir)
    _show(_own_run(data_dir, run_id), seconds=seconds, svg=svg)


@app.command("record")
def record(
    output: Path = typer.Option(..., "-o", "--output", help="Where to write the events file (replay.jsonl)."),
    run_id: str | None = RUN,
    eval_result: Path | None = typer.Option(
        None, "--eval-result", help="Record a sample made by the eval harness instead of a run of your vault."
    ),
    force: bool = FORCE,
    data_dir: Path | None = DATA_DIR,
) -> None:
    """Write a run's events to a file, to play later: your vault's latest run, unless you name another."""
    from scout.replay.derive import derive_eval_result
    from scout.replay.events import write_events

    if eval_result is not None and (run_id or data_dir):
        _fail("--eval-result is a run of its own; leave out --run and --data-dir", 2)
    _check_output(output, force=force, data_dir=data_dir)
    if eval_result is None:
        events = _own_run(data_dir, run_id)
    else:
        try:
            events = derive_eval_result(eval_result)
        except (LookupError, OSError) as exc:
            _fail(exc)
    try:
        write_events(output, events)
    except OSError as exc:
        _fail(f"can't write {output}: {exc.strerror or exc}")
    typer.echo(f"wrote {len(events)} events to {output}")
    if eval_result is None:
        typer.echo(SHARE_NOTICE, err=True)


@app.command("play")
def play_file(
    file: Path = typer.Argument(..., exists=True, dir_okay=False, help="An events file from `scoutctl replay record`."),
    seconds: float = SECONDS,
    svg: Path | None = SVG,
    force: bool = FORCE,
) -> None:
    """Play an events file."""
    from scout.replay.events import read_events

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
    _show(events, seconds=seconds, svg=svg)
