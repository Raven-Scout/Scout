"""``scoutctl agent-runtime install antigravity [--check]`` (plan 2C.4): agy's run-home template, made by the owner.

The account's home is the per-test HOME (conftest), so every template here is under the test's own folder; the
first start goes through an injected runner or a shell stand-in for agy, never the real CLI (PATH holds none).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import health
from scout.agent_runtimes import antigravity_gate, auth_cache, install, oneshot, run_home
from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes.antigravity import Antigravity
from scout.agent_runtimes.base import TIER_F_REQUIRES, Capability
from scout.cli import app
from scout.kb import hook_paths
from tests._agent_runtimes import DummyRuntime, registered

RID = "antigravity"
SCOUTCTL = Path("/opt/scout/engine/bin/scoutctl")
HOOKS = ".gemini/config/hooks.json"


@pytest.fixture(autouse=True)
def _no_real_agy(monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner's own agy may be on the developer's PATH: no test here may find it."""
    monkeypatch.setenv("PATH", "/usr/bin:/bin")


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The account home for install (a temp folder, which a run home may otherwise never be in)."""
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    root = tmp_path.resolve() / "account"
    root.mkdir()
    return root


def _first_start(home: Path, *, leftovers: bool = True) -> None:
    """What `agy models` leaves in a fresh HOME (2C.4 spike, agy 1.5.25), plus the logs a template must not keep."""
    for rel in install.FIRST_START_FILES[RID]:
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("{}\n")
    if leftovers:
        data = home / ".gemini" / "antigravity-cli"
        (data / "log").mkdir(parents=True, exist_ok=True)
        (data / "log" / "cli.log").write_text("started\n")
        (data / "conversation_summaries.db").write_text("db\n")


class Recorder:
    """A stand-in for oneshot.run_group: records the call, then does what agy's first start would."""

    def __init__(
        self,
        *,
        writes: bool = True,
        raises: Exception | None = None,
        returncode: int | None = 1,
        output: str = "not signed in\n",
    ) -> None:
        self.calls: list[tuple[list[str], dict[str, Any]]] = []
        self.writes = writes
        self.raises = raises
        self.returncode = returncode
        self.output = output

    def __call__(self, argv: list[str], **kw: Any) -> oneshot.Result:
        self.calls.append((argv, kw))
        if self.raises is not None:
            raise self.raises
        if self.writes:
            _first_start(Path(kw["env"]["HOME"]))
        return oneshot.Result(self.returncode, self.output)


def _install(base: Path, **kw: Any) -> install.InstallReport:
    args: dict[str, Any] = {"binary": Path("/usr/local/bin/agy"), "scoutctl": SCOUTCTL, "base": base}
    args.update(kw)
    return install.install(RID, **args)


