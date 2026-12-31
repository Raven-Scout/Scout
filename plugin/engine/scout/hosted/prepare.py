"""``scoutctl hosted prepare``: what an agent on Agnes runs before it writes a briefing.

The laptop's runner prepares a run with shell scripts. In Agnes's sandbox the agent runs these steps itself, one
command each because a command there has a time limit:

- ``check`` refuses what a run can't work with, in words the owner can act on;
- ``context`` writes ``session-context.json``, the part of the laptop's file that the briefing uses;
- ``kb-filter`` writes ``kb-filter.md``, the notes that are out of date or carry no date;
- ``assemble`` writes ``instructions.md`` (:mod:`scout.hosted.assemble`) and ``run.json``.

The notes are a clone that must not change: a step writes to the output folder, and to the clone's git-ignored
``.scout-cache/``. Every step makes the checks of ``check`` again, so none works on a folder that was refused, and
removes what it wrote before. The last three leave a hidden record beside their files (``.context.json`` and so on): the
commit and the day they are from, so ``assemble`` refuses any other, and a hash of each, so that a file of the same name
from anyone else is never removed.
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
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo, available_timezones

import yaml

from scout import __version__, custom_connectors, mcp_handshake, paths, typed_config
from scout._spawn import python_module_argv
from scout.errors import ConfigError
from scout.hosted import output
from scout.hosted.assemble import assemble_briefing
from scout.hosted.output import HostedError
from scout.plural import count
from scout.scripts.bootstrap import BootstrapConfig, config_from_vault

if TYPE_CHECKING:
    from scout.kb.ontology import KnowledgeGraph

MODE = "briefing"
SYSTEM_ZONES = Path("/usr/share/zoneinfo")  # where scripts/scout-tz.sh looks a time zone up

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
_UNAVAILABLE = (
    "pr_authored",
    "pr_review_requested",
    "maintainer_waiting",
    "linear_own_activity",
    "linear_assigned_due",
)

_IN_THE_LISTS = ("task", "project", "person")  # the types of note session-context.json is made from
_SAYS_IT_IS_ONE = re.compile(rf"^type:\s*[\"']?(?:{'|'.join(_IN_THE_LISTS)})[\"']?\s*(?:#.*)?$", re.IGNORECASE)
_NAMED_MAX = 10  # paths in one warning


@dataclass(frozen=True)
class _Run:
    vault: Path
    out: Path
    cfg: BootstrapConfig
    commit: str
    committed_at: int  # seconds since 1970
    now: datetime  # in the owner's zone
    tracked: tuple[str, ...]
    warnings: list[str] = field(default_factory=list)

    @property
    def origin(self) -> dict[str, str]:
        return {"notes_commit": self.commit, "date": self.now.date().isoformat()}


def prepare(step: str, *, vault: str, out: str, trial: bool, plugin_root: str = "") -> dict[str, Any]:
    """Run one step. The answer is always one line's worth: ``{"ok", "step", "next", "message"}``."""
    following = STEPS[STEPS.index(step) + 1 :] if step in STEPS else ()
    return output.answer(
        step, lambda: _step(step, vault, out, trial, plugin_root), following=following[0] if following else None
    )


def _step(step: str, vault: str, out: str, trial: bool, plugin_root: str) -> str:
    if step not in STEPS:
        raise HostedError(f"There is no step {step!r}: use --step with one of {', '.join(STEPS)}.")
    if not trial:
        raise HostedError("Only trial runs exist so far: add --trial.")
    if not vault.strip():
        raise HostedError("Say which folder holds the notes, with --vault.")
    if not out.strip():
        raise HostedError("Say which folder to write to, with --out.")
    notes = paths.resolve_path(vault)
    with _as_a_scheduled_run(notes):
        folder = output.checked_folder(paths.resolve_path(out), notes)
        _check_notes(notes)
        with output.writing(folder):
            _remove_old(folder, step)
        run = _checked(notes, folder, plugin_root)
        with output.writing(folder):
            folder.mkdir(parents=True, exist_ok=True)
        return _ACTIONS[step][0](run)


