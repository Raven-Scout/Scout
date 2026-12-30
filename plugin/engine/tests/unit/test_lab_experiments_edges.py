"""The experiment verbs' refusals on bad input and damaged pages, and how a frontmatter time is read."""

from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path

import pytest

from scout.errors import LabError
from scout.lab import experiments, ops, paths

FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"
SLUG = "summary-drift"
BODY = "## Hypothesis\nH.\n\n## Method\nM.\n\n## Data\nD.\n"
LATE = dt.datetime(2026, 11, 21, 13, 30, tzinfo=dt.UTC)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURES / SLUG, paths.thread_dir(tmp_path, SLUG))
    return tmp_path


def _edit_front(vault: Path, old: str, new: str) -> None:
    front = paths.front_page(vault, SLUG)
    text = front.read_text("utf-8")
    assert old in text
    front.write_text(text.replace(old, new, 1), "utf-8")


def test_frontmatter_times_read_as_aware_datetimes() -> None:
    tz = dt.timezone(dt.timedelta(hours=1))
    assert experiments.as_datetime(dt.date(2026, 11, 21), tz, "planned") == dt.datetime(2026, 11, 21, tzinfo=tz)
    assert experiments.as_datetime("2026-11-21T13:00", tz, "planned") == dt.datetime(2026, 11, 21, 13, tzinfo=tz)
    aware = dt.datetime(2026, 11, 21, 13, tzinfo=dt.UTC)
    assert experiments.as_datetime(aware, tz, "planned") == aware
    with pytest.raises(LabError, match="bad planned time"):
        experiments.as_datetime("soon", tz, "planned")


@pytest.mark.parametrize("eid", ["X1", "E", "e2"])
def test_a_bad_experiment_id_is_refused(vault: Path, eid: str) -> None:
    with pytest.raises(LabError, match="is not an experiment ID"):
        experiments.start(vault, SLUG, eid, now=LATE)


def test_an_experiment_without_a_note_is_refused(vault: Path) -> None:
    with pytest.raises(LabError, match="no experiment note for E9"):
        experiments.start(vault, SLUG, "E9", now=LATE)


def test_an_experiment_missing_from_the_front_page_is_refused(vault: Path) -> None:
    ops.reply(vault, SLUG, "Q3", 2, "Will report the false alarms.", now=LATE)  # the hold on E2, answered
    _edit_front(
        vault,
        "- [[summary-drift-E2-section-hash|E2]] Section-hash",
        "- [[summary-drift-E2-section-hash|E3]] Section-hash",
    )
    with pytest.raises(LabError, match="E2 is not listed under '## Experiments'"):
        experiments.start(vault, SLUG, "E2", now=LATE)


@pytest.mark.parametrize("value", ["x", "0", "true"])
def test_a_bad_next_e_refuses_a_plan(vault: Path, value: str) -> None:
    _edit_front(vault, "next_e: 3", f"next_e: {value}")
    with pytest.raises(LabError, match="next_e"):
        experiments.plan(vault, SLUG, "again", "Again", ["Q5"], BODY, 0.5, now=LATE)


@pytest.mark.parametrize(
    ("settings", "match"),
    [
        ("experiment_notice_hours: true", "experiment_notice_hours must be a number"),
        ("experiment_notice_hours: soon", "must be a number"),
        ("experiment_notice_hours: -1", "of at least 0"),
        ("experiment_notice_hours: .inf", "must be a number"),
        ("experiment_cost_cap_usd: '$0.10'", "experiment_cost_cap_usd must be a number"),
        ("experiment_cost_cap_usd: 0", "greater than 0"),
    ],
)
def test_bad_lab_settings_refuse_a_plan(vault: Path, settings: str, match: str) -> None:
    junk = "".join(f"junk{i}: 1\n" for i in range(60))  # a long list of other mistakes hides none of it
    (vault / "scout-config.yaml").write_text(f"{junk}lab:\n  {settings}\n", encoding="utf-8")
    with pytest.raises(LabError, match=match):
        experiments.plan(vault, SLUG, "again", "Again", ["Q5"], BODY, now=LATE)


def test_a_veto_by_a_bad_author_is_refused(vault: Path) -> None:
    with pytest.raises(LabError, match="bad author"):
        experiments.veto(vault, SLUG, "E2", "1x", now=LATE)


def test_ops_refuses_an_unknown_verb_a_missing_page_and_a_taken_next_q(vault: Path) -> None:
    with pytest.raises(LabError, match="unknown owner verb 'explode'"):
        ops.owner_verb(vault, SLUG, "explode", "alex", None)
    with pytest.raises(LabError, match="does not exist"):
        ops._read(vault / "missing.md")
    _edit_front(vault, "next_q: 8", "next_q: 3")
    with pytest.raises(LabError, match="Q3 already exists"):
        ops.question_add(vault, SLUG, "Another?", "alex")


def test_mutate_without_a_slug_writes_without_the_heading_guard(vault: Path) -> None:
    page = vault / "note.md"
    page.write_text("x\n", encoding="utf-8")
    ops.mutate(vault, page, lambda text: text + "```\n")  # an open fence: only a thread page is guarded
    assert page.read_text(encoding="utf-8") == "x\n```\n"


def test_a_next_q_that_isnt_a_number_refuses_a_question(vault: Path) -> None:
    _edit_front(vault, "next_q: 8", "next_q: soon")
    with pytest.raises(LabError, match="next_q"):
        ops.question_add(vault, SLUG, "Another?", "alex")


@pytest.mark.parametrize(
    ("timeout_hours", "match"),
    [(1e-13, "too small to write"), (10**400, "must be a finite number greater than 0")],
)
def test_a_timeout_the_note_cant_carry_refuses_a_plan(vault: Path, timeout_hours: float, match: str) -> None:
    """A timeout that rounds to 0 in the note, or an integer too big for a float, writes nothing."""
    before = paths.front_page(vault, SLUG).read_text("utf-8")
    with pytest.raises(LabError, match=match):
        experiments.plan(vault, SLUG, "ml", "ML", ["Q5"], BODY, 0.5, now=LATE, timeout_hours=timeout_hours)
    assert paths.front_page(vault, SLUG).read_text("utf-8") == before
    assert paths.experiment_note(vault, SLUG, "E3") is None


def test_a_veto_the_owners_store_cant_record_changes_nothing(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import broker

    def unwritable(*_a: object, **_k: object) -> None:
        raise PermissionError(13, "Operation not permitted")

    monkeypatch.setattr(broker, "record_veto", unwritable)
    note = paths.experiment_note(vault, SLUG, "E2")
    assert note is not None
    before = (paths.front_page(vault, SLUG).read_text("utf-8"), note.read_text("utf-8"))
    with pytest.raises(LabError, match="cannot record the veto of E2 in the owner's veto store") as err:
        experiments.veto(vault, SLUG, "E2", "alex", now=LATE, env={"HOME": str(vault)})
    assert "veto from the app" in str(err.value)
    assert (paths.front_page(vault, SLUG).read_text("utf-8"), note.read_text("utf-8")) == before
