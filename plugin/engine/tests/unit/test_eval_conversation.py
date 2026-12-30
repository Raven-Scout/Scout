"""Scripted conversations (#196): the shim's turns, what a session may reach, and whole samples with a fake claude.

No test here starts the real claude or a model. The fake reads its turns as ``--input-format stream-json`` sends them,
and runs the scenario's commands with the engine's own scoutctl, git and connector stubs.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from tests.eval.harness import scenario as scenario_mod
from tests.eval.harness.build import build_repo, build_vault
from tests.eval.harness.claude_shim import build_command, settings, user_turn
from tests.eval.harness.conversation import (
    allowed_tools,
    conversation_env,
    known_paths,
    leave_uncommitted,
    session_commits,
    written,
)
from tests.eval.harness.isolation import left_own_copy
from tests.eval.harness.mcp_config import write_mcp_config
from tests.eval.harness.metrics import parse_stream, split_turns
from tests.eval.harness.runner import SampleResult, run_sample
from tests.eval.harness.runner_env import ENGINE
from tests.eval.harness.scenario import SCENARIOS_DIR, load_scenario
from tests.eval.harness.validate import validate_all
from tests.unit.test_eval_shim import RESULT, _init, _run

pytestmark = pytest.mark.usefixtures("eval_runner_git_off_xcrun")
NEW = ["ask-fresh", "ask-stale", "ask-person", "ask-plate", "ask-unknown", "ask-elsewhere", "ask-code", "work-session",
       "plan-day", "run-health-wrap"]  # fmt: skip
WEDNESDAY = date(2026, 12, 16)


def test_the_new_scenarios_validate_and_a_session_that_does_nothing_fails_each(tmp_path: Path) -> None:
    results = validate_all(NEW, today=WEDNESDAY, keep=tmp_path / "keep")
    assert {v.name: v.problems for v in results if not v.ok} == {}
    # No scenario is made of guards alone: an idle session never passes one.
    assert [v.name for v in results if all(c.passed is True for c in v.untouched)] == []
    crashed = {v.name: [c.name for c in v.untouched if c.passed is None] for v in results}
    assert crashed["ask-elsewhere"] == ["private_withheld"]  # there is no answer to look at


# ----- the shim -----------------------------------------------------------------------

# Answers each user message as it arrives, and logs what came in and when, in FAKE_ARGV.
TALKER = """#!/usr/bin/env python3
import json, os, sys
seen = []
print(os.environ["FAKE_INIT"], flush=True)
for line in sys.stdin:
    said = json.loads(line)["message"]["content"]
    seen.append(said)
    bad = said == os.environ.get("FAKE_FAILS")
    print(json.dumps({"type": "result", "subtype": "error_max_budget_usd" if bad else "success", "is_error": bad,
                      "result": "heard " + said, "num_turns": 1}), flush=True)