@contextlib.contextmanager
def _as_a_scheduled_run(vault: Path) -> Iterator[None]:
    """``SCOUT_MODE`` makes the reader ``autonomous``, never ``owner`` (:mod:`scout.kb.reader`)."""
    before = dict(os.environ)
    os.environ.pop("SCOUT_READER", None)  # it would win over SCOUT_MODE
    os.environ.update(SCOUT_DATA_DIR=str(vault), SCOUT_MODE=MODE)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(before)


# ----- check ----------------------------------------------------------------------


def _remove_old(out: Path, step: str) -> None:
    """Remove what ``step`` wrote before. Refuses, with nothing removed, when a name this command writes to is taken."""
    for other, (_, names) in _ACTIONS.items():
        hashes = output.record(out, other).get("files", {})
        if names and not hashes and os.path.lexists(out / f".{other}.json"):
            raise _taken(out, f".{other}.json")
        for name in names:
            path = out / name
            if os.path.lexists(path) and (
                path.is_symlink() or not path.is_file() or output.digest(path.read_bytes()) != hashes.get(name)
            ):
                raise _taken(out, name)
    names = _ACTIONS[step][1]
    for name in (*names, *([f".{step}.json"] if names else [])):
        (out / name).unlink(missing_ok=True)


def _taken(out: Path, name: str) -> HostedError:
    return HostedError(
        f"{out} has a {name} that this command didn't write, or that was changed since, so nothing was removed: choose "
        "an empty folder with --out."
    )


def _check_notes(vault: Path) -> None:
    """Refuse a folder that isn't a clone of Scout's notes."""
    if (vault / "scout" / "brain").exists():
        raise HostedError(
            "These notes use Scout's new folder layout (scout/brain), which this version can't read yet: update the "
            "Scout plugin on Agnes."
        )
    for name, is_there in ((paths.VAULT_MARKER, Path.is_file), ("knowledge-base", Path.is_dir)):
        if not is_there(vault / name):
            raise HostedError(f"{vault} isn't a whole copy of Scout's notes: it has no {name}.")
    # Shared rules give commands with this path as it is.
    if re.search(r"[^\w@%+=:,./-]", str(vault)):
        raise HostedError(
            f"The path of the notes folder, {vault}, has a space or a character with a meaning in shell commands: "
            "clone the notes into a folder with only letters, digits, dashes and dots."
        )
    if not (vault / ".git").exists():
        raise HostedError(f"{vault} isn't a git clone, so the run can't say how old the notes are: clone them again.")


def _checked(vault: Path, out: Path, plugin_root: str) -> _Run:
    root = paths.resolve_path(plugin_root) if plugin_root else _default_plugin_root()
    if not (root / "phases" / "agnes").is_dir():
        raise HostedError(
            f"{root} doesn't hold the briefing's text: install the Scout plugin again, or name its folder with "
            "--plugin-root."
        )
    for name in (".scout-cache", ".scout-logs"):  # Scout's commands write there, and would follow a link
        folder = vault / name
        if folder.is_symlink() or (folder.exists() and not folder.is_dir()):
            raise HostedError(
                f"The notes have a {name} that is a link or a file, and Scout writes in that folder: remove it from "
                "the notes on your computer and sync them again."
            )
    cache = vault / ".scout-cache"
    if not os.access(cache if cache.is_dir() else vault, os.W_OK | os.X_OK):
        raise HostedError(
            f"{vault} can't be written to, and Scout keeps working files in its .scout-cache: clone the notes as the "
            "user that runs this command."
        )
    commit, _, committed_at = _git(vault, "log", "-1", "--no-show-signature", "--format=%H %ct").strip().partition(" ")
    warnings = _version_warnings(vault)
    cfg = _config(vault, root)
    tracked = tuple(_git(vault, "ls-files", "-z").rstrip("\0").split("\0"))
    warnings += _check_privacy(vault, tracked)
    timezone = _timezone(vault)
    script = vault / "scripts" / "scout-tz.sh"
    if not (script.is_file() and os.access(script, os.X_OK)):
        raise HostedError(
            "The notes have no scripts/scout-tz.sh that can run, which the briefing takes its dates from: run "
            "/scout-update on your computer and sync the notes again."
        )
    _check_python3(timezone)
    # phases/core/action-items.md runs it when this folder is there.
    recurring = "scripts/recurring-task-status.py"
    if (vault / "knowledge-base" / "recurring-tasks").is_dir() and not (vault / recurring).is_file():
        warnings.append(
            f"the notes have recurring tasks but no {recurring}, so what is due can't be worked out by a script: run "
            "/scout-update on your computer and sync the notes again"
        )
    cfg = replace(cfg, timezone=timezone)
    return _Run(vault, out, cfg, commit, int(committed_at), _now(ZoneInfo(timezone)), tracked, warnings)


