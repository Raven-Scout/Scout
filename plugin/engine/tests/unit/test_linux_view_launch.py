"""Starting the Linux run view, and what is said when it can't start (spec 2026-12-22 §6).

bwrap is never started here: these are the decisions around it, on any platform. What the kernel then does is in
tests/integration/test_linux_view_kernel.py.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes.base import SandboxPaths
from scout.cli import app
from scout.id_map import IdMap
from scout.kb import hook_paths
from scout.sandbox import backend, broker, integrity, launch, linux_names, linux_view, replay
from scout.sandbox.linux_view import Plan
from scout.sandbox.profile import ProfileError, Rule

runner = CliRunner()
PLAN = Plan(
    "/v",
    {"/": "empty", "/h": "empty", "/h/key": "mask", "/h/list": "ro-try", "/tmp": "tmp", "/v": "ro", "/v/notes": "rw"},
    {"/bin": "usr/bin"},
)


@pytest.fixture
def view(tmp_path: Path) -> Plan:
    """A plan whose paths exist."""
    root = tmp_path.resolve() / "v"
    (root / "notes").mkdir(parents=True)
    return Plan(str(root), {"/": "empty", str(root): "ro", str(root / "notes"): "rw"})


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str], dict[str, str]]]:
    """What would have been exec'd."""
    calls: list[tuple[str, list[str], dict[str, str]]] = []
    monkeypatch.setattr(linux_view, "bwrap_path", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(linux_view, "_stand_ins", lambda plan: {"/h/key": 7, linux_view.MARKER: 8})
    monkeypatch.setattr(os, "execve", lambda path, argv, env: calls.append((path, list(argv), dict(env))))
    return calls


# -- the bwrap command ---------------------------------------------------------------------------------------------


def test_each_kind_is_its_own_mount_and_folders_come_first() -> None:
    args = linux_view.bwrap_args(PLAN, {"/h/key": 7, linux_view.MARKER: 8})
    text = " ".join(args)
    for want in (
        "--ro-bind /v /v",
        "--bind /v/notes /v/notes",
        "--ro-bind-try /h/list /h/list",
        "--perms 1777 --tmpfs /tmp",
        "--perms 0755 --tmpfs /h ",
        "--perms 0000 --ro-bind-data 7 /h/key",
        "--symlink usr/bin /bin",
        "--unshare-user --unshare-pid",
        "--disable-userns",
    ):
        assert want in text, want
    assert text.index("--tmpfs /h ") < text.index("7 /h/key") and text.index("--ro-bind /v ") < text.index("/v/notes")
    # An empty folder can only be closed once what is in it is mounted, and the root last.
    assert text.index("7 /h/key") < text.index("--remount-ro /h") < text.index("--remount-ro / ")
    assert args[-2:] == ["--chdir", "/v"]


@pytest.mark.skipif(sys.platform != "linux", reason="memfd_create")
def test_a_stand_in_holds_a_line_that_says_so() -> None:
    fds = linux_view._stand_ins(PLAN)
    try:
        assert set(fds) == {"/h/key", linux_view.MARKER} and all(os.get_inheritable(fd) for fd in fds.values())
        assert os.read(fds["/h/key"], 100) == b"hidden from scheduled runs\n"
    finally:
        for fd in fds.values():
            os.close(fd)


def test_it_becomes_bwrap_with_the_command_last(view: Plan, started: list[Any]) -> None:
    assert linux_view.main(["-p", view.dumps(), "--", "claude", "-p", "a b"]) is None  # type: ignore[func-returns-value]
    [(path, argv, _)] = started
    assert path == "/usr/bin/bwrap" and argv[-4:] == ["--", "claude", "-p", "a b"]


def test_a_temp_folder_the_view_doesnt_have_is_dropped(
    view: Plan, started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = tmp_path / "plan"
    given.write_text(view.dumps())
    for temp, kept in ((tmp_path / "gone", False), (Path(view.vault) / "notes", True)):
        monkeypatch.setenv("TMPDIR", str(temp))
        linux_view.main(["-f", str(given), "--", "true"])
        assert ("TMPDIR" in started[-1][2]) is kept


def test_nothing_starts_when_the_view_cant(
    view: Plan, started: list[Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def says(args: list[str]) -> str:
        assert linux_view.main(args) == 3 and started == []
        return capsys.readouterr().err

    good = view.dumps()
    assert "usage" in says([]) and "usage" in says(["-x", good, "--", "true"]) and "usage" in says(["-p", good, "true"])
    assert "No such file" in says(["-f", str(tmp_path / "none"), "--", "true"])
    assert "can't be read" in says(["-p", "{", "--", "true"])

    def refuses(*a: Any) -> None:
        raise OSError(8, "Exec format error")

    monkeypatch.setattr(os, "execve", refuses)
    assert "bwrap didn't start: Exec format error" in says(["-p", good, "--", "true"])
    notes = Path(view.vault) / "notes"
    notes.rmdir()
    assert "is gone" in says(["-p", good, "--", "true"])
    notes.symlink_to(tmp_path)
    assert "behind a link" in says(["-p", good, "--", "true"])
    monkeypatch.setattr(linux_view, "bwrap_path", lambda: None)
    assert "isn't installed" in says(["-p", good, "--", "true"])


# -- does it work here ---------------------------------------------------------------------------------------------


def test_a_bwrap_the_user_could_replace_isnt_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = tmp_path / "bin" / "bwrap"
    fake.parent.mkdir()
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setattr(linux_view, "BWRAP", tmp_path / "none")
    monkeypatch.setenv("PATH", str(fake.parent))
    assert linux_view.bwrap_path() is None
    real_access = os.access
    monkeypatch.setattr(os, "access", lambda p, mode: mode != os.W_OK and real_access(p, mode))
    assert linux_view.bwrap_path() == str(fake)
    monkeypatch.setattr(linux_view, "BWRAP", fake)
    assert linux_view.bwrap_path() == str(fake)


def _answers(code: int, err: str = "") -> Callable[..., subprocess.CompletedProcess[str]]:
    return lambda argv, **_: subprocess.CompletedProcess(argv, code, "", err)


def _raises(*_: Any, **__: Any) -> None:
    raise subprocess.TimeoutExpired("bwrap", 10)


def test_why_a_system_wont_make_the_namespace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_view, "bwrap_path", lambda: None)
    assert "isn't installed" in str(linux_view.user_namespaces_blocked())
    monkeypatch.setattr(linux_view, "bwrap_path", lambda: "/usr/bin/bwrap")
    monkeypatch.setattr(subprocess, "run", _answers(0))
    assert linux_view.user_namespaces_blocked() is None
    monkeypatch.setattr(subprocess, "run", _raises)
    assert "didn't run" in str(linux_view.user_namespaces_blocked())
    monkeypatch.setattr(subprocess, "run", _answers(1, "No permissions to create new namespace"))
    for setting, says in (("1\n", "AppArmor"), ("0\n", "No permissions"), (None, "No permissions")):

        def read(self: Path, *a: Any, _setting: str | None = setting, **k: Any) -> str:
            if _setting is None:
                raise FileNotFoundError(self)
            return _setting

        monkeypatch.setattr(Path, "read_text", read)
        assert says in str(linux_view.user_namespaces_blocked())


def test_the_self_test_says_what_went_wrong(view: Plan, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _answers(0))
    assert linux_view.self_test(view) is None
    monkeypatch.setattr(subprocess, "run", _answers(13))
    assert linux_view.self_test(view) == "it let a hidden file be read"
    monkeypatch.setattr(subprocess, "run", _answers(1, "bwrap: no"))
    assert linux_view.self_test(view) == "the view didn't start (exit 1): bwrap: no"
    monkeypatch.setattr(subprocess, "run", _raises)
    assert "the view didn't start" in str(linux_view.self_test(view))


# -- building it ---------------------------------------------------------------------------------------------------


def test_a_folder_that_cant_be_looked_through_isnt_judged_clean(tmp_path: Path) -> None:
    with pytest.raises(ProfileError, match="couldn't look through"):
        list(linux_view.nested_names([str(tmp_path / "none")]))


def test_a_hidden_folder_shows_its_names_up_to_a_limit(tmp_path: Path) -> None:
    for name in ("a", "b", "c"):
        (tmp_path / name).write_text("x")
    (tmp_path / "empty").touch()
    (tmp_path / "link").symlink_to(tmp_path / "a")
    b = linux_view._Builder()
    linux_view._mask_names(b, str(tmp_path))
    assert {os.path.basename(p) for p, k in b.entries.items() if k == "mask"} == {"a", "b", "c"}
    b = linux_view._Builder()
    linux_view._mask_names(b, str(tmp_path), limit=2)
    assert sum(k == "mask" for k in b.entries.values()) == 2


def test_a_hidden_file_or_folder_that_would_show_is_covered(tmp_path: Path) -> None:
    root = str(tmp_path)
    (tmp_path / "file").write_text("x")
    (tmp_path / "folder").mkdir()
    b = linux_view._Builder()
    b.entries[root] = "ro"
    kinds = {"file": "literal", "folder": "literal", "gone": "literal"}
    rules = [Rule("deny", "file-read-data", kind, f"{root}/{name}") for name, kind in kinds.items()]
    linux_view._hide_reads(b, rules)
    assert b.entries == {root: "ro", f"{root}/file": "mask", f"{root}/folder": "empty"}
    b.entries = {root: "ro"}
    linux_view._hide_reads(b, [Rule("deny", "file-read-data", "subpath", f"{root}/{n}") for n in ("file", "folder")])
    assert b.entries == {root: "ro", f"{root}/file": "mask", f"{root}/folder": "empty"}


def test_a_managed_file_that_cant_be_put_back_stops_the_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scout.sandbox.profile._engine_plugin_root", lambda: None)
    with pytest.raises(ProfileError, match="run /scout-update"):
        linux_view._placeholder("action-items/render.py", "managed")
    monkeypatch.setattr(linux_view, "PLACEHOLDERS", {})

    def full(*a: Any, **k: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "mkdir", full)
    with pytest.raises(ProfileError, match="couldn't create knowledge-base in the vault: No space left"):
        linux_view.prepare_vault(tmp_path)


def test_what_a_vault_must_be(tmp_path: Path) -> None:
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    with pytest.raises(ProfileError, match="isn't a folder"):
        linux_view.build_plan(tmp_path / "none", env)
    vault = tmp_path / "vault"
    (vault / ".scout-state").mkdir(parents=True)
    (vault / ".SCOUT-STATE").mkdir(exist_ok=True)  # what a disk that ignores case answers
    hook_paths._ROOTS_CACHE.clear()
    with pytest.raises(ProfileError, match="upper and lower case"):
        linux_view.build_plan(vault, env)


def test_a_plan_too_big_to_pass_on_or_with_too_many_names_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path.resolve() / "vault"
    (vault / "notes" / "a" / ".git").mkdir(parents=True)
    env = {"HOME": str(tmp_path / "home"), "PATH": "/usr/bin:/bin"}
    hook_paths._ROOTS_CACHE.clear()
    linux_view.prepare_vault(vault)
    monkeypatch.setattr(linux_view, "MAX_PLAN_BYTES", 10)
    with pytest.raises(ProfileError, match="over 10 bytes"):
        linux_view.build_plan(vault, env, model=True)
    monkeypatch.setattr(linux_view, "MAX_NAMES", 0)
    with pytest.raises(ProfileError, match="over 0 protected names"):
        linux_view.build_plan(vault, env, model=True)


# -- around it -----------------------------------------------------------------------------------------------------


def test_the_backend_says_whether_bwrap_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    box = backend.Bubblewrap()
    monkeypatch.setattr(linux_view, "bwrap_path", lambda: None)
    assert not box.available() and box.describe() == "bubblewrap (bwrap) isn't installed"
    monkeypatch.setattr(linux_view, "bwrap_path", lambda: "/usr/bin/bwrap")
    assert box.available() and box.describe() == "bubblewrap" and box.launcher_names == ("bwrap",)
    assert box.wrap("PLAN", ["true"])[-4:] == ["-p", "PLAN", "--", "true"]
    assert box.wrap_file("/plan", ["true"])[-4:] == ["-f", "/plan", "--", "true"]
    monkeypatch.setattr("scout.sandbox.backend.in_linux_view", lambda: True)
    assert box.inside() and linux_view.inside()


def test_the_brokers_view_is_tested_before_it_is_used(
    view: Plan, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "broker"
    folder.mkdir()
    vault = Path(view.vault)
    monkeypatch.setattr(linux_view, "check", lambda plan, rules: None)
    monkeypatch.setattr(linux_view, "self_test", lambda plan: None)
    monkeypatch.setattr(broker, "python_starts", lambda *a, **k: None)
    text = broker._view_with_broker(vault, folder, view.dumps(), {})
    assert linux_view.loads(text).entries[str(folder.resolve())] == "ro"
    monkeypatch.setattr(linux_view, "self_test", lambda plan: "it let a hidden file be read")
    with pytest.raises(broker.BrokerError, match="self-test: it let a hidden file be read"):
        broker._view_with_broker(vault, folder, view.dumps(), {})
    with pytest.raises(broker.BrokerError, match="can't be read"):
        broker._view_with_broker(vault, folder, '{"scout_linux_view":', {})


def test_a_view_that_cant_be_built_is_failed_with_the_reason(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_view, "user_namespaces_blocked", lambda: None)
    assert launch._prepare_view(None, {}, None, None).status == "failed"
    (tmp_path / "vault").mkdir()
    got = launch._prepare_view(tmp_path / "vault", {"HOME": str(tmp_path)}, None, "codex")
    assert got.status == "failed" and "doesn't run the 'codex' runtime" in got.reason


def test_names_are_settled_only_for_a_view(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(linux_names, "before_run", lambda v, env: [linux_names.Moved("notes/x/.git", "/q")])
    monkeypatch.setattr(launch, "runs_get_linux_view", lambda env=None, **_: False)
    assert launch.settle_names(tmp_path, {}) == []
    monkeypatch.setattr(launch, "runs_get_linux_view", lambda env=None, **_: True)
    assert launch.settle_names(None, {}) == []
    assert launch.settle_names(tmp_path, {}) == [linux_names.Moved("notes/x/.git", "/q").line()]


def test_what_the_agent_adds_is_in_the_view(tmp_path: Path) -> None:
    vault, home = tmp_path.resolve() / "vault", tmp_path.resolve() / "home"
    for folder in (vault, home / "tool", home / "cache"):
        folder.mkdir(parents=True)
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    hook_paths._ROOTS_CACHE.clear()
    linux_view.prepare_vault(vault)
    extra = SandboxPaths(protected=(home / "tool",), writable=(home / "cache",))
    plan = linux_view.build_plan(vault, env, runtime_paths=extra, rules=[], model=True)
    assert plan.entries[str(home / "tool")] == "ro" and plan.entries[str(home / "cache")] == "rw"
    assert linux_view.decide(Plan("/v", {}), "/any", "read") == "deny"  # no entry at all hides


def test_a_save_in_place_goes_on_after_a_short_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "id-map.json"
    path.write_text("x" * 500)
    real = os.pwrite
    monkeypatch.setattr(os, "pwrite", lambda fd, data, at: real(fd, bytes(data)[:7], at))
    IdMap._save_in_place(path, {"entries": {}, "schema_version": 1})
    assert json.loads(path.read_text()) == {"entries": {}, "schema_version": 1}


def test_a_refused_place_is_counted_by_kind_never_by_name(tmp_path: Path) -> None:
    vault, home = tmp_path.resolve() / "vault", tmp_path.resolve() / "home"
    env = {"HOME": str(home)}
    assert replay._linux_place(str(vault / "new.md"), vault, env) == "a file in the vault root"
    assert replay._linux_place(str(vault / "scripts" / "x"), vault, env) == "the vault's scripts/"
    assert replay._linux_place(str(vault / "mine" / "x"), vault, env) == "a folder in the vault"
    assert replay._linux_place(str(home / "x"), vault, env) == "the home folder"
    assert replay._linux_place("/srv/x", vault, env) == "outside the vault and home"


def test_a_name_that_couldnt_be_moved_says_why() -> None:
    assert linux_names.Moved("notes/x/.git", "", "no room").line().endswith("in a note folder: no room")


# -- scoutctl sandbox ------------------------------------------------------------------------------------------------


def test_the_owner_turns_it_on_and_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr("scout.scripts.privacy_migrate.headless_reason", lambda env: None)
    ask = ["sandbox", "linux-view"]
    assert runner.invoke(app, ask).stdout == "linux view: off\n"
    assert "from the next scheduled run" in runner.invoke(app, [*ask, "on"]).stdout
    assert runner.invoke(app, ask).stdout == "linux view: on\n"
    assert runner.invoke(app, [*ask, "maybe"]).exit_code == 2
    monkeypatch.setattr("scout.scripts.privacy_migrate.headless_reason", lambda env: "this is a scheduled run")
    refused = runner.invoke(app, [*ask, "off"])
    assert refused.exit_code == 2 and "Only the owner" in refused.output and launch.linux_view_on()


def test_exec_hands_the_command_on_as_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    got: list[list[str]] = []
    monkeypatch.setattr(linux_view, "main", lambda args: got.append(args) or 3)
    result = runner.invoke(app, ["sandbox", "exec", "-p", "PLAN", "claude", "-p", "--model", "x"])
    assert result.exit_code == 3 and got == [["-p", "PLAN", "--", "claude", "-p", "--model", "x"]]


def test_a_run_is_skipped_when_the_note_folders_cant_be_settled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(launch, "prepare", lambda *a, **k: launch.Prepared("enforced", "ok", "PLAN"))
    monkeypatch.setattr(launch, "settle_names", lambda vault, env: ["integrity check: moved notes/x/.git"])
    ask = ["sandbox", "profile", "--vault", str(tmp_path)]
    done = runner.invoke(app, ask)
    assert done.exit_code == 0 and "[scout:sandbox] integrity check: moved notes/x/.git" in done.output

    def cant(vault: Path, env: object) -> list[str]:
        raise ProfileError("it can't be moved")

    monkeypatch.setattr(launch, "settle_names", cant)
    failed = runner.invoke(app, ask)
    assert failed.exit_code == 3 and "failed: it can't be moved" in failed.output and "PLAN" not in failed.output


def test_what_a_run_left_is_reported_and_a_failed_look_is_never_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = tmp_path / "vault"
    subprocess.run(["git", "init", "-q", str(vault)], check=True)
    monkeypatch.setattr(launch, "runs_get_linux_view", lambda env=None, **_: True)
    owed: list[Path] = []
    monkeypatch.setattr(linux_names, "start", lambda v, env: owed.append(v))
    snap = runner.invoke(app, ["sandbox", "snapshot", "--vault", str(vault)])
    assert snap.exit_code == 0 and owed == [vault]
    monkeypatch.setattr(integrity, "verify", lambda *a, **k: integrity.Result("clean"))
    verify = ["sandbox", "verify", "--vault", str(vault)]
    monkeypatch.setattr(linux_names, "after_run", lambda v, env: [linux_names.Moved("notes/x/.git", "/q/git.moved")])
    found = runner.invoke(app, verify, input=snap.stdout)
    assert "moved notes/x/.git" in found.output and found.exit_code == integrity.Result("restored").exit_code

    def cant(v: Path, env: object) -> list[linux_names.Moved]:
        raise ProfileError("no")

    monkeypatch.setattr(linux_names, "after_run", cant)
    unsure = runner.invoke(app, verify, input=snap.stdout)
    assert "couldn't look for what the run left" in unsure.output
    assert unsure.exit_code == integrity.Result("error").exit_code
