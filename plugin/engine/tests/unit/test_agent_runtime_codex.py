"""The codex adapter's no-model groundwork (runtime-agnostic Phase 3, findings §8): who it is, where codex lives,
its sign-in, its launch line, its models and failures, and that no run can choose it yet."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from datetime import datetime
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
from scout.agent_runtimes.codex import DECLARED_CAPABILITIES, DEFAULT_MODEL, MARKER_WORDS, Codex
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
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"))
    env.pop("GIT_CONFIG_GLOBAL", None)
    env.pop(launch.ENV_SWITCH, None)
    hook_paths._ROOTS_CACHE.clear()
    return home, v, env


def _fake(tmp_path: Path, body: str, name: str = "codex") -> Path:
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
        model="gpt-5.5",
        budget_cap="4.00",
        reader="autonomous",
        binary=binary,
        timeout_s=2700,
        home=_RUN_HOME.get("home"),
    )
    base.update(kw)
    return RunRequest(**base)  # type: ignore[arg-type]


# The run home every request gets unless a test passes its own: a run of codex never starts without one (#889).
_RUN_HOME: dict[str, Path] = {}


def _make_run_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    """A codex run home under the account's home (the per-test HOME, conftest), from a template install made."""
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    install.install("codex", binary=None)
    return run_home.prepare("codex", owner_pid=os.getpid())


