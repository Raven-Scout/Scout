"""agy's stream-json events: parsed, counted and recorded (plan 2F.1).

``tests/fixtures/agy/stream-json-run.jsonl`` is synthetic: the event shapes agy 1.5 writes with ``--output-format
stream-json`` (``init``, ``step_update`` with a ``step_type`` and per-step usage, ``result`` with the run's usage and
``denied_actions``), filled with made-up text. No recorded run is in the repo.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.agent_runtimes import exec as rt_exec
from scout.agent_runtimes import registry, run_events
from scout.agent_runtimes.base import Launch, RunEvent
from scout.cli import app
from scout.scripts import run_cost
from tests._agent_runtimes import DummyRuntime

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "agy" / "stream-json-run.jsonl"
NAME = "scout-evening-consolidation-20261208-1800"
STARTED = datetime(2026, 12, 8, 18, 0, tzinfo=UTC)


def _agy():
    return registry.get("antigravity")


def _lines() -> list[str]:
    return FIXTURE.read_text(encoding="utf-8").splitlines(keepends=True)


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "Scout"
    (v / ".scout-logs").mkdir(parents=True)
    (v / "scout-config.yaml").write_text("user:\n  timezone: UTC\n", encoding="utf-8")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "antigravity")
    monkeypatch.delenv("SCOUT_MODEL", raising=False)
    return v


def _events_file(vault: Path, lines: list[str]) -> Path:
    path = vault / ".scout-logs" / f"{NAME}{run_events.EVENTS_SUFFIX}"
    path.write_text("".join(lines), encoding="utf-8")
    return path


def _tracker(vault: Path) -> list[dict]:
    text = (vault / ".scout-logs" / "usage-tracker.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines()]


def _schedule_events(vault: Path) -> list[dict]:
    rows = []
    for path in sorted((vault / ".scout-logs").glob("schedule-events-*.jsonl")):
        rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    return rows


def test_stream_json_fixture_parses() -> None:
    events = list(_agy().parse_events(_lines()))
    types = [e.type for e in events]
    assert types[0] == "init" and types[-2:] == ["usage", "final"]
    assert "unparsed" not in types
    calls = [e for e in events if e.type == "tool_call"]
    assert [(c.name, c.tool_kind) for c in calls] == [
        ("read_file", "read"),
        ("read_file", "read"),
        ("run_command", "shell"),
    ]
    assert calls[0].input == {"Path": "/vault/inbox.md"}
    results = [e for e in events if e.type == "tool_result"]
    assert [(r.ok, r.denied) for r in results] == [(True, 0), (False, 1), (True, 0)]
    assert sum(e.type == "message" for e in events) == 2
    final_usage = next(e for e in events if e.type == "usage" and e.final_usage)
    assert (final_usage.tokens, final_usage.input_tokens, final_usage.output_tokens) == (13525, 9100, 125)
    assert final_usage.cache_read_tokens == 4000
    final = events[-1]
    assert final == RunEvent("final", ok=True, reason="success", denied=1)


def test_the_summary_takes_the_final_usage_not_the_steps() -> None:
    summary = run_events.summarize(_agy(), _lines())
    assert summary.attempts == 1 and summary.finished == 1 and summary.ok is True
    assert summary.tokens == 13525 and summary.input_tokens == 9100 and summary.cache_read_tokens == 4000
    assert summary.tool_calls == 3


def test_an_attempt_stopped_mid_run_counts_its_steps() -> None:
    """A retry appends to the same file: the first attempt was killed before its ``result``."""
    first = [line for line in _lines() if '"type":"result"' not in line]
    summary = run_events.summarize(_agy(), first + _lines())
    assert summary.attempts == 2 and summary.finished == 1
    # The killed attempt's steps (1200+1340+1520+1625+1730+1810) plus the second's final usage.
    assert summary.tokens == 9225 + 13525
    assert summary.input_tokens == 9100 + 9100


def test_unparseable_lines_are_skipped_and_counted() -> None:
    lines = _lines()
    noisy = [lines[0], "not json at all\n", "\n", '["a list"]\n', '{"no_type": 1}\n', *lines[1:], "{truncated"]
    events = list(_agy().parse_events(noisy))
    assert sum(e.type == "unparsed" for e in events) == 4  # the blank line is nothing
    summary = run_events.summarize(_agy(), noisy)
    assert summary.unparsed == 4
    # The run's own events still count.
    assert summary.tokens == 13525 and summary.denied == 2


def test_an_event_type_agy_adds_later_is_not_unparsed() -> None:
    summary = run_events.summarize(_agy(), ['{"type":"telemetry","x":1}\n', *_lines()])
    assert summary.unparsed == 0


def test_denied_actions_are_counted() -> None:
    """The pre-tool gate's refusal (a step's error) and agy's own permission engine (``result.denied_actions``)."""
    summary = run_events.summarize(_agy(), _lines())
    assert summary.denied == 2
    lines = [line.replace('"denied_actions":[{', '"denied_actions":[{"tool_name":"x"},{') for line in _lines()]
    assert run_events.summarize(_agy(), lines).denied == 3


