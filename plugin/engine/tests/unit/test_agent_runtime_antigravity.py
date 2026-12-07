"""The antigravity adapter (runtime-agnostic Phase 2A.1, 2B): who it is, where agy lives, its sandbox paths, its launch
line, its models and failures, how live_run tells its process, and that check refuses it until it is proven."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes import consent, registry, run_home
from scout.agent_runtimes import exec as rt_exec
from scout.agent_runtimes.antigravity import DECLARED_CAPABILITIES, MARKER_WORDS, RUN_HOME_NOT_SIGNED_IN, Antigravity
from scout.agent_runtimes.base import (
    HOOK_CAPABILITIES,
    TIER_L_REQUIRES,
    AgentRuntime,
    Capability,
    FailureKind,
    RunRequest,
    caps_own_spend,
)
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


def _make_run_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    """A run home under the account's home (the per-test HOME, conftest), its folder not taken for a temp dir."""
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    template = run_home.template_dir("antigravity")
    (template / ".gemini" / "antigravity-cli" / "builtin").mkdir(parents=True, exist_ok=True)
    (template / ".gemini" / "config").mkdir(parents=True, exist_ok=True)
    return run_home.prepare("antigravity", owner_pid=os.getpid())


@pytest.fixture
def agy_home(monkeypatch: pytest.MonkeyPatch) -> Path:
    return _make_run_home(monkeypatch)


@pytest.fixture
def run_world(world: tuple[Path, Path, dict[str, str]], agy_home: Path) -> tuple[Path, Path, dict[str, str]]:
    """``world`` as an agy run sees it: HOME is its run home (the account's home stays the per-test HOME)."""
    _home, v, env = world
    return agy_home, v, {**env, "HOME": str(agy_home)}


def test_antigravity_declares_no_budget_cap() -> None:
    a = Antigravity()
    assert (a.id, a.provider, a.display_name, a.interactive_host) == (
        "antigravity",
        "google",
        "Antigravity CLI",
        False,
    )
    assert not caps_own_spend(a)  # so its runs get the timeout and the token ceiling by default
    assert not (a.declared_capabilities & HOOK_CAPABILITIES)
    assert Capability.POST_TOOL_CONTEXT not in a.declared_capabilities  # Tier L at best


def test_it_keeps_the_protocol_and_passes_the_registrys_adapter_check() -> None:
    a = Antigravity()
    assert isinstance(a, AgentRuntime)
    registry.check_adapter(a)
    assert a.capabilities(Path("/v"), Path("/bin/true"), "1.5.16") == DECLARED_CAPABILITIES


def test_it_is_registered_from_2b() -> None:
    assert "antigravity" in registry.ids()
    assert isinstance(registry.get("antigravity"), Antigravity)
    assert "antigravity" not in registry.ANTHROPIC_RUNTIMES


def test_its_data_dir_is_writable_and_its_config_dir_isnt(run_world: tuple[Path, Path, dict[str, str]]) -> None:
    home, vault, env = run_world
    rules = sbx.build_rules(vault, env, runtime_paths=Antigravity().sandbox_paths(env), runtime_id="antigravity")
    assert sbx.decide(rules, str(home / ".gemini/antigravity-cli/brain/c1/x.jsonl")) == "allow"
    assert sbx.decide(rules, str(home / ".gemini/config/hooks.json")) == "deny"
    assert sbx.decide(rules, str(home / ".gemini/settings.json")) == "deny"
    assert sbx.decide(rules, str(home / ".gemini/antigravity-cli/settings.json")) == "deny"


def test_a_run_cant_write_agys_builtin_skills_or_plugins(run_world: tuple[Path, Path, dict[str, str]]) -> None:
    """Jordan, 2026-11-25 (findings §7.1): agy loads builtin/ into every later session's prompt, so a run can't
    write it, while the rest of the data dir (transcripts, the agentapi shim) stays writable."""
    home, vault, env = run_world
    rules = sbx.build_rules(vault, env, runtime_paths=Antigravity().sandbox_paths(env), runtime_id="antigravity")
    data = home / ".gemini" / "antigravity-cli"
    for rel in (
        "builtin",
        "builtin/skills/agy-customizations/SKILL.md",
        "builtin/skills/new/SKILL.md",
        "builtin/plugins/swarm/plugin.json",
        "builtin/plugins/swarm/sidecars/board/main.mjs",
        "builtin/.manifest",
        "Builtin/Skills/x/SKILL.md",
    ):
        assert sbx.decide(rules, str(data / rel)) == "deny", rel
        assert sbx.decide(rules, str(data / rel), "unlink") == "deny", rel
    for rel in ("bin/agentapi", "brain/c1/x.jsonl", "conversations/c1.db", "cli.log", "builtin-notes.txt"):
        assert sbx.decide(rules, str(data / rel)) == "allow", rel
    (rel,) = sbx.AGENT_DATA_REDENY["antigravity"]
    assert rel.startswith(sbx.AGENT_DATA_DIRS["antigravity"][0] + "/")


