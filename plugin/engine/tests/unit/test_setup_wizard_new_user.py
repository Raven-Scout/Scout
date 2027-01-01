"""What somebody setting Scout up for the first time meets: signing in, picking tools, the first briefing."""

from __future__ import annotations

import io
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from scout import __version__
from scout import setup_wizard as sw
from scout.scripts.bootstrap import BootstrapConfig, install
from scout.scripts.bootstrap_auto import AutoAction
from scout.scripts.connector_detect import Detection, DetectStatus
from scout.scripts.install_cron import CRON_STOPPED
from tests.unit.test_setup_wizard import Scripted, _deps, _opts

FIRE = ["schedule", "fire-now", "briefing-am"]


def _tools(**status: DetectStatus) -> dict[str, Detection]:
    return {k: Detection(k, s, [], "") for k, s in status.items()}


class Login:
    """A Claude login that signing in turns on, or doesn't."""

    def __init__(self, works: bool = True) -> None:
        self.on, self.works, self.tried = False, works, 0

    def sign_in(self) -> None:
        self.tried += 1
        self.on = self.works


def _signed_out(tmp_path, login, **kw):
    deps, calls = _deps(tmp_path, has_token=False, **kw)
    return replace(deps, signed_in=lambda: login.on, sign_in=login.sign_in), calls


# instance, name, email, keep tz, tools (enter), slack id, per-session, daily, auto-update
ANSWERS = ["", "", "", "", "", "U0123", "", "", ""]


def test_signed_out_is_offered_a_sign_in_before_the_tools_are_checked(tmp_path):
    login = Login()
    deps, calls = _signed_out(tmp_path, login)
    checked_while = []
    deps = replace(deps, detect_connectors=lambda: checked_while.append(login.on) or deps_tools)
    deps_tools = _tools(calendar=DetectStatus.CONNECTED, slack=DetectStatus.CONNECTED)
    p = Scripted(["", *ANSWERS, ""])  # sign in: yes; first briefing: yes, the default now
    assert sw.run_setup(_opts(tmp_path), p, deps) == 0
    assert p.said[0] == sw.SIGNED_OUT and "Signed in." in p.said
    assert checked_while == [True]
    assert FIRE in calls


@pytest.mark.parametrize("answer, tried", [("n", 0), ("y", 1)])
def test_still_signed_out_never_starts_a_briefing_that_would_fail(tmp_path, answer, tried):
    login = Login(works=False)
    deps, calls = _signed_out(tmp_path, login)
    p = Scripted([answer, *ANSWERS])
    assert sw.run_setup(_opts(tmp_path), p, deps) == 0
    assert login.tried == tried
    assert FIRE not in calls and "Run your first briefing now?" not in p.said
    assert any("Until you run `claude auth login`" in s for s in p.said)


@pytest.mark.parametrize("error", [KeyboardInterrupt, OSError])
def test_a_sign_in_that_is_stopped_does_not_end_setup(tmp_path, error):
    def stopped():
        raise error

    deps, _ = _deps(tmp_path, has_token=False)
    deps = replace(deps, signed_in=lambda: False, sign_in=stopped)
    p = Scripted(["y", *ANSWERS])
    assert sw.run_setup(_opts(tmp_path), p, deps) == 0
    assert sw.CANCELLED not in p.said


@pytest.mark.parametrize("state, has_token", [(None, False), (True, False), (False, True)])
def test_no_sign_in_question_when_unknown_signed_in_or_on_a_token(tmp_path, state, has_token):
    deps, _ = _deps(tmp_path, has_token=has_token)
    deps = replace(deps, signed_in=lambda: state)
    p = Scripted([*ANSWERS, "n"])
    assert sw.run_setup(_opts(tmp_path), p, deps) == 0
    assert sw.SIGNED_OUT not in p.said


def test_headless_signed_out_is_told_at_the_end(tmp_path):
    login = Login()
    deps, _ = _signed_out(tmp_path, login)
    p = Scripted([])
    opts = _opts(tmp_path, yes=True, name="Alex", email="alex@example.com")
    assert sw.run_setup(opts, p, deps) == 0
    assert login.tried == 0
    assert any("claude auth login" in s and "no briefing can run" in s for s in p.said)


def test_tools_are_named_as_people_know_them_with_the_way_to_connect_each(tmp_path):
    dets = _tools(
        email=DetectStatus.NOT_CONNECTED,
        calendar=DetectStatus.CONNECTED,
        github=DetectStatus.UNAVAILABLE,
        drive=DetectStatus.NEEDS_AUTH,
        linear=DetectStatus.UNKNOWN,
    )
    p = Scripted([""])
    assert sw._pick_connectors(p, _deps(tmp_path)[0], dets, {"calendar"}) == {"calendar"}
    said = "\n".join(p.said)
    assert "[✓] Google Calendar" in said and "[ ] Gmail (not connected: connect it to Claude)" in said
    assert "gh auth login" in said and "couldn't check" in said
    assert "https://claude.ai/settings/connectors" in said


