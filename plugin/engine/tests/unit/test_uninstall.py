"""``scoutctl uninstall``: every job and file of Scout's goes, and no note does.

Made-up installs in ``tmp_path`` only. launchctl, claude and pgrep are one fake; crontab is a small script on PATH.
"""

from __future__ import annotations

import json
import os
import plistlib
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import claude_auth, pause, run_state, uninstall
from scout.cli import app
from scout.kb import hook
from scout.scripts import engine_pointer, install_cron, install_scoutctl_shim

_CRONTAB = """#!/bin/sh
f="$FAKE_CRONTAB"
case "$1" in
  -l) [ -f "$f" ] || { echo "no crontab for user" >&2; exit 1; }; cat "$f" ;;
  *) [ -z "$FAKE_CRONTAB_BROKEN" ] || { echo "disk full" >&2; exit 1; }; cat "$1" > "$f" ;;
esac
"""
_OWN_LINE = "0 9 * * * /usr/bin/true my own job\n"


class Machine:
    """launchctl, claude and pgrep, over what they would change."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.loaded: set[str] = set()
        self.stuck: set[str] = set()
        self.app_open = False
        self.wakes = False
        self.plugin = True
        self.failing: str | None = None  # a word of the command that fails
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str]) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        code, out = 0, ""
        if self.failing in argv:
            return subprocess.CompletedProcess(argv, 1, "", "it broke")
        match [Path(argv[0]).name, *argv[1:]]:
            case ["launchctl", "print", target]:
                code = 0 if target.rpartition("/")[2] in self.loaded else 113
            case ["launchctl", "bootout", target]:
                label = target.rpartition("/")[2]
                if label not in self.stuck:
                    self.loaded.discard(label)
            case ["pgrep", *_]:
                code = 0 if self.app_open else 1
            case ["pmset", *_]:
                out = "Repeating power events:\n  wakepoweron at 6:55AM every day\n" if self.wakes else ""
            case ["claude", "plugin", "list", "--json"]:
                entry = {"id": "scout@scout-plugin", "installPath": "/x"}
                out = json.dumps([entry] if self.plugin else [])
            case ["claude", "plugin", "uninstall", *_]:
                self.plugin = False
            case ["claude", "plugin", "marketplace", "remove", "scout-plugin"]:
                (self.home / ".claude/plugins/known_marketplaces.json").write_text("{}")
            case _:
                raise AssertionError(f"unexpected command: {argv}")
        return subprocess.CompletedProcess(argv, code, out, "")


def _write(path: Path, text: str = "x", mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    vault = home / "Scout"
    _write(vault / "scout-config.yaml", "timezone: UTC\n")
    _write(vault / "knowledge-base" / "people" / "alex.md", "# Alex\n")
    _write(vault / "action-items" / "2026-05-11.md", "- [ ] Reply to Priya\n")
    (vault / ".scout-state").mkdir()
    (vault / ".scout-logs").mkdir()
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    _write(vault / ".git" / "hooks" / "pre-commit", f"#!/bin/sh\n{hook.MARKER}\n", 0o755)

    share = home / ".local" / "share" / "scout"
    _write(share / "engine" / "plugin.json")
    _write(share / "venv" / "bin" / "python")
    _write(home / ".local/bin/scoutctl", f"#!/bin/sh\n{install_scoutctl_shim.SHIM_MARKER}\n", 0o755)
    _write(home / ".local/bin/claude", "#!/bin/sh\nexit 1\n", 0o755)
    _write(home / ".claude/plugins/known_marketplaces.json", '{"scout-plugin": {}}')
    _write(home / ".claude/plugins/cache/scout-plugin/scout/1.0.0/x")
    _write(home / ".claude/plugins/cache/another/x")
    _write(home / ".claude/settings.json", "{}")
    _write(home / ".scout-secrets/agnes", "k")
    _write(engine_pointer.pointer_path(home), _pointer(home, "install.sh"))
    _write(home / ".config/scout" / claude_auth.TOKEN_FILENAME, "token\n", 0o600)

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setattr(claude_auth, "_system", lambda: "Linux")
    bin_dir = tmp_path / "bin"
    _write(bin_dir / "crontab", _CRONTAB, 0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:/usr/bin:/bin")
    monkeypatch.setenv("FAKE_CRONTAB", str(_write(tmp_path / "crontab", _OWN_LINE)))
    return home


def _pointer(home: Path, managed_by: str, root: str | None = None) -> str:
    return engine_pointer.EnginePointer(
        version="1.0.0",
        engine_root=root or str(home / ".local/share/scout/engine"),
        python="/x",
        scoutctl="/x",
        vault=str(home / "Scout"),
        managed_by=managed_by,
        written_at="2026-05-11T00:00:00Z",
    ).to_json()


@pytest.fixture
def machine(home: Path) -> Machine:
    return Machine(home)


def _plan(home: Path, machine: Machine, system: str = "Linux") -> uninstall.Plan:
    return uninstall.plan(home=home, env=dict(os.environ), system=system, run=machine, sleep=lambda _s: None)


def _mac(home: Path, machine: Machine, *more: str) -> None:
    for label in (*uninstall.JOB_LABELS, *more):
        data = {"Label": label, "EnvironmentVariables": {"SCOUT_DATA_DIR": str(home / "Scout")}}
        plist = home / "Library/LaunchAgents" / f"{label}.plist"
        plist.parent.mkdir(parents=True, exist_ok=True)
        plist.write_bytes(plistlib.dumps(data))
        machine.loaded.add(label)


def _cron(home: Path) -> None:
    install_cron.install_cron(home=home, backup_dir=home)


def _files(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def _crontab() -> str:
    return Path(os.environ["FAKE_CRONTAB"]).read_text()


# ----- all of it -----------------------------------------------------------


@pytest.mark.parametrize("system", ["Linux", "Darwin"])
def test_scout_goes_and_every_note_stays(home: Path, machine: Machine, system: str) -> None:
    _mac(home, machine, "com.scout.another") if system == "Darwin" else _cron(home)
    other = _write(home / "Library/LaunchAgents/com.example.other.plist")
    cache = _write(home / "Library/Caches/Scout/lab-weights/x")
    before = _files(home / "Scout")

    said: list[str] = []
    assert uninstall.carry_out(_plan(home, machine, system), say=said.append) is None

    after = _files(home / "Scout")
    assert set(before) - set(after) == {".git/hooks/pre-commit"}
    assert set(after) - set(before) == {".scout-state/pause.json"}
    assert all(after[f] == before[f] for f in after if f in before)
    assert pause.active(home / "Scout", datetime.now(UTC)) is None
    assert not machine.loaded and _crontab() == _OWN_LINE
    for gone in (
        ".local/share/scout",
        ".local/state/scout",
        ".local/bin/scoutctl",
        ".claude/plugins/cache/scout-plugin",
    ):
        assert not (home / gone).exists(), gone
    assert not (home / ".config/scout" / claude_auth.TOKEN_FILENAME).exists()
    assert not machine.plugin and cache.exists() == (system == "Linux")  # a Mac's folder
    for kept in (
        other,
        home / ".claude/settings.json",
        home / ".claude/plugins/cache/another/x",
        home / ".scout-secrets/agnes",
    ):
        assert kept.exists(), kept
    assert not list((home / "Library/LaunchAgents").glob("com.scout.*"))
    # The engine goes last: what comes before it needs it.
    assert said[-1].startswith("removed the engine") and ("job com.scout" in said[0] or "crontab" in said[0])
    # Nothing is left to do.
    assert _plan(home, machine, system).steps == []


def test_a_plan_changes_nothing_and_says_what_stays(home: Path, machine: Machine) -> None:
    _cron(home)
    before, crontab = _files(home), _crontab()
    plan = _plan(home, machine)
    assert _files(home) == before and _crontab() == crontab
    assert plan.kept[0].startswith("~/Scout: every note")
    assert any(".scout-secrets" in k for k in plan.kept)


def test_no_option_deletes_notes() -> None:
    params = {p.name for c in app.registered_commands if c.name == "uninstall" for p in _options(c)}
    assert params == {"dry_run", "yes"}


def _options(command: object) -> list:
    import inspect

    return list(inspect.signature(command.callback).parameters.values())  # type: ignore[attr-defined]


# ----- never a vault -------------------------------------------------------


def test_a_known_vault_inside_the_engines_folder_stays_and_the_rest_goes(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = home / ".local/share/scout"
    shutil.move(home / "Scout", share / "notes")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(share / "notes"))
    before = _files(share / "notes")
    assert uninstall.carry_out(_plan(home, machine), say=lambda _s: None) is None
    after = _files(share / "notes")
    assert [f.name for f in share.iterdir()] == ["notes"]
    assert set(before) - set(after) == {".git/hooks/pre-commit"} and all(
        after[f] == before[f] for f in after if f in before
    )


def test_an_engine_folder_with_an_unknown_vault_in_it_is_left_alone(home: Path, machine: Machine) -> None:
    inside = home / ".local/share/scout/notes"
    _write(inside / "scout-config.yaml")
    (inside / ".scout-state").mkdir()
    _write(inside / "note.md")
    before = _files(home / ".local/share/scout")
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    assert stopped is not None and str(inside) in stopped.why and "left alone" in stopped.why
    assert _files(home / ".local/share/scout") == before


def test_a_linked_folder_loses_the_link_not_what_it_points_at(home: Path, machine: Machine) -> None:
    share = home / ".local/share/scout"
    elsewhere = home / "elsewhere"
    shutil.move(share, elsewhere)
    share.symlink_to(elsewhere)
    assert uninstall.carry_out(_plan(home, machine), say=lambda _s: None) is None
    assert not share.is_symlink() and (elsewhere / "engine/plugin.json").exists()


def test_a_checkout_of_your_own_stays(home: Path, machine: Machine) -> None:
    checkout = _write(home / "code/scout/plugin/x").parent
    engine_pointer.pointer_path(home).write_text(_pointer(home, "dev", str(checkout)))
    plan = _plan(home, machine)
    assert any("~/code/scout/plugin: your own" in k for k in plan.kept)
    assert uninstall.carry_out(plan, say=lambda _s: None) is None
    assert (checkout / "x").exists()


@pytest.mark.parametrize("managed_by", ["dev", "install.sh"])
def test_a_checkout_in_the_engines_folder_stays(home: Path, machine: Machine, managed_by: str) -> None:
    share = home / ".local/share/scout"
    work = _write(share / "src/scout/plugin/uncommitted.py")
    (share / "src/scout/.git").mkdir()
    if managed_by == "dev":  # else it isn't the pointer's, and its .git alone says what it is
        engine_pointer.pointer_path(home).write_text(_pointer(home, "dev", str(work.parent)))
    plan = _plan(home, machine)
    assert any("src/scout" in k for k in plan.kept)
    assert uninstall.carry_out(plan, say=lambda _s: None) is None
    assert work.exists() and not (share / "venv").exists() and not (share / "engine").exists()
    assert _plan(home, machine).steps == []


def test_a_checkout_that_appears_after_the_plan_stays(home: Path, machine: Machine) -> None:
    plan = _plan(home, machine)
    work = _write(home / ".local/share/scout/engine/.git/HEAD")
    stopped = uninstall.carry_out(plan, say=lambda _s: None)
    assert stopped is not None and "left alone" in stopped.why and work.exists()


def test_a_job_that_only_shares_the_prefix_is_left_to_the_person(home: Path, machine: Machine) -> None:
    _mac(home, machine)
    agents = home / "Library/LaunchAgents"

    def job(label: str, *argv: str) -> Path:
        (agents / f"{label}.plist").write_bytes(plistlib.dumps({"Label": label, "ProgramArguments": list(argv)}))
        machine.loaded.add(label)
        return agents / f"{label}.plist"

    theirs = [
        job("com.scout.troop", "/usr/local/bin/troop"),
        job("com.scout.camp", "/usr/bin/rsync", f"{home}/Scout", "/Volumes/Backup"),
    ]
    ours = job("com.scout.mine", "/bin/sh", "-c", f"{home}/.local/bin/scoutctl health >> /tmp/x")
    plan = _plan(home, machine, "Darwin")
    assert [any(label in b for b in plan.by_hand) for label in ("com.scout.troop", "com.scout.camp")] == [True, True]
    assert uninstall.carry_out(plan, say=lambda _s: None) is None
    assert all(p.exists() for p in theirs) and not ours.exists()
    assert machine.loaded == {"com.scout.troop", "com.scout.camp"}


def test_someone_elses_hook_and_scoutctl_stay(home: Path, machine: Machine) -> None:
    theirs = [_write(home / "Scout/.git/hooks/pre-commit", "#!/bin/sh\n"), _write(home / ".local/bin/scoutctl", "mine")]
    assert uninstall.carry_out(_plan(home, machine), say=lambda _s: None) is None
    assert all(f.exists() for f in theirs)


def test_unsent_changes_to_scout_itself_stay(home: Path, machine: Machine) -> None:
    staged = home / ".local/state/scout/run-brokers/engine-push/staged/fix-x.git"
    _write(staged / "HEAD")
    plan = _plan(home, machine)
    assert any("scoutctl engine list" in k for k in plan.kept)
    assert uninstall.carry_out(plan, say=lambda _s: None) is None
    assert (staged / "HEAD").exists() and not engine_pointer.pointer_path(home).exists()


# ----- what has to happen first --------------------------------------------


def _live_run(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(run_state, "run_state", lambda *_a, **_k: run_state.RunState(holder=1, mode="dreaming"))


def test_a_run_going_on_comes_first(home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    _live_run(monkeypatch)
    (first,) = _plan(home, machine).first
    assert "a dreaming run is going" in first


def test_an_open_app_comes_first(home: Path, machine: Machine) -> None:
    _mac(home, machine)
    machine.app_open = True
    assert any("Scout.app is open" in f for f in _plan(home, machine, "Darwin").first)


def test_a_run_that_starts_after_the_plan_stops_it_with_nothing_changed(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cron(home)
    plan, before, crontab = _plan(home, machine), _files(home / ".local"), _crontab()
    _live_run(monkeypatch)
    stopped = uninstall.carry_out(plan, say=lambda _s: None)
    assert stopped is not None and "dreaming" in stopped.why and not stopped.paused
    assert _files(home / ".local") == before and _crontab() == crontab
    assert pause.active(home / "Scout", datetime.now(UTC)) is None


# ----- failures ------------------------------------------------------------


def test_a_job_that_will_not_stop_keeps_the_engine(home: Path, machine: Machine) -> None:
    _mac(home, machine)
    machine.stuck.add("com.scout.heartbeat")
    stopped = uninstall.carry_out(_plan(home, machine, "Darwin"), say=lambda _s: None)
    assert stopped is not None and "com.scout.heartbeat" in stopped.why and stopped.paused
    assert (home / ".local/share/scout/engine").exists() and machine.plugin
    assert pause.active(home / "Scout", datetime.now(UTC)) is not None  # still installed, and held
    machine.stuck.clear()  # and the second try finishes
    assert uninstall.carry_out(_plan(home, machine, "Darwin"), say=lambda _s: None) is None
    assert not (home / ".local/share/scout").exists()
    assert pause.active(home / "Scout", datetime.now(UTC)) is None


def test_ctrl_c_says_what_is_left_and_that_scout_stays_paused(home: Path, machine: Machine) -> None:
    _cron(home)
    plan = _plan(home, machine)

    def interrupted() -> None:
        raise KeyboardInterrupt

    plan.steps[0] = uninstall.Step(plan.steps[0].what, interrupted)
    stopped = uninstall.carry_out(plan, say=lambda _s: None)
    assert stopped is not None and stopped.paused and len(stopped.left) == len(plan.steps)
    assert pause.active(home / "Scout", datetime.now(UTC)) is not None


@pytest.mark.parametrize("error", [OSError("disk full"), KeyboardInterrupt()])
def test_a_second_vault_that_cannot_be_paused_frees_the_first(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    second = home / "Second"
    (second / ".scout-state").mkdir(parents=True)
    engine_pointer.pointer_path(home).write_text(_pointer(home, "install.sh").replace(f"{home}/Scout", str(second)))
    plan, real = _plan(home, machine), pause.start
    assert len(plan.vaults) == 2

    def start(vault: Path, **kwargs):
        if vault == plan.vaults[1]:
            raise error
        return real(vault, **kwargs)

    monkeypatch.setattr(pause, "start", start)
    stopped = uninstall.carry_out(plan, say=lambda _s: None)
    assert stopped is not None and not stopped.paused
    assert pause.active(plan.vaults[0], datetime.now(UTC)) is None


def test_a_crontab_that_cannot_be_read_comes_first(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable() -> str:
        raise install_cron.CrontabApplyError("could not read your crontab")

    monkeypatch.setattr(install_cron, "_list_crontab", unreadable)
    assert any("could not read your crontab" in f for f in _plan(home, machine).first)


def test_a_crontab_that_cannot_be_written_keeps_the_engine(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cron(home)
    monkeypatch.setenv("FAKE_CRONTAB_BROKEN", "1")
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    assert stopped is not None and "crontab" in stopped.why
    assert (home / ".local/share/scout/engine").exists()


@pytest.mark.parametrize("edited", [False, True])
def test_a_crontab_block_without_its_end_never_leaves_a_job_without_its_engine(
    home: Path, machine: Machine, edited: bool
) -> None:
    _cron(home)
    crontab = _crontab().replace(install_cron.BLOCK_CLOSE + "\n", "")
    if edited:
        crontab = crontab.replace("*/5 * * * *", "*/7 * * * *")
    Path(os.environ["FAKE_CRONTAB"]).write_text(crontab)
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    # Whether the installer can take such a block out is its business. Either no job is left, or the engine is there.
    jobs = [line for line in _crontab().splitlines() if "scoutctl" in line and line.startswith("*/")]
    assert _OWN_LINE in _crontab()
    if stopped is None:
        assert not jobs
    else:
        assert "crontab -e" in stopped.why and (home / ".local/share/scout/engine").exists()
    assert stopped is not None or not edited


def test_lines_an_unclosed_block_leaves_behind_stop_it(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cron(home)
    line = "*/7 * * * * scoutctl schedule tick"

    def takes_the_marker_only(*, home: Path) -> None:
        Path(os.environ["FAKE_CRONTAB"]).write_text(f"{_OWN_LINE}{line}\n")

    monkeypatch.setattr(install_cron, "uninstall_cron", takes_the_marker_only)
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    assert stopped is not None and line in stopped.why and "crontab -e" in stopped.why
    assert (home / ".local/share/scout/engine").exists()
    assert any(line in f for f in _plan(home, machine).first)  # and running it again says so first


@pytest.mark.parametrize(
    ("line", "runs_scout"),
    [
        ("0 8 * * * {home}/Scout/run-scout.sh", True),
        ("0 8 * * * {home}/.local/bin/scoutctl health", True),
        ("0 8 * * * rsync -a {home}/Scout /backup", False),
        ("# 0 8 * * * scoutctl health", False),
    ],
)
def test_crontab_lines_of_your_own_that_run_scout_come_first(
    home: Path, machine: Machine, line: str, runs_scout: bool
) -> None:
    line = line.format(home=home)
    Path(os.environ["FAKE_CRONTAB"]).write_text(f"{line}\n")
    assert any(line in f for f in _plan(home, machine).first) == runs_scout


def test_jobs_left_without_a_vault_are_removed(home: Path, machine: Machine) -> None:
    _mac(home, machine)
    shutil.rmtree(home / "Scout")
    assert uninstall.carry_out(_plan(home, machine, "Darwin"), say=lambda _s: None) is None
    assert not machine.loaded and not (home / "Scout").exists()


def test_a_repeating_wake_is_left_to_the_person(home: Path, machine: Machine) -> None:
    machine.wakes = True
    assert any("sudo pmset repeat cancel" in b for b in _plan(home, machine, "Darwin").by_hand)


@pytest.mark.parametrize("word", ["uninstall", "remove"])
def test_a_plugin_claude_will_not_remove_keeps_the_engine(home: Path, machine: Machine, word: str) -> None:
    machine.failing = word
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    assert stopped is not None and "it broke" in stopped.why and not stopped.paused
    assert (home / ".local/share/scout/engine").exists() and (home / ".local/bin/scoutctl").exists()


def test_a_plugin_with_no_claude_to_remove_it_comes_first(home: Path, machine: Machine) -> None:
    (home / ".local/bin/claude").unlink()
    assert any("Claude Code isn't on your PATH" in f for f in _plan(home, machine).first)


def test_a_folder_that_cannot_be_deleted_is_reported(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(path: Path) -> None:
        raise PermissionError(13, "Permission denied", str(path))

    monkeypatch.setattr(uninstall.shutil, "rmtree", refuse)
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    assert stopped is not None and "couldn't delete" in stopped.why and "Permission denied" in stopped.why


def test_an_engine_folder_that_cannot_be_read_comes_first(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def walk(top: Path, onerror):
        onerror(PermissionError(13, "Permission denied"))
        return iter(())

    monkeypatch.setattr(uninstall.os, "walk", walk)
    plan = _plan(home, machine)
    assert any("can't look inside" in f for f in plan.first)
    assert not any(s.what.startswith("the engine") for s in plan.steps)


def test_a_loaded_job_without_its_file_and_a_damaged_file_are_removed(home: Path, machine: Machine) -> None:
    machine.loaded.add("com.scout.heartbeat")
    damaged = _write(home / "Library/LaunchAgents/com.scout.schedule-tick.plist", "not a plist")
    assert uninstall.carry_out(_plan(home, machine, "Darwin"), say=lambda _s: None) is None
    assert not machine.loaded and not damaged.exists()


def test_a_keychain_that_will_not_answer_is_left_to_the_person(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(_self: object) -> bool:
        raise OSError("the Keychain may be locked")

    monkeypatch.setattr(claude_auth.FileTokenStore, "exists", locked)
    assert any("Keychain may be locked" in b and "auth clear" in b for b in _plan(home, machine).by_hand)


def test_a_token_that_cannot_be_removed_keeps_the_engine(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def locked(_store: object) -> bool:
        raise OSError("the Keychain may be locked")

    monkeypatch.setattr(claude_auth, "clear_token", locked)
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    assert stopped is not None and "stored Claude token" in stopped.why
    assert (home / ".local/share/scout/engine").exists()


def test_a_pause_that_cannot_be_ended_is_reported(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def full(*_a: object, **_k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(pause, "resume", full)
    stopped = uninstall.carry_out(_plan(home, machine), say=lambda _s: None)
    assert stopped is not None and "couldn't end the pause" in stopped.why and stopped.paused


def test_a_link_that_appears_after_the_plan_is_only_unlinked(home: Path, machine: Machine) -> None:
    plan = _plan(home, machine)
    share, kept = home / ".local/share/scout", home / "kept"
    shutil.move(share, kept)
    share.symlink_to(kept)
    assert uninstall.carry_out(plan, say=lambda _s: None) is None
    assert not share.is_symlink() and (kept / "engine/plugin.json").exists()


def test_what_is_gone_by_the_time_its_step_comes_is_no_failure(home: Path, machine: Machine) -> None:
    plan = _plan(home, machine)
    shutil.rmtree(home / ".local/share/scout")
    assert uninstall.carry_out(plan, say=lambda _s: None) is None


def test_a_vault_outside_the_home_folder_is_named_by_its_whole_path(
    home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    elsewhere = home.parent / "Elsewhere"
    shutil.move(home / "Scout", elsewhere)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(elsewhere))
    assert _plan(home, machine).kept[0].startswith(f"{elsewhere}: every note")


def test_a_lab_experiment_comes_first(home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uninstall.lab_runs, "live", lambda *_a: [object()])
    assert any("Lab experiment is running" in f for f in _plan(home, machine).first)


def test_the_app_and_the_mcp_servers_files_are_named(home: Path, machine: Machine) -> None:
    (home / "Applications/Scout.app").mkdir(parents=True)
    _write(home / ".scout-mcp/token")
    plan = _plan(home, machine, "Darwin")
    assert any("Scout.app to the Trash" in b for b in plan.by_hand)
    assert any(".scout-mcp" in k for k in plan.kept)


def test_a_missing_program_is_a_failed_command_not_a_crash(tmp_path: Path) -> None:
    assert uninstall._run([str(tmp_path / "nothing")]).returncode == 127
    assert uninstall._run(["/bin/sh", "-c", "echo hi"]).stdout == "hi\n"


# ----- the command ---------------------------------------------------------


@pytest.fixture
def command(home: Path, machine: Machine, monkeypatch: pytest.MonkeyPatch):
    _cron(home)
    todo = _plan(home, machine)
    monkeypatch.setattr(uninstall, "plan", lambda: todo)
    return lambda *args: CliRunner().invoke(app, ["uninstall", *args])


def test_the_command_only_shows_the_plan_without_a_yes(home: Path, command) -> None:
    before = _files(home)
    dry, asked = command("--dry-run"), command()
    assert dry.exit_code == 0 and "This stays:" in dry.output and "~/Scout: every note" in dry.output
    assert asked.exit_code == 1 and "--yes" in asked.output
    assert _files(home) == before


def test_the_command_uninstalls_with_yes(home: Path, command) -> None:
    out = command("--yes")
    assert out.exit_code == 0, out.output
    assert "Scout is uninstalled." in out.output and f"Your notes are where they were: {home / 'Scout'}" in out.output
    assert not (home / ".local/share/scout").exists() and (home / "Scout/knowledge-base/people/alex.md").exists()


def test_the_command_says_what_has_to_happen_first(home: Path, command, monkeypatch: pytest.MonkeyPatch) -> None:
    todo = uninstall.plan()
    todo.first.append("Scout.app is open")
    before = _files(home)
    out = command("--yes")
    assert out.exit_code == 1 and "Scout.app is open" in out.output and "Nothing was changed" in out.output
    assert _files(home) == before


def test_the_command_says_where_it_stopped_and_what_is_left(
    home: Path, command, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FAKE_CRONTAB_BROKEN", "1")
    out = command("--yes")
    assert out.exit_code == 1 and "Stopped: couldn't change your crontab" in out.output
    assert "Still to remove:" in out.output and "scoutctl resume" in out.output


def test_the_command_with_nothing_installed_says_so(command, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uninstall, "plan", uninstall.Plan)
    out = command("--yes")
    assert out.exit_code == 0 and "nothing to remove" in out.output


@pytest.mark.parametrize(("answer", "gone"), [("\n", False), ("y\n", True)])
def test_the_command_asks_and_enter_means_no(
    home: Path, command, monkeypatch: pytest.MonkeyPatch, answer: str, gone: bool
) -> None:
    monkeypatch.setattr("scout.cli._interactive", lambda: True)
    out = CliRunner().invoke(app, ["uninstall"], input=answer)
    assert out.exit_code == 0 and "Remove these? [y/N]" in out.output
    assert (not (home / ".local/share/scout").exists()) == gone