def _now(zone: ZoneInfo) -> datetime:
    return datetime.now(zone)


def _git(vault: Path, *args: str) -> str:
    command = ["git", "-C", str(vault), "-c", "core.fsmonitor=false", *args]
    try:
        proc = subprocess.run(command, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.TimeoutExpired):
        proc = None
    if proc is None or proc.returncode:
        raise HostedError(
            f"git can't read the last commit of {vault}: clone the notes again, as the user that runs this command."
        )
    return os.fsdecode(proc.stdout)


def _version_warnings(vault: Path) -> list[str]:
    versions = mcp_handshake.handshake(vault)
    theirs, ours = versions.vault_version, versions.server_version
    if theirs is None:
        return ["the notes don't say which Scout version last updated them, so it wasn't compared with this one"]
    if versions.status == "mismatch" and mcp_handshake._older(ours, theirs):
        raise HostedError(
            f"The notes were last updated by Scout {theirs}, and this is the older {ours}: update the Scout plugin on "
            f"Agnes to {theirs} or later."
        )
    if versions.status == "mismatch" and mcp_handshake._version_key(theirs) is None:
        return [f"the notes were last updated by Scout {theirs}, which can't be compared with this one, {ours}"]
    return []


def _config(vault: Path, root: Path) -> BootstrapConfig:
    again = "correct it on your computer and sync the notes again."
    settings = typed_config.load(vault)
    for key, value, example in (
        ("connectors.enabled", settings.get_list("connectors.enabled"), "[slack, github]"),
        ("privacy.local_only_add", settings.get_list("privacy.local_only_add"), "[old/**]"),
    ):
        if settings.is_wrong(key) or not all(isinstance(entry, str) for entry in value):
            raise HostedError(f"In scout-config.yaml, {key} must be a list such as {example}: {again}")
    try:
        cfg = config_from_vault(vault, plugin_root=root, plugin_version=__version__)
    except (OSError, UnicodeDecodeError, TypeError, ValueError, yaml.YAMLError) as e:
        raise HostedError(f"scout-config.yaml can't be read ({output.one_line(str(e))}): {again}") from None
    texts = {
        "instance.name": cfg.instance_name,
        "instance.name_lower": cfg.instance_name_lower,
        "user.name": cfg.user_name,
        "user.email": cfg.user_email,
        **{
            f"connectors.inputs.{key}": cfg.connector_inputs.get(key, "")
            for key in ("user_slack_id", "github_username", "github_repos")
        },
    }
    if wrong := [key for key, value in texts.items() if not isinstance(value, str)]:
        raise HostedError(
            f"In scout-config.yaml, {', '.join(wrong)} must be text (put a number between quotes): {again}"
        )
    return cfg


