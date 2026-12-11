"""The gemini adapter's no-model groundwork (runtime-agnostic Phase 4, findings §8): who it is, its launch line, its
models and failures, the .env files a gemini run can't write, and that no run can choose it yet."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.agent_runtimes import exec as rt_exec
from scout.agent_runtimes import install, registry, run_home
from scout.agent_runtimes.base import (
    HOOK_CAPABILITIES,
    AgentRuntime,
    Capability,
    FailureKind,
    RunRequest,
    caps_own_spend,
)
from scout.agent_runtimes.gemini import ALIASES, DECLARED_CAPABILITIES, DEFAULT_MODEL, MARKER_WORDS, Gemini, env_files
from scout.errors import ConfigError
from scout.kb import hook_paths
from scout.sandbox import launch
from scout.sandbox import profile as sbx


@pytest.fixture
def world(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    root = tmp_path.resolve()
    home, v = root / "home", root / "vault"
    (home / ".claude").mkdir(parents=True)
    v.mkdir()
    subprocess.run(["git", "init", "-q", str(v)], check=True)
    env = {k: v for k, v in os.environ.items() if k not in ("CLAUDE_CONFIG_DIR", "SCOUT_SECRETS_DIR", "GIT_DIR")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), SCOUT_DATA_DIR=str(v))
    env.pop("GIT_CONFIG_GLOBAL", None)
    env.pop(launch.ENV_SWITCH, None)
    hook_paths._ROOTS_CACHE.clear()
    return home, v, env


def _fake(tmp_path: Path, body: str, name: str = "gemini") -> Path:
    path = tmp_path / "bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def _req(binary: Path, **kw: object) -> RunRequest:
    base: dict[str, object] = dict(
        vault=Path("/v/vault"),
        mode="dreaming",
        run_name="dreaming-night",
        prompt="/scout:run-dreaming",
        model="gemini-3-pro",
        budget_cap="4.00",
        reader="autonomous",
        binary=binary,
        timeout_s=2700,
        home=_RUN_HOME.get("home"),
    )
    base.update(kw)
    return RunRequest(**base)  # type: ignore[arg-type]


# The run home every request gets unless a test passes its own: a run of gemini never starts without one (#889).
_RUN_HOME: dict[str, Path] = {}


def _make_run_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    """A gemini run home under the account's home (the per-test HOME, conftest), from a template install made."""
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    install.install("gemini", binary=None)
    return run_home.prepare("gemini", owner_pid=os.getpid())


@pytest.fixture(autouse=True)
def _a_run_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = _make_run_home(monkeypatch)
    _RUN_HOME["home"] = home
    yield home
    _RUN_HOME.clear()


def test_who_it_is() -> None:
    g = Gemini()
    assert (g.id, g.provider, g.display_name, g.interactive_host) == ("gemini", "google", "Gemini CLI", False)
    assert not caps_own_spend(g)
    assert not (g.declared_capabilities & HOOK_CAPABILITIES)
    assert Capability.MCP_TOOL_ALLOWLIST not in g.declared_capabilities


def test_it_keeps_the_protocol_and_passes_the_registrys_adapter_check() -> None:
    g = Gemini()
    assert isinstance(g, AgentRuntime)
    registry.check_adapter(g)
    assert g.capabilities(Path("/v"), Path("/bin/true"), "0.71.1") == DECLARED_CAPABILITIES


def test_it_is_registered_as_preview_with_its_clis_own_default_model() -> None:
    """Registered as preview; the default is Gemini CLI's own routing."""
    assert "gemini" in registry.ids()
    assert isinstance(registry.get("gemini"), Gemini)
    assert "gemini" not in registry.ANTHROPIC_RUNTIMES
    assert Gemini().default_model() == DEFAULT_MODEL == "auto"
    assert Gemini().validate_model(DEFAULT_MODEL, where="x") == DEFAULT_MODEL


def test_registered_is_not_allowed_every_run_is_refused_until_a_probe_proves_its_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.agent_runtimes import check as rt_check

    adapter = registry.get("gemini")
    monkeypatch.setattr(adapter, "locate", lambda binary=None: Path("/bin/true"))
    monkeypatch.setattr(adapter, "version", lambda binary: "0.71.1")
    report = rt_check.evaluate(tmp_path, adapter, reader="autonomous", mode=None, interactive=True)
    assert report.refusal is not None and report.refusal.code == "tier_too_low"


def test_golden_argv(tmp_path: Path) -> None:
    binary = _fake(tmp_path, "exit 0")
    launch_ = Gemini().headless_argv(_req(binary))
    assert launch_.argv == (
        str(binary),
        "--prompt=/scout:run-dreaming",
        "--output-format",
        "stream-json",
        "--approval-mode",
        "yolo",
        "--skip-trust",
        "--sandbox=false",
        "--model=gemini-3-pro",
    )
    assert launch_.cwd == Path("/v/vault")
    env = {k: v for k, v in launch_.env.items() if k not in ("GIT_CONFIG_GLOBAL", "GH_CONFIG_DIR")}
    assert env == {"HOME": str(_RUN_HOME["home"])}
    assert launch_.env_unset == ("XDG_*",) and launch_.stdin is None
    assert "4.00" not in launch_.argv


