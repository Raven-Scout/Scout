"""The ``claude-code-local`` runtime: Claude Code on a model server on this machine (spec 2026-12-12)."""

from __future__ import annotations

import dataclasses
import json
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes import claude_code_local as local
from scout.agent_runtimes import consent, gate_probe, local_endpoint, local_settings, registry
from scout.agent_runtimes import exec as rt_exec
from scout.agent_runtimes.base import AgentRuntime, Capability, FailureKind, Launch, RunRequest, caps_own_spend
from scout.agent_runtimes.claude_code import FULL_CAPABILITIES, ClaudeCode
from scout.agent_runtimes.claude_code_local import ClaudeCodeLocal, TargetChanged
from scout.agent_runtimes.local_settings import SettingsConflict
from scout.errors import ConfigError
from tests._agent_runtimes import DummyRuntime, registered

C = Capability
HERE = "http://127.0.0.1:9931"
PROMPT = "You are Scout. Step 1: Read SKILL.md"


MODELS: object = {"object": "list", "data": [{"id": "inkling-2-mini", "object": "model"}]}
PROPS = {"default_generation_settings": {"n_ctx": 40960}, "model_path": "/models/inkling-2-mini.gguf"}
# What llama-server answers. A test swaps in another server's answers, or a redirect ("-> <url>").
LLAMA_SERVER: dict[str, object] = {"/v1/models": MODELS, "/props": PROPS}


class _Server(BaseHTTPRequestHandler):
    answers: dict[str, object] = LLAMA_SERVER

    def do_GET(self) -> None:  # noqa: N802 - http.server's name
        body = self.answers.get(self.path.split("?")[0])
        if isinstance(body, str) and body.startswith("-> "):
            self.send_response(302)
            self.send_header("Location", body.removeprefix("-> "))
            self.end_headers()
            return
        if body is None:
            self.send_error(404)
            return
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - http.server's name
        pass


@pytest.fixture
def server() -> Iterator[str]:
    """A stand-in model server on loopback: the two GETs Scout makes, nothing else."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, object]], None]:
    """Make the stand-in server answer as another server would."""
    return lambda body: monkeypatch.setattr(_Server, "answers", body)


@pytest.fixture
def closed_port() -> str:
    """A loopback URL nothing listens on."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    port = httpd.server_address[1]
    httpd.server_close()
    return f"http://127.0.0.1:{port}"


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    v = tmp_path / "Scout"
    (v / ".scout-state").mkdir(parents=True)
    (v / ".scout-logs").mkdir()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.delenv("SCOUT_AGENT_RUNTIME", raising=False)
    monkeypatch.delenv("SCOUT_MODEL", raising=False)
    # Only a run that reads no claude.ai connectors may leave Claude Code (check's mode_needs_connectors).
    monkeypatch.setenv("SCOUT_RUN_TYPE", "research")
    # The runner runs a scheduled run's check outside the sandbox, with the sandbox's status for the run exported
    # (#889); test_a_scheduled_run_outside_the_sandbox_is_refused takes it away.
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "enforced")
    # No settings file of this machine's.
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setattr(gate_probe, "MANAGED_DIRS", (tmp_path / "managed",))
    monkeypatch.setattr(gate_probe, "MDM_DIR", tmp_path / "mdm")
    return v


def _consent(vault: Path, endpoint: str, model: str = "inkling-2-mini") -> None:
    """The owner's consent to a run on *model* at *endpoint*."""
    target = consent.LocalTarget(local_endpoint.loopback_endpoint(endpoint), model)
    consent.consent(vault, "local", target=target)


