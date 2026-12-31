"""Defence in depth for runner-script generation.

The scheduled runners interpolate values from ``scout-config.yaml`` into shell
code (``CLAUDE_BIN="{{CLAUDE_BIN}}"``, the double-quoted ``PROMPT=``, and the
``--max-budget-usd "{{MAX_BUDGET}}"`` command line). Those values are now in the
sandbox's protected set, so a run cannot write them — but ``_shell_vars`` also
escapes every value so it is literal inside a double-quoted shell string. A
harmless value (apostrophe, ampersand, brackets, spaces) therefore survives an
upgrade untouched, and a hostile one can never break out even if the file
protection is bypassed. Only a control character is refused. The Markdown files get
every value as it is.

The escaping is proved by round-tripping each rendered value back through a real
double-quoted bash assignment: ``X="<rendered>"; printf %s "$X"`` must reproduce
the original string exactly and run nothing else.
"""

from __future__ import annotations

import dataclasses
import re
import subprocess
from pathlib import Path

import pytest

from scout.errors import ConfigError
from scout.scripts import bootstrap
from scout.scripts.bootstrap import BootstrapConfig, _shell_escape, _shell_vars, _template_vars

PLUGIN = Path(__file__).resolve().parents[3]


def _cfg(vault: Path, **inputs: str) -> BootstrapConfig:
    return BootstrapConfig(
        vault=vault,
        plugin_root=vault,
        instance_name="Scout",
        instance_name_lower="scout",
        user_name="Test User",
        user_email="test@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.0.0",
        enabled_connectors=set(),
        connector_inputs=dict(inputs),
        skip_jobs=True,
    )


def _roundtrip(rendered: str, tmp_path: Path) -> str:
    """Drop ``rendered`` inside a double-quoted bash string exactly as the runner
    template does, and return what the shell actually produces. Runs in tmp_path;
    the absence of an EXECUTED file proves no command substitution ran."""
    marker = tmp_path / "EXECUTED"
    script = f'X="{rendered}"; printf %s "$X"'
    out = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
    assert not marker.exists(), "a value broke out of the double quotes and ran a command"
    return out


BENIGN = [
    "Jordan's Scout",  # apostrophe
    "Research & Dev",  # ampersand
    "Scout [beta] (v2)",  # brackets and parentheses
    "a; b | c > d",  # shell operators, inert inside double quotes
    "/Users/j/.local/bin/claude",
    r"C:\Users\scout\claude.exe",  # backslashes
]


@pytest.mark.parametrize("value", BENIGN)
def test_benign_values_survive_unchanged(value, tmp_path):
    # The value renders, and a real shell reproduces it byte for byte.
    assert _roundtrip(_shell_escape("x", value), tmp_path) == value


MALICIOUS = [
    'x"; touch EXECUTED; "',  # close the double quote and run a command
    "x`touch EXECUTED`",  # backtick command substitution
    "x$(touch EXECUTED)",  # $() command substitution
    '"$(touch EXECUTED)"',
]


@pytest.mark.parametrize("value", MALICIOUS)
def test_injection_payloads_are_neutralised(value, tmp_path):
    # The payload still round-trips to its literal self, and nothing executes.
    assert _roundtrip(_shell_escape("x", value), tmp_path) == value


def test_full_template_vars_escape_connector_inputs(tmp_path):
    cfg = _cfg(tmp_path, claude_bin='x"; touch pwned; "', max_budget="5.00")
    object.__setattr__(cfg, "instance_name", "Scout$(touch pwned)")
    vars_ = _shell_vars(cfg)
    # Both dangerous values round-trip to their literal selves through bash.
    assert _roundtrip(vars_["CLAUDE_BIN"], tmp_path) == 'x"; touch pwned; "'
    assert _roundtrip(vars_["INSTANCE_NAME"], tmp_path) == "Scout$(touch pwned)"


def test_control_character_is_refused(tmp_path):
    with pytest.raises(ConfigError):
        _shell_vars(_cfg(tmp_path, claude_bin="x\nrm -rf ~"))


@pytest.mark.parametrize("payload", ["5.00; touch pwned", "$(touch pwned)", "5 --dangerous", "0x5", "٥", "5.0.0", "."])
def test_non_numeric_budget_is_refused(tmp_path, payload):
    # The budget lands on the command line and is not free text — it must be a number.
    with pytest.raises(ConfigError):
        _shell_vars(_cfg(tmp_path, max_budget=payload))