def test_a_failed_tool_call_that_no_gate_refused_is_not_denied() -> None:
    line = json.dumps(
        {
            "type": "step_update",
            "step_type": "tool",
            "tool_name": "read_file",
            "tool_info": {"name": "read_file", "parameters": {"Path": "/x"}, "error": "no such file"},
        }
    )
    assert run_events.summarize(_agy(), [line]).denied == 0


def test_claude_code_and_the_others_keep_no_events() -> None:
    from scout.agent_runtimes.codex import Codex
    from scout.agent_runtimes.gemini import Gemini

    for adapter in (registry.get("claude-code"), Codex(), Gemini(), DummyRuntime("dummy")):
        assert list(adapter.parse_events(_lines())) == [] and not adapter.keeps_events
    assert registry.get("antigravity").keeps_events


def test_usage_row_is_unpriced(vault: Path) -> None:
    _events_file(vault, _lines())
    row, cost = run_cost.record("evening-consolidation", name=NAME, started=STARTED, cap=5.0, exit_code=0, now=STARTED)
    assert cost.usd == 0 and cost.attempts == 0
    assert row["cost_kind"] == "unpriced" and row["budget_spent"] == 0.0 and row["budget_cap"] == 5.0
    assert row["tokens"] == 13525 and row["input_tokens"] == 9100 and row["output_tokens"] == 125
    assert row["cache_read_tokens"] == 4000 and "cache_creation_tokens" not in row
    assert row["agent_runtime"] == "antigravity" and row["provider"] == "google"
    assert row["attempts"] == 1 and row["source"] == "runner"
    # Never a stand-in for a session's row: there is none.
    assert "cost_source" not in row and "sessions" not in row
    assert _tracker(vault) == [row]
    assert _schedule_events(vault) == []


def test_the_token_ceiling_counts_the_unpriced_row(vault: Path) -> None:
    from scout.agent_runtimes import limits

    _events_file(vault, _lines())
    run_cost.record("evening-consolidation", name=NAME, started=STARTED, cap=5.0, exit_code=0, now=STARTED)
    assert limits.tokens_used(vault, "antigravity", now=STARTED) == 13525
    assert limits.tokens_used(vault, "claude-code", now=STARTED) == 0


def test_a_run_with_no_events_file_is_recorded_without_tokens_and_says_so(vault: Path) -> None:
    row, _ = run_cost.record("evening-consolidation", name=NAME, started=STARTED, cap=5.0, exit_code=1, now=STARTED)
    assert row["cost_kind"] == "unpriced" and "tokens" not in row and row["attempts"] == 0
    (event,) = _schedule_events(vault)
    assert event["kind"] == "agent_runtime.unparsed"
    assert event["payload"] == {
        "agent_runtime": "antigravity",
        "run": NAME,
        "reason": "no_events_file",
        "unparsed_lines": 0,
    }