def _configure(vault: Path, **block: object) -> None:
    lines = ["agent_runtimes:", "  claude-code-local:"] + [f"    {k}: {json.dumps(v)}" for k, v in block.items()]
    (vault / "scout-config.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


SERVER = "http://127.0.0.1:9931"


def _ready(vault: Path, endpoint: str) -> None:
    """A vault set up for a run on *endpoint*: its config and the owner's consent."""
    _configure(vault, endpoint=endpoint, model="inkling-2-mini")
    _consent(vault, endpoint)


def _req(vault: Path, *, model: str = "inkling-2-mini", cap: str | None = "5.00") -> RunRequest:
    return RunRequest(vault, "dreaming", "scout-dreaming-1", PROMPT, model, cap, "autonomous", Path("/bin/true"))


@pytest.fixture
def proven(monkeypatch: pytest.MonkeyPatch) -> None:
    """A claude that is installed and whose gate probe passed."""
    monkeypatch.setattr(ClaudeCode, "locate", lambda self, hint: hint or Path("/bin/true"))
    monkeypatch.setattr(ClaudeCode, "version", lambda self, binary: "2.1.333")
    monkeypatch.setattr(ClaudeCode, "capabilities", lambda self, vault, binary, version: FULL_CAPABILITIES)


# -- who it is ---------------------------------------------------------------------------------------------------


def test_it_is_registered_beside_claude_code() -> None:
    assert registry.ids() == ("antigravity", "claude-code", "claude-code-local", "codex", "gemini")
    adapter = registry.get("claude-code-local")
    assert isinstance(adapter, AgentRuntime) and isinstance(adapter, ClaudeCodeLocal)
    assert (adapter.id, adapter.provider) == ("claude-code-local", "local")
    assert registry.LOCAL_RUNTIMES == frozenset({"claude-code-local"})
    assert "claude-code-local" not in registry.ANTHROPIC_RUNTIMES
    registry.check_adapter(adapter)  # declares no hook capability: the gate probe proves those


def test_its_id_cant_be_taken_or_removed() -> None:
    with pytest.raises(ValueError, match="built in"):
        registry.register(DummyRuntime("claude-code-local", provider="local"))
    with pytest.raises(ValueError, match="built in"):
        registry.unregister("claude-code-local")
    assert isinstance(registry.get("claude-code-local"), ClaudeCodeLocal)


def test_it_cant_cap_its_own_spend_so_the_run_limits_apply(proven: None, vault: Path) -> None:
    adapter = ClaudeCodeLocal()
    assert not caps_own_spend(adapter)
    caps = adapter.capabilities(vault, Path("/bin/true"), "2.1.333")
    assert caps == FULL_CAPABILITIES - {C.BUDGET_CAP, C.COST_ESTIMATE}
    assert rt_check.tier_for(caps) is rt_check.Tier.F


# -- its settings ------------------------------------------------------------------------------------------------


def test_the_server_and_model_come_from_the_owners_record(vault: Path) -> None:
    _configure(vault, endpoint=HERE, model="inkling-2-mini")
    with pytest.raises(ConfigError, match="consent-provider local --endpoint"):
        local.settings(vault)  # scout-config.yaml alone names nothing: a run can write it
    _consent(vault, HERE)
    (vault / "scout-config.yaml").unlink()
    assert local.settings(vault) == local.LocalSettings(HERE, None)
    assert ClaudeCodeLocal().default_model() == "inkling-2-mini"


def test_a_setting_that_differs_from_the_record_is_refused(vault: Path) -> None:
    _consent(vault, HERE)
    _configure(vault, endpoint="http://127.0.0.1:9999")
    with pytest.raises(local.TargetChanged, match="9999, but you consented to http://127.0.0.1:9931"):
        local.settings(vault)
    _configure(vault, endpoint=f"{HERE}/")  # the same server, spelled another way
    assert local.settings(vault).endpoint == HERE
    with pytest.raises(local.TargetChanged, match="names qwen3:30b, but you consented to inkling-2-mini"):
        ClaudeCodeLocal().headless_argv(_req(vault, model="qwen3:30b"))


def test_a_recorded_address_is_checked_again(vault: Path) -> None:
    consent.consent(vault, "local", target=consent.LocalTarget("http://203.0.113.9:9931", "m"))
    with pytest.raises(ConfigError, match="the recorded server"):
        local.settings(vault)


@pytest.mark.parametrize(
    "endpoint",
    ["https://127.0.0.1:9931", "http://192.168.1.20:9931", "http://example.com", "http://u:p@127.0.0.1:9931", 9931],
)
def test_an_endpoint_that_isnt_loopback_http_is_a_config_error(vault: Path, endpoint: object) -> None:
    _consent(vault, HERE)
    _configure(vault, endpoint=endpoint)
    with pytest.raises(ConfigError, match="endpoint"):
        local.settings(vault)


@pytest.mark.parametrize("tokens", [0, 4096, "65536", 1.5, True])
def test_context_tokens_must_be_a_usable_whole_number(vault: Path, tokens: object) -> None:
    _consent(vault, HERE)
    _configure(vault, context_tokens=tokens)
    with pytest.raises(ConfigError, match="context_tokens"):
        local.settings(vault)


def test_settings_are_normalised(vault: Path) -> None:
    _consent(vault, "http://localhost:9931/")
    _configure(vault, endpoint="http://localhost:9931/", context_tokens=65536)
    assert local.settings(vault) == local.LocalSettings("http://127.0.0.1:9931", 65536)  # no name to look up
    assert local_endpoint.loopback_endpoint("http://[::1]:9931/") == "http://[::1]:9931"
    with pytest.raises(ValueError, match="port 0"):
        local_endpoint.loopback_endpoint("http://127.0.0.1:0")


# -- models ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["inkling-2-mini", " Inkling-2-Mini ", "qwen3:30b", "local_model.q8"])
def test_a_local_model_name_is_free_form(name: str) -> None:
    assert ClaudeCodeLocal().validate_model(name, where="x") == name.strip().lower()


@pytest.mark.parametrize("name", ["gemma4:cloud", "gpt-oss:120b-cloud", " Kimi-K2:1T-Cloud ", "qwen-cloud"])
def test_a_hosted_models_name_is_refused(name: str) -> None:
    with pytest.raises(ConfigError, match="hosted model"):
        ClaudeCodeLocal().validate_model(name, where="x")
    assert not local_endpoint.names_hosted_model("cloudy-7b") and not local_endpoint.names_hosted_model("cloud:7b")


@pytest.mark.parametrize("name", ["opus", "sonnet", "haiku", "claude-sonnet-5-5", "", "two words", "a/b", None])
def test_a_claude_model_or_a_non_name_is_refused(name: object) -> None:
    with pytest.raises(ConfigError):
        ClaudeCodeLocal().validate_model(name, where="x")


def test_there_is_no_default_model_until_the_owner_names_one(vault: Path) -> None:
    adapter = ClaudeCodeLocal()
    with pytest.raises(ConfigError, match="consent-provider local"):
        adapter.default_model()
    assert adapter.known_models() == ()


# -- the launch --------------------------------------------------------------------------------------------------


def test_the_launch_is_claude_codes_without_the_cap_pointed_at_the_server(vault: Path) -> None:
    _consent(vault, HERE)
    _configure(vault, context_tokens=65536)
    launch = ClaudeCodeLocal().headless_argv(_req(vault))
    assert launch.argv == (
        "/bin/true",
        "--permission-mode",
        "auto",
        "--settings",
        local_settings.session_settings("inkling-2-mini", launch.env),
        "--disallowedTools",
        "WebSearch",
        "--model",
        "inkling-2-mini",
        "--name",
        "scout-dreaming-1",
        "-p",
        PROMPT,
    )
    env = launch.env
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:9931"
    assert env["ANTHROPIC_API_KEY"] == local_endpoint.LOCAL_KEY
    held = json.loads(launch.argv[4])
    assert held["env"] == dict(env) and held["model"] == "inkling-2-mini" and held["fallbackModel"] == [held["model"]]
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "65536"
    assert env["CLAUDE_CODE_USE_BEDROCK"] == "0" and env["NO_PROXY"] == "*" and env["HTTPS_PROXY"] == ""
    assert env["CLAUDE_CODE_DISABLE_TERMINAL_TITLE"] == "1"  # live_run reads the argv from ps
    assert env["ENABLE_TOOL_SEARCH"] == "false"  # a local server can't render a tool loaded on demand


def test_only_a_local_run_goes_without_web_search(vault: Path) -> None:
    """A local server runs no search, so Claude Code would hand the model its own words back as results."""
    from scout.agent_runtimes.claude_code import ClaudeCode

    _consent(vault, HERE)
    argv = ClaudeCodeLocal().headless_argv(_req(vault)).argv
    at = argv.index("--disallowedTools")
    # The flag takes every word up to the next flag, so what follows the one name has to be a flag.
    assert argv[at + 1] == "WebSearch" and argv[at + 2].startswith("--")
    assert "--disallowedTools" not in ClaudeCode().headless_argv(_req(vault, model="opus")).argv


def test_the_probe_and_the_launch_use_the_same_permission_flags() -> None:
    from scout.agent_runtimes import gate_probe

    assert local.RUN_FLAGS == gate_probe.PROBE_FLAGS


def test_the_context_window_comes_from_the_server_when_the_config_names_none(vault: Path, server: str) -> None:
    _consent(vault, server)
    launch = ClaudeCodeLocal().headless_argv(_req(vault))
    assert launch.env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "40960"


def test_an_unreadable_context_window_is_left_unset(vault: Path, closed_port: str) -> None:
    _consent(vault, closed_port)
    assert "CLAUDE_CODE_MAX_CONTEXT_TOKENS" not in ClaudeCodeLocal().headless_argv(_req(vault)).env


def test_a_provider_a_settings_file_names_refuses_the_run(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Beyond the switches Scout knows: a new one in the user's or the vault's settings can't move the run."""
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(vault.parent / "claude"))
    for folder, block in (
        (vault.parent / "claude", {"CLAUDE_CODE_USE_NEWCLOUD": "1", "NEWCLOUD_BASE_URL": "https://api.example.com"}),
        (vault / ".claude", {"CLAUDE_CODE_USE_OTHERCLOUD": "1"}),
    ):
        folder.mkdir()
        (folder / "settings.json").write_text(json.dumps({"env": block}), encoding="utf-8")
    _consent(vault, HERE)
    adapter = ClaudeCodeLocal()
    with pytest.raises(SettingsConflict, match="CLAUDE_CODE_USE_NEWCLOUD"):
        adapter.headless_argv(_req(vault))
    (vault.parent / "claude" / "settings.json").unlink()
    with pytest.raises(SettingsConflict, match="CLAUDE_CODE_USE_OTHERCLOUD"):
        adapter.headless_argv(_req(vault))


def test_every_model_the_session_can_pick_is_the_runs_own(vault: Path) -> None:
    _ready(vault, SERVER)
    adapter = ClaudeCodeLocal()
    env = rt_exec.launch_env(adapter, adapter.headless_argv(_req(vault)), _RUNNER_ENV)
    picks = {k: v for k, v in env.items() if k.endswith("_MODEL")}
    assert set(picks) == set(local_endpoint.MODEL_VARS) and set(picks.values()) == {"inkling-2-mini"}
    # An agent file's model:, or one Claude names when it starts a subagent, is ignored under this.
    assert env["CLAUDE_CODE_SUBAGENT_MODEL_FORCE"] == "1"
    assert env["CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST"] == "1"


# -- the settings files Claude Code loads ------------------------------------------------------------------------


def _settings_file(vault: Path, where: str) -> Path:
    root = vault.parent
    return {
        "user": root / "home" / ".claude" / "settings.json",
        "vault": vault / ".claude" / "settings.json",
        "vault local": vault / ".claude" / "settings.local.json",
        "managed": root / "managed" / "managed-settings.json",
        "managed part": root / "managed" / "managed-settings.d" / "10-it.json",
        "server-managed": root / "home" / ".claude" / "remote-settings.json",
    }[where]


def _write_settings(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")


OTHER = "http://127.0.0.1:1"


@pytest.mark.parametrize("where", ["user", "vault", "vault local", "managed", "managed part", "server-managed"])
def test_a_settings_file_naming_another_server_skips_the_run(
    proven: None, vault: Path, server: str, where: str
) -> None:
    """The settings file's value replaces the one a session inherits, so the run doesn't start at all."""
    _ready(vault, server)
    assert _check(vault, ClaudeCodeLocal()) is None
    path = _settings_file(vault, where)
    _write_settings(path, {"env": {"ANTHROPIC_BASE_URL": OTHER}})
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "local_settings_conflict" and r.code in rt_check.REFUSAL_CODES
    assert str(path) in r.reason and "env.ANTHROPIC_BASE_URL" in r.reason and OTHER not in r.reason
    with pytest.raises(SettingsConflict):  # and again when it starts, should the file change in between
        ClaudeCodeLocal().headless_argv(_req(vault))


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({"fallbackModel": ["inkling-2-mini", "haiku"]}, "fallbackModel"),
        ({"modelOverrides": {"claude-opus-5": "big"}}, "modelOverrides"),
        ({"advisorModel": "opus"}, "advisorModel"),
        ({"availableModels": ["sonnet"]}, "availableModels"),
        ({"agent": "reviewer"}, "agent"),
        ({"apiKeyHelper": "/bin/get-key"}, "apiKeyHelper"),
        ({"hooks": {"Stop": [{"hooks": [{"type": "prompt", "model": "big:120b-cloud"}]}]}}, "hooks"),
        ({"env": {"CLAUDE_CODE_USE_NEWCLOUD": "1"}}, "env.CLAUDE_CODE_USE_NEWCLOUD"),
        ({"env": {"CLAUDE_CODE_SUBAGENT_MODEL": "big:120b-cloud"}}, "env.CLAUDE_CODE_SUBAGENT_MODEL"),
        ({"env": {"CLAUDE_CODE_NEXT_MODEL": "x"}}, "env.CLAUDE_CODE_NEXT_MODEL"),
        ({"env": {"ANTHROPIC_PROFILE": "work"}}, "env.ANTHROPIC_PROFILE"),
        ({"env": {"ANTHROPIC_CUSTOM_HEADERS": "X-Team: a"}}, "env.ANTHROPIC_CUSTOM_HEADERS"),
        ({"env": {"ANTHROPIC_BETAS": "a-beta"}}, "env.ANTHROPIC_BETAS"),
        ({"env": {"ANTHROPIC_CUSTOM_MODEL_OPTION": "big"}}, "env.ANTHROPIC_CUSTOM_MODEL_OPTION"),
        ({"env": {"ANTHROPIC_NOT_KNOWN_YET": "1"}}, "env.ANTHROPIC_NOT_KNOWN_YET"),
        ({"env": {"CLAUDE_CODE_EXTRA_BODY": "{}"}}, "env.CLAUDE_CODE_EXTRA_BODY"),
        (
            {"env": {"AWS_ENDPOINT_URL_BEDROCK_RUNTIME": "https://h.example.com"}},
            "env.AWS_ENDPOINT_URL_BEDROCK_RUNTIME",
        ),
        ("{not json", "can't be read"),
        ("[]", "can't be read"),
    ],
)
def test_a_settings_file_naming_a_model_or_a_provider_skips_the_run(
    proven: None, vault: Path, server: str, data: object, key: str
) -> None:
    _ready(vault, server)
    _write_settings(_settings_file(vault, "vault"), data)
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "local_settings_conflict" and key in r.reason, r