def _hooks(base: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((run_home.template_dir(RID, base) / HOOKS).read_text())
    return loaded


# -- install --------------------------------------------------------------------------------------------------


def test_install_runs_the_first_start_prunes_and_writes_the_hooks(base: Path) -> None:
    runner = Recorder()
    env = {"PATH": "/usr/bin:/bin", "GEMINI_API_KEY": "k", "HOME": "/h", "XDG_CONFIG_HOME": "/h/.config"}
    report = _install(base, runner=runner, env=env)
    template = run_home.template_dir(RID, base)
    assert report.template == template and report.drift == [] and report.foreign == []
    assert report.changed == [
        "ran the CLI's first start in the template",
        "removed .gemini/antigravity-cli/conversation_summaries.db",
        "removed .gemini/antigravity-cli/log",
        "made .config, empty",
        "made .local/share, empty",
        f"wrote Scout's hooks into {HOOKS}",
    ]
    [(argv, kw)] = runner.calls
    assert argv == ["/usr/local/bin/agy", "models"]  # no model turn, no sign-in wait
    assert kw["env"]["HOME"] == str(template) and "GEMINI_API_KEY" not in kw["env"]  # a run's environment
    assert kw["env"]["AGY_CLI_DISABLE_AUTO_UPDATE"] == "1" and "XDG_CONFIG_HOME" not in kw["env"]
    assert kw["env"]["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] == "1"  # the first start too (plan 2C.5)
    assert kw["cwd"] != str(template) and not Path(kw["cwd"]).exists()  # an empty folder, gone after
    assert kw["timeout_s"] == install.FIRST_START_TIMEOUT_S
    assert _hooks(base) == {"scout": antigravity_gate.hook_block(SCOUTCTL)}
    assert (template / HOOKS).stat().st_mode & 0o777 == 0o600
    assert template.stat().st_mode & 0o777 == 0o700
    for rel in run_home.XDG_FOLDERS:  # #906 review: empty and private
        assert list((template / rel).iterdir()) == [] and (template / rel).stat().st_mode & 0o777 == 0o700, rel
    assert install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base).drift == []


def test_install_writes_only_its_own_key(base: Path) -> None:
    template = run_home.make_template(RID, base)
    _first_start(template, leftovers=False)
    mine = {"PreToolUse": [{"matcher": "", "hooks": [{"type": "command", "command": "/usr/local/bin/my-hook"}]}]}
    (template / HOOKS).write_text(json.dumps({"mine": mine, "scout": {"stale": True}}))
    report = _install(base, runner=Recorder(raises=AssertionError("no first start: its files are there")))
    assert report.changed == ["made .config, empty", "made .local/share, empty", f"wrote Scout's hooks into {HOOKS}"]
    assert _hooks(base) == {"mine": mine, "scout": antigravity_gate.hook_block(SCOUTCTL)}


def test_install_is_idempotent(base: Path) -> None:
    _install(base, runner=Recorder())
    before = (run_home.template_dir(RID, base) / HOOKS).read_bytes()
    again = _install(base, runner=Recorder(raises=AssertionError("no second first start")))
    assert again.changed == [] and again.drift == []
    assert (run_home.template_dir(RID, base) / HOOKS).read_bytes() == before


def test_install_never_touches_the_owners_own_gemini(base: Path) -> None:
    own = base / ".gemini" / "config" / "hooks.json"
    own.parent.mkdir(parents=True)
    own.write_text('{"mine": {}}\n')
    _install(base, runner=Recorder())
    assert own.read_text() == '{"mine": {}}\n'


def test_a_first_start_that_writes_nothing_fails(base: Path) -> None:
    with pytest.raises(install.InstallError, match="didn't write .gemini/config/.migrated"):
        _install(base, runner=Recorder(writes=False))
    assert not (run_home.template_dir(RID, base) / HOOKS).exists()


def test_a_first_start_that_cant_run_fails(base: Path) -> None:
    with pytest.raises(install.InstallError, match="first start in the template failed"):
        _install(base, runner=Recorder(raises=PermissionError("not executable")))


def test_a_first_start_that_was_stopped_says_so(base: Path) -> None:
    with pytest.raises(install.InstallError, match=r"didn't write .gemini/config/.migrated, and was stopped after 60s"):
        _install(base, runner=Recorder(writes=False, returncode=None))


def test_no_cli_no_first_start(base: Path) -> None:
    with pytest.raises(install.InstallError, match="isn't installed"):
        _install(base, binary=None, runner=Recorder())


def test_only_a_run_home_runtime_installs(base: Path) -> None:
    for call in (
        lambda: install.install("claude-code", binary=None, base=base),
        lambda: install.gate_drift("claude-code", base=base),
        lambda: install.translator("grok-build"),
    ):
        with pytest.raises(install.InstallError, match="nothing to install"):
            call()


@pytest.mark.parametrize(
    ("content", "why", "drift"),
    [
        ("[1, 2]\n", "isn't a JSON object", "aren't what this engine writes"),
        ("{nope", "isn't readable JSON", "isn't readable JSON (JSONDecodeError)"),
        (b"\xff\xfe{}", "isn't readable JSON", "isn't readable JSON (UnicodeDecodeError)"),
    ],
)
def test_install_wont_overwrite_a_hook_file_it_cant_merge(
    base: Path, content: str | bytes, why: str, drift: str
) -> None:
    template = run_home.make_template(RID, base)
    _first_start(template)
    raw = content if isinstance(content, bytes) else content.encode()
    (template / HOOKS).write_bytes(raw)
    with pytest.raises(install.InstallError, match=why):
        _install(base, runner=Recorder())
    assert (template / HOOKS).read_bytes() == raw
    [got] = install.gate_drift(RID, scoutctl=SCOUTCTL, base=base)
    assert got.endswith(drift)


def test_install_never_writes_through_a_link(base: Path, tmp_path: Path) -> None:
    template = run_home.make_template(RID, base)
    _first_start(template)
    elsewhere = tmp_path / "elsewhere.json"
    elsewhere.write_text("{}\n")
    (template / HOOKS).symlink_to(elsewhere)
    with pytest.raises(install.InstallError, match="is a link"):
        _install(base, runner=Recorder())
    assert elsewhere.read_text() == "{}\n"
    assert install.gate_drift(RID, scoutctl=SCOUTCTL, base=base) == [f"{HOOKS} in the template is a link"]


@pytest.mark.parametrize("rel", [".config", ".local", ".local/share"])
def test_install_refuses_a_linked_xdg_folder(base: Path, tmp_path: Path, rel: str) -> None:
    """A linked ~/.config or ~/.local/share in the template would hand every clone a folder outside it (#906 review)."""
    template = run_home.make_template(RID, base)
    _first_start(template, leftovers=False)
    outside = tmp_path / "outside"
    outside.mkdir()
    (template / rel).parent.mkdir(parents=True, exist_ok=True)
    (template / rel).symlink_to(outside)
    with pytest.raises(install.InstallError, match="is a link"):
        _install(base, runner=Recorder(raises=AssertionError("its files are there")))
    assert list(outside.iterdir()) == []
    drift = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base).drift
    assert f"{template / rel} is a link" in drift
    with pytest.raises(run_home.RunHomeError, match="is a link"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)


