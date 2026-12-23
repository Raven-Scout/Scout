"""``scoutctl hosted prepare``: what an agent on Agnes runs before it writes a briefing.

The laptop's runner prepares a run with shell scripts. In Agnes's sandbox the agent runs these steps itself, one
command each because a command there has a time limit:

- ``check`` refuses what a run can't work with, in words the owner can act on;
- ``context`` writes ``session-context.json``, the part of the laptop's file that the briefing uses;
- ``kb-filter`` writes ``kb-filter.md``, the notes that are out of date or carry no date;
- ``assemble`` writes ``instructions.md`` (:mod:`scout.hosted.assemble`) and ``run.json``.

The notes are a clone that must not change: a step writes to the output folder, and to the clone's git-ignored
``.scout-cache/``. Every step makes the checks of ``check`` again, so none works on a folder that was refused.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shlex
import subprocess
import sys
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, available_timezones

import yaml

from scout import __version__, custom_connectors, mcp_handshake, paths, safe_write
from scout import config as scout_config
from scout._spawn import python_module_argv
from scout.errors import ConfigError, ScoutError, error_site
from scout.hosted.assemble import UNQUOTABLE, assemble_briefing
from scout.plural import count
from scout.scripts.bootstrap import BootstrapConfig, config_from_vault

STEPS = ("check", "context", "kb-filter", "assemble")
MODE = "briefing"

# The fields of the laptop's session-context.json that phases/agnes/briefing.md names. The rest is left out: the
# whole file is too long for the agent to read.
_CONTEXT = (
    "generated_at",
    "past_due_source",
    "past_due_tasks",
    "surface_triggers",
    "red_project_channels",
    "people_context",
)
_FROM_THE_GRAPH = ("surface_triggers", "red_project_channels", "people_context", "personal_tasks")
# What the laptop looks up with gh and a Linear key. Neither is here, and an empty list would read as "none open".
_UNAVAILABLE = ("pr_authored", "pr_review_requested", "linear_own_activity", "linear_assigned_due")


class PrepareError(ScoutError):
    """Why the run can't go on, in one sentence for the owner."""


@dataclass(frozen=True)
class _Run:
    vault: Path
    out: Path
    cfg: BootstrapConfig
    commit: str
    committed_at: int  # seconds since 1970
    warnings: tuple[str, ...]


def prepare(step: str, *, vault: str, out: str, trial: bool, plugin_root: str = "") -> dict[str, Any]:
    """Run one step. The answer is always one line's worth: ``{"ok", "step", "next", "message"}``."""
    try:
        with contextlib.redirect_stdout(sys.stderr):
            if step not in STEPS:
                raise PrepareError(f"There is no step {step!r}: use --step with one of {', '.join(STEPS)}.")
            if not trial:
                raise PrepareError("Only trial runs exist so far: add --trial.")
            if not vault.strip():
                raise PrepareError("Say which folder holds the notes, with --vault.")
            if not out.strip():
                raise PrepareError("Say which folder to write to, with --out.")
            notes = paths.resolve_path(vault)
            with _as_a_scheduled_run(notes):
                run = _checked(notes, paths.resolve_path(out), plugin_root)
                try:
                    run.out.mkdir(parents=True, exist_ok=True)
                except OSError:
                    raise PrepareError(f"{run.out} can't be made: choose another folder with --out.") from None
                message = _ACTIONS[step](run)
    except PrepareError as e:
        return {"ok": False, "step": step, "next": None, "message": _one_line(str(e))}
    except Exception as e:  # noqa: BLE001 - the agent gets a sentence; the error's own text could quote a note
        message = (
            f"The {step} step stopped on an unexpected error ({error_site(e)}): run it once more, and if it stops "
            "again, end the run and report this message."
        )
        return {"ok": False, "step": step, "next": None, "message": message}
    following = STEPS[STEPS.index(step) + 1 :]
    return {"ok": True, "step": step, "next": following[0] if following else None, "message": _one_line(message)}