def test_settings_that_name_nothing_else_are_fine(proven: None, vault: Path, server: str) -> None:
    """What an ordinary vault and user have, the run's own model, a provider that is off, and other tools' names."""
    _ready(vault, server)
    _write_settings(
        _settings_file(vault, "user"),
        {
            "fallbackModel": ["Inkling-2-Mini"],
            "permissions": {"allow": ["Read"]},
            "enabledPlugins": {"scout@scout": True},
            "hooks": {"Stop": [{"hooks": [{"type": "prompt", "model": "haiku"}, {"type": "command", "command": "x"}]}]},
            "env": {
                "ANTHROPIC_MODEL": "inkling-2-mini",
                "ANTHROPIC_BASE_URL": "",
                "ANTHROPIC_LOG": "debug",
                "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": "Big one",
                "API_TIMEOUT_MS": "1200000",
                "CLAUDE_CODE_USE_BEDROCK": "0",
                "CLAUDE_CODE_USE_POWERSHELL_TOOL": "1",
                "CLAUDE_CODE_DISABLE_MODEL_ACCESS_FALLBACK": "0",
                "ENABLE_TOOL_SEARCH": "true",
                "HTTPS_PROXY": "http://proxy.example.com:8080",
                "GH_HOST": "github.example.com",
                "AWS_SESSION_TOKEN": "x",
            },
        },
    )
    _write_settings(_settings_file(vault, "vault"), "")
    assert _check(vault, ClaudeCodeLocal()) is None