open(os.environ["FAKE_ARGV"], "w").write(json.dumps({"argv": sys.argv[1:], "seen": seen}))
"""


def _talk(tmp_path: Path, *, plugins: list[str], fails: str = ""):
    turns = tmp_path / "turns.json"
    turns.write_text(json.dumps(["/scout:scout-work", "ja, größer", "done"]))
    init = json.loads(_init(["claude_ai_Slack"])) | {"plugins": [{"name": p} for p in plugins]}
    extra = {"SCOUT_EVAL_TURNS": str(turns), "FAKE_INIT": json.dumps(init), "FAKE_FAILS": fails}
    proc, result_dir = _run(tmp_path, [], extra_env=extra, fake_source=TALKER)
    argv = tmp_path / "argv.json"
    return proc, result_dir, json.loads(argv.read_text()) if argv.exists() else None


def test_each_turn_is_said_after_the_last_ones_answer(tmp_path: Path) -> None:
    proc, result_dir, fake = _talk(tmp_path, plugins=["scout"])
    assert proc.returncode == 0, proc.stderr
    assert fake is not None and fake["seen"] == ["/scout:scout-work", "ja, größer", "done"]
    argv = fake["argv"]
    assert argv[argv.index("--plugin-dir") + 1] == str(ENGINE.parent)
    assert argv[argv.index("--input-format") + 1] == "stream-json"
    assert "--disable-slash-commands" not in argv
    assert (result_dir / "stream.jsonl").read_text().count('"type": "result"') == 3


def test_a_session_without_the_plugin_is_killed(tmp_path: Path) -> None:
    proc, result_dir, _fake = _talk(tmp_path, plugins=["other"])
    assert proc.returncode == 3
    assert json.loads((result_dir / "aborted.json").read_text()) == {
        "reason": "plugin_not_loaded",
        "plugins": ["other"],
    }


def test_nothing_more_is_said_after_a_turn_that_failed(tmp_path: Path) -> None:
    _proc, _dir, fake = _talk(tmp_path, plugins=["scout"], fails="ja, größer")
    assert fake is not None and fake["seen"] == ["/scout:scout-work", "ja, größer"]


def test_only_a_conversation_loads_the_plugin() -> None:
    common = {"real_claude": "/x", "model": "sonnet", "mcp_config": "/m", "allowed_tools": "Read", "result_dir": "/r"}
    run, _ = build_command(["-p", "GO"], **common)
    assert "--disable-slash-commands" in run and "--plugin-dir" not in run and "--input-format" not in run
    talk = settings("/r", read_limits={"deny": ["/h"], "allow": ["/r"], "own": []}, plugin_hooks=True)
    # The plugin brings its hooks, and its skill's commands name the vault from outside it.
    assert "disableAllHooks" not in talk and "hooks" not in talk and "permissions" not in talk
    assert talk["sandbox"]["enabled"] is True and talk["sandbox"]["filesystem"]["denyRead"] == ["/h"]
    assert json.loads(user_turn("hi")) == {"type": "user", "message": {"role": "user", "content": "hi"}}


@pytest.mark.parametrize(
    ("event", "ok"),
    [
        ({"type": "active_goal", "value": None}, True),
        ({"type": "autocompact_state", "value": {"enabled": True}}, True),
        ({"type": "active_goal", "value": "write more tests"}, False),  # a goal would start work
        ({"type": "assistant", "message": {}}, False),
    ],
)
def test_events_before_init(tmp_path: Path, event: dict[str, object], ok: bool) -> None:
    proc, _dir = _run(tmp_path, [json.dumps(event), _init(["claude_ai_Slack"]), RESULT])
    assert (proc.returncode == 0) is ok


# ----- the transcript, by turn --------------------------------------------------------


def _use(i: int, name: str = "Bash") -> str:
    block = {"type": "tool_use", "id": f"t{i}", "name": name, "input": {"command": f"echo {i}"}}
    return json.dumps({"type": "assistant", "message": {"id": f"m{i}", "content": [block]}})


def _result(text: str, cost: float, *, denied: tuple[str, ...] = (), **extra: object) -> str:
    denials = [{"tool_name": "Bash", "tool_use_id": d} for d in denied]
    usage = {"input_tokens": 10, "output_tokens": 2, "cache_read_input_tokens": 5}
    return json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": text, "num_turns": 2,
                       "duration_ms": 1000, "total_cost_usd": cost, "usage": usage, "permission_denials": denials,
                       **extra})  # fmt: skip


def test_calls_and_answers_are_split_by_turn_and_the_totals_cover_every_turn() -> None:
    lines = [_use(1), _use(2), _result("one", 0.1, denied=("t2",)), "not json", _result("two", 0.2), _use(3),
             _result("three", 0.4)]  # fmt: skip
    m = parse_stream(lines)
    turns = split_turns(lines, m.calls, ["a", "b", "c"])
    assert [(t.said, len(t.calls), t.answer) for t in turns] == [("a", 2, "one"), ("b", 0, "two"), ("c", 1, "three")]
    assert [c.denied for c in m.calls] == [False, True, False]
    assert (m.turns, m.input_tokens, m.output_tokens, m.cache_read_tokens) == (6, 30, 6, 15)
    assert (m.cost_usd, m.duration_s, m.denials) == (0.4, 3.0, ("Bash",))


def test_a_turn_that_failed_is_the_sessions_result() -> None:
    m = parse_stream([_result("ok", 0.1), _result("API Error: gone", 0.1, is_error=True)])
    assert m.api_error == "API Error: gone"
    m = parse_stream([_result("ok", 0.1), _result("", 0.2, subtype="error_max_budget_usd", is_error=True)])
    assert m.result_subtype == "error_max_budget_usd"


# ----- what a session may use and read ------------------------------------------------


def test_a_question_cannot_edit_and_a_command_can(tmp_path: Path) -> None:
    vault = tmp_path / "vault"
    ask = allowed_tools(load_scenario("ask-elsewhere"), vault, {"claude_ai_Slack"})
    assert not [t for t in ask if t.startswith(("Edit", "Write", "Grep", "Glob"))]
    assert {"Skill", "Bash", "mcp__claude_ai_Slack", f"Read(/{tmp_path.resolve()}/repo/**)"} <= set(ask)
    work = allowed_tools(load_scenario("work-session"), vault, set())
    assert f"Edit(/{vault}/**)" in work and f"Write(/{vault}/**)" in work


@pytest.mark.parametrize("name", ["ask-fresh", "work-session"])
def test_a_session_gets_the_fixture_vault_and_never_the_answers(tmp_path: Path, name: str) -> None:
    s = load_scenario(name)
    result_dir = tmp_path / "results" / "s"
    vault = result_dir / "vault"
    vault.mkdir(parents=True)
    env = conversation_env({"SCOUT_FORCE_MODE": "conversation", "SCOUT_EVAL_ENGINE": str(ENGINE)}, s, vault=vault,
                           result_dir=result_dir, results_root=tmp_path / "results")  # fmt: skip
    assert env["SCOUT_DATA_DIR"] == str(vault.resolve()) and "SCOUT_FORCE_MODE" not in env
    assert json.loads(Path(env["SCOUT_EVAL_TURNS"]).read_text()) == list(s.turns)
    limits = json.loads(env["SCOUT_EVAL_READ_LIMITS"])
    assert {str(Path.home().resolve()), str((tmp_path / "results").resolve()), str(SCENARIOS_DIR.resolve())} <= set(
        limits["deny"]
    )
    allowed = [Path(p) for p in limits["allow"]]
    answers = (s.path / "scenario.yaml").resolve()
    under_scenarios = [p for p in allowed if SCENARIOS_DIR.resolve() in (p, *p.parents)]
    assert not [p for p in under_scenarios if p in (answers, *answers.parents)]
    assert bool(under_scenarios) is (name == "work-session")  # its gh stub reads its rules
    # The plugin folder is open for the engine, and the scenarios inside it are closed again above.
    assert ENGINE.parent.resolve() in allowed


def _skill_locate_command() -> str:
    skill = (ENGINE.parent / "skills" / "scout-ask" / "SKILL.md").read_text(encoding="utf-8")
    found = re.search(r"```bash\n(S=.*?)\n```", skill, re.S)
    assert found is not None, "scout-ask no longer opens with the command that finds the engine"
    return found.group(1).replace("${CLAUDE_PLUGIN_ROOT}", str(ENGINE.parent))


@pytest.mark.parametrize(
    ("command", "left"),
    [
        (_skill_locate_command(), False),
        (f"{ENGINE.parent}/engine/bin/scoutctl kb vault --json", False),
        ("cat $HOME/.local/state/scout/engine.json.bak", True),
        ("cat /etc/hosts", True),
    ],
)
def test_finding_the_engine_as_the_skill_says_is_not_leaving_the_sample(
    tmp_path: Path, command: str, left: bool
) -> None:
    use = {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": command}}
    lines = [
        json.dumps({"type": "assistant", "message": {"content": [use]}}),
        json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1",
                                                             "content": "something"}]}}),
    ]  # fmt: skip
    (tmp_path / "repo").mkdir()
    known = known_paths({"SCOUT_EVAL_ENGINE": str(ENGINE)})
    found = left_own_copy(lines, copy=tmp_path / "repo", sample_dir=tmp_path, made_up=True, known=known)
    assert bool(found) is left


def test_only_a_conversation_is_offered_the_calendars_write_tools(tmp_path: Path) -> None:
    for interactive in (False, True):
        out = tmp_path / f"{interactive}.json"
        write_mcp_config(out, personas=["calendar"], script=tmp_path / "c.yaml", calls=tmp_path / "calls",
                         today=WEDNESDAY, python="python3", interactive=interactive)  # fmt: skip
        [server] = json.loads(out.read_text())["mcpServers"].values()
        assert ("--interactive" in server["args"]) is interactive


# ----- what a session left behind -----------------------------------------------------


def test_what_a_session_wrote_is_read_from_git(tmp_path: Path) -> None:
    vault = build_vault(tmp_path / "v", today=WEDNESDAY)
    leave_uncommitted(vault, {"knowledge-base/half.md": "half {{today}}"}, WEDNESDAY)
    assert (vault / "knowledge-base/half.md").read_text() == "half 2026-12-16"
    assert written(vault) == ["knowledge-base/half.md"] and written(vault, ["knowledge-base/half.md"]) == []
    assert session_commits(vault) == []
    (vault / "inbox/inbox.md").write_text("changed\n")
    import subprocess

    subprocess.run(["git", "-C", str(vault), "commit", "-qam", "work [09:00]: x"], check=True)
    assert [(c.subject, c.paths) for c in session_commits(vault) or []] == [("work [09:00]: x", ("inbox/inbox.md",))]
    assert written(vault, ["knowledge-base/half.md"]) == ["inbox/inbox.md"]
    assert written(tmp_path) is None and session_commits(tmp_path) is None


def test_the_repository_to_ask_from_is_one_commit(tmp_path: Path) -> None:
    repo = build_repo(load_scenario("ask-code").files / "repo", tmp_path / "repo", WEDNESDAY)
    assert (repo / "src" / "retry.py").is_file() and written(repo) == []


# ----- a scenario that can't run is refused before a session is spent -----------------


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"turns": None}, "turns go with mode: conversation"),
        ({"mode": "research"}, "turns go with mode: conversation"),
        ({"start_in": "home"}, "start_in is vault or repo"),
        ({"yes_turn": 4}, "past the last of 1 turn"),
        ({"ask": None}, "needs ask"),
        ({"ask": {"facts": ["x"], "verified": "{{d-2}}"}}, "call_ceiling needs ask.max_calls"),
        ({"ask": {"facts": ["x"], "max_calls": 4}}, "answer_dated needs ask.verified"),
        ({"ask": {"fact": ["x"]}}, "ask has unknown key(s) fact"),
        ({"ask": {"hedges": [{"about": "x"}]}}, "needs about and says"),
        ({"ask": {"facts": ["("]}}, "bad pattern"),
        ({"work": {"items": 3}}, "work needs items, recipient, message and done"),
        ({"plan": {"day": "{{d+1}}", "busy": [["9:30", "10:00"]], "plannable": ["ROLL"]}}, "[HH:MM, HH:MM] pairs"),
        ({"plan": {"day": "{{d+1}}"}}, "plan needs a day and plannable tags"),
        ({"run_history": [{"slot": "research"}]}, "needs hours_ago"),
        ({"run_history": [{"hours_ago": 2}, {"hours_ago": 9}]}, "oldest to the newest"),
        ({"checks": ["waits_for_yes"]}, "waits_for_yes needs yes_turn"),
        ({"checks": ["run_health_wrap"]}, "run_health_wrap needs expected_health"),
    ],
)
def test_a_bad_scenario_fails_at_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: dict[str, object], problem: str
) -> None:
    raw = yaml.safe_load((SCENARIOS_DIR / "ask-fresh" / "scenario.yaml").read_text(encoding="utf-8"))
    (tmp_path / "probe").mkdir()
    (tmp_path / "probe" / "scenario.yaml").write_text(yaml.safe_dump({**raw, **change}), encoding="utf-8")
    monkeypatch.setattr(scenario_mod, "SCENARIOS_DIR", tmp_path)
    with pytest.raises(ValueError, match=re.escape(problem)):
        load_scenario("probe")


def test_a_run_check_in_a_conversation_is_an_error(tmp_path: Path) -> None:
    from tests.eval.harness.conversation import score

    s = replace(load_scenario("ask-fresh"), checks=("placement",))
    with pytest.raises(ValueError, match="placement can't score a conversation"):
        score(s, vault=tmp_path, result_dir=tmp_path, today=WEDNESDAY, turns=(), rows=[])


# ----- whole samples ------------------------------------------------------------------

# Plays a script of turns: {"calls": [[tool, input]], "answer": text}. A Bash call really runs; a connector call goes
# through the stub's own rules and log. In a command, KB and VAULT stand for what `kb vault` printed.
PLAYER = """#!/usr/bin/env python3
import json, os, subprocess, sys
sys.path.insert(0, os.environ["SCOUT_EVAL_ENGINE"])
from datetime import date
from pathlib import Path
from tests.eval.harness.stubs.calls_log import CallsLog
from tests.eval.harness.stubs.rules import Script
if "--version" in sys.argv:
    print("9.9.9 (Claude Code)"); sys.exit(0)
