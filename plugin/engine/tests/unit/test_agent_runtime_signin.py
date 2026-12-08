"""``scoutctl agent-runtime signin antigravity`` (plan 2C.5): the owner signs the run template in.

agy starts interactively with ``HOME`` the template and its file token store forced, so the sign-in is a file that
every clone carries. Here the interactive CLI is a stand-in that writes what agy's sign-in leaves; nothing starts
the real CLI and nothing signs in.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import auth_cache, install, oneshot, run_home
from scout.agent_runtimes.base import RuntimeAuth
from scout.cli import app
from scout.kb import hook_paths

RID = "antigravity"
AGY = Path("/usr/local/bin/agy")
SIGNIN_REL = hook_paths.AGENT_TOKEN_FILES[RID][0]
HISTORY = ".gemini/antigravity-cli/history.jsonl"
STRAY = install.STRAY[RID][0]


@pytest.fixture(autouse=True)
def _no_real_agy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    root = tmp_path.resolve() / "account"
    root.mkdir()
    return root


@pytest.fixture
def signed_in(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """The clone check after the sign-in: recorded as signed in, never a real agy."""
    calls: list[Any] = []

    def status(adapter: Any, binary: Path, *, refresh: bool = False, base: Path | None = None) -> RuntimeAuth:
        calls.append((adapter.id, binary, refresh, base))
        return RuntimeAuth(signed_in=True, mode="per-run home", detail="signed in (per-run home)")

    monkeypatch.setattr(auth_cache, "status", status)
    return calls


def _first_start(argv: list[str], **kw: Any) -> oneshot.Result:
    home = Path(kw["env"]["HOME"])
    for rel in install.FIRST_START_FILES[RID]:
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("{}\n")
    return oneshot.Result(1, "")


def _template(base: Path) -> Path:
    install.install(RID, binary=AGY, base=base, runner=_first_start, scoutctl=Path("/opt/scout/bin/scoutctl"))
    return run_home.template_dir(RID, base)


class Agy:
    """agy in the owner's terminal: records how it was started, then leaves what a sign-in leaves."""

    def __init__(self, *, stray: bool = False) -> None:
        self.calls: list[tuple[list[str], dict[str, str], str]] = []
        self.stray = stray

    def __call__(self, argv: list[str], *, env: dict[str, str], cwd: str) -> int:
        self.calls.append((argv, dict(env), cwd))
        home = Path(env["HOME"])
        (home / SIGNIN_REL).parent.mkdir(parents=True, exist_ok=True)
        (home / SIGNIN_REL).write_text("synthetic-sign-in\n")
        (home / HISTORY).write_text("{}\n")
        (home / ".gemini" / "antigravity-cli" / "log").mkdir(exist_ok=True)
        if self.stray:
            (home / STRAY).mkdir(parents=True)
            (home / STRAY / "credential-user-scope").write_text("x\n")
        return 0


