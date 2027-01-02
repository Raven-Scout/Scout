"""scoutctl CLI entry point.

Top-level imports are intentionally minimal — Typer + stdlib only —
to keep `scoutctl --help` under 100ms. Heavy libraries (textual, rich,
jinja2, watchdog, scout.kb.*, scout.tui.*) must be imported inside
the subcommand functions, not at module level.
"""

from __future__ import annotations

import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

import typer
from typer.core import TyperGroup

from scout import __version__
from scout.errors import ConfigError, ScoutError, error_site
from scout.plural import agree, count

if TYPE_CHECKING:
    from datetime import datetime

    from scout import run_resume
    from scout.agent_runtimes.base import AgentRuntime
    from scout.agent_runtimes.consent import LocalTarget as _LocalTarget
    from scout.repo_sync import AgnesHost
    from scout.scripts.bootstrap import BootstrapConfig

# Reserved for non-ScoutError exceptions escaping app(). Kept distinct
# from ScoutError.exit_code == 1 so scout-app can decode "the CLI
# crashed in an unexpected way" as its own failure mode.
INTERNAL_ERROR_EXIT_CODE = 70


class _ScoutGroup(TyperGroup):
    """The root command group. ``lab`` and ``replay`` are added the first time they are looked up (a
    ``scoutctl lab ...`` call, or ``--help`` listing the commands), so every other command starts without
    importing them (``tests/perf/test_startup.py`` counts the modules ``scoutctl version`` loads)."""

    def _add_lab(self) -> None:
        if "lab" not in self.commands:
            from scout.lab.cli import app as lab_app

            self.add_command(typer.main.get_group(lab_app), "lab")

    def _add_replay(self) -> None:
        if "replay" not in self.commands:
            from scout.replay.cli import app as replay_app

            self.add_command(typer.main.get_group(replay_app), "replay")

    def list_commands(self, ctx: Any) -> list[str]:
        self._add_lab()
        self._add_replay()
        return super().list_commands(ctx)

    def get_command(self, ctx: Any, cmd_name: str) -> Any:
        if cmd_name == "lab":
            self._add_lab()
        elif cmd_name == "replay":
            self._add_replay()
        return super().get_command(ctx, cmd_name)


class _ScoutctlApp(typer.Typer):
    """The root app, which builds only the command group the command line names.

    Typer builds every command's parser before it reads the arguments, about 50 ms for all of them, and an
    agent's every ``scoutctl kb`` lookup is a fresh process. Only a call from the command line that starts with a
    group's name is narrowed, in a copy: this app keeps every command, for whatever else reads it.
    """

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        groups = [g for g in self.registered_groups if g.name is not None and [g.name] == sys.argv[1:2]]
        if args or kwargs or len(groups) != 1:
            return super().__call__(*args, **kwargs)
        only = typer.Typer()
        only.__dict__.update(self.__dict__, registered_groups=groups, registered_commands=[])
        return only()


app = _ScoutctlApp(
    name="scoutctl",
    help="Scout engine control CLI.",
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode=None,  # avoid importing rich at startup
    # A traceback never prints local variables: some commands hold a token (auth sign-in).
    pretty_exceptions_show_locals=False,
    cls=_ScoutGroup,
)


def _print_version_and_exit(value: bool) -> None:
    if value:
        print(__version__)
        raise typer.Exit()


@app.callback()
def _root(
    _version: bool = typer.Option(
        False,
        "--version",
        help="Print the engine version and exit.",
        is_eager=True,
        callback=_print_version_and_exit,
    ),
) -> None:
    # The root group's options. ``--version`` is eager, so it answers before Click asks for a command.
    pass


@app.command()
def version() -> None:
    """Print the engine version."""
    print(__version__)


@app.command("diagnostics")
def cli_diagnostics(
    as_json: bool = typer.Option(False, "--json", help="Emit the full report as JSON."),
    no_jobs: bool = typer.Option(False, "--no-jobs", help="Skip the scheduler registration check."),
) -> None:
    """A redacted report for a bug report: versions, doctor, sandbox, runtime, recent runs. Never vault content."""
    from scout import diagnostics
    from scout import paths as _paths

    typer.echo(diagnostics.main(_paths.data_dir(), as_json=as_json, check_jobs=not no_jobs))


manifest_app = typer.Typer(help="Engine capability manifest operations.")
app.add_typer(manifest_app, name="manifest")


@manifest_app.command("build")
def manifest_build() -> None:
    """Write manifest.json to the engine dir."""
    from scout.manifest import write_manifest

    path = write_manifest()
    print(f"Wrote: {path}")


@manifest_app.command("show")
def manifest_show() -> None:
    """Print the current manifest to stdout."""
    from scout.manifest import build_manifest

    print(build_manifest().to_json())


def _register_action_items() -> None:
    from scout.action_items.cli import app as action_items_app

    app.add_typer(action_items_app, name="action-items")


_register_action_items()


def _register_planning() -> None:
    from scout.planning.cli import app as planning_app

    app.add_typer(planning_app, name="planning")


_register_planning()


def _register_wishlist() -> None:
    from scout.wishlist.cli import app as wishlist_app

    app.add_typer(wishlist_app, name="wishlist")


_register_wishlist()


hook_app = typer.Typer(help="PostToolUse / lifecycle hook entry points (invoked by Claude Code).")
app.add_typer(hook_app, name="hook")

gates_app = typer.Typer(help="Checks that Scout's privacy gates are live before a scheduled run.")
app.add_typer(gates_app, name="gates")


@gates_app.command("probe")
def cli_gates_probe(
    claude_bin: str = typer.Option(
        "", "--claude-bin", help="The claude the runners launch (default: as bootstrap finds it)."
    ),
    vault: str | None = typer.Option(
        None, "--vault", help="Vault the probe checks, as a run of it would (default: SCOUT_DATA_DIR / cwd)."
    ),
    cached: bool = typer.Option(
        False, "--cached", help="Reuse a fresh matching pass from the owner's gate-probe cache (~/.local/state/scout)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
    plugin_root: str | None = typer.Option(None, "--plugin-root", hidden=True),
    extra_flag: list[str] = typer.Option(
        [], "--extra-flag", hidden=True, help="Append a claude flag (manual checks, e.g. --bare)."
    ),
    runtime: str = typer.Option(
        "claude-code", "--runtime", help="The run's agent runtime (the runners pass it when it isn't claude-code)."
    ),
) -> None:
    """Exit 0 when claude, run with the runners' flags, fires Scout's kb-read-gate; exit 3 when it doesn't.

    With --runtime other than claude-code, the probe is that runtime's adapter's: exit 0 when its verified
    capabilities include every hook capability a run on the vault needs, else 3 (an unknown runtime is 3 too).

    Runs claude once against a local fake endpoint (no model, no spend, never your
    credentials) in a throwaway fixture vault. Where there's no network sandbox it
    refuses instead of running: exit 4 when a setting names an endpoint it can't
    keep on this machine, exit 5 when the claude launcher hides its provider
    switches. The runners call this with --cached before each run and skip the run
    on any non-zero exit. See scout/agent_runtimes/gate_probe.py and spec
    2026-11-13 §3.5.
    """
    import json

    from scout import paths
    from scout.agent_runtimes import gate_probe, registry
    from scout.scripts.bootstrap import resolve_claude_bin

    if runtime.strip().lower() != registry.BUILTIN_DEFAULT:
        try:
            adapter = registry.get(runtime.strip().lower())
        except KeyError as e:
            typer.echo(f"[scout:gates] unknown agent runtime {runtime!r}", err=True)
            raise typer.Exit(3) from e
        checked = gate_probe.runtime_probe(adapter, paths.data_dir(vault))
        if as_json:
            typer.echo(json.dumps(checked.to_json(), indent=2))
        else:
            typer.echo(f"{'ok' if checked.ok else 'REFUSED'}: {checked.reason}")
        if not checked.ok:
            typer.echo(f"[scout:gates] {checked.reason}", err=True)
            raise typer.Exit(3)
        return

    binary = Path(resolve_claude_bin(claude_bin))
    root = Path(plugin_root) if plugin_root else gate_probe.default_plugin_root()
    flags = (*gate_probe.PROBE_FLAGS, *extra_flag)
    data_dir = paths.data_dir(vault)  # its .claude/settings*.json go into the probe, as they would into a run
    if cached:
        result = gate_probe.cached_probe(data_dir, binary, plugin_root=root, flags=flags)
    else:
        result = gate_probe.probe(binary, plugin_root=root, flags=flags, vault=data_dir)
    if as_json:
        typer.echo(json.dumps(result.to_json(), indent=2))
    else:
        typer.echo(f"{'ok' if result.ok else 'REFUSED'}: {result.reason} (claude {result.claude_version or 'unknown'})")
    if not result.ok:
        typer.echo(f"[scout:gates] {result.reason}", err=True)
        raise typer.Exit(gate_probe.UNSAFE_EXIT.get(result.unsafe, 3))


sandbox_app = typer.Typer(help="The scheduled runs' OS write sandbox (spec 2026-11-15, Phase 1c).")
app.add_typer(sandbox_app, name="sandbox")


@sandbox_app.command("profile")
def cli_sandbox_profile(
    vault: str | None = typer.Option(None, "--vault", help="The run's vault (default: SCOUT_DATA_DIR / cwd)."),
    runtime: str = typer.Option(
        "claude-code", "--runtime", help="The run's agent runtime, whose adapter may add protected and writable paths."
    ),
    agent_home: str = typer.Option(
        "", "--agent-home", help="The run's own HOME (`agent-runtime home prepare`), for a runtime that needs one."
    ),
) -> None:
    """Print the sandbox-exec profile for a scheduled run of this vault; the exit code is the status.

    0 enforced (profile on stdout), 3 failed (a sandbox is expected here but couldn't be built or self-tested:
    the runners skip the run; an unknown --runtime is failed too, as is a runtime that runs in a per-run HOME
    without a valid --agent-home), 6 unavailable on this platform, 7 turned off (`scoutctl sandbox off`), 8 Claude
    Code's own Bash sandbox is on (they can't nest). The runners run the session sandboxed only on 0, go ahead as
    today on 6/7/8, and skip on anything else. The reason goes to stderr as `[scout:sandbox] <status>: …`.
    """
    import os

    from scout import paths
    from scout.agent_runtimes import registry, run_home
    from scout.sandbox import launch

    runtime_id = runtime.strip().lower()
    home: Path | None = None
    try:
        adapter = registry.get(runtime_id)
        env: dict[str, str] = dict(os.environ)
        if run_home.uses_run_home(runtime_id):
            home = run_home.check(agent_home, runtime_id)
            env["HOME"] = str(home)
        elif agent_home:
            raise run_home.RunHomeError(f"the {runtime_id!r} runtime doesn't run in a per-run home")
        runtime_paths = adapter.sandbox_paths(env)
    except Exception as e:  # noqa: BLE001 - no adapter, no profile: the run is skipped, never run unprotected
        typer.echo(f"[scout:sandbox] failed: the {runtime!r} runtime's sandbox paths: {e}", err=True)
        raise typer.Exit(launch.Prepared("failed", "").exit_code) from e
    data_dir = paths.data_dir(vault)
    try:
        for line in launch.settle_names(data_dir, env):  # before the view is built: it shows what is there
            typer.echo(f"[scout:sandbox] {line}", err=True)
    except Exception as e:  # noqa: BLE001 - as for the paths above: the run is skipped
        typer.echo(f"[scout:sandbox] failed: {e}", err=True)
        raise typer.Exit(launch.Prepared("failed", "").exit_code) from e
    result = launch.prepare(data_dir, runtime_paths=runtime_paths, runtime_id=runtime_id, run_home=home)
    if result.profile:
        typer.echo(result.profile, nl=False)
    typer.echo(f"[scout:sandbox] {result.status}: {result.reason}", err=True)
    raise typer.Exit(result.exit_code)


@sandbox_app.command("status")
def cli_sandbox_status(
    vault: str | None = typer.Option(None, "--vault", help="The run's vault (default: SCOUT_DATA_DIR / cwd)."),
    as_json: bool = typer.Option(False, "--json", help="Print the status as JSON."),
) -> None:
    """Say whether the next scheduled run would be sandboxed, and why (builds and self-tests the profile)."""
    import json

    from scout import paths
    from scout.sandbox import launch

    result = launch.prepare(paths.data_dir(vault))
    if as_json:
        typer.echo(json.dumps({"status": result.status, "reason": result.reason}))
    else:
        typer.echo(f"run sandbox: {result.status} ({result.reason})")


@sandbox_app.command("off")
def cli_sandbox_off() -> None:
    """Run scheduled sessions without the OS write sandbox (the hook gates stay on). Health will say so.

    The owner only: a scheduled or engine-launched run is refused (exit 2), as for `agent-runtime set-limit`.
    """
    import os

    from scout.sandbox import launch
    from scout.scripts.privacy_migrate import headless_reason

    why = headless_reason(os.environ)
    if why:
        typer.echo(f"refused: {why}. Only the owner may turn the run sandbox off; nothing was changed.", err=True)
        raise typer.Exit(2)
    path = launch.set_switch(False)
    typer.echo(f"run sandbox: off (wrote {path}); turn it back on with `scoutctl sandbox on`")


@sandbox_app.command("on")
def cli_sandbox_on() -> None:
    """Run scheduled sessions inside the OS write sandbox (the default)."""
    from scout.sandbox import launch

    path = launch.set_switch(True)
    typer.echo(f"run sandbox: on (wrote {path})")


@sandbox_app.command("linux-view")
def cli_sandbox_linux_view(
    value: str | None = typer.Argument(None, help="on | off. Without it: whether it is on."),
) -> None:
    """Give scheduled runs on Linux a restricted view of the disk with bubblewrap (off by default, and still a trial).

    A run then sees the vault read-only but for its note folders, logs and a few files, and an almost empty home
    folder. `scoutctl sandbox status` says whether it works here. No effect on macOS, which has its own sandbox. The
    owner only: a scheduled or engine-launched run is refused (exit 2).
    """
    import os

    from scout.sandbox import launch
    from scout.scripts.privacy_migrate import headless_reason

    if value is None:
        typer.echo(f"linux view: {'on' if launch.linux_view_on() else 'off'}")
        return
    if value not in ("on", "off"):
        typer.echo("linux view: say on or off", err=True)
        raise typer.Exit(2)
    why = headless_reason(os.environ)
    if why:
        typer.echo(f"refused: {why}. Only the owner may change this; nothing was changed.", err=True)
        raise typer.Exit(2)
    launch.set_linux_view(value == "on")
    typer.echo(f"linux view: {value}, from the next scheduled run")


@sandbox_app.command("exec", context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False})
def cli_sandbox_exec(
    plan: str = typer.Option(..., "-p", help="The view plan `sandbox profile` or `broker profile` printed."),
    command: list[str] = typer.Argument(..., help="The command to run in it."),
) -> None:
    """Become COMMAND inside a Linux view (claude-with-retry.sh runs each attempt this way). Exit 3: not started."""
    from scout.sandbox import linux_view

    raise typer.Exit(linux_view.main(["-p", plan, "--", *command]))


@sandbox_app.command("note-reads")
def cli_sandbox_note_reads(
    value: str | None = typer.Argument(None, help="off | shadow. Without it: what the runs' rows say."),
    days: int = typer.Option(7, "--days", min=1, help="How many days of runs to count."),
    as_json: bool = typer.Option(False, "--json", help="Print the state and counts as JSON."),
) -> None:
    """Count scheduled runs' reads of the vault's notes outside `scoutctl kb` (shadow), or stop counting (off).

    Shadow refuses nothing. For each run it saves how many reads there were, by kind of store and by file or listing,
    along with the run's id and times, a status and fixed reasons (one can include an error's type), and the names of
    programs installed in the Mac's usual program folders (anything else is `other`, and any Python is `python`). It
    never saves a path, a note's name or a command.

    The counts are a minimum: macOS doesn't report every read, and a run can be missing altogether. While it is on,
    macOS's own system log on this Mac holds the names of the files read; runs can't read that log. The owner only: a
    scheduled or engine-launched run is refused (exit 2).
    """
    import json
    import os
    from datetime import UTC, datetime, timedelta

    from scout.sandbox import launch, note_read_shadow
    from scout.scripts.privacy_migrate import headless_reason

    if value is not None:
        if value not in launch.NOTE_READS:
            typer.echo(f"note reads: say one of {', '.join(launch.NOTE_READS)}", err=True)
            raise typer.Exit(2)
        why = headless_reason(os.environ)
        if why:
            typer.echo(f"refused: {why}. Only the owner may change this; nothing was changed.", err=True)
            raise typer.Exit(2)
        launch.set_note_reads(value)
        typer.echo(f"note reads: {value}, from the next scheduled run")
        if value == "shadow":
            typer.echo(
                "While it is on, macOS's system log on this Mac holds the names of the notes runs read. "
                "Scheduled runs can't read that log; a sysdiagnose you share could include it."
            )
        return
    found = note_read_shadow.rows(os.environ, since=datetime.now(UTC) - timedelta(days=days))
    state = {"state": launch.note_reads(), "days": days, **note_read_shadow.summary(found)}
    if as_json:
        typer.echo(json.dumps(state))
        return
    runs = state["runs"]
    typer.echo(f"note reads: {state['state']}")
    typer.echo(
        f"last {days} days: {runs['reads_seen']} runs whose commands were seen reading notes, "
        f"{runs['none_seen']} with none seen, {runs['not_recorded']} not recorded"
    )
    typer.echo("  The counts are a minimum: macOS doesn't report every read, so none seen doesn't mean none were made.")
    typer.echo("  A run that left no record at all is missing from them.")

    def show(others: dict[str, dict[str, dict[str, int]]], indent: str) -> None:
        for program, stores in others.items():
            parts = [f"{store} {how} {n}" for store, hows in stores.items() for how, n in hows.items()]
            typer.echo(f"{indent}{program}: {', '.join(parts)}")

    show(state["others"], "  ")
    if state["claude"]:
        show({"Claude itself, not its commands": state["claude"]}, "  ")
    for burst in state["bursts"]:
        typer.echo(f"  in a burst, run started {burst['started']}:")
        show(burst["others"], "    ")
    for reason, n in state["reasons"].items():
        typer.echo(f"  {n} × {reason}")
    for reader, label in (("apple", "Apple's head"), ("python", "Scout's Python")):
        tests = state["test_reads"][reader]
        if tests["made"]:
            typer.echo(f"  test reads by {label}: {tests['seen']} of {tests['made']} reported")


protection_app = typer.Typer(help="What protects scheduled runs: sandbox, privacy-check probe, integrity, limits.")
app.add_typer(protection_app, name="protection")


@protection_app.command("status")
def cli_protection_status(
    vault: str | None = typer.Option(None, "--vault", help="The vault (default: SCOUT_DATA_DIR / cwd)."),
    as_json: bool = typer.Option(False, "--json", help="Print the summary as JSON (the app's contract)."),
    check_sandbox: bool = typer.Option(
        False,
        "--check-sandbox",
        help="Build and self-test the write sandbox's profile now (runs sandbox-exec in a temp dir) instead of "
        "taking its status from the last run.",
    ),
) -> None:
    """The write sandbox, the last privacy-check probe, the last run's integrity check, the broker, and each slot's
    runtime and limits, with what needs fixing. Always exits 0; never starts claude.

    Read-only: it starts no process and writes nothing, so whether the sandbox works comes from the newest run that
    recorded it. --check-sandbox self-tests it instead, as `scoutctl sandbox status` does.
    """
    import json

    from scout import paths, run_protection

    data = run_protection.report(paths.data_dir(vault), check_sandbox=check_sandbox)
    typer.echo(json.dumps(data, indent=2) if as_json else run_protection.format_text(data))


@protection_app.command("writes")
def cli_protection_writes(
    vault: str | None = typer.Option(None, "--vault", help="The vault (default: SCOUT_DATA_DIR / cwd)."),
    days: int = typer.Option(7, "--days", min=1, max=365, help="How far back to look."),
    everything: bool = typer.Option(False, "--all", help="List also the writes a block would let through."),
    as_json: bool = typer.Option(False, "--json", help="Print every write as JSON."),
) -> None:
    """What scheduled runs tried to write to other people through a connector, and what a block would stop.

    Read-only, and nothing is blocked: the outbound gate notes each write without its text in
    .scout-logs/outbound-writes.jsonl. Shell commands such as gh aren't in it.
    """
    import json

    from scout import outbound_log, paths

    writes = outbound_log.read(paths.data_dir(vault), days=days)
    if as_json:
        typer.echo(json.dumps(outbound_log.report(writes, days=days), indent=2))
    else:
        typer.echo(outbound_log.render(writes, days=days, everything=everything))


@sandbox_app.command("snapshot")
def cli_sandbox_snapshot(
    vault: str | None = typer.Option(None, "--vault", help="The run's vault (default: SCOUT_DATA_DIR / cwd)."),
) -> None:
    """Print the start state the post-run integrity check compares against (JSON, one line).

    The runners call it outside the sandbox before claude starts and keep the output in memory, then pipe it to
    `scoutctl sandbox verify` after claude exits. Exit 12 (and nothing on stdout) when it can't be taken.
    A runner's snapshot is also saved where no run can write, for a run that is cut off before its verify: the next
    snapshot (or the schedule tick) checks that run first, and says on stderr what it found.
    """
    import os

    from scout import paths
    from scout.sandbox import integrity, launch, linux_names, run_check

    data_dir = paths.data_dir(vault)
    if launch.runs_get_linux_view(os.environ):
        linux_names.start(data_dir, os.environ)
    try:
        snap, said = run_check.open_run(data_dir)
    except integrity.IntegrityError as e:
        typer.echo(f"[scout:integrity] couldn't take the start snapshot: {e}", err=True)
        raise typer.Exit(integrity.STATUS_EXIT["error"]) from None
    for line in said:
        typer.echo(line, err=True)
    typer.echo(integrity.dumps(snap))


@sandbox_app.command("verify")
def cli_sandbox_verify(
    vault: str | None = typer.Option(None, "--vault", help="The run's vault (default: SCOUT_DATA_DIR / cwd)."),
    label: str = typer.Option("scheduled", "--label", help="The run's mode, for the restoring commit's message."),
) -> None:
    """After a run: compare the vault's protected tracked files with the start snapshot on stdin, and put back
    what the run changed in git.

    Exit 0 clean, 10 restored (a new commit on each changed branch, and the index), 11 a tag or the stash still
    holds a change (reported, not rewritten), 12 the check couldn't run. Paths go to stdout, never file content.
    After a run in the Linux view, a `.claude/`, `.mcp.json` or repository it left in a note folder is moved out too
    (exit 10).
    What the check of an earlier, cut-off run found is reported here too, and the worse of the two is the exit code.
    """
    import os
    import sys

    from scout import paths
    from scout.sandbox import integrity, launch, linux_names, run_check

    data_dir = paths.data_dir(vault)
    owed = "clean"
    try:
        start = integrity.loads(sys.stdin.read())
    except integrity.IntegrityError as e:
        result = integrity.Result("error", reason=str(e))
    else:
        result, said, again, recorded = run_check.check(data_dir, start, label=label)
        # What the checks of runs cut off before this one found: they wrote no row, so this run's says it.
        owed, earlier = run_check.close_run(data_dir, start, again=again, recorded=recorded)
        for line in [*earlier, *said]:
            typer.echo(line)
    if launch.runs_get_linux_view(os.environ):
        try:
            result.add_names([moved.line() for moved in linux_names.after_run(data_dir, os.environ)])
        except Exception as e:  # noqa: BLE001 - what the run left can't be judged: never a clean result
            typer.echo(f"integrity check: couldn't look for what the run left in the note folders: {e}")
            if result.status == "clean":
                result = integrity.Result("error", reason="the note folders couldn't be checked")
    for line in result.lines():
        typer.echo(line)
    raise typer.Exit(integrity.STATUS_EXIT[run_check.worse(result.status, owed)])


@sandbox_app.command("replay")
def cli_sandbox_replay(
    transcripts: str = typer.Option(..., "--transcripts", help="A Claude Code project dir of session .jsonl files."),
    vault: str = typer.Option(..., "--vault", help="The vault those sessions ran in (their paths resolve here)."),
    limit: int = typer.Option(50, "--limit", help="How many of the newest scheduled-run sessions to read."),
    as_json: bool = typer.Option(False, "--json", help="Print the counts as JSON."),
    brokers: bool = typer.Option(
        False,
        "--brokers",
        help="Judge against the profile the run brokers tighten (Phase 1d); say what replaces each refused call.",
    ),
    platform: str = typer.Option(
        "macos", "--platform", help="linux: also count what the Linux view would refuse and macOS wouldn't."
    ),
) -> None:
    """Read-only: which tool calls of past scheduled runs the sandbox would refuse. Prints counts and forms only."""
    import json

    from scout.sandbox import replay

    if platform not in ("macos", "linux"):
        typer.echo("--platform: say macos or linux", err=True)
        raise typer.Exit(2)
    report = replay.replay(
        Path(transcripts).expanduser(), Path(vault).expanduser(), limit=limit, brokers=brokers,
        linux=platform == "linux",
    )  # fmt: skip
    typer.echo(json.dumps(report, indent=2) if as_json else replay.format_report(report))


broker_app = typer.Typer(help="The scheduled runs' commit and Telegram brokers (spec 2026-11-16, Phase 1d).")
app.add_typer(broker_app, name="broker")


@broker_app.command("serve")
def cli_broker_serve(
    vault: str = typer.Option(..., "--vault", help="The run's vault."),
    broker_dir: str = typer.Option(..., "--dir", help="The run's broker folder (mode 0700); the socket goes here."),
    parent: int | None = typer.Option(None, "--parent", help="Stop when this process (the wrapper) is gone."),
) -> None:
    """Outside the sandbox: commit and send for one run until SIGTERM. claude-with-retry.sh starts it."""
    from scout.sandbox import broker

    try:
        code = broker.serve(Path(vault), Path(broker_dir), parent=parent)
    except (broker.BrokerError, OSError) as e:
        typer.echo(f"broker: not started: {e}", err=True)
        raise typer.Exit(1) from None
    raise typer.Exit(code)


@broker_app.command("profile")
def cli_broker_profile(
    vault: str = typer.Option(..., "--vault", help="The run's vault."),
    broker_dir: str = typer.Option(..., "--dir", help="The run's broker folder."),
    unapplied: bool = typer.Option(
        False, "--unapplied", help="The wrapper's record that the run keeps the 1c profile after all."
    ),
) -> None:
    """Read the run's 1c profile on stdin; print it tightened for a run whose brokers answer (exit 0).

    Exit 1 (reason on stderr, `.scout-logs/.run-broker.json` says unavailable) when the broker doesn't answer, the
    vault's git-safe-commit.sh predates it, the tightened profile fails its self-test, or it can't be printed: the
    run keeps the 1c profile then. The tightened row is written only once the profile is printed, and the wrapper
    passes ``--unapplied`` whenever it doesn't apply it, so a row that says tightened never sits over a 1c run.
    """
    import sys

    from scout.changes import run_commits
    from scout.sandbox import broker

    data_dir = Path(vault)
    run = Path(broker_dir).name
    if unapplied:
        # A later untightened row turns broker_state off for this run: its commits are attributed from git.
        run_commits.mark_broker_profile(data_dir, run, tightened=False)
        return
    try:
        text = broker.build_profile(data_dir, Path(broker_dir), sys.stdin.read())
    except broker.BrokerError as e:
        # Outside the sandbox, before claude starts: the run can't write these (scout.changes.run_commits).
        run_commits.mark_broker_profile(data_dir, run, tightened=False)
        broker.write_status(data_dir, "unavailable", str(e))
        typer.echo(f"[scout:broker] unavailable: {e}", err=True)
        raise typer.Exit(1) from None
    try:
        typer.echo(text, nl=False)  # click flushes: once this returns, the wrapper has the profile
    except OSError as e:
        run_commits.mark_broker_profile(data_dir, run, tightened=False)
        broker.write_status(data_dir, "unavailable", f"the tightened profile couldn't be handed over: {e}")
        raise typer.Exit(1) from None
    broker.write_status(data_dir, "on", "commits and Telegram go through the run's broker")
    run_commits.mark_broker_profile(data_dir, run, tightened=True)


@broker_app.command("commit", context_settings={"ignore_unknown_options": True, "allow_interspersed_args": False})
def cli_broker_commit(
    args: list[str] = typer.Argument(None, help="MESSAGE PATH…, as git-safe-commit.sh takes them."),
) -> None:
    """In-session client for scripts/git-safe-commit.sh: the run's broker commits (exit 6: queued, no SHA yet)."""
    from scout.sandbox import broker

    args = list(args or [])
    if args and args[0] == "--":
        args = args[1:]
    if len(args) < 2:
        typer.echo('git-safe-commit: usage: git-safe-commit.sh "commit message" <path> [<path> ...]', err=True)
        raise typer.Exit(2)
    raise typer.Exit(broker.client_commit(args[0], args[1:]))


@broker_app.command("drain")
def cli_broker_drain(
    vault: str | None = typer.Option(None, "--vault", help="The vault (default: SCOUT_DATA_DIR / cwd)."),
    deadline: float = typer.Option(120.0, "--deadline", help="Start no entry after this many seconds; the rest wait."),
    run: str | None = typer.Option(None, "--run", help="The wrapper's drain: close this run afterwards."),
) -> None:
    """Outside the sandbox: apply what runs queued while their broker didn't answer, each checked like a live one."""
    import signal

    from scout import paths
    from scout.sandbox import broker

    def stopped(_sig: int, _frame: object) -> None:
        raise SystemExit(143)  # unwinds through run_commit, which stops the helper's process group first

    signal.signal(signal.SIGTERM, stopped)
    result = broker.drain(paths.data_dir(vault), deadline_s=deadline, run=run)
    if result.done or result.kept or result.failed or result.busy or result.unsafe:
        typer.echo(result.line())
    for reason in result.reasons:
        typer.echo(f"  failed: {reason}")


engine_app = typer.Typer(help="Engine changes a run made in its own clone of Scout's repository.")
app.add_typer(engine_app, name="engine")


@engine_app.command("clone")
def cli_engine_clone(
    name: str = typer.Argument(..., help="The change's name: ~/.scout-worktrees/<name>, branch scout/<name>."),
) -> None:
    """Make ~/.scout-worktrees/<name> a fresh clone of Scout's main, for an engine change.

    A scheduled run's write sandbox refuses the .git/config a clone writes, so its run broker makes the clone:
    from Scout's own URL, with no hooks, and a config holding only what git clone writes. The run then edits, runs
    `git switch -c scout/<name>` and `git commit` there, and `scoutctl engine push <name>`. A folder already there
    is used only if it is a plain clone of Scout's (made in this run, for a run). In the owner's own session this
    process does the same. Exits 0 made (or already a plain clone); 1 git or the remote failed; 2 refused (the check
    is named); 4 not run (no broker answered, or not the owner); 5 this run has used its clones.
    """
    from scout.sandbox import broker

    raise typer.Exit(broker.client_engine_clone(name))


@engine_app.command("push")
def cli_engine_push(
    name: str = typer.Argument(..., help="The change's name: ~/.scout-worktrees/<name>, branch scout/<name>."),
) -> None:
    """Check the clone's scout/<name> and stage it for the owner's review; it never reaches Scout's repository.

    A scheduled run can't `git push`: its broker checks the clone, then every commit and object the branch adds
    (no KB path, .github/ or top-level file, no private name, secret or encoded run, nothing that is the vault's
    content, the owner's limits), and stages it in the broker's folder and the owner's private staging remote, if
    one is set. The owner promotes it (`scoutctl engine promote`). In the owner's own session this process does
    the same. Exits 0 staged; 1 git or a remote failed; 2 refused (the check is named, counts only); 4 not run
    (no broker answered); 5 this run has used its pushes.
    """
    from scout.sandbox import broker

    raise typer.Exit(broker.client_engine_push(name))


def _engine_owner_only(what: str) -> dict[str, str]:
    """The owner's environment (``HOME`` the account's own) once the caller is shown to be the owner; else exit 4."""
    import os

    from scout import paths as _paths
    from scout.sandbox import broker

    env = broker.owner_env(os.environ)
    why = broker.scheduled_caller(env, _paths.data_dir())
    if why:
        typer.echo(f"refused: {why}. Only the owner may {what}, from a terminal; nothing was changed.", err=True)
        raise typer.Exit(4)
    return env


@engine_app.command("list")
def cli_engine_list(
    as_json: bool = typer.Option(False, "--json", help="Print the staged branches as a JSON array, [] when none."),
) -> None:
    """The engine branches runs staged for the owner's review, newest last (the owner's own command)."""
    import json as _json

    from scout.sandbox import engine_push

    env = _engine_owner_only("list staged engine branches")
    rows = engine_push.reviews(env)
    if as_json:
        typer.echo(_json.dumps(rows, indent=2))
        return
    if not rows:
        typer.echo("No engine branches are staged.")
    for r in rows:
        d = r.get("diffstat") or {}
        typer.echo(
            f"{r['branch']}  {r.get('status')}  {str(r.get('sha'))[:12]}  {r.get('commits', 0)} commits, "
            f"{d.get('files', 0)} files, +{d.get('insertions', 0)} -{d.get('deletions', 0)}  "
            f"staged {r.get('at')} ({r.get('where')})"
        )


@engine_app.command("promote")
def cli_engine_promote(
    name: str = typer.Argument(..., help="The staged branch's name (scout/<name>)."),
    yes: bool = typer.Option(False, "--yes", help="Push it, after typing the branch's name at the terminal."),
) -> None:
    """Push a staged engine branch's checked commit to Scout's repository: the owner's own step, never a run's.

    Checks the branch again against the vault as it is now, then shows its commit, diff stat, any encoded-looking
    lines and how to read the whole diff. With --yes, at a terminal, and the branch's name typed back, it pushes
    exactly that commit to scout/<name>, never forced. Refused inside a scheduled run or a sandbox, whatever the
    environment says: those are the boundary. The terminal and the typed name are only a speed bump (a process can
    make its own terminal). Exits 0 pushed; 3 shown, nothing pushed; 2 refused; 1 the push failed; 4 not the owner.
    """
    from scout import paths as _paths
    from scout.sandbox import engine_push

    env = _engine_owner_only("promote an engine branch to Scout's repository")
    vault = _paths.data_dir()
    shown = engine_push.promote(name, env=env, vault=vault, yes=False)
    for line in shown.lines:
        typer.echo(line, err=shown.exit not in (0, engine_push.EXIT_ASK))
    if shown.exit != engine_push.EXIT_ASK or not yes:
        raise typer.Exit(shown.exit)
    if not _interactive():
        typer.echo("refused: --yes needs a terminal, to type the branch's name; nothing pushed.", err=True)
        raise typer.Exit(4)
    typed = typer.prompt(f"Type scout/{name} to push it", default="", show_default=False)
    if typed.strip() != f"scout/{name}":
        typer.echo("Not the branch's name; nothing pushed.", err=True)
        raise typer.Exit(engine_push.EXIT_ASK)
    result = engine_push.promote(name, env=env, vault=vault, yes=True)
    for line in result.lines[-1:]:
        typer.echo(line, err=result.exit != 0)
    raise typer.Exit(result.exit)


@engine_app.command("inspect")
def cli_engine_inspect(name: str = typer.Argument(..., help="The run's clone: ~/.scout-worktrees/<name>.")) -> None:
    """Show a run's clone's commits since origin/main, read from a copy the broker makes, with nothing the run
    wrote run as you (no config, hook, signature program or lazy fetch of the clone's); control characters escaped.
    For a refused stage: read it here, never with git in the clone itself."""
    from scout.sandbox import engine_push

    env = _engine_owner_only("inspect a run's engine clone")
    result = engine_push.inspect(name, env=env)
    for line in result.lines:
        typer.echo(line, err=result.exit != 0)
    raise typer.Exit(result.exit)


@engine_app.command("prune")
def cli_engine_prune(
    yes: bool = typer.Option(False, "--yes", help="Remove them; without it, only list them."),
    days: int | None = typer.Option(
        None, "--days", min=1, help="Prune a clone with nothing staged after this many days (default: config, 7)."
    ),
) -> None:
    """Remove clones the run broker made in ~/.scout-worktrees once no run needs them (the owner's own command).

    Only clones the broker's own log records, still the folder it made, and over a day old: when their branch was
    promoted or discarded, or after --days with nothing staged. A branch waiting for review keeps its clone. Your own
    clones and worktrees are never touched. Each run's broker does the same as it starts. Exits 0 done or nothing to
    do; 3 listed, nothing removed; 1 the clones folder isn't one; 4 not the owner.
    """
    from scout.sandbox import engine_prune, engine_push

    env = _engine_owner_only("prune the run broker's engine clones")
    try:
        engine_push.owner_probe(env)
    except engine_push.Refusal as r:
        typer.echo(f"engine prune not run: {r.reason}", err=True)
        raise typer.Exit(r.exit_code) from None
    result = engine_prune.prune(env, apply=yes, source="cli:engine_prune", stale_days=days)
    for line in result.lines:
        typer.echo(line, err=result.exit not in (0, engine_push.EXIT_ASK))
    raise typer.Exit(result.exit)


@engine_app.command("discard")
def cli_engine_discard(name: str = typer.Argument(..., help="The staged branch's name (scout/<name>).")) -> None:
    """Drop a staged engine branch, its review record and its branch on the staging remote (the owner's own)."""
    from scout.sandbox import engine_push

    env = _engine_owner_only("discard a staged engine branch")
    result = engine_push.discard(name, env=env)
    for line in result.lines:
        typer.echo(line, err=result.exit != 0)
    raise typer.Exit(result.exit)


changes_app = typer.Typer(
    help="The changes map: what changed in Scout's own brain, and why.", invoke_without_command=True
)
engagement_app = typer.Typer(
    help="Engagement signals for the changes map, and the owner's consent.", invoke_without_command=True
)
app.add_typer(changes_app, name="changes")
app.add_typer(engagement_app, name="engagement")


def _changes_document(command: str, since: str, build: Callable[..., dict], *, installed: bool = False) -> None:
    """Shared tail of ``scoutctl changes --json`` / ``engagement --json``: resolve --since and the vault, print.

    ``installed``: owner engagement is keyed to the installed vault (``scout.changes.vault``), never the cwd's."""
    import json as _json
    import os
    from datetime import UTC
    from datetime import datetime as _dt

    from scout import paths as _paths
    from scout.changes.vault import installed_vault
    from scout.run_ledger import parse_since

    now = _dt.now(UTC)
    try:
        cutoff = parse_since(since, now=now)
    except ValueError as e:
        typer.echo(f"scoutctl {command}: {e}", err=True)
        raise typer.Exit(code=2) from None
    try:
        vault = installed_vault(os.environ) if installed else _paths.data_dir()
    except ValueError as e:  # no home directory to find the installed vault from
        typer.echo(f"scoutctl {command}: {e}", err=True)
        raise typer.Exit(code=2) from None
    if not vault.is_dir():
        typer.echo(f"scoutctl {command}: vault directory missing", err=True)
        raise typer.Exit(code=2)
    typer.echo(_json.dumps(build(vault, now, cutoff)))


@changes_app.callback()
def cli_changes(
    ctx: typer.Context,
    json_out: bool = typer.Option(False, "--json", help="Emit the versioned JSON document the app reads."),
    since: str = typer.Option("30d", "--since", help="How far back: 30d, 48h, 90m, or an ISO time."),
    limit: int = typer.Option(500, "--limit", min=1, max=5000, help="At most this many changes, newest first."),
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    if not json_out:
        typer.echo(ctx.get_help())
        return
    import os

    from scout.changes.commit_cache import CommitCache
    from scout.changes.report import changes_report
    from scout.changes.vault import installed_vault
    from scout.config import resolve_timezone

    def build(vault: Path, now: datetime, cutoff: datetime) -> dict:
        # Git and .scout-logs/ come from the vault resolved here (it may be the cwd's); owner rows are keyed to the
        # installed vault, as `engagement --json` reads them, so a worktree cwd doesn't undercount the owner.
        try:
            owner = installed_vault(os.environ)
        except ValueError as e:  # no home directory to find the installed vault from
            typer.echo(f"scoutctl changes: {e}", err=True)
            raise typer.Exit(code=2) from None
        cache = CommitCache.open(vault, os.environ)
        doc = changes_report(
            vault,
            now=now,
            since=cutoff,
            env=os.environ,
            tz=resolve_timezone(vault),
            limit=limit,
            owner_vault=owner,
            cache=cache,
        )
        cache.save()
        return doc

    _changes_document("changes", since, build)


@engagement_app.callback()
def cli_engagement(
    ctx: typer.Context,
    json_out: bool = typer.Option(False, "--json", help="Emit the versioned JSON document the app reads."),
    since: str = typer.Option("30d", "--since", help="How far back: 30d, 48h, 90m, or an ISO time."),
) -> None:
    if ctx.invoked_subcommand is not None:
        return
    if not json_out:
        typer.echo(ctx.get_help())
        return
    import os

    from scout.changes.commit_cache import CommitCache
    from scout.changes.report import engagement_report
    from scout.config import resolve_timezone

    def build(vault: Path, now: datetime, cutoff: datetime) -> dict:
        cache = CommitCache.open(vault, os.environ)
        doc = engagement_report(vault, os.environ, now=now, since=cutoff, tz=resolve_timezone(vault), cache=cache)
        cache.save()
        return doc

    _changes_document("engagement", since, build, installed=True)


@changes_app.command("digest")
def cli_changes_digest(
    json_out: bool = typer.Option(False, "--json", help="Emit the versioned JSON document the app reads."),
) -> None:
    """'What Scout is working on': this week's engagement, tests, shipped changes and what is next."""
    import json as _json
    import os
    from datetime import UTC
    from datetime import datetime as _dt

    from scout import paths as _paths
    from scout.changes.digest import build_digest, render_text
    from scout.changes.vault import installed_vault
    from scout.config import resolve_timezone

    try:
        vault = _paths.data_dir()
        owner = installed_vault(os.environ)
    except ValueError as e:  # no home directory to find the vault from
        typer.echo(f"scoutctl changes digest: {e}", err=True)
        raise typer.Exit(code=2) from None
    if not vault.is_dir():
        typer.echo("scoutctl changes digest: vault directory missing", err=True)
        raise typer.Exit(code=2)
    doc = build_digest(vault, os.environ, now=_dt.now(UTC), tz=resolve_timezone(vault), owner_vault=owner)
    typer.echo(_json.dumps(doc) if json_out else render_text(doc))


@changes_app.command("snapshot")
def cli_changes_snapshot(
    json_out: bool = typer.Option(True, "--json", help="Emit the versioned JSON document the app reads (the default)."),
    since: str = typer.Option("365d", "--since", help="How far back for changes and engagement: 30d, 48h, ISO."),
    limit: int = typer.Option(5000, "--limit", min=1, max=5000, help="At most this many changes, newest first."),
) -> None:
    """The three documents the app's Changes tab reads, built in one process: ``changes`` and ``engagement`` (as
    ``changes --json`` and ``engagement --json`` give them) and the ``digest`` built from those two, not read again.

    What each commit alone says is kept between calls (scout.changes.commit_cache), so a call works out only the commits
    that are new since the last one."""
    del json_out  # JSON is the only output; the flag keeps the app's argument list the same as the other reads
    import os

    from scout.changes.digest import build_digest
    from scout.changes.models import SCHEMA_VERSION
    from scout.changes.snapshot import snapshot_reports
    from scout.changes.vault import installed_vault
    from scout.config import resolve_timezone

    def build(vault: Path, now: datetime, cutoff: datetime) -> dict:
        try:
            owner = installed_vault(os.environ)
        except ValueError as e:  # no home directory to find the installed vault from
            typer.echo(f"scoutctl changes snapshot: {e}", err=True)
            raise typer.Exit(code=2) from None
        changes, engagement = snapshot_reports(vault, os.environ, now=now, since=cutoff, limit=limit, owner_vault=owner)
        digest = build_digest(
            vault,
            os.environ,
            now=now,
            tz=resolve_timezone(vault),
            owner_vault=owner,
            changes=changes,
            engagement=engagement,
        )
        return {"schema_version": SCHEMA_VERSION, "changes": changes, "engagement": engagement, "digest": digest}

    _changes_document("changes snapshot", since, build)


@changes_app.command("diff")
def cli_changes_diff(change_id: str = typer.Argument(..., metavar="CHG-ID", help="A change id, chg-<12 hex>.")) -> None:
    """Print what a change's commit did to its own files (the diff the app's detail view shows)."""
    from scout import paths as _paths
    from scout.changes.report import change_diff

    try:
        vault = _paths.data_dir()
    except ValueError as e:  # no home directory to find the vault from
        typer.echo(f"scoutctl changes diff: {e}", err=True)
        raise typer.Exit(code=2) from None
    text = change_diff(vault, change_id) if vault.is_dir() else None
    if text is None:
        typer.echo(f"scoutctl changes diff: no such change {change_id}", err=True)
        raise typer.Exit(code=2)
    if text:  # a change with no own paths prints nothing, not a bare newline
        typer.echo(text, nl=not text.endswith("\n"))


@changes_app.command("scan")
def cli_changes_scan(
    since: str | None = typer.Option(
        None,
        "--since",
        help="How far back: 2d, 48h, 90m, or an ISO time. Default: every commit since the last plain scan.",
    ),
    backfill: bool = typer.Option(False, "--backfill", help="Mark rows as backfilled; --since defaults to 2026-06-01."),
) -> None:
    """Read the vault's git log and record any new changes (idempotent).

    With no --since, it reads from where the last plain scan stopped (its first time: the last 14 days), so a
    gap between runs loses nothing. An explicit --since or --backfill reads that window and leaves the mark."""
    from datetime import UTC
    from datetime import datetime as _dt

    from scout import paths
    from scout.changes.scan import scan, scan_new
    from scout.run_ledger import parse_since

    now = _dt.now(UTC)
    if not (since or backfill):
        typer.echo(count(len(scan_new(paths.require_data_dir(), now=now)), "new change"))
        return
    try:
        cutoff = parse_since(since or "2026-06-01", now=now)
    except ValueError as e:
        typer.echo(f"scoutctl changes scan: {e}", err=True)
        raise typer.Exit(2) from None
    typer.echo(count(len(scan(paths.require_data_dir(), since=cutoff, backfilled=backfill)), "new change"))


def _owner_changes(command: str) -> tuple[Path, Path]:
    """``(vault, installed)`` for an owner-only ``scoutctl changes`` command; exit 2 (nothing written) for anyone else.

    Both are the installed vault (a linked worktree resolves to its main one, scout.changes.vault.main_worktree):
    git, ``.scout-logs/`` and ``governance-pending/`` are read from the vault the runs use, and owner rows and
    settings are keyed to it, as ``changes --json`` and ``changes due`` read them. A decision made from a vault
    worktree is filed where the runs look."""
    import os

    from scout.changes.store import is_owner_caller
    from scout.changes.vault import installed_vault

    try:
        installed = installed_vault(os.environ)
        if not is_owner_caller(os.environ, installed):
            raise PermissionError("this is the owner's decision; a scheduled run may not make it")
        if not installed.is_dir():
            raise ValueError("vault directory missing")
    except (ValueError, PermissionError) as e:
        typer.echo(f"scoutctl changes {command}: {e}", err=True)
        raise typer.Exit(2) from None
    return installed, installed


def _decision_surface(command: str, surface: str) -> str:
    if surface not in ("scoutctl", "app"):
        typer.echo(f"scoutctl changes {command}: --surface is scoutctl or app", err=True)
        raise typer.Exit(2)
    return surface


_SURFACE_HELP = "Where the owner decided: scoutctl (default) or app."


def _record_decision(command: str, kind: str, ref: str, surface: str, installed: Path, *, once: bool) -> None:
    """Append an owner ``approval`` / ``verdict-wrong`` row, keyed to the installed vault. ``once``: dedupe on ref."""
    import os
    from datetime import UTC
    from datetime import datetime as _dt

    from scout.changes.models import Signal
    from scout.changes.store import append_signal, append_signal_once

    signal = Signal(ts=_dt.now(UTC), kind=kind, surface=surface, ref=ref)
    try:
        if once:
            if not append_signal_once(signal, vault=installed, env=os.environ):
                typer.echo("already recorded")
        else:
            append_signal(signal, vault=installed, env=os.environ)
    except (OSError, PermissionError) as e:
        typer.echo(f"scoutctl changes {command}: {e}", err=True)
        raise typer.Exit(2) from None


def _decide_gov(command: str, verb: str, gov_id: str, surface: str, seen_hash: str | None) -> None:
    import os

    from scout.changes.governance import decision_ref, filed_by, read_pending, state_of
    from scout.changes.store import read_signals

    surface = _decision_surface(command, surface)
    vault, installed = _owner_changes(command)
    item = next((p for p in read_pending(vault)[0] if p.id == gov_id), None)
    if item is None:
        typer.echo(f"scoutctl changes {command}: no pending governance change {gov_id!r}", err=True)
        raise typer.Exit(2)
    # The decision is bound to the item as it is now (its hash), so a file edited afterwards waits for a new one. An
    # approval must name the hash the owner saw: without it, a file swapped in between reading and approving would
    # be approved unseen.
    if verb == "approve" and seen_hash is None:
        typer.echo(
            f"scoutctl changes {command}: pass --diff-hash with the diff_hash `changes --json` showed for {gov_id}",
            err=True,
        )
        raise typer.Exit(2)
    if seen_hash is not None and seen_hash != item.hash:
        typer.echo(f"scoutctl changes {command}: {gov_id} changed since you saw it; review it again", err=True)
        raise typer.Exit(2)
    state = {"approve": "approved", "reject": "rejected"}[verb]
    signals, _ = read_signals(vault, os.environ, owner_vault=installed)
    if state_of(vault, signals, item) == state:
        typer.echo(f"already {state}")
        return
    # Bound to the commit that filed it, when it is committed, so a later re-filing waits for a new decision. Not
    # deduped on the ref: approve, reject, approve is three decisions and the newest one stands.
    ref = decision_ref(verb, gov_id, item.hash, filed_by(vault, item))
    _record_decision(command, "approval", ref, surface, installed, once=False)


_DIFF_HASH_HELP = (
    "The diff_hash `changes --json` showed for it (required to approve); refused if the file has changed since."
)


@changes_app.command("approve")
def cli_changes_approve(
    gov_id: str = typer.Argument(..., help="A pending governance change id (gov-...), from `changes --json` needs_ok."),
    surface: str = typer.Option("scoutctl", "--surface", help=_SURFACE_HELP),
    diff_hash: str | None = typer.Option(None, "--diff-hash", help=_DIFF_HASH_HELP),
) -> None:
    """Approve a pending governance change's current diff (owner only). The newest decision stands."""
    _decide_gov("approve", "approve", gov_id, surface, diff_hash)


@changes_app.command("reject")
def cli_changes_reject(
    gov_id: str = typer.Argument(..., help="A pending governance change id (gov-...), from `changes --json` needs_ok."),
    surface: str = typer.Option("scoutctl", "--surface", help=_SURFACE_HELP),
    diff_hash: str | None = typer.Option(None, "--diff-hash", help=_DIFF_HASH_HELP),
) -> None:
    """Reject a pending governance change's current diff (owner only). The newest decision stands."""
    _decide_gov("reject", "reject", gov_id, surface, diff_hash)


@changes_app.command("undo")
def cli_changes_undo(
    change_id: str = typer.Argument(..., help="A change id (chg-...) whose test has started."),
    surface: str = typer.Option("scoutctl", "--surface", help=_SURFACE_HELP),
) -> None:
    """Ask for a tested change to be rolled back (owner only). Governance changes can't be undone this way."""
    import os
    from datetime import UTC, timedelta
    from datetime import datetime as _dt

    from scout.changes.models import CHANGE_ID_RE
    from scout.changes.report import changes_report
    from scout.config import resolve_timezone

    surface = _decision_surface("undo", surface)
    vault, installed = _owner_changes("undo")
    now = _dt.now(UTC)
    doc = changes_report(
        vault,
        now=now,
        since=now - timedelta(days=3650),
        env=os.environ,
        tz=resolve_timezone(vault),
        limit=5000,
        owner_vault=installed,
    )
    change = next((c for c in doc["changes"] if c["id"] == change_id), None) if CHANGE_ID_RE.match(change_id) else None
    if change is None:
        typer.echo(f"scoutctl changes undo: no such change {change_id!r}", err=True)
        raise typer.Exit(2)
    if change["governance"]:
        typer.echo("scoutctl changes undo: a governance change is never undone automatically", err=True)
        raise typer.Exit(2)
    if change["test"]["state"] == "not-tested":
        typer.echo(
            "scoutctl changes undo: this change isn't under test (interactive, backfilled or not a brain edit)",
            err=True,
        )
        raise typer.Exit(2)
    # Refuse now what the run would only flag later (spec §7.5): an undo that can't happen is never queued.
    from scout.changes import actions
    from scout.changes.models import Change

    verified = doc["verified"]
    problem = actions.rollback_problem(vault, Change.from_row(change), change["test"]) if verified else "git-unreadable"
    if problem is not None:
        typer.echo(f"scoutctl changes undo: {_UNDO_REFUSALS.get(problem, _UNDO_REFUSAL_OTHER)}", err=True)
        raise typer.Exit(2)
    _record_decision("undo", "approval", f"undo:{change_id}", surface, installed, once=True)


# What `changes undo` says when the run could not undo the change (scout.changes.actions.rollback_problem), in the
# owner's words: the app shows the line as it is.
_UNDO_REFUSALS = {
    "edited-since": (
        "Scout can't undo this change: its lines were edited after it, or its files have uncommitted edits. "
        "Undo it by hand, or commit or drop those edits and try again."
    ),
    "root-commit": "Scout can't undo this change: it is the first commit in the vault's history.",
    "git-unreadable": "Scout can't read the vault's history right now, so it can't undo this change. Try again later.",
}
_UNDO_REFUSAL_OTHER = "Scout can't undo this change automatically. Undo it by hand."


@changes_app.command("wrong")
def cli_changes_wrong(
    change_id: str = typer.Argument(..., help="A change id (chg-...) whose verdict you disagree with."),
    surface: str = typer.Option("scoutctl", "--surface", help=_SURFACE_HELP),
) -> None:
    """Mark a change's verdict wrong (owner only); it counts as feedback."""
    from scout.changes.models import CHANGE_ID_RE

    surface = _decision_surface("wrong", surface)
    _, installed = _owner_changes("wrong")
    if not CHANGE_ID_RE.match(change_id):
        typer.echo(f"scoutctl changes wrong: not a change id: {change_id!r}", err=True)
        raise typer.Exit(2)
    _record_decision("wrong", "verdict-wrong", change_id, surface, installed, once=True)


@changes_app.command("auto-rollback")
def cli_changes_auto_rollback(
    mode: str = typer.Argument(..., help="off, targeted or one-at-a-time."),
) -> None:
    """Set the auto-rollback mode (owner only). Only ``off`` for now: the rollback race and governance-approval gaps
    are closed, but the automatic modes stay refused until the calibration review (turning one on is a governance
    change, spec §7a)."""
    import os
    from dataclasses import replace

    from scout.changes.settings import AUTO_MODES, read_settings, write_settings

    if mode not in AUTO_MODES:
        typer.echo(f"scoutctl changes auto-rollback: mode is one of {', '.join(AUTO_MODES)}", err=True)
        raise typer.Exit(2)
    if mode != "off":
        typer.echo(
            f"scoutctl changes auto-rollback: {mode} isn't available yet. The two known gaps are closed (an "
            "unapproved governance move, and a race between undo's check and its write); turning a mode on waits for "
            "the calibration review, and is itself a governance change. "
            "Undo a change yourself with `scoutctl changes undo <id>`.",
            err=True,
        )
        raise typer.Exit(2)
    _owner_changes("auto-rollback")
    try:
        write_settings(replace(read_settings(os.environ), auto_rollback=mode), os.environ)
    except (OSError, ValueError) as e:
        typer.echo(f"scoutctl changes auto-rollback: {e}", err=True)
        raise typer.Exit(2) from None


@changes_app.command("calibrated")
def cli_changes_calibrated(
    reset: bool = typer.Option(False, "--reset", help="Go back to calibrating (clears the date)."),
) -> None:
    """End calibration as of today in the host timezone (owner only), or `--reset` to start it again."""
    import os
    from dataclasses import replace
    from datetime import datetime as _dt

    from scout.changes.settings import read_settings, write_settings
    from scout.config import resolve_timezone

    vault, _ = _owner_changes("calibrated")
    today = None if reset else _dt.now(resolve_timezone(vault)).date()
    try:
        write_settings(replace(read_settings(os.environ), calibrated_on=today), os.environ)
    except (OSError, ValueError) as e:
        typer.echo(f"scoutctl changes calibrated: {e}", err=True)
        raise typer.Exit(2) from None


def _run_vaults(command: str) -> tuple[Path, Path]:
    """``(vault, installed)`` for a run-facing ``scoutctl changes`` command (no owner gate): git, ``.scout-logs/`` and
    ``governance-pending/`` from the CLI's vault, owner rows keyed to the installed vault. Exit 2 when either is
    missing."""
    import os

    from scout import paths as _paths
    from scout.changes.vault import installed_vault

    try:
        installed = installed_vault(os.environ)
        vault = _paths.data_dir()
        if not vault.is_dir():
            raise ValueError("vault directory missing")
    except ValueError as e:
        typer.echo(f"scoutctl changes {command}: {e}", err=True)
        raise typer.Exit(2) from None
    return vault, installed


@changes_app.command("due")
def cli_changes_due(
    ctx: typer.Context,
    json_out: bool = typer.Option(False, "--json", help="Emit the versioned JSON document a run reads."),
) -> None:
    """What a run must do now: rollbacks, blocked ones, governance to apply or discard, unannounced suspects.

    Never fails: anything it can't read lists nothing to do."""
    import json as _json
    import os
    from datetime import UTC
    from datetime import datetime as _dt

    from scout.changes.actions import due, empty_due
    from scout.changes.vault import installed_vault
    from scout.config import resolve_timezone

    if not json_out:
        typer.echo(ctx.get_help())
        return
    doc = empty_due()
    try:
        # The installed vault (a linked worktree resolves to its main one): where the owner's decisions are keyed
        # and where the runs keep .scout-logs/ and governance-pending/.
        vault = installed_vault(os.environ)
        if vault.is_dir():
            doc = due(vault, os.environ, now=_dt.now(UTC), tz=resolve_timezone(vault), owner_vault=vault)
        else:
            typer.echo("scoutctl changes due: vault directory missing", err=True)
    except Exception as e:  # noqa: BLE001 - a run reads this every time; a broken input is nothing to do
        typer.echo(f"scoutctl changes due: {e}", err=True)
    typer.echo(_json.dumps(doc))


def _changes_action(command: str, act: Callable[[Path, Path], list[str]]) -> None:
    """Run one action and print its paths, one per line; ``ActionRefused`` (or a failed write) is exit 2."""
    from scout.changes.actions import ActionRefused

    vault, installed = _run_vaults(command)
    try:
        paths = act(vault, installed)
    except ActionRefused as e:
        typer.echo(f"scoutctl changes {command}: {e.reason}", err=True)
        raise typer.Exit(2) from None
    except OSError as e:
        typer.echo(f"scoutctl changes {command}: {e}", err=True)
        raise typer.Exit(2) from None
    for p in paths:
        typer.echo(p)


@changes_app.command("rollback")
def cli_changes_rollback(
    change_id: str = typer.Argument(..., help="A change id (chg-...) listed in `changes due --json` rollbacks."),
) -> None:
    """Undo a due change in the working tree; prints the paths to commit with git-safe-commit.sh."""
    import os
    from datetime import UTC
    from datetime import datetime as _dt

    from scout.changes.actions import rollback
    from scout.config import resolve_timezone

    _changes_action(
        "rollback",
        lambda vault, installed: rollback(
            vault, os.environ, change_id, now=_dt.now(UTC), tz=resolve_timezone(vault), owner_vault=installed
        ),
    )


@changes_app.command("apply")
def cli_changes_apply(
    gov_id: str = typer.Argument(..., help="An approved governance change id (gov-...), from `changes due --json`."),
) -> None:
    """Apply an approved governance change to the working tree; prints the paths to commit."""
    import os

    from scout.changes.actions import apply_governance

    _changes_action(
        "apply", lambda vault, installed: apply_governance(vault, os.environ, gov_id, owner_vault=installed)
    )


@changes_app.command("discard")
def cli_changes_discard(
    gov_id: str = typer.Argument(..., help="A rejected governance change id (gov-...), from `changes due --json`."),
) -> None:
    """Delete a rejected governance change's pending file; prints its path to commit."""
    import os

    from scout.changes.actions import discard_governance

    _changes_action(
        "discard", lambda vault, installed: discard_governance(vault, os.environ, gov_id, owner_vault=installed)
    )


@changes_app.command("announced")
def cli_changes_announced(
    change_ids: list[str] = typer.Argument(..., help="Change ids (chg-...) the wrap just announced."),
    blocked: bool = typer.Option(False, "--blocked", help="They were reported as blocked undos, not as suspects."),
    bypassed: bool = typer.Option(
        False, "--bypassed", help="They were reported as governance changes made without the owner's OK."
    ),
) -> None:
    """Record that these suspects (or, with --blocked, blocked undos; with --bypassed, governance bypasses) were
    reported, so no later run repeats them."""
    from scout.changes.actions import mark_announced

    vault, _ = _run_vaults("announced")
    try:
        mark_announced(vault, change_ids, blocked=blocked, bypassed=bypassed)
    except (ValueError, OSError) as e:
        typer.echo(f"scoutctl changes announced: {e}", err=True)
        raise typer.Exit(2) from None


@engagement_app.command("record")
def cli_engagement_record(
    kind: str = typer.Argument(
        ...,
        help="session-reliance, app-edit, inline-comment, approval, verdict-wrong, item-feedback (owner only) "
        "or a run kind.",
    ),
    surface: str = typer.Option(
        ...,
        "--surface",
        help="slack-dm, telegram, kb, action-items, skill, scoutctl, vault-session, app, mistake-audit, calendar.",
    ),
    ref: str | None = typer.Option(
        None,
        "--ref",
        help="An id: a Slack message ts, a commit sha or a slug. Never content; a path outside the vault is refused. "
        "Required for every kind but session-reliance, app-edit and inline-comment.",
    ),
    sentiment: str | None = typer.Option(None, "--sentiment", help="positive, negative or neutral."),
    ts: str | None = typer.Option(None, "--ts", help="ISO time or a Slack ts (epoch seconds, UTC); default now."),
    change: str | None = typer.Option(
        None, "--change", help="dm-reply only: the id (chg-...) of the change the reply is about."
    ),
) -> None:
    """Append one engagement row, once per kind and ref. Owner kinds are refused (exit 2) in a scheduled run."""
    import os
    import re
    from datetime import UTC
    from datetime import datetime as _dt

    from scout.changes.models import OWNER_KINDS, REF_REQUIRED, Signal
    from scout.changes.store import append_signal_once, is_owner_caller
    from scout.changes.vault import installed_vault

    try:
        vault = installed_vault(os.environ)
        if ref is not None and ref.startswith(("/", "~")):
            raise ValueError("--ref is an id (a Slack ts, a commit sha), not a path")
        if kind in REF_REQUIRED and not ref:
            raise ValueError(f"{kind!r} needs --ref (an id to dedupe and join on)")
        if change is not None and kind != "dm-reply":
            raise ValueError("--change is for dm-reply only")
        if ts and re.fullmatch(r"\d{9,11}(\.\d+)?", ts):
            when = _dt.fromtimestamp(float(ts), UTC)
        else:
            when = _dt.fromisoformat(ts) if ts else _dt.now(UTC)
        signal = Signal.from_row(
            {
                "ts": when.isoformat(),
                "kind": kind,
                "surface": surface,
                "ref": ref,
                "sentiment": sentiment,
                "change": change,
            }
        )
        if signal.kind in OWNER_KINDS and not is_owner_caller(os.environ, vault):
            raise PermissionError(f"{signal.kind!r} is owner-sourced; a run may not write it")
        if not vault.is_dir():
            raise ValueError(f"vault directory missing: {vault}")
        if not append_signal_once(signal, vault=vault, env=os.environ):
            typer.echo("already recorded")
    except (ValueError, PermissionError, OSError) as e:  # OSError: the ledger couldn't be written
        typer.echo(f"scoutctl engagement record: {e}", err=True)
        raise typer.Exit(2) from None


feedback_app = typer.Typer(
    help="Say a briefing item was useful or not useful; Scout reads it the next time it dreams.", no_args_is_help=True
)
app.add_typer(feedback_app, name="feedback")


def _mark_item(
    verdict: str, tag: str | None, briefing: bool, note: str, date: str | None, surface: str, json_out: bool
) -> None:
    """Shared body of ``scoutctl feedback useful|not-useful|clear``: exit 2, nothing written, when it can't."""
    import json as _json
    import os
    from dataclasses import asdict
    from datetime import UTC
    from datetime import date as _date
    from datetime import datetime as _dt

    from scout import config, item_feedback
    from scout import paths as _paths
    from scout.action_items.past_due import latest_daily
    from scout.changes.store import is_owner_caller
    from scout.changes.vault import installed_vault

    try:
        vault = installed_vault(os.environ)
        if not is_owner_caller(os.environ, vault):
            raise PermissionError("a mark is the owner's word; a scheduled run may not write one")
        if briefing == (tag is not None):
            raise ValueError("pass --by-id TAG for one item, or --briefing for the whole briefing")
        if surface not in item_feedback.SURFACES:
            raise ValueError(f"--surface is one of {', '.join(item_feedback.SURFACES)}")
        note = " ".join(note.split())
        if len(note) > item_feedback.NOTE_MAX:
            raise ValueError(f"--note is at most {item_feedback.NOTE_MAX} characters ({len(note)} given)")
        if date is not None:
            day = _date.fromisoformat(date)
            daily = _paths.action_items_dir(vault) / f"action-items-{day.isoformat()}.md"
        else:
            day, daily = latest_daily(vault, config.today(vault)) or (config.today(vault), Path())
        if not daily.is_file():
            raise ValueError(f"no action items file for {day.isoformat()}")
        item, title, private = item_feedback.look_up(vault, daily, tag)
        mark = item_feedback.record(
            vault,
            os.environ,
            date=day,
            item=item,
            verdict=verdict,
            title=title,
            note=note,
            private=private,
            surface=surface,
            now=_dt.now(UTC),
        )
    except (ValueError, OSError) as e:  # PermissionError is an OSError
        typer.echo(f"scoutctl feedback: {e}", err=True)
        raise typer.Exit(2) from None
    if json_out:
        typer.echo(_json.dumps({"schema_version": 1, "mark": asdict(mark) if mark else None}, ensure_ascii=False))
    elif mark is None:
        typer.echo("already recorded" if verdict != item_feedback.CLEARED else "nothing to clear")
    else:
        typer.echo(f"{mark.id} {verdict}: {title}")


_FEEDBACK_TAG = typer.Option(None, "--by-id", help="The item's id, as in [#A1B2]; subtasks too.")
_FEEDBACK_BRIEFING = typer.Option(False, "--briefing", help="The whole briefing instead of one item.")
_FEEDBACK_NOTE = typer.Option("", "--note", help="Why, in your own words (one line, at most 500 characters).")
_FEEDBACK_DATE = typer.Option(None, "--date", help="The briefing's day, YYYY-MM-DD; default the newest one.")
_FEEDBACK_SURFACE = typer.Option("scoutctl", "--surface", help="Where you pressed it: scoutctl or app.")
_FEEDBACK_JSON = typer.Option(False, "--json", help="Print the mark as JSON (null when nothing changed).")


@feedback_app.command("useful")
def cli_feedback_useful(
    tag: str | None = _FEEDBACK_TAG,
    briefing: bool = _FEEDBACK_BRIEFING,
    note: str = _FEEDBACK_NOTE,
    date: str | None = _FEEDBACK_DATE,
    surface: str = _FEEDBACK_SURFACE,
    json_out: bool = _FEEDBACK_JSON,
) -> None:
    """Mark an item, or the whole briefing, as useful. Doesn't close or change the task."""
    _mark_item("useful", tag, briefing, note, date, surface, json_out)


@feedback_app.command("not-useful")
def cli_feedback_not_useful(
    tag: str | None = _FEEDBACK_TAG,
    briefing: bool = _FEEDBACK_BRIEFING,
    note: str = _FEEDBACK_NOTE,
    date: str | None = _FEEDBACK_DATE,
    surface: str = _FEEDBACK_SURFACE,
    json_out: bool = _FEEDBACK_JSON,
) -> None:
    """Mark an item, or the whole briefing, as not useful. A note says why, and teaches Scout the most."""
    _mark_item("not-useful", tag, briefing, note, date, surface, json_out)


@feedback_app.command("clear")
def cli_feedback_clear(
    tag: str | None = _FEEDBACK_TAG,
    briefing: bool = _FEEDBACK_BRIEFING,
    date: str | None = _FEEDBACK_DATE,
    surface: str = _FEEDBACK_SURFACE,
    json_out: bool = _FEEDBACK_JSON,
) -> None:
    """Take a mark back, and remove its note from the file."""
    _mark_item("cleared", tag, briefing, "", date, surface, json_out)


@feedback_app.command("list")
def cli_feedback_list(
    new: bool = typer.Option(False, "--new", help="Only the marks no run has handled."),
    since: str = typer.Option("30d", "--since", help="How far back: 30d, 48h, or an ISO date."),
    json_out: bool = typer.Option(False, "--json", help="Print JSON."),
) -> None:
    """The marks that stand, oldest first. An agent reader gets exit 2 and nothing: titles and notes are the owner's."""
    import json as _json
    import os
    from dataclasses import asdict
    from datetime import UTC
    from datetime import datetime as _dt

    from scout import item_feedback
    from scout.changes.vault import installed_vault
    from scout.kb.privacy import FULL_READERS
    from scout.kb.reader import resolve_reader
    from scout.run_ledger import parse_since

    try:
        if resolve_reader(None, os.environ) not in FULL_READERS:
            raise PermissionError("only the owner and Scout's own runs may read the marks")
        cutoff = parse_since(since, now=_dt.now(UTC))
        rows = item_feedback.standing(installed_vault(os.environ), os.environ, since=cutoff)
    except (ValueError, OSError) as e:
        typer.echo(f"scoutctl feedback list: {e}", err=True)
        raise typer.Exit(2) from None
    rows = [(m, handled) for m, handled in rows if not (new and handled)]
    if json_out:
        marks = [{**asdict(m), "handled": handled} for m, handled in rows]
        typer.echo(_json.dumps({"schema_version": 1, "marks": marks}, indent=2, ensure_ascii=False))
        return
    if not rows:
        typer.echo("no marks")
    for m, handled in rows:
        state = " (handled)" if handled else ""
        typer.echo(f"{m.id} {m.date} {m.verdict} [{m.item}] {m.title}{f' — {m.note}' if m.note else ''}{state}")


@feedback_app.command("handled")
def cli_feedback_handled(ids: list[str] = typer.Argument(..., help="The marks' ids (fb-…).")) -> None:
    """Say these marks have been dealt with, so `list --new` leaves them out. For the dreaming run."""
    import os
    from datetime import UTC
    from datetime import datetime as _dt

    from scout import item_feedback
    from scout.changes.vault import installed_vault

    try:
        count = item_feedback.mark_handled(installed_vault(os.environ), os.environ, ids, now=_dt.now(UTC))
    except (ValueError, OSError) as e:
        typer.echo(f"scoutctl feedback handled: {e}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"handled: {count}")


@engagement_app.command("consent")
def cli_engagement_consent(
    out_of_vault: str | None = typer.Option(
        None, "--out-of-vault", help="yes or no: may Scout read activity outside the vault?"
    ),
    show: bool = typer.Option(False, "--show", help="Print yes, no or 'not asked'."),
) -> None:
    """The owner's out-of-vault answer. Only an owner session may set it."""
    import os

    from scout.changes import consent

    if show:
        answer = consent.out_of_vault_answer(os.environ)
        typer.echo("not asked" if answer is None else "yes" if answer else "no")
        return
    if out_of_vault not in ("yes", "no"):
        typer.echo("scoutctl engagement consent: pass --out-of-vault yes|no or --show", err=True)
        raise typer.Exit(2)
    from scout.changes.store import is_owner_caller
    from scout.changes.vault import installed_vault

    try:
        if not is_owner_caller(os.environ, installed_vault(os.environ)):
            raise PermissionError("the consent answer is the owner's; a scheduled run may not write it")
        consent.set_out_of_vault(out_of_vault == "yes", os.environ)
    except (PermissionError, ValueError) as e:
        typer.echo(f"scoutctl engagement consent: {e}", err=True)
        raise typer.Exit(2) from None


@hook_app.command("connector-log")
def hook_connector_log() -> None:
    """PostToolUse hook: log one JSONL row per tool call to .scout-logs/."""
    from scout.hooks.connector_log import main as connector_log_main

    raise typer.Exit(connector_log_main())


@hook_app.command("session-tokens")
def hook_session_tokens() -> None:
    """Stop hook: sum message.usage and keep the session's row in .scout-logs/session-tokens.jsonl."""
    from scout.hooks.session_tokens import main as session_tokens_main

    raise typer.Exit(session_tokens_main())


@hook_app.command("session-tool-log")
def hook_session_tool_log() -> None:
    """Stop hook: replay tool calls from the session transcript into connector-calls JSONL.

    Replaces the per-PostToolUse Python spawn in `connector-log` (#72).
    """
    from scout.hooks.session_tool_log import main as session_tool_log_main

    raise typer.Exit(session_tool_log_main())


@hook_app.command("mcp-tool-gate")
def hook_mcp_tool_gate() -> None:
    """PreToolUse hook: deny a restrict_tools custom connector's unlisted MCP tools, in every session in the vault."""
    from scout.hooks.mcp_tool_gate import main as mcp_tool_gate_main

    raise typer.Exit(mcp_tool_gate_main())


@hook_app.command("kb-read-gate")
def hook_kb_read_gate() -> None:
    """PreToolUse hook: deny a scheduled run's shell/Grep/Glob/Read of knowledge-base/ around scoutctl kb."""
    from scout.hooks.kb_read_gate import main as kb_read_gate_main

    raise typer.Exit(kb_read_gate_main())


@hook_app.command("kb-write-gate")
def hook_kb_write_gate() -> None:
    """PreToolUse hook: deny a scheduled run's file write into what decides which checks run (Phase 1b)."""
    from scout.hooks.kb_write_gate import main as kb_write_gate_main

    raise typer.Exit(kb_write_gate_main())


@hook_app.command("kb-read-label")
def hook_kb_read_label() -> None:
    """PostToolUse hook: attach a KB note's privacy label to a Read of it (private: never to a shared surface)."""
    from scout.hooks.kb_read_label import main as kb_read_label_main

    raise typer.Exit(kb_read_label_main())


@hook_app.command("front-page-reads")
def hook_front_page_reads() -> None:
    """PostToolUse hook: warn a run that edits a front page without reading its project's knowledge/ notes."""
    from scout.hooks.front_page_reads import main as front_page_reads_main

    raise typer.Exit(front_page_reads_main())


@hook_app.command("shared-read-record")
def hook_shared_read_record() -> None:
    """PostToolUse hook: record what an Agnes shared-notes tool showed, so check-outbound recognises it."""
    from scout.hooks.shared_read_record import main as shared_read_record_main

    raise typer.Exit(shared_read_record_main())


@hook_app.command("outbound-gate")
def hook_outbound_gate() -> None:
    """PreToolUse hook: check-outbound on a Slack/connector write tool's input; runs blocked, the owner warned."""
    from scout.hooks.outbound_gate import main as outbound_gate_main

    raise typer.Exit(outbound_gate_main())


@hook_app.command("pre-tool")
def hook_pre_tool(
    agent_runtime: str = typer.Option(..., "--agent-runtime", help="The CLI calling: codex or gemini."),
) -> None:
    """Pre-tool hook for Codex CLI and Gemini CLI: Claude Code's gates on their payload, their reply out."""
    from scout.hooks.pre_tool import main as pre_tool_main

    raise typer.Exit(pre_tool_main(["--agent-runtime", agent_runtime]))


@hook_app.command("kb-pre-filter")
def hook_kb_pre_filter(
    session_type: str = typer.Option(
        "dreaming",
        "--session-type",
        "-s",
        help="Session type label written to the cache header (briefing | consolidation | dreaming).",
    ),
) -> None:
    """UserPromptSubmit hook: score KB freshness and write .scout-cache/kb-filter.md."""
    from scout.hooks.kb_pre_filter import main as kb_pre_filter_main

    raise typer.Exit(kb_pre_filter_main([session_type]))


kb_app = typer.Typer(help="Knowledge-base structure checks (size budgets, run-diary headings).")
app.add_typer(kb_app, name="kb")

_READER_HELP = (
    "owner | autonomous | elsewhere | delegate:<id> | agent:person:<email> | agent:group:<id>. Can only narrow."
)


def _kb_repo(repo: Path | None) -> Path:
    from scout import paths
    from scout.kb.git_io import repo_root

    try:
        return repo_root(repo or Path.cwd())
    except Exception:
        return repo or paths.data_dir()


def _to_run_broker(*, leave_out: tuple[str, ...] = (), **pinned: object) -> None:
    """In a sandboxed run with a broker, have the broker run this kb command and exit with its code; else return.

    ``pinned``: this call's parameters the broker holds fixed. In the call the broker itself runs, one that is set is
    refused, however its arguments were spelled."""
    import os

    from scout.sandbox import kb_broker

    handed = kb_broker.hand_over(os.environ, leave_out=leave_out)
    if handed is not None:
        raise typer.Exit(handed)
    named = [f"--{name.replace('_', '-')}" for name, value in pinned.items() if value is not None]
    if named and kb_broker.served(os.environ):
        print(f"kb: {' and '.join(named)} refused in a call a run's broker runs", file=sys.stderr)
        raise typer.Exit(2)


def _lints_the_runs_vault(root: Path) -> bool:
    """Whether this is a run with a broker, and ``kb lint`` of ``root`` is of its own vault, which the broker can do.
    Not in a git hook: git names the index of the commit it is making, which may be another one, or another
    repository's. Always in the call a broker runs, where :func:`_to_run_broker` refuses another vault."""
    import os

    from scout import paths
    from scout.sandbox import kb_broker

    if not kb_broker.wanted(os.environ):
        return kb_broker.served(os.environ)
    if os.environ.get("GIT_INDEX_FILE") or os.environ.get("GIT_DIR"):
        return False
    try:
        return os.path.samefile(root, _kb_repo(paths.data_dir()))
    except OSError:
        return False


@kb_app.command("lint")
def kb_lint(
    staged: bool = typer.Option(
        False, "--staged", help="Check the staged diff (what the pre-commit hook runs). Default."
    ),
    report: bool = typer.Option(
        False, "--report", help="Rank over-budget KB files; list privacy markers and problems."
    ),
    top: int = typer.Option(20, "--top", help="Rows to show with --report."),
    lossless_rev: str | None = typer.Option(None, "--lossless-rev", help="Old revision for the lossless check."),
    lossless_path: str | None = typer.Option(
        None, "--lossless-path", help="Vault-relative file for the lossless check."
    ),
    repo: Path | None = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd)."),
) -> None:
    """Lint the vault's KB structure. Exit 1 = blocked (block-mode path, or privacy) or lossless tokens missing."""
    import os

    from scout.kb.reader import resolve_reader

    root = _kb_repo(repo)
    if _lints_the_runs_vault(root):
        _to_run_broker(repo=repo, lossless_rev=None if lossless_rev == "HEAD" else lossless_rev)
    reader = resolve_reader(None, os.environ)
    if lossless_rev or lossless_path:
        from scout.kb.git_meta import readable_at
        from scout.kb.lossless import NoOldVersion, lossless_check
        from scout.kb.read import UsageError

        if not (lossless_rev and lossless_path):
            print("--lossless-rev and --lossless-path go together", file=sys.stderr)
            raise typer.Exit(2)
        try:
            rel, rev = lossless_path, lossless_rev
            if reader != "owner":
                readable = readable_at(root, reader, lossless_path, lossless_rev)
                if readable is None:
                    print(f"--lossless-path: {lossless_path} is not visible to {reader}", file=sys.stderr)
                    raise typer.Exit(3)
                rel, rev = readable
            missing = lossless_check(root, rev, rel)
        except (NoOldVersion, UsageError) as e:
            print(f"--lossless-path: {e}", file=sys.stderr)
            raise typer.Exit(2) from None
        for tok in missing:
            print(f"missing: {tok}")
        print(f"lossless: {count(len(missing), 'token')} missing")
        raise typer.Exit(1 if missing else 0)
    if report:
        from scout.kb.lint import config_problems, over_budget
        from scout.kb.lint_config import load_lint_config
        from scout.kb.lint_privacy import format_report, privacy_report
        from scout.kb.unaccepted import unaccepted_paths

        hidden = unaccepted_paths(root, reader)
        cfg = load_lint_config(root)
        for problem in config_problems(root, cfg):
            print(f"config: {problem}")
        rows = [row for row in over_budget(root, cfg) if row[0] not in hidden]
        print(f"{count(len(rows), 'file')} over budget")
        for rel, size, budget in rows[:top]:
            print(f"{size / 1024:9.1f} KB  (budget {budget / 1024:.0f} KB, +{(size - budget) / 1024:.1f} KB)  {rel}")
        for line in format_report(privacy_report(root, hidden)):
            print(line)
        raise typer.Exit(0)
    from scout.kb.lint import run_hook

    raise typer.Exit(run_hook(root))


@kb_app.command("install-hook")
def kb_install_hook(
    repo: Path | None = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd)."),
) -> None:
    """Install (or refresh) the Scout-managed git pre-commit hook in the vault."""
    from scout.kb.hook import HookConflict, install_hook

    try:
        path = install_hook(_kb_repo(repo))
    except HookConflict as e:
        print(str(e), file=sys.stderr)
        raise typer.Exit(1) from e
    print(f"Installed: {path}")


@kb_app.command("classify")
def kb_classify(
    paths: list[str] = typer.Argument(..., help="Vault files (any spelling: relative, absolute, knowledge_base/...)."),
    reader: str | None = typer.Option(
        None,
        "--reader",
        help=_READER_HELP,
    ),
    as_json: bool = typer.Option(False, "--json", help="Print a JSON list."),
    repo: Path | None = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd)."),
) -> None:
    """Print each file's privacy label (visibility, local-only, shared). Exit 2 = bad path or reader.

    owner and autonomous readers get labels. An agent reader gets
    {"path": ..., "denied": true} for every path, without the file being looked
    at, so a denial says nothing about whether the file exists or what it is.
    A delegate reader gets the label of each existing file it may see and the
    same denial for every other path, missing ones included.
    """
    args = _kb_args("classify", dict(locals()))

    def body(who: str, root: Path) -> object:
        from scout.kb.privacy import FULL_READERS, label_file, load_policy, normalize_rel, reads_any, visible_to
        from scout.kb.read import Output, UsageError

        if not reads_any(who):
            return Output(
                data=[{"path": p, "denied": True} for p in paths],
                lines=[f"{p}: denied" for p in paths],
                denied=len(paths),
            )
        policy = load_policy(root)
        data: list[dict[str, object]] = []
        lines: list[str] = []
        shown = []
        for p in paths:
            try:
                rel = normalize_rel(root, p)
            except ValueError as e:
                raise UsageError(str(e)) from e
            label = label_file(root, rel, policy)
            hidden_kind = ".git" in rel.split("/") or not (root / rel).is_file()
            if not visible_to(label, who, policy) or (who not in FULL_READERS and hidden_kind):
                # a delegate: a hidden file, a missing one and anything under .git/ get the same denial
                data.append({"path": p, "denied": True})
                lines.append(f"{p}: denied")
                continue
            data.append(label.to_json())
            shown.append(label)
            lines.append(f"[private] {label.path}" if label.visibility == "private" else label.path)
        return Output(
            data=data, lines=lines, labels=[label.to_json() for label in shown], denied=len(paths) - len(shown)
        )

    _kb_run(args, reader, repo, as_json, body)


@kb_app.command("label", hidden=True)
def kb_label(
    note: str = typer.Argument(..., help="A vault file (vault-relative)."),
    knowledge: bool = typer.Option(
        False, "--knowledge", help="For a project's front page: the notes in its knowledge/ folder instead."
    ),
    as_json: bool = typer.Option(False, "--json", help="Accepted for symmetry: always JSON."),
) -> None:
    """What the session's hooks ask about a note the run's sandbox won't let them read (scout.kb.hook_labels): its
    label, or a front page's ``knowledge/`` notes. Paths and labels only, never a note's text."""

    def body(who: str, root: Path) -> object:
        from scout.kb import hook_labels
        from scout.kb.privacy import FULL_READERS, normalize_rel
        from scout.kb.read import Output, UsageError

        try:
            rel = normalize_rel(root, note)
        except ValueError as e:
            raise UsageError(str(e)) from e
        if who not in FULL_READERS:
            return Output(data={"denied": True}, denied=1)
        if knowledge:
            return Output(data=hook_labels.knowledge(root, rel, who))
        return Output(data=hook_labels.to_json(hook_labels.compute(root, rel, who)[0]))

    _kb_run(_kb_args("label", dict(locals())), None, None, True, body)


@kb_app.command("policy")
def kb_policy(
    reader: str | None = typer.Option(
        None,
        "--reader",
        help=_READER_HELP,
    ),
    as_json: bool = typer.Option(False, "--json", help="Print the effective policy as JSON."),
    repo: Path | None = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd)."),
) -> None:
    """Print the effective privacy policy: engine default plus the vault's scout-config.yaml overlay.

    It is configuration (globs, surface ids), not note content. --reader is still resolved, so a widening
    flag is refused. A delegate reader gets its view's policy (what its mirror's config says), never the
    vault's: that names the other delegates and the folders kept from them.
    """
    args = _kb_args("policy", dict(locals()))

    def body(who: str, root: Path) -> object:
        from scout.delegate_view import ViewError, is_mirror
        from scout.kb.privacy import load_policy
        from scout.kb.read import Output
        from scout.kb.reader import delegate_id
        from scout.scripts.privacy_migrate import declined_globs

        policy = load_policy(root)
        if delegate_id(who) is not None and not is_mirror(root):
            rule = policy.delegate(who)
            if rule is None or not rule.owner:  # no view: never the vault's config, which names the others
                raise ViewError(
                    "view_unavailable",
                    f"{who} has no view of this vault (the live scout-config.yaml doesn't list it), so Scout "
                    "won't show it this vault's policy",
                )
        data = policy.to_json()
        lo = data["local_only"]
        # Proposals the owner said no to (#508): it silences a question and grants nothing, so only they see it.
        declined = declined_globs(root) if who == "owner" else []
        if declined:
            data["local_only_declined"] = declined
        lines = [
            "local_only.always:    " + " ".join(lo["always"]),
            "local_only.default:   " + (" ".join(lo["default"]) or "(none)"),
            "local_only.sync_allow: " + " ".join(lo["sync_allow"]),
            *(["local_only_declined:  " + " ".join(declined)] if declined else []),
            "visibility_defaults:",
            *(f"  {entry['glob']} -> {entry['visibility']}" for entry in data["visibility_defaults"]),
            "surfaces.owner_only:  " + " ".join(data["surfaces"]["owner_only"]),
            "surfaces.shared:      " + " ".join(data["surfaces"]["shared"]),
            "shared_files:         " + (" ".join(data["shared_files"]) or "(none)"),
            "federation.enabled:   " + ("true" if data["federation"]["enabled"] else "false"),
            "federation_ceilings:",
            *(_ceiling_line(entry) for entry in data["federation_ceilings"]),
            *(
                ["federation_ceilings (overlay, narrowing only):"]
                + [_ceiling_line(entry) for entry in data["federation_ceilings_overlay"]]
                if data["federation_ceilings_overlay"]
                else []
            ),
            "federation_defaults:" + ("" if data["federation_defaults"] else "  (none)"),
            *(f"  {entry['glob']} -> {_scope_text(entry['scope'])}" for entry in data["federation_defaults"]),
            "warnings:             " + (" ".join(data["warnings"]) or "(none)"),
        ]
        return Output(data=data, lines=lines)

    # A delegate is shown its view's config: the live one names every delegate and the folders kept from it.
    _kb_run(args, reader, repo, as_json, body)


# ----- Shared Areas (Agnes #6090 §4, slice S1a): logic in scout/kb/share.py -------


def _share_values(extra: list[str], with_: list[str]) -> list[str]:
    """``--with a --with b``, ``--with a,b`` and ``--with a b`` (spare positionals) all name people."""
    return [v.strip() for raw in (*with_, *extra) for v in raw.split(",") if v.strip()]


def _owner_only(as_json: bool) -> None:
    """Sharing is the owner's act: a scheduled run (or any non-owner reader) may not change it (#486 §8.3)."""
    import os

    from scout.kb.reader import is_scheduled

    if is_scheduled(os.environ):
        _share_refused("refused: only the owner, in their own interactive session, may change what is shared", as_json)


def _share_refused(message: str, as_json: bool, code: int = 1) -> NoReturn:
    import json

    if as_json:
        print(json.dumps({"refused": message, "written": False}, indent=2))
    print(message, file=sys.stderr)
    raise typer.Exit(code)


def _interactive() -> bool:
    return sys.stdin.isatty()


def _pick_groups(directory: object) -> list[str]:
    """``--pick-group``: number the owner's Agnes share targets (Everyone left out) and read a choice."""
    from scout.kb.share import Directory

    if not isinstance(directory, Directory) or not _interactive():
        _share_refused("refused: --pick-group needs a vault linked to Agnes and a terminal", False)
    targets = [t for t in directory.share_targets() or [] if not t.is_everyone]
    if not targets:
        _share_refused("refused: Agnes returned no groups you can share with", False)
    for n, t in enumerate(targets, 1):
        print(f"  {n}. {t.name}  (group:{t.id})")
    answer = typer.prompt("Groups to share with (numbers, comma-separated)")
    picked: list[str] = []
    for part in answer.split(","):
        if not part.strip().isdigit() or not 1 <= int(part) <= len(targets):
            _share_refused(f"refused: {part.strip()!r} isn't one of the numbers above", False, 2)
        picked.append(f"group:{targets[int(part) - 1].id}")
    return picked


@kb_app.command("import")
def kb_import(
    folder: Path = typer.Argument(..., help="The folder of notes to bring in, such as an Obsidian vault."),
    name: str | None = typer.Option(None, "--name", help="What to call it in Scout (default: the folder's own name)."),
    exclude: list[str] = typer.Option(
        [], "--exclude", help="Leave out what matches this path or pattern, such as 'Templates/**'. Repeatable."
    ),
    include: list[str] = typer.Option(
        [], "--include", help="Bring in matching notes left out as private or as holding a key. Repeatable."
    ),
    open_names: bool = typer.Option(
        False, "--open-names", help="Let Scout say these notes' names in messages. The notes stay private."
    ),
    moved: bool = typer.Option(
        False, "--moved", help="This is a folder you imported before, now in another place or renamed."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would come in; write nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Import without asking (after reading the preview)."),
    as_json: bool = typer.Option(False, "--json", help="Print the preview, and what was written, as JSON."),
    repo: Path | None = typer.Option(None, "--repo", help="The Scout vault (default: yours, wherever you run this)."),
) -> None:
    """Copy a folder of your own notes into the knowledge base, marked private (owner only).

    Your folder is only read. Links between the notes keep working, and running it again brings in only what is new
    or changed; a copy you edited in Scout is never written over. Shows a preview and asks first.

    Exit 1 = refused or not confirmed.
    """
    import json
    import os

    from scout import paths
    from scout.kb import import_notes
    from scout.repo_sync import RepoSyncError, headless_gate

    def refuse(message: str) -> NoReturn:
        _share_refused(message, as_json)

    try:
        headless_gate(os.environ, "kb import")
        plan = import_notes.plan_import(
            repo or paths.data_dir(), folder, name=name, exclude=exclude, include=include,
            open_names=open_names, moved=moved,
        )  # fmt: skip
    except (import_notes.ImportRefused, RepoSyncError) as e:
        refuse(str(e))
    if not as_json:
        for line in import_notes.lines(plan):
            print(line)
    todo = bool(plan.writes or plan.uncommitted)
    result = import_notes.Result()
    if todo and not dry_run:
        if not yes:
            if as_json or not _interactive():
                if as_json:
                    print(json.dumps({**plan.to_json(), "written": 0, "commits": []}, indent=2))
                print("Preview only: nothing was written. Run it again with --yes to import.", file=sys.stderr)
                raise typer.Exit(1)
            if not typer.confirm("Import these notes?"):
                print("Nothing was written.")
                raise typer.Exit(1)
        try:
            result = import_notes.apply(plan, env=os.environ, progress=lambda line: print(line, file=sys.stderr))
        except import_notes.ImportRefused as e:
            refuse(str(e))
    if as_json:
        print(json.dumps({**plan.to_json(), "written": result.written, "commits": result.commits}, indent=2))
    elif dry_run:
        print("Dry run: nothing was written.")
    elif result.commits:
        print(f"Imported. To undo it: git -C {plan.vault} revert --no-edit {' '.join(reversed(result.commits))}")
    else:
        print("Nothing to import: Scout has it all.")


@kb_app.command("share")
def kb_share(
    target: str = typer.Argument(..., help="A folder (shared as <folder>/**) or one note of the vault."),
    extra: list[str] = typer.Argument(None, help="More people for --with (`--with a@example.com b@example.com`)."),
    with_: list[str] = typer.Option(
        [], "--with", help="An email, person:<email>, or group:<id or name>. Repeatable; commas work too."
    ),
    pick_group: bool = typer.Option(False, "--pick-group", help="Choose groups from your Agnes share targets."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Write without asking (after reading the preview)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the preview; write nothing."),
    as_json: bool = typer.Option(False, "--json", help="Print the preview (and whether it was written) as JSON."),
    repo: Path | None = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd)."),
) -> None:
    """Share a folder or note with named people or your Agnes groups (owner only).

    Previews the notes that would be newly shared, the ones left out (private,
    local-only, over their ceiling, deciding for themselves) and the copy
    warning, then writes scout-config.yaml → privacy.federation_defaults and
    turns sharing on. Agnes enforces it once you commit scout-config.yaml and
    then run `scoutctl repo sync`, which refuses while the change is uncommitted.

    On a vault linked to Agnes it also clears the stops `kb unshare` (or Agnes)
    made on this share for the people named here, so they read it again at once.
    That is the only way a stop is cleared, and only by the owner at the
    keyboard: a scheduled run, an agent run and a delegate checkout are refused.
    Exit 1 = refused or not confirmed, 2 = bad argument or a clear Scout refuses.
    """
    import json
    import os

    from scout.kb import share_stops
    from scout.kb.share import ShareRefused, ShareUsage, apply, directory_for, plan_share

    _owner_only(as_json)
    root = _kb_repo(repo)
    directory = directory_for(root)
    values = _share_values(extra or [], with_)
    if pick_group:
        values += _pick_groups(directory)
    try:
        plan = plan_share(root, target, values, directory=directory)
    except ShareUsage as e:
        _share_refused(f"error: {e}", as_json, 2)
    except ShareRefused as e:
        _share_refused(str(e), as_json)
    client, link_problem = share_stops.connect(root)
    view, why = share_stops.fetch_view(client)
    if view is not None:
        plan.clears = share_stops.share_clears(view, plan.target, plan.principals)
    else:
        plan.stops_note = link_problem or why
    if link_problem and not as_json:
        print(f"warning: {link_problem}: its stops on this share, if any, stay in force.", file=sys.stderr)
    clears = plan.clears if plan.clears else None
    if clears is not None and client is not None and not dry_run:
        refusal = share_stops.clear_refusal(root, os.environ, client)
        if refusal:
            _share_refused(refusal + "; nothing was written", as_json, 2)
    if not as_json:
        for line in plan.lines():
            print(line)
    written = False
    cleared: list[str] = []
    if (plan.changed or clears is not None) and not dry_run:
        if not yes:
            if not _interactive() or as_json:
                if as_json:
                    print(json.dumps({**plan.to_json(), "written": False, "cleared": []}, indent=2))
                print("Preview only: nothing was written. Re-run with --yes to share.", file=sys.stderr)
                raise typer.Exit(1)
            if not typer.confirm("Share these notes?"):
                print("Nothing was written.")
                raise typer.Exit(1)
        if plan.changed:
            apply(root, plan)
            written = True
        if clears is not None and client is not None:
            try:
                cleared = share_stops.apply_clears(root, os.environ, client, clears)
            except share_stops.ClearRefused as e:
                _share_refused(str(e), as_json, 2)
    if as_json:
        print(json.dumps({**plan.to_json(), "written": written, "cleared": cleared}, indent=2))
        return
    for line in cleared:
        print(line)
    if written:
        from scout.kb.share import SYNC_NOTE

        print("Wrote scout-config.yaml → privacy.federation_defaults.")
        print(SYNC_NOTE)
    elif not plan.changed and clears is None:
        print("Nothing to change: already shared that way.")


@kb_app.command("unshare")
def kb_unshare(
    target: str = typer.Argument(..., help="A shared folder or note."),
    extra: list[str] = typer.Argument(None, help="More people for --with."),
    with_: list[str] = typer.Option(
        [], "--with", help="Stop sharing with this person or group only (default: everyone). Repeatable."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would stop; write nothing."),
    as_json: bool = typer.Option(False, "--json", help="Print the result as JSON."),
    repo: Path | None = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd)."),
) -> None:
    """Stop sharing a folder or note, with some people or everyone (owner only).

    On a vault linked to Agnes, first asks Agnes to stop the share at once, so
    readers lose it from their next read (a stop for one member of a shared
    group included), then narrows scout-config.yaml →
    privacy.federation_defaults. Only `kb share` clears that stop. While Agnes
    has no stop endpoint, or can't be reached, the stop takes effect once you
    commit scout-config.yaml and run `scoutctl repo sync`. A note that shares
    itself in its own frontmatter is listed, not edited.

    Exit 1 = refused, 2 = bad argument, 4 = the vault was narrowed but Agnes
    didn't confirm every stop (unreachable, an error, a refusal): it may serve
    the share until the next sync, and running the same command again retries
    the stop. An Agnes without the stop endpoint, or with sharing off, isn't a
    failure (exit 0).
    """
    import json

    from scout.kb import share_stops
    from scout.kb.share import ShareRefused, ShareUsage, apply, directory_for, plan_unshare

    _owner_only(as_json)
    root = _kb_repo(repo)
    values = _share_values(extra or [], with_)
    try:
        plan = plan_unshare(root, target, values, directory=directory_for(root) if values else None)
    except ShareUsage as e:
        _share_refused(f"error: {e}", as_json, 2)
    except ShareRefused as e:
        _share_refused(str(e), as_json)
    client, link_problem = share_stops.connect(root)
    view, why = share_stops.fetch_view(client)
    wanted, notes = share_stops.unshare_stops(view, plan.target, plan.principals) if view is not None else ([], [])
    # The stop goes first (ruling 15): Agnes leaves the share out from the next read, before the vault changes.
    plan.agnes = share_stops.make_stops(client, view, why, wanted, notes, dry_run=dry_run, link_problem=link_problem)
    written = False
    if plan.changed and not dry_run:
        apply(root, plan)
        written = True
    if as_json:
        print(json.dumps({**plan.to_json(), "written": written}, indent=2))
        if plan.agnes.failed:
            raise typer.Exit(4)
        return
    for line in plan.lines():
        print(line)
    if not plan.changed and not plan.agnes.made and not plan.agnes.planned:
        print("Nothing to change: it wasn't shared that way.")
    if plan.agnes.failed:
        raise typer.Exit(4)


@kb_app.command("shares")
def kb_shares(
    reader: str | None = typer.Option(
        None,
        "--reader",
        help=_READER_HELP,
    ),
    as_json: bool = typer.Option(False, "--json", help="Print the shares as JSON."),
    repo: Path | None = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd)."),
) -> None:
    """List what this vault shares: per folder or note, the people, the notes shared and the notes left out.

    On a vault linked to Agnes it also shows the stops Agnes holds: open ones
    per share (who, since when), ones on shares the vault no longer lists, and
    the ones cleared in the last 30 days. Owner and autonomous readers only;
    another person's agent is denied (exit 3). Group names come from Agnes when
    the vault is linked.
    """
    args = _kb_args("shares", dict(locals()))

    def body(who: str, root: Path) -> object:

        from scout.kb import share_stops
        from scout.kb.privacy import FULL_READERS
        from scout.kb.read import Output
        from scout.kb.share import directory_for, group_names, list_shares, shares_lines

        if who not in FULL_READERS:
            return Output(data={"denied": True}, lines=["denied"], denied=1, code=3)
        enabled, rows = list_shares(root, reader=who)
        names = group_names(directory_for(root), rows)
        client, link_problem = share_stops.connect(root)
        view, why = share_stops.fetch_view(client) if client is not None else (None, None)
        if link_problem and who == "owner":  # a sandboxed autonomous run can't read the token: stay quiet there
            why = link_problem
        stops = {row.glob: share_stops.row_stops(view, row.glob) for row in rows}
        shares = [{**row.to_json(), "stops": [s.to_json() for s in stops[row.glob]]} for row in rows]
        agnes: dict[str, Any] = view.to_json() if view is not None else {"available": False, "note": why}
        granted = {row.glob: row.principals for row in rows if row.source == "default"} if enabled else {}
        served = share_stops.still_served(view, granted) if view is not None else []
        if view is not None:
            agnes["still_served"] = [{"glob": g, "principals": p} for g, p in served]
        data = {"enabled": enabled, "group_names": names, "shares": shares, "agnes": agnes}
        lines = shares_lines(enabled, rows, names, stops)
        lines += share_stops.stop_lines(view, why, [row.glob for row in rows])
        lines += share_stops.still_served_lines(served, granted)
        return Output(data=data, lines=lines)

    _kb_run(args, reader, repo, as_json, body, live=True)  # full readers only: a delegate is denied


def _ceiling_line(entry: dict[str, object]) -> str:
    kinds = entry.get("kinds")
    only = f" (kind: {', '.join(str(k) for k in kinds)})" if isinstance(kinds, list) else ""
    return f"  {entry['glob']}{only} -> {entry['ceiling']}"


def _scope_text(scope: object) -> str:
    return ", ".join(str(p) for p in scope) if isinstance(scope, list) else str(scope)


# ----- the labelled read gate (#453, spec §6.1): logic in scout/kb/read.py ------

_KB_ROOT_HELP = "KB root (default: <vault>/knowledge-base); the vault is the one holding it."
_SCHEMA_HELP = "Ontology schema (default: the KB's ontology/schema.yaml, else the engine's)."


def _kb_args(command: str, params: dict[str, object]) -> list[str]:
    """A command's arguments for the audit log's hash: ``[command, "k=v", ...]``."""
    return [command, *(f"{k}={params[k]}" for k in sorted(params))]


def _scheduled_vault(repo: Path | None, kb_root: str | None = None) -> tuple[Path | None, str | None]:
    """A scheduled run's vault and, when it may not go on, why: ``(vault, refusal)``.

    The vault is ``SCOUT_DATA_DIR``, which every scheduled runner (and ``delegate init``, in a mirror clone)
    exports, and must hold ``scout-config.yaml``. Never the cwd's repo, a ``--repo`` or the vault of a
    ``--kb-root`` of the run's choosing: a vault frame built at a folder above the vault, or outside it, would
    judge the write gate and the privacy policy there, so a note that is private by its path would be labelled
    as an ordinary one, and the audit line would leave the vault (#826's review). A ``--repo`` that names the
    same folder is fine, and so is a ``--kb-root`` inside the vault. ``vault`` is None when there is no vault to
    write the refusal's audit line to.
    """
    import os

    from scout import paths

    explicit = os.environ.get("SCOUT_DATA_DIR")
    if not explicit:
        return None, "a scheduled run reads and edits only the vault in SCOUT_DATA_DIR, and it isn't set"
    try:
        vault = paths.resolve_path(explicit)
    except (OSError, RuntimeError):
        return None, "SCOUT_DATA_DIR can't be resolved"
    if not (vault / paths.VAULT_MARKER).is_file():
        return None, f"SCOUT_DATA_DIR has no {paths.VAULT_MARKER}: not a Scout vault"
    if repo is not None:
        try:
            same = vault in (paths.resolve_path(repo), _kb_repo(repo).resolve())
        except (OSError, RuntimeError):
            same = False
        if not same:
            return vault, "a scheduled run reads and edits only its own vault (SCOUT_DATA_DIR), not --repo's"
    if kb_root is not None:
        try:
            inside = paths.resolve_path(kb_root).is_relative_to(vault)
        except (OSError, RuntimeError):
            inside = False
        if not inside:
            return vault, "a scheduled run reads only its own vault (SCOUT_DATA_DIR): --kb-root is outside it"
    return vault, None


def _kb_run(
    args: list[str],
    reader: str | None,
    repo: Path | None,
    as_json: bool,
    body: Callable[[str, Path], object],
    kb_root: str | None = None,
    writes: bool = False,
    live: bool = False,
) -> None:
    """Resolve the reader and vault, run ``body(reader, vault)`` (a ``scout.kb.read.Output``), print.

    Every call writes its audit line (non-owner readers, spec §7.4), failures
    too: a refused ``--reader``, a missing argument, a bad pattern or path
    (exit 2), a KB error, each with ``paths_returned`` 0. A scheduled run
    (:func:`scout.kb.reader.is_scheduled`: a run, a delegate, another
    person's agent) never chooses the vault: it is :func:`_scheduled_vault`'s,
    and a ``--repo`` or ``--kb-root`` elsewhere is refused (exit 3). ``writes``:
    the command changes notes, so its refusal's JSON says nothing was written.

    A delegate reader's ``body`` runs over its view (what its mirror would hold, :mod:`scout.delegate_view`),
    and is refused (exit 3) when that can't be built, so no kb command serves it the working tree. ``live``
    opts out, for a body that serves a delegate nothing from the vault's files (a refusal, the policy, a check
    only full readers run) or narrows to the view itself (``kb delta``, which needs the vault's history).
    A ``ViewError`` from ``body`` is the same refusal.

    In a sandboxed run with a broker, a verb in :data:`scout.sandbox.kb_broker.ALLOWED` is sent to the broker, which
    runs this same command outside the sandbox with the run's reader and vault; nothing is read here.
    """
    import json
    import os

    _to_run_broker(repo=repo, kb_root=kb_root)

    from scout.errors import KBError
    from scout.kb.read import Output, UsageError, audit, graph_vault
    from scout.kb.reader import delegate_id, is_scheduled, resolve_reader

    if is_scheduled(os.environ):
        # A delegate's --kb-root is load_graph's to refuse (a usage error), wherever it points.
        delegate = delegate_id(resolve_reader(None, os.environ)) is not None
        vault, refusal = _scheduled_vault(repo, None if delegate else kb_root)
        if refusal is not None:
            if vault is not None:
                audit(vault, resolve_reader(None, os.environ), args[0], args, Output(data=None))
            if as_json:
                print(json.dumps({"refused": refusal, **({"written": False} if writes else {})}, indent=2))
            print(f"refused: {refusal}", file=sys.stderr)
            raise typer.Exit(3)
        assert vault is not None
    else:
        vault = graph_vault(_kb_repo(repo), None if repo else kb_root)
    try:
        who = resolve_reader(reader, os.environ)
    except typer.BadParameter:
        audit(vault, resolve_reader(None, os.environ), args[0], args, Output(data=None))
        raise
    from scout.delegate_view import ViewError, root_for

    def unavailable(e: ViewError) -> NoReturn:
        audit(vault, who, args[0], args, Output(data=None, denied=1))
        if as_json:
            print(json.dumps({"refused": str(e)}, indent=2))
        print(f"refused: Scout can't show {who} the vault as its mirror would: {e}", file=sys.stderr)
        raise typer.Exit(3) from e

    root = vault
    if not live:
        try:
            root = root_for(vault, who)
        except ViewError as e:
            unavailable(e)
    try:
        out = body(who, root)
    except ViewError as e:
        unavailable(e)
    except UsageError as e:
        audit(vault, who, args[0], args, Output(data=None))
        print(f"error: {e}", file=sys.stderr)
        raise typer.Exit(2) from e
    except (typer.BadParameter, KBError):
        audit(vault, who, args[0], args, Output(data=None))
        raise
    assert isinstance(out, Output)
    audit(vault, who, args[0], args, out)
    for line in out.resolution:  # what a graph verb's name resolved to (#968): stderr keeps --json parseable
        print(line, file=sys.stderr if as_json else sys.stdout)
    if as_json:
        print(json.dumps(out.data, indent=2, default=str))
    elif isinstance(out.raw, bytes):
        sys.stdout.flush()
        sys.stdout.buffer.write(out.raw)
        sys.stdout.flush()
    elif out.raw is not None:
        sys.stdout.write(out.raw)
    else:
        for line in out.lines:
            print(line)
    raise typer.Exit(out.code)


def _view_rel(repo: Path | None, root: Path, path: str) -> str:
    """``path`` as a read over ``root`` takes it: when ``root`` is a delegate's view (:func:`_kb_run`'s ``served``),
    a path spelled from the vault is made vault-relative first, so it names the view's copy. Else ``path``."""
    from scout.delegate_view import is_mirror
    from scout.kb.privacy import normalize_rel
    from scout.kb.read import graph_vault

    if not Path(path).is_absolute() or not is_mirror(root):
        return path
    try:
        return normalize_rel(graph_vault(_kb_repo(repo), None).resolve(), path)
    except ValueError:
        return path


def _kb_graph_cmd(
    args: list[str],
    reader: str | None,
    repo: Path | None,
    kb_root: str | None,
    schema: str | None,
    as_json: bool,
    run: Callable[..., object],
    needs: tuple[tuple[str | None, str], ...] = (),
) -> None:
    """``_kb_run`` over the labelled graph: checks ``needs`` (value, name), then ``run(graph, vault)``."""

    def body(who: str, vault: Path) -> object:
        from scout.kb.read import load_graph

        for value, what in needs:
            _need(value, what)
        return run(load_graph(vault, who, kb_root, schema), vault)

    _kb_run(args, reader, repo, as_json, body, kb_root)


def _need(value: str | None, what: str) -> str:
    if not value:
        raise typer.BadParameter(f"{what} is required")
    return value


_R = typer.Option(None, "--reader", help=_READER_HELP)
_J = typer.Option(False, "--json", help="Print JSON; every result carries its label.")
_REPO = typer.Option(None, "--repo", help="Vault repo (default: the git top level of the cwd).")
_KBR = typer.Option(None, "--kb-root", help=_KB_ROOT_HELP)
_SCH = typer.Option(None, "--schema", help=_SCHEMA_HELP)


@kb_app.command("vault")
def kb_vault(
    as_json: bool = typer.Option(False, "--json", help="Print {vault, scoutctl, source, in_vault, reason}."),
) -> None:
    """Print the vault's absolute path, from any working directory. Exit 1 = no usable vault.

    From configuration only: SCOUT_DATA_DIR, else the engine pointer's vault, else ~/Scout (when there is no
    pointer); never the cwd, which only sets `in_vault`. `--json` adds the absolute `scoutctl` of this engine,
    which a skill calls with `--repo <vault>`; nothing in the vault is ever run. Reads no note.
    """
    import json
    import os

    from scout.kb.locate import engine_scoutctl, locate_vault

    try:
        cwd: Path | None = Path.cwd()
    except OSError:  # the working directory was deleted
        cwd = None
    loc = locate_vault(os.environ, cwd)
    if as_json:
        typer.echo(json.dumps(loc.as_json(engine_scoutctl())))
    else:
        if loc.vault is not None:
            typer.echo(str(loc.vault))
        if loc.reason:
            typer.echo(f"scoutctl kb vault: {loc.reason}", err=True)
    raise typer.Exit(0 if loc.vault is not None else 1)


@kb_app.command("files")
def kb_files(
    glob: list[str] | None = typer.Option(None, "--glob", help="Vault-relative glob; repeat to OR them."),
    max_files: int | None = typer.Option(None, "--max-files", help="Files printed. Default 500; 0 = no limit."),
    everything: bool = typer.Option(
        False, "--all", help="Print every file: the same as --max-files 0. A --max-files given wins over it."
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """List the files the reader may see, labelled (text: [private] prefix).

    The text output is bounded: over 500 files, every folder keeps a share and closing lines in
    parentheses say how many were left out, per folder, and how to narrow. --json lists every file
    unless --max-files is given (then the closing lines go to stderr).
    """
    params = dict(locals())
    # a listing at the default cap keeps the audit arguments it had before the cap existed
    if params["max_files"] is None:
        del params["max_files"]
    if not params["everything"]:
        del params["everything"]
    args = _kb_args("files", params)
    from scout.kb.read import FILES_MAX, Output, cmd_files

    cap = max_files if max_files is not None else 0 if everything or as_json else FILES_MAX

    def body(who: str, vault: Path) -> Output:
        out = cmd_files(vault, who, glob or (), cap)
        if as_json:  # the JSON form stays a list of files: what was left out goes to stderr
            for line in out.notice:
                print(line, file=sys.stderr)
        return out

    _kb_run(args, reader, repo, as_json, body)


@kb_app.command("usage")
def kb_usage(
    since: str = typer.Option("30d", "--since", help="How far back: <N>d (N >= 1) or an ISO date."),
    page: str | None = typer.Option(None, "--page", help="Also list who read this page, and why."),
    no_refresh: bool = typer.Option(False, "--no-refresh", help="Report from the ledger without refreshing it."),
    backfill: bool = typer.Option(
        False, "--backfill", help="First load the past year's transcripts into the ledger, whatever --since says."
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """Which sessions read which KB pages, and why; flags work on a project without reading its page.

    A read is opening the page's file or naming its path to kb read, kb entity or kb related; kb entity <Name>
    and kb related <Name> by entity name aren't counted, so such a session can show as a miss. Private pages
    print with a [private] prefix; --json gives every page its label. Refresh and --backfill write the ledger of
    the Scout data directory only.
    """
    args = _kb_args("usage", dict(locals()))

    def body(who: str, vault: Path) -> object:
        from datetime import UTC, datetime

        from scout import paths
        from scout.kb.read import Output, UsageError
        from scout.kb.usage import collect
        from scout.kb.usage.cli_args import parse_since, vault_page
        from scout.kb.usage.report import doc_labels, render_text, usage_report
        from scout.sessions import index

        if who not in ("owner", "autonomous"):
            raise UsageError("kb usage is only for the owner's own sessions")
        now = datetime.now(UTC)
        start = parse_since(since, now)
        rel = vault_page(vault, page) if page is not None else None
        # Both write the ledger: only into the Scout data directory, never a folder --repo names.
        own = paths.data_dir().resolve() == vault.resolve()
        if not no_refresh:
            if own:
                try:
                    index.run(use_gh=False, render=False)
                except Exception as e:
                    print(f"scout: kb usage: refresh failed: {error_site(e)}", file=sys.stderr)
            else:
                print("scout: kb usage: refresh skipped: --repo is not the Scout data directory", file=sys.stderr)
        note: list[str] = []
        if backfill and not own:
            print("scout: kb usage: backfill skipped: --repo is not the Scout data directory", file=sys.stderr)
        elif backfill:
            from scout.kb.usage.ledger import RETENTION

            reach = now - RETENTION  # as far as the ledger keeps; --since only sets the report window
            try:
                result = collect.backfill(
                    vault, index.default_options(vault).claude_home, since=reach, home=Path.home()
                )
                note.append(
                    f"Backfilled since {reach.date()}: {result.files_read} transcripts, {result.rows} rows"
                    + (f", {result.errors} errors" if result.errors else "")
                )
            except Exception as e:
                print(f"scout: kb usage: backfill failed: {error_site(e)}", file=sys.stderr)
        doc = usage_report(vault, who, since=start, now=now, page=rel)
        return Output(data=doc, lines=[*note, *render_text(doc)], labels=doc_labels(doc))

    _kb_run(args, reader, repo, as_json, body, writes=True, live=True)  # the owner's sessions only


@kb_app.command("search")
def kb_search(
    pattern: str = typer.Argument(
        ..., help="A regex (ripgrep syntax; Python's when rg is absent), or full-text terms with --ranked."
    ),
    glob: list[str] | None = typer.Option(None, "--glob", help="Vault-relative glob; repeat to OR them."),
    fixed: bool = typer.Option(False, "--fixed", help="Treat the pattern as a literal string."),
    ignore_case: bool = typer.Option(False, "-i", "--ignore-case", help="Case-insensitive."),
    ranked: bool = typer.Option(
        False, "--ranked", help="Full-text ranked search over KB notes via the active KBBackend."
    ),
    project: str | None = typer.Option(
        None, "--project", help="With --ranked, scope results to notes linked to or about this project."
    ),
    limit: int | None = typer.Option(None, "--limit", help="With --ranked, max notes returned (default 10)."),
    max_matches: int | None = typer.Option(
        None, "--max-matches", help="Matching lines printed in all. Default 200; 0 = no limit."
    ),
    max_per_file: int | None = typer.Option(
        None, "--max-per-file", help="Matching lines printed per file. Default 20; 0 = no limit."
    ),
    max_line: int | None = typer.Option(
        None, "--max-line", help="Characters printed per line, around the match. Default 400; 0 = whole lines."
    ),
    everything: bool = typer.Option(
        False, "--all", help="Print every matching line: the same as --max-matches 0 --max-per-file 0."
    ),
    order: str = typer.Option(
        "rank",
        "--order",
        help="rank: files with the most matching lines first, then the most recently changed. path: by path.",
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Search the reader's visible files only. Each match carries its file's label. Exit 2 = bad pattern.

    With no --glob it searches every listed file, not only knowledge-base/. Files with the most matching
    lines come first, then the most recently changed (--order path lists them by path). The text output is
    bounded: closing lines in parentheses say how many matches were left out, per top-level folder, and how
    to narrow. --json prints every match whole unless a --max-* option is given (then they go to stderr).
    """
    params = dict(locals())
    given = {k: params.pop(k) for k in ("max_matches", "max_per_file", "max_line")}
    given = {k: v for k, v in given.items() if v is not None}
    if not params["everything"]:
        del params["everything"]
    if params["order"] == "rank":  # the default keeps the audit arguments a search had before --order
        del params["order"]
    if not params["ranked"]:
        del params["ranked"]
    for opt_k in ("project", "limit", "kb_root", "schema"):
        if params[opt_k] is None:
            del params[opt_k]
    # a search at the default caps keeps the audit arguments it had before the caps existed
    args = _kb_args("search", params | given)
    from scout.kb.read import Output, UsageError, cmd_ranked_search, cmd_search

    if ranked:
        if glob or fixed or ignore_case or everything or given or order != "rank":

            def bad_opts(_who: str, _vault: Path) -> Output:
                raise UsageError("--ranked cannot be combined with --glob, --fixed, -i, --all, --order or --max-*")

            _kb_run(args, reader, repo, as_json, bad_opts, kb_root, live=True)
        _kb_run(
            args,
            reader,
            repo,
            as_json,
            lambda who, vault: cmd_ranked_search(
                vault, who, pattern, project, limit if limit is not None else 10, kb_root, schema
            ),
            kb_root,
        )
    if project is not None or limit is not None:

        def need_ranked(_who: str, _vault: Path) -> Output:
            raise UsageError("--project and --limit require --ranked")

        _kb_run(args, reader, repo, as_json, need_ranked, kb_root, live=True)

    lifted = dict.fromkeys(("max_matches", "max_per_file"), 0) if everything or as_json else {}
    caps = lifted | ({"max_line": 0} if as_json else {}) | given

    def body(who: str, vault: Path) -> Output:
        out = cmd_search(vault, who, pattern, glob or (), fixed, ignore_case, **caps, order=order)
        if as_json:  # the JSON form stays a list of matches: what was left out goes to stderr
            for line in out.notice:
                print(line, file=sys.stderr)
        return out

    _kb_run(args, reader, repo, as_json, body)


@kb_app.command("read")
def kb_read(
    path: str = typer.Argument(..., help="A vault file (any spelling)."),
    lines: str | None = typer.Option(
        None,
        "--lines",
        help="Only these lines, 1-based and inclusive: A:B, A: (to the end), :B (the first B), -N: (the last N). "
        "In place of sed -n, head and tail.",
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """Print a file with its label. Exit 3 = not visible to the reader; 2 = not a vault file or a bad --lines."""
    params = dict(locals())
    if lines is None:
        del params["lines"]  # a whole-file read's audit arguments stay as they were
    args = _kb_args("read", params)
    from scout.kb.read import cmd_read

    def body(who: str, vault: Path) -> object:
        return cmd_read(vault, who, _view_rel(repo, vault, path), lines)

    _kb_run(args, reader, repo, as_json, body)


@kb_app.command("stat")
def kb_stat(
    paths: list[str] | None = typer.Argument(None, help="Vault files (any spelling)."),
    glob: list[str] | None = typer.Option(None, "--glob", help="Vault-relative glob; repeat to OR them."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """Each file's size, labelled: bytes, lines, words. In place of wc, ls -l and stat.

    Exit 3 = a named file is not visible to the reader (its row has no counts); 2 = not a vault file.
    """
    args = _kb_args("stat", dict(locals()))
    from scout.kb.read import cmd_stat

    def body(who: str, vault: Path) -> object:
        return cmd_stat(vault, who, [_view_rel(repo, vault, p) for p in paths or ()], glob or ())

    _kb_run(args, reader, repo, as_json, body)


@kb_app.command("edit")
def kb_edit(
    path: str | None = typer.Argument(
        None, help="A note under knowledge-base/ or action-items/context/; omit it to edit several (below)."
    ),
    ops: str = typer.Option(
        ...,
        "--ops",
        help="- : a JSON list of operations on stdin (a quoted heredoc): replace, regex, insert, append, "
        "frontmatter, patch. See `scout/kb/edit.py`.",
    ),
    check: bool = typer.Option(False, "--check", help="Apply the operations and report, but write nothing."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """Change a note by rule, in place of a python/sed script. Prints counts, never the note's text.

    --ops is a JSON list, applied in order: {"op": "replace", "old", "new", "count", "first"} (a literal string;
    count is the matches the note must hold, default 1, or "all"; first: true replaces only the first);
    {"op": "regex", "pattern", "new", "count", "first", "flags"} (re.sub, flags from imsx); {"op": "insert",
    "text", "heading", "at": "end"|"start", "create"} (under the one heading that matches the line exactly;
    create adds it at the end) or {"op": "insert", "text", "after"|"before": "<anchor>"} (as lines next to the
    one line holding the anchor); {"op": "append", "text"}; {"op": "frontmatter", "field", "value"} or
    {"op": "frontmatter", "field", "remove": true}; {"op": "patch", "diff"} (one file's unified diff).
    Without <path>, --ops is {"<path>": [ops], ...}: up to 10 notes in one call.

    All operations, on every note, apply or nothing is written. Exit 1 = an operation didn't fit (a count, a
    heading, an anchor, a hunk) or a note changed meanwhile; 2 = bad --ops or not a note; 3 = refused (the reader,
    the write gate, a privacy label it would change, or a scheduled run's --repo naming another vault); 4 = a
    write failed after some notes were written (files[].written says which): Read them before running it again.
    """
    args = _kb_args("edit", dict(locals()))

    def body(who: str, vault: Path) -> object:
        from scout.kb.edit import MAX_OPS_BYTES, cmd_edit, load_ops
        from scout.kb.read import UsageError

        if ops != "-":  # never a file: its content would come back in the errors
            raise UsageError("--ops takes - and the operations on stdin")
        raw = sys.stdin.read(MAX_OPS_BYTES + 1)
        return cmd_edit(vault, who, load_ops(raw, path), check=check)

    # a write: it goes to the vault or is refused (cmd_edit judges the reader), never to a delegate's view
    _kb_run(args, reader, repo, as_json, body, writes=True, live=True)


@kb_app.command("undo")
def kb_undo(
    commits: list[str] = typer.Argument(..., help="The saves to undo: commit ids from `kb delta`."),
    note: list[str] = typer.Option([], "--note", help="Undo only this note's changes. Repeat for more notes."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change; write nothing."),
    reason: str | None = typer.Option(
        None, "--reason", help="Why, in a line. Later runs read it before they edit these notes."
    ),
    yes: bool = typer.Option(False, "--yes", "-y", help="Undo without asking."),
    as_json: bool = typer.Option(False, "--json", help="Print the preview or the result as JSON."),
    repo: Path | None = _REPO,
) -> None:
    """Take back what saves did to the notes, and keep every later edit (owner only).

    Undoes the files under knowledge-base/ that these saves changed, in one new commit. Edits made since to other
    lines stay. Anything you typed in these notes while the run was going was saved with it and goes back too, so
    check the lines first (--dry-run). Several saves are undone together, newest first; a merge is never undone, only
    the saves it brought in. If one note can't be undone (the same lines were
    edited again, it has unsaved edits, or it would become readable by more people), nothing is written and the
    answer says why; name the others with --note to undo them alone. Undo the new commit to get the changes back.
    Refused while a run is live.

    Scout's runs are told of the undo and of --reason, so that they don't make the same change again unless there is
    new evidence for it, and then ask you first (see `kb undone`).

    Exit 1 = refused or not confirmed, nothing was written (unless it says otherwise); 2 = a bad commit id or --note.
    """
    import json
    import os

    from scout.kb import undo
    from scout.repo_sync import RepoSyncError, headless_gate

    root = _kb_repo(repo)
    try:
        headless_gate(os.environ, "Undoing a change to the notes")
        undo.clean_reason(reason)  # one that is too long is refused before anything is shown
        plan = undo.preview(root, commits, note)
        if not as_json:
            for f in plan.files:
                if f.diff:
                    print(f"--- {f.old_path or f.path}\n+++ {f.path}\n{f.diff}")
                    if f.diff_cut:
                        print("(the rest of this note's changes isn't shown)")
            for line in plan.lines():
                print(line)
        if plan.ops and not plan.refused and not dry_run:
            if not yes and (as_json or not _interactive()):
                raise RepoSyncError("not_confirmed", "Preview only: nothing was written. Re-run with --yes to undo.")
            if not yes and not typer.confirm("Undo these changes?"):
                print("Nothing was written.")
                raise typer.Exit(1)
            plan = undo.undo(root, commits, note, reason=reason)
    except RepoSyncError as e:
        if as_json:
            print(json.dumps({"schema_version": undo.SCHEMA_VERSION, "error": e.code, "message": e.message}, indent=2))
        print(e.message, file=sys.stderr)
        raise typer.Exit(2 if e.code == "bad_arguments" else 1) from None
    if as_json:
        print(json.dumps(plan.to_json(), indent=2))
    elif plan.undone:
        print(f"Undone in {plan.commit}. To get the changes back: scoutctl kb undo {plan.commit}")
    elif plan.refused:
        print("Nothing was written.", file=sys.stderr)
    elif not plan.ops:
        print("Nothing to undo.")
    if plan.refused:
        raise typer.Exit(1)


@kb_app.command("undone")
def kb_undone(
    paths: list[str] | None = typer.Argument(None, help="Notes or folders, vault-relative (default: every note)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """The changes to notes that you took back with `kb undo` and that nobody has put back since, newest first.

    Each with your reason, and the change as a diff: `+` is what it had added, `-` what it had removed. A run reads
    this before it edits a note, and doesn't make the same change again without new evidence.

    Any reader but you and your runs gets nothing. Exit 1 = the vault's history can't be read.
    """
    args = _kb_args("undone", dict(locals()))

    def body(who: str, vault: Path) -> object:
        from scout.kb.undone import cmd_undone

        return cmd_undone(vault, who, paths or [])

    _kb_run(args, reader, repo, as_json, body, live=True)


@kb_app.command("rename")
def kb_rename(
    note: str = typer.Argument(..., help="The note: its path, its name or an alias."),
    name: str = typer.Argument(..., help='Its new name, as people read it: "Sam Rivera".'),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change; write nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Rename without asking."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """Give a note a new name, and change every link to it (the owner only; a run may only preview).

    Changes the file name, the note's name and heading, and the links in every note, in one save. The old name stays
    as an alias. A link that may mean another note, and the old name in plain text, are listed and left alone.
    `scoutctl kb undo <save>` takes it back.

    Exit 1 = refused or not confirmed, nothing was written (unless it says otherwise).
    """
    from scout.kb import rename

    args = _kb_args("rename", dict(locals()))
    _kb_rename(
        args, lambda root, who: rename.plan_rename(root, note, name, reader=who), dry_run, yes, reader, as_json, repo
    )


@kb_app.command("merge")
def kb_merge(
    note: str = typer.Argument(..., help="The note that goes: its path, its name or an alias."),
    into: str = typer.Argument(..., help="The note that stays and takes in the other's text."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change; write nothing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Merge without asking."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """Make two notes about the same thing one, and change every link (the owner only; a run may only preview).

    All text of both notes is kept, and the stricter privacy of the two. The names of the note that goes become
    aliases of the one that stays. One save, which `scoutctl kb undo <save>` takes back.

    Exit 1 = refused or not confirmed, nothing was written (unless it says otherwise).
    """
    from scout.kb import rename

    args = _kb_args("merge", dict(locals()))
    _kb_rename(
        args, lambda root, who: rename.plan_merge(root, note, into, reader=who), dry_run, yes, reader, as_json, repo
    )


@kb_app.command("forget")
def kb_forget(
    person: str = typer.Argument(..., help="Their full name, or their note: its path, name or an alias."),
    also: list[str] | None = typer.Option(
        None, "--also", help="One more name, email or Slack id that is only theirs (repeatable)."
    ),
    remove: bool = typer.Option(False, "--remove", help="After you confirm, take the name out of the present files."),
    confirm: str | None = typer.Option(None, "--confirm", help="With --remove: the code its preview printed."),
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """List every place that names a person: notes, tasks, logs, history and shared copies (the owner only).

    Writes nothing. With --remove it shows each change and asks first. Then it deletes their note, takes their name out
    of the other files, and saves that as one change. It never erases history: earlier versions keep the name, and so
    do backups and copies until they sync. Exit 1 = refused or not confirmed, nothing was removed.
    """
    # The audit log keeps no trace of who was asked about, not even a hash of the name.
    args = ["forget", f"remove={remove}"]

    def body(who: str, root: Path) -> object:
        from scout.kb import forget
        from scout.kb.read import Output
        from scout.kb.rename import Refused
        from scout.repo_sync import RepoSyncError

        def not_confirmed() -> RepoSyncError:
            return RepoSyncError("not_confirmed", "Nothing was removed.")

        try:
            if confirm and not remove:
                raise RepoSyncError("usage", "--confirm goes with --remove. Nothing was removed.")
            code = confirm
            if not code:
                found = forget.report(root, person, also or (), reader=who)
                if not remove:
                    return Output(data=found.to_json(), lines=[*found.lines(), "", *forget.next_step(found)])
                if found.removal is None:
                    raise found.refused or not_confirmed()
                if not found.removal.any:
                    raise Refused("nothing_to_do", "Nothing here can be removed.")
                lines = [*found.removal.preview(), "", "What stays:", *found.stays()]
                if as_json or not _interactive():
                    again = f"Nothing was removed. To remove exactly this, add: --confirm {found.removal.code}"
                    return Output(data=found.to_json(), lines=[*lines, "", again], code=1)
                print("\n".join(lines))
                if not typer.confirm("Remove this?"):
                    raise not_confirmed()
                code = found.removal.code
            done = forget.apply(root, person, also or (), confirm=code, reader=who)
        except (Refused, RepoSyncError) as e:
            print(e.message, file=sys.stderr)
            paths = e.paths if isinstance(e, Refused) else []
            error = {"error": e.code, "message": e.message, "paths": paths}
            return Output(data={"schema_version": forget.SCHEMA_VERSION, "removed": False, **error}, code=1)
        assert done.removal is not None
        return Output(data=done.to_json(), lines=[*done.removal.summary(), "", *done.lines()])

    _kb_run(args, None, repo, as_json, body, writes=True, live=True)


def _kb_rename(
    args: list[str],
    plan: Callable[[Path, str], object],
    dry_run: bool,
    yes: bool,
    reader: str | None,
    as_json: bool,
    repo: Path | None,
) -> None:
    """``kb rename`` and ``kb merge``: preview, ask, apply."""

    def body(who: str, root: Path) -> object:
        import os

        from scout.kb import rename
        from scout.kb.read import Output
        from scout.repo_sync import RepoSyncError, headless_gate

        def show(change: rename.Change) -> list[str]:
            out: list[str] = []
            for f in change.files:
                if f.diff:
                    out.append(f"--- {f.old_path or f.path}\n+++ {f.path}\n{f.diff}")
                    if f.diff_cut:
                        out.append("(the rest of this note's changes isn't shown)")
            return [*out, *change.lines()]

        try:
            if not dry_run:
                headless_gate(os.environ, "Renaming or merging notes (a run may only preview it, with --dry-run)")
                if who != "owner":
                    raise RepoSyncError("not_the_owner", "refused: only the owner renames or merges notes")
            change = plan(root, who)
            assert isinstance(change, rename.Change)
            labels: list[Mapping[str, Any]] = [label.to_json() for label in change.labels]
            if dry_run:
                return Output(data=change.to_json(), lines=[*show(change), "Nothing was written."], labels=labels)
            if not yes:
                if as_json or not _interactive():
                    raise RepoSyncError(
                        "not_confirmed", "Nothing was written. Preview it with --dry-run, then use --yes."
                    )
                print("\n".join(show(change)))
                if not typer.confirm("Make this change?"):
                    return Output(data=None, lines=["Nothing was written."], labels=labels, code=1)
            shown = None if yes else change
            change = rename.apply(root, lambda: cast("rename.Change", plan(root, who)), shown=shown)
        except (rename.Refused, RepoSyncError) as e:
            paths = e.paths if isinstance(e, rename.Refused) else []
            print(e.message, file=sys.stderr)
            error = {"error": e.code, "message": e.message, "paths": paths}
            return Output(data={"schema_version": rename.SCHEMA_VERSION, **error}, code=1)
        done = f"Done in {change.commit}. To take it back: scoutctl kb undo {change.commit}"
        return Output(data=change.to_json(), lines=[*(change.lines() if yes else []), done], labels=labels)

    # Owner's write, or a full reader's preview: a delegate is refused, never served its view.
    _kb_run(args, reader, repo, as_json, body, writes=True, live=True)


@kb_app.command("delta")
def kb_delta(
    since: str = typer.Option(
        ..., "--since", help="A commit (the commits after it), a duration (8h, 2d, 1w) or a date (2026-12-01)."
    ),
    diff: bool = typer.Option(False, "--diff", help="Include each commit's unified diff (may hold private content)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """The vault's commits since a point, newest first, each changed path labelled. Exit 2 = bad --since.

    Paths the reader can't see are removed and commits left with none dropped:
    an agent reader gets nothing.
    """
    args = _kb_args("delta", dict(locals()))

    def body(who: str, vault: Path) -> object:
        from scout.delegate_view import view_for
        from scout.kb.delta import cmd_delta
        from scout.kb.read import UsageError

        # Git history isn't in a view: a delegate walks the vault's, narrowed to the paths its view holds,
        # and gets no diff (a commit's lines aren't redacted as the mirror redacts them).
        view = view_for(vault, who)
        if view is not None and diff:
            raise UsageError("--diff isn't available to a delegate reader: its mirror holds no history")
        return cmd_delta(vault, who, since, diff, shown=None if view is None else view.paths)

    _kb_run(args, reader, repo, as_json, body, live=True)


kb_git_app = typer.Typer(
    help="Read-only git in the vault, narrowed per reader: HEAD, status, a diff, a file at HEAD. History: `kb delta`."
)
kb_app.add_typer(kb_git_app, name="git")


@kb_git_app.command("head")
def kb_git_head(reader: str | None = _R, as_json: bool = _J, repo: Path | None = _REPO) -> None:
    """HEAD's commit and branch."""
    args = _kb_args("git-head", dict(locals()))
    from scout.kb.git_meta import cmd_head

    _kb_run(args, reader, repo, as_json, lambda who, vault: cmd_head(vault, who), live=True)


@kb_git_app.command("status")
def kb_git_status(
    paths: list[str] | None = typer.Argument(None, help="Paths or folders, vault-relative (default: the vault)."),
    untracked_all: bool = typer.Option(
        False, "--untracked-all", "-u", help="List each untracked file, not just its folder (git's -uall)."
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """`git status --short` of the named paths, each entry labelled; entries the reader can't see are left out."""
    args = _kb_args("git-status", dict(locals()))

    def body(who: str, vault: Path) -> object:
        from scout.delegate_view import view_for
        from scout.kb.git_meta import cmd_status

        view = view_for(vault, who)
        return cmd_status(
            vault, who, paths or [], untracked_all=untracked_all, shown=None if view is None else view.paths
        )

    _kb_run(args, reader, repo, as_json, body, live=True)


@kb_git_app.command("diff")
def kb_git_diff(
    paths: list[str] = typer.Argument(..., help="The paths to diff, vault-relative."),
    cached: bool = typer.Option(False, "--cached", help="The index against HEAD (what a commit would record)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """The working tree's diff against the index for the named paths. Exit 3 = a path the reader can't see (no diff);
    2 = a bad path, a delegate reader, or a diff too large to print."""
    args = _kb_args("git-diff", dict(locals()))
    from scout.kb.git_meta import cmd_diff

    _kb_run(args, reader, repo, as_json, lambda who, vault: cmd_diff(vault, who, paths, cached=cached), live=True)


@kb_git_app.command("show")
def kb_git_show(
    path: str = typer.Argument(..., help="A vault-relative path."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
) -> None:
    """A file's content at HEAD, byte for byte (`> <path>.restore && mv <path>.restore <path> || rm -f <path>.restore`
    restores it); its label goes to stderr. Exit 3 = not visible to the reader; 2 = no file at HEAD, too large, or a
    delegate reader."""
    args = _kb_args("git-show", dict(locals()))

    def body(who: str, vault: Path) -> object:
        from scout.kb.git_meta import cmd_show
        from scout.kb.read import _mark

        shown = cmd_show(vault, who, path)
        if shown.label is not None and not as_json and _mark(shown.label):
            print(f"{_mark(shown.label)}{shown.label.path}", file=sys.stderr)
        return shown.out

    _kb_run(args, reader, repo, as_json, body, live=True)


_SURFACE_HELP = "Where the text goes: a surface id from `kb policy` (slack, web_query ...). Unknown ids are shared."


@kb_app.command("check-outbound")
def kb_check_outbound(
    file: str = typer.Argument(..., help="The draft to check (e.g. .scout-cache/outbound-draft.md); - for stdin."),
    surface: str = typer.Option(..., "--surface", help=_SURFACE_HELP),
    reader: str | None = _R,
    as_json: bool = typer.Option(False, "--json", help='Print {"ok": bool, "lines": [...]}.'),
    repo: Path | None = _REPO,
) -> None:
    """Check a draft bound for a surface for private content (spec §8.2 matchers).

    Exit 0 (`ok`): it may go. Exit 1: it names or links a private note; prints
    only the offending line numbers, never what matched. An owner-only surface
    always passes. Exit 2: the file can't be read, or an agent reader.
    """
    args = _kb_args("check-outbound", dict(locals()))
    from scout.kb.outbound import cmd_check_outbound

    # full readers only (it needs the private terms): a delegate is refused before anything is read
    _kb_run(args, reader, repo, as_json, lambda who, vault: cmd_check_outbound(vault, who, file, surface), live=True)


@kb_app.command("check-query")
def kb_check_query(
    text: str = typer.Argument(..., help="The query text, before it goes to a connector or web search."),
    surface: str = typer.Option(..., "--surface", help=_SURFACE_HELP),
    reader: str | None = _R,
    as_json: bool = typer.Option(False, "--json", help='Print {"ok": bool}.'),
    repo: Path | None = _REPO,
) -> None:
    """Check a connector or web query for private content. Exit 1 (`blocked`) = don't send it.

    Prints only `ok` or `blocked`. Exit 2: an agent reader.
    """
    args = _kb_args("check-query", dict(locals()))
    from scout.kb.outbound import cmd_check_query

    _kb_run(args, reader, repo, as_json, lambda who, vault: cmd_check_query(vault, who, text, surface), live=True)


@kb_app.command("resolve")
def kb_resolve(
    name: str = typer.Argument(..., help="A name, alias or slug."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Map a name, alias or slug to its canonical file among visible notes. Exit 1 = no match."""
    args = _kb_args("resolve", dict(locals()))
    from scout.kb.read import cmd_resolve

    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, lambda g, vault: cmd_resolve(vault, g.reader, g, name))


@kb_app.command("query")
def kb_query(
    type_: str | None = typer.Option(None, "--type", help="Entity type."),
    status: str | None = typer.Option(None, "--status", help="Status."),
    exclude_status: str | None = typer.Option(None, "--exclude-status", help="Comma-separated statuses to exclude."),
    domain: str | None = typer.Option(None, "--domain", help="Domain."),
    deadline_before: str | None = typer.Option(None, "--deadline-before", help="ISO date: deadline <= this."),
    visibility: str | None = typer.Option(None, "--visibility", help="normal | private."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """The ontology query (parser.py query), with the reader filter and labels."""
    args = _kb_args("query", dict(locals()))
    from datetime import date

    from scout.kb.read import cmd_query

    option_error = None
    if visibility not in (None, "normal", "private"):
        option_error = typer.BadParameter("use normal or private", param_hint="--visibility")
    elif deadline_before is not None:
        # fromisoformat also accepts week dates and compact dates, which do not sort as YYYY-MM-DD.
        try:
            canonical = date.fromisoformat(deadline_before).isoformat()
        except ValueError:
            canonical = None
        if canonical != deadline_before:
            option_error = typer.BadParameter(
                "use a calendar date in YYYY-MM-DD format", param_hint="--deadline-before"
            )

    if option_error is not None:

        def refuse(_who: str, _vault: Path) -> object:
            raise option_error

        _kb_run(args, reader, repo, as_json, refuse, kb_root, live=True)
    filters = {
        "type": type_,
        "status": status,
        "domain": domain,
        "deadline_before": deadline_before,
        "exclude_status": exclude_status,
    }
    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, lambda g, _v: cmd_query(g, filters, visibility))


@kb_app.command("related")
def kb_related(
    name: str | None = typer.Argument(None, help="Entity name."),
    name_opt: str | None = typer.Option(None, "--name", help="Entity name (parser.py spelling)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Relationships from an entity, each target labelled."""
    args = _kb_args("related", dict(locals()))
    from scout.kb.read import cmd_related

    target = name_opt or name
    run = lambda g, _v: cmd_related(g, str(target))  # noqa: E731
    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, run, ((target, "NAME"),))


@kb_app.command("traverse")
def kb_traverse(
    name: str | None = typer.Argument(None, help="Start entity."),
    name_opt: str | None = typer.Option(None, "--name", help="Start entity (parser.py spelling)."),
    hops: int | None = typer.Option(None, "--hops", help="Max hops (default 2)."),
    rels: str | None = typer.Option(
        None, "--rels", "--rel-types", help="Comma-separated relationship types to follow."
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Entities reachable from a start entity (BFS), each labelled."""
    args = _kb_args("traverse", dict(locals()))
    from scout.kb.read import cmd_traverse

    start = name_opt or name
    run = lambda g, _v: cmd_traverse(g, str(start), hops, rels)  # noqa: E731
    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, run, ((start, "NAME"),))


@kb_app.command("path")
def kb_path(
    source: str | None = typer.Argument(None, help="Source entity."),
    target: str | None = typer.Argument(None, help="Target entity."),
    name_opt: str | None = typer.Option(None, "--name", help="Source entity (parser.py spelling)."),
    to: str | None = typer.Option(None, "--to", help="Target entity (parser.py spelling)."),
    hops: int | None = typer.Option(None, "--hops", help="Max hops (default 6)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """The shortest typed path between two entities, each node labelled."""
    args = _kb_args("path", dict(locals()))
    from scout.kb.read import cmd_path

    src, dst = name_opt or source, to or target
    run = lambda g, _v: cmd_path(g, str(src), str(dst), hops)  # noqa: E731
    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, run, ((src, "SOURCE"), (dst, "TARGET")))


@kb_app.command("neighbors")
def kb_neighbors(
    name: str | None = typer.Argument(None, help="Seed entity name."),
    name_opt: str | None = typer.Option(None, "--name", help="Seed entity name."),
    depth: int | None = typer.Option(None, "--depth", help="Max hop depth (default 2)."),
    rels: str | None = typer.Option(
        None, "--rels", "--rel-types", help="Comma-separated relationship types to follow."
    ),
    node_types: str | None = typer.Option(None, "--node-types", help="Comma-separated target entity types to keep."),
    limit: int | None = typer.Option(None, "--limit", help="Maximum neighbors to return (--ranked: default 15)."),
    ranked: bool = typer.Option(
        False,
        "--ranked",
        help="Rank notes of any layer by a walk over typed edges and body links, instead of the typed BFS.",
    ),
    seeds: list[str] | None = typer.Option(None, "--seed", help="--ranked: another seed name (repeatable)."),
    layer: str | None = typer.Option(
        None, "--layer", help="--ranked: comma-separated layers or knowledge-base folders to keep (people,sources)."
    ),
    typed_only: bool = typer.Option(
        False, "--typed-only", help="Today's typed BFS, even with --ranked (what ranked will default over)."
    ),
    typed_walk: bool = typer.Option(False, "--typed-walk", help="--ranked: walk typed edges only, no body links."),
    all_notes: bool = typer.Option(
        False, "--all-notes", help="--ranked: return notes from the whole vault, not only the KB root."
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Multi-hop typed neighbourhood around an entity via the active KBBackend, labelled.

    With --ranked: the top notes of any layer under the KB root around the seeds, by a personalised
    PageRank over typed edges and body links, each with its score and why. --typed-only keeps
    today's typed BFS, with or without --ranked.
    """
    args = _kb_args("neighbors", dict(locals()))
    from scout.kb.read import UsageError, cmd_neighbors, cmd_neighbors_ranked

    seed = name_opt or name
    walk = ranked and not typed_only
    walk_flags = {
        "--seed": bool(seeds),
        "--layer": layer is not None,
        "--typed-walk": typed_walk,
        "--all-notes": all_notes,
    }
    bfs_flags = {"--depth": depth is not None, "--rels": rels is not None, "--node-types": node_types is not None}

    def body(who: str, vault: Path) -> object:
        _need(seed, "NAME")
        if walk:
            if used := [f for f, on in bfs_flags.items() if on]:
                raise UsageError(f"{', '.join(used)} only apply to the typed BFS, not --ranked (add --typed-only)")
            names = [str(seed), *(seeds or [])]
            budget = 15 if limit is None else limit
            return cmd_neighbors_ranked(vault, who, names, budget, layer, typed_walk, all_notes, kb_root, schema)
        if used := [f for f, on in walk_flags.items() if on]:
            why = "--typed-only runs the typed BFS" if ranked else "they need --ranked"
            raise UsageError(f"{', '.join(used)} only apply to the ranked walk: {why}")
        hops = 2 if depth is None else depth
        return cmd_neighbors(vault, who, str(seed), hops, rels, node_types, limit, kb_root, schema)

    _kb_run(args, reader, repo, as_json, body, kb_root)


@kb_app.command("paths")
def kb_paths(
    source: str | None = typer.Argument(None, help="Source entity."),
    target: str | None = typer.Argument(None, help="Target entity."),
    name_opt: str | None = typer.Option(None, "--name", help="Source entity."),
    to: str | None = typer.Option(None, "--to", help="Target entity."),
    hops: int = typer.Option(6, "--hops", help="Max hops (default 6)."),
    rels: str | None = typer.Option(
        None, "--rels", "--rel-types", help="Comma-separated relationship types to follow."
    ),
    k: int = typer.Option(1, "--k", help="Number of shortest paths to return (default 1)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Up to k shortest typed paths between two entities via the active KBBackend, labelled."""
    args = _kb_args("paths", dict(locals()))
    from scout.kb.read import cmd_paths

    src, dst = name_opt or source, to or target

    def body(who: str, vault: Path) -> object:
        _need(src, "SOURCE")
        _need(dst, "TARGET")
        return cmd_paths(vault, who, str(src), str(dst), hops, rels, k, kb_root, schema)

    _kb_run(args, reader, repo, as_json, body, kb_root)


@kb_app.command("via", context_settings={"ignore_unknown_options": True})
def kb_via(
    chain: list[str] | None = typer.Argument(
        None,
        metavar="START STEP... [--and START STEP...] [--exclude-hubs[=N]]",
        help="A start entity (a name, alias, path, wikilink or partial name), then one or more steps.",
        show_default=False,
    ),
    max_depth: int = typer.Option(4, "--max-depth", help="Most hops a STEP+ closure takes (default 4)."),
    status: str | None = typer.Option(
        None, "--status", help="Keep members with these statuses (comma-separated); 'open' = not done/archived/closed."
    ),
    type_: str | None = typer.Option(None, "--type", help="Keep members of these entity types (comma-separated)."),
    limit: int = typer.Option(
        50, "--limit", help="Most members returned, fewest hops first (default 50; 0 = all). Says when it cut."
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Shared people, people on both, blast radius.

    Exact sets from typed relationship chains, with evidence. Use it for "which projects share a
    person with X", "who worked on both X and Y" and "what does a slip of X affect": it follows a
    chain of relationship types from START and returns every entity at the end, each with its hop
    count and the nodes that connect it (no ranking; --limit caps how many come back).

    \b
    STEP is REL[,REL...][+][:TYPE[,TYPE...]]:
      REL     a relationship type as frontmatter writes it (works_on), or 'any';
              inverses count too (worked_on_by is works_on read backwards)
      +       follow the step 1 to --max-depth times (a transitive closure)
      :TYPE   keep only entities of these types at the end of the step

    \b
    Examples:
      kb via "Project A" any:person any:project --status open --exclude-hubs
          other open projects that share a person with Project A, and who connects them
      kb via "Project A" any:person --and "Project B" any:person --exclude-hubs
          people linked to both projects (--and intersects two chains)
      kb via "Project A" dependency_of,blocks+ --max-depth 4 --status open
          everything a slip of Project A reaches through dependencies, with hop counts
      kb via "Person A" attends:meeting --and "Person B" attends:meeting
          meeting notes that list both people in their participants

    A note that isn't an entity counts too, by its properties (participants, attendees, project, parent,
    related): :meeting is a note's kind, and :note is any such note. A kind that is also an entity type,
    such as event, counts only as :note. any without a type returns entities only.

    --exclude-hubs[=N] never passes through or returns a non-project entity linked to more than N open
    projects (default: a quarter of them, at least 4), such as the vault's owner, and lists what it left out.
    """
    args = _kb_args("via", dict(locals()))
    from scout.kb.read import cmd_via

    def body(who: str, vault: Path) -> object:
        return cmd_via(
            vault,
            who,
            chain or [],
            max_depth=max_depth,
            status=status,
            types=type_,
            limit=limit,
            kb_root=kb_root,
            schema=schema,
        )

    _kb_run(args, reader, repo, as_json, body, kb_root)


@kb_app.command("backlinks")
def kb_backlinks(
    path: str = typer.Argument(..., help="Target vault note path."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Visible notes whose markdown body [[wikilinks]] to PATH, with section and line counts, labelled."""
    args = _kb_args("backlinks", dict(locals()))
    from scout.kb.read import cmd_backlinks

    _kb_run(args, reader, repo, as_json, lambda who, vault: cmd_backlinks(vault, who, path, kb_root, schema), kb_root)


@kb_app.command("link-gaps")
def kb_link_gaps(
    scope: str | None = typer.Option(None, "--scope", help="Vault-relative path prefix or glob filter."),
    limit: int = typer.Option(25, "--limit", help="Maximum gaps returned (default 25)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Entity pairs connected by body [[wikilinks]] but missing any typed frontmatter relationship, labelled."""
    args = _kb_args("link-gaps", dict(locals()))
    from scout.kb.read import cmd_link_gaps

    _kb_run(
        args,
        reader,
        repo,
        as_json,
        lambda who, vault: cmd_link_gaps(vault, who, scope, limit, kb_root, schema),
        kb_root,
    )


@kb_app.command("entity")
def kb_entity(
    name: str | None = typer.Argument(None, help="Entity name."),
    name_opt: str | None = typer.Option(None, "--name", help="Entity name (parser.py spelling)."),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """One entity's frontmatter as JSON, with its _label (parser.py entity)."""
    args = _kb_args("entity", dict(locals()))
    from scout.kb.read import cmd_entity

    target = name_opt or name
    run = lambda g, _v: cmd_entity(g, str(target))  # noqa: E731
    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, run, ((target, "NAME"),))


@kb_app.command("name-lookup")
def kb_name_lookup(
    token: str | None = typer.Argument(None, help="Name token."),
    token_opt: str | None = typer.Option(None, "--token", help="Name token (parser.py spelling)."),
    threshold: float = typer.Option(0.7, "--threshold", help="Fuzzy cutoff (0.0-1.0)."),
    lookup_type: str = typer.Option(
        "person",
        "--lookup-type",
        help="The entity types to search: person (default), organization, any, or a comma-separated list.",
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Resolve a transcribed name against entities and aliases (parser.py name_lookup), labelled."""
    args = _kb_args("name-lookup", dict(locals()))
    from scout.kb.read import cmd_name_lookup

    tok = token_opt or token
    run = lambda g, _v: cmd_name_lookup(g, str(tok), threshold, lookup_type)  # noqa: E731
    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, run, ((tok, "TOKEN"),))


@kb_app.command("export")
def kb_export(
    fmt: str = typer.Option(
        "json",
        "--format",
        help="Export format: json (entity frontmatter + ontology edges) or jsonl (property graph with body wikilinks).",
    ),
    no_body: bool = typer.Option(False, "--no-body", help="With --format jsonl, omit note markdown bodies."),
    body_scope: str = typer.Option(
        "knowledge-base/",
        "--body-scope",
        help="With --format jsonl, include bodies only under this vault-relative prefix ('' = every visible note).",
    ),
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """The whole graph as JSON, or as a canonical JSONL property graph (--format jsonl)."""
    params = dict(locals())
    if fmt == "json":
        del params["fmt"]
    if not no_body:
        del params["no_body"]
    if body_scope == "knowledge-base/":
        del params["body_scope"]
    args = _kb_args("export", params)
    from scout.kb.read import cmd_export

    _kb_graph_cmd(
        args,
        reader,
        repo,
        kb_root,
        schema,
        as_json,
        lambda g, vault: cmd_export(g, vault, fmt=fmt, include_body=not no_body, body_scope=body_scope),
    )


@kb_app.command("stats")
def kb_stats(
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Entity and relationship counts (parser.py stats)."""
    args = _kb_args("stats", dict(locals()))
    from scout.kb.read import cmd_stats

    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, lambda g, _v: cmd_stats(g))


@kb_app.command("validate")
def kb_validate(
    reader: str | None = _R,
    as_json: bool = _J,
    repo: Path | None = _REPO,
    kb_root: str | None = _KBR,
    schema: str | None = _SCH,
) -> None:
    """Check entities against the schema (parser.py validate), each error labelled."""
    args = _kb_args("validate", dict(locals()))
    from scout.kb.read import cmd_validate

    _kb_graph_cmd(args, reader, repo, kb_root, schema, as_json, lambda g, _v: cmd_validate(g))


@kb_app.command("structure")
def kb_structure(
    next_: bool = typer.Option(
        False, "--next", help="Print only the next rebuild target (a project name), or an empty line if all conform."
    ),
    reader: str | None = _R,
    as_json: bool = typer.Option(False, "--json", help="Print the table (or, with --next, the target) as JSON."),
    repo: Path | None = _REPO,
) -> None:
    """Check each project folder against the KB page standard. Report-only: exit 0, or 20 on an unusable setting.

    Loose files, odd subfolders, front-page size, required sections, run
    narration, `as_of` and staleness; worst first. A private front page shows
    only paths, counts and verdicts. Settings: `kb_structure` in scout-config.yaml.
    """
    args = _kb_args("structure", dict(locals()))
    from scout.kb.structure import cmd_structure

    _kb_run(args, reader, repo, as_json, lambda who, vault: cmd_structure(vault, who, next_))


def _fact_check_through_broker(data_dir: Path | None, context: Path | None) -> None:
    """:func:`_to_run_broker` for the run's own vault. Its own path and its default context aren't sent, since the
    broker uses them anyway; another vault is checked here, as before."""
    import os

    from scout import paths
    from scout.action_items.prefetched import context_path
    from scout.sandbox import kb_broker

    served = kb_broker.served(os.environ)
    if not served and data_dir is not None and paths.data_dir(data_dir).resolve() != paths.data_dir().resolve():
        return
    same = context is not None and os.path.abspath(context) == os.path.abspath(context_path(None, None))
    _to_run_broker(leave_out=("data_dir", *(("context",) if same else ())), data_dir=data_dir, context=context)


@kb_app.command("check-fact-check")
def kb_check_fact_check(
    date: str | None = typer.Option(
        None, "--date", help="The run's day, YYYY-MM-DD (default: today in the configured timezone)."
    ),
    data_dir: Path | None = typer.Option(None, "--data-dir", help="Vault root (default: $SCOUT_DATA_DIR or ~/Scout)."),
    context: Path | None = typer.Option(
        None, "--context", help="Pre-fetched context (default: <vault>/.scout-cache/session-context.json)."
    ),
    skipped: str | None = typer.Option(
        None, "--skipped", help="Why no live source could be reached this run; accepts the run as it stands."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the result as JSON."),
) -> None:
    """Check a deep-work run re-verified the KB notes the runner pre-fetched for its fact-check pass.

    The runner lists the KB notes changed in the last 3 days that no run has
    re-verified since (`fact_check_targets`, most consequential first). At least
    2 of them (all, if fewer) must now carry `last_verified:` of today and a
    `verified_against:`. A target moved, archived or shared since counts as done;
    a shared note is never a target. `--skipped "<reason>"` accepts a run that
    could not reach a live source, and prints the line for its session-log row.
    Run it before committing a dreaming deep-work run. Exit codes: 0 = done,
    1 = not done, 2 = cannot check (or no reason given). Prints paths only,
    private ones marked `[private]`.
    """
    import datetime as dt
    import json as _json

    from scout.action_items.prefetched import PrefetchCheckError
    from scout.config import today as _today
    from scout.kb.fact_check import SKIP_MARK, check_fact_check

    _fact_check_through_broker(data_dir, context)
    name = "check-fact-check"
    if date is not None:
        try:
            dt.date.fromisoformat(date)
        except ValueError:
            typer.echo(f"{name}: --date: invalid date {date!r}")
            raise typer.Exit(2) from None
    day = date or _today(data_dir).isoformat()
    try:
        result = check_fact_check(data_dir=data_dir, today=day, context=context, skipped=skipped)
    except PrefetchCheckError as e:
        typer.echo(_json.dumps({"error": str(e)}) if as_json else f"{name}: cannot check — {e}")
        raise typer.Exit(2) from e

    def mark(visibility: str) -> str:
        return "[private] " if visibility != "normal" else ""

    if result.skipped is not None:
        import os

        from scout import paths as _paths
        from scout.kb.fact_check import record_skip

        try:
            record_skip(_paths.data_dir(data_dir), day, len(result.targets), os.environ.get("SCOUT_MODE"))
        except OSError:
            pass  # the skip stands; `scoutctl doctor` just won't count it

    if as_json:
        typer.echo(
            _json.dumps(
                {
                    "targets": [t.to_json() for t in result.targets],
                    "verified": result.verified,
                    "required": result.required,
                    "skipped": result.skipped is not None,
                    "settled": result.settled,
                    "passed": result.passed,
                }
            )
        )
    elif not result.targets:
        typer.echo(f"{name}: no KB note changed in the last days is waiting to be re-verified")
    elif result.passed and result.skipped is None:
        typer.echo(f"{name}: {len(result.verified)} of {count(len(result.targets), 'recent note')} re-verified today")
    elif result.passed:
        typer.echo(
            f"{name}: skipped. Put this in this run's session-log row and report: `{SKIP_MARK} {result.skipped}`"
        )
    else:
        typer.echo(
            f"{name}: {len(result.verified)} of the {count(result.required, 'required recent note')} "
            "re-verified today. "
            "Re-check the highest-stakes claims in these against a freshly read primary source, correct or mark "
            "what doesn't hold, and set `last_verified:` (today) and `verified_against:` in each one you check:"
        )
        done = set(result.verified)
        for t in result.targets:
            typer.echo(f"  {'✓' if t.path in done else '·'} {mark(t.visibility)}{t.path} (changed {t.changed})")
        typer.echo(
            'If no live source could be reached this run, run this again with `--skipped "<why>"`, '
            "and put the line it prints in this run's session-log row."
        )
    if not result.passed:
        raise typer.Exit(1)


# ----- scoutctl query: the read interface other agents use (logic in scout/kb/agent_query.py) ----------

query_app = typer.Typer(
    help="Ask Scout from another agent (Codex, Gemini CLI, Antigravity, Claude Code...). JSON out; "
    "name the agent with --as or SCOUT_AGENT. It sees what Scout's privacy policy lets that agent see."
)
app.add_typer(query_app, name="query")

_AS = typer.Option(
    None, "--as", help="The calling agent: claude-code, codex, gemini, antigravity, or any id. Default: $SCOUT_AGENT."
)
_TEXT = typer.Option(False, "--text", help="Print lines for a person instead of JSON.")
_QREPO = typer.Option(None, "--repo", help="Vault (default: the configured vault, never the cwd's repository).")


def _query_vault(repo: Path | None) -> Path | None:
    """The vault a query reads: ``--repo``'s, else the configured one (``scoutctl kb vault``), never the cwd's."""
    import os

    from scout.kb.locate import locate_vault

    if repo is not None:
        return _kb_repo(repo)
    try:
        cwd: Path | None = Path.cwd()
    except OSError:
        cwd = None
    return locate_vault(os.environ, cwd).vault


def _scheduled_query_vault(repo: Path | None) -> tuple[Path | None, str | None]:
    """A scheduled reader's vault for a query and, when it may not go on, why: ``(vault, refusal)``.

    The vault is the configured one, ``SCOUT_DATA_DIR`` first, and never a ``--repo`` elsewhere: the privacy policy
    and the audit log are the vault's, so a folder above it would show a note that is private by its path as an
    ordinary one (:func:`_scheduled_vault`, for ``scoutctl kb``). A ``--repo`` that names the same vault is fine.
    Unlike there, ``SCOUT_DATA_DIR`` may be unset: an agent pinned by ``SCOUT_READER`` alone (docs/query-cli.md)
    reads the installed vault, which the caller doesn't choose either."""
    from scout import paths

    vault = _query_vault(None)
    if vault is None or repo is None:
        return vault, None
    try:
        same = vault in (paths.resolve_path(repo), _kb_repo(repo).resolve())
    except (OSError, RuntimeError):
        same = False
    return vault, None if same else "a scheduled run or a pinned agent reads only its own vault, not --repo's"


def _query_run(
    command: str,
    agent: str | None,
    repo: Path | None,
    text: bool,
    params: dict[str, object],
    body: Callable[[Path, str, str], Any],
    lines: Callable[[Any], list[str]],
) -> None:
    """Resolve the agent, its reader and the vault, run ``body(vault, reader, agent)``, audit, print the envelope."""
    import json
    import os

    from scout.errors import KBError
    from scout.kb import agent_query as aq
    from scout.kb.read import Output, audit
    from scout.kb.reader import is_scheduled, resolve_reader

    who: str | None = None
    name: str | None = None
    vault: Path | None = None
    args = _kb_args(f"query-{command}", params)

    def fail(err: aq.QueryError) -> NoReturn:
        if vault is not None:  # a refused reader is logged as the ambient one
            audit(
                vault,
                who or resolve_reader(None, os.environ),
                f"query-{command}",
                args,
                Output(data=None, denied=1 if err.code == 3 else 0),
                agent=name,
            )
        if text:
            print(f"scoutctl query {command}: {err}", file=sys.stderr)
        else:
            print(json.dumps(aq.envelope(command, name, who, error=err), indent=2))
        raise typer.Exit(err.code)

    try:
        name = aq.agent_id(agent, os.environ)
        vault, refusal = _scheduled_query_vault(repo) if is_scheduled(os.environ) else (_query_vault(repo), None)
        if vault is None:
            raise aq.QueryError("no_vault", "no Scout vault is configured on this machine", 1)
        if refusal is not None:
            raise aq.QueryError("vault_refused", refusal, 3)
        who = aq.reader_for(name, vault, os.environ)
        result = body(vault, who, name)
    except aq.QueryError as e:
        fail(e)
    except KBError as e:
        fail(aq.QueryError("kb_error", str(e), 2))
    audit(
        vault, who, f"query-{command}", args, Output(data=None, labels=result.labels, denied=result.denied), agent=name
    )
    if text:
        for line in lines(result):
            print(line)
    else:
        print(json.dumps(aq.envelope(command, name, who, result), indent=2, default=str))
    raise typer.Exit(result.code)


def _private_mark(row: Mapping[str, Any]) -> str:
    return "[private] " if row.get("private") else ""


@query_app.command("info")
def query_info(agent: str | None = _AS, text: bool = _TEXT, repo: Path | None = _QREPO) -> None:
    """Who is asking, which view of the vault it gets, and how many notes it can see per folder."""
    from scout.kb import agent_query as aq

    def lines(r: Any) -> list[str]:
        view = r.results["view"]
        if view.get("profile") == "owner":
            out = ["view: delegate, as the owner's own agent (includes private and kept-home notes)"]
        else:
            out = [f"view: {view['kind']}" + (" (includes private notes)" if view["includes_private"] else "")]
        if view.get("warning"):
            out.append(f"warning: {view['warning']}")
        out += [f"  {folder}: {n}" for folder, n in r.results["notes_visible"].items()]
        return out

    _query_run("info", agent, repo, text, {}, lambda v, who, name: aq.info(v, who, name), lines)


@query_app.command("search")
def query_search(
    words: str = typer.Argument(..., help="Plain words, not a regex: the notes holding the most of them rank first."),
    scope: str = typer.Option(
        "kb", "--in", help="kb (default), projects, people, topics, sources, meetings, action-items or all."
    ),
    limit: int = typer.Option(10, "--limit", help="Notes to return, 1-50."),
    agent: str | None = _AS,
    text: bool = _TEXT,
    repo: Path | None = _QREPO,
) -> None:
    """The notes that best match some words, best first, each with its freshness and matching lines.

    Exit 1 = nothing matched.
    """
    from scout.kb import agent_query as aq

    def lines(r: Any) -> list[str]:
        out = [f"{_private_mark(n)}{n['path']}  ({n['title']})" for n in r.results]
        if r.extra.get("truncated"):
            out.append(f"({r.extra['total_matching_notes'] - len(r.results)} more; raise --limit or narrow --in)")
        return out or ["No notes matched."]

    params = {"words": words, "scope": scope, "limit": limit}
    _query_run("search", agent, repo, text, params, lambda v, who, _n: aq.search(v, who, words, scope, limit), lines)


@query_app.command("get")
def query_get(
    ref: str = typer.Argument(..., help="A name, alias or slug (resolved), or a vault path."),
    max_bytes: int = typer.Option(60_000, "--max-bytes", help="Cut the body here, in bytes."),
    agent: str | None = _AS,
    text: bool = _TEXT,
    repo: Path | None = _QREPO,
) -> None:
    """One note: its frontmatter, freshness (last_updated, last_verified) and body.

    Exit 1 = no note by that name; 3 = a path this agent can't see.
    """
    from scout.kb import agent_query as aq

    def lines(r: Any) -> list[str]:
        if r.results is None:
            return [f"No note matches {ref!r}."]
        n = r.results
        fresh = n["freshness"]
        head = [
            f"{_private_mark(n)}{n['path']}",
            f"last_updated: {fresh['last_updated']}  last_verified: {fresh['last_verified']}",
            "",
        ]
        tail = ["", f"(cut at {max_bytes} bytes of {n['body_bytes']})"] if n["truncated"] else []
        return head + n["body"].splitlines() + tail

    params = {"ref": ref, "max_bytes": max_bytes}
    _query_run("get", agent, repo, text, params, lambda v, who, _n: aq.get(v, who, ref, max_bytes), lines)


@query_app.command("related")
def query_related(
    name: str = typer.Argument(..., help="An entity's name, alias or slug."),
    hops: int = typer.Option(1, "--hops", help="Relationships to follow, 1-3."),
    agent: str | None = _AS,
    text: bool = _TEXT,
    repo: Path | None = _QREPO,
) -> None:
    """The entities linked to one entity by typed relationships, nearest first. Exit 1 = no such entity."""
    from scout.kb import agent_query as aq

    def lines(r: Any) -> list[str]:
        if not r.results:
            return [f"Nothing related to {name!r}."]
        return [f"  {_private_mark(row)}[{row['hops']}] {row['via']} → {row['entity']}" for row in r.results]

    params = {"name": name, "hops": hops}
    _query_run("related", agent, repo, text, params, lambda v, who, _n: aq.related(v, who, name, hops), lines)


@query_app.command("changes")
def query_changes(
    since: str = typer.Option(
        "2d", "--since", help="A duration (8h, 2d, 1w), a date (2026-12-01) or a commit's full 40-character sha."
    ),
    limit: int = typer.Option(30, "--limit", help="Commits to return, 1-200."),
    agent: str | None = _AS,
    text: bool = _TEXT,
    repo: Path | None = _QREPO,
) -> None:
    """The vault's commits since a point that touch a note this agent sees, newest first, each with its
    date and the notes it changed. Exit 1 = nothing changed.
    """
    from scout.kb import agent_query as aq

    def lines(r: Any) -> list[str]:
        out: list[str] = []
        for c in r.results:
            out.append(f"{c['date'][:16]} {c['subject']}")
            out += [f"  {_private_mark(n)}{n['path']}" for n in c["notes"]]
        return out or [f"Nothing changed since {since}."]

    params = {"since": since, "limit": limit}
    _query_run("changes", agent, repo, text, params, lambda v, who, _n: aq.changes(v, who, since, limit), lines)


@query_app.command("list")
def query_list(
    folder: str = typer.Argument("knowledge-base", help="A vault folder, e.g. knowledge-base/projects ('' = top)."),
    limit: int = typer.Option(100, "--limit", help="Notes to return, 1-500."),
    agent: str | None = _AS,
    text: bool = _TEXT,
    repo: Path | None = _QREPO,
) -> None:
    """One folder's notes (title, type, status, freshness) and its subfolders with their note counts.

    Exit 1 = nothing this agent sees there.
    """
    from scout.kb import agent_query as aq

    def lines(r: Any) -> list[str]:
        out = [f"{f['path']}/  ({f['notes']})" for f in r.results["folders"]]
        out += [f"{_private_mark(n)}{n['path']}  ({n['title']})" for n in r.results["notes"]]
        return out or [f"Nothing in {folder!r}."]

    params = {"folder": folder, "limit": limit}
    _query_run("list", agent, repo, text, params, lambda v, who, _n: aq.list_folder(v, who, folder, limit), lines)


@query_app.command("links")
def query_links(
    ref: str = typer.Argument(..., help="A name, alias or slug (resolved), or a vault path."),
    limit: int = typer.Option(50, "--limit", help="Links to return each way, 1-200."),
    agent: str | None = _AS,
    text: bool = _TEXT,
    repo: Path | None = _QREPO,
) -> None:
    """A note's [[wikilinks]]: the notes it links to and the notes that link to it. Exit 1 = no such note."""
    from scout.kb import agent_query as aq

    def lines(r: Any) -> list[str]:
        if r.results is None:
            return [f"No note matches {ref!r}."]
        out = [f"links to: {_private_mark(n)}{n['path']}" for n in r.results["links_to"]]
        out += [f"links to (unresolved): {t}" for t in r.results["unresolved"]]
        out += [f"linked from: {_private_mark(n)}{n['path']}" for n in r.results["linked_from"]]
        return out or ["No links either way."]

    params = {"ref": ref, "limit": limit}
    _query_run("links", agent, repo, text, params, lambda v, who, _n: aq.links(v, who, ref, limit), lines)


# ----- scoutctl mcp: the query verbs as a remote MCP server (logic in scout/mcp_server.py) ----------

mcp_app = typer.Typer(
    help="Serve Scout's query verbs (info, search, get, related, changes, list, links) as a remote MCP server, "
    "for clients that reach tools only through a connector (a Claude chat, a phone). Each token is one agent; "
    "a delegate's agent with an inbox clone here may also propose changes for the owner to review."
)
app.add_typer(mcp_app, name="mcp")


@mcp_app.command("serve")
def mcp_serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Address to listen on (0.0.0.0 in a container)."),
    port: int = typer.Option(8765, "--port", help="Port to listen on."),
    tokens: Path | None = typer.Option(
        None, "--tokens", help="File of `<agent> <sha256>` lines. Default: $SCOUT_MCP_TOKENS."
    ),
    allow_origin: list[str] = typer.Option(
        [], "--allow-origin", help="Another browser Origin to accept (claude.ai and claude.com always are)."
    ),
    inbox: list[str] = typer.Option(
        [],
        "--inbox",
        help="<agent>=<clone>: that delegate's inbox clone, so its agent may propose changes. "
        "Default: $SCOUT_MCP_INBOXES (comma-separated).",
    ),
    repo: Path | None = _QREPO,
    accounts: Path | None = typer.Option(
        None,
        "--accounts",
        help="Serve many vaults, one per account, from this accounts file (re-read when it changes). "
        "Default: $SCOUT_MCP_ACCOUNTS. Takes no --tokens, --inbox or --repo.",
    ),
) -> None:
    """Serve MCP over streamable HTTP at /mcp until stopped. Exit 2 = no vault, no usable tokens or a bad inbox.

    A client authenticates with `Authorization: Bearer <token>`, or with the token as the URL's last part
    (`https://<host>/mcp/<token>`) where it can't set a header.
    Each call reads as the token's agent: what `scoutctl query --as <agent>` would show it. A delegate's
    agent with an inbox clone here (--inbox) can also propose changes, which the owner reviews.

    With --accounts, one server serves one vault per account: each token belongs to one account and reads
    only that account's vault (docs/superpowers/specs/2026-12-17-mcp-vault-per-account-design.md). With a
    `sign_in` block in that file, people sign in with a hosted provider instead of holding a token, and a token
    in the URL is no longer taken (docs/superpowers/specs/2026-12-22-hosted-sign-in-design.md).
    """
    import os

    from scout import mcp_accounts as ma
    from scout import mcp_server as ms

    accounts_file = ma.accounts_path(accounts, os.environ)
    grants: ma.GrantStore
    if accounts_file is not None:
        mixed = [
            name
            for name, given in (
                ("--tokens", tokens),
                ("--inbox", inbox),
                ("--repo", repo),
                (ms.TOKENS_ENV, os.environ.get(ms.TOKENS_ENV)),
                (ms.INBOXES_ENV, os.environ.get(ms.INBOXES_ENV)),
            )
            if given
        ]
        if mixed:
            print(
                f"scoutctl mcp serve: an accounts file names each account's vault, tokens and inboxes, so it takes "
                f"no {', '.join(mixed)}",
                file=sys.stderr,
            )
            raise typer.Exit(2)
        try:
            grants = ma.AccountsFile(accounts_file, os.environ, log=_mcp_log, on_new=_mcp_new_grants)
        except ma.AccountsError as e:
            print(f"scoutctl mcp serve: {e}", file=sys.stderr)
            raise typer.Exit(2) from e
        vaults = sorted({(g.account, g.vault) for g in grants.grants()})
        app_ = ms.ScoutMCP(None, None, os.environ, origins=[*ms.DEFAULT_ORIGINS, *allow_origin], grants=grants)
    else:
        try:
            store = ms.TokenStore.load(tokens, os.environ)
        except ms.TokenError as e:
            print(f"scoutctl mcp serve: {e}", file=sys.stderr)
            raise typer.Exit(2) from e
        vault = _query_vault(repo)
        if vault is None:
            print("scoutctl mcp serve: no Scout vault is configured on this machine (pass --repo)", file=sys.stderr)
            raise typer.Exit(2)
        try:
            inboxes = ms.inbox_clones(inbox, os.environ, store, vault)
        except ms.TokenError as e:
            print(f"scoutctl mcp serve: {e}", file=sys.stderr)
            raise typer.Exit(2) from e
        app_ = ms.ScoutMCP(vault, store, os.environ, origins=[*ms.DEFAULT_ORIGINS, *allow_origin], inboxes=inboxes)
        grants, vaults = app_.grants, [("", vault)]
    for grant in grants.grants():
        print(f"scoutctl mcp serve: {grant.who} {_mcp_view_line(grant)}", file=sys.stderr)
    if isinstance(grants, ma.AccountsFile) and grants.sign_in() is not None:
        print(f"scoutctl mcp serve: {_mcp_sign_in_line(grants)}; a token in the URL isn't taken", file=sys.stderr)
    server = ms.make_server(app_, host, port)
    bound_host, bound_port = server.server_address[:2]
    where = str(vaults[0][1]) if accounts_file is None else f"{len(vaults)} account vaults"
    print(
        f"scoutctl mcp serve: {where} on http://{bound_host!s}:{bound_port}{ms.ENDPOINT}", file=sys.stderr, flush=True
    )
    from scout import mcp_handshake

    # The engine-version handshake (#946): this server's engine against each vault's, in the log (and for each vault
    # a reload adds, _mcp_new_grants); for the doctor only when it serves the one vault of this machine's owner.
    shakes = [(account, vault, mcp_handshake.handshake(vault)) for account, vault in vaults]
    for account, _vault, shake in shakes:
        label = f"{account}: " if account else ""
        print(f"scoutctl mcp serve: {label}{shake.summary()}", file=sys.stderr, flush=True)
    status_file = None
    if accounts_file is None:
        _account, vault, shake = shakes[0]
        status_file, why = mcp_handshake.write_status(Path.home(), vault=vault, port=int(bound_port), result=shake)
        if why:
            print(f"scoutctl mcp serve: {why}, so `scoutctl bootstrap doctor` can't check this server", file=sys.stderr)
    from scout.kb.read import find_rg

    if find_rg() is None:
        print(
            "scoutctl mcp serve: rg (ripgrep) isn't on PATH, so search reads every file in Python, "
            "which is much slower on a large vault: `brew install ripgrep`, then restart the server",
            file=sys.stderr,
            flush=True,
        )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if status_file is not None:
            mcp_handshake.remove_status(Path.home(), int(bound_port))


def _mcp_log(line: str) -> None:
    print(f"scoutctl mcp serve: {line}", file=sys.stderr, flush=True)


def _mcp_new_grants(grants: list[Any]) -> None:
    """What the grants an accounts file reload added read, and each new vault's version handshake: as at startup."""
    from scout import mcp_handshake

    for grant in grants:
        _mcp_log(f"{grant.who} {_mcp_view_line(grant)}")
    for account, vault in sorted({(g.account, g.vault) for g in grants}):
        _mcp_log(f"{account}: {mcp_handshake.handshake(vault).summary()}")


def _mcp_sign_in_line(accounts: Any) -> str:
    """Where people sign in to an accounts server, and how many are linked: for the startup report and the check."""
    sign_in = accounts.sign_in()
    people = accounts.people()
    revoked = sum(row[3] for row in people)
    gone = f", {revoked} of them revoked" if revoked else ""
    return f"sign-in: {sign_in.issuer} for {sign_in.resource}; {len(people)} people linked{gone}"


def _mcp_view_line(grant: Any) -> str:
    """What one grant's tokens read, for the startup report and ``mcp check-accounts``."""
    from scout.kb import agent_query as aq

    try:
        who = aq.reader_for(grant.agent, grant.vault, grant.env, known_delegate=grant.inbox is not None)
        view = aq.view_of(who, grant.vault)
    except aq.QueryError as e:
        return f"refused: {e}"
    seen = f"reads as {who}" + (", private notes included" if view["includes_private"] else "")
    if view.get("profile") == "owner":
        seen = f"reads as {who}, the owner's own agent: private and kept-home notes included"
    if view["kind"] == "none":
        seen += ": sees nothing (not under privacy.delegates)"
    elif grant.inbox is not None:
        seen += f"; proposes to its inbox from {grant.inbox}"
    if view.get("warning"):
        seen += f" (warning: {view['warning']})"
    return seen


@mcp_app.command("check-accounts")
def mcp_check_accounts(
    file: Path = typer.Argument(..., help="The accounts file to check."),
) -> None:
    """Check an accounts file as `mcp serve --accounts` would load it, and say what each token reads. Exit 2 when it
    doesn't load: a running server refuses every request until its file loads again, so check before you replace it.
    """
    import os

    from scout import mcp_accounts as ma

    try:
        store = ma.AccountsFile(file, os.environ, check_owner=False)
    except ma.AccountsError as e:
        print(f"scoutctl mcp check-accounts: {e}", file=sys.stderr)
        raise typer.Exit(2) from e
    problem = ma.file_problem(file)
    if problem is not None:  # whoever checks a file may not be the user who serves it: a warning, not a refusal
        print(f"scoutctl mcp check-accounts: warning: {problem}; a server run as you would refuse it", file=sys.stderr)
    grants = store.grants()
    held = "tokens" if store.sign_in() is None else "tokens or people"
    print(f"{file}: {len({g.account for g in grants})} accounts with {held}, {len(grants)} agents")
    if store.sign_in() is not None:
        print(f"  {_mcp_sign_in_line(store)}")
    for account, tag, subject, gone in store.people():  # the logs name a person only by their tag
        print(f"  {account}: person={tag} is {subject}{' (revoked)' if gone else ''}")
    for grant in grants:
        print(f"  {grant.who} ({grant.vault}): {_mcp_view_line(grant)}")


@mcp_app.command("status")
def mcp_status(as_json: bool = typer.Option(False, "--json", help="Print the servers as versioned JSON.")) -> None:
    """List the MCP servers running on this machine: port, vault, engine, and whether that is the vault's engine."""
    import json

    from scout import mcp_handshake

    report = mcp_handshake.running_servers(Path.home())
    print(json.dumps(report, indent=2) if as_json else mcp_handshake.running_text(report))


@mcp_app.command("token")
def mcp_token(agent: str = typer.Argument(..., help="The agent this token is for: duet, codex, claude-ai...")) -> None:
    """Make a token for one agent. Prints the token (give it to the client) and the hash line the server keeps."""
    from scout import mcp_server as ms
    from scout.kb.reader import is_delegate_id

    name = agent.strip().lower()
    if not is_delegate_id(name):
        print(
            f"scoutctl mcp token: {agent!r} isn't an agent id: lower-case letters, digits and hyphens, at most 40",
            file=sys.stderr,
        )
        raise typer.Exit(2)
    token = ms.new_token()
    print(f"Token for {name}. It is shown once: put it in the client, not in the server's files.")
    print(f"  {token}")
    print(f"The server's line for it (--tokens file or {ms.TOKENS_ENV}):")
    print(f"  {name} {ms.token_hash(token)}")


# Top-level command — `connector-health-report` is a script, not a hook
# (it runs AFTER the scheduled session ends, mirroring the bash invocation
# from run-scout.sh). Single-token name keeps the runner-side migration
# path simple: replace `scripts/connector-health-report.sh` with
# `scoutctl connector-health-report`.
@app.command("connector-health-report")
def connector_health_report_cmd() -> None:
    """Roll up connector-calls JSONL into knowledge-base/connector-health.md and fire alerts."""
    from scout.scripts.connector_health_report import main as chr_main

    raise typer.Exit(chr_main())


# `scoutctl budget check` replaces ~/Scout/scripts/budget-check.sh (#74). The
# bash version paid 5+ python3 cold starts per pre-session check; folded
# in-process here it's one.
budget_app = typer.Typer(help="Budget/cost gating for scheduled Scout runs.")
app.add_typer(budget_app, name="budget")


@budget_app.command("check")
def budget_check_cmd(
    verbose: bool = typer.Option(False, "--verbose", "-v", help="Print the decision and config."),
    slot: str | None = typer.Option(
        None,
        "--slot",
        envvar="SCOUT_BUDGET_SLOT",
        help="The run's slot: back off only on its runtime's usage limits and failures (the runners set "
        "SCOUT_BUDGET_SLOT).",
    ),
) -> None:
    """Decide whether the next session may proceed. Exit codes: 0=proceed, 1=skip, 2=backoff."""
    from scout.scripts.budget_check import run as budget_run

    raise typer.Exit(budget_run(verbose=verbose, slot=slot or None))


@budget_app.command("record-run")
def budget_record_run_cmd(
    run_type: str = typer.Argument(..., help="The row's type: the slot (run-scout.sh), dreaming or research."),
    name: str = typer.Option(..., "--name", help="The --name the runner gave claude for this run."),
    started: int = typer.Option(..., "--started", help="When the run's claude call started, epoch seconds."),
    cap: float = typer.Option(0.0, "--cap", help="The run's --max-budget-usd."),
    exit_code: int = typer.Option(0, "--exit-code", help="The run's exit code."),
) -> None:
    """Append the runner's usage-tracker row with what the run cost by claude's own figure.

    Sums the cost-state of every transcript carrying --name since --started (retry
    attempts included). With none found the row records $0, as before, without
    cost_source.
    """
    from datetime import UTC, datetime

    from scout.scripts.run_cost import COST_KIND_UNPRICED, record

    row, cost = record(
        run_type,
        name=name,
        started=datetime.fromtimestamp(started, UTC),
        cap=cap,
        exit_code=exit_code,
    )
    if row.get("cost_kind") == COST_KIND_UNPRICED:
        # A runtime that reports tokens only (its events file, plan 2F.1).
        tokens = row.get("tokens")
        used = f"{tokens:,} tokens" if isinstance(tokens, int) else "no usage found in its events"
        typer.echo(f"run usage: {used} — unpriced, recorded $0")
    elif cost.measured:
        typer.echo(
            f"run cost: ${cost.usd:.2f} by claude's figure "
            f"({cost.measured} of {count(cost.attempts, 'attempt')} measured)"
        )
    else:
        typer.echo(f"run cost: not measured ({count(cost.attempts, 'transcript')} named {name}) — recorded $0")


@budget_app.command("usage")
def budget_usage_cmd(
    as_json: bool = typer.Option(False, "--json", help="Print the summary the app's usage card reads, as JSON."),
) -> None:
    """What Scout's own scheduled runs used today and this week: tokens and cost.

    Counts finished scheduled runs only (the usage tracker's runner rows), never
    interactive Claude sessions. Tokens come from those runs' transcripts, each
    message counted once; cost is the budget gate's figure, with how it was found
    (cost_kind: reported, priced, unpriced, partial or none). Read-only.
    """
    from scout.scripts.usage_summary import describe, dumps, summarize

    summary = summarize()
    typer.echo(dumps(summary) if as_json else describe(summary), nl=not as_json)


@budget_app.command("record-attempt")
def budget_record_attempt_cmd(
    run_type: str = typer.Argument(..., help="The row's type: the slot (run-scout.sh), dreaming or research."),
    name: str = typer.Option(..., "--name", help="The --name the runner gave claude for this run."),
    started: int = typer.Option(..., "--started", help="When the run's claude call started, epoch seconds."),
    cap: float = typer.Option(0.0, "--cap", help="The run's --max-budget-usd, before any retry."),
    exit_code: int = typer.Option(1, "--exit-code", help="The failed attempt's exit code."),
) -> None:
    """Record a failed attempt's spend; print the retry's --max-budget-usd, or exit 3 for no retry.

    claude-with-retry.sh calls this after every failed attempt. Each attempt not
    yet recorded gets a source=attempt row, priced by claude's cost-state or else
    by its usage. stdout holds only the next attempt's cap (what the run has left;
    empty with no --cap). Exit 3 means no retry should follow: the run's attempts
    spent its cap, or the window reached the skip threshold. The rest goes to stderr.
    """
    from datetime import UTC, datetime

    from scout.scripts.run_cost import EXIT_NO_RETRY, record_attempt

    outcome = record_attempt(
        run_type,
        name=name,
        started=datetime.fromtimestamp(started, UTC),
        cap=cap,
        exit_code=exit_code,
    )
    attempt_usd = sum(a.usd for a in outcome.recorded)
    typer.echo(
        f"attempt cost: ${attempt_usd:.2f} ({count(len(outcome.recorded), 'attempt')} recorded); "
        f"this run so far ${outcome.cost.usd:.2f}; {outcome.reason}",
        err=True,
    )
    if not outcome.retry:
        # run_failure.BUDGET_PATTERN and health.FAILURE_LINE_RES match this line.
        typer.echo(f"budget spent, no retry: {outcome.reason}", err=True)
        raise typer.Exit(EXIT_NO_RETRY)
    if outcome.next_cap is not None:
        typer.echo(f"{outcome.next_cap:.2f}")


@budget_app.command("resets-at")
def budget_resets_at_cmd(
    log: Path = typer.Argument(..., help="A run log that ended on a Claude usage limit."),
    now: int | None = typer.Option(None, "--now", help="Reference time, epoch seconds (default: the clock)."),
    iso: bool = typer.Option(False, "--iso", help="Print 2026-01-05T13:10:00Z instead of epoch seconds."),
) -> None:
    """Print when the log's usage limit lifts (epoch seconds). Exit 1, silently, if it names no readable time."""
    from datetime import UTC, datetime

    from scout.scripts.rate_limit_reset import reset_from_log

    ref = datetime.fromtimestamp(now, UTC) if now is not None else datetime.now(UTC)
    reset = reset_from_log(log, now=ref)
    if reset is None:
        raise typer.Exit(1)
    typer.echo(reset.strftime("%Y-%m-%dT%H:%M:%SZ") if iso else int(reset.timestamp()))


@budget_app.command("show")
def budget_show_cmd(
    as_json: bool = typer.Option(False, "--json", help="Emit the effective config as JSON."),
) -> None:
    """Print the effective budget config and the gate it computes to."""
    import json as _json

    from scout.scripts.budget_config import show_payload, warn_if_legacy_dotfile

    payload = show_payload()
    if warning := warn_if_legacy_dotfile():
        typer.echo(f"warning: {warning}", err=True)

    if as_json:
        typer.echo(_json.dumps(payload, indent=2))
        return

    typer.echo(f"config:  {payload['config_path']} ({payload['source']})")
    typer.echo(f"daily:   ${payload['daily_usd']:.2f}")
    typer.echo(f"window:  {payload['window_hours']}h → ${payload['window_budget_usd']:.2f}")
    typer.echo(f"skip at: {payload['skip_at_pct']:.0f}% → ${payload['skip_threshold_usd']:.2f}")
    typer.echo(f"backoff: {payload['failure_backoff_minutes']}m after a failed run")


@budget_app.command("set")
def budget_set_cmd(
    daily_usd: float | None = typer.Option(None, "--daily-usd", help="Daily budget estimate, USD."),
    window_hours: int | None = typer.Option(None, "--window-hours", help="Rolling window for cost accumulation."),
    skip_at_pct: float | None = typer.Option(
        None, "--skip-at-pct", help="Skip a session at this percent of the window budget."
    ),
    failure_backoff_minutes: int | None = typer.Option(
        None, "--failure-backoff-minutes", help="Back off this many minutes after a failed run."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the resulting config as JSON."),
) -> None:
    """Write one or more budget knobs to the vault's scout-config.yaml."""
    import json as _json

    from scout.scripts.budget_config import BudgetWriteError, write_budget

    candidates = {
        "daily_budget_usd": daily_usd,
        "window_hours": window_hours,
        "skip_threshold_pct": skip_at_pct,
        "failure_backoff_min": failure_backoff_minutes,
    }
    updates = {field: value for field, value in candidates.items() if value is not None}
    if not updates:
        typer.echo(
            "nothing to set — pass at least one of --daily-usd, --window-hours, "
            "--skip-at-pct, --failure-backoff-minutes",
            err=True,
        )
        raise typer.Exit(2)

    try:
        payload = write_budget(updates)
    except BudgetWriteError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e

    if as_json:
        typer.echo(_json.dumps(payload, indent=2))
        return
    typer.echo(f"wrote {payload['config_path']}")
    typer.echo(f"window:  {payload['window_hours']}h → ${payload['window_budget_usd']:.2f}")
    typer.echo(f"skip at: {payload['skip_at_pct']:.0f}% → ${payload['skip_threshold_usd']:.2f}")


run_queue_app = typer.Typer(help="Runs that lost their wait for the vault lock, started again once it frees (#936).")
app.add_typer(run_queue_app, name="run-queue")


@run_queue_app.command("add")
def cli_run_queue_add(
    vault: str = typer.Option(..., "--vault", help="The vault whose session lock the run waited for."),
    runner: str = typer.Option(..., "--runner", help="The runner kind: scout, dreaming, research or respond."),
    mode: str = typer.Option(..., "--mode", help="The run's mode (the runner's MODE)."),
    run_start: int = typer.Option(..., "--run-start", help="When the run started, epoch seconds."),
    log: str = typer.Option("", "--log", help="The run's log."),
) -> None:
    """Queue a run that lost its wait for the session lock, so the schedule tick starts it again once the lock frees.

    Called by scripts/scout-lock.sh (scout_lock_lost), never by hand. Prints what happened. Exit 0: queued (the
    run's row says queued); 4: a run of its kind is already queued (skipped_redundant); 3: not queued, for an
    expired, refused or unreadable run (skipped_lock). See scout/run_queue.py.
    """
    from pathlib import Path as _Path

    from scout import run_queue
    from scout.scripts.schedule_tick import _load_or_default

    root = _Path(vault)
    try:
        schedule = _load_or_default(root)
    except Exception:  # noqa: BLE001 - a schedule that can't be read only loses the slot's window cap
        schedule = None
    got = run_queue.add(root, runner=runner, mode=mode, run_start=run_start, log=log, schedule=schedule)
    typer.echo(got.message)
    raise typer.Exit(got.code)


@run_queue_app.command("list")
def cli_run_queue_list(
    as_json: bool = typer.Option(False, "--json", help="Print the queue as JSON."),
) -> None:
    """The runs waiting in the queue, in the order they start: when each asked for the lock and when it expires."""
    import json as _json
    from dataclasses import asdict as _asdict

    from scout import paths as _paths
    from scout import run_queue

    entries = sorted(
        run_queue.read(_paths.data_dir()).values(), key=lambda e: (run_queue.KINDS.index(e.kind), e.requested_at)
    )
    if as_json:
        typer.echo(_json.dumps({"entries": [_asdict(e) for e in entries]}, indent=2))
        return
    if not entries:
        typer.echo("No run is queued.")
        return
    for e in entries:
        typer.echo(f"{e.kind}: {e.mode} ({e.trigger}), asked for at {e.requested_at}, expires at {e.expires_at}")


run_start_app = typer.Typer(help="The end of a run's start: the sign-in check, then the pre-session hooks (#922).")
app.add_typer(run_start_app, name="run-start")


# Exit statuses `scout_prepare_session` reads (scripts/scout-lock.sh): 2 without a `hooks=` line is an engine
# without `run-start` (click's "no such command"), so this command never uses 2; 128 + N is a run stopped
# by signal N (130: Ctrl-C), which ends the run there.
_RUN_START_USAGE = 64


def _run_start_lines(step: Callable[[], Any]) -> None:
    from scout import run_start

    try:
        got = step()
    except run_start.Stopped as e:
        raise typer.Exit(128 + e.signum) from None
    except KeyboardInterrupt:
        raise typer.Exit(130) from None
    for line in got.lines():
        typer.echo(line)


def _run_start_runner(runner: str) -> None:
    from scout import run_start

    if runner not in run_start.RUNNER_HOOKS:
        typer.echo(f"unknown runner {runner!r}", err=True)
        raise typer.Exit(_RUN_START_USAGE)


@run_start_app.command("prepare")
def cli_run_start_prepare(
    vault: str = typer.Option(..., "--vault", help="The vault the run is for."),
    runner: str = typer.Option(..., "--runner", help="The runner kind: scout, dreaming, research or respond."),
    mode: str = typer.Option(..., "--mode", help="The run's mode (the runner's MODE)."),
    runtime: str = typer.Option("claude-code", "--runtime", help="The run's agent runtime."),
    claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI the run starts. Default: auto-detect."),
) -> None:
    """Check the run can sign in, then run the runner's pre-session hooks, each within its time budget.

    Called by scripts/scout-lock.sh (scout_prepare_session) after the run's gates, never by hand. The hooks'
    output and one line per step go to stderr (the run log); stdout is `login=`, `hooks=` and `hook_timeouts=`
    lines for the runner, then `brain_sha256=`, `brain_bytes=` and `plugin_version=` for the run's ledger row. Budgets:
    run_start.hook_timeouts_s in scout-config.yaml. See scout/run_start.py.
    Exit 128 + N when signal N stopped it (130: Ctrl-C), 64 on an unknown runner.
    """
    from pathlib import Path as _Path

    from scout import claude_sign_in as _si
    from scout import run_start

    _run_start_runner(runner)
    _run_start_lines(
        lambda: run_start.prepare(
            _Path(vault), runner=runner, mode=mode, runtime=runtime, claude_bin=_si.claude_bin_or_default(claude_bin)
        )
    )


@run_start_app.command("materialize")
def cli_run_start_materialize(
    vault: str = typer.Option(..., "--vault", help="The vault the run is for."),
    runner: str = typer.Option(..., "--runner", help="The runner kind: scout, dreaming, research or respond."),
    mode: str = typer.Option(..., "--mode", help="The run's mode (the runner's MODE)."),
) -> None:
    """Make today's action-items file, within its time budget, for a run a gate skipped.

    Called by scripts/scout-lock.sh (scout_record_skip), never by hand: every run that holds the session
    lock keeps the daily-file invariant, even one that goes no further. Output as `prepare`'s.
    """
    from pathlib import Path as _Path

    from scout import run_start

    _run_start_runner(runner)
    _run_start_lines(lambda: run_start.materialize_today(_Path(vault), runner=runner, mode=mode))


brain_reads_app = typer.Typer(help="Which sections of its instructions each run read (#930; scout.brain_reads).")
app.add_typer(brain_reads_app, name="brain-reads")


@brain_reads_app.command("record")
def cli_brain_reads_record(
    vault: str = typer.Option(..., "--vault", help="The vault the run was for."),
    runner: str = typer.Option(..., "--runner", help="The runner kind: scout, dreaming, research or respond."),
    mode: str = typer.Option(..., "--mode", help="The run's mode (the runner's MODE)."),
    name: str = typer.Option(..., "--name", help="The --name the runner gave the session."),
    started: int = typer.Option(..., "--started", help="When the session started, epoch seconds."),
    runtime: str = typer.Option("claude-code", "--runtime", help="The run's agent runtime."),
    brain_sha256: str = typer.Option("", "--brain-sha256", help="The hash of the brain file the run was given."),
) -> None:
    """Record which sections of its brain file the run that just ended read, from its transcript.

    The runner's last step, after the session has exited, never by hand. Keyed by SCOUT_RUN_ID in
    .scout-logs/brain-reads.jsonl: counts and the names of shipped headings only. Stops reading after 10 seconds
    and records "unknown" when it can't tell. The runner ignores its exit code.
    """
    from datetime import UTC, datetime
    from pathlib import Path as _Path

    from scout import brain_reads

    row = brain_reads.record(
        _Path(vault),
        name=name,
        started=datetime.fromtimestamp(started, UTC),
        mode=mode,
        runner=runner,
        runtime=runtime,
        brain_sha256=brain_sha256,
    )
    if row is None:
        typer.echo("brain reads: not recorded")
    elif row["status"] != brain_reads.OK:
        typer.echo(f"brain reads: unknown ({row['reason']})")
    else:
        for f in row["files"]:
            read = f"{f['lines_read']} of {f['lines']} lines" if f["reason"] is None else f"not placed ({f['reason']})"
            typer.echo(f"brain reads: {f['file']}: {read}")


@brain_reads_app.command("summary")
def cli_brain_reads_summary(
    runs: int = typer.Option(20, "--runs", min=1, max=500, help="The newest runs of each mode to count."),
    as_json: bool = typer.Option(False, "--json", help="Every section with its counts, as JSON."),
) -> None:
    """Which sections of their instructions recent runs read, by mode, and what the record can't show. Read-only."""
    import json as _json

    from scout import brain_reads
    from scout import paths as _paths

    doc = brain_reads.summary(_paths.data_dir(), runs=runs)
    typer.echo(_json.dumps(doc, ensure_ascii=False) if as_json else brain_reads.describe(doc), nl=as_json)


progress_app = typer.Typer(help="Is the run holding the vault lock making progress? (scout.run_progress)")
app.add_typer(progress_app, name="progress")


@progress_app.command("watch")
def cli_progress_watch(
    runner_pid: int = typer.Option(..., "--runner-pid", help="The runner holding the session lock."),
    log: str = typer.Option(..., "--log", help="The run's log, named in the progress line."),
    vault: str = typer.Option(..., "--vault", help="The vault whose session lock the runner holds."),
) -> None:
    """Sample the runner's session and keep .scout-logs/.scout-session.lock.alive current while it holds the lock.

    Started by scripts/scout-lock.sh beside every scheduled run. The lock
    reaper, `scoutctl health` and the app read the line it writes; see
    scout/run_progress.py. Exits when the runner exits or loses the lock.
    """
    import signal

    from scout import run_progress

    def _stop(_signum: int, _frame: object) -> NoReturn:
        raise SystemExit(0)  # ends the sample's sleep at once; watch() removes its line on the way out

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    run_progress.watch(
        Path(vault),
        runner_pid=runner_pid,
        log=log,
        sample_s=run_progress.env_secs(run_progress.SAMPLE_SECS_ENV, run_progress.DEFAULT_SAMPLE_SECS),
        cpu_threshold_cs=run_progress.env_secs(
            run_progress.CPU_SECS_ENV, run_progress.DEFAULT_CPU_SECS, allow_zero=True
        )
        * 100,
    )


# `scoutctl session index` builds .scout-cache/sessions-index.json from
# desktop records, transcripts, live PIDs and gh (Agent Sessions plan 1,
# #74 + #75). `session list` reads that index back. `cc-cache` is the
# back-compat alias for `index --render` that vault scripts/cc-session-cache.sh
# still calls — it replaces the old ~/Scout/scripts/cc-session-cache.sh, whose
# bash version spawned one python3 cold start per JSONL file in
# ~/.claude/projects/* plus a 5-stage subprocess pipeline per file.
session_app = typer.Typer(help="Pre-session data caches for scheduled Scout runs.")
app.add_typer(session_app, name="session")


@session_app.command("index")
def session_index_cmd(
    json_out: bool = typer.Option(False, "--json", help="Print the index JSON to stdout."),
    render: bool = typer.Option(False, "--render", help="Also write the cc-sessions.md digest."),
    no_gh: bool = typer.Option(False, "--no-gh", help="Skip gh; PR states come from cache or read 'unknown'."),
    hours: int = typer.Option(24, "--hours", "-h", help="Activity window for the digest (default 24h)."),
    instance_name: str = typer.Option("Scout", "--instance-name", help="Instance name used in the digest header."),
    timezone: str = typer.Option(None, "--timezone", help="IANA zone for rendered timestamps (default: vault's)."),
    strict: bool = typer.Option(False, "--strict", help="Exit 1 if any source reported an error."),
) -> None:
    """Build .scout-cache/sessions-index.json from desktop records, transcripts, PIDs and gh."""
    from scout.sessions.index import main as index_main

    raise typer.Exit(
        index_main(
            json_out=json_out,
            render=render,
            use_gh=not no_gh,
            hours=hours,
            instance_name=instance_name,
            tz_name=timezone,
            strict=strict,
        )
    )


@session_app.command("list")
def session_list_cmd(
    state: list[str] = typer.Option(
        [], "--state", help="Only these states (repeatable): needs_you, running, waiting, parked, stale, done."
    ),
    project: str = typer.Option(None, "--project", help="Project name, folder name or key."),
    include_archived: bool = typer.Option(False, "--include-archived", help="Also list archived sessions."),
    include_scout_runs: bool = typer.Option(False, "--include-scout-runs", help="Also list Scout's own runs."),
    json_out: bool = typer.Option(False, "--json", help="Print the sessions as JSON."),
) -> None:
    """List sessions from the written index (builds it first if missing)."""
    from scout.sessions.index import list_main

    raise typer.Exit(
        list_main(
            states=list(state),
            project=project,
            include_archived=include_archived,
            include_scout_runs=include_scout_runs,
            json_out=json_out,
        )
    )


@session_app.command("cc-cache")
def session_cc_cache_cmd(
    hours: int = typer.Option(24, "--hours", "-h", help="Activity window for the digest (default 24h)."),
    instance_name: str = typer.Option("Scout", "--instance-name", help="Instance name used in the digest header."),
    timezone: str = typer.Option(None, "--timezone", help="IANA zone for rendered timestamps (default: vault's)."),
) -> None:
    """Back-compat alias for `session index --render` (vault scripts/cc-session-cache.sh calls this)."""
    from scout.scripts.cc_session_cache import main as cc_main

    raise typer.Exit(cc_main(hours=hours, instance_name=instance_name, tz_name=timezone))


# `scoutctl heartbeat run` replaces ~/Scout/scripts/heartbeat.sh (#74 + #79).
# The bash version paid 3 python3 cold starts every 30 min just to walk the
# same tracker for three different "time since" values. Folded into one pass
# here.
heartbeat_app = typer.Typer(help="Heartbeat — fires every 30 min to maybe launch a session.")
app.add_typer(heartbeat_app, name="heartbeat")


@heartbeat_app.command("run")
def heartbeat_run_cmd(
    dry_run: bool = typer.Option(False, "--dry-run", help="Decide and log but do not launch the runner."),
) -> None:
    """Apply the heartbeat gating policy and optionally launch a runner."""
    from scout.scripts.heartbeat import main as heartbeat_main

    raise typer.Exit(heartbeat_main(dry_run=dry_run))


# `scoutctl pre-session data` replaces ~/Scout/scripts/pre-session-data.sh
# (#74 + #76). The bash version ran a 4-subprocess pipeline per KB file plus
# two python3 cold starts just to JSON-encode stdin. Folded into one Python
# process here with an mtime cache for the KB date extraction.
pre_session_app = typer.Typer(help="Pre-session data gathering for scheduled Scout runs.")
app.add_typer(pre_session_app, name="pre-session")


@pre_session_app.command("data")
def pre_session_data_cmd(
    session_type: str = typer.Argument(
        "unknown",
        help="Session type label (briefing | consolidation | dreaming | research).",
    ),
) -> None:
    """Write .scout-cache/session-context.json from current vault + git + gh state."""
    from scout.scripts.pre_session_data import main as psd_main

    raise typer.Exit(psd_main(session_type))


@pre_session_app.command("where-to-look")
def pre_session_where_to_look_cmd() -> None:
    """Print where this run should look: since when, and the channel the owner writes in (end of the run's prompt)."""
    import os
    from datetime import UTC, datetime

    from scout import paths
    from scout.where_to_look import where_to_look

    typer.echo(where_to_look(paths.data_dir(), datetime.now(UTC), os.environ.get("SCOUT_MODE")))


def _read_text_arg(path: str | Path) -> str:
    """The UTF-8 text of a file argument; ``-`` reads stdin."""
    return sys.stdin.read() if str(path) == "-" else Path(path).read_text(encoding="utf-8")


def _register_connectors() -> None:
    """scoutctl connectors — roster operations."""
    connectors_app = typer.Typer(help="The connector roster: list, inspect, detect and set up connectors.")
    app.add_typer(connectors_app, name="connectors")

    @connectors_app.command("list")
    def cli_connectors_list(
        json_out: bool = typer.Option(False, "--json", help="Emit the roster as JSON (consumed by Scout.app)."),
    ) -> None:
        """List the registered connector roster (shipped + overlay + custom)."""
        import json as _json

        from scout.connectors import load_registry

        reg = load_registry()
        if json_out:
            rows = [
                {
                    "key": key,
                    "display_name": reg[key].display_name,
                    "tier": reg[key].tier.value,
                    "required_in_types": [t.value for t in reg[key].required_in_types],
                }
                for key in sorted(reg.keys())
            ]
            typer.echo(_json.dumps({"connectors": rows}, indent=2))
            return
        for key in sorted(reg.keys()):
            c = reg[key]
            typer.echo(f"{key}\t{c.tier.value}\t{c.display_name}")

    @connectors_app.command("show")
    def cli_connectors_show(
        key: str = typer.Argument(..., help="Connector key; `scoutctl connectors list` shows them."),
    ) -> None:
        """Show one connector's full record as JSON."""
        import json as _json

        from scout.connectors import load_registry
        from scout.errors import ConfigError

        reg = load_registry()
        if key not in reg:
            raise ConfigError(f"unknown connector: {key} (known: {', '.join(sorted(reg.keys()))})")
        c = reg[key]
        record = {
            "key": c.key,
            "display_name": c.display_name,
            "tier": c.tier.value,
            "capabilities": [cap.value for cap in c.capabilities],
            "required_in": "all" if c.required_in == "all" else list(c.required_in),
            "required_in_types": [t.value for t in c.required_in_types],
            "remediation": {
                "first_fix": c.remediation.first_fix,
                "detail": c.remediation.detail,
            },
            "notes": c.notes,
        }
        typer.echo(_json.dumps(record, indent=2))

    @connectors_app.command("reload")
    def cli_connectors_reload() -> None:
        """Force-reload the YAML (operational signal)."""
        from scout.connectors import load_registry

        load_registry()  # exercise the path; raises ConfigError on bad YAML
        typer.echo("reloaded")

    @connectors_app.command("probe-registry")
    def cli_connectors_probe_registry(
        json_out: bool = typer.Option(
            False, "--json", help="Emit the merged registry as JSON (the connectors setup looks for, and how)."
        ),
    ) -> None:
        """Print the connector probe registry: shipped union the ~/Scout overlay.

        Merges templates/connector-probes.yaml with an optional
        ~/Scout/connector-probes.local.yaml (overlay wins on key collision)
        so custom connector probes survive plugin updates (#97).
        """
        import json as _json

        from scout.scripts.connector_probes import ProbeKind, resolve_registry

        reg = resolve_registry()
        if json_out:
            out: dict[str, dict[str, Any]] = {}
            for name in sorted(reg):
                p = reg[name]
                entry: dict[str, Any] = {"kind": p.kind.value, "needs_user_input": p.needs_user_input}
                if p.kind is ProbeKind.BASH:
                    entry["bash_command"] = p.bash_command
                else:
                    entry["tool_chain"] = p.tool_chain
                out[name] = entry
            typer.echo(_json.dumps(out, indent=2))
        else:
            for name in sorted(reg):
                p = reg[name]
                primary = p.bash_command if p.kind is ProbeKind.BASH else (p.tool_chain[0] if p.tool_chain else "")
                typer.echo(f"{name}\t{p.kind.value}\t{primary}")

    @connectors_app.command("detect")
    def cli_connectors_detect(
        json_out: bool = typer.Option(
            False, "--json", help="Emit detections as JSON (consumed by Scout.app onboarding)."
        ),
        claude_bin: str = typer.Option("claude", "--claude-bin", help="Claude Code binary used for `claude mcp list`."),
        timeout: float = typer.Option(60.0, "--timeout", help="Seconds to wait for `claude mcp list`."),
    ) -> None:
        """Detect which connectors are reachable right now, without an LLM (spec E4)."""
        import json as _json

        from scout.scripts.connector_detect import detect, run_bash_probe, run_claude_mcp_list, to_json_dict
        from scout.scripts.connector_probes import resolve_registry

        reg = resolve_registry()
        dets = detect(reg, mcp_list_output=run_claude_mcp_list(claude_bin, timeout=timeout), run_bash=run_bash_probe)
        if json_out:
            typer.echo(_json.dumps(to_json_dict(dets), indent=2, sort_keys=True))
        else:
            for name, d in dets.items():
                typer.echo(f"{name}\t{d.status.value}\t{d.evidence}")

    @connectors_app.command("uncovered")
    def cli_connectors_uncovered(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON (consumed by Scout.app and scoutctl setup)."),
        claude_bin: str = typer.Option("", "--claude-bin", help="Claude Code binary. Default: auto-detect."),
        timeout: float = typer.Option(60.0, "--timeout", help="Seconds to wait for `claude mcp list`."),
    ) -> None:
        """Connected MCP servers that no connector reads yet (no LLM)."""
        import json as _json

        from scout import paths as _paths
        from scout.scripts import connector_detect, connector_probes
        from scout.scripts.bootstrap import resolve_claude_bin
        from scout.scripts.connector_uncovered import (
            custom_connector_servers,
            custom_connector_tools,
            find_uncovered,
        )

        listing = connector_detect.run_claude_mcp_list(resolve_claude_bin(claude_bin), timeout=timeout)
        payload = find_uncovered(
            listing,
            registry=connector_probes.resolve_registry(),
            custom_servers=custom_connector_servers(_paths.data_dir()),
            custom_tools=custom_connector_tools(_paths.data_dir()),
        )
        if json_out:
            typer.echo(_json.dumps(payload, indent=2))
        else:
            for s in payload["servers"]:
                typer.echo(f"{s['name']}\t{s['status']}")
        if payload["error"]:
            if not json_out:
                typer.echo(f"error: {payload['error']}", err=True)
            raise typer.Exit(code=1)

    @connectors_app.command("setup")
    def cli_connectors_setup(
        claude_bin: str = typer.Option("", "--claude-bin", help="Claude Code binary. Default: auto-detect."),
    ) -> None:
        """Offer every connected tool Scout doesn't read yet, draft it, and add the ones you keep."""
        from scout import paths as _paths
        from scout.setup_wizard import TtyPrompter, default_deps, run_connectors_setup

        prompter = TtyPrompter.open()
        if prompter is None:
            typer.echo("error: needs a terminal. In Claude Code, run /scout-connect instead.", err=True)
            raise typer.Exit(code=2)
        raise typer.Exit(code=run_connectors_setup(_paths.data_dir(), prompter, default_deps(claude_bin)))

    @connectors_app.command("snapshot")
    def cli_connectors_snapshot(
        target: Path | None = typer.Option(
            None,
            "--target",
            "-t",
            help=(
                "Where to write the snapshot. Defaults to scout-plugin's "
                "canonical engine/scout/connectors.snapshot.json (the file "
                "CI verifies)."
            ),
        ),
        check: bool = typer.Option(
            False,
            "--check",
            help="Exit 1 if on-disk differs from would-write; print unified diff.",
        ),
        also_write_app_fixture: bool = typer.Option(
            True,
            "--also-write-app-fixture/--no-also-write-app-fixture",
            help=(
                "Also write the scout-app bundled fixture at "
                "~/scout-app/ScoutTests/Fixtures/connectors.snapshot.json. "
                "Best-effort: silently skipped (with a warning) if the path "
                "doesn't exist on this machine. Default: enabled."
            ),
        ),
    ) -> None:
        """Write or verify connectors.snapshot.json (consumed by scout-app).

        Default behavior writes BOTH the canonical snapshot in scout-plugin
        AND the scout-app bundled fixture, so a single invocation keeps both
        repos in sync after a connectors.yaml edit. Pass
        --no-also-write-app-fixture on a build agent that doesn't have
        scout-app checked out.
        """
        from scout.scripts.connectors_snapshot import (
            app_fixture_snapshot_path,
            canonical_snapshot_path,
            check_snapshot,
            write_snapshot,
        )

        resolved_target = target if target is not None else canonical_snapshot_path()

        if check:
            ok, diff = check_snapshot(resolved_target)
            if ok:
                typer.echo(f"connectors snapshot OK: {resolved_target}")
                return
            typer.echo(diff, err=True)
            typer.echo(
                f"Drift detected: regenerate with `scoutctl connectors snapshot --target {resolved_target}`.",
                err=True,
            )
            raise typer.Exit(code=1)

        write_snapshot(resolved_target)
        typer.echo(f"Wrote: {resolved_target}")

        # Best-effort dual-write so a single invocation keeps both repos in sync.
        if also_write_app_fixture:
            app_fixture = app_fixture_snapshot_path()
            if app_fixture == resolved_target:
                # Operator pointed --target at the app fixture; primary write covered it.
                pass
            elif app_fixture.parent.is_dir():
                write_snapshot(app_fixture)
                typer.echo(f"Wrote: {app_fixture}")
            else:
                typer.echo(
                    f"warning: skipped scout-app fixture write — {app_fixture.parent} "
                    "is not a directory on this machine. Pass --no-also-write-app-fixture "
                    "to silence.",
                    err=True,
                )

    custom_app = typer.Typer(help="Custom connectors: any tool Scout should read (connectors.custom.yaml).")
    connectors_app.add_typer(custom_app, name="custom")

    def _plugin_root() -> Path:
        return Path(__file__).parent.parent.parent

    def _emit(payload: dict, code: int = 0) -> None:
        import json as _json

        # default=str: a value JSON cannot encode must never cost the one-JSON-object contract.
        typer.echo(_json.dumps(payload, indent=2, default=str))
        raise typer.Exit(code=code)

    def _read_definition(file: str):
        """Parse a definition file ('-' = stdin). Returns (data, None) or (None, Outcome)."""
        import yaml as _yaml

        from scout.custom_connectors import Issue
        from scout.scripts.custom_connector_ops import Outcome

        try:
            return _yaml.safe_load(_read_text_arg(file)), None
        except (OSError, UnicodeDecodeError, _yaml.YAMLError) as e:
            return None, Outcome("invalid", issues=[Issue("definition", f"could not be read: {e}")])

    def _read_inputs(items: list[str]) -> dict[str, str]:
        """``--input NAME=VALUE`` flags as a mapping; a malformed one emits ``invalid`` and exits."""
        from scout.custom_connectors import Issue
        from scout.scripts.custom_connector_ops import Outcome

        inputs: dict[str, str] = {}
        for item in items:
            name, sep, value = item.partition("=")
            if not sep or not name:
                # Not echoed: a bare value with no NAME= may be a secret pasted by mistake.
                bad = Outcome("invalid", issues=[Issue("--input", "every --input must be NAME=VALUE")])
                _emit(bad.to_json(), bad.exit_code)
            inputs[name] = value
        return inputs

    @custom_app.command("add")
    def cli_custom_add(
        file: str = typer.Option(..., "--file", help="Definition (YAML or JSON) with a `key` field; '-' reads stdin."),
        input_: list[str] = typer.Option([], "--input", help="NAME=VALUE for a needs_user_input entry (repeatable)."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Show the sections it would render; write nothing."),
        unverified: bool = typer.Option(False, "--unverified", help="Skip the bash probe (the app path)."),
        no_wait: bool = typer.Option(
            False, "--no-wait", help="Don't wait for a held session lock; fail fast with status busy."
        ),
    ) -> None:
        """Add or replace a custom connector and apply it to the live brain files."""
        from scout import __version__
        from scout import paths as _paths
        from scout.scripts.custom_connector_ops import add

        data, failed = _read_definition(file)
        if failed is not None:
            _emit(failed.to_json(), failed.exit_code)
        inputs = _read_inputs(input_)
        outcome = add(
            _paths.data_dir(),
            data,
            plugin_root=_plugin_root(),
            plugin_version=__version__,
            inputs=inputs,
            dry_run=dry_run,
            unverified=unverified,
            wait=not no_wait,
        )
        _emit(outcome.to_json(), outcome.exit_code)

    @custom_app.command("remove")
    def cli_custom_remove(
        key: str,
        no_wait: bool = typer.Option(
            False, "--no-wait", help="Don't wait for a held session lock; fail fast with status busy."
        ),
    ) -> None:
        """Remove a custom connector and apply the removal."""
        from scout import __version__
        from scout import paths as _paths
        from scout.scripts.custom_connector_ops import remove

        outcome = remove(
            _paths.data_dir(), key, plugin_root=_plugin_root(), plugin_version=__version__, wait=not no_wait
        )
        _emit(outcome.to_json(), outcome.exit_code)

    @custom_app.command("allow-shared-notes")
    def cli_custom_allow_shared_notes(
        key: str,
        no_wait: bool = typer.Option(
            False, "--no-wait", help="Don't wait for a held session lock; fail fast with status busy."
        ),
    ) -> None:
        """List Agnes's three read-only shared-notes tools on a restrict_tools connector (not from a scheduled run)."""
        from scout import __version__
        from scout import paths as _paths
        from scout.scripts.custom_connector_ops import allow_shared_notes

        outcome = allow_shared_notes(
            _paths.data_dir(), key, plugin_root=_plugin_root(), plugin_version=__version__, wait=not no_wait
        )
        _emit(outcome.to_json(), outcome.exit_code)

    @custom_app.command("validate")
    def cli_custom_validate(
        file: str = typer.Option(..., "--file", help="Definition file; '-' reads stdin."),
        input_: list[str] = typer.Option([], "--input", help="NAME=VALUE to check as `add` would (repeatable)."),
    ) -> None:
        """Validate one definition (and any --input values) without writing anything."""
        from scout.scripts.custom_connector_ops import validate

        data, failed = _read_definition(file)
        inputs = _read_inputs(input_)
        outcome = failed if failed is not None else validate(data, plugin_root=_plugin_root(), inputs=inputs)
        _emit(outcome.to_json(), outcome.exit_code)

    @custom_app.command("list")
    def cli_custom_list() -> None:
        """List custom connectors and any problems in connectors.custom.yaml."""
        from scout import paths as _paths
        from scout.scripts.custom_connector_ops import list_custom

        _emit(list_custom(_paths.data_dir(), plugin_root=_plugin_root()))

    @custom_app.command("draft")
    def cli_custom_draft(
        server: str = typer.Option(..., "--server", help="The server's name as `claude mcp list` shows it."),
        json_out: bool = typer.Option(True, "--json", hidden=True, help="Always JSON; accepted for symmetry."),
        claude_bin: str = typer.Option("", "--claude-bin", help="Claude Code binary. Default: auto-detect."),
        model: str = typer.Option("sonnet", "--model", help="Model for the drafting call."),
        timeout: float = typer.Option(120.0, "--timeout", help="Seconds per headless call."),
        taken: list[str] = typer.Option(
            [], "--taken", help="A key already used in this setup but not yet in the vault. Repeatable."
        ),
    ) -> None:
        """Draft custom-connector definitions for one connected server (headless claude -p; the engine checks them)."""
        from scout import paths as _paths
        from scout.scripts import connector_draft
        from scout.scripts.bootstrap import resolve_claude_bin

        payload = connector_draft.draft(
            server,
            plugin_root=_plugin_root(),
            vault=_paths.data_dir(),
            claude_bin=resolve_claude_bin(claude_bin),
            model=model,
            timeout=timeout,
            taken=set(taken),
        )
        _emit(payload, connector_draft.EXIT_CODES[payload["status"]])

    @custom_app.command("connect")
    def cli_custom_connect(
        server: str = typer.Option(..., "--server", help="The server's name as `claude mcp list` shows it."),
        only: list[str] = typer.Option(
            [], "--only", help="Add just this connector, by its key in `connectors uncovered` or a dry run. Repeatable."
        ),
        dry_run: bool = typer.Option(False, "--dry-run", help="Show what it would add; write nothing."),
        no_wait: bool = typer.Option(
            False, "--no-wait", help="Don't wait for a held session lock; fail fast with status busy."
        ),
        claude_bin: str = typer.Option("", "--claude-bin", help="Claude Code binary. Default: auto-detect."),
        timeout: float = typer.Option(120.0, "--timeout", help="Seconds per headless call."),
    ) -> None:
        """Add everything Scout can read from one connected server, in one step (JSON)."""
        from scout import __version__
        from scout import paths as _paths
        from scout.scripts import connector_connect
        from scout.scripts.bootstrap import resolve_claude_bin

        payload = connector_connect.connect(
            _paths.data_dir(),
            server,
            plugin_root=_plugin_root(),
            plugin_version=__version__,
            claude_bin=resolve_claude_bin(claude_bin),
            only=only,
            dry_run=dry_run,
            wait=not no_wait,
            timeout=timeout,
        )
        _emit(payload, connector_connect.EXIT_CODES[payload["status"]])

    @connectors_app.command("presets")
    def cli_connectors_presets() -> None:
        """Preset names and their default guidance per activity (JSON)."""
        from scout.scripts.custom_connector_ops import presets_json

        _emit(presets_json(_plugin_root()))


_register_connectors()


def _register_schedule() -> None:
    """scoutctl schedule {list,show,validate,init,reload} — vault schedule operations.

    Tasks 3 (tick, fire-now), 4 (install-plist), 5 (install-wake-schedule),
    and 8 (snapshot, list-upcoming) extend this same sub-app with more
    commands. Keep this function open for extension.
    """

    schedule_app = typer.Typer(help="Schedule operations (vault schedule.yaml).")
    app.add_typer(schedule_app, name="schedule")

    @schedule_app.command("list")
    def cli_schedule_list(
        as_json: bool = typer.Option(
            False,
            "--json/--no-json",
            help=(
                "Emit a JSON array of full slot records (key/type/runner/"
                "fires_at_local/weekdays/missed_window_hours/on_miss/"
                "cooldown_minutes/budget_usd/tz/runtime/model/agent_runtime) "
                "instead of tab-separated lines. Plan 6's ScheduleEditService consumes "
                "this for the in-app editor."
            ),
        ),
    ) -> None:
        """List the registered schedule slots."""
        import json as _json

        from scout import paths as _paths
        from scout.schedule import load_default_schedule, load_schedule

        vault_path = _paths.data_dir() / ".scout-state" / "schedule.yaml"
        sched = load_schedule(vault_path) if vault_path.exists() else load_default_schedule()

        if as_json:
            records = [
                {
                    "key": sched[key].key,
                    "type": sched[key].type.value,
                    "runner": sched[key].runner,
                    "fires_at_local": sched[key].fires_at_local,
                    "weekdays": list(sched[key].weekdays),
                    "missed_window_hours": sched[key].missed_window_hours,
                    "on_miss": sched[key].on_miss.value,
                    "cooldown_minutes": sched[key].cooldown_minutes,
                    "budget_usd": sched[key].budget_usd,
                    "tz": sched[key].tz,
                    "runtime": sched[key].runtime.value,
                    "model": sched[key].model,
                    # The app rewrites schedule.yaml from this list, so every Slot
                    # field must appear here or an in-app save drops it.
                    "agent_runtime": sched[key].agent_runtime,
                }
                for key in sorted(sched.keys())
            ]
            typer.echo(_json.dumps(records))
            return

        for key in sorted(sched.keys()):
            slot = sched[key]
            typer.echo(
                f"{key}\t{slot.type.value}\t{slot.fires_at_local}\t{','.join(slot.weekdays)}\t{slot.on_miss.value}"
            )

    @schedule_app.command("show")
    def cli_schedule_show(
        key: str | None = typer.Argument(None, help="The slot's name, as 'scoutctl schedule list' shows it."),
    ) -> None:
        """Show one slot's full record as JSON."""
        import json as _json

        from scout import paths as _paths
        from scout.schedule import load_default_schedule, load_schedule

        vault_path = _paths.data_dir() / ".scout-state" / "schedule.yaml"
        sched = load_schedule(vault_path) if vault_path.exists() else load_default_schedule()
        if key is None:
            typer.echo("missing slot name. Slots: " + ", ".join(sorted(sched.keys())), err=True)
            raise typer.Exit(code=2)
        if key not in sched:
            typer.echo(f"unknown slot: {key} (known: {', '.join(sorted(sched.keys()))})", err=True)
            raise typer.Exit(code=1)
        slot = sched[key]
        record = {
            "key": slot.key,
            "type": slot.type.value,
            "runner": slot.runner,
            "fires_at_local": slot.fires_at_local,
            "weekdays": list(slot.weekdays),
            "missed_window_hours": slot.missed_window_hours,
            "on_miss": slot.on_miss.value,
            "cooldown_minutes": slot.cooldown_minutes,
            "budget_usd": slot.budget_usd,
            "tz": slot.tz,
            "runtime": slot.runtime.value,
            "model": slot.model,
            "agent_runtime": slot.agent_runtime,
        }
        typer.echo(_json.dumps(record, indent=2))

    @schedule_app.command("validate")
    def cli_schedule_validate(
        target: Path | None = typer.Option(
            None,
            "--target",
            "-t",
            help=(
                "Validate the schedule.yaml at this path instead of the vault canonical. "
                "Used by scout-app's editor to validate candidate writes before atomic-rename."
            ),
        ),
    ) -> None:
        """Re-load the schedule (canonical + overlay if present); exit 0 on success."""
        from scout import paths as _paths
        from scout.schedule import load_default_schedule, load_schedule

        if target is not None:
            if not target.exists():
                typer.echo(f"target does not exist: {target}", err=True)
                raise typer.Exit(code=1)
            try:
                load_schedule(target)
            except ConfigError as e:
                typer.echo(str(e), err=True)
                raise typer.Exit(code=1) from e
            typer.echo(f"schedule OK: {target}")
            return

        vault_path = _paths.data_dir() / ".scout-state" / "schedule.yaml"
        if vault_path.exists():
            load_schedule(vault_path)
            typer.echo(f"schedule OK: {vault_path}")
        else:
            load_default_schedule()
            typer.echo("schedule OK: (no vault file; using plugin defaults)")

    @schedule_app.command("init")
    def cli_schedule_init(
        force: bool = typer.Option(False, "--force", "-f", help="Overwrite existing vault file."),
    ) -> None:
        """Seed the vault schedule.yaml from plugin defaults."""

        from scout import paths as _paths

        target = _paths.data_dir() / ".scout-state" / "schedule.yaml"
        if target.exists() and not force:
            typer.echo(
                f"{target} exists; refusing to overwrite. Use --force to replace.",
                err=True,
            )
            raise typer.Exit(code=1)
        target.parent.mkdir(parents=True, exist_ok=True)
        source = Path(__file__).parent / "defaults" / "schedule.yaml"
        from scout import safe_write

        safe_write.atomic_write_bytes(target, source.read_bytes())
        typer.echo(f"wrote: {target}")

    @schedule_app.command("reload")
    def cli_schedule_reload() -> None:
        """Force-reload the schedule (forward-compat signal)."""
        from scout.schedule import load_default_schedule

        load_default_schedule()
        typer.echo("reloaded")

    @schedule_app.command("tick")
    def cli_schedule_tick(
        explain: bool = typer.Option(
            False,
            "--explain",
            help="Print why each slot is or isn't due now, and start nothing: no run, event or record.",
        ),
    ) -> None:
        """Run a single dispatch tick. Invoked by com.scout.schedule-tick.plist every 5 min."""
        if explain:
            from scout.scripts.schedule_tick import explain as _explain

            typer.echo(_explain())
            return
        from scout.scripts.schedule_tick import main as _main

        raise typer.Exit(code=_main())

    @schedule_app.command("fire-now")
    def cli_schedule_fire_now(slot_key: str) -> None:
        """Manually fire a slot, bypassing the dispatcher's policy logic. Refused while Scout is paused."""
        from scout.scripts.schedule_tick import fire_now as _fire_now

        ev = _fire_now(slot_key)
        if ev.kind == "slot.fire_failed":
            typer.echo(f"failed: {(ev.payload or {}).get('error', 'unknown')}", err=True)
            raise typer.Exit(code=1)
        typer.echo(f"fired: {slot_key}")

    def _run_once_runtime(kind: str) -> str | None:
        """The agent runtime a one-off run of ``kind`` will use, in words. None for an unknown kind."""
        from scout import paths as _paths
        from scout.agent_runtimes.resolve import resolve_runtime as _resolve_runtime
        from scout.schedule import ONE_OFF_RUNS as _ONE_OFF_RUNS

        run = _ONE_OFF_RUNS.get(kind)
        if run is None:
            return None
        try:
            chosen = _resolve_runtime(_paths.data_dir(), run.mode)
        except Exception as e:  # noqa: BLE001 - only words: the runner resolves it again and decides
            return f"agent runtime: can't tell ({e}); the run's log says what it used"
        said = {"env": "$SCOUT_AGENT_RUNTIME", "config": "agent_runtimes.default in scout-config.yaml"}
        return f"agent runtime: {chosen.runtime} ({said.get(chosen.source, 'the default')})"

    @schedule_app.command("run-once")
    def cli_schedule_run_once(
        kind: str = typer.Argument(..., help="briefing, consolidation, dreaming or research."),
        as_json: bool = typer.Option(
            False,
            "--json",
            help="Also print the result as one JSON object on stdout, with a stable `reason` code when refused.",
        ),
    ) -> None:
        """Start one run of KIND now that belongs to no schedule: no schedule's timing changes.

        Refused, not queued, while a run is going or a usage limit holds the runs. It belongs to no schedule, so it
        runs on `agent_runtimes.default`, not on a schedule's own agent runtime; the runtime is printed before
        the run starts.

        With --json, stdout is one object: {"ok": true, "kind", "mode", "runner", "pid"} when it started, or
        {"ok": false, "kind", "reason", "error"} when refused. `reason` is one of unknown_kind, lock_held,
        paused, run_live, run_starting, usage_limit or spawn_failed, a code to switch on where `error` is words that can
        change. The exit code and the `failed: …` line on stderr are the same with or without it.
        """
        import json as _json

        from scout.scripts.schedule_tick import run_once as _run_once

        if not as_json and (line := _run_once_runtime(kind)):
            typer.echo(line)
        ev = _run_once(kind)
        payload = ev.payload or {}
        if ev.kind == "oneoff.failed":
            error = payload.get("error", "unknown")
            if as_json:
                record = {"ok": False, "kind": kind, "reason": payload.get("reason", "unknown"), "error": error}
                typer.echo(_json.dumps(record))
            typer.echo(f"failed: {error}", err=True)
            raise typer.Exit(code=1)
        if as_json:
            typer.echo(
                _json.dumps(
                    {
                        "ok": True,
                        "kind": kind,
                        "mode": payload.get("mode"),
                        "runner": payload.get("runner"),
                        "pid": payload.get("pid_spawned"),
                    }
                )
            )
            return
        typer.echo(f"started: {payload.get('mode', kind)} (pid {payload.get('pid_spawned', '?')})")

    @schedule_app.command("install-plist")
    def cli_schedule_install_plist(
        force: bool = typer.Option(False, "--force", "-f", help="Overwrite the existing file."),
        bootstrap: bool = typer.Option(
            True,
            "--bootstrap/--no-bootstrap",
            help="Run launchctl bootstrap to load the job after writing the plist.",
        ),
        uninstall: bool = typer.Option(
            False,
            "--uninstall",
            help="Remove the plist (and bootout the job) instead of installing.",
        ),
    ) -> None:
        """Install or remove com.scout.schedule-tick.plist in ~/Library/LaunchAgents/.

        The scoutctl path written into the plist is the console script beside
        the interpreter running this command (see ``resolve_scoutctl_bin``).
        No override knob is exposed by design — the scheduler should always
        point at the venv that matches the currently-loaded engine.
        """
        from pathlib import Path as _Path

        from scout import paths as _paths
        from scout.scripts.install_schedule_plist import install_plist as _i
        from scout.scripts.install_schedule_plist import uninstall_plist as _u

        if uninstall:
            _u(bootout=bootstrap)
            typer.echo("uninstalled com.scout.schedule-tick.plist")
            return
        try:
            target = _i(home=_Path.home(), force=force, bootstrap=bootstrap, vault=_paths.data_dir())
            typer.echo(f"installed: {target}")
        except FileExistsError as e:
            typer.echo(f"plist already exists at {e}; use --force to overwrite", err=True)
            raise typer.Exit(code=1) from e

    @schedule_app.command("install-wake-schedule")
    def cli_schedule_install_wake_schedule(
        uninstall: bool = typer.Option(False, "--uninstall", help="Remove it instead of installing."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Show what would change without changing it."),
    ) -> None:
        """Install (or remove) a pmset repeat rule that wakes the Mac for the earliest weekday slot.

        AC-only: macOS standby suppresses wake timers when on battery + lid closed.
        Keep the laptop plugged in if you need guaranteed live firing.
        """
        from scout import paths as _paths
        from scout.schedule import load_default_schedule, load_schedule
        from scout.scripts.install_wake_schedule import (
            install_wake_schedule as _i,
        )
        from scout.scripts.install_wake_schedule import (
            uninstall_wake_schedule as _u,
        )

        if uninstall:
            typer.echo(_u(dry_run=dry_run))
            return
        vault = _paths.data_dir() / ".scout-state" / "schedule.yaml"
        sched = load_schedule(vault) if vault.exists() else load_default_schedule()
        typer.echo(
            "Note: pmset wake-schedule is AC-only. On battery + lid closed, "
            "Apple Silicon laptops enter standby and ignore wake timers. "
            "Keep the laptop plugged in if you need guaranteed live firing."
        )
        typer.echo(_i(sched, dry_run=dry_run))

    @schedule_app.command("list-upcoming")
    def cli_schedule_list_upcoming(
        window: float = typer.Option(24.0, "--window", help="Look-ahead window in hours."),
        use_json: bool = typer.Option(
            True, "--json/--no-json", help="Emit JSON array (default) or tab-separated rows."
        ),
    ) -> None:
        """List the next scheduled fire time for each slot within the given window.

        JSON output (default) is an array sorted by scheduled_at_utc:
            [{slot_key, slot_type, scheduled_at_local, scheduled_at_utc}, ...]
        Slots whose next fire falls outside the window are omitted.
        """
        import json as _json
        from datetime import UTC
        from datetime import datetime as _datetime
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        from scout import paths as _paths
        from scout.schedule import load_default_schedule, load_schedule, next_fire_per_slot
        from scout.scripts.schedule_tick import _local_tz_name

        vault_path = _paths.data_dir() / ".scout-state" / "schedule.yaml"
        sched = load_schedule(vault_path) if vault_path.exists() else load_default_schedule()

        # Reuse the canonical local-tz resolver from schedule_tick — keeps
        # CLI and dispatcher in lockstep if the helper grows fallbacks.
        try:
            local_tz: ZoneInfo = ZoneInfo(_local_tz_name())
        except ZoneInfoNotFoundError:
            local_tz = ZoneInfo("UTC")

        now = _datetime.now(tz=local_tz)

        fires = next_fire_per_slot(sched, now=now, window_hours=window)

        if use_json:
            records = []
            for key, fire_dt in sorted(fires, key=lambda x: (x[0],)):
                slot = sched[key]
                utc_dt = fire_dt.astimezone(UTC)
                records.append(
                    {
                        "slot_key": key,
                        "slot_type": slot.type.value,
                        "scheduled_at_local": fire_dt.isoformat(),
                        "scheduled_at_utc": utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    }
                )
            # Sort by slot_key alphabetically per spec
            records.sort(key=lambda r: r["slot_key"])
            typer.echo(_json.dumps(records))
        else:
            for key, fire_dt in sorted(fires, key=lambda x: x[0]):
                slot = sched[key]
                typer.echo(f"{key}\t{slot.type.value}\t{fire_dt.isoformat()}")

    @schedule_app.command("snapshot")
    def cli_schedule_snapshot(
        target: Path | None = typer.Option(
            None,
            "--target",
            "-t",
            help=(
                "Where to write the snapshot. Defaults to scout-plugin's "
                "canonical engine/scout/schedule.snapshot.json (the file "
                "CI verifies)."
            ),
        ),
        check: bool = typer.Option(
            False,
            "--check",
            help="Exit 1 if on-disk differs from would-write; print unified diff.",
        ),
        also_write_app_fixture: bool = typer.Option(
            True,
            "--also-write-app-fixture/--no-also-write-app-fixture",
            help=(
                "Also write the scout-app bundled fixture at "
                "~/scout-app/ScoutTests/Fixtures/schedule.snapshot.json. "
                "Best-effort: silently skipped (with a warning) if the path "
                "doesn't exist on this machine. Default: enabled."
            ),
        ),
    ) -> None:
        """Write or verify schedule.snapshot.json (consumed by scout-app).

        Default behavior writes BOTH the canonical snapshot in scout-plugin
        AND the scout-app bundled fixture, so a single invocation keeps both
        repos in sync after a schedule.yaml edit. Pass
        --no-also-write-app-fixture on a build agent that doesn't have
        scout-app checked out.
        """
        from scout.scripts.schedule_snapshot import (
            app_fixture_snapshot_path,
            canonical_snapshot_path,
            check_snapshot,
            write_snapshot,
        )

        resolved_target = target if target is not None else canonical_snapshot_path()

        if check:
            ok, diff = check_snapshot(resolved_target)
            if ok:
                typer.echo(f"schedule snapshot OK: {resolved_target}")
                return
            typer.echo(diff, err=True)
            typer.echo(
                f"Drift detected: regenerate with `scoutctl schedule snapshot --target {resolved_target}`.",
                err=True,
            )
            raise typer.Exit(code=1)

        write_snapshot(resolved_target)
        typer.echo(f"Wrote: {resolved_target}")

        # Best-effort dual-write so a single invocation keeps both repos in sync.
        if also_write_app_fixture:
            app_fixture = app_fixture_snapshot_path()
            if app_fixture == resolved_target:
                # Operator pointed --target at the app fixture; primary write covered it.
                pass
            elif app_fixture.parent.is_dir():
                write_snapshot(app_fixture)
                typer.echo(f"Wrote: {app_fixture}")
            else:
                typer.echo(
                    f"warning: skipped scout-app fixture write — {app_fixture.parent} "
                    "is not a directory on this machine. Pass --no-also-write-app-fixture "
                    "to silence.",
                    err=True,
                )

    @schedule_app.command("install-heartbeat-plist")
    def cli_schedule_install_heartbeat_plist(
        force: bool = typer.Option(False, "--force", "-f", help="Overwrite the existing file."),
        bootstrap: bool = typer.Option(
            True,
            "--bootstrap/--no-bootstrap",
            help="Run launchctl bootstrap to load the job after writing the plist.",
        ),
        uninstall: bool = typer.Option(False, "--uninstall", help="Remove it instead of installing."),
    ) -> None:
        """Install or remove com.scout.heartbeat.plist."""
        from scout import paths as _paths
        from scout.scripts.install_heartbeat_plist import (
            install_plist as _i,
        )
        from scout.scripts.install_heartbeat_plist import (
            uninstall_plist as _u,
        )

        if uninstall:
            _u(bootout=bootstrap)
            typer.echo("uninstalled com.scout.heartbeat.plist")
            return
        try:
            target = _i(home=Path.home(), force=force, bootstrap=bootstrap, vault=_paths.data_dir())
            typer.echo(f"installed: {target}")
        except FileExistsError as e:
            typer.echo(f"plist exists at {e}; use --force to overwrite", err=True)
            raise typer.Exit(code=1) from e

    @schedule_app.command("install-cron")
    def cli_schedule_install_cron(
        uninstall: bool = typer.Option(False, "--uninstall", help="Remove it instead of installing."),
    ) -> None:
        """Install or remove the Linux scout-managed crontab block.

        The scoutctl path written into the cron block is derived from the
        running engine's plugin root (same contract as ``install-plist``), and
        the block runs the vault at ``$SCOUT_DATA_DIR`` (default ~/Scout).
        """
        from scout import paths as _paths
        from scout.scripts.install_cron import (
            CrontabApplyError,
        )
        from scout.scripts.install_cron import (
            install_cron as _i,
        )
        from scout.scripts.install_cron import (
            uninstall_cron as _u,
        )

        try:
            if uninstall:
                _u(home=Path.home())
                typer.echo("removed scout-managed crontab block")
            else:
                _i(home=Path.home(), vault=_paths.data_dir())
                typer.echo("installed scout-managed crontab block")
        except CrontabApplyError as e:
            typer.echo(f"crontab apply failed: {e}", err=True)
            raise typer.Exit(code=1) from e

    @schedule_app.command("install-all")
    def cli_schedule_install_all(
        uninstall: bool = typer.Option(False, "--uninstall", help="Remove it instead of installing."),
        force: bool = typer.Option(False, "--force", help="Overwrite existing files."),
    ) -> None:
        """Platform-aware installer (launchd on macOS, cron on Linux)."""
        import platform as _platform

        system = _platform.system()
        if system == "Darwin":
            from scout import paths as _paths
            from scout.scripts.install_heartbeat_plist import (
                install_plist as install_hb,
            )
            from scout.scripts.install_heartbeat_plist import (
                uninstall_plist as uninstall_hb,
            )
            from scout.scripts.install_schedule_plist import (
                install_plist as install_st,
            )
            from scout.scripts.install_schedule_plist import (
                uninstall_plist as uninstall_st,
            )

            if uninstall:
                uninstall_st(bootout=True)
                uninstall_hb(bootout=True)
                typer.echo("uninstalled launchd plists")
                return
            install_st(home=Path.home(), force=force, bootstrap=True, vault=_paths.data_dir())
            install_hb(home=Path.home(), force=force, bootstrap=True, vault=_paths.data_dir())
            typer.echo("installed launchd plists")
        elif system == "Linux":
            from scout import paths as _paths
            from scout.scripts.install_cron import CrontabApplyError, install_cron, uninstall_cron

            try:
                if uninstall:
                    uninstall_cron(home=Path.home())
                    typer.echo("uninstalled scout-managed crontab block")
                    return
                install_cron(home=Path.home(), vault=_paths.data_dir())
            except CrontabApplyError as e:
                typer.echo(f"crontab apply failed: {e}", err=True)
                raise typer.Exit(code=1) from e
            typer.echo("installed scout-managed crontab block")
        else:
            typer.echo(f"unsupported platform: {system}", err=True)
            raise typer.Exit(code=2)


_register_schedule()


def _register_model() -> None:
    """scoutctl model {resolve,show,set-default} — which Claude model scheduled runs use.

    The runners call `model resolve --slot "$MODE"` before each session; Scout.app
    reads `model show --json` and writes the default with `model set-default`.
    Precedence and allowed values live in scout.models.
    """

    model_app = typer.Typer(help="Which Claude model scheduled runs use.")
    app.add_typer(model_app, name="model")

    @model_app.command("resolve")
    def cli_model_resolve(
        slot: str | None = typer.Option(None, "--slot", help="The run's slot key (the runners pass $MODE)."),
        runtime: str | None = typer.Option(
            None, "--runtime", help="The run's agent runtime, when not claude-code (spec 2026-11-13 §8.7)."
        ),
        as_json: bool = typer.Option(False, "--json", help='Emit {"model", "source"}.'),
    ) -> None:
        """Print the model for one run: SCOUT_MODEL, else the slot's model, else models.default, else opus.

        With --runtime other than claude-code: SCOUT_MODEL, the slot's model, agent_runtimes.<id>.model, then
        that runtime's default; models.default is Claude Code's only.
        """
        import json as _json

        from scout.agent_runtimes.resolve import resolve_model_for
        from scout.models import resolve_model

        try:
            if runtime and runtime != "claude-code":
                resolved = resolve_model_for(None, slot, runtime)
            else:
                resolved = resolve_model(slot_key=slot)
        except KeyError as e:
            typer.echo(f"error: {e.args[0]}", err=True)
            raise typer.Exit(1) from e
        except ConfigError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        if as_json:
            typer.echo(_json.dumps({"model": resolved.model, "source": resolved.source}))
        else:
            typer.echo(resolved.model)

    @model_app.command("show")
    def cli_model_show(
        as_json: bool = typer.Option(False, "--json", help="Emit the default and every slot's model as JSON."),
    ) -> None:
        """Show the default model and the model each slot runs on, with where it comes from."""
        import json as _json

        from scout.models import ALIASES, default_model, slot_models

        try:
            default = default_model()
            per_slot = slot_models()
        except ConfigError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        slots = [
            {"key": key, "model": model, "source": "slot"}
            if model
            else {"key": key, "model": default.model, "source": default.source}
            for key, model in sorted(per_slot.items())
        ]
        if as_json:
            payload = {
                "default": {"model": default.model, "source": default.source},
                "slots": slots,
                "aliases": list(ALIASES),
            }
            typer.echo(_json.dumps(payload))
            return
        origin = "built-in" if default.source == "builtin" else "scout-config.yaml"
        typer.echo(f"default: {default.model} ({origin})")
        for row in slots:
            note = "" if row["source"] == "slot" else "  (default)"
            typer.echo(f"{row['key']}\t{row['model']}{note}")

    @model_app.command("set-default")
    def cli_model_set_default(
        model: str = typer.Argument(..., help="opus, sonnet, haiku, or a full claude-… model ID."),
        as_json: bool = typer.Option(False, "--json", help="Emit {config_path, default, changed}."),
    ) -> None:
        """Write models.default to the vault's scout-config.yaml; every other line is kept."""
        import json as _json

        from scout.scripts.models_config import ModelsWriteError, write_models_default

        try:
            payload = write_models_default(model)
        except ModelsWriteError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        if as_json:
            typer.echo(_json.dumps(payload))
            return
        verb = "wrote" if payload["changed"] else "unchanged:"
        typer.echo(f"{verb} {payload['config_path']} (models.default: {payload['default']})")


_register_model()


run_failure_app = typer.Typer(help="Why a scheduled run failed, and whether a retry can help (#937).")
app.add_typer(run_failure_app, name="run-failure")


@run_failure_app.command("judge")
def cli_run_failure_judge(
    vault: Path = typer.Option(..., "--vault", help="The vault the run is for."),
    log: Path = typer.Option(..., "--log", help="The run log."),
    exit_code: int = typer.Option(..., "--exit-code", help="The failed attempt's exit code."),
    start: int = typer.Option(0, "--from", help="The byte of the log where the attempt's output starts."),
    end: int | None = typer.Option(None, "--to", help="The byte where it ends (default: the log's end)."),
    name: str = typer.Option("", "--name", help="The --name the runner gave claude for this run."),
    started: int = typer.Option(0, "--started", help="When the run's claude call started, epoch seconds."),
    runtime: str = typer.Option("claude-code", "--runtime", help="The run's agent runtime."),
    login_refresh: str = typer.Option("", "--login-refresh", help="What the last login refresh said."),
    budget_spent: bool = typer.Option(False, "--budget-spent", help="No money is left for another attempt."),
) -> None:
    """Judge one failed attempt, and keep the verdict for the run's ledger row.

    claude-with-retry.sh calls this after each failed attempt, outside the write sandbox; never by hand. Prints
    `class=`, `retry=` (1 or 0), `why=` and `line=` lines. The verdict is kept in an owner store a run can't write,
    never in the vault. See scout/run_failure.py.
    """
    from scout import run_failure

    verdict = run_failure.judge_attempt(
        vault, log, exit_code=exit_code, start=start, end=end, name=name, started=started, runtime=runtime,
        login_refresh=login_refresh, budget_spent=budget_spent,
    )  # fmt: skip
    run_failure.remember(vault, log, exit_code, verdict, end=end)
    typer.echo(f"class={verdict.failure_class}")
    typer.echo(f"retry={int(verdict.retry)}")
    typer.echo(f"why={verdict.why}")
    typer.echo(f"line={verdict.line or ''}")


@run_failure_app.command("limit")
def cli_run_failure_limit(
    vault: Path = typer.Option(..., "--vault", help="The vault the run is for."),
    log: Path = typer.Option(..., "--log", help="The run log."),
    exit_code: int = typer.Option(..., "--exit-code", help="The run's exit code."),
    started: int = typer.Option(0, "--started", help="When the run started, epoch seconds."),
    name: str = typer.Option("", "--name", help="The --name the runner gave claude for this run."),
) -> None:
    """Whether a failed claude-code run hit a Claude limit, so that later runs wait.

    rate-limit-detect.sh calls this after a failed run; never by hand. Prints `limited=` (1 or 0), `resets_at=` (UTC,
    empty when the limit's own line names no time this can read) and `line=`. See scout/run_failure.py.
    """
    from datetime import UTC, datetime

    from scout import run_failure
    from scout.scripts.rate_limit_reset import find_reset

    line = run_failure.limit_line(vault, log, exit_code=exit_code, name=name, started=started)
    # Read off that line alone: another "limit resets 3pm" in the log may be anybody's.
    reset = find_reset(line, now=datetime.now(UTC)) if line else None
    typer.echo(f"limited={int(line is not None)}")
    typer.echo(f"resets_at={reset.strftime('%Y-%m-%dT%H:%M:%SZ') if reset else ''}")
    typer.echo(f"line={line or ''}")


@run_failure_app.command("class")
def cli_run_failure_class(
    vault: Path = typer.Option(..., "--vault", help="The vault the run is for."),
    log: Path = typer.Option(..., "--log", help="The run log."),
    exit_code: int = typer.Option(..., "--exit-code", help="The run's exit code."),
    started: int = typer.Option(0, "--started", help="When the run started, epoch seconds."),
    name: str = typer.Option("", "--name", help="The --name the runner gave claude for this run."),
    runtime: str = typer.Option("claude-code", "--runtime", help="The run's agent runtime."),
) -> None:
    """Print the failure class for the run's ledger row: the retry wrapper's verdict, else the log judged here."""
    from scout import run_failure

    typer.echo(
        run_failure.recorded_or_judged(vault, log, exit_code=exit_code, started=started, name=name, runtime=runtime)
    )


@run_failure_app.command("resume")
def cli_run_failure_resume(
    vault: Path = typer.Option(..., "--vault", help="The vault the run is for."),
    started: int = typer.Option(..., "--started", help="When the run's first attempt started, epoch seconds."),
    exit_code: int = typer.Option(..., "--exit-code", help="The failed attempt's exit code."),
    failure_class: str = typer.Option(..., "--class", help="`run-failure judge`'s class for the attempt."),
    why: str = typer.Option(..., "--why", help="`run-failure judge`'s why for the attempt."),
    retry: int = typer.Option(0, "--retry", help="`run-failure judge`'s retry (1 or 0)."),
    max_attempts: int = typer.Option(..., "--max-attempts", help="The wrapper's cap on attempts."),
    resumed: int = typer.Option(0, "--resumed", help="How often the run was resumed already."),
    broker_run: str = typer.Option("", "--broker-run", help="The run's broker run (its folder's name), if it has one."),
    off: bool = typer.Option(False, "--off", help="Resuming is off (SCOUT_RETRY_RESUME=0)."),
) -> None:
    """Whether a failed attempt's run is resumed from its commits (#937); see scout/run_resume.py.

    claude-with-retry.sh calls this after `run-failure judge`; never by hand. Records nothing. Prints `action=`
    (resume, stop or none), `reason=`, `commits=` (empty when they couldn't be counted), `exact=` (1: the broker's
    record names them; 0: the commits that landed while the run ran), `since=` (the full sha `scoutctl kb delta
    --since` takes to show them, or empty), `shas=` (at most 30 short shas, oldest first) and `why=` lines.
    """
    from scout import run_resume
    from scout.run_failure import Verdict

    found = run_resume.run_commits(vault, started, broker_run)
    commits = None if found is None else len(found.shas)
    d = run_resume.decide(
        Verdict(failure_class, retry == 1, why),
        exit_code=exit_code,
        commits=commits,
        resumed=resumed,
        max_attempts=max_attempts,
        exact=found is not None and found.exact,
        enabled=not off,
    )
    _echo_resume(vault, d, found)


def _echo_resume(vault: Path, d: run_resume.Decision, found: run_resume.Commits | None) -> None:
    """The answer both resume commands print, one `key=value` line each."""
    from scout import run_resume

    commits = None if found is None else len(found.shas)
    listed = found is not None and d.action is not run_resume.Action.NONE
    typer.echo(f"action={d.action}")
    typer.echo(f"reason={d.reason}")
    typer.echo(f"commits={'' if commits is None else min(commits, run_resume.MAX_COMMIT_COUNT)}")
    typer.echo(f"exact={1 if found is not None and found.exact else 0}")
    typer.echo(f"since={run_resume.since_of(vault, found) if listed and found is not None else ''}")
    shas = found.shas[: run_resume.MAX_LISTED_COMMITS] if listed and found is not None else ()
    typer.echo(f"shas={' '.join(s[:12] for s in shas)}")
    typer.echo(f"why={d.why}")


@run_failure_app.command("resume-lost")
def cli_run_failure_resume_lost(
    vault: Path = typer.Option(..., "--vault", help="The vault the run is for."),
    run: str = typer.Option(..., "--run", help="The run that died, by its id (SCOUT_RESUME_RUN)."),
    cap: float = typer.Option(0.0, "--cap", help="The run's budget in USD, if it has one."),
) -> None:
    """Whether a new session continues a run that died partway from its commits (#1181); see scout/lost_runs.py.

    claude-with-retry.sh calls this before its first attempt; never by hand. Records nothing. Prints the lines
    `run-failure resume` prints, then `started=` (when that run's session started, epoch seconds) and `cap=` (what is
    left of its budget, or empty).
    """
    from scout import lost_runs

    found = lost_runs.resume(vault, run, cap=cap)
    _echo_resume(vault, found.decision, found.commits)
    typer.echo(f"started={found.started}")
    typer.echo(f"cap={'' if found.cap is None else f'{found.cap:.2f}'}")


@run_failure_app.command("resume-record")
def cli_run_failure_resume_record(
    vault: Path = typer.Option(..., "--vault", help="The vault the run is for."),
    log: Path = typer.Option(..., "--log", help="The run log."),
    event: str = typer.Option(..., "--event", help="resume (as the resumed attempt starts) or stop."),
    failure_class: str = typer.Option(..., "--class", help="The failed attempt's class."),
    why: str = typer.Option(..., "--why", help="The failed attempt's why."),
    attempt: int = typer.Option(..., "--attempt", help="The failed attempt's number."),
    commits: int = typer.Option(..., "--commits", help="The run's commits."),
) -> None:
    """Record a resume or a stop: run-events.jsonl's `resume` step, and for a resume the record run-outcome.sh reads
    (`run-failure resumed`). claude-with-retry.sh calls this; never by hand. Exit 2 for an unknown event, 1 when
    nothing could be written."""
    from scout import run_resume

    if event not in ("resume", "stop"):
        typer.echo(f"--event must be resume or stop: {event!r}", err=True)
        raise typer.Exit(2)
    kept = event != "resume" or run_resume.remember(vault, log, commits)
    rows = run_resume.record(vault, event=event, failure_class=failure_class, why=why, attempt=attempt, commits=commits)
    if not (kept and rows):
        raise typer.Exit(1)


@run_failure_app.command("resumed")
def cli_run_failure_resumed(
    vault: Path = typer.Option(..., "--vault", help="The vault the run is for."),
    log: Path = typer.Option(..., "--log", help="The run log."),
    started: int = typer.Option(..., "--started", help="When the run started, epoch seconds."),
) -> None:
    """Print how many commits the retry wrapper resumed this run from, by its own record; nothing when it wasn't
    resumed. For run-outcome.sh's ledger row."""
    from scout import run_resume

    n = run_resume.recalled(vault, log, started=started)
    if n is not None:
        typer.echo(str(n))


def _register_agent_runtime() -> None:
    """scoutctl agent-runtime {list,show,resolve,check,exec} — which agent CLI runs a session (spec 2026-11-13 §8).

    The runners call `resolve --slot "$MODE"`, then `check`, then launch through
    `exec` (by way of claude-with-retry.sh). `exec` launches `claude-code` exactly as
    the runners did; `claude-code-local` is the same CLI on a model server on this
    machine (spec 2026-12-12).
    """
    import json as _json
    import os as _os

    agent_runtime_app = typer.Typer(help="Which agent CLI (Claude Code, …) scheduled runs use.")
    app.add_typer(agent_runtime_app, name="agent-runtime")

    def _adapter(runtime_id: str) -> AgentRuntime:
        from scout.agent_runtimes import registry

        try:
            return registry.get(runtime_id)
        except KeyError as e:
            typer.echo(f"error: {e.args[0]}", err=True)
            raise typer.Exit(2) from e

    @agent_runtime_app.command("list")
    def cli_agent_runtime_list(
        as_json: bool = typer.Option(False, "--json", help="Emit a JSON list."),
    ) -> None:
        """Every runtime this engine knows: id, name, provider, binary, version, provider consent."""
        from scout import paths as _paths
        from scout.agent_runtimes import consent, registry

        vault = _paths.data_dir()
        rows = []
        for rid in registry.ids():
            adapter = registry.get(rid)
            binary = adapter.locate(None)
            try:
                consented = consent.is_consented(vault, adapter.provider)
            except Exception:  # noqa: BLE001 - shown as unknown, never as consented
                consented = None
            try:
                default_model: str | None = adapter.default_model()
            except ConfigError:  # a runtime whose default isn't chosen yet: shown as none, never guessed
                default_model = None
            rows.append(
                {
                    "id": rid,
                    "name": adapter.display_name,
                    "provider": adapter.provider,
                    "binary": str(binary) if binary else None,
                    "version": adapter.version(binary) if binary else None,
                    "consented": consented,
                    "default_model": default_model,
                    "models": list(adapter.known_models()),
                }
            )
        if as_json:
            typer.echo(_json.dumps(rows))
            return
        for r in rows:
            typer.echo(
                f"{r['id']}\t{r['name']}\t{r['provider']}\t{r['version'] or 'not installed'}"
                f"\t{'consented' if r['consented'] else 'not consented'}"
            )

    @agent_runtime_app.command("show")
    def cli_agent_runtime_show(
        slot: str | None = typer.Option(None, "--slot", help="A slot key: show what its run would use."),
        as_json: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """The runtime and model a run of --slot would use (or the default), where each comes from, and its limits."""
        from scout import paths as _paths
        from scout.agent_runtimes import limits as _limits
        from scout.agent_runtimes.resolve import resolve_model_for, resolve_runtime

        vault = _paths.data_dir()
        try:
            rt = resolve_runtime(vault, slot)
            model = resolve_model_for(vault, slot, rt.runtime)
        except ConfigError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        lim = _limits.limits_for(vault, _adapter(rt.runtime), slot)
        payload = {
            "slot": slot,
            "runtime": rt.runtime,
            "runtime_source": rt.source,
            "model": model.model,
            "model_source": model.source,
            "run_timeout_s": lim.run_timeout_s,
            "timeout_source": lim.timeout_source,
            "max_tokens_per_day": lim.max_tokens_per_day,
            "ceiling_source": lim.ceiling_source,
            "ignored": list(lim.ignored),
        }
        if as_json:
            typer.echo(_json.dumps(payload))
            return
        for key, value in payload.items():
            typer.echo(f"{key}: {value}")

    @agent_runtime_app.command("set-limit")
    def cli_agent_runtime_set_limit(
        runtime: str = typer.Argument(..., help="The runtime id, e.g. claude-code."),
        run_timeout_minutes: str | None = typer.Option(
            None, "--run-timeout-minutes", help="Minutes of awake time per run, or off."
        ),
        max_tokens_per_day: str | None = typer.Option(
            None, "--max-tokens-per-day", help="Tokens per 24 hours, auto (the default formula), or off."
        ),
        clear: bool = typer.Option(False, "--clear", help="Drop this runtime's limits, back to the defaults."),
    ) -> None:
        """Set the owner's run limits for RUNTIME on this vault. The owner only, never a run (exit 2).

        Kept in ~/.local/state/scout/run-limits.json, which runs can't write. This is the only way to raise a
        limit or turn it off; scout-config.yaml's budget.per_runtime can only make one stricter.
        """
        from scout import paths as _paths
        from scout.agent_runtimes import limits as _limits
        from scout.scripts.privacy_migrate import headless_reason

        why = headless_reason(_os.environ)
        if why:
            typer.echo(f"refused: {why}. Only the owner may set run limits; nothing was changed.", err=True)
            raise typer.Exit(2)
        _adapter(runtime)
        if not clear and run_timeout_minutes is None and max_tokens_per_day is None:
            typer.echo("error: give --run-timeout-minutes, --max-tokens-per-day or --clear", err=True)
            raise typer.Exit(1)
        try:
            block = _limits.set_owner_limit(
                _paths.data_dir(),
                runtime,
                run_timeout_minutes=run_timeout_minutes,
                max_tokens_per_day=max_tokens_per_day,
                clear=clear,
            )
        except ValueError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        typer.echo(f"{runtime}: {_json.dumps(block, sort_keys=True) if block else 'defaults'}")

    @agent_runtime_app.command("resolve")
    def cli_agent_runtime_resolve(
        slot: str | None = typer.Option(None, "--slot", help="The run's slot key (the runners pass $MODE)."),
        as_json: bool = typer.Option(False, "--json", help='Emit {"runtime", "source"}.'),
    ) -> None:
        """Print the runtime for one run: SCOUT_AGENT_RUNTIME, the slot's, agent_runtimes.default, else claude-code.

        Exit 1 on a config error; the runners then fall back to claude-code, as model resolve falls back to opus.
        """
        from scout.agent_runtimes.resolve import resolve_runtime

        try:
            resolved = resolve_runtime(None, slot)
        except ConfigError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        if as_json:
            typer.echo(_json.dumps({"runtime": resolved.runtime, "source": resolved.source}))
        else:
            typer.echo(resolved.runtime)

    @agent_runtime_app.command("events")
    def cli_agent_runtime_events(
        runtime: str = typer.Option(..., "--runtime", help="The run's runtime (the runner's SCOUT_AGENT_RUNTIME)."),
        name: str = typer.Option(..., "--name", help="The run's --name."),
        as_json: bool = typer.Option(False, "--json", help="Emit the summary as JSON."),
    ) -> None:
        """What a run's events file adds up to: attempts, tokens, tool calls, denied calls, unparsed lines.

        The file is `.scout-logs/<name>.events.jsonl`, kept for a runtime that isn't Claude Code (plan 2F.1).
        Exit 1 when the run has none (or the runtime is unknown).
        """
        from scout.agent_runtimes import registry
        from scout.agent_runtimes.run_events import summarize_run

        try:
            adapter = registry.get(runtime)
        except KeyError as e:
            typer.echo(f"error: {e.args[0]}", err=True)
            raise typer.Exit(1) from e
        summary = summarize_run(adapter, None, name)
        if summary is None:
            typer.echo(f"no events file for {name}", err=True)
            raise typer.Exit(1)
        if as_json:
            typer.echo(_json.dumps(summary.to_dict(), sort_keys=True))
            return
        tokens = f"{summary.tokens:,} tokens" if summary.tokens is not None else "no usage reported"
        typer.echo(
            f"{name}: {count(summary.attempts, 'attempt')}, {tokens}, {count(summary.tool_calls, 'tool call')}, "
            f"{summary.denied} denied, {count(summary.unparsed, 'unparsed line')}"
        )

    @agent_runtime_app.command("classify")
    def cli_agent_runtime_classify(
        log: Path = typer.Argument(..., help="The run log."),
        runtime: str = typer.Option(..., "--runtime", help="The run's runtime (the runner's SCOUT_AGENT_RUNTIME)."),
        exit_code: int = typer.Option(1, "--exit-code", help="The run's exit code."),
        write_tracker: bool = typer.Option(
            False, "--write-tracker", help="On a usage limit, append its rate_limit row to usage-tracker.jsonl."
        ),
        as_json: bool = typer.Option(False, "--json", help='Emit {"kind", "resets_at", "detail"}.'),
    ) -> None:
        """Classify a failed run by its runtime's own rules: auth, usage_limit, transient or other.

        Reads whole lines from the end of the log, never a line cut mid-way. With --write-tracker a usage limit
        writes a rate_limit row carrying the runtime, so the budget check backs off that runtime's slots only
        (plan 2F.2). Exit 0 for a usage limit, 1 for anything else, 2 for a log or runtime it can't read.
        """
        from datetime import UTC

        from scout.agent_runtimes import registry
        from scout.agent_runtimes.base import FailureKind
        from scout.scripts.rate_limit_reset import log_tail_lines, write_runtime_limit_row

        try:
            adapter = registry.get(runtime)
        except KeyError as e:
            typer.echo(f"error: {e.args[0]}", err=True)
            raise typer.Exit(2) from e
        tail = log_tail_lines(log)
        if tail is None:
            typer.echo(f"error: can't read {log}", err=True)
            raise typer.Exit(2)
        failure = adapter.classify_failure(tail, exit_code)
        resets = failure.resets_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if failure.resets_at else None
        limited = failure.kind == FailureKind.USAGE_LIMIT
        if limited and write_tracker:
            write_runtime_limit_row(
                None, runtime=adapter.id, log=log, detail=failure.detail, resets_at=failure.resets_at
            )
        if as_json:
            typer.echo(_json.dumps({"kind": str(failure.kind), "resets_at": resets, "detail": failure.detail}))
        else:
            typer.echo(f"{failure.kind}{f' (resets {resets})' if resets else ''}: {failure.detail}")
        raise typer.Exit(0 if limited else 1)

    @agent_runtime_app.command("check")
    def cli_agent_runtime_check(
        slot: str | None = typer.Option(None, "--slot", help="The run's slot key (the runners pass $MODE)."),
        runtime: str | None = typer.Option(None, "--runtime", help="Check this runtime (default: resolve --slot)."),
        binary: str = typer.Option("", "--bin", help="The CLI the runner will start (default: the adapter finds it)."),
        interactive: bool = typer.Option(False, "--interactive", help="For a skill's preamble, not a scheduled run."),
        as_json: bool = typer.Option(False, "--json", help="Emit the report as JSON."),
    ) -> None:
        """Exit 0 when the runtime may run Scout on this vault; 3 when refused; 4 when over its daily token ceiling.

        The reason goes to stderr as `[scout:agent-runtime] <code>: <reason>`. A check that can't
        run refuses (check_failed). There is no fallback to another runtime (spec §8.3).
        """
        from scout import paths as _paths
        from scout.agent_runtimes import check as _check
        from scout.agent_runtimes.resolve import resolve_runtime

        vault = _paths.data_dir()
        try:
            rid = runtime or resolve_runtime(vault, slot).runtime
        except ConfigError as e:
            typer.echo(f"[scout:agent-runtime] check_failed: {e}", err=True)
            raise typer.Exit(_check.EXIT_REFUSE) from e
        # An unknown runtime is a refusal (3), never a usage error (2): the runners read 2 as "this engine
        # has no agent-runtime command" and launch claude directly, as before.
        from scout.agent_runtimes import registry as _registry

        try:
            adapter = _registry.get(rid)
        except KeyError as e:
            typer.echo(f"[scout:agent-runtime] check_failed: {e.args[0]}", err=True)
            raise typer.Exit(_check.EXIT_REFUSE) from e
        reader = _os.environ.get("SCOUT_READER") or ("owner" if interactive else "autonomous")
        report = _check.evaluate(
            vault,
            adapter,
            reader=reader,
            mode=_os.environ.get("SCOUT_MODE") or slot,
            interactive=interactive,
            binary=Path(binary) if binary else None,
        )
        if as_json:
            refusal = report.refusal
            typer.echo(
                _json.dumps(
                    {
                        "runtime": report.runtime,
                        "provider": report.provider,
                        "binary": report.binary,
                        "version": report.version,
                        "tier": report.tier,
                        "allowed": refusal is None,
                        "code": refusal.code if refusal else None,
                        "reason": refusal.reason if refusal else None,
                    }
                )
            )
        if report.refusal is not None:
            typer.echo(f"[scout:agent-runtime] {report.refusal.code}: {report.refusal.reason}", err=True)
            raise typer.Exit(report.refusal.exit_code)
        if not as_json:
            typer.echo(f"ok: {report.runtime} {report.version or ''} (Tier {report.tier or '-'})".rstrip())

    home_app = typer.Typer(help="A runtime's per-run HOME (agy keeps its sessions under $HOME).")
    agent_runtime_app.add_typer(home_app, name="home")

    @home_app.command("prepare")
    def cli_agent_runtime_home_prepare(
        runtime: str = typer.Option(..., "--runtime", help="The run's runtime id."),
        owner_pid: int | None = typer.Option(
            None, "--owner-pid", help="The runner's pid (default: this one's parent)."
        ),
    ) -> None:
        """Print a fresh per-run HOME for this runtime, cloned from its template; nothing for a runtime that has none.

        Exit 3 when it can't be made (no template, a failed clone): the runners skip the run (skipped_runtime), never
        start it with the owner's HOME. Run by the runner outside the sandbox, before `sandbox profile`.
        """
        from scout.agent_runtimes import run_home

        rid = runtime.strip().lower()
        if not run_home.uses_run_home(rid):
            return
        try:
            home = run_home.prepare(rid, owner_pid=owner_pid)
        except (run_home.RunHomeError, OSError) as e:
            typer.echo(f"[scout:agent-runtime] run_home_failed: {e}", err=True)
            raise typer.Exit(3) from e
        typer.echo(str(home))

    @home_app.command("remove")
    def cli_agent_runtime_home_remove(
        path: str = typer.Argument(..., help="The run home `home prepare` printed."),
        runtime: str = typer.Option(..., "--runtime", help="The run's runtime id."),
    ) -> None:
        """Remove a per-run HOME `home prepare` made (the runner's EXIT trap). Exit 3 on anything that isn't one."""
        from scout.agent_runtimes import run_home

        try:
            run_home.remove(path, runtime.strip().lower())
        except (run_home.RunHomeError, OSError) as e:
            typer.echo(f"[scout:agent-runtime] run_home_failed: {e}", err=True)
            raise typer.Exit(3) from e

    @agent_runtime_app.command("install")
    def cli_agent_runtime_install(
        runtime: str = typer.Argument(..., help="The runtime id (antigravity, codex or gemini)."),
        check: bool = typer.Option(False, "--check", help="Write nothing; list how the template differs (exit 1)."),
        binary: str = typer.Option("", "--bin", help="The CLI for the first start (default: the adapter finds it)."),
        as_json: bool = typer.Option(False, "--json", help="Print the report as JSON."),
    ) -> None:
        """Make the per-run HOME template for RUNTIME: agy's first start, outside the sandbox, then Scout's hooks.

        Every scheduled run's HOME is cloned from it. The owner only, never a run (exit 4). Writes only under
        ~/.scout-agent-homes/RUNTIME/template, never the owner's own ~/.gemini or ~/.codex. Codex and Gemini CLI
        need no first start: their template holds Scout's hooks until the owner signs it in. --check writes nothing
        in the template and exits 1 when it isn't as Scout writes it: a run refuses to start on that too. With the CLI
        installed, --check also checks whether a clone of the template is signed in and records the answer, which
        health and the runners' check read. Hook files in the vault that an agent CLI would load are reported as
        warnings: Scout writes none there.
        """
        from scout.agent_runtimes import install as _install

        # The same owner check as the engine broker's commands: a scheduled run is refused however its
        # environment looks (#904 review).
        _engine_owner_only("install a runtime")
        rid = runtime.strip().lower()
        adapter = _adapter(rid)
        from scout import paths as _paths

        hint = Path(_os.path.abspath(Path(binary).expanduser())) if binary else None
        found = adapter.locate(hint)
        if hint is not None and found != hint:
            typer.echo(f"error: --bin {binary} isn't an executable file", err=True)
            raise typer.Exit(2)
        data_dir = _paths.data_dir()
        vault = data_dir if data_dir.is_dir() else None
        try:
            report = _install.install(rid, binary=found, check=check, vault=vault, refresh_auth=check)
        except _install.InstallError as e:
            typer.echo(f"[scout:agent-runtime] install_failed: {e}", err=True)
            raise typer.Exit(3) from e
        if as_json:
            typer.echo(_json.dumps(report.to_dict(), sort_keys=True))
        else:
            for line in report.changed:
                typer.echo(f"{rid}: {line}")
            for line in report.drift:
                typer.echo(f"drift: {line}")
            for line in report.notes:
                typer.echo(f"note: {line}")
            for rel in report.foreign:
                typer.echo(
                    f"warning: {rel} in the vault is a hook file Scout didn't write; an agent CLI may load it", err=True
                )
            if not check and not report.changed:
                typer.echo(f"{rid}: the template is already as Scout writes it")
            elif check and not report.drift:
                typer.echo(f"{rid}: the template is as Scout writes it")
        if check and report.drift:
            raise typer.Exit(1)

    @agent_runtime_app.command("signin")
    def cli_agent_runtime_signin(
        runtime: str = typer.Argument(..., help="The runtime id (antigravity)."),
        binary: str = typer.Option("", "--bin", help="The CLI to sign in with (default: the adapter finds it)."),
    ) -> None:
        """Sign RUNTIME's run template in (plan 2C.5): the CLI in this terminal, its HOME the template.

        Sign in in the browser, then quit the CLI. The sign-in is a file in the template that every scheduled run's
        HOME is cloned with; a run's tools may never read or write it. The owner only, never a run (exit 4). Exit 3
        when there is no template yet (``agent-runtime install`` first) or no terminal; exit 1 when the template has
        drifted or a clone of it still isn't signed in.
        """
        from scout.agent_runtimes import install as _install

        # The owner's environment as the owner check sees it, HOME the account's (#911 review, N2).
        owner_env = _engine_owner_only("sign a runtime in")
        rid = runtime.strip().lower()
        adapter = _adapter(rid)
        hint = Path(_os.path.abspath(Path(binary).expanduser())) if binary else None
        found = adapter.locate(hint)
        if found is None or (hint is not None and found != hint):
            what = f"--bin {binary}" if binary else adapter.display_name
            typer.echo(f"error: {what} isn't an executable file", err=True)
            raise typer.Exit(2)
        typer.echo(f"{rid}: starting {adapter.display_name} with its run template as HOME; sign in, then quit it")
        try:
            report = _install.signin(rid, binary=found, env=owner_env)
        except _install.InstallError as e:
            typer.echo(f"[scout:agent-runtime] signin_failed: {e}", err=True)
            raise typer.Exit(3) from e
        for line in report.changed:
            typer.echo(f"{rid}: {line}")
        for line in report.drift:
            typer.echo(f"drift: {line}")
        for line in report.notes:
            typer.echo(f"note: {line}")
        if report.drift or report.signed_in is not True:
            raise typer.Exit(1)

    @agent_runtime_app.command("exec")
    def cli_agent_runtime_exec(
        runtime: str = typer.Option(..., "--runtime", help="The runtime id (the runners pass $SCOUT_AGENT_RUNTIME)."),
        binary: str = typer.Option("", "--bin", help="The CLI to start (default: the adapter finds it)."),
        model: str = typer.Option(..., "--model", help="The run's model."),
        budget_cap: str | None = typer.Option(None, "--max-budget-usd", help="The run's USD cap, passed as text."),
        name: str = typer.Option(..., "--name", help="The run's name."),
        prompt: str = typer.Option(..., "-p", help="The run's prompt."),
        print_argv: bool = typer.Option(False, "--print-argv", hidden=True, help="Print the argv as JSON; don't run."),
    ) -> None:
        """Replace this process with the runtime's CLI, launched for one scheduled run.

        The flag names are the retry wrapper's (it reads --name and rewrites --max-budget-usd).
        For claude-code the CLI's argv is the runners' launch line, word for word. With a run
        timeout (on by default only for runtimes that can't cap their own spend) this process
        stays as the CLI's parent and stops it at the deadline (exit 124). It also stays, for a
        runtime that can tell whether a session has started (Claude Code, once the vault has
        transcripts), to stop an attempt that starts none within SCOUT_SESSION_START_TIMEOUT_S
        (default 300 s of awake time; exit 75, which the retry wrapper retries).
        """
        import dataclasses as _dataclasses

        from scout import paths as _paths
        from scout.agent_runtimes import exec as _exec
        from scout.agent_runtimes import limits as _limits
        from scout.agent_runtimes.base import caps_own_spend

        adapter = _adapter(runtime)
        vault = _paths.data_dir()
        req = _exec.build_request(
            vault=vault,
            model=model,
            budget_cap=budget_cap,
            run_name=name,
            prompt=prompt,
            binary=Path(binary) if binary else None,
            env=_os.environ,
        )
        keeps_env = _exec.is_anthropic(adapter) or _exec.is_local(adapter)
        if keeps_env and req.binary is not None and not _exec.is_claude_binary(req.binary):
            # Claude's launch keeps the runner's whole environment and skips the refusal check: only Claude's own
            # binary may have it, never another CLI passed as --bin (review of #898). A local runtime is Claude
            # Code too and keeps most of that environment, so the same holds for it.
            typer.echo(
                f"[scout:agent-runtime] can't start {adapter.display_name}: --bin {req.binary} isn't the claude CLI",
                err=True,
            )
            raise typer.Exit(3)
        if print_argv:
            try:
                typer.echo(_json.dumps(list(adapter.headless_argv(req).argv)))
            except ConfigError as e:
                typer.echo(f"[scout:agent-runtime] can't start {adapter.display_name}: {e}", err=True)
                raise typer.Exit(3) from e
            return
        if not _exec.is_anthropic(adapter):
            if _os.environ.get("SCOUT_SANDBOX_STATUS") != "enforced":
                # The runners skip such a run before it gets here (skipped_sandbox); exec refuses too, so no caller
                # starts another vendor's CLI outside the write sandbox (#900 review, nit 5).
                typer.echo(
                    f"[scout:agent-runtime] sandbox_not_enforced: {adapter.display_name} runs only inside Scout's "
                    "write sandbox, and this process isn't in one (SCOUT_SANDBOX_STATUS isn't enforced)",
                    err=True,
                )
                raise typer.Exit(3)
            # The runners ask `agent-runtime check` first; exec asks again, so no caller can skip the refusal rule
            # (consent, tier, local-only, token ceiling) for a non-Anthropic runtime (review of #898).
            from scout.agent_runtimes import check as _check

            refusal = _check.check(
                vault,
                adapter,
                reader=_os.environ.get("SCOUT_READER") or "autonomous",
                mode=req.mode or None,  # build_request took it from SCOUT_MODE
                interactive=False,
                binary=req.binary,
                model=req.model,
            )
            if refusal is not None:
                typer.echo(f"[scout:agent-runtime] {refusal.code}: {refusal.reason}", err=True)
                raise typer.Exit(refusal.exit_code)
        timeout_s: int | None
        try:
            run_type = _os.environ.get("SCOUT_RUN_TYPE") or None
            lim = _limits.limits_for(vault, adapter, req.mode or None, run_type)
            timeout_s = lim.run_timeout_s
            if lim.ignored:
                # Into the run's log (the wrapper sends exec's stderr there), so a run that tried to change
                # its own limits leaves a trace (review of #653).
                typer.echo(
                    f"=== run limits: scout-config.yaml budget.per_runtime.{adapter.id} ignored: "
                    + "; ".join(lim.ignored)
                    + " ===",
                    err=True,
                )
        except Exception:  # noqa: BLE001 - limits never stop a start; a runtime without a cap keeps its default
            kind = _limits.kind_of(_os.environ.get("SCOUT_RUN_TYPE")) or _limits.kind_of(req.mode)
            timeout_s = None if caps_own_spend(adapter) else _limits.default_timeout_minutes(kind) * 60
        try:
            code = _exec.run(adapter, _dataclasses.replace(req, timeout_s=timeout_s))
        except FileNotFoundError as e:
            typer.echo(f"[scout:agent-runtime] can't start {adapter.display_name}: {e}", err=True)
            raise typer.Exit(127) from e
        except PermissionError as e:
            typer.echo(f"[scout:agent-runtime] can't start {adapter.display_name}: {e}", err=True)
            raise typer.Exit(126) from e
        except ConfigError as e:
            # The adapter refused the launch (a bad model, a renamed binary, no run home for a runtime that needs
            # one): a refusal, never a traceback. One with a code of its own is named, as the check above names it.
            # A local run got past that check a moment ago, so what is left is its server.
            fallback = "endpoint_unavailable" if _exec.is_local(adapter) else f"can't start {adapter.display_name}"
            what = getattr(e, "refusal_code", None) or fallback
            typer.echo(f"[scout:agent-runtime] {what}: {e}", err=True)
            raise typer.Exit(3) from e
        raise typer.Exit(int(code) if isinstance(code, int) else 0)


_register_agent_runtime()


def _register_privacy() -> None:
    """scoutctl privacy {providers,consent-provider,revoke-provider} — model-provider consent (spec 2026-11-13 §8.4)."""
    import json as _json
    import os as _os

    privacy_app = typer.Typer(help="Which model providers a run may send this vault's content to.")
    app.add_typer(privacy_app, name="privacy")

    @privacy_app.command("providers")
    def cli_privacy_providers(
        as_json: bool = typer.Option(False, "--json", help="Emit a JSON list of {provider, consented_at}."),
    ) -> None:
        """The providers runs on this vault may use: anthropic, plus each one the owner consented to."""
        from scout import paths as _paths
        from scout.agent_runtimes import consent

        try:
            rows = consent.consented(_paths.data_dir())
        except ValueError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        if as_json:
            typer.echo(_json.dumps([{"provider": r.provider, "consented_at": r.consented_at} for r in rows]))
            return
        target = consent.local_target(_paths.data_dir())
        for r in rows:
            on = f"\t{target.model} at {target.endpoint}" if r.provider == consent.LOCAL and target else ""
            typer.echo(f"{r.provider}\t{r.consented_at or 'default'}{on}")

    def _owner_only(verb: str) -> None:
        from scout.scripts.privacy_migrate import headless_reason

        why = headless_reason(_os.environ)
        if why:
            typer.echo(f"refused: {why}. Only the owner may {verb} a provider; nothing was changed.", err=True)
            raise typer.Exit(2)

    def _is_local(provider: str) -> bool:
        from scout.agent_runtimes import consent

        return provider.strip().lower() == consent.LOCAL

    def _local_target(endpoint: str, model: str) -> _LocalTarget:
        """What the owner typed, checked. Nothing is taken from scout-config.yaml, which a run can write."""
        from scout.agent_runtimes import consent, local_endpoint
        from scout.agent_runtimes.claude_code_local import CONSENT_COMMAND, ClaudeCodeLocal

        if not endpoint or not model:
            raise ValueError(f"name the server and the model: {CONSENT_COMMAND}")
        name = ClaudeCodeLocal().validate_model(model, where="--model")
        return consent.LocalTarget(local_endpoint.loopback_endpoint(endpoint), name)

    @privacy_app.command("consent-provider")
    def cli_privacy_consent_provider(
        provider: str = typer.Argument(..., help="The provider id, e.g. openai, google, xai, or local."),
        endpoint: str = typer.Option("", "--endpoint", help="For local: your model server, http://127.0.0.1:<port>."),
        model: str = typer.Option("", "--model", help="For local: the model's name on that server."),
    ) -> None:
        """Let runs on this vault send its content to PROVIDER. The owner only, never a run (exit 2).

        Recorded with the time in ~/.local/state/scout/provider-consent.json, which runs can't write.
        A `privacy.providers` list in scout-config.yaml, if you keep one, must name it too.
        Local-only paths never go to a provider other than Anthropic, consent or not.

        `local` (a model on this machine) needs --endpoint and --model, and both are recorded: a run uses that
        server and that model or doesn't start. To change either, run this again.
        """
        from scout import paths as _paths
        from scout.agent_runtimes import consent

        _owner_only("consent to")
        vault = _paths.data_dir()
        try:
            target = _local_target(endpoint, model) if endpoint or model or _is_local(provider) else None
            at = consent.consent(vault, provider, target=target)
            overlay = consent.overlay_providers(vault)
        except (ValueError, ConfigError) as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        name = provider.strip().lower()
        if not at:
            typer.echo(f"{name}: always allowed (Claude Code's provider)")
            return
        on = f" ({target.model} at {target.endpoint})" if target is not None else ""
        typer.echo(f"consented: {name}{on} at {at}")
        if overlay is not None and name not in overlay:
            typer.echo(f"note: scout-config.yaml privacy.providers doesn't list {name}, so runs still may not use it.")

    @privacy_app.command("revoke-provider")
    def cli_privacy_revoke_provider(
        provider: str = typer.Argument(..., help="The provider id to revoke."),
    ) -> None:
        """Stop runs on this vault from using PROVIDER. The owner only (exit 2)."""
        from scout import paths as _paths
        from scout.agent_runtimes import consent

        _owner_only("revoke")
        try:
            removed = consent.revoke(_paths.data_dir(), provider)
        except ValueError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        typer.echo(f"{'revoked' if removed else 'not consented'}: {provider.strip().lower()}")


_register_privacy()


def _register_triggers() -> None:
    """scoutctl trigger {list,show,validate,reload,test,fire-now,stats}.

    Event-trigger operations over the vault's .scout-state/triggers.yaml
    (docs/specs/event-triggers.md). Mirrors the schedule sub-app pattern.
    `trigger serve` (the v2 webhook receiver) is intentionally absent.
    """

    trigger_app = typer.Typer(help="Event-trigger operations (vault triggers.yaml).")
    app.add_typer(trigger_app, name="trigger")

    def _load_vault_triggers():
        from scout import paths as _paths
        from scout.triggers.config import load_triggers, triggers_path

        path = triggers_path(_paths.data_dir())
        if not path.exists():
            return path, None
        return path, load_triggers(path)

    def _trigger_record(t) -> dict:
        return {
            "id": t.id,
            "enabled": t.enabled,
            "source": t.source,
            "match": dict(t.match),
            "action": {"kind": t.action.kind.value, **t.action.params},
            "cooldown_seconds": t.cooldown_seconds,
            "daily_fire_cap": t.daily_fire_cap,
            "allow_cycle": t.allow_cycle,
        }

    @trigger_app.command("list")
    def cli_trigger_list(
        as_json: bool = typer.Option(
            False,
            "--json/--no-json",
            help="Emit a JSON array of full trigger records instead of tab-separated lines.",
        ),
    ) -> None:
        """List the configured triggers."""
        import json as _json

        _path, triggers = _load_vault_triggers()
        if triggers is None:
            typer.echo("[]" if as_json else "(no triggers.yaml; no triggers configured)")
            return
        if as_json:
            typer.echo(_json.dumps([_trigger_record(t) for t in triggers]))
            return
        for t in triggers:
            enabled = "enabled" if t.enabled else "disabled"
            typer.echo(f"{t.id}\t{t.source}\t{t.match_type}\t{t.action.kind.value}\t{enabled}\tcap={t.daily_fire_cap}")

    @trigger_app.command("show")
    def cli_trigger_show(
        trigger_id: str = typer.Argument(..., help="Trigger id; `scoutctl trigger list` shows them."),
    ) -> None:
        """Show one trigger's full record (incl. dedup/fire state) as JSON."""
        import json as _json

        from scout import paths as _paths
        from scout.triggers.dedup import DedupStore
        from scout.triggers.engine import dedup_path

        _path, triggers = _load_vault_triggers()
        found = next((t for t in (triggers or []) if t.id == trigger_id), None)
        if found is None:
            known = ", ".join(t.id for t in (triggers or [])) or "none"
            typer.echo(f"unknown trigger: {trigger_id} (known: {known})", err=True)
            raise typer.Exit(code=1)
        record = _trigger_record(found)
        record["fire_state"] = DedupStore(dedup_path(_paths.data_dir())).state(trigger_id)
        typer.echo(_json.dumps(record, indent=2))

    @trigger_app.command("validate")
    def cli_trigger_validate(
        target: Path | None = typer.Option(
            None,
            "--target",
            "-t",
            help="Validate the triggers.yaml at this path instead of the vault canonical.",
        ),
    ) -> None:
        """Check triggers.yaml without applying it; exit 0 on success."""
        from scout.triggers.config import load_triggers

        if target is not None:
            if not target.exists():
                typer.echo(f"target does not exist: {target}", err=True)
                raise typer.Exit(code=1)
            try:
                load_triggers(target)
            except ConfigError as e:
                typer.echo(str(e), err=True)
                raise typer.Exit(code=1) from e
            typer.echo(f"triggers OK: {target}")
            return

        try:
            path, triggers = _load_vault_triggers()
        except ConfigError as e:
            typer.echo(str(e), err=True)
            raise typer.Exit(code=1) from e
        if triggers is None:
            typer.echo("triggers OK: (no triggers.yaml; no triggers configured)")
        else:
            typer.echo(f"triggers OK: {path} ({count(len(triggers), 'trigger')})")

    @trigger_app.command("reload")
    def cli_trigger_reload() -> None:
        """Force-reload triggers.yaml (fires use a per-tick snapshot; next tick picks this up)."""
        _path, _triggers = _load_vault_triggers()
        typer.echo("reloaded")

    @trigger_app.command("test")
    def cli_trigger_test(
        trigger_id: str,
        window_minutes: int = typer.Option(60, "--window-minutes", help="How far back to scan for events."),
    ) -> None:
        """Simulate one trigger against the last hour of source events. Never dispatches."""
        import datetime as _dt
        import json as _json

        from scout import paths as _paths
        from scout.triggers.dedup import DedupStore
        from scout.triggers.engine import dedup_path
        from scout.triggers.matcher import matches
        from scout.triggers.sources import get_source

        _path, triggers = _load_vault_triggers()
        found = next((t for t in (triggers or []) if t.id == trigger_id), None)
        if found is None:
            typer.echo(f"unknown trigger: {trigger_id}", err=True)
            raise typer.Exit(code=1)

        vault = _paths.data_dir()
        source = get_source(found.source, vault=vault)
        healthy, reason = source.health_check()
        if not healthy:
            typer.echo(f"source {found.source} is not healthy: {reason}", err=True)
            raise typer.Exit(code=1)

        since = (_dt.datetime.now(tz=_dt.UTC) - _dt.timedelta(minutes=window_minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")
        events = source.scan_since(since)
        dedup = DedupStore(dedup_path(vault))
        matched = [
            {
                "source_event_id": e.source_event_id,
                "ts": e.ts,
                "fields": e.normalized_match_fields,
                "already_fired": not dedup.is_new(trigger_id, e.source_event_id),
            }
            for e in events
            if matches(found.match, e)
        ]
        typer.echo(_json.dumps({"scanned": len(events), "matched": matched}, indent=2))

    @trigger_app.command("fire-now")
    def cli_trigger_fire_now(trigger_id: str) -> None:
        """Manually fire a trigger with a synthetic event (development aid)."""
        import datetime as _dt

        from scout import paths as _paths
        from scout.events import now_iso
        from scout.ids import new_ulid
        from scout.triggers.dedup import DedupStore
        from scout.triggers.dispatcher import dispatch, log_fire
        from scout.triggers.engine import dedup_path
        from scout.triggers.sources.base import ConnectorEvent

        _path, triggers = _load_vault_triggers()
        found = next((t for t in (triggers or []) if t.id == trigger_id), None)
        if found is None:
            typer.echo(f"unknown trigger: {trigger_id}", err=True)
            raise typer.Exit(code=1)

        vault = _paths.data_dir()
        event = ConnectorEvent(
            source=found.source,
            source_event_id=f"manual-{new_ulid()}",
            ts=now_iso(),
            raw_payload={"manual": True},
            normalized_match_fields={"type": found.match_type, "manual": True},
        )
        outcome = dispatch(found, event, vault=vault)
        now = _dt.datetime.now(tz=_dt.UTC)
        DedupStore(dedup_path(vault)).record_fire(trigger_id, event.source_event_id, now)
        log_fire(_paths.logs_dir(vault), outcome, extra={"source": found.source, "manual": True})
        if outcome.status != "ok":
            typer.echo(f"failed: {outcome.detail.get('error', outcome.detail)}", err=True)
            raise typer.Exit(code=1)
        typer.echo(f"fired: {trigger_id} ({found.action.kind.value})")

    @trigger_app.command("stats")
    def cli_trigger_stats(
        days: int = typer.Option(
            7,
            "--days",
            min=1,
            max=365,
            help="How many days of fire logs to roll up.",
        ),
        as_json: bool = typer.Option(False, "--json/--no-json", help="Emit JSON instead of text."),
    ) -> None:
        """Roll-up: fires by trigger and fires by day, from trigger-fires-*.jsonl."""
        import datetime as _dt
        import json as _json

        from scout import paths as _paths
        from scout.triggers.dispatcher import FIRE_LOG_PREFIX

        log_dir = _paths.logs_dir(_paths.data_dir())
        today = _dt.datetime.now(tz=_dt.UTC).date()
        by_trigger: dict[str, dict[str, int]] = {}
        by_day: dict[str, int] = {}
        for offset in range(days):
            day = (today - _dt.timedelta(days=offset)).isoformat()
            log_path = log_dir / f"{FIRE_LOG_PREFIX}{day}.jsonl"
            if not log_path.exists():
                continue
            for line in log_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    row = _json.loads(line)
                except _json.JSONDecodeError:
                    continue
                tid = row.get("trigger_id", "?")
                entry = by_trigger.setdefault(tid, {"total": 0, "ok": 0, "error": 0})
                entry["total"] += 1
                entry["ok" if row.get("status") == "ok" else "error"] += 1
                by_day[day] = by_day.get(day, 0) + 1

        if as_json:
            typer.echo(_json.dumps({"days": days, "by_trigger": by_trigger, "by_day": by_day}))
            return
        if not by_trigger:
            typer.echo(f"(no trigger fires in the last {count(days, 'day')})")
            return
        for tid in sorted(by_trigger):
            e = by_trigger[tid]
            typer.echo(f"{tid}\ttotal={e['total']}\tok={e['ok']}\terror={e['error']}")
        for day in sorted(by_day):
            typer.echo(f"{day}\t{by_day[day]}")


_register_triggers()


def _register_notify() -> None:
    """scoutctl notify {telegram,briefing} — outbound notification commands.

    `notify:telegram` is registered in connectors.yaml with capabilities=[outbound].
    The Claude session calls `scoutctl notify telegram` from inside its prompt at
    session-wrap time (Bash tool). Plan 7 will Pythonize the runner; for v0.4 the
    CLI command IS the integration point.
    """
    notify_app = typer.Typer(help="Outbound notifications (Telegram, etc.).")
    app.add_typer(notify_app, name="notify")

    @notify_app.command("briefing")
    def cli_notify_briefing(
        mode: str = typer.Option("", "--mode", help="The run's schedule slot; only a briefing gets a notice."),
        started: float = typer.Option(0, "--started", help="When the run started (epoch seconds)."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Print the notice for today's list; show nothing."),
    ) -> None:
        """Show a desktop notice that the briefing is ready, with its top items. Private notes never show in it.

        For run-scout.sh, after the session: always exits 0, and its one line for the run log names no item. The
        setting is notify.desktop_briefing (auto: only when no chat app gets the wrap-up).
        """
        from scout import briefing_notice, notify_desktop
        from scout import paths as _paths

        try:
            vault = _paths.data_dir()
            if dry_run:
                notice = briefing_notice.compose(vault)
                typer.echo(f"{notice.title}\n{notice.body}")
                return
            if reason := briefing_notice.why_not(vault, mode=mode, started=started):
                typer.echo(f"briefing notice: not shown ({reason})")
                return
            notice = briefing_notice.compose(vault)
            shown = notify_desktop.send(notice.title, notice.body, quiet=True)
            typer.echo(f"briefing notice: {f'shown, {notice.shown} items' if shown else 'this computer showed none'}")
        except Exception as e:  # noqa: BLE001 - a notice never fails a run
            typer.echo(f"briefing notice: failed ({type(e).__name__})", err=True)

    @notify_app.command("telegram")
    def cli_notify_telegram(
        tier: str = typer.Option(
            "info",
            "--tier",
            help="info (silent) | action_required (loud)",
        ),
        body: str | None = typer.Option(
            None,
            "--body",
            help="Message body. Newlines preserved. Exactly one of --body / --body-file.",
        ),
        body_file: Path | None = typer.Option(
            None,
            "--body-file",
            help="Read the message body from this UTF-8 file ('-' = stdin) instead of --body (keeps it off the shell).",
        ),
        parse_mode: str = typer.Option(
            "none",
            "--parse-mode",
            help=(
                "none (plain text) | html (Telegram HTML: <b> <i> <u> <s> <a href> <code> <pre> "
                "<blockquote>; escape <, >, & in text). A body Telegram can't parse is resent as plain text."
            ),
        ),
        dry_run: bool = typer.Option(
            False,
            "--dry-run",
            help="Print the request without POSTing. Still requires secrets.",
        ),
        allow_duplicate: bool = typer.Option(
            False,
            "--allow-duplicate",
            help="Send even if a byte-identical message went to this chat in the last 10 minutes.",
        ),
        reply_to: int | None = typer.Option(
            None,
            "--reply-to",
            help="Reply to this inbound message id (the newest one answered). Marks it answered once delivered.",
        ),
        covers: str | None = typer.Option(
            None,
            "--covers",
            help="Comma-separated inbound message ids this reply also answers (needs --reply-to).",
        ),
    ) -> None:
        """Send a Telegram message via the configured bot.

        The receipt is `id=<ulid>` on the first line of stderr; stdout is the Event JSON.
        """
        import os as _os

        from scout.scripts.notify_telegram import cli_send

        try:
            covered = sorted({int(p) for p in (covers or "").split(",") if p.strip()})
        except ValueError as e:
            typer.echo(f"scoutctl notify telegram: --covers takes comma-separated message ids ({e})", err=True)
            raise typer.Exit(code=1) from e
        if covered and reply_to is None:
            typer.echo("scoutctl notify telegram: --covers needs --reply-to (a reply threads to a message)", err=True)
            raise typer.Exit(code=1)
        if any(i <= 0 for i in [*covered, *([reply_to] if reply_to is not None else [])]):
            typer.echo("scoutctl notify telegram: message ids are positive integers", err=True)
            raise typer.Exit(code=1)

        if body is not None and body_file is None:
            text = body
        elif body is None and body_file is not None:
            try:
                text = _read_text_arg(body_file)
            except (OSError, UnicodeDecodeError) as e:
                typer.echo(f"scoutctl notify telegram: could not read --body-file {body_file}: {e}", err=True)
                raise typer.Exit(code=1) from e
        else:
            typer.echo("scoutctl notify telegram: pass exactly one of --body or --body-file", err=True)
            raise typer.Exit(code=1)

        if _os.environ.get("SCOUT_RUN_BROKER"):
            # A scheduled run with its send-only broker (Phase 1d): the broker sends it to the owner's chat, within
            # the owner's limits, and the run never reads the token. Same output and exit codes, plus 5 (limits).
            from scout.sandbox import broker

            fields = {
                "tier": tier,
                "parse_mode": parse_mode,
                "body": text,
                "allow_duplicate": allow_duplicate,
                "dry_run": dry_run,
                "reply_to": reply_to,
                "covers": covered,
            }
            raise typer.Exit(code=broker.client_telegram(fields))
        code = cli_send(
            tier=tier,
            text=text,
            parse_mode=parse_mode,
            dry_run=dry_run,
            allow_duplicate=allow_duplicate,
            echo_out=typer.echo,
            echo_err=lambda line: typer.echo(line, err=True),
            reply_to=reply_to,
            covers=covered,
        )
        if code:
            raise typer.Exit(code=code)


_register_notify()


def _register_telegram() -> None:
    """scoutctl telegram {find-chat-id, inbound-status, pending} — setup, observability and the unanswered
    messages for inbound Telegram."""
    telegram_app = typer.Typer(help="Inbound Telegram: find your chat id, check the poller, list unanswered messages.")
    app.add_typer(telegram_app, name="telegram")

    @telegram_app.command("find-chat-id")
    def cli_telegram_find_chat_id() -> None:
        """List the chats that have messaged the bot: private chats (sender's first name) and groups (title).

        Reads only the bot token (the chat id may not exist yet). Polls with offset 0, so it
        never confirms an update: the inbound trigger, or a later run, still sees every message.
        """
        from scout.errors import ConfigError
        from scout.scripts.notify_telegram import _read_secret
        from scout.telegram_inbound import bot

        try:
            token = _read_secret("telegram-bot-token")
            updates = bot.get_updates(token=token, offset=0, http_post=bot.default_http_post)
        except (ConfigError, bot.TelegramApiError) as e:
            typer.echo(f"scoutctl telegram find-chat-id: {e}", err=True)
            raise typer.Exit(code=1) from e

        found: dict[int, str] = {}
        for update in updates:
            message = update.get("message")
            if not isinstance(message, dict):
                continue
            chat = message.get("chat")
            if not isinstance(chat, dict) or type(chat.get("id")) is not int:
                continue
            if chat.get("type") == "private":
                sender = message.get("from") or {}
                label = str(sender.get("first_name") or chat.get("first_name") or "?")
            elif chat.get("type") in ("group", "supergroup"):
                label = f"{chat.get('title') or '?'}\tgroup (outbound only)"
            else:
                continue
            found.setdefault(chat["id"], label)
        if not found:
            typer.echo(
                "No chats found. Send your bot a message (any text), or add it to a group and post there, "
                "then run this again. If you already did, the inbound trigger may have consumed the updates: "
                "check `scoutctl telegram inbound-status`, or read telegram-chat-id from your own records."
            )
            return
        for chat_id, label in found.items():
            typer.echo(f"{chat_id}\t{label}")

    @telegram_app.command("inbound-status")
    def cli_telegram_inbound_status(
        as_json: bool = typer.Option(False, "--json", help="Emit JSON instead of text."),
    ) -> None:
        """Show the inbound ledger counts and the poller's last poll and last error."""
        import json as _json

        from scout import paths as _paths
        from scout.telegram_inbound.ledger import Ledger

        ledger = Ledger(_paths.data_dir())
        counts = ledger.counts()
        state = ledger.get_poll_state()
        last_poll_at = state.get("last_poll_at")
        last_error = state.get("last_error")
        if as_json:
            typer.echo(_json.dumps({"counts": counts, "last_poll_at": last_poll_at, "last_error": last_error}))
            return
        typer.echo("messages: " + ", ".join(f"{k}={v}" for k, v in counts.items()))
        typer.echo(f"last poll: {last_poll_at or 'never'}")
        typer.echo(f"last error: {last_error or 'none'}")

    @telegram_app.command("pending")
    def cli_telegram_pending(
        as_json: bool = typer.Option(False, "--json", help="Emit JSON instead of text."),
        ids: str | None = typer.Option(
            None, "--ids", help="Comma-separated message ids: only these, and only those still unanswered."
        ),
        exclude_in_flight: bool = typer.Option(
            False,
            "--exclude-in-flight",
            help="Leave out messages a respond run was given within the dispatch timeout (a scheduled run's drain).",
        ),
    ) -> None:
        """Print the owner's unanswered Telegram messages (pending, dispatched, failed), oldest first.

        The only place a run reads their text: the inbound ledger, which only trusted code writes.
        Read-only: it never writes, locks or quarantines the ledger.
        """
        import json as _json

        from scout import paths as _paths
        from scout.telegram_inbound.ledger import Ledger

        wanted: set[int] | None = None
        if ids is not None:
            parts = [p.strip() for p in ids.split(",") if p.strip()]
            if not all(p.isascii() and p.isdigit() and int(p) > 0 for p in parts):
                typer.echo("scoutctl telegram pending: --ids takes comma-separated message ids", err=True)
                raise typer.Exit(code=1)
            wanted = {int(p) for p in parts}
        try:
            rows = Ledger(_paths.data_dir()).unanswered(exclude_in_flight=exclude_in_flight)
        except (OSError, ValueError) as e:  # ValueError: a ledger file that isn't UTF-8
            typer.echo(f"scoutctl telegram pending: couldn't read the inbound ledger ({e})", err=True)
            raise typer.Exit(code=1) from e
        keys = ("message_id", "date", "text", "reply_to_text", "forwarded", "kind", "state", "attempt")
        out = [{k: getattr(m, k) for k in keys} for m in rows if wanted is None or m.message_id in wanted]
        if as_json:
            typer.echo(_json.dumps({"messages": out}, ensure_ascii=False))
            return
        for m in out:
            typer.echo(f"{m['message_id']}\t{m['state']}\t{_json.dumps(m['text'], ensure_ascii=False)}")


_register_telegram()


health_app = typer.Typer(
    help="Run health: are scheduled runs happening and succeeding?",
    invoke_without_command=True,
)


def _register_health() -> None:
    """scoutctl health [--json] — run-health report; exits 0 green / 1 yellow / 2 red."""
    app.add_typer(health_app, name="health")

    @health_app.callback()
    def cli_health(
        ctx: typer.Context,
        json_out: bool = typer.Option(False, "--json", help="Emit the report as JSON."),
    ) -> None:
        if ctx.invoked_subcommand is not None:
            return
        import json as _json

        from scout import health as _health
        from scout import paths as _paths

        vault = _paths.data_dir()
        if not vault.is_dir():
            error = f"vault directory missing: {vault}"
            typer.echo(f"run health: unknown — {error}", err=True)
            if json_out:
                typer.echo(_json.dumps({"severity": "unknown", "error": error}))
            raise typer.Exit(code=2)
        report = _health.evaluate(vault)
        if json_out:
            typer.echo(_json.dumps(report.to_dict()))
        else:
            typer.echo(f"run health: {report.severity}")
            for f in report.findings:
                typer.echo(f"{f.severity}  {f.id}: {f.summary}")
                if f.detail:
                    typer.echo(f"    error: {f.detail}")
                typer.echo(f"    fix: {f.fix}")
                if f.log:
                    typer.echo(f"    log: {f.log}")
        raise typer.Exit(code=report.exit_code)

    @health_app.command("notify")
    def cli_health_notify(
        quiet: bool = typer.Option(False, "--quiet", help="Print nothing when there is no push."),
    ) -> None:
        """Push newly red / overdue / recovered run-health changes; always exits 0."""
        from scout import health_notify as _hn
        from scout import paths as _paths

        try:
            vault = _paths.data_dir()
        except Exception as e:  # noqa: BLE001 - pushes are best-effort; this command always exits 0
            typer.echo(f"health notify: cannot resolve the vault ({type(e).__name__}); nothing pushed", err=True)
            return
        sent = _hn.notify(vault)
        for push, results in sent:
            ok = ",".join(r["channel"] for r in results if r.get("ok")) or "none"
            typer.echo(f"pushed {push.kind} {','.join(push.finding_ids) or push.finding_id}: {ok}")
        if not sent and not quiet:
            typer.echo("nothing to push")

    @health_app.command("resolve-prompt")
    def cli_health_resolve_prompt(
        kind: str = typer.Argument(..., help="finding, connector or run."),
        key: str = typer.Argument(..., help="A finding id, a connector_key, or a run log's file name."),
        json_out: bool = typer.Option(False, "--json", help="Emit the versioned JSON document the app reads."),
    ) -> None:
        """Print an investigation prompt for one alert ("Resolve with Claude"). Read-only; exit 2 on a bad key."""
        import json as _json

        from scout import paths as _paths
        from scout import resolve_prompt as _rp

        def fail(error: str) -> NoReturn:
            typer.echo(f"resolve-prompt: {error}", err=True)
            if json_out:
                typer.echo(_json.dumps({"schema_version": _rp.SCHEMA_VERSION, "error": error}))
            raise typer.Exit(code=2)

        vault = _paths.data_dir()
        if not vault.is_dir():
            fail(f"vault directory missing: {vault}")
        try:
            prompt = _rp.build(vault, kind, key)
        except _rp.ResolveError as e:
            fail(str(e))
        typer.echo(_json.dumps(prompt.to_dict()) if json_out else prompt.prompt)


_register_health()


def _register_runs() -> None:
    """scoutctl runs [--json] [--since 7d] [--limit N] — the run ledger plus run health, for the app."""

    @app.command("runs")
    def cli_runs(
        json_out: bool = typer.Option(False, "--json", help="Emit the versioned JSON document the app reads."),
        since: str = typer.Option("7d", "--since", help="How far back: 7d, 48h, 90m, or an ISO time."),
        limit: int = typer.Option(200, "--limit", min=1, max=2000, help="At most this many runs, newest first."),
    ) -> None:
        """Recent scheduled runs (outcome, skip reason, sandbox, integrity) and run-health findings.

        Read-only. Exits 0 whatever the runs' health is (use `scoutctl health` for an exit code);
        2 on a bad --since or a missing vault.
        """
        import json as _json
        from datetime import UTC
        from datetime import datetime as _dt

        from scout import paths as _paths
        from scout import run_ledger as _rl

        now = _dt.now(UTC)
        try:
            cutoff = _rl.parse_since(since, now=now)
        except ValueError as e:
            typer.echo(f"scoutctl runs: {e}", err=True)
            raise typer.Exit(code=2) from None
        vault = _paths.data_dir()
        if not vault.is_dir():
            error = f"vault directory missing: {vault}"
            typer.echo(f"scoutctl runs: {error}", err=True)
            if json_out:
                typer.echo(_json.dumps({"schema_version": _rl.SCHEMA_VERSION, "error": error}))
            raise typer.Exit(code=2)
        doc = _rl.ledger_report(vault, now=now, since=cutoff, limit=limit)
        if json_out:
            typer.echo(_json.dumps(doc))
            return
        typer.echo(f"run health: {doc['health']['severity']}")
        for run in doc["runs"]:
            why = run["failure_class"] if run["outcome"] != "ok" else ""
            extra = " ".join(
                f"{k}={run[k]}" for k in ("sandbox", "integrity") if run[k] and run[k] not in ("enforced", "clean")
            )
            typer.echo(f"{run['finished_at']}  {run['slot']:<24} {run['outcome']:<16} {why} {extra}".rstrip())
        if doc["truncated"]:
            typer.echo(f"(showing the newest {limit}; use --limit for more)")


_register_runs()


def _register_auth() -> None:
    """scoutctl auth {setup-token,status,clear} — the long-lived token scheduled runs use (#267)."""
    auth_app = typer.Typer(help="How scheduled runs sign in to Claude (long-lived token or your login).")
    app.add_typer(auth_app, name="auth")

    @auth_app.command("setup-token")
    def cli_auth_setup_token(
        from_stdin: bool = typer.Option(
            False, "--stdin", help="Read a token made elsewhere from stdin instead of running `claude setup-token`."
        ),
        claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI. Default: auto-detect."),
        yes: bool = typer.Option(
            False, "--yes", "-y", help="Don't ask before switching (runs then lose the claude.ai connectors)."
        ),
        timeout: float = typer.Option(
            1800.0,
            "--timeout",
            min=1.0,
            max=86400.0,
            help="Seconds to wait in all for the sign-in and the paste (or the --stdin pipe) before stopping "
            "(at most a day).",
        ),
    ) -> None:
        """Create a long-lived token with `claude setup-token` and store it for scheduled runs.

        Runs that sign in with it get none of your claude.ai connectors (Granola, Slack, Gmail…):
        Claude Code loads those only for your interactive login. It asks before switching. It stops,
        storing nothing, after --timeout seconds (30 minutes by default) or when the process that
        started it goes away.
        """
        import math as _math
        import sys as _sys

        from scout import claude_auth as _ca
        from scout import claude_sign_in as _si

        if not _math.isfinite(timeout):  # nan passes the range check: every comparison with it is false
            raise typer.BadParameter("must be a number of seconds", param_hint="'--timeout'")
        store = _ca.default_store()
        # The same lock as `auth sign-in` and `auth clear`, so the last store can't silently win.
        with _si.sign_in_lock(_si.lock_path(store)) as refusal:
            if refusal is not None:
                typer.echo(refusal.message)
                raise typer.Exit(code=2)
            if from_stdin:
                code = _ca.store_piped(store, _sys.stdin.read, say=typer.echo, timeout=timeout)
            else:
                from scout.scripts.bootstrap import resolve_claude_bin

                code = _ca.setup_token(
                    store,
                    claude_bin=resolve_claude_bin(claude_bin),
                    interactive=_ca._has_terminal(),
                    run=_ca._run_inherited,
                    read_secret=_ca._read_secret,
                    say=typer.echo,
                    confirm=None if yes else (lambda q: typer.confirm(q, default=False)),
                    timeout=timeout,
                )
        raise typer.Exit(code=code)

    @auth_app.command("status")
    def cli_auth_status(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
        claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI. Default: auto-detect."),
    ) -> None:
        """Which sign-in scheduled runs use, when the token expires and when the Claude login ends. Exits 1 on a
        problem with the token."""
        import dataclasses as _dc
        import json as _json
        import os as _os

        from scout import claude_auth as _ca
        from scout import claude_login as _cl
        from scout import claude_sign_in as _si

        # A scheduled run (health tells one to run this) gets no login read: it would read the run's own login,
        # start `claude` and `ps` on every call, and its answer must never reach the owner's record.
        login = None
        if not _ca._not_the_owner():
            login = _cl.read_login_state(_si.claude_bin_or_default(claude_bin))
            _ca.record_login_state(login, source="auth-status", owner_checked=True)
        st = _dc.replace(_ca.status(), login=login)
        if json_out:
            typer.echo(_json.dumps(st.to_dict()))
        else:
            typer.echo(st.describe())
            if st.mode == "token":
                typer.echo(f"note: {_ca.CONNECTORS_NOTE}")
            expiry = st.expiry_text()
            if st.expiring and expiry:
                typer.echo(f"The token {expiry}; renew it: {_ca.SETUP_COMMAND}")
            for problem in st.problems:
                typer.echo(f"problem: {problem}")
            if _os.environ.get(_ca.ENV_VAR):
                typer.echo(
                    f"note: {_ca.ENV_VAR} is set in this shell; a runner that inherits it uses it "
                    "instead of the stored token."
                )
        raise typer.Exit(code=1 if st.problems or st.expiring else 0)

    @auth_app.command("clear")
    def cli_auth_clear(json_out: bool = typer.Option(False, "--json", help="Emit JSON.")) -> None:
        """Remove the stored token; scheduled runs go back to your interactive Claude login."""
        import json as _json

        from scout import claude_auth as _ca
        from scout import claude_sign_in as _si

        store = _ca.default_store()
        with _si.sign_in_lock(_si.lock_path(store)) as refusal:
            if refusal is not None:
                busy = refusal.reason == "busy"
                message = _si.CLEAR_BUSY_MESSAGE if busy else refusal.message
                if json_out:
                    doc = _si.clear_document(False, _ca.status(store), error=message, busy=busy, lock_failed=not busy)
                    typer.echo(_json.dumps(doc))
                else:
                    typer.echo(message)
                raise typer.Exit(code=2)
            try:
                removed = store.delete()
            except OSError as e:
                if json_out:
                    typer.echo(_json.dumps(_si.clear_document(False, _ca.status(store), error=str(e))))
                else:
                    typer.echo(f"Nothing removed: {e}")
                raise typer.Exit(code=2) from None
            # The token is gone, so scheduled runs use the login whatever happens to its record next.
            leftover: str | None = None
            try:
                store.meta_path.unlink()
            except FileNotFoundError:
                pass
            except OSError as e:
                leftover = f"The token was removed, but its record at {store.meta_path} couldn't be: {e.strerror or e}"
        if json_out:
            typer.echo(_json.dumps(_si.clear_document(removed, _ca.status(store), error=leftover)))
        elif leftover:
            typer.echo(leftover)
        elif removed:
            typer.echo(f"Removed the token at {store.location}. Scheduled runs use your interactive Claude login.")
        else:
            typer.echo("No stored token; scheduled runs already use your interactive Claude login.")

    @auth_app.command("sign-in")
    def cli_auth_sign_in(
        json_out: bool = typer.Option(False, "--json", help="Emit progress and the result as JSON lines."),
        claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI. Default: auto-detect."),
    ) -> None:
        """Sign scheduled runs in to Claude in one step, with no token to copy (#894).

        Runs `claude setup-token` on a terminal Scout owns, so it opens your browser; reads the
        token it makes; checks it with one headless call; and only then stores it, so a failed
        attempt changes nothing. If the sign-in page shows a code, type it on stdin. The token is
        never printed. Exit: 0 signed in, 1 not signed in (see the reason), 2 couldn't start.
        """
        import json as _json
        import sys as _sys

        from scout import claude_auth as _ca
        from scout import claude_sign_in as _si

        _engine_owner_only("sign scheduled runs in to Claude")

        def emit(payload: dict) -> None:
            if json_out:
                typer.echo(_json.dumps(payload))
            _sys.stdout.flush()

        def on_event(ev: _si.SignInEvent) -> None:
            if json_out:
                emit(ev.to_dict())
            elif ev.kind == "waiting_for_browser" and ev.url:
                typer.echo(f"If your browser didn't open, sign in here: {ev.url}")
            elif ev.kind == "code_prompt":
                typer.echo("If the page shows a code, type it here and press Return.")
            elif ev.kind == "verifying":
                typer.echo("Checking the new sign-in with one short Claude call…")

        if not json_out:  # the app shows the same warning in its sheet before it starts this
            typer.echo(_ca.CONNECTORS_WARNING)
        code_fd: int | None = None
        try:
            if not _sys.stdin.isatty():
                code_fd = _sys.stdin.fileno()
        except (OSError, ValueError):
            code_fd = None
        store = _ca.default_store()
        # The lock keeps a second sign-in (the app has two places that start one) or an `auth clear`
        # from racing this one: without it the last store would win.
        with _si.sign_in_lock(_si.lock_path(store)) as refusal, _si.no_core_dumps(), _si.cancel_on_signals():
            try:
                if refusal is not None:
                    result = _si.refused_result(store, refusal)
                else:
                    result = _si.sign_in(
                        store, claude_bin=_si.claude_bin_or_default(claude_bin), on_event=on_event, code_fd=code_fd
                    )
            except _si.Cancelled:  # stopped before the sign-in began: nothing was touched
                result = _si.SignInResult(
                    False, "cancelled", "The sign-in was cancelled; nothing changed.", _ca.status(store)
                )
            # Still inside cancel_on_signals: a stop signal now is ignored, so the done line is whole.
            if json_out:
                emit(result.to_dict())
            else:
                typer.echo(result.message)
                if result.ok:
                    typer.echo(result.status.describe())
                    if result.verify is not None and result.verify.connectors is not None:
                        typer.echo(result.verify.connectors.describe())
        raise typer.Exit(code=0 if result.ok else 2 if result.reason == "no_claude" else 1)

    @auth_app.command("login")
    def cli_auth_login(
        json_out: bool = typer.Option(False, "--json", help="Emit progress and the result as JSON lines."),
        claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI. Default: auto-detect."),
    ) -> None:
        """Sign in to Claude again: renew the interactive login scheduled runs use, in your browser.

        Runs `claude auth login` on a terminal Scout owns, so it opens your browser, then reads the
        login back to confirm it. The stored long-lived token, if any, is left alone. If the sign-in
        page shows a code, type it on stdin. Exit: 0 signed in, 1 not (see the reason), 2 couldn't start.
        """
        import json as _json
        import sys as _sys

        from scout import claude_auth as _ca
        from scout import claude_login as _cl
        from scout import claude_sign_in as _si

        _engine_owner_only("sign in to Claude again")
        try:
            interactive = _sys.stdin.isatty()
        except (OSError, ValueError):
            interactive = False
        if not json_out and not interactive:
            typer.echo("scoutctl auth login needs a terminal or --json (the Scout app uses --json).")
            raise typer.Exit(code=2)

        def emit(payload: dict) -> None:
            if json_out:
                typer.echo(_json.dumps(payload))
            _sys.stdout.flush()

        def on_event(ev: _si.SignInEvent) -> None:
            if json_out:
                emit(ev.to_dict())
            elif ev.kind == "waiting_for_browser" and ev.url:
                typer.echo(f"If your browser didn't open, sign in here: {ev.url}")
            elif ev.kind == "code_prompt":
                typer.echo("If the page shows a code, type it here and press Return.")
            elif ev.kind == "verifying":
                typer.echo("Checking the Claude login…")

        code_fd: int | None = None
        if not interactive:  # the app types a code the sign-in page showed on stdin
            try:
                code_fd = _sys.stdin.fileno()
            except (OSError, ValueError):
                code_fd = None
        store = _ca.default_store()
        # The same lock as `auth sign-in` and `auth clear`: one sign-in at a time.
        with _si.sign_in_lock(_si.lock_path(store)) as refusal, _si.no_core_dumps(), _si.cancel_on_signals():
            try:
                if refusal is not None:
                    result = _cl.refused_login(store, refusal)
                else:
                    result = _cl.log_in(
                        store, claude_bin=_si.claude_bin_or_default(claude_bin), on_event=on_event, code_fd=code_fd
                    )
            except _si.Cancelled:  # stopped before the sign-in began: nothing ran
                result = _cl.LoginResult(False, "cancelled", "The sign-in was cancelled.", None, _ca.status(store))
            # Still inside cancel_on_signals: a stop signal now is ignored, so the done line is whole.
            if json_out:
                emit(result.to_dict())
            else:
                typer.echo(result.message)
        raise typer.Exit(code=0 if result.ok else 2 if result.reason == "no_claude" else 1)

    @auth_app.command("verify")
    def cli_auth_verify(
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
        claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI. Default: auto-detect."),
    ) -> None:
        """Make one headless Claude call the way scheduled runs sign in. Exits 1 when it fails.

        With a stored token the call uses it; without one it uses your interactive Claude login.
        For a token it also says whether that sign-in loads your claude.ai connectors (it doesn't:
        Claude Code loads them only for the login), counted from the same call.
        """
        import json as _json

        from scout import claude_auth as _ca
        from scout import claude_sign_in as _si

        store = _ca.default_store()
        st = _ca.status(store)
        token: str | None = None
        result: _si.VerifyResult | None = None
        if st.mode == "token":
            try:
                token = store.read()
            except OSError as e:
                result = _si.VerifyResult(False, "failed", f"Couldn't read the stored token: {e.strerror or e}")
            if token is None and result is None:
                result = _si.VerifyResult(False, "failed", "The stored token is empty.")
        if result is None:
            result = _si.verify_token(token, claude_bin=_si.claude_bin_or_default(claude_bin))
        if json_out:
            typer.echo(_json.dumps(_si.verify_document(st, result)))
        else:
            typer.echo(("OK: " if result.ok else "Failed: ") + result.message)
            if result.connectors is not None:
                typer.echo(result.connectors.describe())
            elif result.ok and st.mode == "login":
                typer.echo(
                    "claude.ai connectors: not counted (the check of your Claude login runs with no MCP servers)."
                )
        raise typer.Exit(code=0 if result.ok else 1)


_register_auth()


def _register_auth_refresh_login() -> None:
    """scoutctl auth refresh-login — refresh the interactive login before a scheduled run.

    Registered on its own, after the `auth` group, so the group's other commands can change
    without touching it.
    """
    auth_app = next((g.typer_instance for g in app.registered_groups if g.name == "auth"), None)
    assert auth_app is not None, "the auth group is registered first"

    @auth_app.command("refresh-login")
    def cli_auth_refresh_login(
        timeout: float = typer.Option(60.0, "--timeout", min=1.0, help="Seconds before the call is stopped."),
        claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI. Default: auto-detect."),
        json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
    ) -> None:
        """Make one minimal Claude call with your login, so a scheduled run starts with a fresh one.

        claude-with-retry.sh runs it outside the write sandbox before a run that uses your
        interactive login (SCOUT_PRERUN_REFRESH=0 turns that off). Exits 0 when Claude answered,
        1 when the call failed, 3 when it timed out, 4 when skipped (a token is in use), 5 when
        Claude rejected the login (it's gone or expired: sign in again). Never
        prints a credential or the CLI's output.
        """
        import json as _json

        from scout import claude_sign_in as _si
        from scout import run_login_refresh as _rlr

        result = _rlr.refresh_login(claude_bin=_si.claude_bin_or_default(claude_bin), timeout=timeout)
        typer.echo(_json.dumps(result.to_dict()) if json_out else _rlr.describe(result))
        raise typer.Exit(code=result.exit_code)

    @auth_app.command("keep-login", hidden=True)
    def cli_auth_keep_login(
        parent: int = typer.Option(..., "--parent", min=2, help="Stop when this process (the wrapper) is gone."),
        claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI. Default: auto-detect."),
        every: float = typer.Option(180.0, "--every", min=0.1, help="Seconds between two checks."),
    ) -> None:
        """Keep your login fresh while a sandboxed run is going, without a model call (#893).

        claude-with-retry.sh starts it outside the write sandbox and stops it when the run ends
        (SCOUT_PRERUN_REFRESH=0 turns it off). It prints a line only when a check fails.
        """
        from scout import claude_sign_in as _si
        from scout import run_login_keep as _keep

        _keep.keep_login(claude_bin=_si.claude_bin_or_default(claude_bin), parent=parent, every=every)


_register_auth_refresh_login()


def _resolve_claude_bin_or_warn(explicit: str, resolve: Callable[[str], str]) -> str:
    """Resolve ``--claude-bin`` once so the value persisted in scout-config.yaml
    is the concrete path the runners were rendered with; warn when it is not
    executable (every scheduled run would fail to launch Claude)."""
    import os as _os

    resolved = resolve(explicit)
    if not _os.access(resolved, _os.X_OK):
        typer.echo(
            f"  warning: claude CLI not executable at {resolved} — scheduled runs will fail until "
            "Claude Code is installed there (or re-run with --claude-bin <path>).",
            err=True,
        )
    return resolved


def _register_bootstrap() -> None:
    bootstrap_app = typer.Typer(help="Bootstrap pipeline (install/upgrade/doctor).")
    app.add_typer(bootstrap_app, name="bootstrap")

    _TEXT_VERB = {"install": "installed", "upgrade": "upgraded", "migrate-legacy": "migrated"}

    _MANAGED_BY_HELP = (
        "Who owns this engine install: scout-app | install.sh | claude-code | dev | unknown "
        "(recorded in the engine pointer). Default `preserve`: keep the existing pointer's value "
        "when it describes this engine's interpreter, else unknown."
    )

    # Two caps that read alike (#229): this one is per session; the daily
    # budget the budget check gates on is `scoutctl budget set --daily-usd`.
    _MAX_BUDGET_HELP = (
        "USD cap for ONE scheduled session (claude --max-budget-usd). Not the daily budget: "
        "set that with `scoutctl budget set --daily-usd`."
    )

    # Deprecated (spec 2026-11-13 §8.9): bootstrap never starts Claude, so the flag did nothing. Still
    # accepted, hidden, so a script that passes it keeps working.
    _SKIP_CLAUDE_HELP = "Deprecated and ignored: bootstrap never starts Claude."

    # One help string per option repeated across the bootstrap commands, so
    # the four --help texts cannot drift apart (#1129). The connector-input
    # wording matches setup_wizard._INPUTS, which asks for the same values.
    _INSTANCE_NAME_HELP = "Name for this Scout instance (recorded in scout-config.yaml)."
    _USER_NAME_HELP = "Your name (recorded in scout-config.yaml)."
    _USER_EMAIL_HELP = "Your email address (recorded in scout-config.yaml)."
    _PLATFORM_HELP = "Platform to install for: macos | linux | auto (this computer's)."
    _NO_JOBS_HELP = "Skip installing the scheduled jobs (launchd/cron)."
    _USER_SLACK_ID_HELP = "Your Slack member ID (Slack → your profile → ⋮ → Copy member ID)."
    _GITHUB_USERNAME_HELP = "Your GitHub username."
    _GITHUB_REPOS_HELP = "GitHub repos to watch (owner/repo, comma-separated)."

    def _warn_skip_claude(skip_claude: bool) -> None:
        if skip_claude:
            typer.echo("note: --skip-claude is deprecated and does nothing (bootstrap never starts Claude)", err=True)

    def _resolve_managed_by(value: str) -> str:
        """`preserve` → the concrete manager (engine_pointer.resolve_managed_by);
        an explicit value outside MANAGED_BY_VALUES is a usage error (exit 2)."""
        from scout.scripts.engine_pointer import resolve_managed_by

        try:
            return resolve_managed_by(value, home=Path.home())
        except ValueError as e:
            raise typer.BadParameter(str(e), param_hint="'--managed-by'") from e

    def _emit(payload: dict, *, json_out: bool) -> None:
        """One printer for every bootstrap subcommand: JSON on stdout, or the
        human lines. Warnings/errors go to stderr in text mode so a caller that
        captures stdout still gets a clean report.

        Text-mode first line keeps the pre-E3 verbs (installed/upgraded/
        migrated) so commands/scout-update.md and
        tests/unit/test_cli_surface.py keep parsing/asserting the same lines.
        migrate-legacy also keeps its pre-E3 quirks — a "snapshots recorded"
        line, and backups on stdout rather than stderr — for the same reason.
        A dry run says what it *would* do and why; a refusal names the vault,
        the error and (when it adds something) the detected reason.
        """
        import json as _json

        if json_out:
            typer.echo(_json.dumps(payload, indent=2, sort_keys=True))
            return
        reason = payload.get("reason") or ""
        if payload.get("error"):
            typer.echo(f"{payload['action']}: {payload['vault']} — {payload['error']}", err=True)
            if reason and reason != payload["error"]:
                typer.echo(f"  reason: {reason}", err=True)
            return
        action = payload["action"]
        if payload.get("dry_run"):
            verb = "refuse" if action == "refused" else action
            typer.echo(f"would {verb}: {payload['vault']} ({reason})")
            return
        typer.echo(f"{_TEXT_VERB.get(action, action)}: {payload['vault']}")
        if action == "migrate-legacy":
            typer.echo(f"snapshots recorded: {', '.join(payload.get('snapshots_recorded') or []) or 'none'}")
        for c in payload.get("conflicts", []):
            typer.echo(f"  conflict (sidecar): {c}", err=True)
        for sk in payload.get("skipped", []):
            live_name = sk.removesuffix(".proposed-merge")
            typer.echo(f"  skipped (sidecar pending): {sk} — {live_name} left as is until it is resolved", err=True)
        for held in payload.get("conflict_markers", []):
            typer.echo(
                f"  held (conflict markers): {held} — left as is; it still has <<<<<<< / >>>>>>> lines from an "
                f"unfinished merge. Remove them (then `scoutctl bootstrap resolve {held}` if a sidecar was behind it)",
                err=True,
            )
        for name in payload.get("installed", []):
            typer.echo(f"  installed (was missing): {name} — written from this release's assembly", err=True)
        # migrate-legacy prints these on stdout (its pre-E3 quirk), upgrade on stderr.
        to_err = action != "migrate-legacy"
        edits = payload.get("vault_edits") or []
        named = {p for e in edits for p in e["parked"]}
        for e in edits:
            typer.echo(f"  vault edit {e['outcome']}: {e['path']} — {e['message']}", err=to_err)
        for b in payload.get("backups", []):
            if b not in named:
                typer.echo(f"  backup: {b}", err=to_err)
        doctor = payload.get("doctor")
        if doctor:
            typer.echo(f"doctor: {doctor['severity']}")
            for w in doctor["warnings"]:
                typer.echo(f"  warning: {w}", err=True)
            for e in doctor["errors"]:
                typer.echo(f"  error: {e}", err=True)

    def _config_from_existing_vault(vault: Path, *, skip_jobs: bool, managed_by: str):
        """BootstrapConfig for an existing vault, read back from scout-config.yaml
        (shared with the custom-connector commands via bootstrap.config_from_vault)."""
        import yaml as _yaml

        from scout import __version__
        from scout.scripts.bootstrap import config_from_vault

        try:
            return config_from_vault(
                vault,
                plugin_root=Path(__file__).parent.parent.parent,
                plugin_version=__version__,
                skip_jobs=skip_jobs,
                managed_by=managed_by,
            )
        except (_yaml.YAMLError, UnicodeDecodeError, ValueError) as e:
            raise ConfigError(f"scout-config.yaml is malformed: {e}") from e

    @bootstrap_app.command("install")
    def cli_bootstrap_install(
        instance_name: str = typer.Option("Scout", "--instance-name", help=_INSTANCE_NAME_HELP),
        user_name: str = typer.Option(..., "--user-name", help=_USER_NAME_HELP),
        user_email: str = typer.Option(..., "--user-email", help=_USER_EMAIL_HELP),
        timezone: str = typer.Option(
            "", "--timezone", help="IANA zone override. Default: follow the computer's own timezone."
        ),
        platform: str = typer.Option("auto", "--platform", help=_PLATFORM_HELP),
        skip_jobs: bool = typer.Option(False, "--no-jobs", help=_NO_JOBS_HELP),
        skip_claude: bool = typer.Option(False, "--skip-claude", hidden=True, help=_SKIP_CLAUDE_HELP),
        connectors: str = typer.Option("", "--connectors", help="Comma-separated enabled connector names"),
        # Per-connector inputs collected by setup. Mirroring the
        # migrate-legacy flags keeps the two entrypoints symmetric and
        # ensures cat-1b runners get rendered with the user's real
        # claude_bin / Slack ID / etc. instead of falling back to the
        # template defaults (which is what triggered the "regen ships
        # placeholders" bug).
        user_slack_id: str = typer.Option("", "--user-slack-id", help=_USER_SLACK_ID_HELP),
        github_username: str = typer.Option("", "--github-username", help=_GITHUB_USERNAME_HELP),
        github_repos: str = typer.Option("", "--github-repos", help=_GITHUB_REPOS_HELP),
        claude_bin: str = typer.Option(
            "", "--claude-bin", help="Path to the claude CLI. Default: auto-detect (PATH, ~/.local/bin, Homebrew)."
        ),
        max_budget: str = typer.Option("5.00", "--max-budget", help=_MAX_BUDGET_HELP),
        auto_update: bool | None = typer.Option(
            None,
            "--auto-update/--no-auto-update",
            help="Record the auto-update preference (auto_update.enabled) in scout-config.yaml.",
        ),
        managed_by: str = typer.Option("preserve", "--managed-by", help=_MANAGED_BY_HELP),
        json_out: bool = typer.Option(False, "--json", help="Emit the BootstrapResult JSON (consumed by Scout.app)."),
    ) -> None:
        """Install Scout into the user's vault directory."""
        _warn_skip_claude(skip_claude)
        from scout import __version__
        from scout import paths as _paths
        from scout.scripts.bootstrap import BootstrapConfig, host_platform, install, resolve_claude_bin
        from scout.scripts.bootstrap_auto import AutoAction, result_dict

        managed_by = _resolve_managed_by(managed_by)
        vault = _paths.data_dir()
        claude_bin = _resolve_claude_bin_or_warn(claude_bin, resolve_claude_bin)
        cfg = BootstrapConfig(
            vault=vault,
            plugin_root=Path(__file__).parent.parent.parent,
            instance_name=instance_name,
            instance_name_lower=instance_name.lower().replace(" ", "-"),
            user_name=user_name,
            user_email=user_email,
            timezone=timezone,
            platform=host_platform("macos") if platform == "auto" else platform,
            plugin_version=__version__,
            enabled_connectors=set(c.strip() for c in connectors.split(",") if c.strip()),
            connector_inputs={
                "user_slack_id": user_slack_id,
                "github_username": github_username,
                "github_repos": github_repos,
                "claude_bin": claude_bin,
                "max_budget": max_budget,
            },
            skip_jobs=skip_jobs,
            auto_update=auto_update,
            managed_by=managed_by,
        )
        result = install(cfg)
        _emit(
            result_dict(action=AutoAction.INSTALL, vault=vault, plugin_version=__version__, result=result),
            json_out=json_out,
        )
        raise typer.Exit(code=result.doctor.exit_code)

    @bootstrap_app.command("upgrade")
    def cli_bootstrap_upgrade(
        skip_jobs: bool = typer.Option(False, "--no-jobs", help=_NO_JOBS_HELP),
        skip_claude: bool = typer.Option(False, "--skip-claude", hidden=True, help=_SKIP_CLAUDE_HELP),
        managed_by: str = typer.Option("preserve", "--managed-by", help=_MANAGED_BY_HELP),
        json_out: bool = typer.Option(False, "--json", help="Emit the BootstrapResult JSON (consumed by Scout.app)."),
    ) -> None:
        """Upgrade an existing vault against the current plugin templates."""
        _warn_skip_claude(skip_claude)
        from scout import __version__
        from scout import paths as _paths
        from scout.scripts.bootstrap import upgrade
        from scout.scripts.bootstrap_auto import AutoAction, result_dict

        managed_by = _resolve_managed_by(managed_by)
        vault = _paths.data_dir()
        cfg_path = vault / "scout-config.yaml"
        if not cfg_path.exists():
            msg = f"no vault at {vault} — {_paths.SETUP_HINT}"
            _emit(
                result_dict(action=AutoAction.REFUSED, vault=vault, plugin_version=__version__, result=None, error=msg),
                json_out=json_out,
            )
            raise typer.Exit(code=2)
        try:
            cfg = _config_from_existing_vault(vault, skip_jobs=skip_jobs, managed_by=managed_by)
        except ConfigError as e:
            # Preserve the pre-E3 exit code (10) for a malformed scout-config.yaml —
            # distinct from the "no vault"/"refused" (2) case above.
            typer.echo(str(e), err=True)
            raise typer.Exit(code=ConfigError.exit_code) from e
        result = upgrade(cfg)
        _emit(
            result_dict(action=AutoAction.UPGRADE, vault=vault, plugin_version=__version__, result=result),
            json_out=json_out,
        )
        raise typer.Exit(code=result.doctor.exit_code)

    @bootstrap_app.command("resolve")
    def cli_bootstrap_resolve(
        files: list[str] = typer.Argument(..., help="SKILL.md, DREAMING.md, RESEARCH.md and/or RESPOND.md"),
    ) -> None:
        """Record a brain file's sidecar as resolved.

        Make the live file the version you want first (e.g. move the sidecar into
        place and remove any conflict markers). The plugin assembly behind the
        sidecar becomes the merge base, so the next upgrade merges only later
        plugin changes into your resolution; the sidecar is removed.
        """
        from scout import paths as _paths
        from scout.scripts.bootstrap import resolve_brain_file
        from scout.scripts.brain_merge import BRAIN_KINDS

        kinds = [f.upper().removesuffix(".MD") for f in files]
        unknown = [f for f, k in zip(files, kinds, strict=True) if k not in BRAIN_KINDS]
        if unknown:
            expected = "expected SKILL.md, DREAMING.md, RESEARCH.md or RESPOND.md"
            typer.echo(f"not a brain file: {', '.join(unknown)} ({expected})", err=True)
            raise typer.Exit(code=2)
        vault = _paths.data_dir()
        failed = False
        for kind in kinds:
            try:
                r = resolve_brain_file(vault, kind)
            except (ValueError, FileNotFoundError) as e:
                typer.echo(f"refused: {e}", err=True)
                failed = True
                continue
            if r.recorded_base:
                typer.echo(f"resolved: {r.name} — the next upgrade merges plugin changes into it")
            else:
                typer.echo(f"resolved: {r.name} — sidecar removed; the next upgrade merges it again")
        raise typer.Exit(code=1 if failed else 0)

    @bootstrap_app.command("privacy-migrate")
    def cli_bootstrap_privacy_migrate(
        set_private: list[str] = typer.Option(
            [],
            "--set-private",
            help="Rewrite this note's non-standard visibility: value to `private` (only that line). Repeatable.",
        ),
        local_only: list[str] = typer.Option(
            [],
            "--local-only",
            help="Add this glob (e.g. 'trading/**') to scout-config.yaml → privacy.local_only_add. Repeatable.",
        ),
        decline_local_only: list[str] = typer.Option(
            [],
            "--decline-local-only",
            help="Record the owner's no to this proposal in privacy.local_only_declined, so it isn't asked again. "
            "Repeatable.",
        ),
        accept: bool = typer.Option(
            False,
            "--accept",
            help="Record that the owner has answered every proposal (.scout-state/privacy-migrate.json).",
        ),
        json_out: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Per-note privacy migration (#453). Without options: a read-only report.

        Lists notes whose visibility: value isn't normal/private (they already
        count as private), lines of shared files that link or name a private
        note (file and line only), and trading/brokerage folders and root-level
        files to keep on this computer, plus whether the owner's consent is
        recorded and current. --set-private and --local-only make the changes
        the owner agreed to; --decline-local-only records a no, which only stops
        the question. --accept (on its own) records that the owner has answered
        every proposal, which hosts such as Agnes check before linking the
        vault. All of them refuse a scheduled or autonomous caller (exit 2).
        Exit 1 when a --set-private note was refused or the report for --accept
        failed. A reader other than owner or autonomous (SCOUT_READER=agent:…)
        gets exit 2 and no output.
        """
        import json as _json
        import os as _os

        from scout import paths as _paths
        from scout.kb.privacy import FULL_READERS
        from scout.kb.reader import resolve_reader
        from scout.kb.unaccepted import unaccepted_paths
        from scout.scripts import privacy_migrate as pm

        # The report names private notes' paths: an agent reader gets nothing at all.
        reader = resolve_reader(None, _os.environ)
        if reader not in FULL_READERS:
            raise typer.Exit(2)

        vault = _paths.data_dir()
        if not set_private and not local_only and not decline_local_only and not accept:
            rep = pm.report(vault)
            accepted = pm.acceptance(vault, rep)  # of the whole report, before anything is left out of it
            rep = rep.without(unaccepted_paths(vault, reader))
            if json_out:
                typer.echo(_json.dumps({**rep.to_json(), "accepted": accepted}, indent=2, sort_keys=True))
            else:
                for line in rep.lines():
                    typer.echo(line)
                typer.echo(pm.acceptance_line(accepted))
            raise typer.Exit(0)

        why = pm.headless_reason(_os.environ)
        if why:
            typer.echo(
                f"refused: {why}. Only the owner, in an interactive /scout-update, may change notes, "
                "the privacy overlay or the privacy consent; nothing was changed.",
                err=True,
            )
            raise typer.Exit(2)

        if accept:
            if set_private or local_only or decline_local_only:
                typer.echo("refused: run --accept on its own, after the other changes; nothing was changed.", err=True)
                raise typer.Exit(2)
            try:
                marker = pm.accept(vault)
            except Exception as e:  # the report or the write failed: no marker
                typer.echo(
                    f"refused: the privacy migration report couldn't be computed or recorded "
                    f"({type(e).__name__}); nothing was recorded.",
                    err=True,
                )
                raise typer.Exit(1) from e
            if json_out:
                typer.echo(_json.dumps(marker, indent=2, sort_keys=True))
            else:
                typer.echo(f"accepted: privacy migration consent recorded at {marker['accepted_at']}")
            raise typer.Exit(0)

        outcomes: list[dict[str, str]] = []
        added: list[str] = []
        declined: list[str] = []
        try:
            if decline_local_only:  # first: a path that isn't proposed is refused before anything changes
                declined = pm.decline_local_only(vault, decline_local_only)
            for path in set_private:
                outcome, reason = pm.set_private(vault, path)
                outcomes.append({"path": path, "outcome": outcome, "reason": reason})
            if local_only:
                added = pm.add_local_only(vault, local_only)
        except ValueError as e:
            typer.echo(f"refused: {e}", err=True)
            raise typer.Exit(2) from e
        if json_out:
            changed = {"set_private": outcomes, "local_only_added": added, "local_only_declined": declined}
            typer.echo(_json.dumps(changed, indent=2, sort_keys=True))
        else:
            for o in outcomes:
                tail = f" — {o['reason']}" if o["reason"] else ""
                typer.echo(f"{o['outcome']}: {o['path']}{tail}", err=o["outcome"] == "refused")
            for g in local_only:
                typer.echo(f"{'added' if g.strip() in added else 'already local-only'}: {g.strip()}")
            for g in decline_local_only:
                typer.echo(f"{'declined' if g.strip() in declined else 'already declined'}: {g.strip()}")
        raise typer.Exit(1 if any(o["outcome"] == "refused" for o in outcomes) else 0)

    @bootstrap_app.command("doctor")
    def cli_bootstrap_doctor(
        no_jobs: bool = typer.Option(False, "--no-jobs", help="Skip launchd registration check"),
        json_out: bool = typer.Option(False, "--json", help="Emit {severity, errors, warnings} JSON."),
    ) -> None:
        """Run the read-only health check on the current vault."""
        from scout import paths as _paths
        from scout.scripts.bootstrap_auto import doctor_dict
        from scout.scripts.bootstrap_doctor import run_doctor

        report = run_doctor(vault=_paths.data_dir(), check_jobs=not no_jobs)
        if json_out:
            import json as _json

            typer.echo(_json.dumps(doctor_dict(report)))
            raise typer.Exit(code=report.exit_code)
        typer.echo(f"severity: {report.severity.value}")
        for w in report.warnings:
            typer.echo(f"warning: {w}")
        for n in report.notes:
            typer.echo(f"note: {n}")
        for e in report.errors:
            typer.echo(f"error: {e}", err=True)
        if report.run_health is not None:
            # Never start these with warning:/error:/note: (the app's legacy
            # text parser reads those prefixes).
            typer.echo(f"run health: {report.run_health.severity}")
            for f in report.run_health.findings:
                typer.echo(f"run health {f.severity}: {f.id}: {f.summary}")
        for entry in getattr(report, "warning_triage", None) or []:  # stand-in reports in tests lack it
            if entry.reviewed_at:
                typer.echo(f"reviewed {entry.reviewed_at}: {entry.id}: {entry.summary}")
        raise typer.Exit(code=report.exit_code)

    @bootstrap_app.command("review-warning")
    def cli_bootstrap_review_warning(
        warning: str = typer.Argument(..., help="The warning's id, from `bootstrap doctor --json` warning_triage."),
        fingerprint: str | None = typer.Option(
            None, "--fingerprint", help="The fingerprint shown beside it: the review holds only while it matches."
        ),
        undo: bool = typer.Option(False, "--undo", help="Drop the review, so the warning shows again."),
        json_out: bool = typer.Option(False, "--json", help='Emit {"id", "fingerprint", "reviewed_at"}.'),
    ) -> None:
        """Mark a doctor warning reviewed, or (--undo) not. The owner only, never a run (exit 2).

        A reviewed warning leaves the doctor's warnings and severity until what it is about changes (its
        files, a high-risk file's content, or its text). Kept in ~/.local/state/scout/scout-reviewed-warnings.json,
        which runs can't write.
        """
        import json as _json
        import os

        from scout import doctor_triage
        from scout import paths as _paths
        from scout.scripts.privacy_migrate import headless_reason

        why = headless_reason(os.environ)
        if not why:
            # Whatever its environment says (a run can `env -u SCOUT_MODE`): is a scheduled run the caller?
            from scout.kb import live_run

            src = live_run.commit_source_now(_paths.data_dir())
            if src is not None and src.runs:
                why = f"this command runs inside a scheduled run ({src.mode}, by {src.by})"
        if why:
            typer.echo(f"refused: {why}. Only the owner may mark a warning reviewed; nothing was changed.", err=True)
            raise typer.Exit(2)
        if undo == (fingerprint is not None):
            typer.echo("error: give --fingerprint to mark it reviewed, or --undo", err=True)
            raise typer.Exit(1)
        try:
            record = doctor_triage.set_review(_paths.data_dir(), warning, None if undo else fingerprint)
        except ValueError as e:
            typer.echo(f"error: {e}", err=True)
            raise typer.Exit(1) from e
        except OSError as e:
            typer.echo(f"error: couldn't save the review: {e}", err=True)
            raise typer.Exit(1) from e
        if json_out:
            out = {"id": warning, "fingerprint": None, "reviewed_at": None, **(record or {})}
            typer.echo(_json.dumps(out))
        elif record:
            typer.echo(f"{warning}: reviewed {record['reviewed_at']}")
        else:
            typer.echo(f"{warning}: not reviewed")

    @bootstrap_app.command("migrate-legacy")
    def cli_bootstrap_migrate_legacy(
        user_name: str = typer.Option(..., "--user-name", help=_USER_NAME_HELP),
        user_email: str = typer.Option(..., "--user-email", help=_USER_EMAIL_HELP),
        instance_name: str = typer.Option("Scout", "--instance-name", help=_INSTANCE_NAME_HELP),
        user_slack_id: str = typer.Option("", "--user-slack-id", help=_USER_SLACK_ID_HELP),
        github_username: str = typer.Option("", "--github-username", help=_GITHUB_USERNAME_HELP),
        github_repos: str = typer.Option("", "--github-repos", help=_GITHUB_REPOS_HELP),
        claude_bin: str = typer.Option(
            "", "--claude-bin", help="Path to the claude CLI. Default: auto-detect (PATH, ~/.local/bin, Homebrew)."
        ),
        timezone: str = typer.Option(
            "", "--timezone", help="IANA zone override. Default: follow the computer's own timezone."
        ),
        max_budget: str = typer.Option("5.00", "--max-budget", help=_MAX_BUDGET_HELP),
        platform: str = typer.Option("auto", "--platform", help=_PLATFORM_HELP),
        connectors: str = typer.Option("", "--connectors", help="Comma-separated enabled connector names"),
        skip_jobs: bool = typer.Option(
            True,
            "--no-jobs/--rebootstrap-jobs",
            help="Default --no-jobs: leave launchd/cron untouched; use --rebootstrap-jobs to reinstall them.",
        ),
        managed_by: str = typer.Option("preserve", "--managed-by", help=_MANAGED_BY_HELP),
        json_out: bool = typer.Option(False, "--json", help="Emit the BootstrapResult JSON (consumed by Scout.app)."),
    ) -> None:
        """One-time migration of a Plan-5-era vault to Plan 8 format.

        Required: vault must exist with .scout-state/ but no scout-config.yaml.
        Establishes the Plan 8 baseline (snapshots + scout-config.yaml + cat-1
        regen) without touching live SKILL/DREAMING/RESEARCH content. Legacy
        runners (or any plugin-owned file) that match no release are parked
        under .scout-state/drift/ before the current templates are installed
        (see `scoutctl bootstrap drift`).
        """
        from scout import __version__
        from scout import paths as _paths
        from scout.scripts.bootstrap import BootstrapConfig, host_platform, migrate_legacy, resolve_claude_bin
        from scout.scripts.bootstrap_auto import AutoAction, result_dict

        managed_by = _resolve_managed_by(managed_by)
        vault = _paths.data_dir()
        claude_bin = _resolve_claude_bin_or_warn(claude_bin, resolve_claude_bin)
        cfg = BootstrapConfig(
            vault=vault,
            plugin_root=Path(__file__).parent.parent.parent,
            instance_name=instance_name,
            instance_name_lower=instance_name.lower().replace(" ", "-"),
            user_name=user_name,
            user_email=user_email,
            timezone=timezone,
            platform=host_platform("macos") if platform == "auto" else platform,
            plugin_version=__version__,
            enabled_connectors=set(c.strip() for c in connectors.split(",") if c.strip()),
            connector_inputs={
                "user_slack_id": user_slack_id,
                "github_username": github_username,
                "github_repos": github_repos,
                "claude_bin": claude_bin,
                "max_budget": max_budget,
            },
            skip_jobs=skip_jobs,
            managed_by=managed_by,
        )
        result = migrate_legacy(cfg)
        _emit(
            result_dict(action=AutoAction.MIGRATE_LEGACY, vault=vault, plugin_version=__version__, result=result),
            json_out=json_out,
        )
        raise typer.Exit(code=result.doctor.exit_code)

    # `auto` flags that an UPGRADE reads from scout-config.yaml instead (named
    # in a stderr note when passed). --claude-bin is not here: an explicit
    # path is applied on upgrade, since Scout.app passes a fresh one each time.
    _AUTO_UPGRADE_IGNORED = frozenset(
        {
            "user_name",
            "user_email",
            "instance_name",
            "timezone",
            "platform_",
            "connectors",
            "user_slack_id",
            "github_username",
            "github_repos",
            "max_budget",
        }
    )

    @bootstrap_app.command("auto")
    def cli_bootstrap_auto(
        ctx: typer.Context,
        user_name: str = typer.Option("", "--user-name", help="Required for install / migrate-legacy."),
        user_email: str = typer.Option("", "--user-email", help="Required for install / migrate-legacy."),
        instance_name: str = typer.Option("Scout", "--instance-name", help=_INSTANCE_NAME_HELP),
        timezone: str = typer.Option(
            "", "--timezone", help="IANA zone override. Default: follow the computer's own timezone."
        ),
        platform_: str = typer.Option("auto", "--platform", help="macos | linux | auto (from uname)"),
        connectors: str = typer.Option("", "--connectors", help="Comma-separated enabled connector names"),
        user_slack_id: str = typer.Option("", "--user-slack-id", help=_USER_SLACK_ID_HELP),
        github_username: str = typer.Option("", "--github-username", help=_GITHUB_USERNAME_HELP),
        github_repos: str = typer.Option("", "--github-repos", help=_GITHUB_REPOS_HELP),
        claude_bin: str = typer.Option("auto", "--claude-bin", help="Absolute path, or auto (`command -v claude`)"),
        max_budget: str = typer.Option("5.00", "--max-budget", help=_MAX_BUDGET_HELP),
        skip_jobs: bool = typer.Option(False, "--no-jobs", help=_NO_JOBS_HELP),
        skip_claude: bool = typer.Option(False, "--skip-claude", hidden=True, help=_SKIP_CLAUDE_HELP),
        managed_by: str = typer.Option("preserve", "--managed-by", help=_MANAGED_BY_HELP),
        interactive: bool | None = typer.Option(
            None,
            "--interactive/--no-interactive",
            help="Prompt for missing identity fields. Default: interactive when stdin is a TTY.",
        ),
        yes: bool = typer.Option(False, "--yes", help="Skip the confirmation prompt."),
        dry_run: bool = typer.Option(False, "--dry-run", help="Print the detected action and exit 0."),
        json_out: bool = typer.Option(False, "--json", help="Emit the BootstrapResult JSON (consumed by Scout.app)."),
        auto_update: bool | None = typer.Option(
            None,
            "--auto-update/--no-auto-update",
            help="Record auto_update.enabled in scout-config.yaml. Omit to leave it as it is.",
        ),
    ) -> None:
        """Detect the vault's state and run install, upgrade or migrate-legacy accordingly (#26)."""
        _warn_skip_claude(skip_claude)
        import platform as _platform

        from scout import __version__
        from scout import paths as _paths
        from scout.scripts.bootstrap import BootstrapConfig, resolve_claude_bin
        from scout.scripts.bootstrap_auto import AutoAction, detect, result_dict, run

        managed_by = _resolve_managed_by(managed_by)
        vault = _paths.data_dir()
        if interactive is None:
            interactive = sys.stdin.isatty()
        if platform_ == "auto":
            platform_ = {"Darwin": "macos", "Linux": "linux"}.get(_platform.system(), "")
            if not platform_:
                _emit(
                    result_dict(
                        action=AutoAction.REFUSED,
                        vault=vault,
                        plugin_version=__version__,
                        result=None,
                        error=f"unsupported platform {_platform.system()!r}; pass --platform",
                    ),
                    json_out=json_out,
                )
                raise typer.Exit(code=2)
        explicit_claude_bin = claude_bin != "auto"
        if not explicit_claude_bin:
            # Same discovery order as install / migrate-legacy (#254): PATH,
            # ~/.local/bin (native installer), Homebrew, /usr/local/bin.
            claude_bin = resolve_claude_bin("")

        try:
            plan = detect(vault)
        except OSError as e:
            # An unreadable vault (e.g. TCC-denied ~/Documents/Scout) still
            # answers with the refused payload, never a bare exit 70.
            _emit(
                result_dict(
                    action=AutoAction.REFUSED,
                    vault=vault,
                    plugin_version=__version__,
                    result=None,
                    error=f"cannot inspect {vault}: {e}",
                ),
                json_out=json_out,
            )
            raise typer.Exit(code=2) from e
        needs_identity = plan.action in (AutoAction.INSTALL, AutoAction.MIGRATE_LEGACY)
        if needs_identity and not dry_run:
            if interactive:
                user_name = user_name or typer.prompt("Your name")
                user_email = user_email or typer.prompt("Your email")
            missing = [f for f, v in (("--user-name", user_name), ("--user-email", user_email)) if not v]
            if missing:
                _emit(
                    result_dict(
                        action=AutoAction.REFUSED,
                        vault=vault,
                        plugin_version=__version__,
                        result=None,
                        error=f"{plan.action.value} needs {' and '.join(missing)} (or run interactively)",
                        reason=plan.reason,
                    ),
                    json_out=json_out,
                )
                raise typer.Exit(code=2)

        if plan.action is AutoAction.UPGRADE and (vault / "scout-config.yaml").exists():
            # By the enum member's name: Typer vendors its own Click, so
            # ParameterSource is not importable from a public module.
            ignored = [
                p.opts[0]
                for p in ctx.command.params
                if p.name in _AUTO_UPGRADE_IGNORED
                and getattr(ctx.get_parameter_source(p.name), "name", None) == "COMMANDLINE"
            ]
            if ignored:
                typer.echo(f"note: ignored on upgrade (read from scout-config.yaml): {', '.join(ignored)}", err=True)
            try:
                cfg = _config_from_existing_vault(vault, skip_jobs=skip_jobs, managed_by=managed_by)
            except (ConfigError, OSError) as e:
                _emit(
                    result_dict(
                        action=AutoAction.REFUSED,
                        vault=vault,
                        plugin_version=__version__,
                        result=None,
                        error=str(e),
                        reason=plan.reason,
                    ),
                    json_out=json_out,
                )
                raise typer.Exit(code=2) from e
            if explicit_claude_bin:
                # A moved `claude` must reach the runners (and be persisted by
                # the version stamp); `auto` keeps the vault's recorded path.
                cfg.connector_inputs = {**cfg.connector_inputs, "claude_bin": claude_bin}
        else:
            cfg = BootstrapConfig(
                vault=vault,
                plugin_root=Path(__file__).parent.parent.parent,
                instance_name=instance_name,
                instance_name_lower=instance_name.lower().replace(" ", "-"),
                user_name=user_name,
                user_email=user_email,
                timezone=timezone,
                platform=platform_,
                plugin_version=__version__,
                enabled_connectors=set(c.strip() for c in connectors.split(",") if c.strip()),
                connector_inputs={
                    "user_slack_id": user_slack_id,
                    "github_username": github_username,
                    "github_repos": github_repos,
                    "claude_bin": claude_bin,
                    "max_budget": max_budget,
                },
                skip_jobs=skip_jobs,
                managed_by=managed_by,
            )
        cfg.auto_update = auto_update

        if not dry_run and not yes and interactive and plan.action is not AutoAction.REFUSED:
            if not typer.confirm(f"About to run bootstrap {plan.action.value} on {vault} ({plan.reason}). Proceed?"):
                raise typer.Exit(code=1)

        payload, code = run(cfg, plan=plan, dry_run=dry_run)
        _emit(payload, json_out=json_out)
        raise typer.Exit(code=code)

    @bootstrap_app.command("drift")
    def cli_bootstrap_drift(
        diff: bool = typer.Option(False, "--diff", help="Show each file's diff against the plugin's version."),
        patch: bool = typer.Option(
            False, "--patch", help="Print a git-apply-able patch against the plugin's templates/ for the edited files."
        ),
        json_out: bool = typer.Option(False, "--json", help="Machine-readable report (for notifiers and sessions)."),
        resolve: list[str] = typer.Option(  # noqa: B008
            [], "--resolve", metavar="FILE", help="Settle what an upgrade parked for FILE (vault-relative; repeatable)."
        ),
        drop_update: bool = typer.Option(
            False, "--drop-update", help="With --resolve: keep your version and drop the parked plugin update."
        ),
        vault_opt: str = typer.Option("", "--vault", help="Vault path (default: the resolved Scout data dir)"),
    ) -> None:
        """Vault edits to plugin-owned files, and a way to upstream them.

        Lists every managed file (scripts, hooks, runners, render.py, parser.py)
        that differs from what the plugin last wrote: edited (upgrades keep it),
        conflict (an update is parked; merge by hand, then --resolve), replaced
        (your previous copy is parked). --patch turns the edits into a patch for
        a plugin PR; the plugin repo is public, so review it before you open one.
        """
        import json as _json

        from scout import paths as _paths
        from scout.scripts import vault_drift
        from scout.scripts.bootstrap import _shell_vars, managed_renders
        from scout.scripts.template_backport import backport_patch

        vault = Path(vault_opt).expanduser() if vault_opt else _paths.data_dir()
        if drop_update and not resolve:
            typer.echo("scoutctl bootstrap drift: --drop-update only applies with --resolve FILE", err=True)
            raise typer.Exit(code=2)
        if resolve:
            failed = False
            for rel in resolve:
                try:
                    done = vault_drift.resolve(vault, rel, drop_update=drop_update)
                except ValueError as e:
                    typer.echo(f"scoutctl bootstrap drift: {e}", err=True)
                    failed = True
                    continue
                for line in done:
                    typer.echo(line)
            if failed:
                raise typer.Exit(code=2)
            return

        cfg = _vault_bootstrap_config(vault)
        renders = {r.file.vault_rel: r for r in managed_renders(cfg)}
        rows = vault_drift.report(vault, {rel: r.text for rel, r in renders.items()})
        privacy = vault_drift.privacy_drift(vault)

        if json_out:
            files = [row.to_json() for row in rows]
            payload = {
                "schema_version": 1,
                "vault": str(vault),
                "files": files,
                "privacy": [finding.to_json() for finding in privacy],
            }
            typer.echo(_json.dumps(payload, indent=2))
            return

        if patch:
            vars_ = _shell_vars(cfg)
            produced = 0
            for row in rows:
                path, render = row.path, renders.get(row.path)
                if row.status != "edited" or render is None:
                    if row.status == "conflict":
                        typer.echo(f"skipped {path}: a conflict — merge it and --resolve it first", err=True)
                    elif row.status == "replaced":
                        typer.echo(
                            f"skipped {path}: your copy is parked at {row.parked[-1]} — copy it back over "
                            f"{path} first if it holds a fix to upstream",
                            err=True,
                        )
                    continue
                if render.file.vault_developed:
                    typer.echo(
                        f"skipped {path}: the vault grows this file on purpose — its edits are vault content, "
                        "not a plugin fix",
                        err=True,
                    )
                    continue
                if row.stale:
                    typer.echo(
                        f"skipped {path}: the plugin changed it since the last upgrade — upgrade first", err=True
                    )
                    continue
                fp = backport_patch(
                    vault_rel=path,
                    plugin_rel=render.file.plugin_rel,
                    template=render.template,
                    rendered=render.file.rendered,
                    live=row.live,
                    vars_=vars_,
                )
                for w in fp.warnings:
                    typer.echo(f"warning: {w}", err=True)
                if fp.patch:
                    typer.echo(vault_drift.printable(fp.patch), nl=False)
                    produced += 1
            typer.echo(
                f"{count(produced, 'file')} in the patch — apply with `git apply` in a plugin checkout, review it, "
                "then open a PR"
                if produced
                else "nothing to back-port",
                err=True,
            )
            # Only template-variable values are detected above; a name, company,
            # ID or path typed into an added line is not.
            typer.echo(
                "warning: review every added line for private vault content (names, companies, issue IDs, "
                "channels, paths) before opening a PR — the plugin repo is public, and only template-variable "
                "values are flagged automatically",
                err=True,
            )
            return

        if privacy:
            typer.echo(
                f"privacy drift — {count(len(privacy), 'vault file')} {agree(len(privacy), 'reads', 'read')} the vault "
                "around the privacy labels:"
            )
            for finding in privacy:
                typer.echo(f"  {finding.rule:<18} {finding.path}  {finding.message}")
        if not rows:
            typer.echo("no vault drift — every plugin-owned file matches what the plugin last wrote")
            return
        typer.echo(
            f"vault drift — {count(len(rows), 'plugin-owned file')} {agree(len(rows), 'differs', 'differ')} from what "
            "the plugin last wrote:"
        )
        for row in rows:
            typer.echo(f"  {row.status:<9} {row.path}  {row.describe()}")
            if diff and row.diff:
                typer.echo(row.diff, nl=False)
        if any(row.status == "edited" and row.path not in vault_drift.VAULT_DEVELOPED_FILES for row in rows):
            typer.echo("turn the edits into a plugin PR: scoutctl bootstrap drift --patch > fix.patch")


def _vault_bootstrap_config(vault: Path, *, plugin_root: Path | None = None) -> BootstrapConfig:
    """A BootstrapConfig for ``vault`` from its scout-config.yaml (exit 2 if absent; ConfigError's if malformed).

    ``plugin_root`` defaults to this engine's own plugin dir.
    """
    import yaml as _yaml

    from scout import __version__
    from scout.paths import SETUP_HINT
    from scout.scripts.bootstrap import config_from_vault

    if not (vault / "scout-config.yaml").exists():
        typer.echo(f"no vault at {vault} — {SETUP_HINT}", err=True)
        raise typer.Exit(code=2)
    try:
        return config_from_vault(
            vault, plugin_root=plugin_root or Path(__file__).parent.parent.parent, plugin_version=__version__
        )
    except (_yaml.YAMLError, UnicodeDecodeError, ValueError) as e:
        typer.echo(f"scout-config.yaml is malformed: {e}", err=True)
        raise typer.Exit(code=ConfigError.exit_code) from e


_register_bootstrap()


def _register_phases() -> None:
    phases_app = typer.Typer(help="Phase-fragment operations (back-port vault edits into phases/).")
    app.add_typer(phases_app, name="phases")

    @phases_app.command("backport")
    def cli_phases_backport(
        kind: str = typer.Option("all", "--kind", help="SKILL | DREAMING | RESEARCH | RESPOND | all"),
        apply: bool = typer.Option(
            False, "--apply", help="Write the round-trip-verified edits into phases/ (default: dry-run report)"
        ),
        date_opt: str = typer.Option(
            "",
            "--date",
            help="YYYY-MM-DD for the <!-- backported DATE --> line --apply puts on each section it edits "
            "(default: today)",
        ),
        vault_opt: str = typer.Option("", "--vault", help="Vault path (default: the resolved Scout data dir)"),
        plugin_root_opt: str = typer.Option(
            "",
            "--plugin-root",
            help="Plugin dir of the checkout to read and write phases/ in, e.g. a clone under "
            "~/.scout-worktrees/<name>/plugin (default: this engine's own)",
        ),
    ) -> None:
        """Back-port vault brain-file edits into their source phase fragments.

        Diffs each vault SKILL/DREAMING/RESEARCH/RESPOND against its last-assembled
        snapshot, maps each divergence to a phase fragment, conservatively
        re-templatizes it, and — only for hunks that round-trip — writes it back
        so a future /scout-update re-render carries it forward instead of
        sidecaring. Default is a read-only report; --apply writes the ✓ hunks and
        marks each section it edits with a <!-- backported DATE --> line (--date,
        default today; a later date replaces an earlier one). Assembly drops that
        line, so it never reaches a brain file. A re-run before /scout-update
        reports the edits it already wrote as "already in phases" and writes nothing.
        --apply refuses to write into the engine scheduled runs use (the engine
        pointer's root): pass --plugin-root to a separate clone instead. Never
        commits, pushes, or opens a PR — the operator does that.
        """
        import datetime as _dt
        import re

        from scout import paths as _paths
        from scout.engine_checkout import refuse_live_engine_write
        from scout.scripts.bootstrap import _template_vars, load_custom
        from scout.scripts.brain_merge import BRAIN_KINDS
        from scout.scripts.phase_assembly import backport_marker
        from scout.scripts.phase_backport import (
            build_rendered_sections,
            bundle_files,
            bundle_privacy_hits,
            combine_applied,
            plan_backport,
        )

        today = _dt.date.today().isoformat()
        if date_opt:
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_opt):
                    raise ValueError
                marker_date = _dt.date.fromisoformat(date_opt).isoformat()
            except ValueError:
                typer.echo(
                    f"scoutctl phases backport: --date must be a calendar date as YYYY-MM-DD, got {date_opt!r}",
                    err=True,
                )
                raise typer.Exit(code=2) from None
            # A section keeps its latest marker date, so a future one (a typo) would never move again.
            if marker_date > today:
                typer.echo(f"scoutctl phases backport: --date {marker_date} is after today ({today})", err=True)
                raise typer.Exit(code=2)
        else:
            marker_date = today
        vault = Path(vault_opt).expanduser() if vault_opt else _paths.data_dir()
        plugin_root = Path(plugin_root_opt).expanduser() if plugin_root_opt else None
        if plugin_root is not None and not (plugin_root / "phases").is_dir():
            typer.echo(f"scoutctl phases backport: {plugin_root} has no phases/ directory", err=True)
            raise typer.Exit(code=2)
        cfg = _vault_bootstrap_config(vault, plugin_root=plugin_root)
        phases_root = cfg.plugin_root / "phases"
        if apply and (why := refuse_live_engine_write(phases_root, home=Path.home())):
            typer.echo(f"scoutctl phases backport: {why}", err=True)
            raise typer.Exit(code=2)
        vars_ = _template_vars(cfg)
        snapshot_dir = vault / ".scout-state" / "last-assembled"

        kinds = list(BRAIN_KINDS) if kind == "all" else [kind.upper()]
        custom = load_custom(cfg)

        # Plan every kind once. A hunk in a core fragment shows up in each brain
        # file that assembles it; the bundle applies it once.
        plans: list[tuple[str, list, list]] = []
        for k in kinds:
            snap, live = snapshot_dir / f"{k}.md", vault / f"{k}.md"
            if not snap.exists() or not live.exists():
                missing = "snapshot" if not snap.exists() else "live"
                typer.echo(f"{k}: skip — missing {missing} file", err=True)
                continue
            sections = build_rendered_sections(
                phases_root,
                k,
                vars_,
                cfg.enabled_connectors,
                custom=custom,
                inputs=cfg.connector_inputs,
                wrap_channels=cfg.wrap_channels,
            )
            results = plan_backport(snap.read_text(encoding="utf-8"), live.read_text(encoding="utf-8"), sections, vars_)
            plans.append((k, sections, results))
        all_applied = combine_applied([[r for r in results if r.status == "applied"] for _k, _s, results in plans])
        bundle = bundle_files(all_applied, [s for _k, sections, _r in plans for s in sections], date=marker_date)

        # The plugin repo is public (#453, spec §8.4): a bundle naming a private
        # note is refused, dry run or not, before anything is reported or written.
        refused = bundle_privacy_hits(vault, bundle)
        if refused:
            typer.echo(
                "scoutctl phases backport: refused — the back-port names a private note of this vault, and the "
                "plugin repo is public. Remove it from the vault's brain file (or genericize it) and re-run:",
                err=True,
            )
            for pf, lines in refused:
                where = ("lines " if len(lines) > 1 else "line ") + ", ".join(str(n) for n in lines)
                typer.echo(f"  {pf}: {where} (as it would be written)", err=True)
            raise typer.Exit(code=1)

        for k, _sections, results in plans:
            applied = [r for r in results if r.status == "applied"]
            already = [r for r in results if r.status == "already"]
            review = [r for r in results if r.status == "needs-review"]
            unmapped = [r for r in results if r.status == "unmapped"]

            already_note = f" · {len(already)} already in phases" if already else ""
            typer.echo(
                f"\nphases backport — {k} ({count(len(results), 'hunk')}: "
                f"{len(applied)} applied · {len(review)} needs-review · {len(unmapped)} unmapped{already_note})"
            )
            for r in applied:
                typer.echo(f"  ✓ applied      {r.phase_file}  «{r.section_name}»  (+{count(len(r.added), 'line')})")
            for r in already:
                typer.echo(f"  = already in   {r.phase_file}  «{r.section_name}»  ({r.reason})")
            for r in review:
                where = f"{r.phase_file} «{r.section_name}»" if r.phase_file else "—"
                extra = f" [risky: {', '.join(r.risky_hits)}]" if r.risky_hits else ""
                typer.echo(f"  ⚠ needs-review {where} — {r.reason}{extra}")
            for r in unmapped:
                snippet = (r.added[0][:60] + "…") if r.added else ""
                typer.echo(f"  ✗ unmapped     {r.reason}  «{snippet}»")

        total_applied = len(all_applied) if apply else 0
        if apply:
            for pf, (_old, text) in bundle.items():
                from scout import safe_write

                safe_write.atomic_write_text(pf, text)
                typer.echo(f"  → wrote {pf} (marked {backport_marker(marker_date)})")

        if apply:
            typer.echo(
                f"\nApplied {count(total_applied, 'hunk')} to phases/. "
                "Review the diff, run the phase-assembly tests, commit, and open a PR."
            )
        else:
            typer.echo("\n(dry-run — re-run with --apply to write the ✓ applied hunks into phases/)")

    @phases_app.command("apply-local")
    def cli_phases_apply_local(
        json_out: bool = typer.Option(False, "--json", help="Print the result as JSON."),
    ) -> None:
        """Fold the vault's phases.local/<KIND>/*.md rules into SKILL.md, DREAMING.md, RESEARCH.md and RESPOND.md.

        A run that adds, changes or drops a local rule calls this, then commits the rule file and the brain file
        together. Edits made to a brain file directly are kept (three-way merge, as an upgrade does). Nothing is
        written for a brain file whose plugin phases changed since its last assembly, that holds a pending sidecar
        or conflict markers, or whose rules don't merge cleanly: /scout-update settles those. Exit 0 when every
        brain file carries its rules, 1 when one waits for /scout-update.
        """
        import json as _json

        from scout import paths as _paths
        from scout import run_state
        from scout.kb import live_run
        from scout.scripts.bootstrap import apply_local_overlay
        from scout.scripts.bootstrap_lock import LockBusyError, acquire_lock, acquire_lock_with_wait, release_lock

        vault = _paths.data_dir()
        cfg = _vault_bootstrap_config(vault)
        lock = run_state.session_lock(vault)
        lock.parent.mkdir(parents=True, exist_ok=True)
        held = False
        try:
            acquire_lock(lock)
            held = True
        except LockBusyError:
            # A scheduled run holds the lock for its whole session: when this command is that run's own, it
            # already has the vault to itself. Anyone else waits for the run to finish, like an upgrade.
            # When ps can't run, commit_source_now can't trace this process to the run and says "runs" whenever a
            # live run holds the lock (live_run.run_without_ps): ps fails inside the run sandbox, where the setuid
            # /bin/ps can't start, so such a process is taken for the run's own and goes ahead without the lock.
            src = live_run.commit_source_now(vault)
            if src is None or not src.runs:
                acquire_lock_with_wait(lock)
                held = True
        try:
            try:
                result = apply_local_overlay(cfg)
            except ConfigError as e:
                typer.echo(f"scoutctl phases apply-local: {e}", err=True)
                raise typer.Exit(code=ConfigError.exit_code) from e
        finally:
            if held:
                release_lock(lock)
        if json_out:
            typer.echo(_json.dumps(result.to_dict(), indent=2))
        else:
            for p in result.problems:
                typer.echo(f"left out: {p}")
            for name in result.updated:
                typer.echo(f"updated: {name} carries its phases.local/ rules")
            for name in result.drifted:
                typer.echo(f"waiting: {name} — the plugin's phases changed since; /scout-update adds the rules")
            for name in result.waiting:
                typer.echo(f"waiting: {name} — a pending sidecar or conflict markers; resolve them, then rerun")
            for name in result.refused:
                typer.echo(f"waiting: {name} — its rules don't merge cleanly; /scout-update proposes the change")
            if result.status == "unchanged":
                typer.echo("unchanged: every brain file already carries its phases.local/ rules")
        raise typer.Exit(code=1 if result.status == "deferred" else 0)

    @phases_app.command("drift")
    def cli_phases_drift(
        json_out: bool = typer.Option(False, "--json", help="Print the figures as JSON."),
    ) -> None:
        """How much of each live brain file the engine's assembly (with phases.local/) didn't produce.

        The share of the file's bytes on lines its last assembly doesn't hold: what runs or people added by
        editing the file itself. At or above the warning share, rules runs follow are ones no eval tests; move
        the ones to keep into phases.local/<KIND>/ and offer the rest upstream (`scoutctl phases backport`).
        Read-only. Exit 1 when a file is at or above the warning share, else 0.
        """
        import json as _json

        from scout import paths as _paths
        from scout.scripts import brain_overlay

        vault = _paths.data_dir()
        report = brain_overlay.brain_drift(vault)
        if json_out:
            typer.echo(
                _json.dumps(
                    {"warn_share": brain_overlay.DRIFT_WARN_SHARE, "files": [d.to_dict() for d in report]}, indent=2
                )
            )
        else:
            for d in report:
                if d.share is None:
                    line = f"{d.name}: drift unknown ({d.reason})"
                else:
                    line = f"{d.name}: {d.percent()} drift ({d.drift_bytes} of {d.live_bytes} bytes)"
                if d.overlay_files:
                    line += f"; {count(d.overlay_files, 'local rule file')}"
                if d.overlay_pending:
                    line += " (changed since the last assembly: run `scoutctl phases apply-local`)"
                typer.echo(line)
                for p in d.problems:
                    typer.echo(f"  left out: {p}")
        raise typer.Exit(code=1 if any(d.warns for d in report) else 0)


_register_phases()


self_update_app = typer.Typer(help="Plugin self-update: check for a release, or apply one to a headless engine.")
app.add_typer(self_update_app, name="self-update")


@self_update_app.command("run")
def self_update_run_cmd(
    scheduled: bool = typer.Option(
        False, "--scheduled", help="Called by the heartbeat: honour the off-peak window and daily limits."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Say what would happen; fetch nothing, record nothing."),
    force: bool = typer.Option(False, "--force", help="Skip the scheduled gate and retry a target that kept failing."),
    json_out: bool = typer.Option(False, "--json", help="Print the attempt's outcome as JSON."),
    detach: bool = typer.Option(
        False,
        "--detach",
        help="Start the attempt in its own session, logging to .scout-logs/self-update-<date>.log, and return "
        "at once (the heartbeat uses this, so the job's exit does not kill the update).",
    ),
) -> None:
    """Update an engine Scout.app doesn't manage to the latest published release (#360).

    Engines managed by Scout.app are never touched, and `dev` checkouts are only
    checked. Each attempt is recorded in .scout-logs/update-outcomes.jsonl and
    shows up in `scoutctl health`. Exits 0 whatever the outcome.
    """
    import datetime as _dt
    import json as _json

    from scout import paths as _paths
    from scout._spawn import python_module_argv
    from scout.scripts.self_update_run import default_deps, run_lock, run_update, spawn_detached

    vault = _paths.data_dir()
    today = _dt.datetime.now().strftime("%Y-%m-%d")
    log_name = f"self-update-{today}.log"
    if detach:
        # The heartbeat runs this with the vault as cwd; -P keeps vault files off the child's sys.path.
        flags = [flag for flag, on in (("--scheduled", scheduled), ("--dry-run", dry_run), ("--force", force)) if on]
        argv = python_module_argv("scout", "self-update", "run", *flags)
        pid = spawn_detached(argv, log_path=vault / ".scout-logs" / log_name)
        typer.echo(f"self-update: started in the background (pid {pid}); log: .scout-logs/{log_name}")
        return
    with run_lock(vault) as held:
        if not held:
            typer.echo("self-update: another attempt is still running")
            return
        deps = default_deps(vault, log_name=log_name if scheduled else None, quiet=json_out)
        attempt = run_update(deps, scheduled=scheduled, dry_run=dry_run, force=force)
    if scheduled and attempt.settled and not dry_run:
        # The heartbeat starts a scheduled run once per local day; this marker is what it checks.
        marker = vault / ".scout-cache" / f"self-update-{today}.done"
        marker.parent.mkdir(parents=True, exist_ok=True)
        from scout import safe_write

        safe_write.atomic_write_text(marker, "")  # never through a symlink a run put in the cache
    if json_out:
        payload = {
            "row": attempt.row.to_json() if attempt.row else None,
            "reason": attempt.reason,
            "settled": attempt.settled,
        }
        typer.echo(_json.dumps(payload))
    elif attempt.row is None:
        typer.echo(f"self-update: not now ({attempt.reason})")


@self_update_app.command("check")
def self_update_check(
    json_out: bool = typer.Option(False, "--json", help="Print the installed-vs-available status as JSON."),
) -> None:
    """Report installed-vs-available plugin version (read-only)."""
    import dataclasses as _dc
    import json as _json

    from scout.scripts.self_update import check as _check

    status = _check()
    if json_out:
        typer.echo(_json.dumps(_dc.asdict(status)))
    else:
        msg = (
            f"update available: {status.installed} -> {status.available}"
            if status.update_available
            else f"up to date ({status.installed})"
        )
        typer.echo(msg)


vault_app = typer.Typer(help="Upkeep of the vault's own git repository.")
app.add_typer(vault_app, name="vault")


@vault_app.command("maintenance")
def vault_maintenance_cmd(
    vault: str | None = typer.Option(None, "--vault", help="The vault (default: SCOUT_DATA_DIR / cwd)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Report what would be done; change nothing."),
    as_json: bool = typer.Option(False, "--json", help="Emit the report as JSON."),
    scheduled: bool = typer.Option(
        False, "--scheduled", help="As the schedule tick runs it weekly: one at a time, the outcome recorded."
    ),
) -> None:
    """Pack the vault's git store and clear what interrupted git processes left; prints before and after counts.

    Runs `git gc --auto` and `git worktree prune`, and removes temp objects and a git maintenance lock more than
    a day old (scout.vault_maintenance). Refuses while a run holds the vault's lock. Exits 1 when refused or when
    a step failed. With --scheduled a run in progress is "later" (exit 0), and the outcome goes to
    .scout-logs/vault-maintenance.json for the next tick and the doctor.
    """
    import json as _json

    from scout import paths as _paths
    from scout import vault_maintenance

    if scheduled:
        if dry_run or as_json:
            raise typer.BadParameter("--scheduled takes neither --dry-run nor --json")
        raise typer.Exit(vault_maintenance.run_scheduled(_paths.data_dir(vault), echo=typer.echo))
    try:
        report = vault_maintenance.run(_paths.data_dir(vault), dry_run=dry_run)
    except vault_maintenance.MaintenanceError as e:
        if as_json:
            typer.echo(_json.dumps({"schema_version": vault_maintenance.SCHEMA_VERSION, "ok": False, "error": str(e)}))
        else:
            typer.echo(f"vault maintenance: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(_json.dumps(report.to_dict()) if as_json else report.render())
    if not report.ok:
        raise typer.Exit(1)


# A vault in one file, and that file back as a vault on another computer (scout.backup).
backup_app = typer.Typer(help="Back up your Scout folder to one file, and restore it on another computer.")
app.add_typer(backup_app, name="backup")

_BACKUP_IS_PRIVATE = (
    "It holds your private notes and isn't encrypted: keep it as safe as the notes themselves, and delete copies "
    "you don't need."
)


def _backup_size(n: int) -> str:
    from scout.vault_maintenance import human_size

    return human_size(n)


def _show_left_out(manifest: dict) -> None:
    from scout import backup as _backup

    rows = [row for row in manifest.get("left_out") or [] if isinstance(row, dict)]
    if rows:
        typer.echo("\nNot in the backup:")
    for row in rows[:20]:
        why = _backup.WHY.get(str(row.get("why")), "left out")
        typer.echo(f"  - {_backup._plain(row.get('path'))}: {why}")
    if len(rows) > 20:
        typer.echo(f"  - and {len(rows) - 20} more")


@backup_app.command("create")
def backup_create(
    file: Path | None = typer.Argument(
        None, help="The file to write. Default: scout-backup-<date and time>.tar.gz in your home folder."
    ),
    vault: str | None = typer.Option(None, "--vault", help="The vault (default: SCOUT_DATA_DIR / cwd / ~/Scout)."),
    without_history: bool = typer.Option(
        False, "--without-history", help="Leave out the git history: only the files as they are now."
    ),
    keys_in_history: bool = typer.Option(
        False, "--keys-in-history", help="Keep the history even when an old commit holds a file for keys."
    ),
) -> None:
    """Write your whole Scout folder to one file, and check the file before it gets its name.

    It holds your notes and their history, your action items, settings, schedule and Scout's logs. Keys and sign-ins
    never go in: not .mcp.json, ~/.scout-secrets, or the keychain. It refuses while a run is going, and never
    replaces a file. Exits 1 when no backup was written.
    """
    import datetime as _dt

    from scout import backup as _backup
    from scout import paths as _paths

    if without_history and keys_in_history:
        raise typer.BadParameter("--without-history and --keys-in-history can't go together")
    source = _paths.data_dir(vault)
    _engine_owner_only("back up a Scout folder")
    made = _backup.create(
        source,
        file or _backup.default_file(Path.home(), _dt.datetime.now()),
        history=not without_history,
        keys_in_history=keys_in_history,
        say=typer.echo,
    )
    files = len(made.manifest["files"])
    typer.echo(f"\nBacked up {source}: {files:,} files, {_backup_size(made.size)}, checked.")
    typer.echo(f"  {made.file}")
    if made.manifest["history"] is None:
        typer.echo("  Without the notes' git history.")
    typer.echo("\nScout's keys and sign-ins are not in it. You sign in again on the new computer.")
    typer.echo(_BACKUP_IS_PRIVATE)
    if made.looks_like_keys:
        typer.echo("\nThese files are in the backup, and their name or something in them looks like a key or password:")
        for rel in made.looks_like_keys[:10]:
            typer.echo(f"  - {_backup._plain(rel)}")
        if len(made.looks_like_keys) > 10:
            typer.echo(f"  - and {len(made.looks_like_keys) - 10} more")
    _show_left_out(made.manifest)
    typer.echo("\nTo restore it: scoutctl backup restore FILE")


@backup_app.command("check")
def backup_check(file: Path = typer.Argument(..., help="A file `scoutctl backup create` wrote.")) -> None:
    """Read a backup in full and say whether it is whole. Changes nothing. Exits 1 when it isn't."""
    from scout import backup as _backup

    manifest = _backup.check(file)
    typer.echo(
        f"The backup is whole: {len(manifest['files']):,} files, made {_backup._plain(manifest.get('made_at'))} by "
        f"Scout {_backup._plain(manifest.get('scout_version'))}"
        f"{'' if manifest['history'] is not None else ', without the git history'}."
    )
    typer.echo(_BACKUP_IS_PRIVATE)
    _show_left_out(manifest)


@backup_app.command("restore")
def backup_restore(
    file: Path = typer.Argument(..., help="A file `scoutctl backup create` wrote. Restore only one you made."),
    vault: Path | None = typer.Option(
        None, "--vault", help="Where to put your Scout folder; missing or empty. Default: $SCOUT_DATA_DIR or ~/Scout."
    ),
    no_jobs: bool = typer.Option(False, "--no-jobs", help="Put the folder back, but set up no scheduled runs."),
    managed_by: str = typer.Option("preserve", "--managed-by", hidden=True),
    claude_bin: str = typer.Option("", "--claude-bin", help="Path to the claude CLI. Default: auto-detect."),
) -> None:
    """Put a backup back as your Scout folder, set up its scheduled runs, and list what to sign in to again.

    The folder must be missing or empty: a restore never writes over anything. The whole file is checked first, so
    you get all of it or nothing. When Scout already runs here from another folder, the scheduled runs stay with
    that one. Exits 1 when something is left to put right, and says what.
    """
    raise typer.Exit(_restore_backup(file, vault, jobs=not no_jobs, managed_by=managed_by, claude_bin=claude_bin))


def _restore_backup(file: Path, vault: Path | None, *, jobs: bool, managed_by: str, claude_bin: str) -> int:
    """`scoutctl backup restore` and `scoutctl setup --restore`. Returns the exit code."""
    import os
    import shutil

    from scout import backup as _backup
    from scout import paths as _paths
    from scout.scripts import install_cron
    from scout.scripts.engine_pointer import resolve_managed_by
    from scout.scripts.privacy_migrate import headless_reason

    if why := headless_reason(os.environ):
        typer.echo(f"refused: {why}. Only the owner may restore a backup; nothing was changed.", err=True)
        return 4
    try:
        manager = resolve_managed_by(managed_by, home=Path.home())
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="'--managed-by'") from e
    # Not the vault around the working directory: that one is taken, and isn't what was meant.
    target = _paths.resolve_path(_paths.resolve_vault(vault, walk_up=False).value)
    if jobs and sys.platform.startswith("linux") and shutil.which("crontab") is None:
        typer.echo(f"Can't restore yet: {install_cron.NO_CRONTAB}. Or add --no-jobs.", err=True)
        return 1
    manifest = _backup.restore(file, target, say=typer.echo)
    typer.echo(f"Your Scout folder is back: {target} ({len(manifest['files']):,} files).")
    os.environ["SCOUT_DATA_DIR"] = str(target)
    typer.echo("Fitting it to this computer…")
    done = _backup.activate(target, home=Path.home(), managed_by=manager, claude_bin=claude_bin, jobs=jobs)
    code = 0
    prefix = "" if target == _paths.default_vault() else f'SCOUT_DATA_DIR="{target}" '
    again = f"{prefix}scoutctl bootstrap upgrade"
    if done.result is None:
        code = 1
        typer.echo(f"\nYour notes are all there, but the last step failed: {done.problem}", err=True)
        typer.echo(f"Scout doesn't run here yet. Put that right, then run: {again}", err=True)
    else:
        doctor = done.result.doctor
        if doctor.errors:
            code = 1
            typer.echo("\nThe health check found something to put right:", err=True)
            for line in doctor.errors:
                typer.echo(f"  - {line}", err=True)
        if done.other is not None:
            typer.echo(f"\nScout on this computer still runs from {done.other}, so no scheduled runs were set up here.")
            typer.echo(f"To switch it to the restored folder: {again}")
        elif not jobs:
            typer.echo(f"\nNo scheduled runs were set up. To set them up: {again}")
        else:
            typer.echo("\nScheduled runs are set up on this computer.")
    typer.echo("\nSign in or set up again on this computer:")
    for line in _backup.again_lines(manifest):
        typer.echo(f"  - {line}")
    if stale := _backup.old_paths(target, manifest):
        typer.echo("\nThese settings still name a folder of the old computer. Look them over:")
        for rel in stale:
            typer.echo(f"  - {rel}")
    _show_left_out(manifest)
    if remotes := (manifest["history"] or {}).get("remotes"):
        typer.echo(
            f"\nYour notes' git repository had a remote ({', '.join(_backup._plain(r) for r in remotes)}). Its "
            "address can hold a password, so it isn't in the backup: add it again with `git remote add`."
        )
    if jobs and done.other is None and done.result is not None:
        typer.echo(
            "\nMake sure Scout no longer runs on the old computer, or both will do the work and message you. How: "
            "https://github.com/Raven-Scout/Scout/blob/main/docs/moving-computers.md"
        )
    typer.echo(f"When you have signed in, check everything: {prefix}scoutctl bootstrap doctor")
    return code


# In-place edits to the vault's scout-config.yaml. The file has several
# producers and carries comments (bootstrap state, `budget set`'s note, hand
# edits), so each command rewrites only its own block — never a pyyaml
# round-trip of the whole file, which deletes every comment in it.
config_app = typer.Typer(help="Edit the vault's scout-config.yaml in place, keeping its comments.")
app.add_typer(config_app, name="config")


@config_app.command("set-auto-update")
def config_set_auto_update_cmd(
    enabled: bool | None = typer.Option(
        None, "--enabled/--disabled", help="Turn auto-update on or off. Omit to leave it as it is."
    ),
    channel: str | None = typer.Option(
        None, "--channel", help="Release channel (stable). Omit to keep the current one, or stable if unset."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the resulting block as JSON."),
) -> None:
    """Write the auto_update block of the vault's scout-config.yaml; every other line is kept."""
    import json as _json

    from scout.scripts.auto_update_config import AutoUpdateWriteError, write_auto_update

    if enabled is None and channel is None:
        typer.echo("nothing to set — pass --enabled, --disabled, or --channel", err=True)
        raise typer.Exit(2)

    try:
        payload = write_auto_update(enabled=enabled, channel=channel)
    except AutoUpdateWriteError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e

    if as_json:
        typer.echo(_json.dumps(payload, indent=2))
        return
    state = "enabled" if payload["enabled"] is True else "disabled"
    verdict = f"wrote {payload['config_path']}" if payload["changed"] else "already set, nothing written"
    typer.echo(f"auto_update: {state} (channel: {payload['channel']}) — {verdict}")


@app.command()
def tui() -> None:
    """Launch the Textual action-items TUI."""
    try:
        # Lazy: textual is heavy; import only when the user invokes tui.
        from scout.tui.app import ScoutApp  # noqa: PLC0415
    except ImportError as e:
        from scout.errors import ActionItemError

        raise ActionItemError('Textual is not installed. Install with: uv pip install -e ".[full]"') from e
    ScoutApp().run()


def _never_in_a_run(what: str) -> None:
    """Exit 2 in a scheduled or engine-launched run: ``what`` is the owner's alone."""
    import os

    from scout.scripts.privacy_migrate import headless_reason

    if why := headless_reason(os.environ):
        typer.echo(f"refused: {why}. Only the owner may {what}; nothing was changed.", err=True)
        raise typer.Exit(2)


@app.command("pause")
def cli_pause(
    until: str | None = typer.Option(
        None,
        "--until",
        help="When runs start again: 2027-01-05 (the start of that day), '2027-01-05 09:00', or 12h, 3d, 2w from now. "
        "Default: until you run `scoutctl resume`.",
    ),
    status: bool = typer.Option(False, "--status", help="Only say whether Scout is paused."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON object: paused, readable, since, until."),
) -> None:
    """Pause Scout: no run starts, by schedule or by hand, until a date you choose or until you resume.

    A run that has already started finishes. Event triggers, Telegram replies and copies to your agents wait too,
    and Scout sends no health alerts. Nothing is uninstalled, and your notes stay as they are. Run it again to
    change the end.
    """
    import json as _json

    from scout import paths as _paths
    from scout import pause as _pause
    from scout import run_state as _run_state
    from scout.health import iso_z as _iso_z
    from scout.scripts import schedule_tick as _tick

    if status and until is not None:
        raise typer.BadParameter("--status changes nothing, so it takes no --until")
    vault = _paths.require_data_dir()
    now = _tick._now()  # the scheduler's zone: "the start of that day" is the day its slots go by
    if not status:
        _never_in_a_run("pause Scout")
        try:
            _pause.start(vault, now=now, until=_pause.parse_until(until, now=now) if until is not None else None)
        except ValueError as e:
            raise typer.BadParameter(str(e), param_hint="--until") from e
    paused = _pause.active(vault, now)
    if as_json:
        end = paused.until if paused is not None else None
        doc = {
            "paused": paused is not None,
            "readable": paused is None or paused.readable,
            "since": _iso_z(paused.since) if paused is not None else None,
            "until": _iso_z(end) if end is not None else None,
        }
        typer.echo(_json.dumps(doc))
        return
    if paused is None:
        typer.echo("Scout is not paused.")
        return
    typer.echo(f"{_pause.describe(paused, now=now)}.")
    if not status and _run_state.run_state(vault).mode:
        typer.echo("A run is going now. It will finish, and no other starts after it.")


@app.command("resume")
def cli_resume() -> None:
    """End a pause: scheduled runs start again. A run due in the last few hours may start within minutes."""
    from scout import paths as _paths
    from scout import pause as _pause
    from scout.scripts import schedule_tick as _tick

    _never_in_a_run("resume Scout")
    if _pause.resume(_paths.require_data_dir(), now=_tick._now()) is None:
        typer.echo("Scout is not paused.")
        return
    typer.echo("Scout runs again. A run that was due in the last few hours may start within minutes.")


@app.command("uninstall")
def cli_uninstall(
    dry_run: bool = typer.Option(False, "--dry-run", help="Only show what would be removed and what stays."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Remove it without asking."),
) -> None:
    """Take Scout off this computer and keep every note.

    Shows what it will remove and asks first. It stops the scheduled jobs, then removes the plugin, the engine and
    what Scout stored in your account. Your Scout folder stays, with its history: this command never deletes it. To
    come back, run the installer again and it picks the folder up.
    """
    from scout import uninstall as _uninstall

    _never_in_a_run("uninstall Scout")
    plan = _uninstall.plan()

    def show(title: str, lines: list[str]) -> None:
        if lines:
            typer.echo(f"\n{title}")
            for line in lines:
                typer.echo(f"  - {line}")

    show("This will be removed:", [s.what for s in plan.steps])
    show("This stays:", plan.kept)
    show("Left for you to do:", plan.by_hand)
    show("Before Scout can be uninstalled:", plan.first)
    typer.echo("")
    if dry_run:
        typer.echo("Nothing was changed.")
        return
    if plan.first:
        typer.echo("Nothing was changed. Do that first, then run this again.", err=True)
        raise typer.Exit(1)
    if not plan.steps:
        typer.echo("Scout isn't installed on this computer: there is nothing to remove.")
        return
    if not yes:
        if not _interactive():
            typer.echo("Nothing was changed. Run it in a terminal to be asked, or add --yes.", err=True)
            raise typer.Exit(1)
        if not typer.confirm("Remove these?", default=False):
            typer.echo("Nothing was changed.")
            return
    stopped = _uninstall.carry_out(plan, say=typer.echo)
    if stopped is not None:
        typer.echo(f"Stopped: {stopped.why}.", err=True)
        show("Still to remove:", stopped.left)
        typer.echo("\nPut that right and run this again, or delete what is listed by hand.", err=True)
        if stopped.paused:
            typer.echo("Scout stays paused meanwhile. To keep it after all: scoutctl resume", err=True)
        raise typer.Exit(1)
    typer.echo("Scout is uninstalled.")
    for vault in plan.vaults:
        typer.echo(f"Your notes are where they were: {vault}")


@app.command("setup")
def setup_cmd(
    vault: Path | None = typer.Option(None, "--vault", help="Vault folder. Default: $SCOUT_DATA_DIR or ~/Scout."),
    instance_name: str = typer.Option("", "--instance-name", help="Name of the Scout instance."),
    name: str = typer.Option("", "--name", help="Your name (commits, the KB)."),
    email: str = typer.Option("", "--email", help="Your email (git config)."),
    timezone: str = typer.Option("", "--timezone", help="IANA zone to pin. Default: follow the computer."),
    connectors: str | None = typer.Option(None, "--connectors", help="Comma-separated. Default: detect."),
    slack_id: str = typer.Option("", "--slack-id", help="Your Slack member ID."),
    github_username: str = typer.Option("", "--github-username", help="Your GitHub username."),
    github_repos: str = typer.Option("", "--github-repos", help="GitHub repositories to watch"),
    max_budget: str = typer.Option("", "--max-budget", help="USD per session. Default 5.00."),
    daily_budget: str = typer.Option(
        "", "--daily-budget", help="USD per day: the budget the budget check gates on. Default: $50."
    ),
    first_run: bool | None = typer.Option(
        None, "--first-run/--no-first-run", help="Run the first briefing immediately after setup."
    ),
    managed_by: str = typer.Option(
        "",
        "--managed-by",
        help="install.sh passes install.sh. Recorded on a fresh install or a vault with no recorded manager; "
        "an existing vault keeps its own (change it with `scoutctl bootstrap upgrade --managed-by`).",
    ),
    claude_bin: str = typer.Option("", "--claude-bin", help="Path to the Claude CLI executable."),
    yes: bool = typer.Option(False, "--yes", help="Ask nothing; take the flags and defaults."),
    auto_update: bool | None = typer.Option(
        None,
        "--auto-update/--no-auto-update",
        help="Install each stable release automatically (engines set up by install.sh or Claude Code). "
        "Default: ask, or on with --yes.",
    ),
    no_jobs: bool = typer.Option(
        False,
        "--no-jobs",
        help="Register no launchd/cron jobs (passed to `bootstrap auto --no-jobs`): for sandboxes and containers.",
    ),
    restore: Path | None = typer.Option(
        None,
        "--restore",
        help="Set Scout up from a file `scoutctl backup create` wrote, instead of asking. Goes with --vault, "
        "--claude-bin and --no-jobs; everything else comes from the backup.",
    ),
) -> None:
    """Set up Scout in a terminal: your details, connectors, the vault, the schedule."""
    import os

    if restore is not None:
        manager = managed_by or "preserve"
        raise typer.Exit(_restore_backup(restore, vault, jobs=not no_jobs, managed_by=manager, claude_bin=claude_bin))

    from scout import paths as _paths
    from scout.setup_wizard import (
        HeadlessPrompter,
        NoTerminalPrompter,
        SetupOptions,
        TtyPrompter,
        default_deps,
        run_setup,
    )

    if vault is not None:
        os.environ["SCOUT_DATA_DIR"] = str(vault.expanduser())
    prompter = HeadlessPrompter() if yes else (TtyPrompter.open() or NoTerminalPrompter())
    opts = SetupOptions(
        vault=_paths.data_dir(),
        instance_name=instance_name,
        name=name,
        email=email,
        timezone=timezone,
        connectors=connectors,
        slack_id=slack_id,
        github_username=github_username,
        github_repos=github_repos,
        max_budget=max_budget,
        daily_budget=daily_budget,
        first_run=first_run,
        managed_by=managed_by,
        claude_bin=claude_bin,
        yes=yes,
        auto_update=auto_update,
        no_jobs=no_jobs,
    )
    raise typer.Exit(code=run_setup(opts, prompter, default_deps(claude_bin)))


@app.command("try")
def try_cmd(
    vault: Path | None = typer.Option(
        None, "--vault", help="Folder to write the seed Scout folder to. Default: the same one `setup` uses."
    ),
    days: int = typer.Option(
        14, "--days", min=1, max=90, help="Session window, in days (repos: always 30, notes: always 60)."
    ),
    local_only: bool = typer.Option(False, "--local-only", help="Rank locally; never call Claude."),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Print exactly what Claude would receive, then stop: no model call, nothing written."
    ),
    no_write: bool = typer.Option(False, "--no-write", help="Print the result; write no folder."),
    as_json: bool = typer.Option(False, "--json", help="Print one JSON result document on stdout, nothing else."),
    claude_bin: str = typer.Option("", "--claude-bin", help="The claude CLI to ask. Default: the one on PATH."),
    from_installer: bool = typer.Option(False, "--from-installer", hidden=True),
    look: Path | None = typer.Option(
        None,
        "--look",
        hidden=True,
        help="Scout.app's setup: use the `look` an earlier --dry-run --json printed; read nothing else on this Mac.",
    ),
) -> None:
    """Try Scout with no connectors: read this Mac, rank what's open, write a starter Scout folder."""
    import functools as _functools
    import io as _io
    import os as _os

    from scout import paths as _paths
    from scout.first_run import claude as _claude
    from scout.first_run.run import TryOptions, run_try

    if look is not None and (not as_json or dry_run or from_installer):
        typer.echo("--look needs --json, and takes neither --dry-run nor --from-installer.", err=True)
        raise typer.Exit(2)
    for stream in (sys.stdout, sys.stderr):  # a terminal that can't show "·" or "✅" gets "?", not a crash
        if isinstance(stream, _io.TextIOWrapper):
            stream.reconfigure(errors="replace")
    home = Path.home()
    opts = TryOptions(
        # Resolved exactly as `setup` resolves it: --vault, else SCOUT_DATA_DIR, else the vault around the working
        # directory, else ~/Scout. So `try` previews an installed vault instead of seeding a second one.
        vault=_paths.data_dir(vault.expanduser() if vault is not None else None),
        home=home,
        claude_home=Path(_os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude").expanduser(),
        days=days,
        local_only=local_only,
        dry_run=dry_run,
        no_write=no_write,
        as_json=as_json,
        from_installer=from_installer,
        look=look,
        ask=_functools.partial(_claude.ask, claude_bin=claude_bin) if claude_bin else _claude.ask,
    )
    raise typer.Exit(code=run_try(opts, sys.stdout))


def _register_repo() -> None:
    repo_app = typer.Typer(
        help="Sync this vault with your Agnes Personal Knowledge Repository; local-only paths stay on this computer."
    )
    app.add_typer(repo_app, name="repo")

    def _fail(e: Exception, as_json: bool) -> NoReturn:
        import json as _json

        from scout.repo_sync import RepoSyncError

        assert isinstance(e, RepoSyncError)
        if as_json:
            typer.echo(_json.dumps({"ok": False, "code": e.code, "message": e.message}, indent=2))
        else:
            typer.echo(e.message, err=True)
        raise typer.Exit(2) from e

    def _done(result: object, as_json: bool) -> None:
        import json as _json

        from scout.repo_sync import Result

        assert isinstance(result, Result)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **result.to_json()}, indent=2, sort_keys=True))
            return
        for note in result.notes:
            typer.echo(note)
        if result.replayed:
            typer.echo(f"replayed {count(len(result.replayed), 'commit')} from Agnes")
        if result.action in ("link", "sync"):
            typer.echo(
                f"pushed {count(len(result.pushed), 'commit')}"
                + (f", {result.skipped} unchanged after filtering" if result.skipped else "")
                + (f"; {count(result.stripped, 'local-only file')} kept on this computer" if result.stripped else "")
            )

    @repo_app.command("link")
    def cli_repo_link(
        agnes_url: str = typer.Option(..., "--agnes-url", help="Your Agnes instance, e.g. https://agnes.example.com"),
        token_file: Path | None = typer.Option(
            None, "--token-file", help="A file holding your Agnes personal access token. Default: ask for it."
        ),
        confirm_sync: list[str] = typer.Option(
            [],
            "--confirm-sync",
            help="Sync this trading-looking path anyway, exactly as link lists it (e.g. TRADING.md). Repeatable.",
        ),
        replace_remote: bool = typer.Option(
            False, "--replace-remote", help="The Agnes repository has history: put this vault's HEAD on top of it."
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Link this vault to your Agnes Personal Knowledge Repository and push its first snapshot.

        Refuses a vault that hasn't been through /scout-update's privacy step, an
        unreadable scout-config.yaml, and trading-looking paths that aren't
        local-only or confirmed. Turns OTLP content export off for the vault.
        Run scoutctl repo preview first to see what would upload.
        """
        from scout import paths as _paths
        from scout.repo_sync import AgnesHost, RepoSyncError, link, save_token

        vault = _paths.data_dir()
        try:
            if token_file is not None:
                token = token_file.expanduser().read_text(encoding="utf-8").strip()
            else:
                token = typer.prompt("Agnes personal access token", hide_input=True).strip()
            if not token:
                raise RepoSyncError("token_missing", "refused: no token given")
            result = link(
                vault,
                AgnesHost(agnes_url, token),
                agnes_url=agnes_url,
                confirm_sync=confirm_sync,
                replace_remote=replace_remote,
            )
            save_token(vault, token)
        except RepoSyncError as e:
            _fail(e, as_json)
        except OSError as e:
            _fail(RepoSyncError("token_missing", f"refused: can't read {token_file}: {e}"), as_json)
        _done(result, as_json)

    @repo_app.command("sync")
    def cli_repo_sync(
        confirm_sync: list[str] = typer.Option(
            [],
            "--confirm-sync",
            help="Sync this path anyway, exactly as listed: a trading-looking one, or a file moved out of a path "
            "Agnes keeps local-only. Repeatable.",
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Replay commits made in Agnes onto this vault, then push this vault's new commits (filtered).

        Refuses while scoutctl kb policy warns privacy-overlay-unreadable.
        Never pushes a local-only path: the union of this vault's effective
        policy and the list Agnes keeps for you. Refuses, before changing
        anything, a commit that moves a file out of a path on Agnes's list
        (not one from privacy.local_only_add) to one that uploads, until
        --confirm-sync names its new path for that sync.
        """
        from scout import paths as _paths
        from scout.repo_sync import AgnesHost, RepoSyncError, load_state, load_token, sync

        vault = _paths.data_dir()
        try:
            state = load_state(vault)
            if state is None:
                raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
            host = AgnesHost(state.agnes_url, load_token(vault))
            result = sync(vault, host, confirm_sync=confirm_sync, progress=lambda m: typer.echo(m, err=True))
        except RepoSyncError as e:
            _fail(e, as_json)
        _done(result, as_json)

    @repo_app.command("pull-research")
    def cli_repo_pull_research(
        enable: bool = typer.Option(False, "--enable", help="Turn it on: the schedule tick then pulls between runs."),
        disable: bool = typer.Option(False, "--disable", help="Turn it off."),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Bring home the research notes an Agnes agent saved, and nothing else. It never pushes.

        Off until you turn it on with --enable, which needs the link and
        knowledge-base/from-agents/agnes/** in privacy.sync_only (it names the
        scoutctl repo sync-only step; it never widens the list itself). Once on,
        the schedule tick runs this every 15 minutes, between runs. It stops at
        the first commit in Agnes that isn't a research note, and at a git that
        would print the notes to a run; scoutctl health then says what to do.
        Notes arrive unaccepted, so runs can't read them until you accept them.
        """
        import json as _json
        import os as _os

        from scout import paths as _paths
        from scout import repo_research as rr
        from scout.repo_sync import AgnesHost, RepoSyncError, headless_gate, load_state, load_token

        vault = _paths.data_dir()
        try:
            if enable and disable:
                raise RepoSyncError("bad_flags", "refused: --enable and --disable together")
            if enable or disable:
                (rr.enable if enable else rr.disable)(vault)
                on = rr.load(vault)["enabled"] is True
                if as_json:
                    typer.echo(_json.dumps({"ok": True, "enabled": on}, indent=2, sort_keys=True))
                else:
                    typer.echo(
                        "Research pulls from Agnes are on: the schedule tick brings new notes home every 15 minutes "
                        "between runs, unaccepted."
                        if on
                        else "Research pulls from Agnes are off."
                    )
                return
            headless_gate(_os.environ, "Pulling research from Agnes")
            if rr.load(vault)["enabled"] is not True:
                hid = rr.keep_hidden(vault, cached=False)
                if as_json:
                    typer.echo(_json.dumps({"ok": True, "enabled": False, "hid": hid}, indent=2, sort_keys=True))
                    return
                if hid:
                    typer.echo("git now hides agents' notes in this vault (.git/info/attributes)")
                typer.echo(f"Research pulls from Agnes are off; turn them on with: {rr.TURN_ON}")
                return
            link = load_state(vault)
            if link is None:
                raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
            result = rr.run(vault, AgnesHost(link.agnes_url, load_token(vault)))
        except RepoSyncError as e:
            _fail(e, as_json)
        except OSError as e:
            _fail(RepoSyncError("pull_failed", f"the research pull failed: {e}"), as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, "enabled": True, **result.to_json()}, indent=2, sort_keys=True))
            return
        for note in result.notes:
            typer.echo(note)
        typer.echo(f"brought home {count(len(result.pulled), 'research commit')} from Agnes")
        if result.stopped:
            state = rr.load(vault)
            typer.echo(f"stopped: {rr.stopped_summary(result.stopped, result.waiting)}")
            typer.echo(rr.stopped_fix(result.stopped, state["last_error"]))
        elif result.skipped:
            typer.echo(f"waited ({result.skipped}): the next tick tries again")

    @repo_app.command("preview")
    def cli_repo_preview(
        with_paths: bool = typer.Option(False, "--paths", help="List every file that would upload."),
        depth: int = typer.Option(2, "--depth", help="How many folder levels the counts group by."),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Show what would upload to Agnes from HEAD. Read-only: no network, no token, nothing written.

        Counts by folder, and with --paths every file. Works before linking and
        after, and follows privacy.sync_only.
        """
        import json as _json
        import os as _os

        from scout import paths as _paths
        from scout.kb.reader import resolve_reader
        from scout.repo_sync import RepoSyncError, preview

        try:
            result = preview(_paths.data_dir(), depth=depth, reader=resolve_reader(None, _os.environ))
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **result.to_json(with_paths=with_paths)}, indent=2, sort_keys=True))
            return
        for line in result.lines():
            typer.echo(line)
        if with_paths:
            typer.echo("Files:")
            for rel in result.paths:
                typer.echo(f"  {rel}")

    @repo_app.command("sync-only")
    def cli_repo_sync_only(
        accept: bool = typer.Option(
            False, "--accept", help="Pin the list in scout-config.yaml now. With no list there, lift the allowlist."
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Show this link's pinned privacy.sync_only next to scout-config.yaml's, or accept the config's.

        Editing the config can only narrow what uploads. Widening or removing the
        list takes --accept from you at the keyboard; a scheduled run is refused.
        """
        import json as _json

        from scout import paths as _paths
        from scout.kb.privacy import load_policy
        from scout.repo_sync import RepoSyncError, accept_sync_only, load_state

        vault = _paths.data_dir()
        try:
            if accept:
                _done(accept_sync_only(vault), as_json)
                return
            state = load_state(vault)
            if state is None:
                raise RepoSyncError("not_linked", "refused: this vault isn't linked; run scoutctl repo link")
        except RepoSyncError as e:
            _fail(e, as_json)
        config = load_policy(vault).sync_only
        if as_json:
            body = {"ok": True, "pinned": state.sync_only, "config": None if config is None else list(config)}
            typer.echo(_json.dumps(body, indent=2, sort_keys=True))
            return
        typer.echo("Pinned for this link: " + ("none" if state.sync_only is None else ", ".join(state.sync_only)))
        typer.echo("scout-config.yaml: " + ("no privacy.sync_only" if config is None else ", ".join(config)))

    @repo_app.command("unlink")
    def cli_repo_unlink(
        delete_remote: bool = typer.Option(
            False, "--delete-remote", help="Also delete the repository on Agnes (it can't be undone)."
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Forget the link on this computer: the commit map, the stored token and the mirror refs."""
        from scout import paths as _paths
        from scout.repo_sync import AgnesHost, RepoSyncError, load_state, load_token, unlink

        vault = _paths.data_dir()
        try:
            host = None
            if delete_remote:
                state = load_state(vault)
                if state is None:
                    raise RepoSyncError("not_linked", "refused: this vault isn't linked")
                host = AgnesHost(state.agnes_url, load_token(vault))
            result = unlink(vault, host, delete_remote=delete_remote)
        except RepoSyncError as e:
            _fail(e, as_json)
        _done(result, as_json)

    lease_app = typer.Typer(
        help="The Repository Writer Lease: runs take it, so this computer and Agnes never write at once."
    )
    repo_app.add_typer(lease_app, name="lease")

    def _lease_host() -> tuple[Path, AgnesHost]:
        from scout import paths as _paths
        from scout.repo_sync import AgnesHost, RepoSyncError, load_state, load_token

        vault = _paths.data_dir()
        state = load_state(vault)
        if state is None:
            raise RepoSyncError("not_linked", "this vault isn't linked; no lease is needed")
        return vault, AgnesHost(state.agnes_url, load_token(vault))

    def _run_id(run_id: str) -> str:
        from scout.repo_lease import RUN_ID_RE

        if not RUN_ID_RE.fullmatch(run_id):
            raise typer.BadParameter("letters, digits and . _ : - only, at most 120", param_hint="--run-id")
        return run_id

    @lease_app.command("acquire")
    def cli_repo_lease_acquire(
        run_id: str = typer.Option(
            ..., "--run-id", help="This run's id, e.g. scout-morning-briefing-20261025T0800-4242."
        ),
        what: str = typer.Option("scheduled run", "--what", help="What the run is, for the holder label Agnes shows."),
        pid: int = typer.Option(0, "--pid", help="The runner's PID, watched by the keepalive. Default: the parent."),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Take the lease for one scheduled run; the token goes to the lease file, never to stdout.

        Exit 0: held (or the vault isn't linked: exit 5). Exit 3: Agnes or
        another process holds it, so skip the run (lease_held). Exit 4: Agnes
        can't grant it now, so skip the run (lease_unavailable).
        """
        import json as _json
        import os as _os

        from scout import repo_lease
        from scout.repo_sync import RepoSyncError

        run_id = _run_id(run_id)
        try:
            vault, host = _lease_host()
            lease, notes = repo_lease.acquire_for_run(
                vault,
                host,
                run_id=run_id,
                what=what,
                pid=pid or _os.getppid(),
                wait_s=repo_lease.env_secs(repo_lease.SYNC_WAIT_SECS_ENV, repo_lease.DEFAULT_SYNC_WAIT_SECS),
                poll_s=repo_lease.env_secs(repo_lease.POLL_SECS_ENV, repo_lease.DEFAULT_POLL_SECS),
            )
        except RepoSyncError as e:
            if e.code == "not_linked":
                code, outcome = 5, "not_linked"
            elif e.code == repo_lease.HELD_CODE:
                code, outcome = 3, "lease_held"
            else:
                code, outcome = 4, "lease_unavailable"
            if as_json:
                typer.echo(_json.dumps({"ok": False, "outcome": outcome, "code": e.code, "message": e.message}))
            else:
                holder = f" Held by {repo_lease.holder_text(e)}." if e.code == repo_lease.HELD_CODE else ""
                typer.echo(f"lease: {outcome} ({e.code}): {e.message.rstrip('.')}.{holder}", err=True)
            raise typer.Exit(code) from e
        if as_json:
            typer.echo(_json.dumps({"ok": True, "outcome": "held", "notes": notes, **lease.public()}, sort_keys=True))
            return
        for note in notes:
            typer.echo(f"lease: {note}")
        typer.echo(
            f"lease: held by {lease.holder_label} (generation {lease.generation}, until {lease.expires_at})"
            + (", taken over from an expired holder" if lease.took_over else "")
        )

    @lease_app.command("keepalive")
    def cli_repo_lease_keepalive(
        run_id: str = typer.Option(..., "--run-id", help="The run whose lease to renew."),
        parent_pid: int = typer.Option(..., "--parent-pid", help="The runner's PID; when it is gone, release."),
    ) -> None:
        """Renew a run's lease every five minutes while its runner lives; release it if the runner dies first."""
        import signal

        from scout import repo_lease
        from scout.repo_sync import RepoSyncError

        run_id = _run_id(run_id)
        stopping: list[int] = []
        signal.signal(signal.SIGTERM, lambda signum, _frame: stopping.append(signum))
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
        try:
            vault, host = _lease_host()
        except RepoSyncError as e:
            typer.echo(f"lease keepalive: {e.message}", err=True)
            raise typer.Exit(4) from e
        why = repo_lease.keepalive(
            vault,
            host,
            run_id=run_id,
            parent_pid=parent_pid,
            renew_s=repo_lease.env_secs(repo_lease.RENEW_SECS_ENV, repo_lease.DEFAULT_RENEW_SECS),
            poll_s=repo_lease.env_secs(repo_lease.POLL_SECS_ENV, repo_lease.DEFAULT_POLL_SECS),
            log=lambda m: typer.echo(m, err=True),
            stop=lambda: bool(stopping),
        )
        typer.echo(f"lease keepalive: {why}", err=True)

    @lease_app.command("release")
    def cli_repo_lease_release(
        run_id: str = typer.Option(..., "--run-id", help="The run whose lease to give back."),
    ) -> None:
        """Give back a run's lease. Exit 0 also when there was none; 4 when Agnes can't be reached (it then expires)."""
        from scout import repo_lease
        from scout.repo_sync import RepoSyncError

        run_id = _run_id(run_id)
        try:
            vault, host = _lease_host()
            if repo_lease.release(vault, host, run_id):
                typer.echo(f"lease: released run {run_id}'s lease")
        except RepoSyncError as e:
            if e.code == "not_linked":
                return
            typer.echo(f"lease: release failed ({e.code}): {e.message}; Agnes lets it expire", err=True)
            raise typer.Exit(4) from e

    @lease_app.command("status")
    def cli_repo_lease_status(as_json: bool = typer.Option(False, "--json", help="Print JSON.")) -> None:
        """Who holds the lease, on Agnes and in this computer's lease file. Never the token."""
        import json as _json

        from scout import repo_lease
        from scout.repo_sync import RepoSyncError

        try:
            vault, host = _lease_host()
            local = repo_lease.load(vault)
            remote = host.lease_status()
        except RepoSyncError as e:
            _fail(e, as_json)
        doc = {"ok": True, "agnes": remote, "local": local.public() if local else None}
        if as_json:
            typer.echo(_json.dumps(doc, indent=2, sort_keys=True, default=str))
            return
        if remote.get("held") and not remote.get("expired"):
            typer.echo(
                f"Agnes: held by {remote.get('holder_kind')} ({remote.get('holder_label') or '-'}), "
                f"generation {remote.get('generation')}, until {remote.get('expires_at')}"
            )
        else:
            typer.echo("Agnes: free" + (" (the last lease expired)" if remote.get("expired") else ""))
        typer.echo(f"Pushes need the lease: {'yes' if remote.get('enforced') else 'not yet'}")
        if local:
            typer.echo(
                f"This computer: {local.owner} {local.run_id} (pid {local.pid}){' — LOST' if local.lost else ''}"
            )


_register_repo()


def _register_hosted() -> None:
    hosted_app = typer.Typer(help="A briefing run by an agent on Agnes, from a clone of the notes.")
    app.add_typer(hosted_app, name="hosted")

    def _print(answer: dict[str, Any]) -> None:
        import json as _json

        typer.echo(_json.dumps(answer, ensure_ascii=False))
        if not answer["ok"]:
            raise typer.Exit(2)

    @hosted_app.command("prepare")
    def cli_hosted_prepare(
        step: str = typer.Option("", "--step", help="check, context, kb-filter or assemble: run them in this order."),
        vault: str = typer.Option("", "--vault", help="The folder with the clone of the notes."),
        out: str = typer.Option("", "--out", help="The folder to write to, outside the notes."),
        trial: bool = typer.Option(False, "--trial", help="A run that changes nothing. The only kind so far."),
        plugin_root: str = typer.Option("", "--plugin-root", help="The folder that holds Scout's phases/."),
    ) -> None:
        """Prepare a briefing on Agnes, one step per call; prints one JSON line: ok, step, next, message.

        Changes nothing in the notes except their git-ignored .scout-cache/. Exits 2 when a step is refused.
        """
        from scout.hosted.prepare import prepare

        _print(prepare(step, vault=vault, out=out, trial=trial, plugin_root=plugin_root))

    @hosted_app.command("finish")
    def cli_hosted_finish(
        out: str = typer.Option("", "--out", help="The output folder that prepare wrote to."),
        trial: bool = typer.Option(False, "--trial", help="A run that changes nothing. The only kind so far."),
    ) -> None:
        """Check the agent's briefing.md, actions.md and sources.json, and write posts/01.md and on from them.

        Prints one JSON line: ok, step, next, message. Exits 2 when something has to be corrected; no post is left
        then. Reads the notes in SCOUT_DATA_DIR and changes nothing in them.
        """
        from scout.hosted.finish import finish

        _print(finish(out=out, trial=trial))


_register_hosted()


def _register_delegate() -> None:
    delegate_app = typer.Typer(
        help="Mirrors for your own agents off this computer (#550): each delegate:<id> gets a filtered copy of "
        "the vault in its own private repository."
    )
    app.add_typer(delegate_app, name="delegate")

    def _fail(e: Exception, as_json: bool) -> NoReturn:
        import json as _json

        from scout.repo_sync import RepoSyncError

        assert isinstance(e, RepoSyncError)
        if as_json:
            typer.echo(_json.dumps({"ok": False, "code": e.code, "message": e.message}, indent=2))
        else:
            typer.echo(e.message, err=True)
        raise typer.Exit(2) from e

    def _say(result: object, as_json: bool) -> None:
        import json as _json

        from scout.delegate_mirror import Result

        assert isinstance(result, Result)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **result.to_json()}, indent=2, sort_keys=True))
            return
        r = result
        if r.action in ("link", "sync", "preview"):
            if r.unchanged:
                typer.echo(f"{r.delegate}: up to date")
            else:
                verb = "would hold" if r.action == "preview" else "pushed a mirror commit with"
                typer.echo(
                    f"{r.delegate}: {verb} {count(r.files, 'file')}; {r.withheld} withheld"
                    + (f", {r.left_out} left out after redaction" if r.left_out else "")
                    + (
                        f"; {count(r.redacted_lines, 'line')} removed from {count(r.redacted_files, 'file')}"
                        if r.redacted_files
                        else ""
                    )
                )
        for note in r.notes:
            typer.echo(note)

    @delegate_app.command("link")
    def cli_delegate_link(
        delegate: str = typer.Argument(..., help="The delegate id, as listed under privacy.delegates."),
        remote: str = typer.Option(
            "", "--remote", help="Its private GitHub repository (https://github.com/<owner>/<repo>) or a local path."
        ),
        create_repo: str | None = typer.Option(
            None, "--create-repo", help="Create this private GitHub repository (owner/name) with gh and use it."
        ),
        confirm_account_unshared: bool = typer.Option(
            False,
            "--confirm-account-unshared",
            help="You confirm that only you use the agent's account: no team bot, shared handle or shared channel.",
        ),
        replace_remote: bool = typer.Option(
            False, "--replace-remote", help="The remote has history: start it over with one mirror commit."
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Link a delegate to its own private repository and push its first mirror.

        The mirror holds what scoutctl kb shows that delegate, with the lines that
        name or link a note it can't see removed. Run scoutctl delegate preview first.
        """
        from scout import paths as _paths
        from scout.delegate_mirror import link
        from scout.repo_sync import RepoSyncError

        try:
            result = link(
                _paths.data_dir(),
                delegate,
                remote,
                account_unshared=confirm_account_unshared,
                replace_remote=replace_remote,
                create_repo=create_repo,
            )
        except RepoSyncError as e:
            _fail(e, as_json)
        _say(result, as_json)

    @delegate_app.command("sync")
    def cli_delegate_sync(
        delegate: str | None = typer.Argument(None, help="One delegate id. Omit with --all."),
        all_: bool = typer.Option(False, "--all", help="Every linked delegate; one failing doesn't stop the rest."),
        if_moved: bool = typer.Option(
            False,
            "--if-moved",
            help="With --all: only delegates whose mirror may be behind (HEAD moved, or the last sync failed).",
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Push a new mirror commit when the vault's HEAD changed what the delegate may see.

        Scheduled runs call `sync --all` when they finish, and the schedule tick
        calls `sync --all --if-moved` at most every 15 minutes. A failure is
        recorded for run health and doctor, never failing the run.
        """
        import json as _json

        from scout import paths as _paths
        from scout.delegate_mirror import sync, sync_all
        from scout.repo_sync import RepoSyncError

        if (delegate is None) == (not all_) or (if_moved and not all_):
            typer.echo(
                "scoutctl delegate sync: name one delegate, or pass --all (and --if-moved only with --all)", err=True
            )
            raise typer.Exit(2)
        if delegate is not None:
            try:
                result = sync(_paths.data_dir(), delegate)
            except RepoSyncError as e:
                _fail(e, as_json)
            _say(result, as_json)
            return
        try:
            done, failed = sync_all(_paths.data_dir(), only_moved=if_moved)
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            doc = {
                "ok": not failed,
                "synced": [r.to_json() for r in done],
                "failed": {k: {"code": err.code, "message": err.message} for k, err in failed.items()},
            }
            typer.echo(_json.dumps(doc, indent=2, sort_keys=True))
        else:
            for r in done:
                _say(r, False)
            for k, err in failed.items():
                typer.echo(f"{k}: {err.message}", err=True)
        if failed:
            raise typer.Exit(2)

    @delegate_app.command("preview")
    def cli_delegate_preview(
        delegate: str = typer.Argument(..., help="The delegate id, as listed under privacy.delegates."),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Show what a sync of HEAD would put in the delegate's mirror. Writes nothing; no network."""
        from scout import paths as _paths
        from scout.delegate_mirror import preview
        from scout.repo_sync import RepoSyncError

        try:
            result = preview(_paths.data_dir(), delegate)
        except RepoSyncError as e:
            _fail(e, as_json)
        _say(result, as_json)

    @delegate_app.command("init")
    def cli_delegate_init(
        clone: Path | None = typer.Option(  # noqa: B008
            None, "--clone", help="The mirror clone (default: $SCOUT_DATA_DIR, else this folder or one above it)."
        ),
        inbox: Path | None = typer.Option(  # noqa: B008
            None, "--inbox", help="The agent's clone of its inbox repository, where scoutctl inbox propose writes."
        ),
        print_env: bool = typer.Option(
            False,
            "--print-env",
            help='Print only shell exports, for: e=$(scoutctl delegate init --print-env) && eval "$e".',
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Set up the agent's side of a delegate mirror: run in its clone, on the agent's platform.

        Checks the clone, its config and this engine, reads once as the delegate,
        and writes the environment Scout needs here inside the clone's .git (never
        the tree). Safe to run again; the mirror's AGENTS.md says when.
        """
        import json as _json

        from scout.delegate_agent import init
        from scout.repo_sync import RepoSyncError

        try:
            result = init(clone, inbox=inbox)
        except Exception as e:  # every failure exits 2, so `e=$(... --print-env) && eval "$e"` loads nothing
            failure = e if isinstance(e, RepoSyncError) else RepoSyncError("init_failed", f"refused: {e}")
            if print_env:
                typer.echo(failure.message, err=True)
                raise typer.Exit(2) from e
            _fail(failure, as_json)
        if print_env:
            for note in result.notes:
                typer.echo(f"scoutctl delegate init: {note}", err=True)
            typer.echo(result.exports(), nl=False)
            return
        if as_json:
            typer.echo(_json.dumps({"ok": True, **result.to_json()}, indent=2, sort_keys=True))
            return
        typer.echo(f"{result.clone} is {result.delegate}'s mirror; {count(result.files, 'file')} visible to it")
        for note in result.notes:
            typer.echo(f"warning: {note}")
        if result.env_file:
            typer.echo(f"wrote {result.env_file}")
        typer.echo('load it in each task with: e=$(scoutctl delegate init --print-env) && eval "$e"')

    @delegate_app.command("status")
    def cli_delegate_status(
        as_json: bool = typer.Option(
            False,
            "--json",
            help="Print the versioned status document the app reads (scout/delegate_status.py). Read-only; "
            "a state it can't trust shows in it rather than failing.",
        ),
    ) -> None:
        """List the linked delegates: remote, last sync and the vault commit it mirrors."""
        import json as _json
        import os as _os

        from scout import paths as _paths
        from scout.delegate_mirror import load_links
        from scout.repo_sync import RepoSyncError

        if as_json:
            from scout.delegate_status import report

            typer.echo(_json.dumps(report(_paths.data_dir(), env=_os.environ), indent=2, sort_keys=True))
            return
        try:
            links = load_links(_paths.data_dir())
        except RepoSyncError as e:
            _fail(e, as_json)
        from scout.delegate_status import remote_text

        if not links:
            typer.echo("no delegate mirrors on this computer")
        for k, v in sorted(links.items()):
            key = "deploy key" if v.deploy_key_id is not None else "no deploy key"
            if v.stale_key_ids:
                key += f", {count(len(v.stale_key_ids), 'old key')} still live (scoutctl delegate key {k} retries)"
            synced = f"last sync {v.last_sync or 'never'}; vault {(v.last_vault or '-')[:12]}"
            typer.echo(f"{k}: {remote_text(v.remote, _os.environ)}; {key}; {synced}")

    @delegate_app.command("key")
    def cli_delegate_key(
        delegate: str = typer.Argument(..., help="The delegate id."),
        rotate: bool = typer.Option(False, "--rotate", help="Replace the agent's deploy key with a new one."),
        revoke: bool = typer.Option(False, "--revoke", help="Delete the agent's deploy key: it can't fetch any more."),
        inbox: bool = typer.Option(
            False, "--inbox", help="The key the agent pushes proposals to its inbox with (writable, the inbox only)."
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Give the agent a read-only deploy key on its mirror repository (or rotate or revoke it).

        With --inbox, the key is for its inbox repository instead, and can push there.

        The private key is kept in ~/.scout-secrets/delegate-mirrors/ for you to
        put in the agent's secret store; the command prints where, and how the
        agent clones with it.
        """
        from scout import paths as _paths
        from scout.delegate_mirror import deploy_key
        from scout.repo_sync import RepoSyncError

        if rotate and revoke:
            typer.echo("scoutctl delegate key: pass --rotate or --revoke, not both", err=True)
            raise typer.Exit(2)
        if inbox:
            from scout import delegate_inbox

            try:
                inbox_result = delegate_inbox.deploy_key(_paths.data_dir(), delegate, rotate=rotate, revoke=revoke)
            except RepoSyncError as e:
                _fail(e, as_json)
            _say_inbox(inbox_result, as_json)
            return
        try:
            result = deploy_key(_paths.data_dir(), delegate, rotate=rotate, revoke=revoke)
        except RepoSyncError as e:
            _fail(e, as_json)
        _say(result, as_json)

    @delegate_app.command("push-token")
    def cli_delegate_push_token(
        token_file: Path | None = typer.Option(
            None, "--token-file", help="A file holding the token. Default: ask for it."
        ),
    ) -> None:
        """Store a GitHub token this computer pushes the mirrors with, instead of git's own login.

        Make it fine-grained: contents read and write on the mirror repositories
        only. It is kept in ~/.scout-secrets/delegate-mirrors/, never in the vault.
        """
        from scout import paths as _paths
        from scout.delegate_mirror import push_token_path, save_push_token
        from scout.repo_sync import RepoSyncError

        vault = _paths.data_dir()
        try:
            if token_file is not None:
                token = token_file.expanduser().read_text(encoding="utf-8")
            else:
                token = typer.prompt("GitHub token for the delegate mirrors", hide_input=True)
            save_push_token(vault, token)
        except RepoSyncError as e:
            _fail(e, False)
        except OSError as e:
            _fail(RepoSyncError("token_missing", f"refused: can't read {token_file}: {e}"), False)
        typer.echo(f"stored at {push_token_path(vault)}")

    @delegate_app.command("trust-state")
    def cli_delegate_trust_state(
        confirm: list[str] = typer.Option(  # noqa: B008
            [], "--confirm", help="A delegate id whose link you checked (once per link), instead of the prompt."
        ),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Check every link in a state file whose signature doesn't match, and sign it again (the owner only).

        Each delegate and its remote are shown and must be confirmed: at a
        terminal by typing the delegate id, otherwise with --confirm <id> per link.
        """
        import sys as _sys

        from scout import paths as _paths
        from scout.delegate_mirror import trust_state
        from scout.repo_sync import RepoSyncError

        confirmed = set(confirm)

        def ask(delegate: str, remote: str) -> bool:
            if confirmed:
                return delegate in confirmed
            if not _sys.stdin.isatty():
                return False
            typer.echo(f"{delegate} -> {remote}")
            return typer.prompt(f"Type {delegate} to trust this link", default="", show_default=False) == delegate

        try:
            result = trust_state(_paths.data_dir(), confirm=ask)
        except RepoSyncError as e:
            _fail(e, as_json)
        _say(result, as_json)

    @delegate_app.command("inbox")
    def cli_delegate_inbox(
        delegate: str = typer.Argument(..., help="The delegate id."),
        remote: str = typer.Option(
            "", "--remote", help="Its private inbox repository (https://github.com/<owner>/<repo>) or a local path."
        ),
        create_repo: str | None = typer.Option(
            None, "--create-repo", help="Create this private GitHub repository (owner/name), Actions off, and use it."
        ),
        reset: bool = typer.Option(
            False, "--reset", help="After inbox_rewritten: take the inbox's main as it is now. Pushes nothing."
        ),
        unlink: bool = typer.Option(False, "--unlink", help="Forget the inbox and revoke its key. The repo stays."),
        expire_after: str | None = typer.Option(
            None, "--expire-after", help="Reject what has waited this long for your review, such as 30d (1 to 365)."
        ),
        no_expiry: bool = typer.Option(False, "--no-expiry", help="Let proposals wait until you decide (the default)."),
        confirm: bool = typer.Option(False, "--confirm", help="With --reset: don't ask."),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Link a delegate to its inbox: a private repository its agent pushes proposals to (#550 V4).

        The repository is bound by GitHub's own ids and checked before every pull:
        private, no collaborators, no deploy key but the agent's, not a fork, GitHub Actions and Pages off.

        --expire-after sets how long this agent's proposals wait for you before Scout rejects them. It never
        accepts one. The limit is kept where a scheduled run can't write it.
        """
        import sys as _sys

        from scout import delegate_inbox
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        if sum(map(bool, (remote or create_repo, reset, unlink, expire_after is not None, no_expiry))) != 1:
            typer.echo(
                "scoutctl delegate inbox: pass --remote or --create-repo, or one of --reset, --unlink, --expire-after "
                "and --no-expiry",
                err=True,
            )
            raise typer.Exit(2)
        if expire_after is not None or no_expiry:
            _set_expiry(delegate, expire_after, as_json)
            return

        def ask(name: str, main: str) -> bool:
            if confirm:
                return True
            if not _sys.stdin.isatty():
                return False
            typer.echo(f"{name}'s inbox main is now {main}")
            return typer.prompt(f"Type {name} to build on it", default="", show_default=False) == name

        vault = _paths.data_dir()
        try:
            if reset:
                result = delegate_inbox.reset(vault, delegate, confirm=ask)
            elif unlink:
                result = delegate_inbox.unlink(vault, delegate)
            else:
                result = delegate_inbox.link(vault, delegate, remote, create_repo=create_repo)
        except RepoSyncError as e:
            _fail(e, as_json)
        _say_inbox(result, as_json)

    def _set_expiry(delegate: str, after: str | None, as_json: bool) -> None:
        import json as _json
        import os

        from scout import delegate_inbox
        from scout import paths as _paths
        from scout.kb import delegate_expiry
        from scout.repo_sync import RepoSyncError

        vault = _paths.data_dir()
        days = _days(after) if after is not None else None
        try:
            if delegate not in delegate_inbox.load_state(vault).inboxes:
                raise RepoSyncError("not_linked", f"refused: {delegate} has no inbox on this computer")
            if after is not None and days is None:
                raise RepoSyncError("bad_arguments", "refused: --expire-after takes a number of days, such as 30d")
            try:
                delegate_expiry.set_limit(vault, delegate, days, os.environ)
            except (PermissionError, ValueError, OSError) as e:
                raise RepoSyncError("expiry_not_set", f"refused: {e}") from e
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, "delegate": delegate, "expire_after_days": days}, sort_keys=True))
        elif days is None:
            typer.echo(f"{delegate}'s proposals wait until you decide")
        else:
            typer.echo(f"{delegate}'s proposals are rejected once they have waited {days} days for your review")

    def _trust(delegate: str, repo: Path | None, on: bool) -> None:
        import os

        from scout.kb import delegate_trust
        from scout.kb.privacy import load_policy
        from scout.kb.reader import is_delegate_id

        verb = "trust" if on else "untrust"
        if not is_delegate_id(delegate):
            typer.echo(f"scoutctl delegate {verb}: {delegate!r} isn't a delegate id", err=True)
            raise typer.Exit(2)
        vault = _query_vault(repo)
        if vault is None:
            typer.echo(
                f"scoutctl delegate {verb}: no Scout vault is configured on this machine (pass --repo)", err=True
            )
            raise typer.Exit(2)
        try:
            changed = (delegate_trust.grant if on else delegate_trust.revoke)(vault, delegate, os.environ)
        except (PermissionError, OSError) as e:
            typer.echo(f"scoutctl delegate {verb}: {e}", err=True)
            raise typer.Exit(2) from None
        rule = load_policy(vault).delegate(f"delegate:{delegate}")
        if on:
            typer.echo(f"{delegate}: trusted to read as you" + ("" if changed else " (already was)"))
            if rule is None or rule.profile != "owner":
                typer.echo(
                    f"{delegate} reads as a plain delegate until scout-config.yaml gives it "
                    f"privacy.delegates.{delegate}.profile: owner"
                )
        else:
            typer.echo(f"{delegate}: " + ("no longer trusted to read as you" if changed else "wasn't trusted"))

    @delegate_app.command("trust")
    def cli_delegate_trust(
        delegate: str = typer.Argument(..., help="The delegate id, as listed under privacy.delegates."),
        repo: Path | None = typer.Option(None, "--repo", help="The vault (default: the configured one)."),
    ) -> None:
        """Let a delegate with profile: owner read as you (the owner only).

        ``profile: owner`` in scout-config.yaml takes effect only with this grant, kept in the owner store where a
        scheduled run can't write it. Its private notes and kept-home (local_only_add) paths become visible to
        that agent from the next request; list paths it must never see under its ``never:`` globs.
        """
        _trust(delegate, repo, True)

    @delegate_app.command("untrust")
    def cli_delegate_untrust(
        delegate: str = typer.Argument(..., help="The delegate id."),
        repo: Path | None = typer.Option(None, "--repo", help="The vault (default: the configured one)."),
    ) -> None:
        """Withdraw the grant `delegate trust` gave: from the next request it reads as a plain delegate."""
        _trust(delegate, repo, False)

    @delegate_app.command("unlink")
    def cli_delegate_unlink(
        delegate: str = typer.Argument(..., help="The delegate id."),
        as_json: bool = typer.Option(False, "--json", help="Print JSON."),
    ) -> None:
        """Forget a delegate's mirror on this computer and revoke its deploy key. The repository stays."""
        from scout import paths as _paths
        from scout.delegate_mirror import unlink
        from scout.repo_sync import RepoSyncError

        try:
            result = unlink(_paths.data_dir(), delegate)
        except RepoSyncError as e:
            _fail(e, as_json)
        _say(result, as_json)


_register_delegate()


def _days(text: str) -> int | None:
    """``30d`` (or ``30``) as a number of days; None when it isn't one."""
    import re

    m = re.fullmatch(r"([0-9]{1,5})d?", text.strip())
    return int(m.group(1)) if m else None


def _say_inbox(result: object, as_json: bool) -> None:
    import json as _json

    from scout.delegate_inbox import Result

    assert isinstance(result, Result)
    if as_json:
        typer.echo(_json.dumps({"ok": True, **result.to_json()}, indent=2, sort_keys=True))
        return
    r = result
    if r.action == "inbox-pull":
        refused = sum(r.refused.values())
        line = f"{r.delegate}: took {len(r.taken)}"
        line += (
            f", refused {refused} ({', '.join(f'{k} {v}' for k, v in sorted(r.refused.items()))})" if refused else ""
        )
        line += f", {r.already} taken before" if r.already else ""
        typer.echo(line)
    for note in r.notes:
        typer.echo(note)


def _register_inbox() -> None:
    inbox_app = typer.Typer(
        help="Delegates' inboxes (#550 V4): an agent proposes a change, the laptop pulls it. The agent's side is "
        "inbox propose; the owner's is inbox pull."
    )
    app.add_typer(inbox_app, name="inbox")
    propose_app = typer.Typer(help="Propose a change from a delegate's agent, in its inbox clone.")
    inbox_app.add_typer(propose_app, name="propose")

    def _fail(e: Exception, as_json: bool) -> NoReturn:
        import json as _json

        from scout.repo_sync import RepoSyncError

        assert isinstance(e, RepoSyncError)
        if as_json:
            typer.echo(_json.dumps({"ok": False, "code": e.code, "message": e.message}, indent=2))
        else:
            typer.echo(e.message, err=True)
        raise typer.Exit(2) from e

    def _propose(kind: str, body: dict[str, object], inbox: Path | None, push: bool, as_json: bool) -> None:
        import json as _json

        from scout.delegate_inbox import propose
        from scout.repo_sync import RepoSyncError

        try:
            out = propose(kind, body, inbox=inbox, push=push)
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **out.to_json()}, indent=2, sort_keys=True))
            return
        typer.echo(f"proposed {out.id} ({out.path}){', pushed' if out.pushed else ''}")
        for note in out.notes:
            typer.echo(note)

    inbox_opt = typer.Option(None, "--inbox", help="The inbox clone (default: $SCOUT_INBOX_DIR, from delegate init).")
    push_opt = typer.Option(False, "--push", help="Push it to the inbox now.")
    json_opt = typer.Option(False, "--json", help="Print JSON.")

    @propose_app.command("observation")
    def cli_inbox_propose_observation(
        text: str = typer.Option(..., "--text", help="What the agent noticed (up to 4000 characters)."),
        about: str | None = typer.Option(None, "--about", help="What it is about: a name or slug (one line)."),
        source: str | None = typer.Option(None, "--source", help="Where it came from: a URL or a note (one line)."),
        inbox: Path | None = inbox_opt,
        push: bool = push_opt,
        as_json: bool = json_opt,
    ) -> None:
        """Propose an observation. The owner's Scout reviews it; nothing is applied from it automatically."""
        body: dict[str, object] = {"text": text}
        if about is not None:
            body["about"] = about
        if source is not None:
            body["source"] = source
        _propose("observation", body, inbox, push, as_json)

    @propose_app.command("action")
    def cli_inbox_propose_action(
        op: str = typer.Argument(..., help="mark-done | snooze | add-comment | set-estimate | set-block | clear-block"),
        tag: str = typer.Option(..., "--tag", help="The item's [#TAG], without the brackets."),
        date: str = typer.Option(..., "--date", help="The daily file's date, YYYY-MM-DD."),
        undo: bool = typer.Option(False, "--undo", help="mark-done: mark it not done."),
        until: str | None = typer.Option(None, "--until", help="snooze: until YYYY-MM-DD."),
        comment: str | None = typer.Option(None, "--comment", help="add-comment: one line."),
        minutes: int | None = typer.Option(None, "--minutes", help="set-estimate: 1-1440."),
        kind: str | None = typer.Option(None, "--kind", help="set-estimate: the kind of work (one word)."),
        day: str | None = typer.Option(None, "--day", help="set-block: YYYY-MM-DD."),
        start: str | None = typer.Option(None, "--start", help="set-block: HH:MM."),
        end: str | None = typer.Option(None, "--end", help="set-block: HH:MM."),
        inbox: Path | None = inbox_opt,
        push: bool = push_opt,
        as_json: bool = json_opt,
    ) -> None:
        """Propose a change to one action item, addressed by its [#TAG] in one day's file."""
        given = {
            "undo": undo or None,
            "until": until,
            "comment": comment,
            "minutes": minutes,
            "kind": kind,
            "day": day,
            "start": start,
            "end": end,
        }
        args = {k: v for k, v in given.items() if v is not None}
        _propose("action_item_op", {"op": op, "tag": tag, "date": date, "args": args}, inbox, push, as_json)

    @propose_app.command("note-edit")
    def cli_inbox_propose_note_edit(
        path: str = typer.Option(..., "--path", help="The note, as knowledge-base/<folders>/<name>.md."),
        old: list[str] | None = typer.Option(None, "--old", help="Exact text now in the note (repeat per edit)."),
        new: list[str] | None = typer.Option(None, "--new", help="Its replacement, '' to delete (one per --old)."),
        edits_file: Path | None = typer.Option(
            None, "--edits-file", help='A JSON list of {"old": ..., "new": ...} in place of --old/--new.'
        ),
        reason: str | None = typer.Option(None, "--reason", help="Why, for the owner (one line)."),
        inbox: Path | None = inbox_opt,
        push: bool = push_opt,
        as_json: bool = json_opt,
    ) -> None:
        """Propose exact replacements in a note this delegate's mirror shows. The owner reviews each one.

        Every old text must be in the note as the mirror shows it, exactly once,
        below its frontmatter. Nothing is applied until the owner accepts it.
        """
        import json as _json

        from scout.repo_sync import RepoSyncError

        olds, news = old or [], new or []
        if edits_file is not None:
            if olds or news:
                _fail(RepoSyncError("bad_arguments", "refused: give --edits-file or --old/--new, not both"), as_json)
            try:
                edits: object = _json.loads(edits_file.read_text(encoding="utf-8"))
            except (OSError, ValueError) as e:
                _fail(RepoSyncError("bad_arguments", f"refused: {edits_file} isn't readable JSON ({e})"), as_json)
        elif len(olds) != len(news) or not olds:
            _fail(RepoSyncError("bad_arguments", "refused: give one --new for each --old, at least one"), as_json)
        else:
            edits = [{"old": o, "new": n} for o, n in zip(olds, news, strict=True)]
        body: dict[str, object] = {"path": path, "edits": edits}
        if reason is not None:
            body["reason"] = reason
        _propose("note_edit", body, inbox, push, as_json)

    @propose_app.command("document")
    def cli_inbox_propose_document(
        document: str = typer.Option(..., "--document", help="Its own id: lower-case letters, digits and hyphens."),
        title: str = typer.Option(..., "--title", help="Its title (one line)."),
        revision: int = typer.Option(..., "--revision", help="Its revision number, higher each time it changes."),
        text_file: Path = typer.Option(
            ..., "--text-file", help="The document as Markdown, up to 100,000 characters ('-' for stdin)."
        ),
        url: str | None = typer.Option(None, "--url", help="Its web address."),
        inbox: Path | None = inbox_opt,
        push: bool = push_opt,
        as_json: bool = json_opt,
    ) -> None:
        """Propose a copy of a whole document. Accepted, it is one note; a higher revision of it replaces that note."""
        from scout.repo_sync import RepoSyncError

        try:
            data = typer.get_binary_stream("stdin").read() if str(text_file) == "-" else text_file.read_bytes()
            text = data.decode("utf-8")
        except (OSError, UnicodeDecodeError) as e:
            _fail(RepoSyncError("bad_arguments", f"refused: {text_file} isn't readable UTF-8 text ({e})"), as_json)
        body: dict[str, object] = {"document": document, "title": title, "revision": revision, "text": text}
        if url is not None:
            body["url"] = url
        _propose("document", body, inbox, push, as_json)

    @inbox_app.command("pull")
    def cli_inbox_pull(
        delegate: str | None = typer.Argument(None, help="One delegate id. Omit with --all."),
        all_: bool = typer.Option(False, "--all", help="Every linked inbox; one failing doesn't stop the rest."),
        as_json: bool = json_opt,
    ) -> None:
        """Take new proposals from the delegates' inboxes into .scout-inbox/agents/ (the owner's computer).

        Each is checked, recorded under this computer's signature, copied, then
        removed from the inbox. Nothing is applied and nothing is committed here.
        """
        import json as _json

        from scout import delegate_inbox
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        if (delegate is None) == (not all_):
            typer.echo("scoutctl inbox pull: name one delegate, or pass --all", err=True)
            raise typer.Exit(2)
        vault = _paths.data_dir()
        if delegate is not None:
            try:
                result = delegate_inbox.pull(vault, delegate)
            except RepoSyncError as e:
                _fail(e, as_json)
            _say_inbox(result, as_json)
            return
        try:
            results = delegate_inbox.pull_all(vault)
        except RepoSyncError as e:
            _fail(e, as_json)
        failed = [r for r in results if isinstance(r, RepoSyncError)]
        if as_json:
            typer.echo(
                _json.dumps(
                    [
                        {"ok": False, "delegate": r.detail.get("delegate"), "code": r.code, "message": r.message}
                        if isinstance(r, RepoSyncError)
                        else {"ok": True, **r.to_json()}
                        for r in results
                    ],
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            for r in results:
                if isinstance(r, RepoSyncError):
                    typer.echo(f"{r.detail.get('delegate')}: {r.message}", err=True)
                else:
                    _say_inbox(r, False)
            if not results:
                typer.echo("no delegate inboxes on this computer")
        if failed:
            raise typer.Exit(2)

    @inbox_app.command("sync")
    def cli_inbox_sync(as_json: bool = json_opt) -> None:
        """Pull every inbox, commit the ledgers, then apply what was taken (the schedule tick starts this).

        The owner's, outside any run. The session lock is held only to commit and apply, for about a minute at
        most; a live run makes it wait for the next tick.
        """
        import json as _json

        from scout import delegate_inbox_sync
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        try:
            result = delegate_inbox_sync.sync(_paths.data_dir())
        except RepoSyncError as e:
            _fail(e, as_json)
        except Exception as e:  # never a traceback from the tick's own step
            _fail(RepoSyncError("sync_failed", f"refused: the inbox sync failed ({type(e).__name__}: {e})"), as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **result.to_json()}, indent=2, sort_keys=True))
            return
        for row in result.pulled + result.applied:
            typer.echo(_json.dumps(row, sort_keys=True))
        if result.ledger_commit:
            typer.echo(f"committed the ledgers: {result.ledger_commit}")
        if result.skipped:
            typer.echo(f"commits and applies waited: {result.skipped}")
        for note in result.notes:
            typer.echo(note)

    @inbox_app.command("apply")
    def cli_inbox_apply(
        delegate: str | None = typer.Argument(None, help="One delegate id. Omit with --all."),
        all_: bool = typer.Option(False, "--all", help="Every delegate with taken proposals."),
        as_json: bool = json_opt,
    ) -> None:
        """Apply the action-item proposals inbox pull took, each at most once (the owner's computer).

        Only a copy whose bytes match what the pull recorded is applied, only to an
        item the delegate's mirror showed it and still would, within daily limits.
        Each applied change can be undone with: scoutctl inbox revert <ULID>.
        """
        import json as _json

        from scout import delegate_apply
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        if (delegate is None) == (not all_):
            typer.echo("scoutctl inbox apply: name one delegate, or pass --all", err=True)
            raise typer.Exit(2)
        vault = _paths.data_dir()
        try:
            results = (
                [delegate_apply.apply(vault, delegate)] if delegate is not None else delegate_apply.apply_all(vault)
            )
        except RepoSyncError as e:
            _fail(e, as_json)
        except Exception as e:  # as --all does per delegate: a failure is a refusal, never a traceback
            _fail(
                RepoSyncError("apply_failed", f"refused: {delegate}'s apply failed ({type(e).__name__}: {e})"), as_json
            )
        failed = [r for r in results if isinstance(r, RepoSyncError)]
        if as_json:
            typer.echo(
                _json.dumps(
                    [
                        {"ok": False, "delegate": r.detail.get("delegate"), "code": r.code, "message": r.message}
                        if isinstance(r, RepoSyncError)
                        else {"ok": True, **r.to_json()}
                        for r in results
                    ],
                    indent=2,
                    sort_keys=True,
                )
            )
        else:
            for r in results:
                if isinstance(r, RepoSyncError):
                    typer.echo(f"{r.detail.get('delegate')}: {r.message}", err=True)
                    continue
                counts = ", ".join(f"{k} {v}" for k, v in r.counts().items()) or "nothing new"
                typer.echo(f"{r.delegate}: {counts}")
                for note in r.notes:
                    typer.echo(note)
        if failed:
            raise typer.Exit(2)

    @inbox_app.command("revert")
    def cli_inbox_revert(
        ulid: str = typer.Argument(..., help="The proposal's ULID, as inbox apply --json lists it."),
        as_json: bool = json_opt,
    ) -> None:
        """Put back a task a delegate's applied proposal changed, if nothing changed it since (the owner only)."""
        from scout import delegate_apply
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        try:
            delegate = delegate_apply.revert(_paths.data_dir(), ulid)
        except RepoSyncError as e:
            _fail(e, as_json)
        typer.echo(f'{{"ok": true, "delegate": "{delegate}", "reverted": "{ulid}"}}' if as_json else
                   f"reverted {delegate}'s {ulid}")  # fmt: skip

    # ----- inbox review (#550 V4b2): the owner reads, accepts, rejects and promotes agents' text -----------------

    review_app = typer.Typer(
        help="What agents proposed that waits for you: observations, documents, note edits and held comments (the "
        "owner only).",
        invoke_without_command=True,
    )
    inbox_app.add_typer(review_app, name="review")

    def _show_item(item: object, *, whole: bool = True) -> None:
        from scout.delegate_review import Item, shown

        assert isinstance(item, Item)
        what = item.kind if item.op is None else f"{item.kind} {item.op} [#{item.tag}] {item.date}"
        when = f"{item.status}, proposed {item.proposed}"
        typer.echo(f"{item.ulid}  FROM AGENT delegate-{item.delegate}  {what}  ({when})")
        note_edit = item.kind == "note_edit"
        if item.about:
            typer.echo(f"  {'note' if note_edit else 'about'}: {item.about}")
        if item.source:
            typer.echo(f"  {'reason' if note_edit else 'source'}: {item.source}")
        if note_edit:
            from scout.delegate_review import readers_text

            typer.echo(f"  who reads the note now: {readers_text(item.audience)}")
        if item.look_alikes:
            typer.echo(f"  LOOK-ALIKE WORDS (mixed or other scripts): {', '.join(map(shown, item.look_alikes))}")
        lines = item.text.split("\n")
        cut = None if whole or item.kind != "document" else 40  # the list shows a long document's start
        for line in lines[:cut]:
            typer.echo(f"  | {line}")
        if cut is not None and len(lines) > cut:
            typer.echo(f"  ({count(len(lines) - cut, 'more line')}; accept shows the whole document first)")

    _GROUPS = {
        "private_note": "Observations, each kept as a private note",
        "comment": "Comments on today's tasks",
        "op": "Changes to today's tasks, over the daily limit",
    }
    _HOLD_WORDS = {
        "look_alikes": "a look-alike word",
        "escaped": "unusual characters",
        "long": "a long text",
        "secret_like": "what looks like a password or key",
        "claim_marks": "a verification mark, a citation or a web address as its source",
        "angle_bracket": "a < in the comment",
        "duplicate": "the same text as another",
        "burst": "one of many sent within an hour",
        "warm_up": "you have decided fewer than 10 of this agent's proposals one at a time",
    }

    def _show_row(c: object) -> None:
        from scout.delegate_holds import Classed

        assert isinstance(c, Classed)
        item = c.item
        what = f"{item.op} [#{item.tag}] " if item.op is not None else ""
        if c.args:
            what += "(" + ", ".join(f"{k} {v}" for k, v in sorted(c.args.items())) + ") "
        about = f"{item.about}: " if item.about else ""
        on = f"  (on: {c.task})" if c.landing == "comment" and c.task else ""
        more = "  (more text)" if c.more_text else ""
        typer.echo(f"  {item.ulid}  FROM AGENT delegate-{item.delegate}  {what}{about}{c.first_line}{on}{more}")

    def _show_why(c: object) -> None:
        from scout.delegate_holds import Classed

        assert isinstance(c, Classed)
        if c.task:
            typer.echo(f"  task: {c.task}")
        if c.args:
            typer.echo("  sets: " + ", ".join(f"{k} {v}" for k, v in sorted(c.args.items())))
        if c.landing == "edit":
            typer.echo("  not in a batch: an edit to a note is accepted one at a time")
        elif c.landing == "document":
            typer.echo("  not in a batch: a document is accepted one at a time")
        elif not c.bulk:
            typer.echo("  can only be rejected: it is for an earlier day's file")
        elif c.holds:
            typer.echo(f"  not in a batch: {'; '.join(_HOLD_WORDS[h] for h in c.holds)}")

    def _typed(ulid: str, confirm: str | None, what: str, name: str = "ULID") -> str | None:
        """--confirm, or the ULID (or another ``name``) typed at a terminal; never a bare flag."""
        import sys

        if confirm is not None or not sys.stdin.isatty():
            return confirm
        return typer.prompt(f"To {what} it, type its {name}", default="", show_default=False)

    @review_app.callback()
    def cli_inbox_review(
        ctx: typer.Context,
        delegate: str | None = typer.Option(None, "--delegate", help="One delegate's items only."),
        accepted: bool = typer.Option(
            False, "--accepted", help="List the accepted observations instead (ids and times; promote acts on them)."
        ),
        digest: bool = typer.Option(
            False, "--digest", help="With --json: each item with where it would go and what holds it out of a batch."
        ),
        as_json: bool = json_opt,
    ) -> None:
        """List what waits for your review, with hidden characters shown as \\u{...}.

        What a batch can accept comes first, a line each. What needs a look of its own is shown in full.
        """
        import json as _json

        from scout import delegate_batches, delegate_review, research_review
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        if ctx.invoked_subcommand is not None:
            return
        if accepted:
            try:
                notes = delegate_review.accepted(_paths.data_dir(), delegate=delegate)
            except RepoSyncError as e:
                _fail(e, as_json)
            if as_json:
                typer.echo(_json.dumps([a.to_json() for a in notes], indent=2, sort_keys=True))
                return
            for a in notes:
                where = (f"promoted to {', '.join(a.promoted_to)}" if a.promoted_to else "promoted") if a.promoted \
                    else "private"  # fmt: skip
                typer.echo(f"{a.ulid}  FROM AGENT delegate-{a.delegate}  {a.note}  ({where})")
            if not notes:
                typer.echo("No accepted observations.")
            return
        try:
            if as_json and not digest:  # the app reads this list: research notes have one of their own
                listed = delegate_review.review(_paths.data_dir(), delegate=delegate)
                typer.echo(_json.dumps([i.to_json() for i in listed], indent=2, sort_keys=True))
                return
            found = delegate_batches.digest(_paths.data_dir(), delegate=delegate)
            research = [] if as_json or not found.research else research_review.waiting(_paths.data_dir())
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **found.to_json()}, indent=2, sort_keys=True))
            return
        items = found.items
        if not items and not research:
            typer.echo("Nothing waits for review.")
            return
        ready = [c for c in items if c.ready]
        for landing, title in _GROUPS.items():
            group = [c for c in ready if c.landing == landing]
            if group:
                typer.echo(f"{title} ({len(group)}):")
                for c in group:
                    _show_row(c)
                typer.echo("")
        rest = [c for c in items if not c.ready]
        if rest:
            typer.echo(f"One at a time ({len(rest)}):")
            typer.echo("")
        for c in rest:
            _show_item(c.item, whole=False)
            _show_why(c)
            typer.echo("")
        if len(ready) > 1:
            typer.echo("Accept what is listed first together: scoutctl inbox review accept --all")
        if items:
            typer.echo("Read one: scoutctl inbox review show <ULID>. Accept: scoutctl inbox review accept <ULID>. "
                       "Reject: scoutctl inbox review reject <ULID>.")  # fmt: skip
        if any(c.landing == "private_note" for c in items):
            typer.echo(delegate_review.EDITED)
        if research:
            if items:
                typer.echo("")
            typer.echo("Research from agents:")
            for note in research:
                typer.echo(f"  {note.note_id}  {note.title}")
            typer.echo("Read, accept or reject them: scoutctl inbox review research")

    @review_app.command("audit")
    def cli_inbox_review_audit(as_json: bool = json_opt) -> None:
        """Count the accepted agent text that holds markup today's text rules refuse (ids and kinds of markup,
        never the text). Report-only: changes nothing, takes no lock."""
        import json as _json

        from scout import delegate_review
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        try:
            found = delegate_review.audit_accepted(_paths.data_dir())
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **found.to_json()}, indent=2, sort_keys=True))
            return
        typer.echo(f"Accepted agent text read: {found.scanned}; unreadable: {found.unreadable}")
        typer.echo(f"Accepted notes titled with the agent's about (no longer private terms): {found.about_titles}")
        for kind, n in sorted(found.by_kind.items()):
            typer.echo(f"  {n} with {kind}")
        for item in found.items:
            typer.echo(f"{item['ulid']}  delegate-{item['delegate']}  {item['kind']}: {', '.join(item['markup'])}")
        if not found.items:
            typer.echo("None holds markup the rules refuse now.")

    all_opt = typer.Option(False, "--all", help="Everything the filters below match, as one batch.")
    batch_delegate_opt = typer.Option(None, "--delegate", help="With --all: this agent's items only.")
    kind_opt = typer.Option(None, "--kind", help="With --all: observation, comment, op, note_edit or document.")
    landing_opt = typer.Option(None, "--landing", help="With --all: private_note, comment, op, edit or document.")
    older_opt = typer.Option(None, "--older-than", help="With --all: proposed at least this long ago, such as 7d.")
    ulids_opt = typer.Option(None, "--ulids", help="With --all: only these ULIDs, comma-separated.")
    batch_preview_opt = typer.Option(False, "--preview", help="With --all: show the batch and its digest; no change.")
    confirm_batch_opt = typer.Option(
        None, "--confirm-batch", help="With --all and --previewed: the preview's code, to confirm without a terminal."
    )

    def _batch_asked(
        verb: str,
        ulid: str | None,
        all_: bool,
        single_only: str | None,
        filters: tuple[str | None, ...],
        preview_only: bool,
        code: str | None,
    ) -> bool:
        """Whether this is ``--all``; exit 2 for a mix of one item's options and a batch's."""
        if all_ and ulid is None and (single_only is None or verb == "reject"):
            return True
        stray = any(f is not None for f in filters) or preview_only or code is not None
        if all_ or ulid is None or stray or (verb == "reject" and single_only is not None):
            typer.echo(
                f"scoutctl inbox review {verb}: pass one ULID, or --all with its own options (--delegate, --kind, "
                "--landing, --older-than, --ulids, --preview, --previewed, --confirm-batch)",
                err=True,
            )
            raise typer.Exit(2)
        return False

    def _by() -> str:
        """Where the owner confirmed: at a terminal, or in the app, which has none."""
        import sys

        return "terminal" if sys.stdin.isatty() else "app"

    def _batch(
        action: str,
        filters: tuple[str | None, ...],
        preview_only: bool,
        previewed: str | None,
        code: str | None,
        as_json: bool,
    ) -> None:
        import json as _json

        from scout import delegate_batches as db
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        delegate, kind, landing, older_than, ulids = filters
        vault = _paths.data_dir()
        try:
            days = _days(older_than) if older_than is not None else None
            if older_than is not None and days is None:
                raise RepoSyncError("bad_arguments", "refused: --older-than takes a number of days, such as 7d")
            only = tuple(u.strip() for u in ulids.split(",") if u.strip()) if ulids is not None else None
            filt = db.Filter(delegate, kind, landing, days, only)
            if preview_only or previewed is None:
                plan = db.preview(vault, action, filt)
                if as_json and preview_only:
                    typer.echo(_json.dumps({"ok": True, **plan.to_json()}, indent=2, sort_keys=True))
                    return
                if not as_json:
                    _show_batch(plan)
                if preview_only:
                    return
                if not plan.included:
                    raise typer.Exit(0)
                if not as_json:  # with --json nothing was shown, so there is nothing to have confirmed
                    previewed = plan.digest
            code = _typed("", code, action, "code") if not as_json else code
            result = db.run(vault, action, filt, previewed=previewed, code=code, by=_by())
        except RepoSyncError as e:
            _fail(e, as_json)
        _say_batch(result, as_json)

    def _show_batch(plan: object) -> None:
        from scout.delegate_batches import Preview

        assert isinstance(plan, Preview)
        if not plan.included:
            typer.echo(f"Nothing here can be {plan.action}ed together.")
        else:
            typer.echo(f"{plan.action.capitalize()} {len(plan.included)}:")
            for c in plan.included:
                _show_row(c)
        if plan.excluded:
            typer.echo(f"Not included, to look at one at a time ({len(plan.excluded)}):")
            for c in plan.excluded:
                _show_row(c)
                _show_why(c)
        if plan.more:
            typer.echo(f"{plan.more} more wait for the next batch.")
        if plan.included:
            typer.echo(f"digest: {plan.digest}")
            typer.echo(f"code: {plan.code}")

    def _say_batch(result: object, as_json: bool) -> None:
        import json as _json

        from scout.delegate_batches import BatchResult

        assert isinstance(result, BatchResult)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **result.to_json()}, indent=2, sort_keys=True))
            return
        counts = result.to_json()["counts"]
        typer.echo(f"{result.action} {result.batch}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
        for ulid, outcome in result.outcomes.items():
            if outcome not in ("accepted", "applied", "rejected", "reverted"):
                typer.echo(f"  {ulid}: {outcome}")
        for note in result.notes:
            typer.echo(note)

    @review_app.command("show")
    def cli_inbox_review_show(
        ulid: str = typer.Argument(..., help="The item's ULID."),
        as_json: bool = json_opt,
    ) -> None:
        """Show one waiting item in full, with exactly what accepting it would write. Changes nothing."""
        import json as _json

        from scout import delegate_batches
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        try:
            found = delegate_batches.show(_paths.data_dir(), ulid)
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **found.to_json()}, indent=2, sort_keys=True))
            return
        _show_item(found.classed.item)
        _show_why(found.classed)
        if found.refusal is not None:
            typer.echo(f"  can't be accepted now: {found.refusal['message']}")
        for mark in found.warnings:
            typer.echo(f"  ADDS A MARK RUNS TRUST: {mark}")
        if found.diff is not None:
            typer.echo("Accepting it would write:")
            for line in found.diff:
                typer.echo(f"  {line}")
        if found.result_sha256 is not None:
            typer.echo(f"accept exactly this: scoutctl inbox review accept {ulid} --previewed {found.result_sha256}")

    @review_app.command("batches")
    def cli_inbox_review_batches(as_json: bool = json_opt) -> None:
        """List your recent batches, and what you accepted one at a time, newest first (ids, paths and times)."""
        import json as _json

        from scout import delegate_batches
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        try:
            doc = delegate_batches.recent(_paths.data_dir())
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **doc}, indent=2, sort_keys=True))
            return
        for b in doc["batches"]:
            counts = ", ".join(f"{k} {v}" for k, v in b["counts"].items())
            state = f", {b['status']}" if b["status"] != "done" else ""
            undone = f", undone {b['undone_at']}" if b["undone_at"] else ""
            typer.echo(f"{b['id']}  {b['action']}  {b['at']}  ({counts}{state}{undone})")
        if doc["single"]:
            typer.echo("One at a time:")
        for i in doc["single"]:
            typer.echo(f"  {i['ulid']}  delegate-{i['delegate']}  {i['landing']}  {i['path']}  {i['at']}")
        if not doc["batches"] and not doc["single"]:
            typer.echo("Nothing accepted yet.")
        else:
            typer.echo("Undo: scoutctl inbox review undo <ULID>, or undo --batch <id>.")

    @review_app.command("undo")
    def cli_inbox_review_undo(
        ulid: str | None = typer.Argument(None, help="An accepted item's ULID. Omit with --batch."),
        batch: str | None = typer.Option(None, "--batch", help="Undo everything this batch accepted."),
        preview_only: bool = typer.Option(False, "--preview", help="Show what would be put back; change nothing."),
        previewed: str | None = typer.Option(
            None, "--previewed", help="A --preview's digest. Refused when what it showed has changed."
        ),
        confirm_batch: str | None = typer.Option(
            None, "--confirm-batch", help="The preview's code, to confirm without a terminal."
        ),
        as_json: bool = json_opt,
    ) -> None:
        """Put back what you accepted, newest first, one commit each. What changed since is left alone."""
        import json as _json

        from scout import delegate_batches as db
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        vault = _paths.data_dir()
        try:
            if preview_only or previewed is None:
                plan = db.preview_undo(vault, ulid=ulid, batch=batch)
                if as_json and preview_only:
                    typer.echo(_json.dumps({"ok": True, **plan.to_json()}, indent=2, sort_keys=True))
                    return
                if not as_json:
                    for i in plan.items:
                        what = "put back" if i["code"] is None else f"left alone ({i['code']})"
                        typer.echo(f"  {i['ulid']}  delegate-{i['delegate']}  {i['path']}: {what}")
                    typer.echo(f"digest: {plan.digest}")
                    typer.echo(f"code: {db.code_of(plan.digest)}")
                    previewed = plan.digest
                if preview_only:
                    return
            code = _typed("", confirm_batch, "undo", "code") if not as_json else confirm_batch
            result = db.undo(vault, ulid=ulid, batch=batch, previewed=previewed, code=code)
        except RepoSyncError as e:
            _fail(e, as_json)
        _say_batch(result, as_json)

    @review_app.command("accept")
    def cli_inbox_review_accept(
        ulid: str | None = typer.Argument(None, help="The item's ULID. Omit with --all."),
        confirm: str | None = typer.Option(None, "--confirm", help="The ULID again, to confirm without a terminal."),
        all_: bool = all_opt,
        delegate: str | None = batch_delegate_opt,
        kind: str | None = kind_opt,
        landing: str | None = landing_opt,
        older_than: str | None = older_opt,
        ulids: str | None = ulids_opt,
        preview_only: bool = batch_preview_opt,
        previewed: str | None = typer.Option(
            None,
            "--previewed",
            help="With --all, a --preview's digest. With a note edit's ULID, the result_sha256 show gives. Refused "
            "when what it names has changed.",
        ),
        confirm_batch: str | None = confirm_batch_opt,
        as_json: bool = json_opt,
    ) -> None:
        """Write an observation or a document into knowledge-base/from-agents/, a note edit into its note, or a held
        comment into today's file. Or apply a task change that was over today's limit.

        Runs read it from then on. An observation stays private and hidden from every delegate until you promote it.
        A document does too, and can't be promoted; accepting a later revision replaces its note.
        A note edit keeps the note's own label, so whoever reads that note reads the change.

        With --all, accept together everything the filters match and nothing holds back, at most 50 at a time. It
        shows what it would take, asks for the batch's code, and makes one commit per item. A note edit or a
        document is never part of a batch. Undo a whole batch with: scoutctl inbox review undo --batch <id>
        """
        from scout import delegate_review
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        vault = _paths.data_dir()
        filters = (delegate, kind, landing, older_than, ulids)
        if _batch_asked("accept", ulid, all_, confirm, filters, preview_only, confirm_batch):
            _batch("accept", filters, preview_only, previewed, confirm_batch, as_json)
            return
        assert ulid is not None
        try:
            if not as_json and confirm is None:
                for item in delegate_review.review(vault):
                    if item.ulid == ulid:
                        _show_item(item)
            confirmed = _typed(ulid, confirm, "accept")
            decision = delegate_review.accept(vault, ulid, confirm=confirmed, previewed=previewed)
        except RepoSyncError as e:
            _fail(e, as_json)
        _decided(decision, as_json)

    def _decided(decision: object, as_json: bool) -> None:
        import json as _json

        from scout.delegate_review import Decision

        assert isinstance(decision, Decision)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **decision.to_json()}, indent=2, sort_keys=True))
            return
        where = f" ({decision.note})" if decision.note else ""
        typer.echo(f"{decision.outcome}: delegate-{decision.delegate}'s {decision.ulid}{where}")
        for note in decision.notes:
            typer.echo(note)

    @review_app.command("reject")
    def cli_inbox_review_reject(
        ulid: str | None = typer.Argument(None, help="The item's ULID. Omit with --all."),
        all_: bool = all_opt,
        delegate: str | None = batch_delegate_opt,
        kind: str | None = kind_opt,
        landing: str | None = landing_opt,
        older_than: str | None = older_opt,
        ulids: str | None = ulids_opt,
        preview_only: bool = batch_preview_opt,
        previewed: str | None = typer.Option(
            None, "--previewed", help="With --all: a --preview's digest. Refused when the set has changed."
        ),
        confirm_batch: str | None = confirm_batch_opt,
        as_json: bool = json_opt,
    ) -> None:
        """Record it as rejected and delete the local copy. Nothing reaches the vault.

        With --all, reject together everything the filters match, at most 50 at a time, after showing it and asking
        for the batch's code. A rejection can't be undone.
        """
        from scout import delegate_review
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        filters = (delegate, kind, landing, older_than, ulids)
        if _batch_asked("reject", ulid, all_, previewed, filters, preview_only, confirm_batch):
            _batch("reject", filters, preview_only, previewed, confirm_batch, as_json)
            return
        assert ulid is not None
        try:
            decision = delegate_review.reject(_paths.data_dir(), ulid)
        except RepoSyncError as e:
            _fail(e, as_json)
        _decided(decision, as_json)

    @review_app.command("promote")
    def cli_inbox_review_promote(
        ulid: str = typer.Argument(..., help="An accepted observation's ULID."),
        to: str | None = typer.Option(
            None, "--to", help="Only these delegates, comma-separated; 'author' is its author. Default: every delegate."
        ),
        confirm: str | None = typer.Option(None, "--confirm", help="The ULID again, to confirm without a terminal."),
        preview_only: bool = typer.Option(
            False, "--preview", help="Show the text and who would see it, with its sha256; write nothing."
        ),
        previewed: str | None = typer.Option(
            None, "--previewed", help="A --preview's sha256: promote only if the note is still exactly that."
        ),
        as_json: bool = json_opt,
    ) -> None:
        """Let delegates' agents read an accepted observation (it becomes a normal note, promoted_from its agent)."""
        from scout import delegate_review
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        vault = _paths.data_dir()
        targets = [t.strip() for t in to.split(",") if t.strip()] if to is not None else None
        try:
            if preview_only or previewed is None:
                preview = delegate_review.preview_promote(vault, ulid, to=targets)  # shown with --confirm too
                if preview_only:
                    _previewed(preview, as_json, "Would be visible to")
                    return
                if not as_json:
                    _show_item(preview)
                previewed = preview.sha256
            decision = delegate_review.promote(
                vault, ulid, confirm=_typed(ulid, confirm, "promote"), previewed=previewed, to=targets
            )
        except RepoSyncError as e:
            _fail(e, as_json)
        _decided(decision, as_json)

    def _previewed(item: object, as_json: bool, who: str) -> None:
        import json as _json

        from scout.delegate_review import Item

        assert isinstance(item, Item)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **item.to_json()}, indent=2, sort_keys=True))
            return
        _show_item(item)
        typer.echo(f"{who}: {', '.join(f'delegate-{d}' for d in item.audience or []) or 'no delegate'}")
        typer.echo(f"sha256: {item.sha256}")

    @review_app.command("unpromote")
    def cli_inbox_review_unpromote(
        ulid: str = typer.Argument(..., help="A promoted observation's ULID."),
        preview_only: bool = typer.Option(
            False, "--preview", help="Show the text and who sees it now, with its sha256; write nothing."
        ),
        previewed: str | None = typer.Option(
            None, "--previewed", help="A --preview's sha256: unpromote only if the note is still exactly that."
        ),
        as_json: bool = json_opt,
    ) -> None:
        """Make a promoted note private again and hide it from every delegate, if it is unchanged since."""
        from scout import delegate_review
        from scout import paths as _paths
        from scout.repo_sync import RepoSyncError

        try:
            if preview_only:
                _previewed(delegate_review.preview_unpromote(_paths.data_dir(), ulid), as_json, "Seen now by")
                return
            decision = delegate_review.unpromote(_paths.data_dir(), ulid, previewed=previewed)
        except RepoSyncError as e:
            _fail(e, as_json)
        _decided(decision, as_json)

    # ----- research notes from Agnes: the owner reads, accepts and rejects them ----------------------------------

    def _show_research(note: object, command: bool = False) -> None:
        """A note as the owner reads it, and with ``command`` the one that accepts exactly this text."""
        from scout.research_review import ResearchItem

        assert isinstance(note, ResearchItem)
        when = f"saved {note.created_at}" if note.created_at else "no date"
        typer.echo(f"{note.note_id}  FROM AGENT delegate-agnes  research  ({when})")
        typer.echo(f"  title: {note.title}")
        if note.agent_name:
            typer.echo(f"  agent: {note.agent_name}")
        if note.agnes_run:
            typer.echo(f"  run: {note.agnes_run}")
        if command and note.sha256:
            typer.echo(f"  accept: scoutctl inbox review research-accept {note.note_id} --previewed {note.sha256}")
        for line in note.text.split("\n"):
            typer.echo(f"  | {line}")

    def _research_decided(decision: object, as_json: bool) -> None:
        import json as _json

        from scout.research_review import ResearchDecision

        assert isinstance(decision, ResearchDecision)
        if as_json:
            typer.echo(_json.dumps({"ok": True, **decision.to_json()}, indent=2, sort_keys=True))
            return
        typer.echo(f"{decision.outcome}: research note {decision.note_id} ({decision.path})")
        for line in decision.notes:
            typer.echo(line)

    @review_app.command("research")
    def cli_inbox_review_research(as_json: bool = json_opt) -> None:
        """List the research notes agents saved in Agnes that wait for you, newest first, with their text.

        Runs can't read a note until you accept it. One you leave alone stays as it is.
        """
        import json as _json

        from scout import paths as _paths
        from scout import research_review
        from scout.repo_sync import RepoSyncError

        try:
            notes = research_review.waiting(_paths.data_dir())
        except RepoSyncError as e:
            _fail(e, as_json)
        if as_json:
            typer.echo(_json.dumps([n.to_json() for n in notes], indent=2, sort_keys=True))
            return
        if not notes:
            typer.echo("No research notes wait for review.")
            return
        for note in notes:
            _show_research(note, command=True)
            typer.echo("")
        typer.echo("Reject a note: scoutctl inbox review research-reject <id>.")

    @review_app.command("research-accept")
    def cli_inbox_review_research_accept(
        note_id: str = typer.Argument(..., help="The note's id: the 32 characters in its file name."),
        confirm: str | None = typer.Option(None, "--confirm", help="The id again, to confirm without a terminal."),
        previewed: str | None = typer.Option(
            None, "--previewed", help="The sha256 the list shows: accept only if the note is still exactly that."
        ),
        as_json: bool = json_opt,
    ) -> None:
        """Mark a research note accepted and name its file after its title. Runs read it from then on.

        Without --confirm it shows the note first, and accepts only the text it showed.
        """
        from scout import paths as _paths
        from scout import research_review
        from scout.repo_sync import RepoSyncError

        vault = _paths.data_dir()
        try:
            if not as_json and confirm is None:
                note = research_review.preview(vault, note_id)
                _show_research(note)
                previewed = previewed or note.sha256
            decision = research_review.accept(
                vault, note_id, confirm=_typed(note_id, confirm, "accept", "id"), previewed=previewed
            )
        except RepoSyncError as e:
            _fail(e, as_json)
        _research_decided(decision, as_json)

    @review_app.command("research-reject")
    def cli_inbox_review_research_reject(
        note_id: str = typer.Argument(..., help="The note's id: the 32 characters in its file name."),
        as_json: bool = json_opt,
    ) -> None:
        """Remove a research note from the vault, in a commit. Git history keeps it."""
        from scout import paths as _paths
        from scout import research_review
        from scout.repo_sync import RepoSyncError

        try:
            decision = research_review.reject(_paths.data_dir(), note_id)
        except RepoSyncError as e:
            _fail(e, as_json)
        _research_decided(decision, as_json)


_register_inbox()


# What a delegate checkout (SCOUT_READER=delegate:<id>, #550 §6.5) may run: reads only. A
# delegate never writes the vault; it proposes through its inbox. This guards against an
# accident, not an attack: it covers `scoutctl` only (not `python -m scout.scripts.*`), and
# the boundary is that a delegate's copy can't push the vault. `action-items list` waits for
# V2: the daily file links private notes, which only the delegate mirror redacts (#550 §4.4).
_DELEGATE_COMMANDS = frozenset(
    {
        ("version",),
        *(
            ("kb", name)
            for name in (
                "files",
                "search",
                "read",
                "stat",
                "resolve",
                "query",
                "related",
                "traverse",
                "path",
                "paths",
                "neighbors",
                "via",
                "backlinks",
                "link-gaps",
                "name-lookup",
                "delta",
                "classify",
                "policy",
                "entity",
                "export",
                "stats",
                "validate",
            )
        ),
        ("pre-session", "data"),
        ("bootstrap", "doctor"),
        ("manifest", "show"),
        *(("query", name) for name in ("info", "search", "get", "related", "changes", "list", "links")),
        ("mcp", "serve"),  # reads the vault; appends only to the audit log, like `query`
        ("mcp", "token"),  # prints a new token, touches no file
        ("mcp", "check-accounts"),  # reads an accounts file and says what each token reads
        ("delegate", "init"),  # writes only the clone's .git/scout-delegate.env, never the tree
        ("inbox", "propose"),  # writes only the agent's inbox clone, never the vault or the mirror
    }
)
_DELEGATE_GROUPS = frozenset({"hook"})  # Claude Code's hooks, in a delegate session that runs them


def delegate_write_refusal(argv: list[str], env: Mapping[str, str]) -> str | None:
    """Why a ``delegate:<id>`` reader may not run ``argv`` (the words after ``scoutctl``), else None.

    None for any other reader. Only the commands in ``_DELEGATE_COMMANDS`` (and
    the ``hook`` group) pass, and ``--help`` right after the command words
    (``scoutctl kb share --help``), where it can't be another option's value,
    and a bare ``scoutctl --version``; anything else, a bare group included, is refused. ``-h`` isn't help here:
    on some commands it is ``--hours``.
    """
    from scout.kb.reader import delegate_id, resolve_reader

    reader = resolve_reader(None, env)
    if delegate_id(reader) is None:
        return None
    words: list[str] = []
    for arg in argv:
        if arg.startswith("-"):
            break
        words.append(arg)
    if argv[len(words) : len(words) + 1] == ["--help"]:
        return None
    if argv == ["--version"]:  # the root option, like `scoutctl version`
        return None
    if words and (words[0] in _DELEGATE_GROUPS or tuple(words[:1]) in _DELEGATE_COMMANDS):
        return None
    if tuple(words[:2]) in _DELEGATE_COMMANDS:
        return None
    command = " ".join(words[:2]) or "(no command)"
    return (
        f"scoutctl: `{command}` isn't available to {reader}: this is a delegate checkout, which only reads "
        "the vault. Propose the change through the delegate's inbox instead, or run it on the owner's computer."
    )


def main() -> None:
    import os

    refusal = delegate_write_refusal(sys.argv[1:], os.environ)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        sys.exit(3)
    try:
        app()
    except ScoutError as e:
        print(str(e), file=sys.stderr)
        sys.exit(e.exit_code)
    except Exception as e:
        # KeyboardInterrupt and SystemExit are BaseException-but-not-Exception
        # and propagate naturally, preserving Ctrl-C and Typer's own exit codes.
        print(
            f"scoutctl: internal error: {type(e).__name__}: {e}",
            file=sys.stderr,
        )
        sys.exit(INTERNAL_ERROR_EXIT_CODE)


if __name__ == "__main__":
    main()