@pytest.fixture(autouse=True)
def _a_run_home(monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    home = _make_run_home(monkeypatch)
    _RUN_HOME["home"] = home
    yield home
    _RUN_HOME.clear()


def test_who_it_is() -> None:
    c = Codex()
    assert (c.id, c.provider, c.display_name, c.interactive_host) == ("codex", "openai", "Codex CLI", False)
    assert not caps_own_spend(c)  # so its runs get the timeout and the token ceiling by default
    assert not (c.declared_capabilities & HOOK_CAPABILITIES)
    assert Capability.MCP_TOOL_ALLOWLIST not in c.declared_capabilities  # restrict_tools isn't translated yet


def test_it_keeps_the_protocol_and_passes_the_registrys_adapter_check() -> None:
    c = Codex()
    assert isinstance(c, AgentRuntime)
    registry.check_adapter(c)
    assert c.capabilities(Path("/v"), Path("/bin/true"), "0.172.0") == DECLARED_CAPABILITIES


def test_it_is_registered_as_preview_with_its_clis_own_default_model() -> None:
    """Registered as preview; the default is codex's own first pick in ``codex debug models`` on 0.172.0."""
    assert "codex" in registry.ids()
    assert isinstance(registry.get("codex"), Codex)
    assert "codex" not in registry.ANTHROPIC_RUNTIMES
    assert Codex().default_model() == DEFAULT_MODEL == "gpt-6.2-sol"
    assert Codex().validate_model(DEFAULT_MODEL, where="x") == DEFAULT_MODEL


def test_registered_is_not_allowed_every_run_is_refused_until_a_probe_proves_its_hooks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.agent_runtimes import check as rt_check

    adapter = registry.get("codex")
    monkeypatch.setattr(adapter, "locate", lambda binary=None: Path("/bin/true"))
    monkeypatch.setattr(adapter, "version", lambda binary: "0.172.0")
    report = rt_check.evaluate(tmp_path, adapter, reader="autonomous", mode=None, interactive=True)
    assert report.refusal is not None and report.refusal.code == "tier_too_low"


def test_golden_argv(tmp_path: Path) -> None:
    binary = _fake(tmp_path, "exit 0")
    launch_ = Codex().headless_argv(_req(binary))
    assert launch_.argv == (
        str(binary),
        "exec",
        "--json",
        "--skip-git-repo-check",
        "--ignore-user-config",
        "--dangerously-bypass-hook-trust",
        "--sandbox",
        "danger-full-access",
        "-c",
        'approval_policy="never"',
        "--color",
        "never",
        "--model",
        "gpt-5.5",
        "--cd",
        "/v/vault",
        "--",
        "/scout:run-dreaming",
    )
    assert launch_.cwd == Path("/v/vault")
    home = _RUN_HOME["home"]
    env = {k: v for k, v in launch_.env.items() if k not in ("GIT_CONFIG_GLOBAL", "GH_CONFIG_DIR")}
    assert env == {"HOME": str(home), "CODEX_HOME": str(home / ".codex")}
    assert launch_.env_unset == ("XDG_*",) and launch_.stdin is None
    assert "4.00" not in launch_.argv  # no spend flag: the cap is ignored


def test_a_prompt_that_looks_like_a_flag_stays_the_prompt(tmp_path: Path) -> None:
    argv = Codex().headless_argv(_req(_fake(tmp_path, "exit 0"), prompt="--profile evil")).argv
    assert argv[-2:] == ("--", "--profile evil")


def test_the_run_never_uses_codexs_own_sandbox_or_skips_approvals(tmp_path: Path) -> None:
    argv = Codex().headless_argv(_req(_fake(tmp_path, "exit 0"))).argv
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv
    assert "--trust" not in argv and "--full-auto" not in argv
    assert argv[argv.index("--sandbox") + 1] == "danger-full-access"  # Scout's sandbox is the boundary (§2.1)


def test_a_bad_model_never_reaches_the_launch(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Codex model"):
        Codex().headless_argv(_req(_fake(tmp_path, "exit 0"), model="claude-opus-5-5"))


def test_the_runners_keys_never_reach_codex(tmp_path: Path) -> None:
    """The non-Anthropic allowlist (#806) is what keeps keys out; this pins it for codex."""
    c = Codex()
    base = {
        "PATH": "/usr/bin",
        "HOME": "/h",
        "SCOUT_MODE": "dreaming",
        "OPENAI_API_KEY": "sk-x",
        "CODEX_HOME": "/elsewhere",
        "CODEX_API_KEY": "x",
        "CLAUDE_CODE_OAUTH_TOKEN": "t",
        "ANTHROPIC_API_KEY": "a",
        "GH_TOKEN": "g",
    }
    home = _RUN_HOME["home"]
    env = rt_exec.launch_env(c, c.headless_argv(_req(_fake(tmp_path, "exit 0"))), base)
    env.pop("GIT_CONFIG_GLOBAL", None)  # the owner's git config, when the test's account home has one
    env.pop("GH_CONFIG_DIR", None)
    assert env == {"PATH": "/usr/bin", "HOME": str(home), "CODEX_HOME": str(home / ".codex"), "SCOUT_MODE": "dreaming"}


def test_a_run_never_starts_with_the_owners_home(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="needs its own HOME"):
        Codex().headless_argv(_req(_fake(tmp_path, "exit 0"), home=None))
    with pytest.raises(ConfigError, match="needs its own HOME"):
        Codex().headless_argv(_req(_fake(tmp_path, "exit 0"), home=tmp_path))


def test_the_run_argv_is_the_launch_argv_without_its_home(tmp_path: Path) -> None:
    c, req = Codex(), _req(_fake(tmp_path, "exit 0"))
    assert c.run_argv(req) == c.headless_argv(req).argv


@pytest.mark.parametrize("value", ["gpt-5.5", "GPT-5.3-codex", " o4-mini ", "codex-mini-latest", "gpt-5.6-terra"])
def test_validate_model_takes_openai_ids(value: str) -> None:
    assert Codex().validate_model(value, where="slot 'x'") == value.strip().lower()


@pytest.mark.parametrize("value", ["opus", "claude-sonnet-5-5", "gemini-3-pro", "gpt", "o", "", None, 5, "gpt-5 x"])
def test_validate_model_rejects_other_vendors_ids(value: object) -> None:
    with pytest.raises(ConfigError, match="slot 'x'"):
        Codex().validate_model(value, where="slot 'x'")


@pytest.mark.parametrize(
    ("tail", "code", "kind"),
    [
        ("", 0, FailureKind.OTHER),
        ('{"type":"error","message":"stream disconnected before completion: idle timeout"}', 1, FailureKind.TRANSIENT),
        ("error: exceeded retry limit, last status: 502", 1, FailureKind.TRANSIENT),
        ("Not logged in", 1, FailureKind.AUTH),
        (
            "Your access token could not be refreshed because your refresh token has expired. "
            "Please log out and sign in again.",
            1,
            FailureKind.AUTH,
        ),
        ("You've hit your usage limit. Upgrade to Pro to continue using Codex.", 1, FailureKind.USAGE_LIMIT),
        ("Workspace is out of credits. Add credits to continue using Codex.", 1, FailureKind.USAGE_LIMIT),
        ("something else broke", 3, FailureKind.OTHER),
    ],
)
def test_classify_failure(tail: str, code: int, kind: FailureKind) -> None:
    assert Codex().classify_failure(tail, code).kind == kind


def test_a_usage_limit_carries_codexs_try_again_time() -> None:
    f = Codex().classify_failure("You've hit your usage limit. Try again at 3:15 PM.", 1)
    assert f.kind == FailureKind.USAGE_LIMIT
    assert isinstance(f.resets_at, datetime)
    local = f.resets_at.astimezone()
    assert (local.hour, local.minute) == (15, 15)


def test_a_usage_limit_without_a_time_has_no_reset() -> None:
    f = Codex().classify_failure("You've hit your usage limit.", 1)
    assert f.kind == FailureKind.USAGE_LIMIT and f.resets_at is None


def test_process_markers_are_all_in_a_runs_argv_and_not_in_an_interactive_codex(tmp_path: Path) -> None:
    c = Codex()
    markers = c.process_markers()
    assert markers.argv_words == MARKER_WORDS and dict(markers.env) == {}
    run_argv = c.headless_argv(_req(_fake(tmp_path, "exit 0"))).argv
    assert all(w in run_argv for w in markers.argv_words)
    assert not all(w in ("codex", "--model", "gpt-5.5") for w in markers.argv_words)


def test_nothing_is_carved_out_of_dot_codex(world: tuple[Path, Path, dict[str, str]]) -> None:
    """~/.codex holds auth, config.toml, hooks.json and state side by side: no carve-out until the macOS spike."""
    home, vault, env = world
    c = Codex()
    assert c.sandbox_paths(env).writable == () and c.sandbox_paths(env).protected == ()
    assert "codex" not in sbx.AGENT_DATA_DIRS
    rules = sbx.build_rules(vault, env, runtime_paths=c.sandbox_paths(env), runtime_id="codex")
    for rel in ("hooks.json", "config.toml", "auth.json", "sessions/2026/11/28/rollout-x.jsonl", ".env"):
        assert sbx.decide(rules, str(home / ".codex" / rel)) == "deny", rel
    assert c.home_dir(env) == home / ".codex"


def test_locate_prefers_the_hint_then_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")
    c = Codex()
    assert c.locate(None) is None
    on_path = _fake(tmp_path, "exit 0")
    monkeypatch.setenv("PATH", f"{on_path.parent}:/usr/bin:/bin")
    assert c.locate(None) == on_path
    hint = _fake(tmp_path / "hint", "exit 0")
    assert c.locate(hint) == hint
    assert c.locate(tmp_path / "missing") == on_path


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('echo "codex-cli 0.172.0"', "0.172.0"),
        ('echo "WARNING: proceeding" >&2; echo "codex-cli 0.169.0"', "0.169.0"),
        ("echo unknown", None),
        ('echo "codex-cli 0.172.0"; exit 2', None),
    ],
)
def test_version_is_the_first_semver_or_none(tmp_path: Path, body: str, expected: str | None) -> None:
    assert Codex().version(_fake(tmp_path, body)) == expected


