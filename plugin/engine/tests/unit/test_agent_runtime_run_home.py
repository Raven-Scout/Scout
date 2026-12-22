"""A per-run HOME for agy (findings §7.4.3 variant a, §7.4.5): cloned from a pruned template, checked, removed.

The account's home is the per-test HOME here (conftest's ``_owner_store_follows_home``), so every run home lives
under the test's own folder. Temp dirs are what a run home may never be in, so the tests that make one say their
folder isn't one (``hook_paths._transient``), the way the run profile's tests do.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import run_home
from scout.cli import app
from scout.kb import hook_paths

RID = "antigravity"


def _template(base: Path) -> Path:
    """A template as install leaves it after agy's first start, before pruning: its first turn's conversation too."""
    t = run_home.template_dir(RID, base)
    data = t / ".gemini" / "antigravity-cli"
    for rel in ("builtin/skills/agy-customizations/SKILL.md", "cache/onboarding.json", "installation_id"):
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_text("x\n")
    (t / ".gemini" / "config").mkdir(parents=True)
    (t / ".gemini" / "config" / "hooks.json").write_text("{}\n")
    for rel in (
        "conversations/c1.db",
        "brain/c1/transcript.jsonl",
        "conversation_summaries.db",
        "conversation_summaries.db-shm",
        "conversation_summaries.db-wal",
        "implicit/i1.pb",
        "log/cli-1.log",
        "cli.log",
        "crashes/c1.txt",
        "history.jsonl",
    ):
        (data / rel).parent.mkdir(parents=True, exist_ok=True)
        (data / rel).write_text("first start\n")
    (data / "cache" / "last_conversations.json").write_text("[]\n")
    return t


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    root = tmp_path.resolve() / "account"
    root.mkdir()
    return root


def test_the_template_prune_list_is_every_conversation_store() -> None:
    """Findings §7.4.3: agy's first start is a `-p` turn, so a template keeps that turn unless these go."""
    assert run_home.PRUNE[RID] == (
        ".gemini/antigravity-cli/conversations",
        ".gemini/antigravity-cli/brain",
        ".gemini/antigravity-cli/conversation_summaries.db",
        ".gemini/antigravity-cli/conversation_summaries.db-shm",
        ".gemini/antigravity-cli/conversation_summaries.db-wal",
        ".gemini/antigravity-cli/cache/last_conversations.json",
        ".gemini/antigravity-cli/implicit",
        ".gemini/antigravity-cli/log",
        ".gemini/antigravity-cli/cli.log",
        ".gemini/antigravity-cli/crashes",
        ".gemini/antigravity-cli/history.jsonl",  # the sign-in session's input (plan 2C.5)
    )
    assert run_home.CLONE_PRUNE[RID] == (".gemini/antigravity-cli/updater",)  # a clone only
    assert run_home.uses_run_home(RID) and not run_home.uses_run_home("claude-code")


def test_prune_removes_them_and_keeps_the_rest(base: Path) -> None:
    t = _template(base)
    assert sorted(run_home.prune(t, RID)) == sorted(run_home.PRUNE[RID])
    data = t / ".gemini" / "antigravity-cli"
    assert not (data / "conversations").exists() and not (data / "brain").exists()
    assert (data / "builtin/skills/agy-customizations/SKILL.md").is_file() and (data / "installation_id").is_file()
    assert run_home.prune(t, RID) == []  # nothing left to remove