def _check_privacy(vault: Path, tracked: Sequence[str]) -> list[str]:
    """Refuse a copy with files the owner keeps home, as the sync decides it: a scheduled run on their computer may
    read those, so the labels hide none of them here."""
    from scout import repo_sync
    from scout.kb.privacy import load_policy, repeated_privacy_key

    if repeated := repeated_privacy_key(paths.config_path(vault).read_text(encoding="utf-8")):
        raise HostedError(
            f"scout-config.yaml has {output.one_line(repeated)} more than once, and only the last one counts, "
            "so what the others say is lost: put it all under one, on your computer, and sync the notes again."
        )
    policy = load_policy(vault)
    synced = _synced_part(vault / repo_sync.POLICY_PATH)
    kept_home, folder = repo_sync.kept_home_in_copy(policy, tracked, pinned=synced)
    if kept_home:
        where = f", such as those in {folder}" if folder else ""
        raise HostedError(
            f"This copy of the notes holds {count(kept_home, 'file')} that your privacy settings keep on your "
            f"computer{where}: run `scoutctl repo sync` there, which takes them out of the copy on Agnes, then clone "
            "the notes again."
        )
    if policy.sync_only is None and synced is None:
        return []
    return [
        "privacy.sync_only is set, so this copy holds only part of the notes: a note you don't find here may still "
        "exist on the owner's computer"
    ]


def _synced_part(document: Path) -> list[str] | None:
    """``sync_only`` in the policy the sync puts in the copy: the link's own list, which the config can lack."""
    try:
        listed = json.loads(document.read_text(encoding="utf-8"))["policy"]["sync_only"]
    except (OSError, ValueError, RecursionError, LookupError, TypeError):
        return None
    return [str(entry) for entry in listed] if isinstance(listed, list) else None


def _timezone(vault: Path) -> str:
    """The zone the notes name, where ``scripts/scout-tz.sh`` looks for it too. The sandbox's own clock is UTC."""
    settings = typed_config.load(vault)
    name = settings.get_str("user.timezone")
    wrong = [key for key in ("user.timezone", "timezone") if settings.is_wrong(key)]
    if wrong and (wrong[0] == "user.timezone" or not name):  # scout-tz.sh wouldn't take the other one either
        raise HostedError(
            f"The {wrong[0]} in scout-config.yaml can't be used: write it as a line such as `timezone: Europe/Prague`, "
            "on your computer, and sync the notes again."
        )
    if not name:
        raise HostedError(
            "scout-config.yaml has no timezone, and Agnes's clock isn't yours: add a line such as "
            "`timezone: Europe/Prague` on your computer and sync the notes again."
        )
    try:
        ZoneInfo(name)
    except Exception:  # noqa: BLE001 - a folder, a bad path or an unknown name each raise something else
        if not available_timezones():
            raise HostedError(
                "The sandbox has no time zone data, which the briefing needs: an Agnes admin has to add it."
            ) from None
        raise HostedError(
            f"scout-config.yaml has the timezone {name}, which isn't known here: give it as a name such as "
            "`Europe/Prague`, on your computer, and sync the notes again."
        ) from None
    if not (SYSTEM_ZONES / name).is_file():
        raise HostedError(
            f"The sandbox has no {SYSTEM_ZONES / name}, which the briefing takes its dates from: an Agnes admin "
            "has to add the system's time zone data."
        )
    return name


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
            raise HostedError(f"The sandbox {lacks}, which the briefing needs: an Agnes admin has to add it.")


# ----- the steps ------------------------------------------------------------------


def _check(run: _Run) -> str:
    return "The notes are ready for a briefing."


def _write(run: _Run, step: str, *texts: str, warnings: Sequence[str] = ()) -> None:
    output.write(run.out, step, dict(zip(_ACTIONS[step][1], texts, strict=True)), **run.origin, warnings=list(warnings))