def _one_line(text: str) -> str:
    return " ".join(text.split())


@contextlib.contextmanager
def _as_a_scheduled_run(vault: Path) -> Iterator[None]:
    """``SCOUT_MODE`` makes the reader ``autonomous``, never ``owner`` (:mod:`scout.kb.reader`)."""
    before = dict(os.environ)
    os.environ.update(SCOUT_DATA_DIR=str(vault), SCOUT_MODE=MODE)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


# ----- check ----------------------------------------------------------------------


def _checked(vault: Path, out: Path, plugin_root: str) -> _Run:
    root = paths.resolve_path(plugin_root) if plugin_root else _default_plugin_root()
    if not (root / "phases" / "agnes").is_dir():
        raise PrepareError(
            f"{root} doesn't hold the briefing's text: install the Scout plugin again, or name its folder with "
            "--plugin-root."
        )
    if out == vault or UNQUOTABLE.search(str(out)):
        raise PrepareError(
            "Choose another folder with --out: one of its own, without quotes, dollar signs or backslashes in its path."
        )
    if (vault / "scout" / "brain").exists():
        raise PrepareError(
            "These notes use Scout's new folder layout (scout/brain), which this version can't read yet: update the "
            "Scout plugin on Agnes."
        )
    for name, is_there in ((paths.VAULT_MARKER, Path.is_file), ("knowledge-base", Path.is_dir)):
        if not is_there(vault / name):
            raise PrepareError(f"{vault} isn't a whole copy of Scout's notes: it has no {name}.")
    # Shared rules give commands with this path as it is.
    if re.search(r"[^\w@%+=:,./-]", str(vault)):
        raise PrepareError(
            f"The path of the notes folder, {vault}, has a space or a character with a meaning in shell commands: "
            "clone the notes into a folder with only letters, digits, dashes and dots."
        )
    if not (vault / ".git").exists():
        raise PrepareError(f"{vault} isn't a git clone, so the run can't say how old the notes are: clone them again.")
    commit, _, committed_at = _git(vault, "log", "-1", "--format=%H %ct").partition(" ")
    warnings: list[str] = []
    versions = mcp_handshake.handshake(vault)
    if versions.status == "mismatch" and mcp_handshake._older(versions.server_version, versions.vault_version or ""):
        raise PrepareError(
            f"The notes were last updated by Scout {versions.vault_version}, and this is the older "
            f"{versions.server_version}: update the Scout plugin on Agnes to {versions.vault_version} or later."
        )
    try:
        cfg = config_from_vault(vault, plugin_root=root, plugin_version=__version__)
    except (OSError, UnicodeDecodeError, TypeError, ValueError, yaml.YAMLError) as e:
        raise PrepareError(
            f"scout-config.yaml can't be read ({_one_line(str(e))}): correct it on your computer and sync the notes "
            "again."
        ) from None
    if versions.status == "unknown":
        warnings.append(
            "the notes don't say which Scout version last updated them, so it wasn't compared with this one"
        )
    timezone = _timezone(vault)
    script = vault / "scripts" / "scout-tz.sh"
    if not (script.is_file() and os.access(script, os.X_OK)):
        raise PrepareError(
            "The notes have no scripts/scout-tz.sh that can run, which the briefing takes its dates from: run "
            "/scout-update on your computer and sync the notes again."
        )
    _check_python3(timezone)
    return _Run(vault, out, replace(cfg, timezone=timezone), commit, int(committed_at), tuple(warnings))


