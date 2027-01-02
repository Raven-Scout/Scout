"""Build the eval fixture vault (spec 2026-10-12 §5.1).

Three layers, built fresh for every sample:

1. the skeleton from this checkout's own ``bootstrap.install()``, so brain
   files, runners and scripts are always the code under test;
2. the hand-written base overlay in ``tests/eval/vault/``;
3. the scenario's own ``vault/`` overlay;
4. the scenario's ``brain/<KIND>.md``, appended to that built brain file (a
   vault-local brain edit, such as a Telegram copy of the wrap). With
   ``brain_files`` (``eval run --brain-file``), a named brain file (a vault's
   actual ``SKILL.md``, say) replaces the built one first, so a scenario runs
   against the brain a mature install follows rather than the assembled one (#929);
5. the scenario's ``scout-config.add.yaml``, top-level keys added to the vault's
   ``scout-config.yaml`` (a key it already has is an error). Such a scenario also gets the
   kb-lint pre-commit hook, installed after the fixture commit, so its ``kb_lint`` rules
   run on the session's commits as on a live vault.

Overlay text files have their date macros rendered, in contents and in path
components. The result is committed as a one-commit git repo. A scenario's
``undone_changes`` follow it in commits of their own: each change as an earlier
run made it, then each undo, as ``scoutctl kb undo`` commits one.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import scout
from scout.repo_research import HISTORY_CACHE_REL
from scout.scripts.bootstrap import BootstrapConfig, install

from .arms import ArmSpec, apply_arm
from .checkout import Checkout
from .checks.undone import UndoneSeed
from .dates import UNRENDERED, render_dates
from .index_gen import generate_index
from .runner_env import STUB_BIN

EVAL_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = Path(__file__).resolve().parents[4]
BASE_OVERLAY = EVAL_ROOT / "vault"

FIXTURE_USER = "Alex Example"
FIXTURE_EMAIL = "alex@example.com"
FIXTURE_SLACK_ID = "U0123456789"
FIXTURE_GITHUB_USER = "alex-example"
FIXTURE_REPOS = "example-org/widgets,example-org/api"
DEFAULT_CONNECTORS = frozenset({"slack", "calendar", "linear", "github"})
NOOP_SCRIPT = "#!/bin/bash\nexit 0\n"
CONFIG_ADD = "scout-config.add.yaml"
ENGINE_SCOUTCTL = PLUGIN_ROOT / "engine" / ".venv" / "bin" / "scoutctl"


class FixtureError(Exception):
    def __init__(self, path: str, token: str) -> None:
        super().__init__(f"unrendered macro in fixture file {path}: {token}")
        self.path, self.token = path, token


def _check_rendered(rel: str, text: str) -> None:
    leftover = UNRENDERED.search(text)
    if leftover:
        raise FixtureError(rel, leftover.group(0))


def _overlay(src: Path, dest: Path, today: date) -> None:
    """Copy ``src`` over ``dest``, rendering date macros in every path and every text file."""
    for path in sorted(p for p in src.rglob("*") if p.is_file()):
        rel = path.relative_to(src).as_posix()
        rendered_rel = render_dates(rel, today)
        _check_rendered(rel, rendered_rel)
        target = dest / rendered_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            shutil.copy2(path, target)  # binary: copied as is (the scrub test reports it)
            continue
        text = render_dates(text, today)
        _check_rendered(rel, text)
        target.write_text(text, encoding="utf-8")
        shutil.copymode(path, target)


def _append_brain(src: Path, dest: Path, today: date) -> None:
    """Append ``src/<KIND>.md`` to the vault's built ``<KIND>.md``, date macros rendered."""
    for path in sorted(src.glob("*.md")) if src.is_dir() else []:
        target = dest / path.name
        if not target.is_file():
            raise FileNotFoundError(f"scenario brain append {path.name}: the vault has no {path.name}")
        text = render_dates(path.read_text(encoding="utf-8"), today)
        _check_rendered(f"brain/{path.name}", text)
        target.write_text(target.read_text(encoding="utf-8").rstrip("\n") + "\n\n" + text, encoding="utf-8")


BRAIN_NAMES = ("SKILL.md", "DREAMING.md", "RESEARCH.md", "RESPOND.md")
_BASE_DIR_RE = re.compile(r"^\*\*BASE_DIR:\*\* `([^`\n]+)`", re.MULTILINE)