def _context(run: _Run) -> str:
    from scout.kb import read
    from scout.scripts import pre_session_data

    try:
        graph = read.load_graph(run.vault, "autonomous")
    except Exception:  # noqa: BLE001 - whatever it is, the lists are unknown and not empty
        graph = None
    found = pre_session_data.gather(MODE, scout_dir=run.vault, now=run.now, notes_only=True, graph=graph)
    warnings: list[str] = []
    if graph is not None:
        # The graph keeps one note of a name, and that can be the finished one.
        if others := [pre_session_data.task_row(e) for e in graph.same_name if e.get("type") == "task"]:
            found.personal_tasks = sorted([*found.personal_tasks, *others], key=lambda task: task["path"])
            found.surface_triggers = pre_session_data.get_surface_triggers(found.personal_tasks, run.now.date())
        if missed := _missed(run, graph):
            more = f" and {len(missed) - _NAMED_MAX} more" if len(missed) > _NAMED_MAX else ""
            warnings.append(
                f"{count(len(missed), 'note')} can't be used as a task, project or person (it can't be read, its "
                f"frontmatter has a mistake, or another note has its name): {', '.join(missed[:_NAMED_MAX])}{more}"
            )
    everything = json.loads(pre_session_data.to_json(found))
    context = {key: everything[key] for key in _CONTEXT}
    context["personal_tasks"] = [task for task in everything["personal_tasks"] if not _finished(task)]
    if graph is None:
        context |= dict.fromkeys(_FROM_THE_GRAPH)
    for key in ("surface_triggers", "people_context"):  # empty only when the engine could not work it out
        context[key] = context[key] or None
    context |= dict.fromkeys(_UNAVAILABLE, "unavailable")
    _write(run, "context", output.as_json(context) + "\n", warnings=warnings)
    tasks = context["personal_tasks"]
    if tasks is None:
        return "Wrote session-context.json, but the notes about tasks, projects and people could not be read."
    return f"Wrote session-context.json, with {count(len(tasks), 'unfinished task')}."


def _finished(task: dict[str, Any]) -> bool:
    from scout.action_items.surface_rules import TERMINAL

    return str(task.get("status") or "").strip().lower() in TERMINAL


def _missed(run: _Run, graph: KnowledgeGraph) -> list[str]:
    """The notes that should be in session-context.json's lists and aren't, as labelled paths."""
    from scout.kb import read
    from scout.kb.frontmatter import frontmatter_block
    from scout.kb.lint_config import glob_match
    from scout.kb.privacy import HEAD_BYTES, under_from_agents

    labels = read.visibility_map(run.vault, "autonomous", ["knowledge-base/**"], who="hosted prepare")
    entities = [e for name, e in graph.entities.items() if isinstance(name, str) or e["type"] != "person"]
    entities += [e for e in graph.same_name if e.get("type") not in ("project", "person")]
    # The lists take a type only as it is written there, so `[task]` or `Task` is in none of them.
    used = {e["_label"]["path"] for e in entities if e["type"] in _IN_THE_LISTS or not _is_one(e["type"])}
    broken = {error["path"] for error in graph.parse_errors}
    skipped = graph.exclude_globs()
    missed = []
    for path in run.tracked:
        folder, _, rest = path.partition("/")
        if folder != "knowledge-base" or not path.endswith(".md") or path in used or under_from_agents(path):
            continue
        if any(glob_match(glob, rest) for glob in skipped):
            continue
        try:
            if (run.vault / path).is_symlink():
                continue
            with (run.vault / path).open("rb") as note:
                head = note.read(HEAD_BYTES).decode("utf-8-sig", "replace")
        except OSError:
            missed.append(path)
            continue
        lines = frontmatter_block(head.splitlines(), require_close=False) or []
        # A note without a label is an agent's that the owner has not accepted.
        if (path in labels or not labels) and (path in broken or _says_it_is_one(lines)):
            missed.append(path)
    return [("" if labels.get(path) == "normal" else "[private] ") + path for path in missed]


def _is_one(kind: object) -> bool:
    return any(str(k).strip().casefold() in _IN_THE_LISTS for k in (kind if isinstance(kind, list) else [kind]))


def _says_it_is_one(lines: list[str]) -> bool:
    from scout.yaml_safe import load_yaml

    text = "\n".join(lines)
    if not any(kind in text.casefold() for kind in _IN_THE_LISTS):
        return False  # most notes: no need to parse them
    try:
        front = load_yaml(text)
    except yaml.YAMLError:
        front = None
    return _is_one(front.get("type")) if isinstance(front, dict) else any(map(_SAYS_IT_IS_ONE.match, lines))