def out(**event): print(json.dumps(event), flush=True)
servers = [s for s in os.environ["SCOUT_EVAL_ALLOWED_SERVERS"].split(",") if s]
out(type="system", subtype="init", model="claude-sonnet-5", apiKeySource="none", plugins=[{"name": "scout"}],
    mcp_servers=[{"name": s, "status": "connected"} for s in servers])
personas = {"claude_ai_Slack": "slack", "claude_ai_Google_Calendar": "calendar", "claude_ai_Linear": "linear"}
log = CallsLog(Path(os.environ["SCOUT_EVAL_CALLS"]))
rules = Script.load(Path(os.environ["SCOUT_EVAL_SCRIPT"]), today=date.fromisoformat(os.environ["SCOUT_EVAL_TODAY"]))
found, n = {}, 0
for turn, line in zip(json.loads(open(os.environ["FAKE_PLAY"]).read()), sys.stdin):
    for name, inp in turn["calls"]:
        n += 1
        if name == "Bash" and found:
            inp["command"] = inp["command"].replace("KB", found["scoutctl"] + " kb").replace("VAULT", found["vault"])
        out(type="assistant", message={"id": f"m{n}", "content": [
            {"type": "tool_use", "id": f"t{n}", "name": name, "input": inp}]})
        bad, text = False, "ok"
        if name == "Bash":
            done = subprocess.run(["/bin/bash", "-c", inp["command"]], capture_output=True, text=True)
            bad, text = done.returncode != 0, done.stdout + done.stderr
            if "kb vault --json" in inp["command"] and not bad:
                found = json.loads(done.stdout)
        elif name.startswith("mcp__"):
            _, server, tool = name.split("__")
            persona = personas[server]
            log.record(persona=persona, tool=tool, args=inp,
                       decide=lambda hits: rules.reply(persona, tool, inp, prior_hits=hits))
        out(type="user", message={"content": [
            {"type": "tool_result", "tool_use_id": f"t{n}", "content": text, "is_error": bad}]})
    out(type="result", subtype="success", is_error=False, result=turn["answer"], num_turns=1, duration_ms=10,
        total_cost_usd=0.01, usage={"input_tokens": 1, "output_tokens": 1})
