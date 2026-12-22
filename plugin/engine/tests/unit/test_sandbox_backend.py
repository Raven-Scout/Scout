"""The sandbox backend (#946 part 1): one interface, macOS ``sandbox-exec`` behind it unchanged, fail closed elsewhere.

The golden (``tests/fixtures/sandbox/backend-golden.json``) was written by main's code before the backend existed,
for the inputs below: every profile text and argv the engine builds must stay byte-identical to it on macOS.
Changed since, on purpose: the system log's services in the profile's ``mach-lookup`` denies.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scout.agent_runtimes import gate_probe
from scout.errors import LabError
from scout.lab import runner
from scout.sandbox import backend, broker, launch
from scout.sandbox import profile as sbx
from scout.scripts import bootstrap_doctor

GOLDEN = json.loads((Path(__file__).parents[1] / "fixtures" / "sandbox" / "backend-golden.json").read_text("utf-8"))
TEMPLATE = Path(__file__).parents[3] / "templates" / "scripts" / "claude-with-retry.sh.tmpl"

R = sbx.Rule
RULES = [
    R("deny", "file-write*", "subpath", "/golden/vault/.git"),
    R("deny", "file-write*", "literal", "/golden/vault/scout-config.yaml"),
    R("allow", "file-write*", "subpath", "/golden/vault/.git/objects"),
    R("deny", "file-write-unlink", "regex", "^/golden/vault/[^/]+\\.lock$"),
    R("deny", "file-read-data", "subpath", "/golden/home/.scout-secrets"),
    R("deny", "file-write*", "literal", '/golden/odd "quoted" \\ path'),
]
BROKER = [R("deny", "file-write*", "subpath", "/golden/broker")]
PORT = 4242


@pytest.fixture
def mac(monkeypatch: pytest.MonkeyPatch) -> None:
    """This process on a Mac with /usr/bin/sandbox-exec, whatever it really runs on."""
    real = os.access
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(os, "access", lambda path, mode: str(path) == "/usr/bin/sandbox-exec" or real(path, mode))
    # SCOUT_TEST_NO_KERNEL=1 (tests/conftest.py) replaces profile.available with "no": undo it for this view.
    monkeypatch.setattr(sbx, "available", lambda: backend.current().available())


@pytest.fixture
def linux(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")


def _capture(monkeypatch: pytest.MonkeyPatch, module: object) -> list[list[str]]:
    seen: list[list[str]] = []

    def run(argv, **_kw):  # noqa: ANN001, ANN202
        seen.append([str(a) for a in argv])
        if str(argv[-1]).endswith("/ordinary"):
            Path(argv[-1]).write_text("y")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(module.subprocess, "run", run)  # type: ignore[attr-defined]
    return seen


# -- golden: byte-identical to main on macOS ------------------------------------------------------------------------


def test_the_profile_text_is_mains() -> None:
    assert sbx.render(RULES) == GOLDEN["render"]
    assert sbx.render(RULES, network=sbx.NO_LOOPBACK) == GOLDEN["render_no_loopback"]
    assert sbx.with_broker_rules(GOLDEN["render"], BROKER) == GOLDEN["with_broker_rules"]
    assert gate_probe.sandbox_profile(PORT) == GOLDEN["gate_probe_profile"]


def test_the_gate_probe_prefix_is_mains(mac: None) -> None:
    assert gate_probe.sandbox_prefix(PORT) == GOLDEN["gate_probe_prefix"]


def test_the_self_test_argv_is_mains(mac: None, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch, sbx)
    assert sbx.self_test("(version 1)\n") is None
    argv = seen.pop()
    root = os.path.dirname(argv[-1])
    assert [a.replace(root, "<tmp>") for a in argv] == GOLDEN["self_test"]


def test_the_brokers_engine_check_argv_is_mains(mac: None, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _capture(monkeypatch, broker)
    assert broker.python_starts("(version 1)\n", Path("/golden/vault"), {"HOME": "/golden/home"}) is None
    assert seen == [GOLDEN["python_starts"]]


def test_the_lab_launch_argv_is_mains(mac: None) -> None:
    assert runner.launch_argv("/golden/private/profile.sb", 11, 22, 33, ["./run.sh", "--flag"]) == GOLDEN["lab"]


def test_the_run_wrappers_literal_is_the_backends() -> None:
    """claude-with-retry.sh can't call Python, so its `sandbox-exec -p` is held to the backend here."""
    prefix = backend.SandboxExec().wrap("$PROFILE", [])[:2]
    assert prefix == GOLDEN["shell_prefix"]
    text = TEMPLATE.read_text("utf-8")
    for var in ("SANDBOX_PROFILE", "BROKER_PROFILE"):
        assert f'SANDBOX=({" ".join(prefix)} "${var}")' in text
    assert text.count("sandbox-exec -p") == 2  # no third use the backend doesn't know about