@pytest.mark.parametrize("linked", [".gemini", ".gemini/antigravity-cli", ".gemini/antigravity-cli/cache"])
def test_prune_never_removes_through_a_linked_folder(base: Path, tmp_path: Path, linked: str) -> None:
    """#900 review, S1: a template (or clone) whose `.gemini`, `antigravity-cli` or `cache/` is a link is refused
    before anything is removed, by prune and by prepare: the folder the link points at keeps every file."""
    t = _template(base)
    outside = tmp_path / "elsewhere"
    (t / linked).rename(outside)
    (t / linked).symlink_to(outside, target_is_directory=True)
    before = sorted(str(p.relative_to(outside)) for p in outside.rglob("*"))
    with pytest.raises(run_home.RunHomeError, match="is a link"):
        run_home.prune(t, RID)
    with pytest.raises(run_home.RunHomeError, match="is a link"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert sorted(str(p.relative_to(outside)) for p in outside.rglob("*")) == before
    assert list(run_home.runs_dir(RID, base).iterdir()) == []  # the refused clone is removed


def test_prune_refuses_a_home_whose_folder_resolves_outside_it(
    base: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    t = _template(base)
    real = os.path.realpath
    monkeypatch.setattr(
        run_home.os.path, "realpath", lambda p: str(tmp_path / "x") if str(p).endswith("cache") else real(p)
    )
    with pytest.raises(run_home.RunHomeError, match="resolves outside"):
        run_home.prune(t, RID)
    assert (t / ".gemini/antigravity-cli/conversations/c1.db").is_file()  # nothing removed first


def test_a_run_gets_a_fresh_agy_home(base: Path) -> None:
    _template(base)
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert home.parent == run_home.runs_dir(RID, base) and home.name.startswith(f"{os.getpid()}-")
    data = home / ".gemini" / "antigravity-cli"
    assert (data / "installation_id").read_text() == "x\n"
    assert (home / ".gemini" / "config" / "hooks.json").is_file()
    for rel in run_home.PRUNE[RID]:  # even from a template install didn't prune
        assert not (home / rel).exists(), rel
    other = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert other != home  # each run its own
    assert run_home.check(str(home), RID, base) == home


def test_a_run_home_has_empty_private_xdg_folders(base: Path) -> None:
    """The run sandbox protects ~/.config and ~/.local/share by name (#906), so a run can't make them: each run home
    starts with both, empty, 0700, even from a template an older install made without them."""
    template = _template(base)
    assert not (template / ".config").exists() and not (template / ".local").exists()
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    for rel in run_home.XDG_FOLDERS:
        path = home / rel
        assert path.is_dir() and not path.is_symlink() and list(path.iterdir()) == [], rel
        assert path.stat().st_mode & 0o777 == 0o700, rel
    assert not (template / ".config").exists()  # the clone's, never the template's


def test_a_template_s_own_xdg_folders_are_kept(base: Path) -> None:
    template = _template(base)
    (template / ".config").mkdir(mode=0o700)
    (template / ".local" / "share").mkdir(parents=True, mode=0o700)
    assert run_home.make_xdg_folders(template) == []
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert all((home / rel).is_dir() for rel in run_home.XDG_FOLDERS)


def test_xdg_folders_are_never_made_through_a_file(base: Path) -> None:
    template = _template(base)
    (template / ".local").write_text("not a folder\n")
    with pytest.raises(run_home.RunHomeError, match="isn't a folder|couldn't make"):
        run_home.make_xdg_folders(template)


def test_the_run_home_is_removed_after_the_run(base: Path) -> None:
    _template(base)
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    run_home.remove(str(home), RID, base)
    assert not home.exists() and run_home.template_dir(RID, base).is_dir()


def test_a_failed_home_clone_skips_the_run(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(run_home.RunHomeError, match="no antigravity template"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    _template(base)

    def broken(src: Path, dest: Path) -> None:
        dest.mkdir()
        (dest / "half").write_text("x")
        raise run_home.RunHomeError("cloning the template failed (cp exit 1)")

    monkeypatch.setattr(run_home, "_clone", broken)
    with pytest.raises(run_home.RunHomeError, match="cloning"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert list(run_home.runs_dir(RID, base).iterdir()) == []  # nothing left behind


def test_the_run_home_is_outside_temp_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The run profile's PATH rule ignores temp dirs, and a run home's agy writes there: one may never be in one."""
    base = tmp_path.resolve() / "account"  # pytest's tmp_path is a temp dir
    _template(base)
    with pytest.raises(run_home.RunHomeError, match="temp folder"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    with monkeypatch.context() as m:
        m.setattr(hook_paths, "_transient", lambda _d: False)
        home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    with pytest.raises(run_home.RunHomeError, match="temp folder"):
        run_home.check(str(home), RID, base)


def test_the_run_homes_live_under_the_accounts_home_not_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    account = tmp_path / "account"
    monkeypatch.setattr(hook_paths, "account_home", lambda: account)
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    assert run_home.root(RID) == account / ".scout-agent-homes" / RID
    monkeypatch.setattr(hook_paths, "account_home", lambda: hook_paths.NO_ACCOUNT_HOME)
    with pytest.raises(run_home.RunHomeError, match="no home folder"):
        run_home.root(RID)
    with pytest.raises(run_home.RunHomeError, match="doesn't run in a per-run home"):
        run_home.root("claude-code")


def test_check_refuses_anything_but_a_run_home(base: Path, tmp_path: Path) -> None:
    _template(base)
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    runs = run_home.runs_dir(RID, base)
    link = runs / "1-0123456789ab"
    link.symlink_to(home)
    stray = runs / "notes"
    stray.mkdir()
    elsewhere = tmp_path / "1-0123456789ac"
    elsewhere.mkdir()
    for bad in (
        "",
        "relative/1-0123456789ab",
        f"{home}/",
        f"{home}/../{home.name}",
        str(link),
        str(stray),
        str(elsewhere),
        str(run_home.template_dir(RID, base)),
        str(runs / "2-0123456789ab"),  # not made
        str(Path.home()),
    ):
        with pytest.raises(run_home.RunHomeError):
            run_home.check(bad, RID, base)
    with pytest.raises(run_home.RunHomeError):
        run_home.remove(str(link), RID, base)
    assert home.is_dir()


def test_from_env_needs_the_variable(base: Path) -> None:
    _template(base)
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    with pytest.raises(run_home.RunHomeError, match=run_home.ENV):
        run_home.from_env(RID, {}, base)
    assert run_home.from_env(RID, {run_home.ENV: str(home)}, base) == home


def test_a_dead_runners_home_is_reaped_and_a_live_ones_kept(base: Path) -> None:
    _template(base)
    dead = subprocess.Popen(["/bin/sh", "-c", "exit 0"])
    dead.wait()
    stale = run_home.prepare(RID, owner_pid=dead.pid, base=base)
    live = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert not stale.exists() and live.is_dir()  # the second prepare reaped the first


def test_reaping_before_any_run_is_a_no_op(base: Path) -> None:
    assert run_home.reap(RID, base) == []


def test_a_live_process_we_cant_signal_keeps_its_home(base: Path) -> None:
    """pid 1 belongs to root: kill(1, 0) is refused, which still means it is running."""
    _template(base)
    kept = run_home.runs_dir(RID, base) / "1-0123456789ab"
    kept.mkdir(parents=True)
    (run_home.runs_dir(RID, base) / "stray-file").write_text("x")
    run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert kept.is_dir() and (run_home.runs_dir(RID, base) / "stray-file").exists()


def test_the_homes_folders_are_private_as_they_are_made(base: Path) -> None:
    """#900 review, N4: ~/.scout-agent-homes, the runtime's folder, template/ and runs/ are 0700 when made."""
    template = run_home.make_template(RID, base)
    assert template == run_home.template_dir(RID, base) and template.is_dir()
    (template / ".gemini").mkdir()
    run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    top = base / hook_paths.AGENT_HOMES_DIR
    for folder in (top, top / RID, template, run_home.runs_dir(RID, base)):
        assert folder.stat().st_mode & 0o777 == 0o700, folder
    assert run_home.make_template(RID, base) == template  # again: kept


def test_folders_an_older_engine_left_open_are_tightened(base: Path) -> None:
    """#900 follow-up, nit 3: an existing 0755 ~/.scout-agent-homes (and below) is made 0700, not kept."""
    top = base / hook_paths.AGENT_HOMES_DIR
    (top / RID / "runs").mkdir(parents=True, mode=0o755)
    for folder in (top, top / RID, top / RID / "runs"):
        folder.chmod(0o755)
    _template(base).chmod(0o755)
    run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    for folder in (top, top / RID, top / RID / "runs"):
        assert folder.stat().st_mode & 0o777 == 0o700, folder
    run_home.make_template(RID, base)
    assert run_home.template_dir(RID, base).stat().st_mode & 0o777 == 0o700


def test_a_folder_another_runner_made_first_is_fine(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#900 follow-up, nit 2: two runs starting together both make runs/; the second one's mkdir finds it there."""
    _template(base)
    runs = run_home.runs_dir(RID, base)
    real_mkdir = Path.mkdir

    def racing_mkdir(self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False) -> None:
        if self == runs and not self.exists():
            real_mkdir(self, 0o755)  # the other runner, a moment earlier
        real_mkdir(self, mode, parents, exist_ok)

    monkeypatch.setattr(Path, "mkdir", racing_mkdir)
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert home.parent == runs and runs.stat().st_mode & 0o777 == 0o700


def test_a_level_that_is_a_link_or_a_file_is_refused(base: Path, tmp_path: Path) -> None:
    """Never followed, never chmodded through: a link to a real folder elsewhere is refused and that folder kept."""
    real = tmp_path / "elsewhere"
    real.mkdir(mode=0o755)
    real.chmod(0o755)
    (base / hook_paths.AGENT_HOMES_DIR).symlink_to(real)
    with pytest.raises(run_home.RunHomeError, match="is a link"):
        run_home.make_template(RID, base)
    assert real.stat().st_mode & 0o777 == 0o755 and not any(real.iterdir())
    (base / hook_paths.AGENT_HOMES_DIR).unlink()
    (base / hook_paths.AGENT_HOMES_DIR).write_text("x")
    with pytest.raises(run_home.RunHomeError):
        run_home.make_template(RID, base)


def test_a_folder_of_another_account_is_refused(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(os, "getuid", lambda: os.stat(base).st_uid + 1)
    with pytest.raises(run_home.RunHomeError, match="another account"):
        run_home.make_template(RID, base)


def test_a_folder_that_cant_be_made_is_a_run_home_error(base: Path, tmp_path: Path) -> None:
    (base / hook_paths.AGENT_HOMES_DIR).symlink_to(tmp_path / "missing")
    with pytest.raises(run_home.RunHomeError):
        run_home.make_template(RID, base)


def test_a_linked_runs_folder_is_refused(base: Path, tmp_path: Path) -> None:
    _template(base)
    real = tmp_path / "real-runs"
    real.mkdir()
    run_home.runs_dir(RID, base).symlink_to(real)
    with pytest.raises(run_home.RunHomeError, match="is a link"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)


def test_the_clone_is_cp_c_on_macos(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An APFS clone on macOS (near constant time); any failure is a RunHomeError, never a partial home."""
    import shutil
    import types

    _template(base)
    seen: list[list[str]] = []

    def fake_run(argv: list[str], **_kw: object) -> object:
        seen.append(argv)
        shutil.copytree(argv[-2], argv[-1], symlinks=True)
        return types.SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(run_home.sys, "platform", "darwin")
    monkeypatch.setattr(run_home.subprocess, "run", fake_run)
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert seen == [["/bin/cp", "-c", "-R", str(run_home.template_dir(RID, base)), str(home)]]

    monkeypatch.setattr(
        run_home.subprocess, "run", lambda *_a, **_k: types.SimpleNamespace(returncode=1, stderr="cp: clonefile\n")
    )
    with pytest.raises(run_home.RunHomeError, match="cp exit 1"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)

    def boom(*_a: object, **_k: object) -> object:
        raise OSError("no cp")

    monkeypatch.setattr(run_home.subprocess, "run", boom)
    with pytest.raises(run_home.RunHomeError, match="no cp"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert [p.name for p in run_home.runs_dir(RID, base).iterdir()] == [home.name]


def test_the_clone_is_a_copy_elsewhere(base: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _template(base)
    monkeypatch.setattr(run_home.sys, "platform", "linux")
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert (home / ".gemini" / "antigravity-cli" / "installation_id").is_file()
    with pytest.raises(run_home.RunHomeError, match="copying the template failed"):
        run_home._clone(tmp_path / "missing", tmp_path / "dest")


def test_the_template_is_cloned_not_linked(base: Path) -> None:
    _template(base)
    home = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    marker = home / ".gemini" / "antigravity-cli" / "installation_id"
    marker.write_text("changed in the run\n")
    assert (run_home.template_dir(RID, base) / ".gemini/antigravity-cli/installation_id").read_text() == "x\n"


def test_the_hook_layer_protects_the_run_homes_and_the_template(tmp_path: Path) -> None:
    """Both layers share the list (hook_paths.protected_specs): a run's tool can't write the template's hooks, a
    run home or the folder, whatever HOME says. Only the runner, outside any run, makes and removes them."""
    account = hook_paths.account_home()
    template = run_home.template_dir(RID)
    for target in (
        template / ".gemini" / "config" / "hooks.json",
        template / ".gemini" / "antigravity-cli" / "builtin" / "skills" / "x" / "SKILL.md",
        run_home.runs_dir(RID) / "1-0123456789ab" / ".gemini" / "antigravity-cli" / "x",
        account / hook_paths.AGENT_HOMES_DIR,
    ):
        for env in ({"HOME": str(account)}, {"HOME": str(tmp_path / "elsewhere")}):
            assert hook_paths.protected_write(target, None, env) == hook_paths.AGENT_HOMES, (target, env)


# -- the CLI the runners call -------------------------------------------------------------------------------------


def test_home_prepare_and_remove(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    _template(hook_paths.account_home())
    runner = CliRunner()
    made = runner.invoke(app, ["agent-runtime", "home", "prepare", "--runtime", RID, "--owner-pid", str(os.getpid())])
    assert made.exit_code == 0, made.output
    home = Path(made.stdout.strip())
    assert home.parent == run_home.runs_dir(RID)
    gone = runner.invoke(app, ["agent-runtime", "home", "remove", "--runtime", RID, str(home)])
    assert gone.exit_code == 0 and not home.exists()
    again = runner.invoke(app, ["agent-runtime", "home", "remove", "--runtime", RID, str(home)])
    assert again.exit_code == 3 and "run_home_failed" in again.output


def test_home_prepare_without_a_template_exits_3() -> None:
    result = CliRunner().invoke(app, ["agent-runtime", "home", "prepare", "--runtime", RID])
    assert result.exit_code == 3 and "run_home_failed" in result.output


def test_an_agy_profile_is_built_for_its_run_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    _template(hook_paths.account_home())
    home = run_home.prepare(RID, owner_pid=os.getpid())
    result = CliRunner().invoke(app, ["sandbox", "profile", "--runtime", RID, "--agent-home", str(home)])
    assert result.exit_code == 7, result.output  # the tests' default: the switch is off (conftest)
    assert "[scout:sandbox] off" in result.output


def test_no_account_home_means_no_run_home_rules(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import profile as sbx

    monkeypatch.setattr(hook_paths, "account_home", lambda: hook_paths.NO_ACCOUNT_HOME)
    assert sbx.run_home_read_rules(RID, {"HOME": "/x"}) == []
    assert sbx._agent_data_dirs(RID, {"HOME": "/x"}) == set()


def test_claude_code_has_no_run_home() -> None:
    result = CliRunner().invoke(app, ["agent-runtime", "home", "prepare", "--runtime", "claude-code"])
    assert result.exit_code == 0 and result.stdout == ""


def test_an_agy_profile_needs_a_run_home() -> None:
    """No --agent-home, or one that isn't a run home: failed (3), so the runner skips the run (skipped_sandbox)."""
    runner = CliRunner()
    for extra in ([], ["--agent-home", str(Path.home())]):
        result = runner.invoke(app, ["sandbox", "profile", "--runtime", RID, *extra], env={"SCOUT_RUN_SANDBOX": "on"})
        assert result.exit_code == 3, result.output
        assert "failed" in result.output
    claude = runner.invoke(app, ["sandbox", "profile", "--agent-home", str(Path.home())])
    assert claude.exit_code == 3  # claude-code never takes one


# -- the runners ------------------------------------------------------------------------------------------------

TEMPLATES = Path(__file__).resolve().parents[3] / "templates"


@pytest.mark.parametrize(
    "name", ["run-scout.sh.tmpl", "run-dreaming.sh.tmpl", "run-research.sh.tmpl", "run-respond.sh.tmpl"]
)
def test_every_runner_makes_the_run_home_before_the_profile_and_skips_without_it(name: str) -> None:
    text = (TEMPLATES / name).read_text()
    prepare = text.index("agent-runtime home prepare --runtime")
    profile = text.index("sandbox profile --vault")
    assert prepare < profile
    step = text[prepare:profile]
    assert "scout_record_skip skipped_runtime" in step and "exit 0" in step
    assert '${SANDBOX_HOME_ARGS[@]+"${SANDBOX_HOME_ARGS[@]}"}' in text[profile : profile + 300]
    # #900 review, N3: another runtime runs sandboxed or not at all (test_runner_skip_outcomes runs it).
    only = text.index('if [ "$SCOUT_SANDBOX_STATUS" != enforced ] && [ "$SCOUT_AGENT_RUNTIME" != claude-code ]; then')
    assert profile < only < text.index("agent-runtime exec --runtime")
    assert "scout_record_skip skipped_sandbox" in text[only : only + 400]


def test_the_lock_removes_the_run_home_on_exit() -> None:
    text = (TEMPLATES / "scripts" / "scout-lock.sh.tmpl").read_text()
    on_exit = text[text.index("_scout_on_exit() {") :]
    assert on_exit.index("_scout_agent_home_remove") < on_exit.index("_scout_release_lock")
    assert "agent-runtime home remove" in text