def test_an_unparseable_stream_still_leaves_a_row(vault: Path) -> None:
    _events_file(vault, ["agy: something went wrong\n", "{half"])
    row, _ = run_cost.record("evening-consolidation", name=NAME, started=STARTED, cap=5.0, exit_code=3, now=STARTED)
    assert row["cost_kind"] == "unpriced" and "tokens" not in row and row["exit_code"] == 3
    (event,) = _schedule_events(vault)
    assert event["payload"]["reason"] == "no_usage" and event["payload"]["unparsed_lines"] == 2


def test_stray_lines_beside_good_usage_are_reported(vault: Path) -> None:
    _events_file(vault, ["warning: something\n", *_lines()])
    row, _ = run_cost.record("evening-consolidation", name=NAME, started=STARTED, cap=5.0, exit_code=0, now=STARTED)
    assert row["tokens"] == 13525
    (event,) = _schedule_events(vault)
    assert event["payload"]["reason"] == "unparsed_lines" and event["payload"]["unparsed_lines"] == 1


def test_claude_codes_row_is_unchanged(vault: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "claude-code")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    _events_file(vault, _lines())  # never read for Claude Code
    row, _ = run_cost.record("evening-consolidation", name=NAME, started=STARTED, cap=5.0, exit_code=0, now=STARTED)
    assert "cost_kind" not in row and "tokens" not in row and row["agent_runtime"] == "claude-code"


def test_an_events_file_behind_a_link_is_not_read(vault: Path, tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text("".join(_lines()), encoding="utf-8")
    (vault / ".scout-logs" / f"{NAME}{run_events.EVENTS_SUFFIX}").symlink_to(elsewhere)
    assert run_events.summarize_run(_agy(), vault, NAME) is None


@pytest.mark.parametrize("name", ["../x", "a/b", "", ".hidden", "x" * 200])
def test_a_name_that_isnt_a_plain_file_name_has_no_events_file(vault: Path, name: str) -> None:
    assert run_events.events_path(vault, name) is None


def test_cli_record_run_says_what_it_recorded(vault: Path) -> None:
    _events_file(vault, _lines())
    result = CliRunner().invoke(
        app,
        ["budget", "record-run", "evening-consolidation", "--name", NAME, "--started", str(int(STARTED.timestamp()))],
    )
    assert result.exit_code == 0, result.output
    assert "run usage: 13,525 tokens — unpriced, recorded $0" in result.output


def test_cli_events_prints_the_summary(vault: Path) -> None:
    _events_file(vault, _lines())
    result = CliRunner().invoke(app, ["agent-runtime", "events", "--runtime", "antigravity", "--name", NAME, "--json"])
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["denied"] == 2 and doc["tokens"] == 13525 and doc["unparsed"] == 0
    text = CliRunner().invoke(app, ["agent-runtime", "events", "--runtime", "antigravity", "--name", NAME])
    assert "1 attempt, 13,525 tokens, 3 tool calls, 2 denied, 0 unparsed lines" in text.output


def test_cli_events_without_a_file_exits_1(vault: Path) -> None:
    result = CliRunner().invoke(app, ["agent-runtime", "events", "--runtime", "antigravity", "--name", NAME])
    assert result.exit_code == 1


# --- the tee (exec) ---------------------------------------------------------------------------------------------


def _fake_cli(tmp_path: Path, body: str) -> Path:
    script = tmp_path / "fake-agy.sh"
    script.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def test_the_cli_output_goes_to_the_run_log_and_the_events_file(
    vault: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    script = _fake_cli(tmp_path, f"cat '{FIXTURE}'\necho 'to stderr' >&2\nexit 0\n")
    events = run_events.events_path(vault, NAME)
    assert events is not None
    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)),
        {"PATH": "/usr/bin:/bin"},
        timeout_s=60,
        runtime_name="Antigravity",
        events_to=events,
    )
    assert code == 0
    out, err = capfd.readouterr()
    assert out == FIXTURE.read_text(encoding="utf-8")
    assert "to stderr" in err
    assert events.read_text(encoding="utf-8") == FIXTURE.read_text(encoding="utf-8")
    assert stat.S_IMODE(events.stat().st_mode) == 0o600