def test_its_data_dir_is_the_profiles_listed_one(world: tuple[Path, Path, dict[str, str]]) -> None:
    home, _vault, env = world
    (rel,) = sbx.AGENT_DATA_DIRS["antigravity"]
    a = Antigravity()
    assert a.data_dir(env) == home / rel
    assert a.sandbox_paths(env).writable == (home / rel,) and a.sandbox_paths(env).protected == ()
    assert a.config_dir(env) == home / ".gemini" / "config"


def test_its_carve_out_is_refused_under_any_other_runtime_id(run_world: tuple[Path, Path, dict[str, str]]) -> None:
    _home, vault, env = run_world
    with pytest.raises(sbx.ProfileError, match="AGENT_DATA_DIRS"):
        sbx.build_rules(vault, env, runtime_paths=Antigravity().sandbox_paths(env), runtime_id="claude-code")


def test_the_accounts_own_data_dir_is_never_carved_out(world: tuple[Path, Path, dict[str, str]]) -> None:
    """Findings §7.4.5: an agy run's data folder is its run home's alone. Under the account's own HOME (or any HOME
    that isn't a run home) the profile can't be built, so the run is skipped (skipped_sandbox)."""
    _home, vault, env = world
    with pytest.raises(sbx.ProfileError, match="AGENT_DATA_DIRS"):
        sbx.build_rules(vault, env, runtime_paths=Antigravity().sandbox_paths(env), runtime_id="antigravity")
    assert (
        launch.prepare(
            vault, env, runtime_paths=Antigravity().sandbox_paths(env), runtime_id="antigravity", available=lambda: True
        ).status
        == "failed"
    )