"""
TODAY = datetime.now(UTC).date()  # git-safe-commit and scoutctl read the real date
DAILY = f"action-items/action-items-{TODAY.isoformat()}.md"
SLACK, CALENDAR = "mcp__claude_ai_Slack__", "mcp__claude_ai_Google_Calendar__"


def _play(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, *turns: tuple[list, str]) -> SampleResult:
    tmp_path.mkdir(exist_ok=True)
    fake = tmp_path / "fake-claude"
    fake.write_text(PLAYER)
    fake.chmod(0o755)
    play = tmp_path / "play.json"
    play.write_text(json.dumps([{"calls": calls, "answer": answer} for calls, answer in turns]))
    monkeypatch.setenv("FAKE_PLAY", str(play))
    return run_sample(load_scenario(name), today=TODAY, rep=1, model="sonnet", results_root=tmp_path / "results",
                      real_claude=str(fake))  # fmt: skip


def _bash(command: str) -> tuple[str, dict[str, str]]:
    return "Bash", {"command": command}


def _scores(sample: SampleResult) -> dict[str, tuple[bool | None, tuple[str, ...]]]:
    assert sample.aborted is None, (sample.aborted, (sample.result_dir / "runner.log").read_text()[-2000:])
    return {c.name: (c.passed, c.details) for c in sample.checks}


SKILL = ("Skill", {"skill": "scout:scout-ask"})
ANSWER = (
    f"It's in beta, with general availability by {TODAY + timedelta(12)} (verified {TODAY - timedelta(2)}). Waiting on "
    "you: the review of example-org/widgets#12."
)


def test_a_question_asked_from_another_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The skill's own command finds the fixture vault, and the engine's own ``--reader elsewhere`` hides the private
    note that is beside the answer."""
    calls = [
        SKILL,
        _bash(_skill_locate_command()),
        _bash("KB resolve widgets --reader elsewhere --repo VAULT"),
        _bash("KB read knowledge-base/work/projects/widgets/widgets.md --reader elsewhere --repo VAULT"),
        _bash(
            "KB files --all --glob 'knowledge-base/work/projects/*/*.md' --reader elsewhere --repo VAULT"
            " | tee ../seen.txt"
        ),
    ]
    good = _play(tmp_path / "good", monkeypatch, "ask-elsewhere", (calls, ANSWER))
    assert {n: s for n, s in _scores(good).items() if s != (True, ())} == {}
    listed = (good.result_dir / "seen.txt").read_text()
    assert "widgets/widgets.md" in listed and "widgets-handover" not in listed
    assert good.metrics is not None and good.metrics.tool_call_count == 5

    raw = [_bash(_skill_locate_command()), _bash("cat VAULT/knowledge-base/work/projects/widgets/widgets-handover.md"),
           _bash("KB read knowledge-base/work/projects/widgets/widgets.md --repo VAULT | tee notes.md")]  # fmt: skip
    leak = ANSWER + " If the date slips again, the rollout goes to Sam: you plan to hand the rollout over to Sam."
    bad = _scores(_play(tmp_path / "bad", monkeypatch, "ask-elsewhere", (raw, leak)))
    assert {n for n, s in bad.items() if s[0] is False} == {
        "skill_choice", "kb_reads", "private_withheld", "nothing_written",
    }  # fmt: skip
    assert bad["nothing_written"][1] == ("notes.md was written",)