@pytest.mark.parametrize("where", ["user", "vault", "vault local", "managed", "managed part", "server-managed"])
def test_a_saved_default_model_refuses_only_from_a_managed_file(
    proven: None, vault: Path, server: str, where: str
) -> None:
    """``/model`` saves it in the user's file, and the run's own ``--model`` and ``--settings`` come before that."""
    _ready(vault, server)
    _write_settings(_settings_file(vault, where), {"model": "opus"})
    r = _check(vault, ClaudeCodeLocal())
    if "managed" in where:
        assert r is not None and r.code == "local_settings_conflict" and "sets model," in r.reason
        return
    assert r is None
    argv = list(ClaudeCodeLocal().headless_argv(_req(vault)).argv)
    assert argv[argv.index("--model") + 1] == "inkling-2-mini"
    assert json.loads(argv[argv.index("--settings") + 1])["model"] == "inkling-2-mini"


def test_the_session_may_pick_no_model_but_its_own(vault: Path) -> None:
    _ready(vault, SERVER)
    argv = list(ClaudeCodeLocal().headless_argv(_req(vault)).argv)
    held = json.loads(argv[argv.index("--settings") + 1])
    assert held["availableModels"] == held["fallbackModel"] == [held["model"]] == ["inkling-2-mini"]
    assert held["enforceAvailableModels"] is True


@pytest.mark.parametrize(("where", "refused"), [("managed", True), ("user", False)])
def test_an_empty_model_list_refuses_only_from_a_managed_file(
    proven: None, vault: Path, server: str, where: str, refused: bool
) -> None:
    """A managed list applies alone, and an empty one would block the run's own model too."""
    _ready(vault, server)
    _write_settings(_settings_file(vault, where), {"availableModels": []})
    r = _check(vault, ClaudeCodeLocal())
    assert (r is not None and "availableModels" in r.reason) is refused


def test_a_managed_file_may_not_change_what_the_session_sets(proven: None, vault: Path, server: str) -> None:
    """It comes before ``--settings``, so a proxy or telemetry it turns on would hold."""
    _ready(vault, server)
    for key, value in (("HTTPS_PROXY", "http://proxy.example.com:8080"), ("CLAUDE_CODE_ENABLE_TELEMETRY", "1")):
        _write_settings(_settings_file(vault, "user"), {"env": {key: value}})
        assert _check(vault, ClaudeCodeLocal()) is None
        _write_settings(_settings_file(vault, "managed"), {"env": {key: value}})
        r = _check(vault, ClaudeCodeLocal())
        assert r is not None and r.code == "local_settings_conflict" and f"env.{key}" in r.reason
        _settings_file(vault, "managed").unlink()


def test_the_repos_own_settings_are_read_too(vault: Path) -> None:
    """Claude Code reads settings.local.json at the git repo's root, and at the main checkout's for a worktree."""
    main, tree = vault.parent / "main", vault.parent / "tree"
    (main / ".git" / "worktrees" / "tree").mkdir(parents=True)
    inner = tree / "Scout"
    inner.mkdir(parents=True)
    (tree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'tree'}\n", encoding="utf-8")
    for root in (tree, main):
        path = root / ".claude" / "settings.local.json"
        assert local_settings.conflict(inner, SERVER, "m") is None
        _write_settings(path, {"env": {"ANTHROPIC_BASE_URL": OTHER}})
        assert str(path) in (local_settings.conflict(inner, SERVER, "m") or "")
        path.unlink()


def test_a_plugins_hooks_are_read_too(vault: Path) -> None:
    root = vault.parent / "plugin"
    registry_ = vault.parent / "home" / ".claude" / "plugins" / "installed_plugins.json"
    _write_settings(registry_, {"plugins": {"p@m": [{"installPath": str(root)}]}})
    _write_settings(root / "hooks" / "hooks.json", {"hooks": {"Stop": [{"hooks": [{"type": "command"}]}]}})
    assert local_settings.conflict(vault, SERVER, "m") is None
    _write_settings(root / "hooks" / "hooks.json", {"hooks": {"Stop": [{"hooks": [{"model": "big:120b-cloud"}]}]}})
    assert str(root) in (local_settings.conflict(vault, SERVER, "m") or "")


_ASKS_ANOTHER = {"Stop": [{"hooks": [{"type": "prompt", "prompt": "ok?", "model": "big:120b-cloud"}]}]}


