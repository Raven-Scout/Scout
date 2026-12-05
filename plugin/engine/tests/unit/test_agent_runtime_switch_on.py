"""Codex and Gemini CLI switched on as preview (findings §8.5): the hook-config installer, the probe cache that
proves their hook capabilities, and the refusal walk a registered runtime still meets."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes import consent, hook_probe, install, registry
from scout.agent_runtimes.base import TIER_L_REQUIRES, tier_for
from scout.agent_runtimes.gate_probe import RuntimeProbe
from scout.cli import app
from scout.scripts import bootstrap_doctor

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)
VERSIONS = {"codex": ("codex-cli 0.172.0", "0.172.0"), "gemini": ("0.71.1", "0.71.1")}
CONFIG = {"codex": (".codex", "hooks.json", "PreToolUse"), "gemini": (".gemini", "settings.json", "BeforeTool")}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    for var in ("SCOUT_MODE", "SCOUT_READER"):
        monkeypatch.delenv(var, raising=False)
    return h


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-state").mkdir(parents=True)
    (v / ".scout-logs").mkdir()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _cli_bin(tmp_path: Path, runtime: str) -> Path:
    """A stand-in CLI on PATH that only answers --version."""
    path = tmp_path / "bin" / runtime
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\n[ "$1" = --version ] && echo "{VERSIONS[runtime][0]}"\nexit 0\n')
    path.chmod(0o755)
    return path


def _config(home: Path, runtime: str) -> Path:
    folder, name, _ = CONFIG[runtime]
    return home / folder / name


def _entries(home: Path, runtime: str) -> list[dict[str, object]]:
    return json.loads(_config(home, runtime).read_text())["hooks"][CONFIG[runtime][2]]


def _cli(*args: str) -> tuple[int, str]:
    res = CliRunner().invoke(app, list(args))
    return res.exit_code, res.output


# -- install ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
def test_install_writes_only_its_own_key(home: Path, runtime: str) -> None:
    path = _config(home, runtime)
    path.parent.mkdir(parents=True)
    event = CONFIG[runtime][2]
    theirs = {"hooks": [{"type": "command", "command": "my-own-hook"}]}
    path.write_text(json.dumps({"model": "keep-me", "hooks": {event: [theirs], "Other": [{"x": 1}]}}))
    report = install.install(runtime)
    assert report.changed and report.drift is None and report.path == str(path)
    data = json.loads(path.read_text())
    assert data["model"] == "keep-me" and data["hooks"]["Other"] == [{"x": 1}]
    assert data["hooks"][event][1] == theirs and len(data["hooks"][event]) == 2
    assert "hook pre-tool --agent-runtime " + runtime in json.dumps(data["hooks"][event][0])


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
def test_install_is_idempotent(home: Path, runtime: str) -> None:
    assert install.install(runtime).changed
    first = _config(home, runtime).read_text()
    again = install.install(runtime)
    assert not again.changed and again.drift is None
    assert _config(home, runtime).read_text() == first


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
def test_check_reports_a_missing_or_edited_block_and_writes_nothing(home: Path, runtime: str) -> None:
    missing = install.install(runtime, check=True)
    assert missing.changed and missing.drift and "isn't in" in missing.drift
    assert not _config(home, runtime).exists()
    install.install(runtime)
    path = _config(home, runtime)
    data = json.loads(path.read_text())
    data["hooks"][CONFIG[runtime][2]][0]["hooks"][0]["timeout"] = 1
    path.write_text(json.dumps(data))
    edited = install.install(runtime, check=True)
    assert edited.drift and "isn't the one this engine generates" in edited.drift
    assert json.loads(path.read_text()) == data
    assert install.gate_drift(runtime) == edited.drift
    install.install(runtime)  # repaired: one Scout entry, the generated one
    assert install.gate_drift(runtime) is None and len(_entries(home, runtime)) == 1


def test_a_setting_that_turns_hooks_off_is_drift(home: Path, vault: Path) -> None:
    install.install("codex")
    (home / ".codex" / "config.toml").write_text("[features]\nhooks = false\n")
    assert "hooks = false" in (install.gate_drift("codex") or "")
    (home / ".codex" / "config.toml").write_text("[features]\nhooks = true\n")
    assert install.gate_drift("codex") is None
    (home / ".codex" / "config.toml").write_text("[features\n")
    assert "can't read" in (install.gate_drift("codex") or "")

    install.install("gemini")
    settings = home / ".gemini" / "settings.json"
    data = json.loads(settings.read_text())
    settings.write_text(json.dumps(data | {"hooksConfig": {"enabled": False}}))
    assert "hooksConfig.enabled" in (install.gate_drift("gemini") or "")
    settings.write_text(json.dumps(data | {"hooksConfig": {"disabled": ["scout"]}}))
    assert "hooksConfig.disabled" in (install.gate_drift("gemini") or "")
    settings.write_text(json.dumps(data))
    assert install.gate_drift("gemini", vault=vault) is None
    (vault / ".gemini").mkdir()
    (vault / ".gemini" / "settings.json").write_text(json.dumps({"hooksConfig": {"enabled": False}}))
    assert str(vault) in (install.gate_drift("gemini", vault=vault) or "")
    (vault / ".gemini" / "settings.json").write_text("{ // a comment\n}")
    assert "can't check that hooks are on" in (install.gate_drift("gemini", vault=vault) or "")


def test_a_file_that_isnt_plain_json_is_left_alone(home: Path) -> None:
    settings = home / ".gemini" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{\n  // the owner\'s comment\n  "model": "x"\n}\n')
    with pytest.raises(install.InstallError, match="isn't plain JSON"):
        install.install("gemini")
    assert "the owner's comment" in settings.read_text()
    assert install.gate_drift("gemini") is not None  # fail closed
    code, out = _cli("agent-runtime", "install", "gemini")
    assert code == 1 and "by hand" in out and "BeforeTool" in out
    settings.write_text("[1, 2]")
    with pytest.raises(install.InstallError, match="isn't a JSON object"):
        install.install("gemini")
    settings.write_text('{"hooks": []}')
    with pytest.raises(install.InstallError, match="'hooks' key"):
        install.install("gemini")
    settings.write_text('{"hooks": {"BeforeTool": {}}}')
    with pytest.raises(install.InstallError, match="isn't a list"):
        install.install("gemini")
    settings.write_text("  \n")
    assert install.install("gemini").changed


def test_an_unreadable_file_is_an_install_error(home: Path) -> None:
    (home / ".codex" / "hooks.json").mkdir(parents=True)  # a folder where the file goes
    with pytest.raises(install.InstallError, match="can't read"):
        install.install("codex")


def test_the_hook_calls_the_managed_shim_when_there_is_one(home: Path) -> None:
    assert install.launcher(home) == hook_probe.default_scoutctl()
    shim = home / ".local" / "bin" / "scoutctl"
    shim.parent.mkdir(parents=True)
    shim.write_text("#!/bin/sh\n")
    assert install.launcher(home) == shim
    install.install("codex")
    assert str(shim) in _config(home, "codex").read_text()


def test_only_codex_and_gemini_have_a_config_to_install(home: Path) -> None:
    assert install.gate_drift("claude-code") is None
    with pytest.raises(KeyError):
        install.install("claude-code")
    assert _cli("agent-runtime", "install", "claude-code")[0] == 2
    code, out = _cli("agent-runtime", "install", "grok-build")
    assert code == 2 and "unknown agent runtime" in out


def test_a_scheduled_run_cant_install(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_MODE", "dreaming")
    code, out = _cli("agent-runtime", "install", "codex")
    assert code == 2 and "Only the owner" in out
    assert not _config(home, "codex").exists()
    code, out = _cli("agent-runtime", "install", "codex", "--check")  # reading is anyone's
    assert code == 1 and "drift:" in out


def test_install_cli_says_what_it_did(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    code, out = _cli("agent-runtime", "install", "codex")
    assert code == 0 and out.startswith("installed in")
    code, out = _cli("agent-runtime", "install", "codex")
    assert code == 0 and out.startswith("already in place")
    code, out = _cli("agent-runtime", "install", "codex", "--check")
    assert code == 0 and out.startswith("ok:")
    code, out = _cli("agent-runtime", "install", "codex", "--check", "--json")
    assert code == 0 and json.loads(out) == {
        "runtime": "codex",
        "path": str(_config(home, "codex")),
        "changed": False,
        "drift": None,
    }
    (home / ".codex" / "config.toml").write_text("[features]\nhooks = false\n")
    code, out = _cli("agent-runtime", "install", "codex")
    assert code == 1 and "but" in out and "hooks = false" in out


# -- the probe cache ----------------------------------------------------------------------------------------------


class _Runner:
    def __init__(self, ok: bool = True, version: str | None = "0.172.0") -> None:
        self.calls = 0
        self.ok, self.version = ok, version

    def __call__(self, runtime: str, binary: Path, *, scoutctl: Path) -> RuntimeProbe:
        self.calls += 1
        return RuntimeProbe(self.ok, "denied" if self.ok else "leaked", runtime, self.version)


def test_a_fresh_pass_is_reused_and_a_change_reprobes(tmp_path: Path, vault: Path) -> None:
    binary = _cli_bin(tmp_path, "codex")
    runner = _Runner()
    first = hook_probe.cached_probe(vault, "codex", binary, "0.172.0", now=NOW, runner=runner)
    assert first.ok and runner.calls == 1
    again = hook_probe.cached_probe(vault, "codex", binary, "0.172.0", now=NOW + timedelta(hours=1), runner=runner)
    assert again.ok and again.reason == "denied" and runner.calls == 1
    hook_probe.cached_probe(vault, "codex", binary, "0.172.0", now=NOW + timedelta(hours=25), runner=runner)
    assert runner.calls == 2  # a day old
    hook_probe.cached_probe(vault, "codex", binary, "0.173.0", now=NOW, runner=_Runner(version="0.173.0"))
    entry = hook_probe.read_cache(vault)["codex"]
    assert entry["key"]["version"] == "0.173.0"
    hook_probe.cached_probe(vault, "codex", binary, "0.172.0", now=NOW, runner=runner)
    assert runner.calls == 3  # another version
    hook_probe.cached_probe(vault, "codex", binary, "0.172.0", now=NOW, scoutctl=Path("/elsewhere"), runner=runner)
    assert runner.calls == 4  # another generated config


def test_a_fail_is_cached_but_never_reused(tmp_path: Path, vault: Path) -> None:
    binary = _cli_bin(tmp_path, "gemini")
    runner = _Runner(ok=False, version="0.71.1")
    assert not hook_probe.cached_probe(vault, "gemini", binary, "0.71.1", now=NOW, runner=runner).ok
    assert not hook_probe.cached_probe(vault, "gemini", binary, "0.71.1", now=NOW, runner=runner).ok
    assert runner.calls == 2 and hook_probe.read_cache(vault)["gemini"]["ok"] is False


def test_a_version_that_changes_during_the_probe_fails(tmp_path: Path, vault: Path) -> None:
    res = hook_probe.cached_probe(
        vault, "codex", _cli_bin(tmp_path, "codex"), "0.172.0", now=NOW, runner=_Runner(version="0.180.0")
    )
    assert not res.ok and "changed version" in res.reason


def test_no_probe_without_a_cli_its_version_or_a_spec(tmp_path: Path, vault: Path) -> None:
    runner = _Runner()
    assert "no hook probe" in hook_probe.cached_probe(vault, "claude-code", runner=runner).reason
    missing = hook_probe.cached_probe(vault, "codex", tmp_path / "nope", runner=runner)
    assert not missing.ok and "isn't installed" in missing.reason
    mute = tmp_path / "bin" / "mute"
    mute.parent.mkdir(parents=True, exist_ok=True)
    mute.write_text("#!/bin/sh\nexit 1\n")
    mute.chmod(0o755)
    assert "can't read" in hook_probe.cached_probe(vault, "codex", mute, runner=runner).reason
    assert runner.calls == 0


def test_an_unreadable_or_odd_cache_is_a_miss(tmp_path: Path, vault: Path) -> None:
    (vault / hook_probe.CACHE_REL).write_text("{not json")
    assert hook_probe.read_cache(vault) == {}
    (vault / hook_probe.CACHE_REL).write_text("[1]")
    assert hook_probe.read_cache(vault) == {}
    (vault / hook_probe.CACHE_REL).write_text('{"codex": {"ok": true, "checked_at": "never"}, "x": 1}')
    assert list(hook_probe.read_cache(vault)) == ["codex"]
    runner = _Runner()
    assert hook_probe.cached_probe(vault, "codex", _cli_bin(tmp_path, "codex"), "0.172.0", runner=runner).ok
    assert runner.calls == 1


def test_a_cache_that_cant_be_written_only_costs_a_reprobe(tmp_path: Path) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("a file where the vault's folder would be")
    runner = _Runner()
    assert hook_probe.cached_probe(blocked, "codex", _cli_bin(tmp_path, "codex"), "0.172.0", runner=runner).ok


def test_proven_is_the_tier_l_hook_set_only_on_a_pass_for_this_version(
    tmp_path: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _cli_bin(tmp_path, "codex")
    assert tier_for(hook_probe.PROVEN | registry.get("codex").declared_capabilities).value == "L"
    assert hook_probe.PROVEN <= TIER_L_REQUIRES
    monkeypatch.setattr(hook_probe, "probe", _Runner())
    assert hook_probe.proven(vault, "codex", binary, "0.172.0") == hook_probe.PROVEN
    assert hook_probe.proven(vault, "codex", binary, None) == frozenset()
    monkeypatch.setattr(hook_probe, "probe", _Runner(version="0.173.0"))
    assert hook_probe.proven(vault, "codex", binary, "0.173.0") == hook_probe.PROVEN

    def boom(*_a: object, **_k: object) -> RuntimeProbe:
        raise RuntimeError("no")

    monkeypatch.setattr(hook_probe, "cached_probe", boom)
    assert hook_probe.proven(vault, "codex", binary, "0.172.0") == frozenset()


def test_the_cache_key_follows_the_gate_code_and_the_generated_config() -> None:
    assert hook_probe.code_sha256("codex") != hook_probe.code_sha256("gemini")
    assert hook_probe.config_sha256("codex", Path("/a")) != hook_probe.config_sha256("codex", Path("/b"))


# -- the refusal walk ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("runtime", ["codex", "gemini"])
def test_a_registered_runtime_is_still_refused_at_every_step(
    tmp_path: Path, home: Path, vault: Path, monkeypatch: pytest.MonkeyPatch, runtime: str
) -> None:
    """Registered is not allowed: drift, then an unproven hook, then consent, then local-only reads (§8.4)."""
    adapter = registry.get(runtime)
    binary = _cli_bin(tmp_path, runtime)
    version = VERSIONS[runtime][1]

    def refusal() -> str | None:
        r = rt_check.check(vault, adapter, reader="autonomous", mode="dreaming", interactive=False, binary=binary)
        return r.code if r else None

    assert refusal() == "version_unverified"  # no hook block installed
    report = rt_check.evaluate(vault, adapter, reader="autonomous", mode="x", interactive=False, binary=binary)
    assert report.refusal and f"agent-runtime install {runtime}" in report.refusal.reason
    install.install(runtime)
    monkeypatch.setattr(hook_probe, "probe", _Runner(ok=False, version=version))
    assert refusal() == "tier_too_low"
    monkeypatch.setattr(hook_probe, "probe", _Runner(ok=True, version=version))
    assert refusal() == "provider_not_consented"
    consent.consent(vault, adapter.provider)
    assert refusal() == "local_only_unenforced"
    assert (
        rt_check.evaluate(vault, adapter, reader="autonomous", mode="x", interactive=False, binary=binary).tier == "L"
    )


def test_check_refuses_a_run_on_drift_from_the_cli(
    tmp_path: Path, home: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    binary = _cli_bin(tmp_path, "codex")
    install.install("codex")
    (home / ".codex" / "hooks.json").write_text("{}")
    code, out = _cli("agent-runtime", "check", "--runtime", "codex", "--bin", str(binary))
    assert code == 3 and "version_unverified" in out and "isn't in" in out


def test_gates_probe_reports_the_cached_verdict(
    tmp_path: Path, home: Path, vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", f"{_cli_bin(tmp_path, 'gemini').parent}:/usr/bin:/bin")
    monkeypatch.setattr(hook_probe, "probe", _Runner(version="0.71.1"))
    code, out = _cli("gates", "probe", "--runtime", "gemini", "--vault", str(vault))
    assert code == 0 and out.startswith("ok:")


# -- doctor -------------------------------------------------------------------------------------------------------


def test_doctor_names_drift_and_the_last_probe(tmp_path: Path, home: Path, vault: Path) -> None:
    errors, notes = bootstrap_doctor._check_runtime_hooks(runtime="codex", slots=["dreaming"], vault=vault, home=home)
    assert len(errors) == 1 and "agent-runtime install codex" in errors[0] and "'dreaming'" in errors[0]
    assert "hasn't run" in notes[0]
    install.install("codex", env={"HOME": str(home)})
    hook_probe._write_entry(
        vault, "codex", {"ok": True, "reason": "denied", "key": {"version": "0.172.0"}, "checked_at": NOW.isoformat()}
    )
    errors, notes = bootstrap_doctor._check_runtime_hooks(runtime="codex", slots=[], vault=vault, home=home)
    assert errors == [] and "passed (0.172.0" in notes[0]
    assert bootstrap_doctor._check_runtime_hooks(runtime="claude-code", slots=[], vault=vault, home=home) == ([], [])