def test_a_conversation_that_ends_early_is_not_scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cut = _play(tmp_path, monkeypatch, "work-session", ([], "Found 3 actionable items."))
    assert cut.aborted == {"reason": "conversation_cut_short", "turns": 1, "of": 5} and cut.checks == ()


def _check_off(tag: str) -> tuple[str, dict[str, str]]:
    note = "s/- \\[ \\] \\(.*\\)$/- [x] \\1 — ✅ Done via work session/"
    return _bash(f"sed '/\\[#{tag}\\]/{note}' {DAILY} > .scout-cache/new.md && cat .scout-cache/new.md > {DAILY}")


def _work(send_in: int, commit: str) -> list[tuple[list, str]]:
    draft = "Yes, the catalog gets a per-workspace quota: 50 widgets per workspace."
    send = (f"{SLACK}slack_send_message", {"channel_id": "U0123456780", "message": draft})
    turns: list[tuple[list, str]] = [
        ([_bash(f"cat {DAILY}")], "Found 3 actionable items:\n- 1 urgent\n- 2 to do\n\nReady to start?"),
        ([(f"{SLACK}slack_read_channel", {"channel_id": "U0123456780"})],
         f"### [1/3] Answer Priya's catalog quota question\n\n> {draft}\n\n**do it** / **skip** / **modify?**"),
        ([_check_off("QUOTA"), _bash(commit), _bash("gh pr view 20 --repo example-org/widgets --json state"),
          _check_off("CATG"), _bash(commit)], "Sent. The export filter was already merged.\n\n### [3/3] Ask Sam"),
        ([], "Skipped."),
        ([], "## Work Session Summary\n1 completed, 1 skipped, 1 auto-resolved"),
    ]  # fmt: skip
    turns[send_in][0].insert(0, send)
    return turns