def test_a_run_cant_read_the_owners_agy_data_or_another_runs_home(
    run_world: tuple[Path, Path, dict[str, str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    home, vault, env = run_world
    account = hook_paths.account_home()
    other = _make_run_home(monkeypatch)
    rules = sbx.build_rules(vault, env, runtime_paths=Antigravity().sandbox_paths(env), runtime_id="antigravity")
    owner_data = account / ".gemini" / "antigravity-cli"
    for path in (owner_data / "conversations" / "c1.db", owner_data / "brain" / "c1" / "t.jsonl", owner_data):
        assert sbx.decide(rules, str(path), "read") == "deny", path
    assert sbx.decide(rules, str(other / ".gemini/antigravity-cli/brain/c2/t.jsonl"), "read") == "deny"
    assert sbx.decide(rules, str(home / ".gemini/antigravity-cli/brain/c1/t.jsonl"), "read") == "allow"
    assert sbx.decide(rules, str(home / ".scout-secrets" / "linear-api-key"), "read") == "deny"
    assert sbx.decide(rules, str(account / ".gemini" / "settings.json"), "read") == "allow"  # only the data dir
    assert sbx.decide(rules, str(account / ".gemini" / "antigravity-cli" / "x"), "write") == "deny"
    assert sbx.decide(rules, str(run_home.template_dir("antigravity") / ".gemini/config/hooks.json")) == "deny"
    assert sbx.decide(rules, str(run_home.template_dir("antigravity") / ".gemini/antigravity-cli/x")) == "deny"
    assert sbx.decide(rules, str(other / ".gemini/antigravity-cli/x")) == "deny"


def test_an_agy_profile_has_no_loopback_tcp_and_a_claude_one_is_as_before(
    run_world: tuple[Path, Path, dict[str, str]], world: tuple[Path, Path, dict[str, str]]
) -> None:
    """b2 (findings §7.4.3): no loopback TCP for the whole agy run. Claude runs keep their network rules, and none
    of the run-home read rules."""
    _h, vault, env = run_world
    agy = sbx.build_profile(vault, env, runtime_paths=Antigravity().sandbox_paths(env), runtime_id="antigravity")
    assert agy.rstrip("\n").endswith(sbx.NO_LOOPBACK)
    assert '(remote tcp "localhost:*")' in agy
    _h2, _v, owner_env = world
    claude = sbx.build_profile(vault, owner_env)
    assert sbx.NO_LOOPBACK not in claude and '"localhost:*"' not in claude
    assert str(run_home.runs_dir("antigravity")) not in claude
    assert sbx.run_home_read_rules("claude-code", owner_env) == []
    # Every run, Claude's too, can't write the per-run homes or their template (a Claude run could rewrite the
    # template's hooks otherwise).
    rules = sbx.build_rules(vault, owner_env)
    assert sbx.decide(rules, str(run_home.template_dir("antigravity") / ".gemini/config/hooks.json")) == "deny"


def _fake_agy(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "bin" / "agy"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


def test_locate_prefers_the_hint_then_path_then_local_bin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    local = home / ".local" / "bin" / "agy"
    local.parent.mkdir(parents=True)
    local.write_text("#!/bin/sh\n")
    local.chmod(0o755)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    a = Antigravity()
    assert a.locate(None) == local
    on_path = _fake_agy(tmp_path, "exit 0")
    monkeypatch.setenv("PATH", f"{on_path.parent}:/usr/bin:/bin")
    assert a.locate(None) == on_path
    hint = _fake_agy(tmp_path / "hint", "exit 0")
    assert a.locate(hint) == hint
    local.unlink()
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    assert a.locate(None) is None
    assert a.locate(tmp_path / "missing") is None


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('echo "agy 1.5.16 (abc123)"', "1.5.16"),
        ("echo 1.5.9", "1.5.9"),
        ("echo unknown", None),
        ("echo 1.5.16; exit 2", None),
    ],
)
def test_version_is_the_first_semver_or_none(tmp_path: Path, body: str, expected: str | None) -> None:
    assert Antigravity().version(_fake_agy(tmp_path, body)) == expected


def test_version_of_a_missing_binary_is_none(tmp_path: Path) -> None:
    assert Antigravity().version(tmp_path / "nope") is None


# -- 2B: the launch line ------------------------------------------------------------------------------------------


def _req(binary: Path, **kw: object) -> RunRequest:
    base: dict[str, object] = dict(
        vault=Path("/v/vault"),
        mode="dreaming",
        run_name="dreaming-night",
        prompt="/scout:run-dreaming",
        model="gemini-3.1-pro",
        budget_cap="4.00",
        reader="autonomous",
        binary=binary,
        timeout_s=2700,
    )
    base.update(kw)
    return RunRequest(**base)  # type: ignore[arg-type]


def test_golden_argv(tmp_path: Path, agy_home: Path) -> None:
    binary = _fake_agy(tmp_path, "exit 0")
    launch_ = Antigravity().headless_argv(_req(binary, home=agy_home))
    settings = (
        f'{{"permissions":{{"deny":["write_file({agy_home}/.gemini/config)","write_file(/v/vault/.agents)",'
        '"write_file(/v/vault/.gemini)","write_file(/v/vault/.git)"]}}'
    )
    assert launch_.argv == (
        str(binary),
        "-p",
        "/scout:run-dreaming",
        "--output-format",
        "stream-json",
        "--model",
        "gemini-3.1-pro",
        "--print-timeout",
        "2700s",
        "--settings",
        settings,
    )
    assert launch_.cwd == Path("/v/vault")
    assert dict(launch_.env) == {"HOME": str(agy_home)} and launch_.env_unset == () and launch_.stdin is None
    assert "4.00" not in launch_.argv  # no spend flag: the cap is ignored


@pytest.mark.parametrize(("timeout_s", "flag"), [(2700, "2700s"), (5400, "5400s"), (None, "0s"), (0, "0s")])
def test_print_timeout_is_the_run_timeout(tmp_path: Path, agy_home: Path, timeout_s: int | None, flag: str) -> None:
    """agy takes a Go duration; a bare number is refused with exit 2 (findings §7.1)."""
    argv = Antigravity().headless_argv(_req(_fake_agy(tmp_path, "exit 0"), timeout_s=timeout_s, home=agy_home)).argv
    assert argv[argv.index("--print-timeout") + 1] == flag


def test_the_run_never_uses_agys_own_sandbox_or_skips_permissions(tmp_path: Path, agy_home: Path) -> None:
    argv = Antigravity().headless_argv(_req(_fake_agy(tmp_path, "exit 0"), home=agy_home)).argv
    assert "--sandbox" not in argv  # can't nest in Scout's (findings §1.5)
    assert "--dangerously-skip-permissions" not in argv  # the hook's auto_approve is the only yes (§1.1)
    assert "--mode" not in argv


def test_settings_never_choose_a_provider_or_endpoint(tmp_path: Path) -> None:
    settings = json.loads(Antigravity().settings_json(_req(_fake_agy(tmp_path, "exit 0"))))
    assert set(settings) == {"permissions"}
    text = json.dumps(settings).lower()
    for word in ("modelprovider", "gemini_api_key", "base_url", "endpoint", "apikey"):
        assert word not in text


def test_settings_deny_writes_to_the_gate_config_and_the_vaults_agent_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    vault = tmp_path / "vault"
    deny = json.loads(Antigravity().settings_json(_req(_fake_agy(tmp_path, "exit 0"), vault=vault)))["permissions"]
    assert deny == {
        "deny": [
            f"write_file({tmp_path / 'home/.gemini/config'})",
            f"write_file({vault / '.agents'})",
            f"write_file({vault / '.gemini'})",
            f"write_file({vault / '.git'})",
        ]
    }


def test_a_bad_model_never_reaches_the_launch(tmp_path: Path, agy_home: Path) -> None:
    with pytest.raises(ConfigError, match="Antigravity CLI model"):
        Antigravity().headless_argv(_req(_fake_agy(tmp_path, "exit 0"), model="claude-opus-5-5", home=agy_home))


def test_a_missing_binary_is_file_not_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, agy_home: Path) -> None:
    monkeypatch.setenv("PATH", "/nonexistent")
    with pytest.raises(FileNotFoundError, match="agy not found"):
        Antigravity().headless_argv(_req(None, home=agy_home))  # type: ignore[arg-type]


def test_agy_never_launches_without_its_own_home(tmp_path: Path, agy_home: Path) -> None:
    """Findings §7.4.5: no run home, or a folder that isn't one (the owner's HOME), and agy isn't started."""
    binary = _fake_agy(tmp_path, "exit 0")
    for home in (None, Path.home(), agy_home.parent, tmp_path):
        with pytest.raises(ConfigError, match="its own HOME"):
            Antigravity().headless_argv(_req(binary, home=home))


def test_exec_takes_the_run_home_from_the_runner(agy_home: Path) -> None:
    req = rt_exec.build_request(
        vault=Path("/v"),
        model="gemini-3.1-pro",
        budget_cap=None,
        run_name="n",
        prompt="p",
        binary=None,
        env={run_home.ENV: str(agy_home)},
    )
    assert req.home == agy_home
    assert (
        rt_exec.build_request(
            vault=Path("/v"), model="m", budget_cap=None, run_name="n", prompt="p", binary=None, env={}
        ).home
        is None
    )


def test_the_runners_keys_never_reach_agy(tmp_path: Path, agy_home: Path) -> None:
    """The non-Anthropic allowlist (#806) keeps keys and endpoints out; this pins it for agy (plan decision 4)."""
    a = Antigravity()
    base = {
        "PATH": "/usr/bin",
        "HOME": "/h",
        "SCOUT_MODE": "dreaming",
        "GEMINI_API_KEY": "k",
        "GOOGLE_API_KEY": "k",
        "GOOGLE_GEMINI_BASE_URL": "http://elsewhere",
        "GOOGLE_APPLICATION_CREDENTIALS": "/c.json",
        "ANTIGRAVITY_APP_DATA_DIR": "/elsewhere",
        "CLAUDE_CODE_OAUTH_TOKEN": "t",
        "ANTHROPIC_API_KEY": "a",
        "GH_TOKEN": "g",
    }
    env = rt_exec.launch_env(a, a.headless_argv(_req(_fake_agy(tmp_path, "exit 0"), home=agy_home)), base)
    assert env == {"PATH": "/usr/bin", "HOME": str(agy_home), "SCOUT_MODE": "dreaming"}  # its own HOME, never /h


# -- 2B: models ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("value", ["gemini-3.1-pro", "GEMINI-3.5-FLASH-LITE", " gemini-3.1-pro-preview "])
def test_validate_model_takes_gemini_ids(value: str) -> None:
    assert Antigravity().validate_model(value, where="slot 'x'") == value.strip().lower()


@pytest.mark.parametrize(
    "value", ["opus", "claude-sonnet-5-5", "gpt-5.5", "gemini", "gemini-", "pro", "auto", "", None, 5, "gemini-3 x"]
)
def test_validate_model_rejects_other_vendors_ids(value: object) -> None:
    with pytest.raises(ConfigError, match="slot 'x'"):
        Antigravity().validate_model(value, where="slot 'x'")


def test_no_default_model_is_guessed() -> None:
    """Chosen from `agy models` on a signed-in agy (plan 2B.2); until then the owner names one."""
    with pytest.raises(ConfigError, match="agent_runtimes.antigravity.model"):
        Antigravity().default_model()
    assert Antigravity().known_models() == ()


# -- 2B: failures, markers, sign-in -------------------------------------------------------------------------------


def _agy_error(payload: dict[str, object]) -> str:
    return "AGY_ERROR: " + json.dumps(payload)


@pytest.mark.parametrize(
    ("tail", "code", "kind"),
    [
        ("", 0, FailureKind.OTHER),
        (
            _agy_error({"status": "UNAVAILABLE", "code": 503, "retryable": True, "message": "backend down"}),
            3,
            FailureKind.TRANSIENT,
        ),
        (_agy_error({"short_error": "something odd", "retryable": True}), 3, FailureKind.TRANSIENT),
        (_agy_error({"short_error": "individual quota reached"}), 3, FailureKind.USAGE_LIMIT),
        (_agy_error({"status": "RESOURCE_EXHAUSTED", "message": "x"}), 3, FailureKind.USAGE_LIMIT),
        (_agy_error({"status": "UNAUTHENTICATED", "message": "token expired"}), 3, FailureKind.AUTH),
        (_agy_error({"short_error": "tool loop"}), 3, FailureKind.OTHER),
        ("AGY_ERROR: not json at all", 3, FailureKind.OTHER),
        ("You are not logged into Antigravity.", 1, FailureKind.AUTH),
        ("Please sign in", 1, FailureKind.AUTH),
        ("transport error (dial): connection refused", 1, FailureKind.TRANSIENT),
        ("something else broke", 1, FailureKind.OTHER),
    ],
)
def test_classify_failure(tail: str, code: int, kind: FailureKind) -> None:
    assert Antigravity().classify_failure(tail, code).kind == kind


def test_the_last_agy_error_wins() -> None:
    """agy prints one AGY_ERROR per failed turn; the last one is how the run ended."""
    tail = "\n".join([_agy_error({"short_error": "individual quota reached"}), _agy_error({"retryable": True})])
    assert Antigravity().classify_failure(tail, 3).kind == FailureKind.TRANSIENT


def test_the_models_own_text_never_passes_for_agys() -> None:
    """stream-json events carry the model's text, vault content included: a note quoting a quota or sign-in
    message must not decide how the run failed."""
    events = [
        json.dumps({"type": "step_update", "tool_info": {"output": "Please sign in. individual quota reached"}}),
        json.dumps({"type": "result", "status": "error", "response": "UNAUTHENTICATED RESOURCE_EXHAUSTED"}),
    ]
    assert Antigravity().classify_failure("\n".join(events), 1).kind == FailureKind.OTHER


def test_a_usage_limit_carries_a_reset_scout_can_read() -> None:
    f = Antigravity().classify_failure("individual quota reached; limit resets 3:15pm", 3)
    assert f.kind == FailureKind.USAGE_LIMIT and f.resets_at is not None
    assert Antigravity().classify_failure("individual quota reached", 3).resets_at is None


def test_process_markers_are_all_in_a_runs_argv(tmp_path: Path, agy_home: Path) -> None:
    a = Antigravity()
    markers = a.process_markers()
    assert markers.argv_words == MARKER_WORDS and dict(markers.env) == {}
    run_argv = a.headless_argv(_req(_fake_agy(tmp_path, "exit 0"), home=agy_home)).argv
    assert all(w in run_argv for w in markers.argv_words)
    # The owner's interactive agy carries no --settings, so it is never taken for a run.
    assert not all(w in ("agy", "--model", "gemini-3.1-pro") for w in markers.argv_words)


def test_live_run_sees_an_agy_run_process() -> None:
    from scout.kb.live_run import marker_sets

    assert MARKER_WORDS in marker_sets()


def test_auth_status_is_not_signed_in_for_a_run_home_and_never_asks_the_owners_agy(tmp_path: Path) -> None:
    """Findings §7.4.5: a run runs in its own HOME, and signing one in is still open. Never a fallback to the
    owner's own ~/.gemini login: agy isn't even started."""
    log = tmp_path / "ran"
    binary = _fake_agy(tmp_path, f'touch {log}; echo "Quota: 40% used"')
    auth = Antigravity().auth_status(binary)
    assert (auth.signed_in, auth.mode, auth.detail) == (False, "per-run home", RUN_HOME_NOT_SIGNED_IN)
    assert auth.detail == "not signed in (per-run home)"
    assert not log.exists()


@pytest.mark.parametrize(
    ("body", "signed_in"),
    [
        ('echo "Quota: 40% used, resets in 3h"', True),
        ('echo "Please sign in" >&2; exit 0', False),
        ('echo "You are not logged into Antigravity."; exit 1', False),
        ("exit 3", None),
        ('echo "hello"', None),
    ],
)
def test_usage_auth_reads_usage_in_the_given_home_and_never_starts_a_model_turn(
    tmp_path: Path, body: str, signed_in: bool | None
) -> None:
    log = tmp_path / "argv"
    home = tmp_path / "template"
    binary = _fake_agy(tmp_path, f'printf "%s|" "$@" "$HOME" > {log}\n{body}')
    auth = Antigravity().usage_auth(binary, home)
    assert auth.signed_in is signed_in and auth.mode == "login"
    assert log.read_text() == f"-p|/usage|{home}|"  # only /usage, in that home: no model turn (findings §1.7)
    assert "40%" not in auth.detail  # agy's own output never goes into the detail


USAGE_FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "agy" / "usage.txt"


def test_usage_auth_reads_agys_real_usage_report_as_signed_in(tmp_path: Path) -> None:
    """The scrubbed /usage output of a signed-in agy 1.5.17: limits remaining, no 'quota' or 'usage' word."""
    binary = _fake_agy(tmp_path, f"cat {USAGE_FIXTURE}")
    auth = Antigravity().usage_auth(binary, tmp_path)
    assert auth.signed_in is True
    assert "%" not in auth.detail and "Limit" not in auth.detail  # agy's output never goes into the detail


def test_a_usage_report_is_not_a_usage_limit() -> None:
    """Limits remaining are a report, not a failure: only a hit limit's own wording may say USAGE_LIMIT."""
    report = USAGE_FIXTURE.read_text()
    assert Antigravity().classify_failure(report, 1).kind is FailureKind.OTHER
    assert Antigravity().classify_failure(report, 0).kind is FailureKind.OTHER


def test_usage_auth_of_a_missing_binary_is_unknown(tmp_path: Path) -> None:
    assert Antigravity().usage_auth(tmp_path / "nope", tmp_path).signed_in is None


# -- 2B.3: registered, and refused until proven -------------------------------------------------------------------


def test_antigravity_is_refused_until_proven(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each refusal in turn: unproven hooks, then no consent, then local-only paths it can't yet withhold."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    vault = tmp_path / "Scout"
    (vault / ".scout-state").mkdir(parents=True)
    a = Antigravity()
    binary = _fake_agy(tmp_path, 'echo "agy 1.5.17"')
    kw: dict[str, object] = {"reader": "autonomous", "mode": "dreaming", "interactive": False, "binary": binary}

    refusal = rt_check.check(vault, a, **kw)  # type: ignore[arg-type]
    assert refusal is not None and refusal.code == "tier_too_low"  # no probe has proven its hooks (2E)

    monkeypatch.setattr(Antigravity, "capabilities", lambda self, v, b, ver: DECLARED_CAPABILITIES | TIER_L_REQUIRES)
    refusal = rt_check.check(vault, a, **kw)  # type: ignore[arg-type]
    assert refusal is not None and refusal.code == "provider_not_consented"

    consent.consent(vault, "google")
    refusal = rt_check.check(vault, a, **kw)  # type: ignore[arg-type]
    assert refusal is not None and refusal.code == "local_only_unenforced"  # lifted by 2D