def test_clean_budget_passes(tmp_path):
    assert _shell_vars(_cfg(tmp_path, max_budget="12.50"))["MAX_BUDGET"] == "12.50"


@pytest.mark.parametrize(
    ("raw", "shown"),
    [(50, "50"), (5.0, "5.0"), (".50", ".50"), ("5.", "5."), (" 7 ", "7"), (None, "5.00"), ("", "5.00")],
)
def test_a_budget_as_people_write_it_passes(tmp_path, raw, shown):
    # Unquoted in YAML it is a number, and a key left blank is None: neither may stop an upgrade.
    assert _shell_vars(_cfg(tmp_path, max_budget=raw))["MAX_BUDGET"] == shown


def test_blank_settings_and_values_no_script_uses_never_stop_an_upgrade(tmp_path):
    cfg = _cfg(tmp_path, user_slack_id=None, github_username=None, claude_bin=None, github_repos="a/b\nc/d\n")
    cfg.user_email = cfg.user_name = None
    vars_ = _shell_vars(cfg)
    assert vars_["USER_SLACK_ID"] == vars_["USER_EMAIL"] == vars_["USER_NAME"] == ""
    assert vars_["CLAUDE_BIN"].endswith("claude")


def test_markdown_gets_the_values_as_they_are(tmp_path):
    cfg = _cfg(tmp_path)
    cfg.plugin_root = PLUGIN
    cfg.user_name = 'Alex "Al" $mith'
    assert _template_vars(cfg)["USER_NAME"] == cfg.user_name
    skill = bootstrap._assemble(cfg, "SKILL", custom={})
    assert cfg.user_name in skill and "\\$mith" not in skill


def test_every_generated_script_is_covered_and_keeps_a_hostile_value_literal(tmp_path):
    """The real templates: each variable they use is one :data:`_SHELL_VARS` escapes, and each script parses to
    the same shell with a hostile name as with a plain one."""
    cfg = _cfg(tmp_path)
    cfg.plugin_root = PLUGIN
    hostile = 'S"; touch EXECUTED; $(touch EXECUTED) `touch EXECUTED` \\'
    cfg.instance_name = cfg.instance_name_lower = cfg.user_name = cfg.user_email = hostile
    cfg.connector_inputs["claude_bin"] = hostile
    renders = [r for r in bootstrap.managed_renders(cfg) if r.file.rendered]
    assert {"run-scout.sh", "scripts/claude-with-retry.sh"} <= {r.file.vault_rel for r in renders}
    for r in renders:
        assert set(re.findall(r"\{\{(\w+)\}\}", r.template)) <= bootstrap._SHELL_VARS.keys(), r.file.vault_rel
        done = subprocess.run(["bash", "-n"], input=r.text, text=True, capture_output=True, check=False)
        assert done.returncode == 0, (r.file.vault_rel, done.stderr)
        for line in r.text.splitlines():
            if "touch EXECUTED" in line and not line.lstrip().startswith("#"):
                assert _shell_escape("x", hostile) in line, (r.file.vault_rel, line)


@pytest.mark.parametrize("name", ["Dana's Notes", 'a "b" $HOME `id` } & {c}'])
def test_every_script_parses_for_a_vault_path_with_special_characters(name, tmp_path):
    vault = tmp_path / name
    cfg = dataclasses.replace(_cfg(vault), plugin_root=PLUGIN)
    scripts = [r for r in bootstrap.managed_renders(cfg) if r.file.vault_rel.endswith(".sh")]
    assert len(scripts) > 10
    for r in scripts:
        checked = subprocess.run(["bash", "-n"], input=r.text, capture_output=True, text=True, check=False)
        assert checked.returncode == 0, f"{r.file.vault_rel}: {checked.stderr}"
        # Each line that takes the vault from the render, run on its own.
        for line in re.findall(
            r'^\[ -n "\$\w+" \] \|\| (?:SCOUT_DATA_DIR|SCOUT_DIR|VAULT|BROKER_VAULT)=.*$', r.text, re.M
        ):
            var = line.split(" || ", 1)[1].split("=", 1)[0]
            script = f'{var}=""\n{line}\nprintf %s "${var}"'
            out = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True).stdout
            assert out == str(vault), r.file.vault_rel