def _git(vault: Path, *args: str) -> str:
    try:
        proc = subprocess.run(["git", "-C", str(vault), *args], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        proc = None
    if proc is None or proc.returncode:
        raise PrepareError(f"git can't read the last commit of {vault}: clone the notes again.")
    return proc.stdout.strip()


def _timezone(vault: Path) -> str:
    """The zone the notes name, where ``scripts/scout-tz.sh`` looks for it too. The sandbox's own clock is UTC."""
    name = scout_config.load_config(vault)["user"].get("timezone")
    if not name:
        raise PrepareError(
            "scout-config.yaml has no timezone, and Agnes's clock isn't yours: add a line such as "
            "`timezone: Europe/Prague` on your computer and sync the notes again."
        )
    try:
        ZoneInfo(str(name))
    except Exception:  # noqa: BLE001 - a folder, a bad path or an unknown name each raise something else
        if not available_timezones():
            raise PrepareError(
                "The sandbox has no time zone data, which the briefing needs: an Agnes admin has to add it."
            ) from None
        raise PrepareError(
            f"scout-config.yaml has the timezone {name}, which isn't known here: give it as a name such as "
            "`Europe/Prague`, on your computer, and sync the notes again."
        ) from None
    return str(name)


def _check_python3(timezone: str) -> None:
    """The briefing runs small scripts with the sandbox's ``python3``, which may not be the one running this."""
    zone = ["-I", "-c", "import sys, zoneinfo; zoneinfo.ZoneInfo(sys.argv[1])", timezone]
    for args, lacks in (
        (["-c", ""], "has no python3 that works"),
        (zone, f"has a python3 without time zone data for {timezone}"),
        (["-c", "import yaml"], "has a python3 without PyYAML"),
    ):
        try:
            code = subprocess.run(["python3", *args], cwd="/", capture_output=True, timeout=20, check=False).returncode
        except (OSError, subprocess.TimeoutExpired):
            code = 1
        if code:
            raise PrepareError(f"The sandbox {lacks}, which the briefing needs: an Agnes admin has to add it.")


# ----- the steps ------------------------------------------------------------------


def _check(run: _Run) -> str:
    return "The notes are ready for a briefing."


def _written(path: Path, write: Callable[[], object]) -> str:
    """The text ``write`` puts at ``path``. The engine's writers pass over a failed write, so an old file goes first."""
    path.unlink(missing_ok=True)
    write()
    if not path.is_file():
        raise PrepareError(f"{path} could not be written: the notes folder is read-only or the disk is full.")
    return path.read_text(encoding="utf-8")


def _json(value: object) -> str:
    """JSON with each key and each list entry on a line of its own: short to read, and still easy to page through."""
    if isinstance(value, dict) and value:
        return "{\n" + ",\n".join(f"{_flat(key)}: {_json(v)}" for key, v in value.items()) + "\n}"
    if isinstance(value, list) and value:
        return "[\n" + ",\n".join(map(_flat, value)) + "\n]"
    return _flat(value)


def _flat(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _write_json(path: Path, data: object) -> None:
    safe_write.atomic_write_text(path, _json(data) + "\n")


def _context(run: _Run) -> str:
    from scout.action_items.surface_rules import TERMINAL
    from scout.scripts import pre_session_data

    cached = paths.cache_dir(run.vault) / pre_session_data.OUTPUT_FILENAME
    found = json.loads(_written(cached, lambda: pre_session_data.run(MODE, data_dir=run.vault)))
    context = {key: found[key] for key in _CONTEXT}
    context["personal_tasks"] = [
        task for task in found["personal_tasks"] if str(task.get("status") or "").strip().lower() not in TERMINAL
    ]
    if not found["personal_tasks"] and not _graph_loads(run.vault):
        context |= dict.fromkeys(_FROM_THE_GRAPH)
    context["surface_triggers"] = context["surface_triggers"] or None
    context |= dict.fromkeys(_UNAVAILABLE, "unavailable")
    _write_json(run.out / "session-context.json", context)
    tasks = context["personal_tasks"]
    if tasks is None:
        return "Wrote session-context.json, but the notes about tasks, projects and people could not be read."
    return f"Wrote session-context.json, with {count(len(tasks), 'unfinished task')}."


def _graph_loads(vault: Path) -> bool:
    """No task can mean that there is none, or that the notes could not be loaded, which the engine doesn't say."""
    from scout.kb import read

    try:
        read.load_graph(vault, "autonomous")
    except Exception:  # noqa: BLE001 - whatever it is, the lists are unknown and not empty
        return False
    return True


def _kb_filter(run: _Run) -> str:
    from scout.hooks import kb_pre_filter

    report = _written(paths.cache_dir(run.vault) / "kb-filter.md", lambda: kb_pre_filter.run(MODE))
    head, *parts = re.split(r"^## (STALE|NO DATE|FRESH)\b.*\n", report, flags=re.MULTILINE)
    listed = dict(zip(parts[::2], parts[1::2], strict=True))
    lists = {name: listed.get(name, "").strip() for name in ("STALE", "NO DATE")}
    use = "Search this list for a note's path before you repeat a fact from it. Don't read it whole: it can be long."
    text = "\n\n".join([head.strip(), use, *(f"## {name}\n\n{notes or 'None.'}" for name, notes in lists.items())])
    safe_write.atomic_write_text(run.out / "kb-filter.md", text + "\n")
    stale, undated = (len(notes.splitlines()) for notes in lists.values())
    return f"Wrote kb-filter.md: {count(stale, 'note')} out of date, {undated} without a date."


def _assemble(run: _Run) -> str:
    for name, step in (("session-context.json", "context"), ("kb-filter.md", "kb-filter")):
        if not (run.out / name).is_file():
            raise PrepareError(f"The output folder has no {name} yet: run the {step} step first.")
    context = json.loads((run.out / "session-context.json").read_text(encoding="utf-8"))
    try:
        briefing = assemble_briefing(
            run.cfg, plugin_root=run.cfg.plugin_root, out_dir=run.out, scoutctl=_scoutctl(run.vault)
        )
    except ConfigError as e:
        raise PrepareError(
            f"The briefing's text can't be put together, which only a new Scout version fixes: {e}"
        ) from e
    warnings = [*run.warnings, *briefing.warnings]
    if unknown := [key for key, value in context.items() if value is None]:
        warnings.append(
            f"could not be worked out from the notes, so session-context.json has null: {', '.join(unknown)}"
        )
    safe_write.atomic_write_text(run.out / "instructions.md", briefing.text)
    _write_json(
        run.out / "run.json",
        {
            "notes_commit": run.commit,
            "notes_committed_at": datetime.fromtimestamp(run.committed_at, ZoneInfo(run.cfg.timezone)).isoformat(),
            "engine_version": __version__,
            "timezone": run.cfg.timezone,
            "connectors": briefing.connectors,
            "warnings": warnings,
        },
    )
    note = f" {count(len(warnings), 'warning')}: {'; '.join(warnings)}." if warnings else ""
    return f"Wrote instructions.md and run.json. Read {run.out / 'instructions.md'} to the end and follow it.{note}"


_ACTIONS: dict[str, Callable[[_Run], str]] = {
    "check": _check,
    "context": _context,
    "kb-filter": _kb_filter,
    "assemble": _assemble,
}


# ----- the command itself ---------------------------------------------------------


def _packed_engine() -> Path | None:
    """The one-file engine this process runs from (``python3 scoutctl.pyz …``), or None for an installed one."""
    script = next((arg for arg in sys.orig_argv[1:] if not arg.startswith("-")), "")
    return paths.resolve_path(script) if script and zipfile.is_zipfile(script) else None


def _default_plugin_root() -> Path:
    packed = _packed_engine()
    return packed.parent.parent if packed else custom_connectors.default_plugin_root()  # <plugin>/bin/scoutctl.pyz


def _scoutctl(vault: Path) -> str:
    """This engine's command for the agent's own calls, as a scheduled run on these notes."""
    packed = _packed_engine()
    engine = [sys.executable, str(packed)] if packed else python_module_argv("scout.cli")
    return shlex.join(["env", f"SCOUT_MODE={MODE}", f"SCOUT_DATA_DIR={vault}", *engine])


__all__ = ["MODE", "STEPS", "PrepareError", "prepare"]