def test_a_retry_appends_to_the_same_events_file(vault: Path, tmp_path: Path) -> None:
    script = _fake_cli(tmp_path, f"cat '{FIXTURE}'\n")
    events = run_events.events_path(vault, NAME)
    assert events is not None
    for _ in range(2):
        rt_exec.run_with_timeout(
            Launch(argv=(str(script),)), {"PATH": "/usr/bin:/bin"}, timeout_s=60, runtime_name="A", events_to=events
        )
    summary = run_events.summarize_run(_agy(), vault, NAME)
    assert summary is not None and summary.attempts == 2 and summary.tokens == 2 * 13525


def test_a_link_at_the_events_files_name_isnt_followed(
    vault: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "target.txt"
    target.write_text("keep\n", encoding="utf-8")
    events = run_events.events_path(vault, NAME)
    assert events is not None
    events.symlink_to(target)
    script = _fake_cli(tmp_path, 'echo \'{"type":"init"}\'\n')
    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)), {"PATH": "/usr/bin:/bin"}, timeout_s=60, runtime_name="A", events_to=events
    )
    out, err = capfd.readouterr()
    # The run goes on, its output still reaches the log; nothing is written through the link.
    assert code == 0 and out == '{"type":"init"}\n'
    assert "can't write" in err
    assert target.read_text(encoding="utf-8") == "keep\n"


def test_the_exit_code_passes_through_the_tee(vault: Path, tmp_path: Path) -> None:
    script = _fake_cli(tmp_path, "echo x\nexit 3\n")
    events = run_events.events_path(vault, NAME)
    code = rt_exec.run_with_timeout(
        Launch(argv=(str(script),)), {"PATH": "/usr/bin:/bin"}, timeout_s=60, runtime_name="A", events_to=events
    )
    assert code == 3


def test_a_long_line_is_copied_whole(vault: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]) -> None:
    size = rt_exec.TEE_LINE_BYTES * 2 + 17
    script = tmp_path / "long.py"
    script.write_text(f"import sys\nsys.stdout.write('a' * {size} + '\\n')\n", encoding="utf-8")
    events = run_events.events_path(vault, NAME)
    assert events is not None
    rt_exec.run_with_timeout(
        Launch(argv=(sys.executable, "-I", str(script))),
        dict(os.environ),
        timeout_s=60,
        runtime_name="A",
        events_to=events,
    )
    out, _ = capfd.readouterr()
    assert len(out) == size + 1
    assert events.stat().st_size == size + 1


