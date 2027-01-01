"""Scout's own checks run from code before a briefing goes out (scout.briefing_gate), at most twice, and never cost it.

Fixtures are anonymized per CLAUDE.md; every `[#TAG]` here is invented.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import briefing_gate as gate
from scout import cli as scout_cli
from scout.action_items.precommit import CHECKS
from scout.agent_runtimes import codex_gate, gemini_gate
from scout.hooks import briefing_gate as hook
from scout.hooks import pre_tool
from scout.scripts import notify_telegram

PLUGIN = Path(__file__).resolve().parents[3]
SEND = "mcp__claude_ai_Slack__slack_send_message"
ENV = {"SCOUT_MODE": "morning-briefing", "SCOUT_RUN_ID": "01TESTRUN0000000000000000A"}
OK = gate.Checks()
BAD = gate.Checks(failed=("tags", "continuity"), findings="tags: 1 problem\n  line 5 has no [#TAG]: Ask Priya")
BROKEN = gate.Checks(could_not_run="they took over 9 seconds")

runner = CliRunner()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    root = tmp_path / "Scout"
    (root / "action-items").mkdir(parents=True)
    (root / "scout-config.yaml").write_text("platform: linux\ntimezone: UTC\n", encoding="utf-8")
    write_list(root, "one")
    return root


def write_list(vault: Path, text: str) -> None:
    (vault / "action-items" / f"action-items-{dt.datetime.now(dt.UTC).date()}.md").write_text(text, encoding="utf-8")


def ask(vault: Path, channel: str, checks: gate.Checks = BAD, text: str = "Good morning") -> gate.Decision:
    return gate.decide(vault, channel, ENV, text=text, checker=lambda _v, _t: checks)


def finish(vault: Path, checks: gate.Checks = BAD, *, telegram: bool = True) -> tuple[list[Any], list[Any], str]:
    sent: list[Any] = []
    shown: list[Any] = []

    def send(*args: str) -> bool:
        sent.append(args)
        return telegram

    def notify(*args: str) -> bool:
        shown.append(args)
        return True

    said = gate.finish(vault, ENV, send_telegram=send, notify=notify, checker=lambda _v, _t: checks)
    return sent, shown, "\n".join(said)


# ----- which runs and which tools ---------------------------------------------


@pytest.mark.parametrize(
    ("mode", "yes"),
    [
        ("morning-briefing", True),
        ("weekend-briefing", True),
        ("evening-consolidation", True),
        ("consolidation", True),
        ("dreaming", False),
        ("research", False),
        ("respond", False),
        ("", False),
    ],
)
def test_only_a_scheduled_briefing_or_consolidation_is_checked(mode: str, yes: bool) -> None:
    assert gate.applies({"SCOUT_MODE": mode}) is yes and gate.applies({}) is False


@pytest.mark.parametrize(
    ("tool", "yes"),
    [
        (SEND, True),
        ("mcp__slack__send", True),
        ("mcp__slack__chat_postMessage", True),
        ("mcp__slack__slack_schedule_message", True),
        ("mcp__slack__conversations_add_message", True),
        ("mcp__claude_ai_Slack__slack_send_message_draft", False),
        ("mcp__claude_ai_Slack__slack_add_reaction", False),
        ("mcp__claude_ai_Slack__slack_read_channel", False),
        ("mcp__claude_ai_Slack__slack_create_canvas", False),
        ("mcp__gmail__send_message", False),
        ("Bash", False),
    ],
)
def test_only_a_slack_send_is_held(tool: str, yes: bool) -> None:
    assert gate.is_slack_send(tool) is yes


def test_every_check_that_can_fail_has_plain_words() -> None:
    assert {c.name for c in CHECKS if not c.warn_only} <= set(gate._PLAIN)


# ----- the tries --------------------------------------------------------------


def test_a_clean_list_goes_straight_out(vault: Path) -> None:
    assert ask(vault, gate.SLACK, OK) == ask(vault, gate.TELEGRAM, OK) == ask(vault, gate.END, OK) == gate.Decision()


def test_a_failing_list_is_held_twice_then_goes_out_saying_so(vault: Path) -> None:
    first = ask(vault, gate.TELEGRAM).hold or ""
    assert "try 1 of 2" in first and "line 5 has no [#TAG]" in first
    write_list(vault, "two")
    assert "last try" in (ask(vault, gate.TELEGRAM).hold or "")
    write_list(vault, "three")
    last = ask(vault, gate.TELEGRAM)
    assert last.hold is None and last.line == gate.owner_line(BAD.failed)


def test_a_fix_lets_the_message_out_without_a_line(vault: Path) -> None:
    assert ask(vault, gate.TELEGRAM).hold
    write_list(vault, "fixed")
    assert ask(vault, gate.TELEGRAM, OK) == gate.Decision()
    assert finish(vault, OK)[:2] == ([], [])


def test_slack_and_telegram_sent_together_use_one_try(vault: Path) -> None:
    assert "try 1 of 2" in (ask(vault, gate.SLACK).hold or "")
    assert "try 1 of 2" in (ask(vault, gate.TELEGRAM).hold or "")
    write_list(vault, "two")
    assert "try 2 of 2" in (ask(vault, gate.SLACK).hold or "")


def test_a_slack_message_is_asked_for_the_line_once_then_goes_whatever_it_says(vault: Path) -> None:
    holds = [ask(vault, gate.SLACK).hold for _ in range(5)]
    assert [h is not None for h in holds] == [True, True, True, False, False]
    assert gate.owner_line(BAD.failed) in (holds[2] or "")


def test_a_slack_message_with_the_line_goes_out(vault: Path) -> None:
    ask(vault, gate.SLACK)
    ask(vault, gate.SLACK)
    assert ask(vault, gate.SLACK, text="Morning.\n_Scout’s own checks still find problems_ in it").hold is None
    assert finish(vault)[:2] == ([], [])


def test_no_order_of_calls_holds_a_run_for_long(vault: Path) -> None:
    """Whatever the run does, a list that never passes costs it a small fixed number of holds."""
    holds = 0
    for n in range(30):
        write_list(vault, str(n))
        holds += sum(ask(vault, c).hold is not None for c in (gate.SLACK, gate.TELEGRAM, gate.END))
    assert holds <= gate.MAX_TRIES * 3 + 2


def test_the_owners_line_names_no_task(vault: Path) -> None:
    line = gate.owner_line(BAD.failed)
    assert "Priya" not in line and "#" not in line
    assert line == (
        "Scout's own checks still find problems in today's list: tasks without an id; "
        "tasks from the last list that are missing."
    )


# ----- it never costs the briefing --------------------------------------------


def test_checks_that_cant_run_let_everything_go(vault: Path) -> None:
    for channel in (gate.SLACK, gate.TELEGRAM, gate.END):
        assert ask(vault, channel, BROKEN) == gate.Decision()


def test_a_check_that_raises_or_a_state_it_cant_write_lets_the_message_go(vault: Path) -> None:
    def boom(_v: Path, _t: float) -> gate.Checks:
        raise RuntimeError("no")

    assert gate.decide(vault, gate.SLACK, ENV, checker=boom) == gate.Decision()
    (vault / ".scout-cache").write_text("a file, not a folder", encoding="utf-8")
    assert ask(vault, gate.SLACK) == gate.Decision()


def test_a_spoiled_state_file_starts_again(vault: Path) -> None:
    ask(vault, gate.SLACK)
    (state,) = (vault / ".scout-cache" / "briefing-gate").glob("*.json")
    assert state.stat().st_mode & 0o077 == 0
    for bad in ("{", "[]", '{"tries": 3}'):
        state.write_text(bad, encoding="utf-8")
        assert "try 1 of 2" in (ask(vault, gate.SLACK).hold or "")


def test_a_slow_check_is_stopped(vault: Path) -> None:
    checks = gate.run_checks(vault, 0.01)
    assert checks.failed == () and "took over" in (checks.could_not_run or "")


# ----- the end of the session, and after it -----------------------------------


def test_the_session_cant_end_with_a_held_message_unsent(vault: Path) -> None:
    ask(vault, gate.SLACK)
    write_list(vault, "fixed")
    assert "never sent" in (ask(vault, gate.END, OK).hold or "")
    assert ask(vault, gate.END, OK).hold is None


def test_a_run_that_sends_nothing_is_still_checked(vault: Path) -> None:
    assert "can't end yet" in (ask(vault, gate.END).hold or "")
    write_list(vault, "two")
    assert ask(vault, gate.END).hold
    assert ask(vault, gate.END).hold is None
    sent, shown, _ = finish(vault)
    assert sent == [] and shown == [("Scout", gate.owner_line(BAD.failed))]


def test_a_telegram_message_held_when_the_run_died_is_sent_after_it(vault: Path) -> None:
    message = {"text": "<b>Morning</b>", "tier": "action_required", "parse_mode": "html"}
    gate.decide(vault, gate.TELEGRAM, ENV, message=message, checker=lambda _v, _t: BAD)
    sent, shown, _ = finish(vault)
    assert sent == [(f"<b>Morning</b>\n\n{gate.owner_line(BAD.failed)}", "action_required", "html")] and shown == []
    assert finish(vault) == ([], [], "")  # once


def test_a_run_isnt_kept_going_after_its_message_went_out_with_the_last_try(vault: Path) -> None:
    assert [ask(vault, gate.TELEGRAM).hold is not None for _ in range(3)] == [True, True, False]
    assert ask(vault, gate.END).hold is None


def test_a_run_that_died_with_no_telegram_gets_one_notification_with_everything(vault: Path) -> None:
    ask(vault, gate.SLACK)
    _, shown, _ = finish(vault, telegram=False)
    assert len(shown) == 1 and gate.owner_line(BAD.failed) in shown[0][1]


def test_a_slack_message_held_when_the_run_died_goes_to_telegram_else_a_notification(vault: Path) -> None:
    for telegram in (True, False):
        gate.decide(vault, gate.SLACK, ENV, message={"text": "Morning"}, checker=lambda _v, _t: BAD)
        sent, shown, said = finish(vault, OK, telegram=telegram)
        assert sent == [("Morning", "info", "none")]
        assert bool(shown) is not telegram and ("NOT sent" in said) is not telegram


def test_a_held_slack_message_isnt_sent_twice_when_telegram_had_the_wrap(vault: Path) -> None:
    ask(vault, gate.SLACK)
    write_list(vault, "fixed")
    ask(vault, gate.TELEGRAM, OK)
    assert finish(vault, OK)[:2] == ([], [])


def test_finish_leaves_other_runs_alone(vault: Path) -> None:
    ask(vault, gate.SLACK)
    other = {**ENV, "SCOUT_MODE": "dreaming"}
    assert gate.finish(vault, other, send_telegram=lambda *_: True, notify=lambda *_: True) == []
    assert list((vault / ".scout-cache" / "briefing-gate").glob("*.json"))


# ----- with the real checks, through every door -------------------------------


def test_the_real_checks_hold_a_missing_and_a_broken_list_and_pass_a_good_one(vault: Path) -> None:
    today = vault / "action-items" / f"action-items-{dt.datetime.now(dt.UTC).date()}.md"
    today.unlink()
    assert gate.run_checks(vault, 60).failed == ("file",)
    head = f"# Action Items — {dt.datetime.now(dt.UTC).date()}\n\n## 🔴 Urgent\n\n"
    tail = "\n## 🪵 Run notes & connector availability\n\n"
    write_list(vault, f"{head}- [ ] **Reply to Alex about the survey**{tail}")
    broken = gate.run_checks(vault, 60)
    assert "tags" in broken.failed and "has no [#TAG]" in broken.findings
    write_list(vault, f"{head}- [ ] [#AAA1] **Reply to Alex about the survey**{tail}")
    assert not {"tags", "layout", "file"} & set(gate.run_checks(vault, 60).failed)


def _payload(vault: Path, event: str = "PreToolUse") -> dict[str, Any]:
    body: dict[str, Any] = {"session_id": "s1", "cwd": str(vault), "hook_event_name": event}
    if event == "PreToolUse":
        body |= {"tool_name": SEND, "tool_input": {"channel_id": "U0123456789", "message": "Good morning"}}
    return body


def _entry(event: str) -> str:
    entries = json.loads((PLUGIN / "hooks" / "hooks.json").read_text(encoding="utf-8"))["hooks"][event]
    (command,) = [h["command"] for e in entries for h in e["hooks"] if "briefing-gate" in h["command"]]
    return str(command)


def test_the_hook_as_claude_code_starts_it(vault: Path) -> None:
    """hooks.json's own command, in /bin/sh, with the real engine and the real checks."""
    env = {**os.environ, **ENV, "SCOUT_DATA_DIR": str(vault), "CLAUDE_PLUGIN_ROOT": str(PLUGIN)}

    def start(event: str, **over: str) -> str:
        done = subprocess.run(
            ["/bin/sh", "-c", _entry(event)],
            input=json.dumps(_payload(vault, event)),
            env={**env, **over},
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert done.returncode == 0, done.stderr
        return done.stdout

    deny = json.loads(start("PreToolUse"))["hookSpecificOutput"]
    assert deny["permissionDecision"] == "deny" and "try 1 of 2" in deny["permissionDecisionReason"]
    assert json.loads(start("Stop"))["decision"] == "block"
    for event in ("PreToolUse", "Stop"):
        assert start(event, SCOUT_MODE="") == start(event, SCOUT_MODE="dreaming") == ""
        assert start(event, CLAUDE_PLUGIN_ROOT="/nowhere") == ""


def test_the_hook_prints_nothing_on_a_payload_it_cant_read(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
    assert hook.main() == 0 and capsys.readouterr().out == ""


def test_codex_and_gemini_runs_are_held_too_and_never_blocked_for_good(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gate, "run_checks", lambda _v, _t: BAD)
    env = {**ENV, "SCOUT_DATA_DIR": str(vault)}
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    codex = _payload(vault)
    gemini = {**codex, "hook_event_name": "BeforeTool", "tool_name": "mcp_slack_send_message"}
    gemini["mcp_context"] = {"server_name": "slack", "tool_name": "send_message"}
    for n, (rt, translator, body) in enumerate((("codex", codex_gate, codex), ("gemini", gemini_gate, gemini))):
        env["SCOUT_RUN_ID"] = f"01TESTRUN000000000000000B{n}"
        reasons = [pre_tool.decide(rt, translator, json.dumps(body).encode(), env) for _ in range(4)]
        assert [r is not None for r in reasons] == [True, True, True, False], reasons
        assert gate.MARK in (reasons[0] or "")


def test_notify_telegram_holds_then_adds_the_line_itself(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(gate, "run_checks", lambda _v, _t: BAD)
    monkeypatch.setattr(notify_telegram, "cli_send", lambda **kw: sent.append(kw["text"]) or 0)
    for key, value in {**ENV, "SCOUT_DATA_DIR": str(vault)}.items():
        monkeypatch.setenv(key, value)
    argv = ["notify", "telegram", "--parse-mode", "html", "--body", "<b>Morning</b>"]
    codes = [runner.invoke(scout_cli.app, argv).exit_code for _ in range(3)]
    assert codes == [gate.EXIT_HELD, gate.EXIT_HELD, 0]
    assert sent == [f"<b>Morning</b>\n\n{gate.owner_line(BAD.failed)}"]
    # An answer to the owner's own message is never held, nor is any other run's message.
    assert runner.invoke(scout_cli.app, [*argv, "--reply-to", "5"]).exit_code == 0
    monkeypatch.setenv("SCOUT_MODE", "dreaming")
    assert runner.invoke(scout_cli.app, argv).exit_code == 0
    assert sent[1:] == ["<b>Morning</b>"] * 2


def test_the_runner_finishes_what_a_run_left(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[str] = []
    monkeypatch.setattr(gate, "run_checks", lambda _v, _t: BAD)
    monkeypatch.setattr(notify_telegram, "cli_send", lambda **kw: sent.append(kw["text"]) or 0)
    for key, value in {**ENV, "SCOUT_DATA_DIR": str(vault)}.items():
        monkeypatch.setenv(key, value)
    runner.invoke(scout_cli.app, ["notify", "telegram", "--body", "Morning"])
    done = runner.invoke(scout_cli.app, ["briefing-gate", "finish"])
    assert done.exit_code == 0 and "sent the held message to Telegram" in done.output
    assert sent == [f"Morning\n\n{gate.owner_line(BAD.failed)}"]
    template = (PLUGIN / "templates" / "run-scout.sh.tmpl").read_text(encoding="utf-8")
    assert template.index("claude-with-retry.sh") < template.index("briefing-gate finish")


# ----- the hook's own process, run here -----------------------------------------


def _hook(monkeypatch: pytest.MonkeyPatch, payload: object, mode: str = "morning-briefing") -> Any:
    monkeypatch.setenv("SCOUT_MODE", mode)
    monkeypatch.setattr("sys.stdin", io.StringIO(payload if isinstance(payload, str) else json.dumps(payload)))
    return runner.invoke(scout_cli.app, ["hook", "briefing-gate"], input=sys.stdin.read())


def test_the_hook_answers_in_claude_codes_words(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "slack_hold", lambda *_: "fix the list")
    monkeypatch.setattr(gate, "end_hold", lambda *_: "not yet")
    send = _hook(monkeypatch, {"hook_event_name": "PreToolUse", "tool_name": SEND, "tool_input": {}})
    answer = json.loads(send.output)["hookSpecificOutput"]
    assert (answer["permissionDecision"], answer["permissionDecisionReason"]) == ("deny", "fix the list")
    stop = _hook(monkeypatch, {"hook_event_name": "Stop"})
    assert json.loads(stop.output) == {"decision": "block", "reason": "not yet"}


def test_the_hook_says_nothing_when_nothing_is_held(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(gate, "slack_hold", lambda *_: None)
    monkeypatch.setattr(gate, "end_hold", lambda *_: None)
    for event in ("PreToolUse", "Stop"):
        done = _hook(monkeypatch, {"hook_event_name": event})
        assert (done.exit_code, done.output) == (0, "")
    other = _hook(monkeypatch, {"hook_event_name": "Stop"}, mode="research")
    assert (other.exit_code, other.output) == (0, "")


def test_a_payload_the_hook_cant_read_lets_the_call_through(monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []
    monkeypatch.setattr("scout.error_log.record", lambda where, *_a, **_k: said.append(where))
    done = _hook(monkeypatch, "not json")
    assert (done.exit_code, done.output, said) == (0, "", ["hook:briefing-gate"])


def test_an_error_in_the_decision_holds_nothing(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> gate.Decision:
        raise OSError("disk full")

    said: list[str] = []
    monkeypatch.setattr(gate, "decide", broken)
    monkeypatch.setattr("scout.error_log.record", lambda where, *_a, **_k: said.append(where))
    assert gate.slack_hold({"tool_name": SEND, "tool_input": {"text": "hi"}, "cwd": str(vault)}, ENV) is None
    assert gate.end_hold({"cwd": str(vault)}, ENV) is None
    assert said == ["briefing-gate:slack", "briefing-gate:end"]


def test_the_message_is_found_in_a_tool_with_other_field_names() -> None:
    blocks = {"channel": "D1", "blocks": [{"text": {"body": "Good morning, Alex"}}], "count": 3}
    assert gate._message_text(blocks) == "Good morning, Alex"
    assert gate._message_text({"n": 1}) == ""


def test_a_run_state_that_stays_locked_is_not_waited_for(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import fcntl

    monkeypatch.setattr(gate, "_LOCK_WAIT_S", 0.1)
    path = gate._state_path(vault, ENV)
    path.parent.mkdir(parents=True)
    with path.with_suffix(".lock").open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(BlockingIOError), gate._state(path):
            pass


def test_state_of_another_shape_counts_as_none(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    for text in ("[]", '{"tries": 3}'):
        path.write_text(text)
        assert gate._load(path)["tries"] == []


def test_checks_that_answer_something_else_or_take_too_long_hold_nothing(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scout.error_log.record", lambda *_a, **_k: None)
    monkeypatch.setattr(gate.subprocess, "run", lambda *a, **_k: subprocess.CompletedProcess(a, 0, "oops", ""))
    assert gate.run_checks(vault, 5).could_not_run == "JSONDecodeError"

    def slow(*a: Any, **_k: object) -> None:
        raise subprocess.TimeoutExpired(a, 5)

    monkeypatch.setattr(gate.subprocess, "run", slow)
    assert gate.run_checks(vault, 5).could_not_run == "they took over 5 seconds"