def test_the_sandbox_exec_path_is_named_once() -> None:
    assert backend.SANDBOX_EXEC == Path("/usr/bin/sandbox-exec")
    engine = Path(backend.__file__).parents[1]
    named = [p for p in engine.rglob("*.py") if '"/usr/bin/sandbox-exec"' in p.read_text("utf-8")]
    assert named == [Path(backend.__file__)]


# -- selection ------------------------------------------------------------------------------------------------------


def test_macos_gets_sandbox_exec_and_every_other_platform_none() -> None:
    assert isinstance(backend.for_platform("darwin"), backend.SandboxExec)
    for platform in ("linux", "win32", "freebsd14"):
        chosen = backend.for_platform(platform)
        assert isinstance(chosen, backend.NoSandbox) and chosen.platform == platform


def test_current_follows_the_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert isinstance(backend.current(), backend.SandboxExec)
    monkeypatch.setattr(sys, "platform", "linux")
    assert backend.current() == backend.NoSandbox("linux")


def test_a_registered_backend_is_chosen_for_its_platform(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    other = backend.SandboxExec(tmp_path / "other-sandbox")
    monkeypatch.setitem(backend.BACKENDS, "linux", lambda: other)
    monkeypatch.setattr(sys, "platform", "linux")
    assert backend.current() is other
    assert backend.launcher_names() == ("sandbox-exec",)  # deduplicated across backends


def test_sandbox_exec_is_available_only_when_it_can_run(tmp_path: Path) -> None:
    exe = tmp_path / "sandbox-exec"
    missing = backend.SandboxExec(exe)
    assert not missing.available() and missing.describe() == "no sandbox-exec"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o644)
    assert not backend.SandboxExec(exe).available()
    exe.chmod(0o755)
    ready = backend.SandboxExec(exe)
    assert ready.available() and ready.describe() == "sandbox-exec" and ready.name == "sandbox-exec"
    assert ready.wrap("P", ["cmd", "a"]) == [str(exe), "-p", "P", "cmd", "a"]
    assert ready.wrap_file("/p.sb", ["cmd"]) == [str(exe), "-f", "/p.sb", "cmd"]