def test_exec_keeps_events_only_for_a_runtime_that_declares_them(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.agent_runtimes.base import RunRequest

    seen: list[object] = []
    monkeypatch.setattr(rt_exec, "run_with_timeout", lambda *a, **k: seen.append(k.get("events_to")) or 0)
    monkeypatch.setattr(rt_exec, "exec_launch", lambda *a, **k: seen.append("exec"))
    monkeypatch.setattr(rt_exec, "start_probe", lambda *a, **k: None)
    # A runtime outside Anthropic's that keeps no events (here the stand-in) still execs, as before 2F.
    for adapter in (registry.get("antigravity"), registry.get("claude-code"), DummyRuntime("d", provider="google")):
        req = RunRequest(
            vault=vault,
            mode="m",
            run_name=NAME,
            prompt="p",
            model="m",
            budget_cap=None,
            reader="scout",
            binary=Path("/bin/true"),
            timeout_s=None,
            home=vault,
        )
        monkeypatch.setattr(type(adapter), "headless_argv", lambda self, r: Launch(argv=("/bin/true",)))
        try:
            rt_exec.run(adapter, req, env={"PATH": "/usr/bin:/bin"})
        except AssertionError:
            pass  # exec_launch "returned" in this stand-in
    assert seen == [vault / ".scout-logs" / f"{NAME}{run_events.EVENTS_SUFFIX}", "exec", "exec"]


# --- edges (coverage of the fallbacks) ---------------------------------------------------------------------------


def _usage_of(line: dict) -> list:
    return [e for e in _agy().parse_events([json.dumps(line)]) if e.type == "usage"]


def test_a_usage_without_a_total_adds_its_parts() -> None:
    (usage,) = _usage_of(
        {"type": "step_update", "step_type": "agent_response", "usage": {"input_tokens": 10, "output_tokens": 5}}
    )
    assert usage.tokens == 15 and usage.input_tokens == 10 and usage.cache_read_tokens is None


def test_a_usage_with_no_counts_is_no_usage() -> None:
    assert _usage_of({"type": "step_update", "step_type": "agent_response", "usage": {"note": "x"}}) == []
    assert _usage_of({"type": "step_update", "step_type": "agent_response", "usage": "10"}) == []


def test_a_result_without_usage_still_finishes_the_attempt() -> None:
    lines = [json.dumps({"type": "init"}), json.dumps({"type": "result", "status": "success"})]
    summary = run_events.summarize(_agy(), lines)
    assert summary.finished == 1 and summary.ok is True and summary.tokens is None


def test_a_row_keeps_only_the_token_parts_agy_reported(vault: Path) -> None:
    lines = [
        json.dumps({"type": "init"}),
        json.dumps({"type": "result", "status": "success", "usage": {"total_tokens": 70}}),
    ]
    row = run_cost.events_row(
        run_type="evening",
        summary=run_events.summarize(_agy(), lines),
        cap=1.0,
        exit_code=0,
        started=STARTED,
        now=STARTED,
        vault=vault,
        model=None,
    )
    assert row["tokens"] == 70 and not {"input_tokens", "output_tokens", "cache_read_tokens"} & set(row)


def test_read_lines_of_a_missing_file_is_nothing(tmp_path: Path) -> None:
    assert list(run_events.read_lines(tmp_path / "none.jsonl")) == []


def test_read_lines_stops_at_the_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "big.jsonl"
    path.write_text("a" * 9 + "\n" + "b" * 9 + "\n")
    monkeypatch.setattr(run_events, "MAX_READ_BYTES", 15)
    assert list(run_events.read_lines(path)) == ["a" * 9 + "\n"]


def test_an_unknown_runtime_keeps_the_transcript_measure(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_AGENT_RUNTIME", "nope")
    assert run_cost._events_runtime() is None


def test_cli_events_refuses_an_unknown_runtime(vault: Path) -> None:
    result = CliRunner().invoke(app, ["agent-runtime", "events", "--runtime", "nope", "--name", NAME])
    assert result.exit_code == 1 and "nope" in result.output


def test_cli_classify_refuses_a_log_it_cant_read(vault: Path) -> None:
    missing = vault / ".scout-logs" / "missing.log"
    result = CliRunner().invoke(app, ["agent-runtime", "classify", "--runtime", "antigravity", str(missing)])
    assert result.exit_code == 2 and "can't read" in result.output


def test_a_limit_row_for_an_unknown_runtime_names_no_provider(vault: Path) -> None:
    from scout.scripts.rate_limit_reset import write_runtime_limit_row

    resets = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)
    write_runtime_limit_row(
        vault, runtime="nope", log=vault / ".scout-logs" / "x.log", detail="quota", resets_at=resets, now=STARTED
    )
    (row,) = _tracker(vault)
    assert row["agent_runtime"] == "nope" and "provider" not in row and row["resets_at"] == "2026-12-08T20:00:00Z"


def _pipe_with(data: bytes):
    r, w = os.pipe()
    os.write(w, data)
    os.close(w)
    return os.fdopen(r, "rb")


def _closed(fd: int) -> bool:
    try:
        os.fstat(fd)
    except OSError:
        return True
    return False


def test_the_tee_keeps_draining_when_both_copies_fail(tmp_path: Path) -> None:
    """A full disk (here: fds that can't be written) stops each copy, never the draining (exec._tee)."""
    target = tmp_path / "ro.txt"
    target.write_text("")
    out_fd = os.open(target, os.O_RDONLY)
    events_fd = os.open(target, os.O_RDONLY)
    pipe = _pipe_with(b"one\ntwo\nthree\n")
    try:
        rt_exec._tee(pipe, out_fd, events_fd)
        assert pipe.closed and _closed(events_fd)  # the events fd is closed once, after its first failed write
    finally:
        os.close(out_fd)


def test_the_tee_with_no_events_file_copies_to_the_log(tmp_path: Path) -> None:
    out = tmp_path / "log.txt"
    out_fd = os.open(out, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        rt_exec._tee(_pipe_with(b"one\n"), out_fd, None)
    finally:
        os.close(out_fd)
    assert out.read_text() == "one\n"


def test_a_cli_that_cant_start_closes_the_events_file(vault: Path, tmp_path: Path) -> None:
    events = vault / ".scout-logs" / f"{NAME}{run_events.EVENTS_SUFFIX}"
    before = len(os.listdir("/dev/fd"))
    with pytest.raises(OSError):
        rt_exec.run_with_timeout(
            Launch(argv=(str(tmp_path / "no-such-cli"),)),
            {"PATH": "/usr/bin:/bin"},
            timeout_s=60,
            runtime_name="agy",
            events_to=events,
        )
    assert len(os.listdir("/dev/fd")) == before


# --- each denial once (#909 review S2) ---------------------------------------------------------------------------

_HOOK_ERROR = "tool call denied by pre-tool hook: [scout:kb-read-gate] people notes are not read by this phase"


def _denied_step(index: int, name: str = "read_file") -> str:
    info = {"name": name, "parameters": {"Path": "/vault/people/someone.md"}, "error": _HOOK_ERROR}
    return json.dumps(
        {"type": "step_update", "step_type": "tool", "step_index": index, "tool_name": name, "tool_info": info}
    )


def _result(*actions: dict) -> str:
    return json.dumps({"type": "result", "status": "success", "denied_actions": list(actions)})


def test_a_hook_denial_in_both_the_step_and_the_result_counts_once() -> None:
    by_index = [json.dumps({"type": "init"}), _denied_step(3), _result({"step_index": 3, "tool_name": "read_file"})]
    assert run_events.summarize(_agy(), by_index).denied == 1
    by_reason = [
        json.dumps({"type": "init"}),
        _denied_step(3),
        _result({"tool_name": "read_file", "reason": _HOOK_ERROR}),
    ]
    assert run_events.summarize(_agy(), by_reason).denied == 1


def test_a_re_emitted_step_counts_once() -> None:
    lines = [json.dumps({"type": "init"}), _denied_step(3), _denied_step(3), _result()]
    summary = run_events.summarize(_agy(), lines)
    assert summary.tool_calls == 1 and summary.denied == 1


def test_the_runtimes_own_refusals_still_count_beside_the_hooks() -> None:
    lines = [
        json.dumps({"type": "init"}),
        _denied_step(3),
        _result(
            {"tool_name": "read_file", "reason": _HOOK_ERROR},
            {"tool_name": "run_command", "reason": "permission denied"},
            {"step_index": 9, "tool_name": "read_file"},
        ),
    ]
    assert run_events.summarize(_agy(), lines).denied == 3  # the hook's once, plus the two agy refused itself


def test_a_retry_starts_its_own_count() -> None:
    """A step index of an earlier attempt isn't the retry's: both attempts' denials count."""
    lines = [json.dumps({"type": "init"}), _denied_step(3), json.dumps({"type": "init"}), _denied_step(3), _result()]
    summary = run_events.summarize(_agy(), lines)
    assert summary.attempts == 2 and summary.denied == 2 and summary.tool_calls == 2
