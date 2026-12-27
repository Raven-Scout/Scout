"""The briefing quality test's own parts: generated days, answer keys, cuts and scoring. No model runs here."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.eval.briefing_quality import arms, days, grade, weeks
from tests.eval.harness.dates import UNRENDERED

KINDS = {"action", "conflict", "closed", "keep", "say", "watch", "unowned"}


def _tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): p.read_text(encoding="utf-8") for p in sorted(root.rglob("*")) if p.is_file()}


@pytest.mark.parametrize("name", sorted(days.DAYS))
def test_committed_scenario_is_what_days_py_writes(name: str, tmp_path: Path) -> None:
    written = days.write(days.DAYS[name], tmp_path)
    assert _tree(written) == _tree(days.SCENARIOS / written.name), "run python -m tests.eval.briefing_quality.days"


def test_every_day_has_a_key_and_every_key_a_day() -> None:
    assert {p.stem for p in grade.KEYS.glob("*.yaml")} == set(days.DAYS)


@pytest.mark.parametrize("name", sorted(days.DAYS))
def test_key_is_complete(name: str) -> None:
    key = grade.load_key(name)
    ids = [i["id"] for i in [*key["items"], *key["avoid"]]]
    assert key["day"] == name
    assert len(ids) == len(set(ids))
    assert {i["kind"] for i in key["items"]} <= KINDS
    assert set(key["lead"]) <= {i["id"] for i in key["items"]}
    assert not UNRENDERED.search(grade.key_text(key))


def test_cut_takes_a_section_with_its_subsections_and_leaves_code_alone() -> None:
    code = "```\n## Gone in code\n```\n"
    text = f"# A\none\n## Gone now\ntwo\n### Under it\nthree\n{code}## Stays\nfour\n{code}"
    left, gone = arms.cut(text, ("Gone",))
    assert gone == ["Gone now"]
    assert left == f"# A\none\n## Stays\nfour\n{code}"


def test_every_cut_still_matches_scouts_instructions() -> None:
    phases = Path(days.__file__).resolve().parents[4] / "phases"
    heads = [
        line.lstrip("#").strip().replace("{{INSTANCE_NAME}}", "Scout")
        for p in phases.rglob("*.md")
        for line in p.read_text(encoding="utf-8").splitlines()
        if line.startswith("#")
    ]
    for name, patterns in arms.CUTS.items():
        for pattern in patterns:
            assert arms.cut("".join(f"# {h}\n" for h in heads), (pattern,))[1], (
                f"{name}: no section is called {pattern!r}"
            )


def test_readable_hides_the_run_and_the_product() -> None:
    text = (
        "Scout is done. <obsidian://open?vault=Scout&file=x|Today's list> in /tmp/r/abcd1234/vault/x.md <!-- scout -->"
    )
    assert grade.readable(text, "abcd1234") == "assistant is done. Today's list in (the list) "


def _grades(key: dict[str, Any], message: float) -> dict[str, Any]:
    return {
        "items": {i["id"]: {"message": message, "list": 1} for i in key["items"]},
        "avoid": {a["id"]: {"message": False, "list": False, "quote": ""} for a in key["avoid"]},
        "lead": True, "false": [],
    }  # fmt: skip


def test_check_names_what_a_grader_left_out() -> None:
    key = grade.load_key("quiet")
    good = _grades(key, 1)
    assert grade.check({"A": good}, key, ["A"]) == []
    del good["items"]["docs"]
    assert grade.check({"A": good}, key, ["A", "B"]) == ["A: docs", "B: missing"]


def test_score_averages_the_graders_and_leaves_keep_items_out_of_the_message(tmp_path: Path) -> None:
    root, out = tmp_path / "runs", tmp_path / "grades"
    (root / "served" / "abcd1234").mkdir(parents=True)
    row = {"id": "abcd1234", "day": "quiet", "arm": "plain", "rep": 1, "model": "m"}
    (root / "served" / "runs.json").write_text(json.dumps([row]), encoding="utf-8")
    call = {"tool": "slack_send_message", "args": {"message": "three words here"}}
    (root / "served" / "abcd1234" / "calls.jsonl").write_text(json.dumps(call) + "\n", encoding="utf-8")
    key = grade.load_key("quiet")
    letters = {}
    for n, value in ((1, 1), (2, 0.5)):
        (out / f"quiet-{n}").mkdir(parents=True)
        given = _grades(key, value)
        given["items"]["docs"]["message"] = 0  # a "keep" item: no fault when only the list has it
        (out / f"quiet-{n}" / "grades.json").write_text(json.dumps({"A": given}), encoding="utf-8")
        letters[f"quiet-{n}"] = {"A": "abcd1234"}
    (out / "letters.json").write_text(json.dumps(letters), encoding="utf-8")
    result = grade.score(root, out)
    (run,) = result["runs"]
    assert (run["message"], run["both"], run["message_words"], run["list_words"]) == (0.75, 1, 3, 0)
    assert 0 < result["agreement"] < 1
    assert "| m | plain | 1 | 0.75 | 1.00 |" in grade.table(result)


def test_more_outputs_than_letters_is_an_error() -> None:
    assert grade.lettered(["x", "y"]) == {"A": "x", "B": "y"}
    with pytest.raises(SystemExit, match="27 outputs"):
        grade.lettered([str(n) for n in range(27)])


STORIES = sorted(p.stem for p in weeks.WEEKS.glob("*.yaml"))
WEEK_KINDS = {"promise", "reversed", "waiting", "thread", "told", "open", "today"}


@pytest.mark.parametrize("name", STORIES)
def test_story_keys_are_complete(name: str) -> None:
    keys = weeks.story(name)["keys"]
    assert keys and set(keys) <= set(weeks.MORNINGS)
    for key in keys.values():
        ids = [i["id"] for i in [*key["items"], *key["avoid"]]]
        assert len(ids) == len(set(ids))
        assert {i["kind"] for i in key["items"]} <= WEEK_KINDS
        assert {"today"} < {i["kind"] for i in key["items"]}, "a scored morning needs both old and new items"


@pytest.mark.parametrize("name", STORIES)
def test_a_morning_shows_nothing_from_later(name: str) -> None:
    for today in weeks.MORNINGS:
        told = [line for line in weeks.facts(name, today).splitlines() if line.lstrip().startswith("- ")]
        slack = "\n".join(told)
        for when, _, m in weeks.messages(weeks.story(name)["messages"]):
            for x in (m, *m.replies):
                day, clock = x.when.split()
                if (int(day), clock) >= (today, "07:30"):
                    assert f"{x.when}, " not in slack, f"{name} {today}: {x.text} ({when})"