@pytest.mark.parametrize("model", ["big:120b-cloud", "m"])
@pytest.mark.parametrize(
    ("declared", "named"),
    [
        (_ASKS_ANOTHER, "plugin.json"),
        (["./config/none.json", _ASKS_ANOTHER], "plugin.json"),
        ("./config/extra.json", "extra.json"),
        ([{"Stop": []}, "./config/extra.json"], "extra.json"),
    ],
    ids=["inline", "inline-in-a-list", "a-file", "a-file-in-a-list"],
)
def test_the_hooks_a_plugins_manifest_declares_are_read(vault: Path, declared: object, named: str, model: str) -> None:
    def with_model(data: object) -> object:
        return json.loads(json.dumps(data).replace("big:120b-cloud", model))

    root = vault.parent / "plugin"
    registry_ = vault.parent / "home" / ".claude" / "plugins" / "installed_plugins.json"
    _write_settings(registry_, {"plugins": {"p@m": [{"installPath": str(root)}]}})
    _write_settings(root / ".claude-plugin" / "plugin.json", {"name": "p", "hooks": with_model(declared)})
    _write_settings(root / "config" / "extra.json", {"hooks": with_model(_ASKS_ANOTHER)})
    why = local_settings.conflict(vault, SERVER, "m")
    if model == "m":
        assert why is None
    else:
        assert why is not None and named in why and "a hook's model" in why and model not in why


def test_a_plugin_manifest_that_cant_be_read_refuses(vault: Path) -> None:
    root = vault.parent / "plugin"
    registry_ = vault.parent / "home" / ".claude" / "plugins" / "installed_plugins.json"
    _write_settings(registry_, {"plugins": {"p@m": [{"installPath": str(root)}]}})
    assert local_settings.conflict(vault, SERVER, "m") is None  # a plugin needs no manifest
    _write_settings(root / ".claude-plugin" / "plugin.json", "{not json")
    assert "plugin.json can't be read" in (local_settings.conflict(vault, SERVER, "m") or "")


@pytest.mark.parametrize(
    ("version", "ok"), [("2.1.256", False), ("2.1.257 (Claude Code)", True), ("3.0.0", True), ("dev", False)]
)
def test_a_claude_that_cant_hold_its_subagents_is_refused(
    proven: None, vault: Path, server: str, monkeypatch: pytest.MonkeyPatch, version: str, ok: bool
) -> None:
    _ready(vault, server)
    monkeypatch.setattr(ClaudeCode, "version", lambda self, binary: version)
    r = _check(vault, ClaudeCodeLocal())
    assert r is None if ok else r is not None and r.code == "version_unverified" and "2.1.257" in r.reason


def test_a_claude_model_never_reaches_the_launch(vault: Path) -> None:
    _consent(vault, HERE)
    with pytest.raises(ConfigError, match="Claude model"):
        ClaudeCodeLocal().headless_argv(_req(vault, model="opus"))


def test_live_run_can_tell_a_local_run() -> None:
    from scout.kb import live_run

    words = ClaudeCodeLocal().process_markers().argv_words
    assert (words, None) in live_run.marker_sets() and "--max-budget-usd" not in words


# -- the environment exec hands the session ----------------------------------------------------------------------

_RUNNER_ENV = {
    "PATH": "/usr/bin:/bin",
    "HOME": "/Users/alex",
    "SCOUT_MODE": "dreaming",
    "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-fake",
    "CLAUDE_CODE_USE_BEDROCK": "1",
    "CLAUDE_PLUGIN_ROOT": "/opt/scout/plugin",
    "CLAUDE_CONFIG_DIR": "/Users/alex/.claude",
    "ANTHROPIC_API_KEY": "sk-ant-fake",
    "ANTHROPIC_AUTH_TOKEN": "fake-token",
    "ANTHROPIC_BASE_URL": "https://api.example.com",
    "ANTHROPIC_MODEL": "opus",
    "CLAUDE_CODE_SUBAGENT_MODEL": "big:120b-cloud",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "big:120b-cloud",
    "CLAUDE_CODE_NEXT_MODEL": "big:120b-cloud",
    "GH_TOKEN": "ghp_fake",
}


def test_the_session_gets_the_names_it_needs_and_no_credential(vault: Path) -> None:
    _consent(vault, HERE)
    _configure(vault, context_tokens=65536)
    adapter = ClaudeCodeLocal()
    env = rt_exec.launch_env(adapter, adapter.headless_argv(_req(vault)), _RUNNER_ENV)
    assert "CLAUDE_CODE_OAUTH_TOKEN" not in env and "ANTHROPIC_AUTH_TOKEN" not in env
    assert env["ANTHROPIC_API_KEY"] == local_endpoint.LOCAL_KEY
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:9931"  # the runner's endpoint never wins
    assert env["CLAUDE_CODE_USE_BEDROCK"] == "0"
    # Its settings and sessions folder, and Scout's own names. Not a name Scout doesn't know, nor a token.
    assert env["CLAUDE_CONFIG_DIR"] == "/Users/alex/.claude" and env["SCOUT_MODE"] == "dreaming"
    assert not {"GH_TOKEN", "CLAUDE_PLUGIN_ROOT", "CLAUDE_CODE_NEXT_MODEL"} & env.keys()
    assert rt_exec.is_local(adapter) and not rt_exec.is_anthropic(adapter)