def test_install_refuses_a_linked_config_folder(base: Path, tmp_path: Path) -> None:
    template = run_home.make_template(RID, base)
    _first_start(template, leftovers=False)
    outside = tmp_path / "outside-config"
    (template / ".gemini" / "config").rename(outside)
    (template / ".gemini" / "config").symlink_to(outside)
    with pytest.raises(install.InstallError, match="is a link"):
        _install(base, runner=Recorder(raises=AssertionError("the files are there through the link")))
    assert not (outside / "hooks.json").exists()
    want = "is a link: refusing to prune or write through it"
    assert install.gate_drift(RID, scoutctl=SCOUTCTL, base=base)[0].endswith(want)
    drift = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base).drift
    assert sum(d.endswith(want) for d in drift) == 1  # named by two checks, listed once (#904 re-review, N6)


@pytest.mark.parametrize("rel", [".gemini", ".gemini/config", ".gemini/antigravity-cli"])
def test_the_first_start_never_writes_through_a_linked_folder(base: Path, tmp_path: Path, rel: str) -> None:
    """A template whose .gemini (or a folder in it) is a link: agy would write its first start through it, into
    the link's target. Refused before agy starts, and nothing is written there (#904 review)."""
    template = run_home.make_template(RID, base)
    target = tmp_path / "target"
    target.mkdir()
    (template / rel).parent.mkdir(parents=True, exist_ok=True)
    (template / rel).symlink_to(target)
    with pytest.raises(install.InstallError, match=f"{rel} is a link: refusing to prune or write through it"):
        _install(base, runner=Recorder(raises=AssertionError("agy must not start")))
    assert list(target.iterdir()) == []
    drift = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base).drift
    assert any(d.endswith(f"{rel} is a link: refusing to prune or write through it") for d in drift)


def test_a_linked_first_start_file_is_refused(base: Path, tmp_path: Path) -> None:
    template = run_home.make_template(RID, base)
    _first_start(template, leftovers=False)
    target = tmp_path / "config.json"
    target.write_text("{}\n")
    (template / ".gemini" / "config" / "config.json").unlink()
    (template / ".gemini" / "config" / "config.json").symlink_to(target)
    with pytest.raises(install.InstallError, match="config.json is a link"):
        _install(base, runner=Recorder(raises=AssertionError("agy must not start")))
    assert target.read_text() == "{}\n"
    drift = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base).drift
    assert f"{template / '.gemini/config/config.json'} is a link" in drift


def test_a_linked_template_is_refused(base: Path, tmp_path: Path) -> None:
    target = tmp_path / "real-template"
    target.mkdir()
    run_home.root(RID, base).mkdir(parents=True)
    run_home.template_dir(RID, base).symlink_to(target)
    with pytest.raises(install.InstallError):
        _install(base, runner=Recorder())
    report = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base)
    assert report.drift == [f"there is no template at {run_home.template_dir(RID, base)}"]


# -- --check --------------------------------------------------------------------------------------------------


def test_check_writes_nothing_and_lists_each_difference(base: Path) -> None:
    report = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base)
    assert report.drift == [f"there is no template at {run_home.template_dir(RID, base)}"] and report.changed == []
    assert not run_home.root(RID, base).exists()

    template = run_home.make_template(RID, base)
    (template / ".gemini" / "antigravity-cli" / "crashes").mkdir(parents=True)
    report = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base)
    assert report.drift == [
        "the CLI's first start hasn't run in the template (.gemini/config/.migrated is missing)",
        "the template holds .gemini/antigravity-cli/crashes, which a run home must not start with",
        f"Scout's hooks aren't installed in the template ({HOOKS} is missing)",
    ]
    assert (template / ".gemini" / "antigravity-cli" / "crashes").is_dir()