def parse_brain_files(values: list[str] | None) -> dict[str, Path]:
    """``--brain-file`` values (``PATH``, or ``NAME=PATH`` when the file isn't named like a brain file) →
    {brain file name: path}. Raises ValueError for an unknown name, a missing file or a name given twice."""
    out: dict[str, Path] = {}
    for value in values or []:
        name, sep, path_text = value.partition("=")
        if not sep:
            name, path_text = Path(value).name, value
        name = name if name.endswith(".md") else f"{name}.md"
        name = name.upper().removesuffix(".MD") + ".md"
        if name not in BRAIN_NAMES:
            raise ValueError(
                f"--brain-file {value}: say which brain file it stands for (e.g. SKILL.md={path_text}); "
                f"one of {', '.join(BRAIN_NAMES)}"
            )
        path = Path(path_text).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"--brain-file {value}: no such file")
        if name in out:
            raise ValueError(f"--brain-file names {name} twice")
        out[name] = path
    return out


def use_brain_file(dest: Path, name: str, src: Path) -> None:
    """Put ``src`` in place of the fixture vault's built ``name``. Its ``**BASE_DIR:**`` folder (the vault it came
    from) is rewritten to the fixture vault wherever it appears as a whole path (itself, or under the home folder
    as ``~/…``, ``$HOME/…`` or ``${HOME}/…``), so the session works in the fixture and never in the vault the file
    came from."""
    text = src.read_text(encoding="utf-8")
    m = _BASE_DIR_RE.search(text)
    if m is None:
        raise ValueError(f"--brain-file {src}: no **BASE_DIR:** line, so its vault paths can't be rewritten")
    source_vault = m.group(1).rstrip("/")
    if not source_vault.startswith("/") or len(source_vault) < 2:
        raise ValueError(f"--brain-file {src}: its BASE_DIR {source_vault!r} isn't an absolute folder")
    forms = [re.escape(source_vault)]
    home = str(Path.home()).rstrip("/")
    if source_vault.startswith(home + "/"):  # the same folder written as ~/…, $HOME/… or ${HOME}/…
        rest = re.escape(source_vault[len(home) :])
        forms += [f"~{rest}", rf"\$HOME{rest}", rf"\$\{{HOME\}}{rest}"]
    # Whole paths only: not the tail of a longer one, and not a sibling folder that starts the same (<vault>-other).
    spelled = re.compile(rf"(?<![\w.~$/-])(?:{'|'.join(forms)})(?![\w.-])")
    text = spelled.sub(lambda _m: str(dest), text)
    (dest / name).write_text(text, encoding="utf-8")


def _git_env(today: date) -> dict[str, str]:
    """Fixed identity and config, and no inherited GIT_* (a hook's GIT_DIR would redirect the commit)."""
    stamp = f"{today.isoformat()}T06:00:00+00:00"
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(
        GIT_AUTHOR_NAME=FIXTURE_USER,
        GIT_AUTHOR_EMAIL=FIXTURE_EMAIL,
        GIT_COMMITTER_NAME=FIXTURE_USER,
        GIT_COMMITTER_EMAIL=FIXTURE_EMAIL,
        GIT_AUTHOR_DATE=stamp,
        GIT_COMMITTER_DATE=stamp,
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
    )
    return env


def _git(vault: Path, env: dict[str, str], *args: str) -> None:
    subprocess.run(["git", *args], cwd=vault, env=env, check=True, capture_output=True)


