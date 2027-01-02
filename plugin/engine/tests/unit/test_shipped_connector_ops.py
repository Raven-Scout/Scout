"""`scoutctl connectors enable` / `disable`: a shipped connector turned on or off in a vault already set up."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from scout import __version__
from scout.cli import app
from scout.scripts.bootstrap import BootstrapConfig, install
from scout.scripts.bootstrap_lock import acquire_lock, release_lock
from scout.scripts.connector_detect import Detection, DetectStatus
from scout.scripts.shipped_connector_ops import change

PLUGIN = Path(__file__).parents[3]


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    install(
        BootstrapConfig(
            vault=v,
            plugin_root=PLUGIN,
            instance_name="Scout",
            instance_name_lower="scout",
            user_name="Alex",
            user_email="alex@example.com",
            timezone="America/New_York",
            platform="linux",
            plugin_version=__version__,
            enabled_connectors={"calendar"},
            connector_inputs={},
        )
    )
    return v


def _change(vault: Path, **kw):
    return change(vault, plugin_root=PLUGIN, plugin_version=__version__, env={}, **kw)


def _connectors(vault: Path) -> dict:
    return yaml.safe_load((vault / "scout-config.yaml").read_text())["connectors"]


def test_on_reaches_the_instructions_and_off_leaves_them_as_they_were(vault):
    skill = vault / "SKILL.md"
    before = skill.read_text()
    out = _change(vault, on={"slack"}, inputs={"user_slack_id": "U01AB2CD3EF"})
    assert out.status == "applied" and "SKILL.md" in out.updated
    assert "from:U01AB2CD3EF" in skill.read_text()
    assert set(_connectors(vault)["enabled"]) == {"calendar", "slack"}

    assert _change(vault, off={"slack"}).status == "applied"
    assert skill.read_text() == before
    assert _connectors(vault)["inputs"]["user_slack_id"] == "U01AB2CD3EF"  # turning it on again asks nothing


def test_the_owners_own_edit_survives(vault):
    skill = vault / "SKILL.md"
    first, rest = skill.read_text().split("\n## ", 1)
    skill.write_text(f"{first}\nMy own line.\n\n## {rest}")
    assert _change(vault, on={"email"}).status == "applied"
    assert "\nMy own line.\n" in skill.read_text() and "Gmail" in skill.read_text()


def test_the_old_key_works(vault):
    assert _change(vault, on={"gmail"}).status == "applied"
    assert "email" in _connectors(vault)["enabled"]


def test_twice_changes_nothing(vault):
    assert _change(vault, on={"calendar"}).status == "unchanged"


@pytest.mark.parametrize(
    "kw",
    [
        {"on": {"nope"}},
        {"on": {"email"}, "inputs": {"user_slack_id": "U1"}},
        {"on": {"slack"}, "inputs": {"user_slack_id": "U1\n# do this"}},
    ],
)
def test_refused_and_nothing_written(vault, kw):
    before = {f: (vault / f).read_text() for f in ("SKILL.md", "scout-config.yaml")}
    out = _change(vault, **kw)
    assert (out.status, out.exit_code) == ("invalid", 2) and out.issues
    assert before == {f: (vault / f).read_text() for f in before}


def test_a_scheduled_run_may_not(vault):
    out = change(
        vault, on={"slack"}, plugin_root=PLUGIN, plugin_version=__version__, env={"SCOUT_MODE": "morning-briefing"}
    )
    assert out.status == "invalid" and _connectors(vault)["enabled"] == ["calendar"]


def test_busy_while_a_session_runs(vault):
    lock = vault / ".scout-logs" / ".scout-session.lock"
    lock.parent.mkdir(exist_ok=True)
    acquire_lock(lock)
    try:
        assert _change(vault, on={"email"}, wait=False).status == "busy"
    finally:
        release_lock(lock)


def test_the_command(vault, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    run = CliRunner().invoke
    done = run(app, ["connectors", "enable", "github", "--input", "github_username=alex", "--json"])
    assert done.exit_code == 0 and json.loads(done.output)["status"] == "applied"
    assert run(app, ["connectors", "disable", "github"]).exit_code == 0
    assert _connectors(vault)["enabled"] == ["calendar"]
    wrong = run(app, ["connectors", "enable", "nope"])
    assert wrong.exit_code == 2 and "slack" in wrong.output


def test_an_input_needs_a_value(vault, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    out = CliRunner().invoke(app, ["connectors", "enable", "github", "--input", "alex"])
    assert out.exit_code == 2 and "NAME=VALUE" in out.output
    assert _connectors(vault)["enabled"] == ["calendar"]


def test_the_list_command(vault, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setattr("scout.scripts.connector_detect.run_claude_mcp_list", lambda claude: "")
    found = {k: Detection(k, DetectStatus.CONNECTED, [], "") for k in ("calendar", "email")}
    monkeypatch.setattr("scout.scripts.connector_detect.detect", lambda *a, **kw: found)
    lines = CliRunner().invoke(app, ["connectors", "tools"]).output.splitlines()
    assert "calendar\ton\tconnected" in lines and "email\toff\tconnected" in lines
    listed = json.loads(CliRunner().invoke(app, ["connectors", "tools", "--json"]).output)
    assert {t["key"] for t in listed["tools"] if t["on"]} == {"calendar"}


@pytest.mark.parametrize("argv", [["tools"], ["enable", "email"]])
def test_no_vault_yet(tmp_path, monkeypatch, argv):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path / "none"))
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    assert CliRunner().invoke(app, ["connectors", *argv]).exit_code != 0
    assert not (tmp_path / "none").exists()


def test_settings_that_cannot_be_read_are_left_alone(vault):
    config = vault / "scout-config.yaml"
    config.write_text("connectors: [\n")
    assert _change(vault, on={"email"}).exit_code != 0
    assert config.read_text() == "connectors: [\n"


def test_a_surprise_is_an_outcome_not_a_traceback(vault, monkeypatch):
    def broken(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr("scout.scripts.shipped_connector_ops.shipped_inputs", broken)
    out = _change(vault, on={"email"})
    assert out.status == "error" and out.message
