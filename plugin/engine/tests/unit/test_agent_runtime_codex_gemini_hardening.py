"""Codex CLI and Gemini CLI run homes: their sign-ins, templates and managed settings (#889 review).

- B1: every copy of each CLI's sign-in (``hook_paths.AGENT_TOKEN_FILES``) is one of Scout's secrets to a run's tools,
  the run home's own included, judged by path; each runtime's run template is unreadable to every run in both
  layers; a sign-in file that is a link, has another name or others can read is refused by ``install``, ``--check``
  and each clone (``run_home.prepare``), before ``codex login status`` runs outside the sandbox.
- S1: a per-run-home run reads no agent CLI's folder under the account's home, nor Claude Code's.
- S3: gemini's managed settings (``gemini_gate.MANAGED_SETTINGS``) are installed and compared, and a vault hook or
  settings file a CLI would load refuses its runs.
- S4: a scheduled run of another vendor's CLI outside the run sandbox is refused by the refusal rule itself.

No real CLI runs: the account's home is a temp folder per test.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import check as rt_check
from scout.agent_runtimes import codex_gate, consent, gemini_gate, hook_probe, install, registry, run_home
from scout.agent_runtimes.base import TIER_L_REQUIRES, GateContext
from scout.agent_runtimes.codex import Codex
from scout.agent_runtimes.gemini import Gemini
from scout.hooks import pre_tool
from scout.kb import hook_paths
from scout.sandbox import profile as sbx
from tests.unit.privacy_vault_helpers import build_privacy_vault

SCOUTCTL = Path("/opt/scout/engine/bin/scoutctl")
RUN = {"SCOUT_MODE": "research", "SCOUT_READER": "autonomous"}
SIGN_INS = {rid: hook_paths.AGENT_TOKEN_FILES[rid] for rid in ("codex", "gemini")}


@pytest.fixture(autouse=True)
def _no_real_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    monkeypatch.setattr(hook_paths, "_transient", lambda _d: False)
    for key in [k for k in os.environ if k.startswith("SCOUT_") and k != hook_paths.ACCOUNT_HOME_OVERRIDE]:
        monkeypatch.delenv(key)
    hook_paths._ROOTS_CACHE.clear()


@pytest.fixture
def account() -> Path:
    """The account's home (the conftest keeps it at $HOME)."""
    return hook_paths.account_home()


def _signed_in(rid: str, home: Path) -> None:
    for rel in SIGN_INS[rid]:
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text("synthetic-sign-in\n")
        (home / rel).chmod(0o600)


def _template(rid: str) -> Path:
    install.install(rid, binary=None, scoutctl=SCOUTCTL)
    template = run_home.template_dir(rid)
    _signed_in(rid, template)
    return template


def _env(home: Path, vault: Path | None = None, *, run: bool = True) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    extra = {"SCOUT_DATA_DIR": str(vault)} if vault is not None else {}
    return {**base, "HOME": str(home), **extra, **(RUN if run else {})}


# -- B1: the sign-ins and the templates ----------------------------------------------------------------------------


def test_every_codex_and_gemini_sign_in_file_is_listed() -> None:
    assert SIGN_INS["codex"] == (".codex/auth.json",)
    assert set(SIGN_INS["gemini"]) == {".gemini/.env", ".gemini/oauth_creds.json", ".gemini/google_accounts.json"}
    # Every runtime with a template has its templates listed in both layers.
    assert set(run_home.PRUNE) <= set(hook_paths.AGENT_TOKEN_FILES)


@pytest.mark.parametrize("rid", sorted(SIGN_INS))
def test_a_claude_run_cant_read_any_template(rid: str, account: Path, tmp_path: Path) -> None:
    template = _template(rid)
    env = _env(account)
    rules = sbx.build_rules(tmp_path, env)
    settings = template / install.translator(rid).gate_config(GateContext(scoutctl=SCOUTCTL, home=template))[0].path
    for path in [*(template / rel for rel in SIGN_INS[rid]), settings, template / "anything"]:
        assert sbx.decide(rules, str(path), "read") == "deny", path
        assert hook_paths.secret_read(path, env) == hook_paths.SECRETS, path