def test_looking_again_turns_on_what_was_connected_meanwhile_and_keeps_the_choices(tmp_path):
    now = _tools(calendar=DetectStatus.CONNECTED, email=DetectStatus.CONNECTED)
    deps = replace(_deps(tmp_path)[0], detect_connectors=lambda: now)
    before = _tools(calendar=DetectStatus.CONNECTED, email=DetectStatus.NOT_CONNECTED)
    p = Scripted(["1", "r", ""])  # calendar off, look again, continue
    assert sw._pick_connectors(p, deps, before, {"calendar"}) == {"email"}


def test_no_tool_at_all_is_questioned_and_can_be_taken_back(tmp_path):
    dets = _tools(calendar=DetectStatus.NOT_CONNECTED, telegram=DetectStatus.CONNECTED)
    p = Scripted(["", "n", "1", ""])  # Telegram alone reads nothing; go back, turn the calendar on
    assert sw._pick_connectors(p, _deps(tmp_path)[0], dets, {"telegram"}) == {"calendar", "telegram"}
    assert sw.NO_TOOLS in p.said


def test_without_a_tool_the_first_briefing_is_not_the_default(tmp_path):
    deps, calls = _deps(tmp_path)
    deps = replace(deps, detect_connectors=dict, next_briefing=lambda: "Friday at 07:45")
    p = Scripted(["", "", "", "", "", "", "", "", ""])  # no Slack id question; every default
    assert sw.run_setup(_opts(tmp_path), p, deps) == 0
    assert FIRE not in calls
    assert "Your first briefing is scheduled for Friday at 07:45." in p.said


def test_a_started_briefing_says_where_the_list_will_be(tmp_path):
    deps, _ = _deps(tmp_path)
    p = Scripted([*ANSWERS, ""])
    sw.run_setup(_opts(tmp_path), p, deps)
    said = "\n".join(p.said)
    assert str(tmp_path / "Scout" / "action-items") in said and "scoutctl runs" in said


def test_a_briefing_that_did_not_start_is_not_called_running(tmp_path):
    deps, _ = _deps(tmp_path, codes={"schedule": 1})
    p = Scripted([*ANSWERS, "y"])
    sw.run_setup(_opts(tmp_path), p, deps)
    assert not any("is running" in s for s in p.said)


def test_a_slack_name_is_asked_again_and_a_blank_one_is_explained(tmp_path):
    p = Scripted(["@alex", "U01AB2CD3EF"])
    assert sw._ask_input(p, "user_slack_id") == "U01AB2CD3EF"
    assert any("isn't a member ID" in s for s in p.said)
    p = Scripted([""])
    assert sw._ask_input(p, "github_username") == ""
    assert any("scoutctl connectors enable github --input github_username=" in s for s in p.said)


@pytest.mark.parametrize("email, ok", [("a@b", True), ("maya@", False), ("@x.com", False), ("a b@x.com", False)])
def test_an_email_needs_both_sides(email, ok):
    assert sw._email_ok(email) is ok


@pytest.mark.parametrize("stopped, no_jobs, said", [(True, False, True), (True, True, False), (False, False, False)])
def test_a_stopped_cron_is_said_at_the_end(tmp_path, stopped, no_jobs, said):
    deps = replace(_deps(tmp_path)[0], cron_stopped=lambda: stopped)
    p = Scripted([*ANSWERS, "n"])
    assert sw.run_setup(_opts(tmp_path, no_jobs=no_jobs), p, deps) == 0
    assert (CRON_STOPPED in p.said) is said


def test_setting_up_again_says_how_to_change_the_tools(tmp_path):
    deps, _ = _deps(tmp_path, plan=AutoAction.UPGRADE)
    p = Scripted([])
    assert sw.run_setup(_opts(tmp_path), p, deps) == 0
    assert "To change which tools Scout reads: scoutctl connectors setup" in p.said


# --- `scoutctl connectors setup` on a vault that is already set up ---


def _existing(tmp_path, outcome=None):
    vault = tmp_path / "Scout"
    vault.mkdir()
    (vault / "scout-config.yaml").write_text("instance: {name: Scout}\n")
    changes = []
    deps = replace(
        _deps(tmp_path)[0],
        detect_connectors=lambda: _tools(calendar=DetectStatus.CONNECTED, slack=DetectStatus.CONNECTED),
        enabled=lambda: {"calendar", "my_crm"},  # a custom connector: not this step's to turn off
        change_connectors=lambda *a: changes.append(a) or outcome or {"status": "applied", "message": "Live"},
    )
    return vault, deps, changes


def test_connectors_setup_turns_shipped_tools_on_and_off(tmp_path):
    vault, deps, changes = _existing(tmp_path)
    p = Scripted(["1 2", "", "U1"])
    assert sw.run_connectors_setup(vault, p, deps) == 0
    assert changes == [({"slack"}, {"calendar"}, {"user_slack_id": "U1"})]
    assert "On: Slack." in p.said and "Off: Google Calendar." in p.said
    assert any("Slack (connected, not on)" in s for s in p.said)