def test_signin_starts_agy_in_the_template_with_a_runs_environment(base: Path, signed_in: list[Any]) -> None:
    template = _template(base)
    agy = Agy()
    env = {"PATH": "/usr/bin:/bin", "HOME": "/h", "GEMINI_API_KEY": "k", "XDG_CONFIG_HOME": "/h/.config"}
    report = install.signin(RID, binary=AGY, base=base, env=env, interactive=agy, tty=True)
    [(argv, run_env, cwd)] = agy.calls
    assert argv == [str(AGY)]  # interactive: no subcommand
    assert run_env["HOME"] == str(template) and "GEMINI_API_KEY" not in run_env and "XDG_CONFIG_HOME" not in run_env
    assert run_env["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1" and run_env["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1"
    assert cwd != str(template) and not Path(cwd).exists()  # an empty folder, gone after
    assert (template / SIGNIN_REL).read_text() == "synthetic-sign-in\n"  # kept: every clone carries it
    assert not (template / HISTORY).exists() and not (template / ".gemini" / "antigravity-cli" / "log").exists()
    assert f"removed {HISTORY}" in report.changed
    assert report.drift == [] and report.signed_in is True
    assert signed_in == [(RID, AGY, True, base)]  # a clone checked, the answer recorded for health and the check


def test_signin_needs_a_template(base: Path) -> None:
    agy = Agy()
    with pytest.raises(install.InstallError, match="no template to sign in yet: run scoutctl agent-runtime install"):
        install.signin(RID, binary=AGY, base=base, interactive=agy, tty=True)
    assert agy.calls == []


def test_signin_needs_a_terminal(base: Path) -> None:
    _template(base)
    agy = Agy()
    with pytest.raises(install.InstallError, match="interactive: run this in a terminal"):
        install.signin(RID, binary=AGY, base=base, interactive=agy, tty=False)
    assert agy.calls == []


def test_signin_refuses_a_template_holding_bin(base: Path) -> None:
    template = _template(base)
    (template / run_home.FORBIDDEN[RID][0]).mkdir(parents=True)
    agy = Agy()
    with pytest.raises(install.InstallError, match="holds .gemini/antigravity-cli/bin"):
        install.signin(RID, binary=AGY, base=base, interactive=agy, tty=True)
    assert agy.calls == []


def test_signin_says_when_agy_cant_start(base: Path) -> None:
    _template(base)

    def missing(argv: list[str], **_kw: Any) -> int:
        raise FileNotFoundError(argv[0])

    with pytest.raises(install.InstallError, match="the CLI didn't start"):
        install.signin(RID, binary=AGY, base=base, interactive=missing, tty=True)


def test_signin_refuses_a_template_with_a_link_where_agy_writes(base: Path, tmp_path: Path) -> None:
    template = _template(base)
    (tmp_path / "elsewhere").mkdir()
    (template / ".local" / "share").rmdir()
    (template / ".local" / "share").symlink_to(tmp_path / "elsewhere")
    agy = Agy()
    with pytest.raises(install.InstallError, match="won't start the CLI in a template shaped like that"):
        install.signin(RID, binary=AGY, base=base, interactive=agy, tty=True)
    assert agy.calls == []


def test_signin_says_when_it_cant_prune_the_session(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _template(base)

    def prune(_home: Path, _rid: str) -> list[str]:
        raise run_home.RunHomeError("synthetic prune failure")

    monkeypatch.setattr(run_home, "prune", prune)
    with pytest.raises(install.InstallError, match="synthetic prune failure"):
        install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)


def test_install_says_when_it_cant_make_the_xdg_folders(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def make(_home: Path) -> list[str]:
        raise run_home.RunHomeError("synthetic xdg failure")

    monkeypatch.setattr(run_home, "make_xdg_folders", make)
    with pytest.raises(install.InstallError, match="synthetic xdg failure"):
        _template(base)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_a_sign_in_the_owner_cant_open_is_a_problem(base: Path, signed_in: list[Any]) -> None:
    template = _template(base)
    install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    (template / SIGNIN_REL).chmod(0)
    try:
        _changed, problems = install.sign_in_file_problems(RID, template)
    finally:
        (template / SIGNIN_REL).chmod(0o600)
    assert problems and f"sign-in {SIGNIN_REL} can't be read" in problems[0]


def test_the_interactive_cli_is_its_exit_code(tmp_path: Path) -> None:
    import sys

    argv = [sys.executable, "-c", "raise SystemExit(3)"]
    assert install._interactive(argv, env=dict(os.environ), cwd=str(tmp_path)) == 3


def test_a_keychain_fallback_left_in_the_template_is_drift(base: Path, signed_in: list[Any]) -> None:
    """agy's Keychain fallback writes outside its own folder (2C.4 v2 spike): reported, never kept quietly."""
    template = _template(base)
    report = install.signin(RID, binary=AGY, base=base, interactive=Agy(stray=True), tty=True)
    [line] = report.drift
    assert line.startswith(f"the template holds {STRAY}") and "scoutctl agent-runtime signin antigravity" in line
    check = install.install(RID, binary=None, check=True, base=base, scoutctl=Path("/opt/scout/bin/scoutctl"))
    assert line in check.drift
    assert (template / STRAY).is_dir()  # the owner's to remove


def test_install_and_its_check_keep_the_sign_in(base: Path, signed_in: list[Any]) -> None:
    template = _template(base)
    install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    scoutctl = Path("/opt/scout/bin/scoutctl")
    assert install.install(RID, binary=None, check=True, base=base, scoutctl=scoutctl).drift == []
    install.install(RID, binary=AGY, base=base, runner=_first_start, scoutctl=scoutctl)
    assert (template / SIGNIN_REL).read_text() == "synthetic-sign-in\n"


def test_signin_makes_the_sign_in_readable_by_the_owner_only(base: Path, signed_in: list[Any]) -> None:
    """agy may write it wider than 600 (the stand-in does): Scout keeps the owner's file private (#911 review, N1)."""
    template = _template(base)
    report = install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    path = template / SIGNIN_REL
    assert path.stat().st_mode & 0o777 == 0o600 and not path.is_symlink()
    assert any(line.startswith(f"made {SIGNIN_REL} readable by you only (mode 600") for line in report.changed)
    assert report.drift == []


def test_check_reports_a_sign_in_wider_than_600_and_install_tightens_it(base: Path, signed_in: list[Any]) -> None:
    template = _template(base)
    install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    path = template / SIGNIN_REL
    path.chmod(0o644)
    scoutctl = Path("/opt/scout/bin/scoutctl")
    [line] = install.install(RID, binary=None, check=True, base=base, scoutctl=scoutctl).drift
    assert f"{SIGNIN_REL} is readable by others (mode 644)" in line
    assert path.stat().st_mode & 0o777 == 0o644  # --check writes nothing
    report = install.install(RID, binary=AGY, base=base, runner=_first_start, scoutctl=scoutctl)
    assert path.stat().st_mode & 0o777 == 0o600 and f"made {SIGNIN_REL} readable by you only" in report.changed[0]
    assert path.read_text() == "synthetic-sign-in\n"


@pytest.mark.parametrize("shape", ["link", "folder"])
def test_a_sign_in_that_isnt_a_plain_file_is_refused_everywhere(base: Path, signed_in: list[Any], shape: str) -> None:
    template = _template(base)
    path = template / SIGNIN_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    outside = base / "elsewhere"
    outside.write_text("synthetic\n")
    outside.chmod(0o644)
    if shape == "link":
        path.symlink_to(outside)
    else:
        path.mkdir()
    what = "is a link" if shape == "link" else "isn't a plain file"
    scoutctl = Path("/opt/scout/bin/scoutctl")
    drift = install.install(RID, binary=None, check=True, base=base, scoutctl=scoutctl).drift
    assert any(f"sign-in {SIGNIN_REL} {what}" in line and "sign in again" in line for line in drift)
    with pytest.raises(install.InstallError, match=what):
        install.install(RID, binary=AGY, base=base, runner=_first_start, scoutctl=scoutctl)
    agy = Agy()
    with pytest.raises(install.InstallError, match=what):
        install.signin(RID, binary=AGY, base=base, interactive=agy, tty=True)
    assert agy.calls == []  # agy never wrote a sign-in through it
    # Nothing went through a link: not agy's sign-in, not install's chmod.
    assert outside.read_text() == "synthetic\n" and outside.stat().st_mode & 0o777 == 0o644


def test_a_sign_in_readable_by_the_owner_only_is_left_as_it_is(base: Path, signed_in: list[Any]) -> None:
    """400 is as private as 600: install takes off group and other bits only (#911 review, round 2)."""
    template = _template(base)
    install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    path = template / SIGNIN_REL
    path.chmod(0o440)
    scoutctl = Path("/opt/scout/bin/scoutctl")
    report = install.install(RID, binary=AGY, base=base, runner=_first_start, scoutctl=scoutctl)
    assert path.stat().st_mode & 0o777 == 0o400 and f"made {SIGNIN_REL} readable by you only (mode 400, was 440)" in (
        report.changed
    )
    assert install.install(RID, binary=None, check=True, base=base, scoutctl=scoutctl).drift == []
    assert path.stat().st_mode & 0o777 == 0o400


def test_a_hard_linked_sign_in_is_refused_and_never_changed(base: Path, signed_in: list[Any]) -> None:
    """A second name for the file (a hard link from outside the template): install's chmod, and agy's next write,
    would reach it (#911 review, round 2)."""
    template = _template(base)
    install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    path = template / SIGNIN_REL
    path.chmod(0o644)
    outside = base / "elsewhere"
    os.link(path, outside)
    scoutctl = Path("/opt/scout/bin/scoutctl")
    drift = install.install(RID, binary=None, check=True, base=base, scoutctl=scoutctl).drift
    assert any(f"sign-in {SIGNIN_REL} has another name (a hard link)" in line for line in drift)
    with pytest.raises(install.InstallError, match="hard link"):
        install.install(RID, binary=AGY, base=base, runner=_first_start, scoutctl=scoutctl)
    agy = Agy()
    with pytest.raises(install.InstallError, match="hard link"):
        install.signin(RID, binary=AGY, base=base, interactive=agy, tty=True)
    assert agy.calls == [] and outside.stat().st_mode & 0o777 == 0o644


def test_a_sign_in_of_another_users_is_refused(
    base: Path, signed_in: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    template = _template(base)
    install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    monkeypatch.setattr(install, "_owner_uid", lambda: os.getuid() + 1)
    scoutctl = Path("/opt/scout/bin/scoutctl")
    drift = install.install(RID, binary=None, check=True, base=base, scoutctl=scoutctl).drift
    assert any(f"sign-in {SIGNIN_REL} belongs to another user" in line for line in drift)
    with pytest.raises(install.InstallError, match="belongs to another user"):
        install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    assert (template / SIGNIN_REL).exists()  # never removed for the owner


def test_a_clone_carries_the_sign_in_but_not_the_updaters_files(base: Path, signed_in: list[Any]) -> None:
    """The updater writes update_status.json and update.lock even with auto-update off: pruned from each clone,
    left in the template (install reports it there)."""
    template = _template(base)
    install.signin(RID, binary=AGY, base=base, interactive=Agy(), tty=True)
    updater = template / run_home.CLONE_PRUNE[RID][0]
    updater.mkdir(parents=True)
    (updater / "update_status.json").write_text("{}\n")
    (updater / "update.lock").write_text("")
    clone = run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert (clone / SIGNIN_REL).read_text() == "synthetic-sign-in\n"
    assert not (clone / run_home.CLONE_PRUNE[RID][0]).exists()
    assert (updater / "update_status.json").is_file()
    run_home.remove(clone, RID, base)


def test_prune_removes_history_and_only_a_clone_loses_the_updater(base: Path) -> None:
    template = _template(base)
    (template / HISTORY).parent.mkdir(parents=True, exist_ok=True)
    (template / HISTORY).write_text("{}\n")
    (template / run_home.CLONE_PRUNE[RID][0]).mkdir(parents=True)
    assert HISTORY in run_home.prune(template, RID)
    assert (template / run_home.CLONE_PRUNE[RID][0]).is_dir()
    assert run_home.CLONE_PRUNE[RID][0] in run_home.prune(template, RID, clone=True)


# -- the command --------------------------------------------------------------------------------------------------


def _cli(tmp_path: Path, *args: str, **env: str) -> tuple[int, str, str]:
    vault = tmp_path / "Scout"
    (vault / ".scout-state").mkdir(parents=True, exist_ok=True)
    full: dict[str, str | None] = {"SCOUT_DATA_DIR": str(vault), "SCOUT_MODE": None, "SCOUT_READER": None, **env}
    res = CliRunner().invoke(app, ["agent-runtime", "signin", *args], env=full)
    return res.exit_code, res.stdout, res.stderr


def _fake_agy(tmp_path: Path) -> Path:
    path = tmp_path / "bin" / "agy"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 9\n")
    path.chmod(0o755)
    return path


def test_the_cli_signs_in_and_prints_the_report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import broker

    agy = _fake_agy(tmp_path)
    seen: list[Any] = []
    envs: list[dict[str, str]] = []
    owner = {"HOME": str(tmp_path / "account"), "PATH": "/usr/bin:/bin", "SYNTHETIC_OWNER_ENV": "1"}
    monkeypatch.setattr(broker, "owner_env", lambda _environ: dict(owner))

    def signin(rid: str, *, binary: Path, env: dict[str, str]) -> install.InstallReport:
        seen.append((rid, binary))
        envs.append(env)
        report = install.InstallReport(rid, tmp_path / "t")
        report.changed.append(f"removed {HISTORY}")
        report.notes.append("a clone of the template is signed in (signed in (per-run home))")
        report.signed_in = True
        return report

    monkeypatch.setattr(install, "signin", signin)
    code, out, _err = _cli(tmp_path, RID, "--bin", str(agy))
    assert code == 0, out
    assert seen == [(RID, agy)]
    assert envs == [owner]  # the environment the owner check judged, not this process's (#911 review, N2)
    assert out.splitlines()[1:] == [
        f"{RID}: removed {HISTORY}",
        "note: a clone of the template is signed in (signed in (per-run home))",
    ]


def test_the_cli_exits_1_while_a_clone_still_isnt_signed_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    agy = _fake_agy(tmp_path)

    def signin(rid: str, *, binary: Path, env: dict[str, str]) -> install.InstallReport:
        report = install.InstallReport(rid, tmp_path / "t")
        report.signed_in = False
        return report

    monkeypatch.setattr(install, "signin", signin)
    assert _cli(tmp_path, RID, "--bin", str(agy))[0] == 1


def test_the_cli_needs_a_terminal_and_a_template(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    agy = _fake_agy(tmp_path)
    code, _out, err = _cli(tmp_path, RID, "--bin", str(agy))
    assert code == 3 and "signin_failed: there is no template to sign in yet" in err


def test_a_scheduled_run_cant_sign_in(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import broker

    agy = _fake_agy(tmp_path)
    monkeypatch.setattr(install, "signin", lambda *a, **k: pytest.fail("a run started the sign-in"))
    for env in ({"SCOUT_MODE": "research"}, {"SCOUT_READER": "autonomous"}):
        code, _out, err = _cli(tmp_path, RID, "--bin", str(agy), **env)
        assert code == 4 and err.startswith("refused: ") and "sign a runtime in" in err
    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: "this command runs inside a scheduled run")
    assert _cli(tmp_path, RID, "--bin", str(agy))[0] == 4


def test_the_cli_refuses_a_bin_that_isnt_one(tmp_path: Path) -> None:
    code, _out, err = _cli(tmp_path, RID, "--bin", str(tmp_path / "nope"))
    assert code == 2 and "isn't an executable file" in err
    code, _out, err = _cli(tmp_path, RID)  # no agy on PATH
    assert code == 2 and "Antigravity CLI isn't an executable file" in err


def test_the_cli_names_signin_in_its_help() -> None:
    res = CliRunner().invoke(app, ["agent-runtime", "--help"])
    assert "signin" in res.stdout