def build_vault(
    dest: Path,
    *,
    today: date,
    scenario_dir: Path | None = None,
    claude_bin: str = "/usr/bin/false",
    connectors: frozenset[str] = DEFAULT_CONNECTORS,
    max_budget: str = "5",
    checkout: Checkout | None = None,
    scheduler_tick: datetime | None = None,
    arm_spec: ArmSpec | None = None,
    brain_files: dict[str, Path] | None = None,
    run_history: Sequence[Mapping[str, Any]] = (),
    undone_changes: Sequence[UndoneSeed] = (),
) -> Path:
    """Build the fixture vault. ``checkout`` (a comparison's base arm) installs from that
    checkout's own engine and phases instead of this one's. ``brain_files`` ({``SKILL.md``: path})
    replace built brain files (see :func:`use_brain_file`)."""
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"eval vault destination is not empty: {dest}")
    inputs = {
        "user_slack_id": FIXTURE_SLACK_ID,
        "github_username": FIXTURE_GITHUB_USER,
        "github_repos": FIXTURE_REPOS,
        "claude_bin": claude_bin,
        "max_budget": max_budget,
    }
    if checkout is not None and checkout.pythonpath is not None:
        _install_from(checkout, dest, connectors, inputs)
    else:
        _install_here(dest, connectors, inputs, today)
    for name, src in sorted((brain_files or {}).items()):
        use_brain_file(dest, name, src)
    _overlay(BASE_OVERLAY, dest, today)
    if scenario_dir is not None and (scenario_dir / "vault").is_dir():
        _overlay(scenario_dir / "vault", dest, today)
    if scenario_dir is not None:
        _append_brain(scenario_dir / "brain", dest, today)
    config_add = scenario_dir / CONFIG_ADD if scenario_dir is not None else None
    if config_add is not None and config_add.is_file():
        _add_config(config_add, dest / "scout-config.yaml")
    if arm_spec is not None:
        apply_arm(dest, arm_spec)
    (dest / "knowledge-base.md").write_text(render_dates(generate_index(), today), encoding="utf-8")
    if scheduler_tick is not None:
        _seed_scheduler_tick(dest, scheduler_tick)
    if run_history:
        _seed_run_history(dest, run_history, scheduler_tick or datetime.now(UTC))
    cache = dest / "scripts" / "cc-session-cache.sh"
    cache.write_text(NOOP_SCRIPT, encoding="utf-8")
    cache.chmod(0o755)
    env = _git_env(today)
    # Install makes its own repo (#433): an undated commit and a kb-lint hook. Drop it, so
    # the fixture's history is the one dated commit below, the same for every checkout arm.
    shutil.rmtree(dest / ".git", ignore_errors=True)
    # What install's health check cached about that repository's history goes with it.
    (dest / HISTORY_CACHE_REL).unlink(missing_ok=True)
    _git(dest, env, "init", "-q", "-b", "main")
    # No detached auto-maintenance: its .git/maintenance.lock outlives the commit and races a caller's rmtree.
    _git(dest, env, "config", "maintenance.auto", "false")
    _git(dest, env, "config", "gc.auto", "0")
    # The session runs with no global git config (runner_env), so the run's own commit needs the
    # fixture identity in the repo, or git-safe-commit fails with "Author identity unknown".
    _git(dest, env, "config", "user.name", FIXTURE_USER)
    _git(dest, env, "config", "user.email", FIXTURE_EMAIL)
    _git(dest, env, "add", "-A")
    _git(dest, env, "commit", "-q", "-m", "fixture")
    _seed_undone_changes(dest, undone_changes, today, env)
    if config_add is not None and config_add.is_file():
        # After the fixture commit: the hook would judge every fixture file as new debt.
        from scout.kb.hook import install_hook

        install_hook(dest, scoutctl=str(ENGINE_SCOUTCTL))
    return dest


