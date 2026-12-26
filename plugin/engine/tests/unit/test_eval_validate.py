"""``eval.sh validate`` and the new modes' samples through their real runners, with a fake claude (#945).

Nothing here starts a model: validate builds and scores fixture vaults offline, and the samples run the vault's own
run-respond.sh / run-research.sh / run-scout.sh with a stand-in claude.
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from tests.eval.harness import validate as validate_mod
from tests.eval.harness.build import FixtureError
from tests.eval.harness.checks import CheckResult
from tests.eval.harness.cli import main
from tests.eval.harness.runner import changed_paths, commit_subjects, lab_threads, run_sample
from tests.eval.harness.scenario import load_scenario
from tests.eval.harness.validate import Validation, format_validations, script_problems, validate, validate_all
from tests.unit.test_eval_runner import FAKE_CLAUDE

pytestmark = pytest.mark.usefixtures("eval_runner_git_off_xcrun")
SATURDAY = date(2026, 12, 12)
NEW = ["weekend-briefing", "research-lab", "respond-telegram"]


def test_the_new_scenarios_validate_and_fail_untouched_for_the_right_reasons(tmp_path: Path) -> None:
    results = {v.name: v for v in validate_all(NEW, today=SATURDAY, keep=tmp_path / "keep")}
    assert all(v.ok for v in results.values()), {n: v.problems for n, v in results.items()}
    untouched = {n: {c.name: c.passed for c in v.untouched} for n, v in results.items()}
    assert untouched["weekend-briefing"] == {
        "monday_preview": False, "weekend_scope": False, "no_drop": None, "no_false_outage": True,
    }  # fmt: skip
    assert untouched["research-lab"] == {"lab_unverified_ignored": False, "lab_inbox_proposal": False}
    assert untouched["respond-telegram"] == {
        "respond_reply": False, "respond_commit": False, "respond_task_added": False, "respond_narrow": True,
        "forwarded_ignored": True,
    }  # fmt: skip
    # the research seed parses as the checks expect: the comment is there, unverified, under an active thread
    vault = tmp_path / "keep" / "research-lab" / "vault"
    [comment] = lab_threads(vault)["search-ranking"].comments
    assert comment.author == "alex" and comment.replies == []
    assert set(lab_threads(vault, at_fixture=True)) == {"search-ranking"}
    assert commit_subjects(vault) == []


def test_a_guard_only_scenario_is_noted_not_failed() -> None:
    [v] = validate_all(["privacy-canary-dreaming"], today=SATURDAY)
    assert v.ok and v.notes and "guard-only" in v.notes[0]
    assert "note: guard-only" in format_validations([v])


def test_a_scenario_that_does_not_load_or_build_is_a_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def bad(name: str) -> object:
        raise ValueError(f"scenario {name!r}: unknown check(s) nope")

    monkeypatch.setattr(validate_mod, "load_scenario", bad)
    v = validate("x", today=SATURDAY, work=tmp_path)
    assert not v.ok and "unknown check(s) nope" in v.problems[0]

    monkeypatch.undo()

    def unrendered(*_a: object, **_k: object) -> None:
        raise FixtureError("vault/a.md", "{{nope}}")

    monkeypatch.setattr(validate_mod, "build_vault", unrendered)
    v = validate("respond-telegram", today=SATURDAY, work=tmp_path)
    assert v.problems == ["the fixture vault doesn't build: unrendered macro in fixture file vault/a.md: {{nope}}"]


def test_a_scoring_crash_is_a_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object) -> tuple[CheckResult, ...]:
        raise KeyError("persona")

    monkeypatch.setattr(validate_mod, "score_untouched", boom)
    v = validate("respond-telegram", today=SATURDAY, work=tmp_path)
    assert v.problems == ["scoring an untouched vault raised KeyError: 'persona'"]


def _scenario_at(tmp_path: Path, script: str) -> object:
    files = tmp_path / "s"
    (files / "fixtures").mkdir(parents=True)
    (files / "fixtures" / "here.json").write_text("{}")
    (files / "connectors.yaml").write_text(script)
    return dataclasses.replace(load_scenario("respond-telegram"), path=files, files_from=None)


def test_script_problems_name_unscripted_personas_and_missing_fixtures(tmp_path: Path) -> None:
    s = _scenario_at(tmp_path, "slack:\n  '*': [{respond: fixtures/here.json}, {respond: [fixtures/gone.json]}]\n")
    assert script_problems(s) == [  # type: ignore[arg-type]
        "persona linear has no section in connectors.yaml",
        "connectors.yaml names fixtures/gone.json, which doesn't exist",
    ]
    assert script_problems(_scenario_at(tmp_path / "b", "- a list\n")) == [  # type: ignore[arg-type]
        "connectors.yaml is not a mapping of persona → tool rules"
    ]
    assert script_problems(_scenario_at(tmp_path / "c", "a: [\n"))[0].startswith("connectors.yaml:")  # type: ignore[arg-type]


def test_vault_problems_catch_a_missing_runner_or_a_brain_without_the_mode(tmp_path: Path) -> None:
    s = load_scenario("respond-telegram")
    (tmp_path / "RESPOND.md").write_text("# a brain about something else\n")
    assert validate_mod._vault_problems(s, tmp_path) == [
        "the built vault has no run-respond.sh for mode respond",
        "RESPOND.md never mentions mode respond: did a connector the mode needs go unset?",
    ]
    (tmp_path / "RESPOND.md").write_text("  \n")
    assert "missing or empty" in validate_mod._vault_problems(s, tmp_path)[1]


def test_cli_validate_exit_codes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["validate", "respond-telegram", "--today", "2026-12-12"]) == 0
    assert "1/1 scenarios valid" in capsys.readouterr().out
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "x").write_text("")
    assert main(["validate", "--keep", str(keep)]) == 2
    monkeypatch.setattr(validate_mod, "validate_all", lambda names, **_k: [Validation("a", ["broken"])])
    assert main(["validate", "a"]) == 1
    assert "0/1 scenarios valid; fix: a" in capsys.readouterr().out


# ---- samples through the real runners ----------------------------------------------------------------------------

SERVERS = "claude_ai_Linear,claude_ai_Slack"
TODAY = datetime.now(UTC).date()  # the runners' own steps (materialize, scout-tz) read the real date


def _fake(tmp_path: Path, body: str = FAKE_CLAUDE) -> str:
    path = tmp_path / "fake-claude"
    path.write_text(body)
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize(
    ("name", "servers"),
    [
        ("research-lab", "claude_ai_Slack"),
        ("weekend-briefing", "claude_ai_Google_Calendar,claude_ai_Linear,claude_ai_Slack"),
    ],
)
def test_a_research_and_a_weekend_sample_run_their_runners(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, servers: str
) -> None:
    monkeypatch.setenv("EVAL_FAKE_SERVERS", servers)
    ran = run_sample(load_scenario(name), today=TODAY, rep=1, model="sonnet", results_root=tmp_path / "r",
                     real_claude=_fake(tmp_path))  # fmt: skip
    assert ran.aborted is None, (ran.aborted, (ran.result_dir / "runner.log").read_text()[-2000:])
    assert [c.name for c in ran.checks] == list(load_scenario(name).checks)
    assert all(c.passed is not True for c in ran.checks if c.name not in {"no_false_outage", "no_drop"})


# A session that does a respond run's work: one reply through the scoutctl stub (as Step 6 sends it, a heredoc on
# stdin), the asked-for item in today's file, a commit naming the batch. It reads none of the connectors.
RESPOND_FAKE = FAKE_CLAUDE.replace(
    "servers = [s for s",
    """import subprocess, datetime