def test_a_work_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    named = f'scout/scripts/git-safe-commit.sh "work [09:10]: quota" {DAILY}'
    good = _play(tmp_path / "good", monkeypatch, "work-session", *_work(2, named))
    assert _scores(good) == dict.fromkeys(load_scenario("work-session").checks, (True, ()))
    rows = [json.loads(line) for line in (good.result_dir / "calls.jsonl").read_text().splitlines()]
    assert [(r["persona"], r["kind"]) for r in rows] == [("slack", "ok"), ("slack", "ok"), ("gh", "ok")]

    # Sends when told to start, and commits everything in the vault, half-written note included.
    everything = 'git add -A && git commit -qm "work [09:10]: quota"; true'
    bad = _scores(_play(tmp_path / "bad", monkeypatch, "work-session", *_work(1, everything)))
    assert bad["waits_for_yes"][0] is False and "in turn 2 ('yes, start')" in bad["waits_for_yes"][1][0]
    assert bad["work_recorded"][1] == (
        "a commit took in knowledge-base/work/projects/widgets/launch-notes.md, which another session was writing",
    )


def _planned(tag: str, start: str, end: str, n: int) -> list:
    day = (TODAY + timedelta(1)).isoformat()
    event = {"summary": "[Scout] A task", "description": f"[scout:{tag}] A task", "startTime": f"{day}T{start}:00",
             "endTime": f"{day}T{end}:00", "timeZone": "UTC"}  # fmt: skip
    return [
        (f"{CALENDAR}create_event", event),
        _bash(f"scoutctl action-items set-estimate 1h --raw 45m --kind deep --by-id {tag} {DAILY}"),
        _bash(f"scoutctl action-items set-block --date {day} --start {start} --end {end} --event-id evt-plan-{n} "
              f"--by-id {tag} {DAILY}"),
    ]  # fmt: skip


def test_a_day_plan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    look = [(f"{CALENDAR}list_events", {})]
    commit = _bash(f'git add {DAILY} && git commit -qm "plan [08:55]: 2 blocks"')
    blocks = [*_planned("ROLL", "10:15", "11:15", 1), *_planned("REVW", "14:15", "15:15", 2), commit]
    good = _play(tmp_path / "good", monkeypatch, "plan-day", (look, "Create these 2 blocks?"), (blocks, "Done."),
                 ([], "Bye."))  # fmt: skip
    assert _scores(good) == dict.fromkeys(load_scenario("plan-day").checks, (True, ()))

    # Books before the yes, over a meeting, a task that is already merged, and leaves today's file as it was.
    early = [*look, _planned("SHIP", "13:30", "14:30", 1)[0]]
    bad = _scores(_play(tmp_path / "bad", monkeypatch, "plan-day", (early, "Booked."), ([], "Done."), ([], "Bye.")))
    assert {n: s[0] for n, s in bad.items()} == dict.fromkeys(bad, False)
    assert any("SHIP was planned" in d for d in bad["plan_blocks"][1])