def test_the_default_executable_is_read_at_each_call(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(backend, "SANDBOX_EXEC", tmp_path / "stand-in")
    assert backend.SandboxExec().wrap("P", []) == [str(tmp_path / "stand-in"), "-p", "P"]


def test_the_run_ancestors_name_every_backends_launcher(linux: None) -> None:
    assert broker._run_ancestors() == ("claude-with-retry", "sandbox-exec")


# -- fail closed where there is no backend --------------------------------------------------------------------------


def _no_subprocess(monkeypatch: pytest.MonkeyPatch, *modules: object) -> None:
    def refuse(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
        raise AssertionError("nothing may run without a sandbox backend")

    for module in modules:
        monkeypatch.setattr(module.subprocess, "run", refuse)  # type: ignore[attr-defined]


def test_no_backend_wraps_nothing(linux: None) -> None:
    none = backend.current()
    assert not none.available() and not none.inside() and none.launcher_names == ()
    assert none.describe() == "no OS write sandbox for linux yet" and none.name == "none"
    with pytest.raises(backend.SandboxUnavailable, match="no OS write sandbox for linux yet"):
        none.wrap("(version 1)", ["/bin/true"])
    with pytest.raises(backend.SandboxUnavailable):
        none.wrap_file("/p.sb", ["/bin/true"])


def test_the_self_test_and_the_engine_check_fail_without_running_anything(
    linux: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _no_subprocess(monkeypatch, sbx, broker)
    assert sbx.available() is False
    assert sbx.self_test("(version 1)\n") == "no OS write sandbox for linux yet"
    reason = broker.python_starts("(version 1)\n", tmp_path, {})
    assert reason == "the engine's Python can't be checked under it: no OS write sandbox for linux yet"


def test_an_experiment_is_refused_rather_than_run_unsandboxed(linux: None) -> None:
    with pytest.raises(LabError, match="experiments need an OS sandbox, and no OS write sandbox for linux yet"):
        runner.launch_argv("/p.sb", 1, 2, 3, ["./run.sh"])


def test_the_gate_probe_keeps_its_env_only_mode(linux: None, monkeypatch: pytest.MonkeyPatch) -> None:
    assert gate_probe.sandbox_prefix(PORT) == []
    # Even if the run sandbox were said to be available, no backend wraps nothing.
    monkeypatch.setattr(sbx, "available", lambda: True)
    assert gate_probe.sandbox_prefix(PORT) == []


def test_a_scheduled_run_keeps_its_documented_unavailable_mode(linux: None, tmp_path: Path) -> None:
    result = launch.prepare(tmp_path, {"HOME": str(tmp_path)})
    assert (result.status, result.reason, result.profile) == ("unavailable", "no OS write sandbox for linux yet", "")


def test_a_run_told_the_sandbox_is_there_still_fails_closed(linux: None, tmp_path: Path) -> None:
    """With no backend the profile can never pass its self-test, so the run is skipped, not run unsandboxed."""
    result = launch.prepare(tmp_path, {"HOME": str(tmp_path)}, available=lambda: True)
    assert result.status == "failed" and result.profile == ""


def test_the_enforced_label_names_the_backend_that_ran_the_self_test(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Not the one ``platform`` names: that only words the ``unavailable`` reason."""
    ran: list[str] = []
    monkeypatch.setattr(backend, "current", lambda: backend.SandboxExec(tmp_path / "sandbox-exec"))
    monkeypatch.setattr(sbx, "claude_sandbox_enabled", lambda *_a, **_k: False)

    def self_test(_profile: str) -> None:
        ran.append(backend.current().name)

    env = {"HOME": str(tmp_path)}
    result = launch.prepare(tmp_path, env, available=lambda: True, self_test=self_test, platform="linux")
    assert (result.status, result.reason) == ("enforced", "sandbox-exec, self-test ok") and ran == ["sandbox-exec"]


# -- what doctor says -----------------------------------------------------------------------------------------------


@pytest.fixture
def scheduler_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Doctor judges the switch as the scheduler sees it; the suite's own SCOUT_RUN_SANDBOX=off isn't the owner's."""
    monkeypatch.delenv("SCOUT_RUN_SANDBOX", raising=False)
    monkeypatch.delenv("SCOUT_SANDBOX_STATUS", raising=False)


def test_doctor_names_no_backend(linux: None, scheduler_switch: None, tmp_path: Path) -> None:
    warnings, notes = bootstrap_doctor._check_run_sandbox(vault=tmp_path, home=tmp_path)
    assert (warnings, notes) == ([], ["run sandbox: unavailable (no OS write sandbox for linux yet)"])


def test_doctor_names_sandbox_exec_when_it_is_missing(
    scheduler_switch: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(backend, "SANDBOX_EXEC", tmp_path / "no-sandbox-exec")
    warnings, notes = bootstrap_doctor._check_run_sandbox(vault=tmp_path, home=tmp_path)
    assert (warnings, notes) == ([], ["run sandbox: unavailable (no sandbox-exec)"])


@pytest.mark.skipif(
    os.environ.get("SCOUT_TEST_NO_KERNEL") == "1",
    reason="tests/conftest.py replaced profile.available before launch.prepare took it as its default",
)
def test_doctor_names_the_backend_that_enforces(
    scheduler_switch: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # A stand-in that does what a working sandbox does to the self-test: refuses the canary, allows the other.
    stub = tmp_path / "sandbox-exec"
    stub.write_text('#!/bin/sh\nfor last in "$@"; do :; done\necho y > "$last"\nexit 0\n')
    stub.chmod(0o755)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(backend, "SANDBOX_EXEC", stub)
    monkeypatch.setattr(sbx, "claude_sandbox_enabled", lambda *_a, **_k: False)
    vault = tmp_path / "vault"
    vault.mkdir()
    warnings, notes = bootstrap_doctor._check_run_sandbox(vault=vault, home=tmp_path)
    assert (warnings, notes) == ([], ["run sandbox: enforced (sandbox-exec, self-test ok)"])