def test_connectors_setup_asks_nothing_it_already_knows(tmp_path):
    vault, deps, changes = _existing(tmp_path)
    deps = replace(deps, stored_inputs=lambda: {"user_slack_id": "U1", "github_username": "alex"})
    assert sw.run_connectors_setup(vault, Scripted(["2", ""]), deps) == 0
    assert changes == [({"slack"}, set(), {"user_slack_id": "U1"})]


def test_connectors_setup_with_nothing_changed_says_so(tmp_path):
    vault, deps, changes = _existing(tmp_path)
    p = Scripted([""])
    assert sw.run_connectors_setup(vault, p, deps) == 0
    assert changes == [] and p.said[-1] == "Nothing changed."


@pytest.mark.parametrize(
    "outcome, code", [({"status": "busy"}, 4), ({"status": "invalid", "issues": [{"message": "bad"}]}, 1)]
)
def test_connectors_setup_reports_a_change_that_failed(tmp_path, outcome, code):
    vault, deps, _ = _existing(tmp_path, outcome)
    p = Scripted(["2", "", "U1"])
    assert sw.run_connectors_setup(vault, p, deps) == code
    assert not any(s.startswith("On:") for s in p.said)


def test_setup_without_questions_says_so_when_no_tool_is_on(tmp_path):
    deps, _ = _deps(tmp_path)
    deps = replace(deps, detect_connectors=lambda: _tools(calendar=DetectStatus.NOT_CONNECTED))
    p = Scripted([])
    opts = _opts(tmp_path, yes=True, name="Alex", email="alex@example.com", first_run=False)
    assert sw.run_setup(opts, p, deps) == 0
    assert any(s.startswith(sw.NO_TOOLS) and "scoutctl connectors setup" in s for s in p.said)


def test_leaving_the_tool_list_changes_nothing(tmp_path):
    (tmp_path / "scout-config.yaml").write_text("")
    deps, _ = _deps(tmp_path)
    changed = []
    deps = replace(deps, enabled=lambda: {"calendar"}, change_connectors=lambda *a: changed.append(a) or {})
    p = Scripted([], end=KeyboardInterrupt)
    assert sw.run_connectors_setup(tmp_path, p, deps) == 1
    assert p.said[-1] == "Nothing was changed." and not changed


# The real collaborators behind SetupDeps.


def test_sign_in_talks_to_the_terminal_not_to_stdin(monkeypatch):
    """Under `curl | bash` stdin is the script: `claude auth login` must read and write /dev/tty."""
    opened, ran = [], []
    monkeypatch.setattr(sw, "open", lambda path, mode: opened.append((path, mode)) or io.BytesIO(), raising=False)
    monkeypatch.setattr(sw.subprocess, "run", lambda argv, **kw: ran.append((argv, kw)))
    sw.default_deps("/opt/claude").sign_in()
    assert opened == [("/dev/tty", "rb"), ("/dev/tty", "wb")]
    [(argv, kw)] = ran
    assert argv[1:] == ["auth", "login"] and kw["stdin"] is not kw["stdout"] and kw["stdout"] is kw["stderr"]


@pytest.mark.parametrize("known, logged_in, says", [(True, True, True), (True, False, False), (False, False, None)])
def test_signed_in_is_unknown_when_claude_did_not_say(monkeypatch, known, logged_in, says):
    state = SimpleNamespace(known=known, logged_in=logged_in)
    monkeypatch.setattr("scout.claude_login.read_login_state", lambda claude: state)
    assert sw.default_deps("/opt/claude").signed_in() is says


@pytest.mark.parametrize(
    "platform, running, stopped", [("linux", False, True), ("linux", None, False), ("darwin", False, False)]
)
def test_cron_counts_as_stopped_only_when_linux_says_so(monkeypatch, platform, running, stopped):
    monkeypatch.setattr(sw.sys, "platform", platform)
    monkeypatch.setattr("scout.scripts.install_cron.cron_service_running", lambda: running)
    assert sw.default_deps("/opt/claude").cron_stopped() is stopped


def test_the_real_settings_are_read_and_changed(tmp_path, monkeypatch):
    vault = tmp_path / "Scout"
    install(
        BootstrapConfig(
            vault=vault,
            plugin_root=Path(sw.__file__).parents[2],
            instance_name="Scout",
            instance_name_lower="scout",
            user_name="Alex",
            user_email="alex@example.com",
            timezone="America/New_York",
            platform="linux",
            plugin_version=__version__,
            enabled_connectors={"calendar"},
            connector_inputs={"user_slack_id": "U0123456789"},
        )
    )
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    deps = sw.default_deps("/opt/claude")
    assert deps.enabled() == {"calendar"}
    assert deps.stored_inputs()["user_slack_id"] == "U0123456789"
    assert deps.change_connectors({"email"}, {"calendar"}, {})["status"] == "applied"
    assert deps.enabled() == {"email"}
    day, _, clock = (deps.next_briefing() or "").partition(" at ")
    assert day.endswith("day") and len(clock) == 5