def _kb_filter(run: _Run) -> str:
    from scout.hooks import kb_pre_filter

    found = kb_pre_filter.score(now=run.now)
    use = "Search this list for a note's path before you repeat a fact from it. Don't read it whole: it can be long."
    parts = [f"# Notes to check, {found.at}", use]
    for name, line, notes in (
        ("STALE", kb_pre_filter.stale_line, found.stale),
        ("NO DATE", kb_pre_filter.undated_line, found.no_date),
    ):
        parts.append(f"## {name}\n\n" + ("\n".join(_printable(line(note)) for note in notes) or "None."))
    _write(run, "kb-filter", "\n\n".join(parts) + "\n")
    return f"Wrote kb-filter.md: {count(len(found.stale), 'note')} out of date, {len(found.no_date)} without a date."


def _printable(line: str) -> str:
    """``line`` with each line break or other control character of a file name as ``\\n`` or the like."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", lambda c: c[0].encode("unicode_escape").decode(), line)


def _assemble(run: _Run) -> str:
    warnings = [*run.warnings]
    for step in ("context", "kb-filter"):
        [name] = _ACTIONS[step][1]
        record = output.record(run.out, step)
        if not (record and (run.out / name).is_file()):
            raise HostedError(f"The output folder has no {name} yet: run the {step} step first.")
        warnings += record["warnings"]
        if any(record.get(key) != value for key, value in run.origin.items()):
            raise HostedError(
                f"{name} was made from other notes or on another day: run the {step} step again, then this one."
            )
    context = json.loads((run.out / "session-context.json").read_text(encoding="utf-8"))
    try:
        briefing = assemble_briefing(
            run.cfg, plugin_root=run.cfg.plugin_root, out_dir=run.out, scoutctl=_scoutctl(run.vault)
        )
    except ConfigError as e:
        raise HostedError(
            f"The briefing's text can't be put together, which only a new Scout version fixes: {e}"
        ) from e
    warnings += briefing.warnings
    if unknown := [key for key, value in context.items() if value is None]:
        warnings.append(
            f"could not be worked out from the notes, so session-context.json has null: {', '.join(unknown)}"
        )
    about = {
        "notes_commit": run.commit,
        "notes_committed_at": datetime.fromtimestamp(run.committed_at, ZoneInfo(run.cfg.timezone)).isoformat(),
        "engine_version": __version__,
        "timezone": run.cfg.timezone,
        "connectors": briefing.connectors,
        "warnings": warnings,
    }
    _write(run, "assemble", output.as_json(about) + "\n", briefing.text)
    note = f" {count(len(warnings), 'warning')}: {'; '.join(warnings)}." if warnings else ""
    return f"Wrote instructions.md and run.json. Read {run.out / 'instructions.md'} to the end and follow it.{note}"


# Each step in order: what it does, and the files it writes beside its record.
_ACTIONS: dict[str, tuple[Callable[[_Run], str], tuple[str, ...]]] = {
    "check": (_check, ()),
    "context": (_context, ("session-context.json",)),
    "kb-filter": (_kb_filter, ("kb-filter.md",)),
    "assemble": (_assemble, ("run.json", "instructions.md")),
}
STEPS = tuple(_ACTIONS)


# ----- the command itself ---------------------------------------------------------


def _packed_engine() -> Path | None:
    """The one-file engine this process runs from (``python3 scoutctl.pyz …``), or None for an installed one."""
    args = sys.orig_argv[1:]
    script = next((arg for arg in args if not arg.startswith("-")), "")
    if any(re.match(r"-[A-Za-z]*[cm]", arg) for arg in args[: args.index(script) if script else 0]):
        return None  # `python -m scout.cli`: a file of that name in the notes isn't what runs
    return paths.resolve_path(script) if script and zipfile.is_zipfile(script) else None


def _default_plugin_root() -> Path:
    packed = _packed_engine()
    return packed.parent.parent if packed else custom_connectors.default_plugin_root()  # <plugin>/bin/scoutctl.pyz


def _scoutctl(vault: Path) -> str:
    """This engine's command for the agent's own calls, as a scheduled run on these notes."""
    packed = _packed_engine()
    engine = [sys.executable, str(packed)] if packed else python_module_argv("scout.cli")
    return shlex.join(["env", "-u", "SCOUT_READER", f"SCOUT_MODE={MODE}", f"SCOUT_DATA_DIR={vault}", *engine])


__all__ = ["MODE", "STEPS", "prepare"]