def test_version_of_a_missing_binary_is_none(tmp_path: Path) -> None:
    assert Codex().version(tmp_path / "nope") is None


@pytest.mark.parametrize(
    ("body", "signed_in", "mode"),
    [
        ('echo "Logged in using ChatGPT"', True, "chatgpt"),
        ('echo "Logged in using an API key - sk-***"', True, "api-key"),
        ('echo "WARNING: x" >&2; echo "Not logged in" >&2; exit 1', False, "login"),
        ("exit 3", None, "login"),
    ],
)
def test_login_status_reads_codex_login_status(tmp_path: Path, body: str, signed_in: bool | None, mode: str) -> None:
    log = tmp_path / "argv"
    binary = _fake(tmp_path, f'echo "$@" > {log}\necho "$CODEX_HOME" >> {log}\n{body}')
    home = _RUN_HOME["home"]
    auth = Codex().login_status(binary, home)
    assert (auth.signed_in, auth.mode) == (signed_in, mode)
    assert log.read_text().split("\n")[:2] == ["login status", str(home / ".codex")]  # never a model turn
    assert "sk-" not in auth.detail or "***" in auth.detail


@pytest.mark.parametrize(
    ("body", "signed_in"),
    [
        ('echo "Logged in using an API key - sk-***"', True),
        ('echo "Not logged in" >&2; exit 1', False),
        ("exit 3", None),
    ],
)
def test_auth_status_asks_a_throwaway_clone_of_the_template(tmp_path: Path, body: str, signed_in: bool | None) -> None:
    """Never the owner's ~/.codex: codex is asked in a clone of the template, removed after."""
    log = tmp_path / "codex_home"
    binary = _fake(tmp_path, f'echo "$CODEX_HOME" > {log}\n{body}')
    run_home.remove(_RUN_HOME["home"], "codex")
    auth = Codex().auth_status(binary)
    assert (auth.signed_in, auth.mode) == (signed_in, "per-run home")
    asked = Path(log.read_text().strip())
    assert asked.name == ".codex" and asked.parent.parent == run_home.runs_dir("codex") and not asked.exists()
    assert list(run_home.runs_dir("codex").iterdir()) == []


def test_auth_status_without_a_template_is_signed_out(tmp_path: Path) -> None:
    import shutil

    run_home.remove(_RUN_HOME["home"], "codex")
    shutil.rmtree(run_home.template_dir("codex"))
    ran = tmp_path / "ran"
    auth = Codex().auth_status(_fake(tmp_path, f"touch {ran}"))
    assert auth.signed_in is False and "install codex" in auth.detail and not ran.exists()