def _seed_undone_changes(vault: Path, seeds: Sequence[UndoneSeed], today: date, env: dict[str, str]) -> None:
    """Commit each change as an earlier run's, then each undo with the message ``kb undo`` gives it. Written with git
    rather than the command, which the engine of a comparison's base may not have."""
    from scout.kb.undo import SUBJECT_PREFIX, TAKEN_BACK, Trailers, trailers

    def swap(seed: UndoneSeed, old: str, new: str, at: str, message: str) -> None:
        note, stamp = vault / seed.path, render_dates(at, today)
        text, old, new = note.read_text(encoding="utf-8"), render_dates(old, today), render_dates(new, today)
        if text.count(old) != 1:
            raise ValueError(f"undone_changes {seed.claim.id}: {seed.path} doesn't hold its text exactly once: {old}")
        note.write_text(text.replace(old, new), encoding="utf-8")
        dated = {**env, "GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp}
        _git(vault, dated, "commit", "-q", "-m", message, "--", seed.path)

    for seed in seeds:
        swap(seed, seed.note, seed.change, seed.made, f"dreaming [{seed.made[-14:-9]}]: gateway notes")
    for seed in seeds:
        record = trailers(Trailers(TAKEN_BACK, reason=seed.reason or None))
        swap(seed, seed.change, seed.note, seed.undone, f"{SUBJECT_PREFIX}took back changes to 1 note\n\n{record}")


def _add_config(src: Path, target: Path) -> None:
    """Add ``src``'s top-level keys to the vault's config, keeping the installed text as it is."""
    import yaml

    add = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
    have = yaml.safe_load(target.read_text(encoding="utf-8")) or {} if target.is_file() else {}
    if not isinstance(add, dict) or not isinstance(have, dict):
        raise ValueError(f"{src}: a scenario config addition must be a mapping")
    clash = sorted(set(add) & set(have))
    if clash:
        raise ValueError(f"{src}: the installed scout-config.yaml already sets {', '.join(clash)}")
    old = target.read_text(encoding="utf-8") if target.is_file() else ""
    target.write_text(old.rstrip("\n") + "\n\n" + src.read_text(encoding="utf-8"), encoding="utf-8")


def _refuse_system_side_effects(cmd: list[str], env: dict[str, str]) -> None:
    """A fixture install must never touch launchd, cron or ~/.local/bin. Without --no-jobs,
    `bootstrap install` boots out and replaces the user's real loaded scheduler jobs; a real HOME
    would put anything else that slips through into the user's own dotfiles."""
    if "--no-jobs" not in cmd:
        raise RuntimeError(f"refusing a fixture install without --no-jobs: {cmd}")
    if Path(env.get("HOME", "")).resolve() == Path.home().resolve():
        raise RuntimeError("refusing a fixture install with the real HOME")


def _install_from(checkout: Checkout, dest: Path, connectors: frozenset[str], inputs: dict[str, str]) -> None:
    """``scoutctl bootstrap install`` run from another checkout's engine (its phases, runners, scripts)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SCOUT_", "GIT_"))}
    # A throwaway HOME too: with --no-jobs nothing should touch it, and if anything ever does,
    # it lands here, not in the user's ~/.local/bin or ~/Library/LaunchAgents.
    install_home = dest.parent / f".{dest.name}-install-home"
    install_home.mkdir(parents=True, exist_ok=True)
    env.update(
        SCOUT_DATA_DIR=str(dest),
        PYTHONPATH=str(checkout.pythonpath),
        HOME=str(install_home),
        PATH=f"{STUB_BIN}{os.pathsep}{env.get('PATH', '')}",  # refusing launchctl/crontab first
    )
    # -P: the current directory must not shadow PYTHONPATH. --no-jobs is what keeps a fixture
    # install off launchd: without it the install replaces the user's real scheduler jobs.
    cmd = [
        sys.executable, "-P", "-m", "scout", "bootstrap", "install", "--no-jobs",
        "--instance-name", "Scout", "--user-name", FIXTURE_USER, "--user-email", FIXTURE_EMAIL,
        "--timezone", "UTC", "--platform", "macos", "--connectors", ",".join(sorted(connectors)),
        "--user-slack-id", inputs["user_slack_id"], "--github-username", inputs["github_username"],
        "--github-repos", inputs["github_repos"], "--claude-bin", inputs["claude_bin"],
        "--max-budget", inputs["max_budget"],
    ]  # fmt: skip
    _refuse_system_side_effects(cmd, env)
    done = subprocess.run(cmd, env=env, cwd=dest.parent, capture_output=True, text=True)
    if done.returncode != 0 or not (dest / "SKILL.md").is_file():
        raise RuntimeError(
            f"bootstrap install from {checkout.label} checkout {checkout.root} failed "
            f"(exit {done.returncode}):\n{done.stdout[-2000:]}\n{done.stderr[-2000:]}"
        )


def _refuse_jobs(cfg: BootstrapConfig) -> None:
    """The in-process install runs with the real HOME in a live eval run (the keychain login
    needs it), so jobs must be off: they'd replace the user's real scheduler jobs."""
    if not cfg.skip_jobs:
        raise RuntimeError("refusing a fixture install without skip_jobs")


def _seed_scheduler_tick(vault: Path, at: datetime) -> None:
    """A recent completed tick, as a live install has: otherwise run-health reads a fixture vault
    as "the scheduler has never recorded a tick", and every wrap leads with that red finding
    (and its "reinstall the scheduler job" fix)."""
    stamp = at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    log = vault / ".scout-logs" / f"schedule-events-{at.astimezone(UTC):%Y-%m-%d}.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": stamp, "kind": "schedule.tick.completed"}) + "\n")


def _seed_run_history(vault: Path, rows: Sequence[Mapping[str, Any]], at: datetime) -> None:
    """The run ledger ``scoutctl health`` reads, its rows' times relative to ``at``: health judges the last days, so a
    fixed date would stop raising the scenario's findings within a week."""
    log = vault / ".scout-logs" / "run-outcomes.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as f:
        for row in rows:
            fields = {k: v for k, v in row.items() if k not in ("hours_ago", "minutes")}
            finished = int(at.timestamp() - float(row["hours_ago"]) * 3600)
            seconds = int(float(row.get("minutes", 10)) * 60)
            times = {"started_at": finished - seconds, "finished_at": finished, "duration_s": seconds}
            f.write(json.dumps({**times, **fields}) + "\n")


def build_repo(src: Path, dest: Path, today: date) -> Path:
    """A scenario's ``repo/``: a made-up code repository a conversation starts in, as one commit."""
    dest.mkdir(parents=True)
    _overlay(src, dest, today)
    env = _git_env(today)
    _git(dest, env, "init", "-q", "-b", "main")
    _git(dest, env, "add", "-A")
    _git(dest, env, "commit", "-q", "-m", "fixture")
    return dest


def _install_here(dest: Path, connectors: frozenset[str], inputs: dict[str, str], today: date) -> None:
    cfg = BootstrapConfig(
        vault=dest,
        plugin_root=PLUGIN_ROOT,
        instance_name="Scout",
        instance_name_lower="scout",
        user_name=FIXTURE_USER,
        user_email=FIXTURE_EMAIL,
        timezone="UTC",
        platform="macos",
        plugin_version=scout.__version__,
        enabled_connectors=set(connectors),
        connector_inputs=dict(inputs),
        skip_jobs=True,
        # The fixture commit's moment (_git_env), so install's stamps never read the wall clock.
        now=datetime.combine(today, time(6, 0), tzinfo=UTC),
    )
    _refuse_jobs(cfg)
    install(cfg)