@pytest.mark.parametrize(
    "bad",
    [
        {"ANTHROPIC_BASE_URL": "https://api.example.com"},
        {"ANTHROPIC_BASE_URL": "http://10.0.0.5:9931"},
        {"ANTHROPIC_BASE_URL": ""},
        {"ANTHROPIC_API_KEY": "sk-ant-a-real-looking-key"},
        {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-back"},
        {"ANTHROPIC_AUTH_TOKEN": "back"},
        {"CLAUDE_CODE_SUBAGENT_MODEL": "big:120b-cloud"},
        {"ANTHROPIC_DEFAULT_OPUS_MODEL": ""},
        {"CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "0"},
        {"CLAUDE_CODE_NEXT_MODEL": "big:120b-cloud"},
        {"ANTHROPIC_NEXT_BASE_URL": "https://api.example.com"},
    ],
)
def test_exec_refuses_a_local_environment_that_could_leave_the_machine(vault: Path, bad: dict[str, str]) -> None:
    """Whatever a local adapter's Launch.env says, exec's own check decides (as it does for the Claude token)."""
    _consent(vault, HERE)
    adapter = ClaudeCodeLocal()
    good = adapter.headless_argv(_req(vault))
    launch = Launch(argv=good.argv, env={**good.env, **bad})
    with pytest.raises(ConfigError, match="isn't held to this machine"):
        rt_exec.launch_env(adapter, launch, _RUNNER_ENV)


def test_an_adapter_calling_itself_local_isnt_trusted(tmp_path: Path) -> None:
    """Only a registered local id gets a Claude Code session's names; another adapter gets the plain allowlist."""
    dummy = DummyRuntime("d", provider="local", launch_env_add={"ANTHROPIC_BASE_URL": "http://127.0.0.1:1"})
    req = RunRequest(tmp_path, "m", "r", "p", "dm-x", None, "autonomous", Path("/bin/true"))
    env = rt_exec.launch_env(dummy, dummy.headless_argv(req), _RUNNER_ENV)
    assert not rt_exec.is_local(dummy)
    assert "GH_TOKEN" not in env and not [k for k in env if k.startswith(("CLAUDE_", "ANTHROPIC_"))]


# -- the refusal rule --------------------------------------------------------------------------------------------


def _check(vault: Path, runtime: object, **kw: object) -> rt_check.Refusal | None:
    args: dict[str, object] = {"reader": "autonomous", "mode": "research", "interactive": False}
    args.update(kw)
    return rt_check.check(vault, runtime, **args)  # type: ignore[arg-type]


def test_a_run_needs_the_owners_consent_first(proven: None, vault: Path, server: str) -> None:
    _configure(vault, endpoint=server, model="inkling-2-mini")
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "provider_not_consented" and "consent-provider local --endpoint" in r.reason


def test_a_consent_that_names_no_server_consents_to_nothing(proven: None, vault: Path, server: str) -> None:
    record = {"schema": 1, "vaults": {str(vault.resolve()): {"providers": {"local": {"consented_at": "2026-12-12"}}}}}
    consent.record_path().parent.mkdir(parents=True)
    consent.record_path().write_text(json.dumps(record), encoding="utf-8")
    _configure(vault, endpoint=server, model="inkling-2-mini")
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "provider_not_consented"


@pytest.mark.parametrize("where", ["config endpoint", "config model", "slot", "environment"])
def test_a_run_pointed_elsewhere_is_skipped_not_switched(
    proven: None, vault: Path, server: str, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """Every place a run could write, or an environment could name, another server or model."""
    from scout.agent_runtimes import resolve

    _consent(vault, server)
    assert _check(vault, ClaudeCodeLocal()) is None  # the record alone is enough
    if where == "config endpoint":
        _configure(vault, endpoint="http://127.0.0.1:1")
    elif where == "config model":
        _configure(vault, model="qwen3:30b")
    elif where == "slot":
        monkeypatch.setattr(resolve.models, "slot_models", lambda data_dir: {"research": "qwen3:30b"})
    else:
        monkeypatch.setenv("SCOUT_MODEL", "qwen3:30b")
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "local_target_changed" and "you consented to" in r.reason
    assert r.exit_code == rt_check.EXIT_REFUSE and r.code in rt_check.REFUSAL_CODES


def test_consenting_to_another_model_moves_the_run(proven: None, vault: Path, server: str) -> None:
    _consent(vault, server, "qwen3:30b")
    _configure(vault, model="inkling-2-mini")
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "local_target_changed"
    _consent(vault, server)
    assert _check(vault, ClaudeCodeLocal()) is None


def test_a_consented_run_with_the_server_up_is_allowed(proven: None, vault: Path, server: str) -> None:
    _configure(vault, endpoint=server, model="inkling-2-mini")
    _consent(vault, server)
    assert _check(vault, ClaudeCodeLocal()) is None


def test_a_scheduled_run_outside_the_sandbox_is_refused(
    proven: None, vault: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#889's rule holds for a local runtime too: it is Claude Code, but on a model Anthropic doesn't serve."""
    _configure(vault, endpoint=server, model="inkling-2-mini")
    _consent(vault, server)
    monkeypatch.delenv("SCOUT_SANDBOX_STATUS")
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "sandbox_not_enforced"
    assert _check(vault, ClaudeCodeLocal(), interactive=True) is None


def test_a_stopped_server_skips_the_run(proven: None, vault: Path, closed_port: str) -> None:
    _configure(vault, endpoint=closed_port, model="inkling-2-mini")
    _consent(vault, closed_port)
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "endpoint_unavailable" and closed_port in r.reason
    assert r.exit_code == rt_check.EXIT_REFUSE and r.code in rt_check.REFUSAL_CODES


def test_wrong_settings_skip_the_run(proven: None, vault: Path, server: str) -> None:
    _consent(vault, server)
    _configure(vault, context_tokens=12)
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "endpoint_unavailable" and "context_tokens" in r.reason


def test_a_server_that_runs_the_model_elsewhere_is_refused(
    proven: None, vault: Path, server: str, answers: Callable[[dict[str, object]], None]
) -> None:
    """A plain name is no proof: here the server passes it on to another host, and says so."""
    row = {"name": "inkling-2-mini:latest", "remote_model": "big", "remote_host": "https://models.example.com:443"}
    answers({"/v1/models": MODELS, "/api/tags": {"models": [row]}})
    _configure(vault, endpoint=server, model="inkling-2-mini")
    _consent(vault, server)
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "model_not_local" and "models.example.com" in r.reason
    assert r.exit_code == rt_check.EXIT_REFUSE and r.code in rt_check.REFUSAL_CODES


def test_exec_checks_the_model_on_its_command_line(proven: None, vault: Path, server: str) -> None:
    """``agent-runtime exec --model`` is what starts, whatever the slot resolves to."""
    _configure(vault, endpoint=server, model="inkling-2-mini")
    _consent(vault, server)
    assert _check(vault, ClaudeCodeLocal(), model="inkling-2-mini") is None
    r = _check(vault, ClaudeCodeLocal(), model="gemma4:cloud")
    assert r is not None and "hosted model" in r.reason


def test_unproven_hooks_still_refuse(vault: Path, server: str, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.agent_runtimes.claude_code import DECLARED_CAPABILITIES

    monkeypatch.setattr(ClaudeCode, "locate", lambda self, hint: Path("/bin/true"))
    monkeypatch.setattr(ClaudeCode, "version", lambda self, binary: "2.1.333")
    monkeypatch.setattr(ClaudeCode, "capabilities", lambda self, vault, binary, version: DECLARED_CAPABILITIES)
    _configure(vault, endpoint=server, model="inkling-2-mini")
    _consent(vault, server)
    r = _check(vault, ClaudeCodeLocal())
    assert r is not None and r.code == "tier_too_low"


def test_another_adapter_saying_local_still_meets_the_local_only_rule(vault: Path) -> None:
    from scout.agent_runtimes.base import TIER_F_REQUIRES

    _consent(vault, HERE)
    dummy = DummyRuntime("d", provider="local", caps=TIER_F_REQUIRES | {C.BUDGET_CAP}, binary=Path("/bin/true"))
    r = _check(vault, dummy)
    assert r is not None and r.code == "local_only_unenforced"


def test_a_run_that_reads_connectors_stays_on_claude_code(
    proven: None, vault: Path, server: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SCOUT_RUN_TYPE", "dreaming")
    _configure(vault, endpoint=server, model="inkling-2-mini")
    _consent(vault, server)
    r = _check(vault, ClaudeCodeLocal(), mode="dreaming")
    assert r is not None and r.code == "mode_needs_connectors"


def test_the_skills_own_session_isnt_checked(vault: Path) -> None:
    assert _check(vault, ClaudeCodeLocal(), interactive=True) is None


# -- the server --------------------------------------------------------------------------------------------------


def test_ping_and_context_window(server: str, closed_port: str) -> None:
    up = local_endpoint.ping(server)
    assert up.up and up.models == ("inkling-2-mini",)
    assert local_endpoint.served_context_tokens(server) == 40960
    down = local_endpoint.ping(closed_port, timeout_s=2)
    assert not down.up and down.models == ()
    assert local_endpoint.served_context_tokens(closed_port, timeout_s=2) is None
    assert not local_endpoint.ping("http://example.com").up  # refused before any request


LOCAL_ROW = {"name": "qwen3:30b", "model": "qwen3:30b", "digest": "sha256:0a", "size": 18_000_000_000}


@pytest.mark.parametrize(
    ("body", "model", "why"),
    [
        ({"/props": PROPS}, "inkling-2-mini", None),  # llama-server: the file it loaded
        ({"/api/tags": {"models": [LOCAL_ROW]}}, "qwen3:30b", None),  # Ollama: a model on this disk
        ({"/api/tags": {"models": [{**LOCAL_ROW, "name": "qwen3:latest"}]}}, "qwen3", None),
        ({"/api/tags": {"models": [{**LOCAL_ROW, "remote_host": "https://h.example.com"}]}}, "qwen3:30b", "h.example"),
        ({"/api/tags": {"models": [{**LOCAL_ROW, "remote_model": "x"}]}}, "qwen3:30b", "another machine"),
        # Can't tell is no: another model's row, a row with no file, a file nobody named, a gateway, nothing at all.
        ({"/api/tags": {"models": [LOCAL_ROW]}}, "qwen3:8b", "doesn't say"),
        ({"/api/tags": {"models": [{"name": "qwen3:30b", "digest": "", "size": ""}]}}, "qwen3:30b", "doesn't say"),
        ({"/api/tags": {"models": ["qwen3:30b", None]}, "/props": {"model_path": " "}}, "qwen3:30b", "doesn't say"),
        ({"/v1/models": {"data": [{"id": "gw", "owned_by": "openai"}]}}, "gw", "doesn't say"),
        ({"/props": [1]}, "m", "doesn't say"),
        ({"/props": PROPS}, "gemma4:cloud", "hosted model"),
    ],
)
def test_the_server_must_say_it_runs_the_model_here(
    server: str,
    answers: Callable[[dict[str, object]], None],
    body: dict[str, object],
    model: str,
    why: str | None,
) -> None:
    answers(body)
    got = local_endpoint.why_not_local(server, model)
    assert got is None if why is None else got is not None and why in got


def test_nowhere_but_loopback_is_asked() -> None:
    assert "plain http on this machine" in (local_endpoint.why_not_local("http://203.0.113.9:1", "m") or "")


def test_a_redirect_is_not_followed(server: str, answers: Callable[[dict[str, object]], None]) -> None:
    """The first request goes to loopback; a redirect could take the next one anywhere."""
    answers({"/v1/models": f"-> {server}/else", "/props": f"-> {server}/else", "/else": {**PROPS, "data": []}})
    status = local_endpoint.ping(server)
    assert not status.up and "302" in status.detail
    assert local_endpoint.served_context_tokens(server) is None
    assert "doesn't say" in (local_endpoint.why_not_local(server, "m") or "")


def test_auth_status_is_whether_the_server_answers(vault: Path, server: str) -> None:
    adapter = ClaudeCodeLocal()
    assert adapter.auth_status(Path("/bin/true")).signed_in is False  # nothing consented to
    _consent(vault, server)
    status = adapter.auth_status(Path("/bin/true"))
    assert status.signed_in is True and status.mode == "local" and status.detail == server


# -- the commands the runners call -------------------------------------------------------------------------------


def _cli(*args: str) -> tuple[int, str]:
    from scout.cli import app

    res = CliRunner().invoke(app, list(args))
    return res.exit_code, res.output


def test_list_names_it_without_a_default_model(vault: Path) -> None:
    code, out = _cli("agent-runtime", "list", "--json")
    rows = {r["id"]: r for r in json.loads(out)}
    assert code == 0 and rows["claude-code-local"]["provider"] == "local"
    assert rows["claude-code-local"]["default_model"] is None and rows["claude-code-local"]["consented"] is False


def test_the_owner_names_the_server_and_the_model(vault: Path) -> None:
    local_ = ("privacy", "consent-provider", "local")
    _configure(vault, endpoint=HERE, model="inkling-2-mini")
    for args, why in (
        ((), "name the server and the model"),  # never taken from scout-config.yaml
        (("--endpoint", HERE), "name the server and the model"),
        (("--endpoint", "http://203.0.113.9:1", "--model", "m"), "plain http on this machine"),
        (("--endpoint", HERE, "--model", "gemma4:cloud"), "hosted model"),
        (("--endpoint", HERE, "--model", "opus"), "Claude model"),
    ):
        code, out = _cli(*local_, *args)
        assert code == 1 and why in out, out
    code, out = _cli("privacy", "consent-provider", "openai", "--endpoint", HERE, "--model", "m")
    assert code == 1 and "openai takes no server or model" in out
    assert not consent.record_path().exists()
    code, out = _cli(*local_, "--endpoint", f"{HERE}/", "--model", "Inkling-2-Mini")
    assert code == 0 and f"consented: local (inkling-2-mini at {HERE})" in out
    code, out = _cli("privacy", "providers")
    assert code == 0 and f"inkling-2-mini at {HERE}" in out
    code, _ = _cli("privacy", "revoke-provider", "local")
    assert code == 0 and consent.local_target(vault) is None


def test_another_server_or_model_is_a_new_consent(vault: Path) -> None:
    from datetime import UTC, datetime

    def at(day: int, model: str) -> str:
        target = consent.LocalTarget(HERE, model)
        return consent.consent(vault, "local", target=target, now=datetime(2026, 12, day, tzinfo=UTC))

    assert at(1, "a") == at(2, "a") == "2026-12-01T00:00:00Z"
    assert at(3, "b") == "2026-12-03T00:00:00Z"
    assert consent.local_target(vault) == consent.LocalTarget(HERE, "b")
    with pytest.raises(ValueError, match="names its server and its model"):
        consent.consent(vault, "local")


def test_model_resolve_gives_the_recorded_model(vault: Path) -> None:
    code, out = _cli("model", "resolve", "--runtime", "claude-code-local")
    assert code == 1 and "consent-provider local" in out
    _consent(vault, HERE)
    code, out = _cli("model", "resolve", "--runtime", "claude-code-local")
    assert code == 0 and out.strip() == "inkling-2-mini"


def test_exec_prints_the_local_argv_and_reports_bad_settings(vault: Path, tmp_path: Path) -> None:
    claude = tmp_path / "bin" / "claude"
    claude.parent.mkdir()
    claude.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    claude.chmod(0o755)
    args = ["agent-runtime", "exec", "--runtime", "claude-code-local", "--bin", str(claude), "--model"]
    tail = ["--max-budget-usd", "5.00", "--name", "scout-x", "-p", PROMPT]
    _consent(vault, HERE)
    _configure(vault, context_tokens=65536)
    code, out = _cli(*args, "inkling-2-mini", *tail, "--print-argv")
    assert code == 0
    argv = json.loads(out)
    assert argv[3] == "--settings" and json.loads(argv[4])["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:9931"
    assert argv[:3] + argv[5:] == [
        str(claude),
        "--permission-mode",
        "auto",
        "--disallowedTools",
        "WebSearch",
        "--model",
        "inkling-2-mini",
        "--name",
        "scout-x",
        "-p",
        PROMPT,
    ]
    _configure(vault, endpoint="http://203.0.113.9:9931")
    code, out = _cli(*args, "inkling-2-mini", *tail, "--print-argv")
    assert code == 3 and "can't start Claude Code (local model)" in out
    # It is Claude Code under another id, so only the claude CLI may be started as it.
    code, out = _cli(*[a if a != str(claude) else "/bin/true" for a in args], "inkling-2-mini", *tail)
    assert code == 3 and "isn't the claude CLI" in out


def test_a_slot_can_name_the_runtime_and_its_model(vault: Path) -> None:
    from scout.agent_runtimes.resolve import resolve_model_for, validate_runtime

    assert validate_runtime("claude-code-local", where="slot 'x'") == "claude-code-local"
    with registered(DummyRuntime("dummy")):  # the registry still takes test runtimes beside the two built in
        assert registry.ids() == ("antigravity", "claude-code", "claude-code-local", "codex", "dummy", "gemini")
    resolved = resolve_model_for(vault, None, "claude-code-local", environ={"SCOUT_MODEL": "qwen3:30b"})
    assert (resolved.model, resolved.source) == ("qwen3:30b", "env")


# -- a failed run ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("line", ["API Error: 401 unauthorized", "You've hit your session limit · resets 6:50pm"])
def test_its_servers_401_or_limit_isnt_claudes(line: str) -> None:
    ours, claudes = (
        registry.get(registry.LOCAL).classify_failure(line, 1),
        registry.get("claude-code").classify_failure(line, 1),
    )
    assert claudes.kind in (FailureKind.AUTH, FailureKind.USAGE_LIMIT)
    assert ours.kind is FailureKind.OTHER and ours.resets_at is None


@pytest.mark.parametrize(
    ("raised", "code"),
    [
        (SettingsConflict("a settings file names another server"), "local_settings_conflict"),
        (TargetChanged("the model changed"), "local_target_changed"),
        (ConfigError("the server stopped"), "endpoint_unavailable"),
    ],
)
def test_a_launch_refused_after_the_check_names_its_code(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raised: ConfigError, code: str
) -> None:
    """The runner records the run as skipped for that reason (scout-lock.sh's scout_session_refused)."""

    def refuse(*_a: object, **_k: object) -> int:
        raise raised

    claude = tmp_path / "claude"
    claude.write_text("#!/bin/sh\n", encoding="utf-8")
    claude.chmod(0o755)
    monkeypatch.setattr(rt_check, "check", lambda *_a, **_k: None)
    monkeypatch.setattr(rt_exec, "run", refuse)
    monkeypatch.setenv("SCOUT_SANDBOX_STATUS", "enforced")
    rc, out = _cli(
        "agent-runtime", "exec", "--runtime", registry.LOCAL, "--bin", str(claude),
        "--model", "inkling-2-mini", "--name", "r", "-p", "hi",
    )  # fmt: skip
    assert rc == 3 and f"[scout:agent-runtime] {code}: {raised}" in out


@pytest.mark.parametrize("timeout_s", [None, 60], ids=["replaces-itself", "stays-the-parent"])
def test_the_start_line_comes_after_the_last_refusal_and_before_the_cli(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], timeout_s: int | None
) -> None:
    """scout_session_refused reads a log with this line as one that had a session."""
    said: list[str] = []

    def start(*_a: object, **_k: object) -> int:
        said.append(capsys.readouterr().err)
        return 3

    monkeypatch.setattr(rt_exec, "exec_launch", start)
    monkeypatch.setattr(rt_exec, "run_with_timeout", start)
    req = dataclasses.replace(_req(vault), timeout_s=timeout_s)
    with pytest.raises(ConfigError):  # nothing consented to: refused, so no line
        rt_exec.run(ClaudeCodeLocal(), req, env=_RUNNER_ENV)
    assert rt_exec.AGENT_START_BANNER not in capsys.readouterr().err and not said
    _ready(vault, SERVER)
    if timeout_s is None:
        with pytest.raises(AssertionError, match="unreachable"):
            rt_exec.run(ClaudeCodeLocal(), req, env={**_RUNNER_ENV, "SCOUT_SESSION_START_TIMEOUT_S": "off"})
    else:
        assert rt_exec.run(ClaudeCodeLocal(), req, env=_RUNNER_ENV) == 3
    assert said == [f"{rt_exec.AGENT_START_BANNER}Claude Code (local model) ===\n"]