def test_a_prompt_that_looks_like_a_flag_stays_the_prompt(tmp_path: Path) -> None:
    argv = Gemini().headless_argv(_req(_fake(tmp_path, "exit 0"), prompt="--model=evil")).argv
    assert argv[1] == "--prompt=--model=evil" and argv[-1] == "--model=gemini-3-pro"


def test_a_bad_model_never_reaches_the_launch(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Gemini CLI model"):
        Gemini().headless_argv(_req(_fake(tmp_path, "exit 0"), model="gpt-5.5"))


def test_the_runners_keys_never_reach_gemini(tmp_path: Path) -> None:
    g = Gemini()
    base = {
        "PATH": "/usr/bin",
        "HOME": "/h",
        "SCOUT_MODE": "dreaming",
        "GEMINI_API_KEY": "k",
        "GOOGLE_API_KEY": "k",
        "GOOGLE_GEMINI_BASE_URL": "https://elsewhere",
        "GOOGLE_APPLICATION_CREDENTIALS": "/c.json",
        "CLAUDE_CODE_OAUTH_TOKEN": "t",
        "OPENAI_API_KEY": "o",
    }
    env = rt_exec.launch_env(g, g.headless_argv(_req(_fake(tmp_path, "exit 0"))), base)
    env.pop("GIT_CONFIG_GLOBAL", None)  # the owner's git config, when the test's account home has one
    env.pop("GH_CONFIG_DIR", None)
    assert env == {"PATH": "/usr/bin", "HOME": str(_RUN_HOME["home"]), "SCOUT_MODE": "dreaming"}


@pytest.mark.parametrize(
    "value", ["auto", "Pro", " flash ", "flash-lite", "gemini-3-pro", "gemini-2.5-flash", "auto-gemini-3"]
)
def test_validate_model_takes_gemini_ids_and_aliases(value: str) -> None:
    assert Gemini().validate_model(value, where="slot 'x'") == value.strip().lower()


@pytest.mark.parametrize("value", ["opus", "claude-sonnet-5-5", "gpt-5.5", "gemini", "gemini-", "", None, 3])
def test_validate_model_rejects_other_vendors_ids(value: object) -> None:
    with pytest.raises(ConfigError, match="slot 'x'"):
        Gemini().validate_model(value, where="slot 'x'")


def test_known_models_are_its_aliases() -> None:
    assert Gemini().known_models() == ALIASES


@pytest.mark.parametrize(
    ("tail", "code", "kind"),
    [
        ("", 0, FailureKind.OTHER),
        ("Please set an Auth method in your settings.json", 41, FailureKind.AUTH),
        ("anything at all", 41, FailureKind.AUTH),
        ("TypeError: fetch failed", 1, FailureKind.TRANSIENT),
        ('{"code": 503, "status": "UNAVAILABLE"}', 1, FailureKind.TRANSIENT),
        ("API key not valid. Please pass a valid API key.", 1, FailureKind.AUTH),
        ("You have exhausted your daily quota on this model.", 1, FailureKind.USAGE_LIMIT),
        ('{"status": "RESOURCE_EXHAUSTED"}', 1, FailureKind.USAGE_LIMIT),
        ("Folder is not trusted", 55, FailureKind.OTHER),
        ("something else", 1, FailureKind.OTHER),
    ],
)
def test_classify_failure(tail: str, code: int, kind: FailureKind) -> None:
    f = Gemini().classify_failure(tail, code)
    assert f.kind == kind
    assert f.resets_at is None  # gemini never names a reset time


def test_process_markers_are_all_in_a_runs_argv(tmp_path: Path) -> None:
    g = Gemini()
    markers = g.process_markers()
    assert markers.argv_words == MARKER_WORDS and dict(markers.env) == {}
    run_argv = g.headless_argv(_req(_fake(tmp_path, "exit 0"))).argv
    assert all(w in run_argv for w in markers.argv_words)


def test_env_files_walk_up_from_the_vault_then_the_homes(tmp_path: Path) -> None:
    vault = Path("/a/b/vault")
    files = env_files(vault, [Path("/h")])
    assert files[:2] == (Path("/a/b/vault/.gemini/.env"), Path("/a/b/vault/.env"))
    assert Path("/a/.env") in files and Path("/.env") in files and Path("/.gemini/.env") in files
    assert files[-2:] == (Path("/h/.gemini/.env"), Path("/h/.env"))
    assert len(files) == len(set(files))
    # A home above the vault isn't listed twice.
    assert env_files(Path("/h/vault"), [Path("/h")]).count(Path("/h/.env")) == 1


def test_every_env_file_a_gemini_run_reads_is_protected(world: tuple[Path, Path, dict[str, str]]) -> None:
    """findings §8.2: a .env gemini loads can point it at another endpoint, so a gemini run can't write one."""
    home, vault, env = world
    paths = Gemini().sandbox_paths(env)
    assert paths.writable == ()
    rules = sbx.build_rules(vault, env, runtime_paths=paths, runtime_id="gemini")
    for p in (vault / ".env", vault.parent / ".env", home / ".env", vault / ".gemini" / ".env"):
        assert sbx.decide(rules, str(p)) == "deny", p
    for rel in ("settings.json", ".env", "tmp/x/chats/c.json", "history/x"):
        assert sbx.decide(rules, str(home / ".gemini" / rel)) == "deny", rel
    assert sbx.decide(rules, str(vault / "notes" / "a.md")) == "allow"
    assert sbx.decide(rules, str(vault / ".env.example")) == "allow"


def test_the_env_rows_are_gemini_runs_alone(world: tuple[Path, Path, dict[str, str]]) -> None:
    """A Claude run's rules are what they were: the .env rows come only with gemini's sandbox paths."""
    home, vault, env = world
    claude = sbx.build_rules(vault, env)
    for p in (vault / ".env", vault.parent / ".env", home / ".env"):
        assert sbx.decide(claude, str(p)) == "allow", p


def test_without_the_vault_its_sandbox_paths_refuse(world: tuple[Path, Path, dict[str, str]]) -> None:
    _home, _vault, env = world
    env.pop("SCOUT_DATA_DIR")
    with pytest.raises(ValueError, match="SCOUT_DATA_DIR"):
        Gemini().sandbox_paths(env)


def test_auth_is_told_from_the_templates_files_without_starting_gemini(tmp_path: Path) -> None:
    import json
    import shutil

    log = tmp_path / "ran"
    binary = _fake(tmp_path, f"touch {log}")
    settings = run_home.template_dir("gemini") / ".gemini" / "settings.json"
    # As install writes it: Scout's hooks, no sign-in method yet, so gemini would exit 41.
    auth = Gemini().auth_status(binary)
    assert auth.signed_in is False and "selectedType" in auth.detail and auth.mode == "per-run home"
    # The owner picked one: only a run can tell whether its key works.
    loaded = json.loads(settings.read_text())
    settings.write_text(json.dumps({**loaded, "security": {"auth": {"selectedType": "gemini-api-key"}}}))
    auth = Gemini().auth_status(binary)
    assert auth.signed_in is None and "gemini-api-key" in auth.detail
    # No template at all is signed out.
    run_home.remove(_RUN_HOME["home"], "gemini")
    shutil.rmtree(run_home.template_dir("gemini"))
    auth = Gemini().auth_status(binary)
    assert auth.signed_in is False and "install gemini" in auth.detail
    assert not log.exists()


def test_a_run_never_starts_with_the_owners_home(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="needs its own HOME"):
        Gemini().headless_argv(_req(_fake(tmp_path, "exit 0"), home=None))
    with pytest.raises(ConfigError, match="needs its own HOME"):
        Gemini().headless_argv(_req(_fake(tmp_path, "exit 0"), home=tmp_path))


def test_a_runs_home_is_its_own_and_xdg_is_unset(tmp_path: Path) -> None:
    g = Gemini()
    launch_ = g.headless_argv(_req(_fake(tmp_path, "exit 0")))
    base = {"PATH": "/usr/bin", "HOME": "/h", "XDG_CONFIG_HOME": "/h/.config", "GEMINI_API_KEY": "k"}
    env = rt_exec.launch_env(g, launch_, base)
    assert env["HOME"] == str(_RUN_HOME["home"]) and "XDG_CONFIG_HOME" not in env and "GEMINI_API_KEY" not in env
    assert g.run_argv(_req(_fake(tmp_path, "exit 0"))) == launch_.argv


def test_locate_prefers_the_hint_then_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")
    g = Gemini()
    assert g.locate(None) is None
    on_path = _fake(tmp_path, "exit 0")
    monkeypatch.setenv("PATH", f"{on_path.parent}:/usr/bin:/bin")
    assert g.locate(None) == on_path
    hint = _fake(tmp_path / "hint", "exit 0")
    assert g.locate(hint) == hint


@pytest.mark.parametrize(
    ("body", "expected"),
    [("echo 0.71.1", "0.71.1"), ("echo unknown", None), ("echo 0.71.1; exit 1", None)],
)
def test_version_is_the_first_semver_or_none(tmp_path: Path, body: str, expected: str | None) -> None:
    assert Gemini().version(_fake(tmp_path, body)) == expected