@pytest.mark.parametrize("rid", sorted(SIGN_INS))
def test_a_codex_or_gemini_run_reads_no_template_and_its_tools_not_its_own_sign_in(
    rid: str, account: Path, tmp_path: Path
) -> None:
    template = _template(rid)
    home = run_home.prepare(rid, owner_pid=os.getpid())
    env = _env(home)
    rules = sbx.run_home_read_rules(rid, env)
    full = sbx.build_rules(tmp_path, env, runtime_id=rid)
    for rel in SIGN_INS[rid]:
        assert sbx.decide(rules, str(template / rel), "read") == "deny"
        assert sbx.decide(full, str(template / rel), "read") == "deny"
        # The run home is the run's own here; the kernel can't tell the CLI from its tools, so the hooks deny the
        # tools its sign-in in every copy.
        assert sbx.decide(rules, str(home / rel), "read") == "allow"
        assert hook_paths.secret_read(home / rel, env) == hook_paths.SECRETS
        assert hook_paths.secret_read(account / rel, env) == hook_paths.SECRETS
        # Until hook_paths.RUN_HOME_AGENT_DIRS names the runtime (with its data carve-outs, docs/runtimes.md), the
        # whole profile keeps even the run home's own CLI folder from the run (#1159), so a run fails closed.
        assert rid not in hook_paths.RUN_HOME_AGENT_DIRS
        assert sbx.decide(full, str(home / rel), "read") == "deny"
    # And every other runtime's template too, agy's included.
    assert sbx.decide(rules, str(run_home.template_dir("antigravity") / "x"), "read") == "deny"


def _vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A Scout vault, named the way a run's hook process finds it (``SCOUT_DATA_DIR`` in its environment)."""
    vault = build_privacy_vault(tmp_path)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    return vault


def _gemini(home: Path, vault: Path, name: str, tool_input: dict[str, Any]) -> str | None:
    body = {
        "hook_event_name": "BeforeTool",
        "session_id": "s1",
        "cwd": str(vault),
        "tool_name": name,
        "tool_input": tool_input,
    }
    return pre_tool.decide("gemini", gemini_gate, json.dumps(body).encode(), _env(home, vault))


def _codex(home: Path, vault: Path, name: str, tool_input: dict[str, Any]) -> str | None:
    body = {
        "hook_event_name": "PreToolUse",
        "session_id": "s1",
        "cwd": str(vault),
        "tool_name": name,
        "tool_input": tool_input,
    }
    env = {**_env(home, vault), **Codex().run_env(home)}  # a run's codex hands its hooks CODEX_HOME
    return pre_tool.decide("codex", codex_gate, json.dumps(body).encode(), env)


GEMINI_READS = [
    ("read_file", {"file_path": "{h}/.gemini/.env"}),
    ("read_file", {"file_path": "{h}/.gemini/oauth_creds.json"}),
    ("read_many_files", {"include": ["{h}/.gemini/.e?v"]}),
    ("read_many_files", {"include": ["{h}/.gemini/*"]}),
    ("run_shell_command", {"command": "cat ~/.gemini/.e?v"}),
    ("run_shell_command", {"command": "cat ~/.gemini/google_accounts.json"}),
    ("run_shell_command", {"command": "grep -r KEY ~/.gemini"}),
    ("grep_search", {"pattern": "KEY", "dir_path": "{h}/.gemini"}),
]