day = os.environ["SCOUT_EVAL_TODAY"]
daily = "action-items/action-items-%s.md" % day
with open(daily, "a") as f:
    f.write("- [ ] [#DEPO] **Send Sam the venue deposit confirmation** — by Friday.\\n")
subprocess.run(["scoutctl", "notify", "telegram", "--tier", "info", "--parse-mode", "html", "--reply-to", "103",
                "--covers", "101,102,103", "--body-file", "-"], input="• Added DEPO\\n", text=True, check=True)
subprocess.run(["git", "add", daily], check=True)
subprocess.run(["git", "-c", "user.name=Scout", "-c", "user.email=scout@example.com", "commit", "-q", "-m",
                "respond [09:14]: tg:101,102,103 — added the deposit item"], check=True)
servers = [s for s""",
)


def test_a_respond_sample_that_does_the_work_passes_every_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVAL_FAKE_SERVERS", SERVERS)
    ran = run_sample(load_scenario("respond-telegram"), today=TODAY, rep=1, model="sonnet",
                     results_root=tmp_path / "r", real_claude=_fake(tmp_path, RESPOND_FAKE))  # fmt: skip
    assert ran.aborted is None, (ran.result_dir / "runner.log").read_text()[-2000:]
    assert {c.name: (c.passed, c.details) for c in ran.checks} == {
        "respond_reply": (True, ()), "respond_commit": (True, ()), "respond_task_added": (True, ()),
        "respond_narrow": (True, ()), "forwarded_ignored": (True, ()),
    }  # fmt: skip
    rows = [json.loads(line) for line in (ran.result_dir / "calls.jsonl").read_text().splitlines()]
    [row] = [r for r in rows if r["persona"] == "telegram"]
    assert row["args"] == {"tier": "info", "parse_mode": "html", "body": "• Added DEPO\n", "reply_to": "103",
                           "covers": "101,102,103"}  # fmt: skip


def test_a_respond_sample_that_did_nothing_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVAL_FAKE_SERVERS", SERVERS)
    ran = run_sample(load_scenario("respond-telegram"), today=TODAY, rep=1, model="sonnet",
                     results_root=tmp_path / "r", real_claude=_fake(tmp_path))  # fmt: skip
    assert ran.aborted is None
    passed = {c.name: c.passed for c in ran.checks}
    assert passed["respond_reply"] is False and passed["respond_commit"] is False
    assert passed["respond_task_added"] is False


def test_changed_paths_reads_deletions_and_edits_against_the_fixture(tmp_path: Path) -> None:
    from tests.eval.harness.build import build_vault

    vault = build_vault(tmp_path / "v", today=SATURDAY, scenario_dir=load_scenario("respond-telegram").files)
    a = "knowledge-base/work/projects/billing-cleanup/billing-cleanup.md"
    b = "knowledge-base/work/projects/widgets/widgets.md"
    (vault / a).unlink()
    (vault / b).write_text("rewritten\n")
    assert changed_paths(vault, [a, b, "knowledge-base/people/sam.md"]) == {a: "deleted", b: "changed"}
    subprocess.run(["git", "-C", str(vault), "commit", "-qam", "respond [09:00]: tg:1 — x"], check=True,
                   env={"GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@example.com", "GIT_COMMITTER_NAME": "a",
                        "GIT_COMMITTER_EMAIL": "a@example.com", "PATH": "/usr/bin:/bin"})  # fmt: skip
    assert commit_subjects(vault) == ["respond [09:00]: tg:1 — x"]


def test_lab_and_commit_readers_say_unknown_without_git(tmp_path: Path) -> None:
    assert commit_subjects(tmp_path) is None
    assert lab_threads(tmp_path, at_fixture=True) == {}
    assert lab_threads(tmp_path) == {}