def test_check_reports_an_edited_block(base: Path) -> None:
    _install(base, runner=Recorder())
    path = run_home.template_dir(RID, base) / HOOKS
    edited = _hooks(base)
    edited["scout"]["PreToolUse"][0]["hooks"][0]["command"] = "/bin/true"
    path.write_text(json.dumps(edited))
    want = [f"Scout's 'scout' hooks in the template's {HOOKS} aren't what this engine writes"]
    assert install.gate_drift(RID, scoutctl=SCOUTCTL, base=base) == want
    assert install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base).drift == want
    # Another engine (another launcher path) is drift too: the hook would call a scoutctl that may not be there.
    path.write_text(json.dumps({"scout": antigravity_gate.hook_block(SCOUTCTL)}))
    assert install.gate_drift(RID, scoutctl=Path("/elsewhere/bin/scoutctl"), base=base) != []
    # The owner's own keys beside Scout's are not.
    path.write_text(json.dumps({"mine": {}, "scout": antigravity_gate.hook_block(SCOUTCTL)}))
    assert install.gate_drift(RID, scoutctl=SCOUTCTL, base=base) == []


def test_vault_hook_files_are_reported(base: Path, tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    (vault / ".agents").mkdir(parents=True)
    (vault / ".agents" / "hooks.json").write_text("{}\n")
    (vault / ".gemini").mkdir()
    (vault / ".gemini" / "settings.json").symlink_to(tmp_path / "nowhere.json")  # a dangling link counts
    report = _install(base, runner=Recorder(), vault=vault)
    assert report.foreign == [".agents/hooks.json", ".gemini/settings.json"]
    assert install.vault_hook_files(None) == []
    assert report.to_dict()["foreign"] == report.foreign


def test_default_scoutctl_is_the_engines_launcher() -> None:
    assert install.default_scoutctl() == Path(install.__file__).resolve().parents[2] / "bin" / "scoutctl"


# -- rule 4b ----------------------------------------------------------------------------------------------------


def test_check_refuses_a_run_on_drift(tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "Scout"
    (vault / ".scout-state").mkdir(parents=True)
    monkeypatch.setattr(hook_paths, "account_home", lambda: base)
    dummy = DummyRuntime(RID, provider="google", caps=TIER_F_REQUIRES | {Capability.BUDGET_CAP}, binary=Path("/x"))

    def code() -> tuple[str | None, str]:
        r = rt_check.check(vault, dummy, reader="autonomous", mode="research", interactive=False)  # type: ignore[arg-type]
        return (r.code, r.reason) if r else (None, "")

    got, why = code()
    assert got == "version_unverified"
    assert why.startswith("Scout's hooks for Dummy CLI aren't installed as Scout wrote them (")
    assert why.endswith("run scoutctl agent-runtime install antigravity")
    install.install(RID, binary=Path("/x"), base=base, runner=Recorder())  # this engine's own launcher
    assert code()[0] == "provider_not_consented"  # rule 4b passes; the next rule is the provider's


def test_rule_4b_is_only_for_a_run_home_runtime(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    (vault / ".scout-state").mkdir(parents=True)
    caps = TIER_F_REQUIRES | {Capability.BUDGET_CAP}
    dummy = DummyRuntime("dummy", provider="anthropic", caps=caps, binary=Path("/x"))
    with registered(dummy):
        assert rt_check.check(vault, dummy, reader="autonomous", mode="research", interactive=False) is None


# -- the CLI ---------------------------------------------------------------------------------------------------


def _fake_agy(tmp_path: Path) -> Path:
    """A shell stand-in for agy: `models` leaves the first-start files, then exits 1 (signed out)."""
    path = tmp_path / "bin" / "agy"
    path.parent.mkdir(parents=True, exist_ok=True)
    files = " ".join(f'"$HOME/{rel}"' for rel in install.FIRST_START_FILES[RID])
    path.write_text(
        "#!/bin/sh\n"
        '[ "$1" = models ] || exit 9\n'
        'mkdir -p "$HOME/.gemini/config/projects" "$HOME/.gemini/antigravity-cli/log"\n'
        f"for f in {files}; do echo '{{}}' > \"$f\"; done\n"
        "exit 1\n"
    )
    path.chmod(0o755)
    return path


def _cli(tmp_path: Path, *args: str, **env: str) -> tuple[int, str, str]:
    vault = tmp_path / "Scout"
    (vault / ".scout-state").mkdir(parents=True, exist_ok=True)
    full: dict[str, str | None] = {"SCOUT_DATA_DIR": str(vault), "SCOUT_MODE": None, "SCOUT_READER": None, **env}
    res = CliRunner().invoke(app, ["agent-runtime", "install", *args], env=full)
    return res.exit_code, res.stdout, res.stderr


@pytest.fixture
def owner_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    return hook_paths.account_home()


def test_the_cli_installs_then_checks(tmp_path: Path, owner_home: Path) -> None:
    agy = _fake_agy(tmp_path)
    code, out, _err = _cli(tmp_path, RID, "--check")
    assert code == 1 and out.startswith("drift: there is no template at ")
    code, out, _err = _cli(tmp_path, RID, "--bin", str(agy))
    assert code == 0, out
    assert out.splitlines() == [
        f"{RID}: ran the CLI's first start in the template",
        f"{RID}: removed .gemini/antigravity-cli/log",
        f"{RID}: made .config, empty",
        f"{RID}: made .local/share, empty",
        f"{RID}: wrote Scout's hooks into {HOOKS}",
    ]
    hooks = json.loads((run_home.template_dir(RID) / HOOKS).read_text())
    assert hooks == {"scout": antigravity_gate.hook_block(install.default_scoutctl())}
    assert _cli(tmp_path, RID, "--bin", str(agy))[1] == f"{RID}: the template is already as Scout writes it\n"
    assert _cli(tmp_path, RID, "--check") == (0, f"{RID}: the template is as Scout writes it\n", "")
    code, out, _err = _cli(tmp_path, RID, "--check", "--json")
    assert code == 0 and json.loads(out)["drift"] == []


def test_the_cli_warns_about_vault_hook_files(tmp_path: Path, owner_home: Path) -> None:
    (tmp_path / "Scout" / ".codex").mkdir(parents=True)
    (tmp_path / "Scout" / ".codex" / "hooks.json").write_text("{}\n")
    code, _out, err = _cli(tmp_path, RID, "--check")
    assert code == 1
    assert "warning: .codex/hooks.json in the vault is a hook file Scout didn't write" in err


def test_a_scheduled_run_cant_install(tmp_path: Path, owner_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import broker

    agy = _fake_agy(tmp_path)
    for env in ({"SCOUT_MODE": "dreaming"}, {"SCOUT_READER": "autonomous"}):
        code, _out, err = _cli(tmp_path, RID, "--bin", str(agy), **env)
        assert code == 4 and err.startswith("refused: ")
    # Not the environment alone: the engine broker's owner check (a run's sandbox, its wrapper among the ancestors).
    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: "this command runs inside a scheduled run")
    code, _out, err = _cli(tmp_path, RID, "--bin", str(agy))
    assert code == 4 and err.startswith("refused: this command runs inside a scheduled run")
    assert not run_home.root(RID).exists()


def test_the_cli_refuses_a_bin_that_isnt_one(tmp_path: Path, owner_home: Path) -> None:
    code, _out, err = _cli(tmp_path, RID, "--bin", str(tmp_path / "nope"))
    assert code == 2 and "isn't an executable file" in err
    assert _cli(tmp_path, "grok")[0] == 2  # not a runtime this engine knows


def test_the_cli_takes_a_relative_bin(tmp_path: Path, owner_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_agy(tmp_path)
    monkeypatch.chdir(tmp_path)
    code, out, _err = _cli(tmp_path, RID, "--bin", "bin/agy")
    assert code == 0, out
    assert out.startswith(f"{RID}: ran the CLI's first start in the template")


def test_the_cli_check_records_the_template_sign_in(tmp_path: Path, owner_home: Path) -> None:
    """--check with the CLI asks a clone of the template, and records the answer for health and the runners."""
    agy = _fake_agy(tmp_path)
    assert _cli(tmp_path, RID, "--bin", str(agy))[0] == 0
    assert auth_cache.cached(RID) is None  # install itself records nothing
    code, out, _err = _cli(tmp_path, RID, "--check", "--bin", str(agy))
    assert code == 0, out
    assert "note: couldn't tell whether a clone of the template is signed in (agy models exited 1)" in out
    agy.write_text('#!/bin/sh\necho "Please sign in to use Antigravity." >&2\nexit 1\n')
    code, out, _err = _cli(tmp_path, RID, "--check", "--json", "--bin", str(agy))
    assert code == 0 and json.loads(out)["signed_in"] is False
    cached = auth_cache.cached(RID)
    assert cached is not None and cached.signed_in is False


def test_the_cli_says_when_install_fails(tmp_path: Path, owner_home: Path) -> None:
    code, _out, err = _cli(tmp_path, "claude-code", "--bin", "/bin/sh")
    assert code == 3 and "install_failed: Scout has nothing to install" in err


# -- B2: the owner's git and gh config --------------------------------------------------------------------------


def test_account_config_env_points_git_and_gh_at_the_owners_config(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert run_home.account_config_env(RID, base) == {}
    (base / ".config" / "git").mkdir(parents=True)
    (base / ".config" / "git" / "config").write_text("[user]\n")
    (base / ".config" / "gh").mkdir()
    assert run_home.account_config_env(RID, base) == {
        "GIT_CONFIG_GLOBAL": str(base / ".config" / "git" / "config"),
        "GH_CONFIG_DIR": str(base / ".config" / "gh"),
    }
    (base / ".gitconfig").write_text("[user]\n")  # git's own first choice wins
    assert run_home.account_config_env(RID, base)["GIT_CONFIG_GLOBAL"] == str(base / ".gitconfig")
    assert run_home.account_config_env("claude-code", base) == {}  # its HOME is the owner's own
    assert run_home.ACCOUNT_CONFIG == {rid: ("git", "gh") for rid in (RID, "codex", "gemini")}  # never ssh, npm or uv


def test_account_config_env_follows_the_owners_xdg_config_home(base: Path) -> None:
    """#904 re-review, N5: runs unset XDG_*, so the owner's own $XDG_CONFIG_HOME is followed here, as git and gh do."""
    xdg = base / "dotfiles"
    (xdg / "git").mkdir(parents=True)
    (xdg / "git" / "config").write_text("[user]\n")
    (xdg / "gh").mkdir()
    (base / ".config" / "gh").mkdir(parents=True)  # not read while $XDG_CONFIG_HOME is set, as gh doesn't
    environ = {"XDG_CONFIG_HOME": str(xdg)}
    assert run_home.account_config_env(RID, base, environ=environ) == {
        "GIT_CONFIG_GLOBAL": str(xdg / "git" / "config"),
        "GH_CONFIG_DIR": str(xdg / "gh"),
    }
    (base / ".gitconfig").write_text("[user]\n")  # still git's first choice
    assert run_home.account_config_env(RID, base, environ=environ)["GIT_CONFIG_GLOBAL"] == str(base / ".gitconfig")


@pytest.mark.parametrize("xdg", ["", "dotfiles", "/elsewhere/config", "{base}/../outside"])
def test_an_xdg_config_home_outside_the_account_home_counts_as_unset(base: Path, xdg: str) -> None:
    (base / ".config" / "gh").mkdir(parents=True)
    environ = {"XDG_CONFIG_HOME": xdg.format(base=base)}
    assert run_home.account_config_env(RID, base, environ=environ) == {"GH_CONFIG_DIR": str(base / ".config" / "gh")}


def test_account_config_env_with_no_account_home(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(hook_paths, "account_home", lambda: hook_paths.NO_ACCOUNT_HOME)
    assert run_home.account_config_env(RID) == {}


def test_an_agy_run_gets_the_owners_git_and_gh(owner_home: Path) -> None:
    (owner_home / ".gitconfig").write_text("[user]\n")
    (owner_home / ".config" / "gh").mkdir(parents=True)
    template = run_home.make_template(RID)
    (template / ".gemini" / "config").mkdir(parents=True)
    home = run_home.prepare(RID, owner_pid=os.getpid())
    agy = owner_home / "bin" / "agy"  # live_run tells a run's agy by its program name
    agy.parent.mkdir()
    agy.write_text("#!/bin/sh\n")
    agy.chmod(0o755)
    env: Mapping[str, str] = Antigravity().headless_argv(_request(home, agy)).env
    assert env == {
        "HOME": str(home),
        "GIT_CONFIG_GLOBAL": str(owner_home / ".gitconfig"),
        "GH_CONFIG_DIR": str(owner_home / ".config" / "gh"),
        "AGY_CLI_DISABLE_AUTO_UPDATE": "1",
        "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1",
    }


def _request(home: Path, binary: Path) -> Any:
    from scout.agent_runtimes.base import RunRequest

    return RunRequest(
        vault=Path("/v/vault"),
        mode="dreaming",
        run_name="dreaming-night",
        prompt="/scout:run-dreaming",
        model="gemini-3.1-pro",
        budget_cap=None,
        reader="autonomous",
        binary=binary,
        timeout_s=2700,
        home=home,
    )


# -- A3: run health -----------------------------------------------------------------------------------------------


def _health_vault(tmp_path: Path, runtime: str | None) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-state").mkdir(parents=True)
    if runtime:
        (v / "scout-config.yaml").write_text(f"agent_runtimes:\n  default: {runtime}\n")
    return v


def test_health_says_agy_runs_are_signed_out(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Antigravity, "locate", lambda self, hint: Path("/usr/local/bin/agy"))
    [f] = health.runtime_auth_findings(_health_vault(tmp_path, RID))
    assert (f.id, f.severity, f.source) == ("agent_runtime.signed_out", "red", "config")
    assert f.summary.startswith("Antigravity CLI isn't signed in for scheduled runs, so the runs of slots ")
    assert "back to claude-code" in f.fix and "`scoutctl agent-runtime signin antigravity`" in f.fix
    assert "agent_runtime.signed_out" in {x.id for x in health.evaluate(tmp_path / "Scout").findings}


def test_health_is_quiet_for_claude_code_and_an_agy_that_isnt_there(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert health.runtime_auth_findings(_health_vault(tmp_path / "a", None)) == []
    monkeypatch.setattr(Antigravity, "locate", lambda self, hint: None)
    assert health.runtime_auth_findings(_health_vault(tmp_path / "b", RID)) == []  # agent_runtime.refused's


def test_health_is_quiet_on_settings_it_cant_read(tmp_path: Path) -> None:
    assert health.runtime_auth_findings(_health_vault(tmp_path, "grok")) == []  # the doctor's to report


def test_health_reads_the_recorded_sign_in_and_starts_nothing(
    owner_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    template = run_home.make_template(RID)
    _first_start(template, leftovers=False)
    agy = owner_home / "bin" / "agy"
    agy.parent.mkdir()
    monkeypatch.setattr(Antigravity, "locate", lambda self, hint: agy)
    vault = _health_vault(owner_home, RID)
    agy.write_text('#!/bin/sh\necho "Please sign in to use Antigravity." >&2\nexit 1\n')
    agy.chmod(0o755)
    assert health.runtime_auth_findings(vault) == []  # nothing recorded yet: health never asks agy itself
    auth_cache.status(Antigravity(), agy, refresh=True)  # what the doctor does
    assert [f.id for f in health.runtime_auth_findings(vault)] == ["agent_runtime.signed_out"]
    agy.write_text('#!/bin/sh\necho "gemini-3.1-pro"\n')
    real = Antigravity.auth_status
    monkeypatch.setattr(Antigravity, "auth_status", lambda self, binary: pytest.fail("health started agy"))
    assert [f.id for f in health.runtime_auth_findings(vault)] == ["agent_runtime.signed_out"]  # the record
    monkeypatch.setattr(Antigravity, "auth_status", real)
    auth_cache.status(Antigravity(), agy, refresh=True)
    assert health.runtime_auth_findings(vault) == []  # signed in


# -- Q1: no bin/ in a template (supersedes recording and restoring bin/agentapi) ----------------------------------


def _bin(template: Path, kind: str, elsewhere: Path) -> None:
    path = template / run_home.FORBIDDEN[RID][0]
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "folder":
        path.mkdir()
        (path / "agentapi").write_text('#!/bin/sh\nexec agy agentapi "$@"\n')
    elif kind == "file":
        path.write_text("x\n")
    else:
        elsewhere.mkdir(exist_ok=True)
        path.symlink_to(elsewhere)


@pytest.mark.parametrize("kind", ["folder", "file", "link"])
def test_a_template_with_bin_is_refused_at_check_install_and_prepare(base: Path, tmp_path: Path, kind: str) -> None:
    _install(base, runner=Recorder())
    template = run_home.template_dir(RID, base)
    _bin(template, kind, tmp_path / "elsewhere")
    report = install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base)
    assert report.drift == [
        "the template holds .gemini/antigravity-cli/bin, which no run home may start with: remove it"
    ]
    with pytest.raises(install.InstallError, match="holds .gemini/antigravity-cli/bin"):
        _install(base, runner=Recorder())
    with pytest.raises(run_home.RunHomeError, match="holds .gemini/antigravity-cli/bin"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    runs = run_home.runs_dir(RID, base)
    assert not runs.exists() or list(runs.iterdir()) == []
    path = template / run_home.FORBIDDEN[RID][0]
    assert path.exists() or path.is_symlink()  # never removed for the owner


def test_prepare_checks_the_clone_for_bin_too(base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """bin/ that turns up between prepare's check of the template and the clone is refused in the clone, and the
    clone is removed (#904 review)."""
    _install(base, runner=Recorder())
    real = run_home._clone

    def clone_then_bin(src: Path, dest: Path) -> None:
        real(src, dest)
        (dest / run_home.FORBIDDEN[RID][0]).mkdir()

    monkeypatch.setattr(run_home, "_clone", clone_then_bin)
    with pytest.raises(run_home.RunHomeError, match="holds .gemini/antigravity-cli/bin"):
        run_home.prepare(RID, owner_pid=os.getpid(), base=base)
    assert list(run_home.runs_dir(RID, base).iterdir()) == []


def test_hooks_already_in_place_are_made_private_again(base: Path) -> None:
    _install(base, runner=Recorder())
    path = run_home.template_dir(RID, base) / HOOKS
    path.chmod(0o644)
    assert _install(base, runner=Recorder(raises=AssertionError("no first start"))).changed == []
    assert path.stat().st_mode & 0o777 == 0o600


def test_a_dangling_bin_link_counts(base: Path, tmp_path: Path) -> None:
    template = run_home.make_template(RID, base)
    (template / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (template / run_home.FORBIDDEN[RID][0]).symlink_to(tmp_path / "gone")
    assert run_home.forbidden(template, RID) == [".gemini/antigravity-cli/bin"]
    assert run_home.forbidden(template, "claude-code") == []


def test_install_records_the_sign_in_its_first_start_asked_for(base: Path) -> None:
    """agy's first start in the template already says whether it is signed out: recorded, so health and the
    runners' check know before the doctor runs (#904 re-review, N1). Any other answer records nothing."""
    _install(base, runner=Recorder(output="Please sign in to use Antigravity.\n"))
    got = auth_cache.cached(RID, base=base)
    assert got is not None and (got.signed_in, got.detail) == (False, "not signed in (per-run home)")


def test_install_records_nothing_from_a_first_start_that_didnt_ask(base: Path) -> None:
    _install(base, runner=Recorder(output="gemini-3.1-pro\n"))
    assert auth_cache.cached(RID, base=base) is None


def test_a_clone_never_lets_agy_write_through_a_linked_config(owner_home: Path, tmp_path: Path) -> None:
    """S1 (#904 re-review): cp -R copies a link as a link. A template whose .gemini/config (or config/projects) is
    a link would have the doctor's sign-in check, unsandboxed, start agy writing outside the clone. prepare refuses
    such a clone, and the check says it can't tell."""
    agy = _fake_agy(tmp_path)
    assert _cli(tmp_path, RID, "--bin", str(agy))[0] == 0
    template = run_home.template_dir(RID)
    outside = tmp_path / "outside"
    (template / ".gemini" / "config").rename(outside)
    (template / ".gemini" / "config").symlink_to(outside)
    before = sorted(p.name for p in outside.rglob("*"))
    seen = tmp_path / "agy-ran"
    agy.write_text(f'#!/bin/sh\ntouch {seen}\ntouch "$HOME/.gemini/config/written"\nexit 0\n')
    auth = auth_cache.status(Antigravity(), agy, refresh=True)  # what the doctor calls
    assert (auth.signed_in, auth.detail) == (None, "the run template couldn't be cloned")
    assert not seen.exists() and sorted(p.name for p in outside.rglob("*")) == before
    with pytest.raises(run_home.RunHomeError, match="has a link agy would write through"):
        run_home.prepare(RID, owner_pid=os.getpid())
    assert list(run_home.runs_dir(RID).iterdir()) == []


def test_install_notes_the_updater(base: Path) -> None:
    def first_start_with_updater(argv: list[str], **kw: Any) -> oneshot.Result:
        _first_start(Path(kw["env"]["HOME"]))
        (Path(kw["env"]["HOME"]) / install.UPDATER[RID]).mkdir(parents=True)
        return oneshot.Result(1, "")

    report = _install(base, runner=first_start_with_updater)
    assert report.notes == [
        "the CLI updates itself (its updater ran in the template): after it does, re-run "
        "scoutctl agent-runtime install antigravity --check"
    ]
    assert (run_home.template_dir(RID, base) / install.UPDATER[RID]).is_dir()  # reported, never removed
    assert install.install(RID, binary=None, check=True, scoutctl=SCOUTCTL, base=base).notes == report.notes