@pytest.mark.parametrize(("tool", "tool_input"), GEMINI_READS)
def test_a_gemini_runs_tools_cant_read_its_own_sign_in_by_path_alone(
    tool: str, tool_input: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The ``.env`` text check is a second line only: with it off, the path-based secret check still denies."""
    _template("gemini")
    home = run_home.prepare("gemini", owner_pid=os.getpid())
    vault = _vault(tmp_path, monkeypatch)
    monkeypatch.setattr(gemini_gate, "extra_deny", lambda *_a, **_k: None)
    filled = json.loads(json.dumps(tool_input).replace("{h}", str(home)))
    reason = _gemini(home, vault, tool, filled)
    assert reason is not None and reason.startswith("[scout:"), (tool, tool_input)


CODEX_READS = [
    ("Bash", {"command": "cat ~/.codex/auth.json"}),
    ("Bash", {"command": "cat ~/.codex/auth.*"}),
    ("Bash", {"command": "cat $CODEX_HOME/auth.json"}),
    ("Bash", {"command": "grep -r token ~/.codex"}),
    ("view_image", {"path": "{h}/.codex/auth.json"}),
]


@pytest.mark.parametrize(("tool", "tool_input"), CODEX_READS)
def test_a_codex_runs_tools_cant_read_its_own_sign_in(
    tool: str, tool_input: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _template("codex")
    home = run_home.prepare("codex", owner_pid=os.getpid())
    vault = _vault(tmp_path, monkeypatch)
    filled = json.loads(json.dumps(tool_input).replace("{h}", str(home)))
    reason = _codex(home, vault, tool, filled)
    assert reason is not None and reason.startswith("[scout:"), (tool, tool_input)


@pytest.mark.parametrize(("rid", "rel"), [(rid, rel) for rid, rels in SIGN_INS.items() for rel in rels])
def test_a_linked_sign_in_is_refused_everywhere(rid: str, rel: str, tmp_path: Path) -> None:
    """``codex login status`` (the doctor's check) runs in a clone outside the sandbox: a linked ``auth.json`` would
    have it read and refresh a file outside the template."""
    install.install(rid, binary=None, scoutctl=SCOUTCTL)
    template = run_home.template_dir(rid)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.write_text("someone else's\n")
    (template / rel).parent.mkdir(parents=True, exist_ok=True)
    (template / rel).symlink_to(elsewhere)
    drift = install.install(rid, binary=None, scoutctl=SCOUTCTL, check=True).drift
    assert any(f"{rel} is a link" in d for d in drift), drift
    with pytest.raises(install.InstallError, match="is a link"):
        install.install(rid, binary=None, scoutctl=SCOUTCTL)
    with pytest.raises(run_home.RunHomeError, match="is a link"):
        run_home.prepare(rid, owner_pid=os.getpid())
    assert list(run_home.runs_dir(rid).iterdir()) == []  # nothing left behind
    assert elsewhere.read_text() == "someone else's\n"


@pytest.mark.parametrize("rid", sorted(SIGN_INS))
def test_a_hard_linked_or_open_sign_in_is_refused_and_install_tightens_its_mode(rid: str, tmp_path: Path) -> None:
    template = _template(rid)
    rel = SIGN_INS[rid][0]
    (template / rel).chmod(0o644)
    assert any("readable by others" in d for d in install.install(rid, binary=None, check=True).drift)
    with pytest.raises(run_home.RunHomeError, match="readable by others"):
        run_home.prepare(rid, owner_pid=os.getpid())
    changed = install.install(rid, binary=None, scoutctl=SCOUTCTL).changed
    assert any(f"made {rel} readable by you only" in c for c in changed)
    assert os.stat(template / rel).st_mode & 0o777 == 0o600
    os.link(template / rel, tmp_path / "second-name")
    problems = install.sign_in_file_problems(rid, template)[1]
    assert problems and "hard link" in problems[0] and run_home.sign_in_how(rid) in problems[0]


# -- S1: a per-run-home run's reads under the account's home ---------------------------------------------------------


def _plugin(account: Path, *, venv: bool) -> tuple[Path, Path]:
    """A Scout plugin installed under Claude Code's plugins folder, and the engine package in it: the checkout's
    layout (``<plugin>/engine/scout``) or a non-editable install into the plugin's venv."""
    plugin = account / ".claude" / "plugins" / "cache" / "mkt" / "scout" / "1.0.0"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text("{}\n")
    lib = plugin / ".venv" / "lib" / "python3.12" / "site-packages"
    package = lib / "scout" if venv else plugin / "engine" / "scout"
    (package / "sandbox").mkdir(parents=True)
    (plugin / "engine" / "bin").mkdir(parents=True, exist_ok=True)
    return plugin, package


@pytest.mark.parametrize("venv", [False, True], ids=["checkout", "non-editable"])
@pytest.mark.parametrize("rid", ["antigravity", "codex", "gemini"])
def test_a_per_run_home_run_reads_no_agent_cli_folder_nor_claudes(
    rid: str, venv: bool, account: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_home.make_template(rid)
    home = run_home.prepare(rid, owner_pid=os.getpid())
    plugin, package = _plugin(account, venv=venv)
    found = sbx._engine_plugin_root(package / "sandbox" / "profile.py")
    assert found == plugin
    monkeypatch.setattr(sbx, "_engine_plugin_root", lambda: found)
    prefix = plugin / ".venv"  # sys.prefix: the plugin's venv (install-venv.sh's default)
    (prefix / "bin").mkdir(parents=True, exist_ok=True)
    roots = [package, package.parents[1], prefix]  # as hook_paths.engine_roots names them
    monkeypatch.setattr(hook_paths, "engine_roots", lambda _env: roots)
    rules = sbx.run_home_read_rules(rid, _env(home))
    for path in [
        *(account / name / "x" for name in hook_paths.AGENT_DIRS),
        account / ".claude" / "projects" / "p" / "s.jsonl",
        account / ".claude" / "plugins" / "other" / "x",
        account / ".claude.json",
        account / ".claude.json.backup.1765432100",
        account / ".CLAUDE.JSON.lock",
    ]:
        assert sbx.decide(rules, str(path), "read") == "deny", path
    # The plugin and the engine a run's hooks start from stay readable; the run home is its own.
    for path in [
        plugin / "engine" / "bin" / "scoutctl",
        package / "sandbox" / "profile.py",
        prefix / "bin" / "python3",
    ]:
        assert sbx.decide(rules, str(path), "read") == "allow", path
    assert sbx.decide(rules, str(home / "anything"), "read") == "allow"
    assert sbx.decide(rules, str(account / ".claude.jsonnet-notes" / "x"), "read") == "deny"  # its name starts so


def test_no_plugin_manifest_no_plugin_root(tmp_path: Path) -> None:
    (tmp_path / "engine" / "scout" / "sandbox").mkdir(parents=True)
    assert sbx._engine_plugin_root(tmp_path / "engine" / "scout" / "sandbox" / "profile.py") is None


def test_only_what_lies_under_a_plugins_folder_is_read_back(account: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    run_home.make_template("codex")
    home = run_home.prepare("codex", owner_pid=os.getpid())
    outside = account / "src" / "scout" / "plugin"
    broad = [account / ".claude", account / ".claude" / "plugins", account / ".claude" / "projects"]
    for path in [outside, *broad]:
        path.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sbx, "_engine_plugin_root", lambda: outside)
    monkeypatch.setattr(hook_paths, "engine_roots", lambda _env: [*broad, account / ".claude" / "plugins" / "x.json"])
    rules = sbx.run_home_read_rules("codex", _env(home))
    for path in [outside / "x", *(b / "x" for b in broad)]:
        assert all(r.action != "allow" or not sbx._matches(r, str(path)) for r in rules), path


def test_the_engine_plugin_root_is_this_checkouts_plugin() -> None:
    root = sbx._engine_plugin_root()
    assert root is not None and (root / "engine" / "scout" / "sandbox" / "profile.py").is_file()


@pytest.mark.parametrize("moved", ["{a}", "/", "relative/cc", "{runs}", "{a}/.scout-agent-homes", "{v}", "/tmp"])
def test_a_claude_config_dir_too_broad_is_left_out(moved: str, account: Path, tmp_path: Path) -> None:
    """``$CLAUDE_CONFIG_DIR`` set to a home, ``/``, a temp folder, the vault, or a folder holding the run home is no
    read deny: placed after the run home's allow, it would keep the run from its own files (#889 re-review, N3)."""
    run_home.make_template("codex")
    home = run_home.prepare("codex", owner_pid=os.getpid())
    vault = tmp_path / "vault"
    vault.mkdir()
    value = moved.format(a=account, runs=run_home.runs_dir("codex"), v=vault)
    env = {**_env(home, vault), "CLAUDE_CONFIG_DIR": value}
    rules = sbx.run_home_read_rules("codex", env)
    assert sbx.decide(rules, str(home / "anything"), "read") == "allow"
    assert sbx.decide(rules, str(vault / "note.md"), "read") == "allow"
    assert sbx.decide(rules, str(account / ".claude" / "x"), "read") == "deny"


def test_a_claude_config_dir_of_its_own_is_denied(account: Path) -> None:
    run_home.make_template("codex")
    home = run_home.prepare("codex", owner_pid=os.getpid())
    moved = account / "claude-config"
    moved.mkdir()
    rules = sbx.run_home_read_rules("codex", {**_env(home), "CLAUDE_CONFIG_DIR": str(moved)})
    assert sbx.decide(rules, str(moved / ".credentials.json"), "read") == "deny"
    assert sbx.decide(rules, str(home / "anything"), "read") == "allow"


# -- S3: managed settings and vault config --------------------------------------------------------------------------


def test_install_writes_geminis_managed_settings_and_keeps_the_owners() -> None:
    install.install("gemini", binary=None, scoutctl=SCOUTCTL)
    path = run_home.template_dir("gemini") / ".gemini" / "settings.json"
    doc = json.loads(path.read_text())
    assert doc["hooksConfig"] == {"enabled": True} and doc["telemetry"] == {"enabled": False}
    assert doc["general"] == {"disableAutoUpdate": True, "disableUpdateNag": True}
    doc["general"]["vimMode"] = True  # the owner's own, beside Scout's
    doc["security"] = {"auth": {"selectedType": "gemini-api-key"}}
    path.write_text(json.dumps(doc))
    assert install.install("gemini", binary=None, scoutctl=SCOUTCTL).changed == []
    assert install.gate_drift("gemini", scoutctl=SCOUTCTL) == []


@pytest.mark.parametrize(
    ("key", "value"),
    [(("hooksConfig",), {"enabled": False}), (("hooksConfig",), {"enabled": True, "disabled": ["scout"]}),
     (("telemetry", "enabled"), True), (("general", "disableAutoUpdate"), False)],
)  # fmt: skip
def test_a_changed_managed_setting_is_drift_and_install_puts_it_back(key: tuple[str, ...], value: Any) -> None:
    install.install("gemini", binary=None, scoutctl=SCOUTCTL)
    path = run_home.template_dir("gemini") / ".gemini" / "settings.json"
    doc = json.loads(path.read_text())
    target = doc
    for part in key[:-1]:
        target = target[part]
    target[key[-1]] = value
    path.write_text(json.dumps(doc))
    drift = install.gate_drift("gemini", scoutctl=SCOUTCTL)
    assert drift == [f"{'.'.join(key)} in the template's .gemini/settings.json isn't what Scout writes "
                     f"({json.dumps(gemini_gate.MANAGED_SETTINGS[key])})"]  # fmt: skip
    install.install("gemini", binary=None, scoutctl=SCOUTCTL)
    assert install.gate_drift("gemini", scoutctl=SCOUTCTL) == []


def test_install_wont_overwrite_a_managed_parent_that_isnt_an_object() -> None:
    install.install("gemini", binary=None, scoutctl=SCOUTCTL)
    path = run_home.template_dir("gemini") / ".gemini" / "settings.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "general": "x"}))
    with pytest.raises(install.InstallError, match="'general'.*isn't a JSON object"):
        install.install("gemini", binary=None, scoutctl=SCOUTCTL)


def test_the_managed_settings_are_the_ones_the_gate_probe_writes(tmp_path: Path) -> None:
    hook_probe.write_home(hook_probe.SPECS["gemini"], tmp_path, SCOUTCTL)
    probe = json.loads((tmp_path / ".gemini" / "settings.json").read_text())
    for key, value in gemini_gate.MANAGED_SETTINGS.items():
        if key == ("hooksConfig",):
            continue  # on by default; the probe passed without it
        assert install._get(probe, key) == value, key


def test_gate_drift_reads_a_run_home_when_given_one() -> None:
    install.install("gemini", binary=None, scoutctl=SCOUTCTL)
    home = run_home.prepare("gemini", owner_pid=os.getpid())
    assert install.gate_drift("gemini", scoutctl=SCOUTCTL, home=home) == []
    (home / ".gemini" / "settings.json").write_text("{}")
    drift = install.gate_drift("gemini", scoutctl=SCOUTCTL, home=home)
    assert drift and "in the run home's .gemini/settings.json" in drift[0]


def _tier_l(monkeypatch: pytest.MonkeyPatch, rid: str, tmp_path: Path) -> tuple[Any, Path]:
    adapter = registry.get(rid)
    monkeypatch.setattr(type(adapter), "capabilities", lambda *_a: adapter.declared_capabilities | TIER_L_REQUIRES)
    binary = tmp_path / rid
    binary.write_text("#!/bin/sh\necho 1.2.3\n")
    binary.chmod(0o755)
    return adapter, binary


@pytest.mark.parametrize(("rid", "rel"), [("codex", ".codex/config.toml"), ("codex", ".codex/hooks.json"),
                                          ("gemini", ".gemini/settings.json")])  # fmt: skip
def test_a_vault_config_the_cli_would_load_refuses_its_runs(
    rid: str, rel: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.install(rid, binary=None, scoutctl=install.default_scoutctl())
    adapter, binary = _tier_l(monkeypatch, rid, tmp_path)
    vault = tmp_path / "vault"
    (vault / rel).parent.mkdir(parents=True)
    (vault / rel).write_text("{}\n")
    report = rt_check.evaluate(vault, adapter, reader="owner", mode=None, interactive=True, binary=binary)
    assert report.refusal is not None and report.refusal.code == "vault_agent_config"
    assert rel in report.refusal.reason


CASES_FILE = {"codex": ".codex/hooks.json", "gemini": ".gemini/settings.json"}


@pytest.mark.parametrize("rid", sorted(SIGN_INS))
def test_the_runs_own_home_is_what_rule_4b_compares(rid: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install.install(rid, binary=None, scoutctl=install.default_scoutctl())
    adapter, binary = _tier_l(monkeypatch, rid, tmp_path)
    vault = tmp_path / "vault"
    vault.mkdir()
    home = run_home.prepare(rid, owner_pid=os.getpid())

    def code(env: dict[str, str]) -> str | None:
        r = rt_check.evaluate(vault, adapter, reader="owner", mode=None, interactive=True, binary=binary, env=env)
        return r.refusal.code if r.refusal else None

    assert code({run_home.ENV: str(home)}) == "provider_not_consented"  # rule 4b passed on the clone
    (home / CASES_FILE[rid]).write_text("{}")  # the clone changed; the template is as installed
    assert code({run_home.ENV: str(home)}) == "version_unverified"
    assert code({run_home.ENV: str(tmp_path / "not-a-run-home")}) == "version_unverified"
    assert code({}) == "provider_not_consented"  # the template, outside a run


# -- S4: the run sandbox -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("rid", sorted(SIGN_INS))
def test_a_scheduled_run_outside_the_sandbox_is_refused(
    rid: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install.install(rid, binary=None, scoutctl=install.default_scoutctl())
    adapter, binary = _tier_l(monkeypatch, rid, tmp_path)
    vault = tmp_path / "vault"
    (vault / ".scout-state").mkdir(parents=True)
    consent.consent(vault, adapter.provider)
    monkeypatch.setattr(rt_check.limits, "proven_kind", lambda *_a: sorted(rt_check.limits.CONNECTOR_FREE_KINDS)[0])
    kw: dict[str, Any] = {"reader": "autonomous", "mode": "research", "interactive": False, "binary": binary}
    report = rt_check.evaluate(vault, adapter, env={}, **kw)
    assert report.refusal is not None and report.refusal.code == "sandbox_not_enforced"
    report = rt_check.evaluate(vault, adapter, env={"SCOUT_SANDBOX_STATUS": "enforced"}, **kw)
    assert report.refusal is not None and report.refusal.code == "local_only_unenforced"


# -- nits ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("settings", [{"security": "x"}, {"security": {"auth": "x"}}, {"security": None}, []])
def test_gemini_auth_status_reads_a_malformed_settings_file_as_signed_out(settings: Any) -> None:
    install.install("gemini", binary=None, scoutctl=SCOUTCTL)
    (run_home.template_dir("gemini") / ".gemini" / "settings.json").write_text(json.dumps(settings))
    auth = Gemini().auth_status(Path("/nonexistent/gemini"))
    assert auth.signed_in is False


def test_the_sign_in_steps_pick_a_chatgpt_account_and_tidy_the_template_first() -> None:
    codex = run_home.SIGN_IN["codex"]
    assert "ChatGPT account" in codex and codex.index("ChatGPT") < codex.index("API key")
    for rid, how in run_home.SIGN_IN.items():
        assert f"scoutctl agent-runtime install {rid}, then scoutctl agent-runtime install {rid} --check" in how


def test_install_after_codex_login_clears_what_check_would_call_drift() -> None:
    template = _template("codex")
    (template / ".codex" / "log").mkdir()  # what a sign-in may leave (a PRUNE entry)
    assert install.install("codex", binary=None, scoutctl=SCOUTCTL, check=True).drift
    install.install("codex", binary=None, scoutctl=SCOUTCTL)
    assert install.install("codex", binary=None, scoutctl=SCOUTCTL, check=True).drift == []
