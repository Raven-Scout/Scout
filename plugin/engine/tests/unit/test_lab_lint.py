from __future__ import annotations

import datetime as dt
import io
import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli
from scout.kb import lint_config
from scout.kb.lint import enforced, lint_staged, run_hook
from scout.kb.lint_config import load_lint_config
from scout.lab import writer
from scout.lab.lint import (
    FOUND_MIN_WORDS,
    PREREG_STALE_DAYS,
    STUDY_CHECK,
    WRITING_CHECK,
    evidence_findings,
    lab_findings,
    study_findings,
    writing_findings,
)

FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"
LAB = "knowledge-base/lab"
FRONT = f"{LAB}/summary-drift/summary-drift.md"
TIMELINE = f"{LAB}/summary-drift/summary-drift-timeline.md"
E1 = f"{LAB}/summary-drift/experiments/summary-drift-E1-baseline.md"
E2 = f"{LAB}/summary-drift/experiments/summary-drift-E2-section-hash.md"
INDEX = f"{LAB}/lab.md"
INDEX_TEXT = (
    "# Lab\n\n## Active\n- [[summary-drift]] — "
    "What is the cheapest signal that a stored summary no longer matches the page it summarises?\n"
)
runner = CliRunner()


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURES / "summary-drift", tmp_path / LAB / "summary-drift")
    (tmp_path / INDEX).write_text(INDEX_TEXT, encoding="utf-8")
    return tmp_path


def _text(vault: Path, rel: str) -> str:
    return (vault / rel).read_text(encoding="utf-8")


def _lint(vault: Path, rel: str, text: str | None = None) -> list:
    return lab_findings(vault, rel, _text(vault, rel) if text is None else text)


def test_clean_fixture_has_no_findings(vault: Path) -> None:
    for rel in (FRONT, TIMELINE, E1, E2, INDEX):
        assert _lint(vault, rel) == [], rel


def test_files_outside_the_formats_are_ignored(vault: Path) -> None:
    assert lab_findings(vault, f"{LAB}/summary-drift/experiments/summary-drift-E1-baseline/notes.md", "anything") == []


def test_duplicate_qid_blocks(vault: Path) -> None:
    text = _text(vault, FRONT).replace("- **Q5** ", "- **Q3** ")
    found = _lint(vault, FRONT, text)
    assert [f.check for f in found] == ["lab-format"]
    assert found[0].blocking and "duplicate ID Q3" in found[0].message and found[0].line


def test_duplicate_eid_blocks(vault: Path) -> None:
    text = _text(vault, FRONT).replace("[[summary-drift-E1-baseline|E1]]", "[[summary-drift-E1-baseline|E2]]")
    assert any("duplicate ID E2" in f.message for f in _lint(vault, FRONT, text))


def test_next_q_must_exceed_every_question(vault: Path) -> None:
    text = _text(vault, FRONT).replace("next_q: 8", "next_q: 5")
    [f] = _lint(vault, FRONT, text)
    assert f.blocking and "next_q" in f.message and "Q5" in f.message


def test_next_e_must_exceed_every_experiment(vault: Path) -> None:
    text = _text(vault, FRONT).replace("next_e: 3", "next_e: 2")
    [f] = _lint(vault, FRONT, text)
    assert f.blocking and "next_e" in f.message


def test_next_q_missing_or_not_an_integer_blocks(vault: Path) -> None:
    gone = _text(vault, FRONT).replace("next_q: 8\n", "")
    assert any("next_q" in f.message for f in _lint(vault, FRONT, gone))
    junk = _text(vault, FRONT).replace("next_q: 8", "next_q: lots")
    assert any("next_q" in f.message for f in _lint(vault, FRONT, junk))


def test_thread_status_outside_the_vocabulary_blocks(vault: Path) -> None:
    text = _text(vault, FRONT).replace("status: active", "status: thriving")
    [f] = _lint(vault, FRONT, text)
    assert f.blocking and "thriving" in f.message and f.line == 1


def test_renamed_heading_is_a_parser_problem(vault: Path) -> None:
    text = _text(vault, FRONT).replace("## Evidence", "## Sources")
    found = _lint(vault, FRONT, text)
    assert found and all(f.check == "lab-format" and f.blocking for f in found)
    assert any("Evidence" in f.message for f in found)


def test_understanding_over_2kb_is_a_warning_only(vault: Path) -> None:
    text = _text(vault, FRONT).replace("Hashing only the sections", "x" * 2100 + " Hashing only the sections")
    [f] = _lint(vault, FRONT, text)
    assert (f.check, f.blocking) == ("lab-understanding-size", False)


def test_timeline_unknown_qid_blocks(vault: Path) -> None:
    text = _text(vault, TIMELINE).replace("opened Q5", "opened Q9")
    [f] = _lint(vault, TIMELINE, text)
    assert f.blocking and "Q9" in f.message and f.line == 6


def test_timeline_unknown_eid_blocks(vault: Path) -> None:
    text = _text(vault, TIMELINE).replace("(E2 planned)", "(E7 planned)")
    [f] = _lint(vault, TIMELINE, text)
    assert f.blocking and "E7" in f.message


def test_ids_in_prose_bullets_are_not_references(vault: Path) -> None:
    text = _text(vault, TIMELINE).replace(
        "the length rule disagrees", "Q3 2026 results; E5 embeddings; the length rule disagrees"
    )
    assert _lint(vault, TIMELINE, text) == []


def test_unknown_id_in_the_steers_bullet_blocks(vault: Path) -> None:
    text = _text(vault, TIMELINE).replace("alex on Q3", "alex on Q8")
    [f] = _lint(vault, TIMELINE, text)
    assert f.blocking and "Q8" in f.message


def test_timeline_heading_form_and_tag_vocabulary(vault: Path) -> None:
    bad_form = _text(vault, TIMELINE).replace("### 2026-11-20 13:05 · owner", "### 2026-11-20 · owner")
    [f] = _lint(vault, TIMELINE, bad_form)
    assert f.blocking and f.line == 10
    bad_tag = _text(vault, TIMELINE).replace("· owner", "· musing")
    [g] = _lint(vault, TIMELINE, bad_tag)
    assert g.blocking and "musing" in g.message


def test_timeline_needs_its_h1(vault: Path) -> None:
    text = _text(vault, TIMELINE).replace("# Keeping cached summaries honest — timeline", "# Summary-Drift")
    [f] = _lint(vault, TIMELINE, text)
    assert f.blocking and "timeline" in f.message and f.line == 1


def test_timeline_without_a_front_page_blocks(tmp_path: Path) -> None:
    rel = f"{LAB}/ghost/ghost-timeline.md"
    [f] = lab_findings(tmp_path, rel, "# Ghost — timeline\n\n### 2026-11-20 13:05 · owner\n- hi\n")
    assert f.blocking and "front page" in f.message


def test_experiment_not_before_before_planned_blocks(vault: Path) -> None:
    text = _text(vault, E2).replace("not_before: 2026-11-21T13:00", "not_before: 2026-11-21T00:30")
    [f] = _lint(vault, E2, text)
    assert f.blocking and "not_before" in f.message and f.line


def test_experiment_missing_key_and_unknown_status_block(vault: Path) -> None:
    text = _text(vault, E2).replace("cost_cap_usd: 1.00\n", "")
    [f] = _lint(vault, E2, text)
    assert f.blocking and "cost_cap_usd" in f.message
    bad = _text(vault, E2).replace("status: planned", "status: sleeping")
    assert any("sleeping" in f.message for f in _lint(vault, E2, bad))


def test_experiment_unparseable_time_blocks(vault: Path) -> None:
    text = _text(vault, E2).replace("planned: 2026-11-21T01:11", "planned: soon")
    [f] = _lint(vault, E2, text)
    assert f.blocking and "planned" in f.message


def test_index_missing_thread_blocks(vault: Path) -> None:
    [f] = lab_findings(vault, INDEX, "# Lab\n\n## Active\n")
    assert f.blocking and "summary-drift" in f.message


def test_index_private_threads_are_counted_not_listed(vault: Path) -> None:
    secret = vault / LAB / "secret"
    secret.mkdir()
    page = _text(vault, FRONT).replace("visibility: normal", "visibility: private")
    (secret / "secret.md").write_text(page, encoding="utf-8")
    assert [f.message for f in _lint(vault, INDEX, INDEX_TEXT)] != []
    assert _lint(vault, INDEX, INDEX_TEXT + "\n_1 private thread not listed._\n") == []
    wrong = _lint(vault, INDEX, INDEX_TEXT + "\n_3 private threads not listed._\n")
    assert len(wrong) == 1 and wrong[0].blocking and "private" in wrong[0].message
    # a private thread is never named in lab.md: linking it, in any spelling, blocks
    for link in ("[[secret]]", "[[secret|a thread]]", "[[lab/secret/secret]]", "[[secret-timeline]]"):
        [f] = _lint(vault, INDEX, INDEX_TEXT + f"- {link} — hi\n_1 private thread not listed._\n")
        assert f.blocking and "links private thread 'secret'" in f.message, link
    assert _lint(vault, INDEX, INDEX_TEXT + "- [[secretive]] — another note\n_1 private thread not listed._\n") == []


def _private_thread(vault: Path) -> None:
    """Make the fixture thread private, with its timeline and experiment notes saying so."""
    (vault / FRONT).write_text(_text(vault, FRONT).replace("visibility: normal", "visibility: private"), "utf-8")
    for rel in (E1, E2):
        (vault / rel).write_text(writer.set_frontmatter(_text(vault, rel), visibility="private"), "utf-8")
    (vault / TIMELINE).write_text("---\nvisibility: private\n---\n" + _text(vault, TIMELINE), "utf-8")


def test_a_private_threads_timeline_with_its_visibility_is_clean(vault: Path) -> None:
    _private_thread(vault)
    for rel in (FRONT, TIMELINE, E1, E2):
        assert _lint(vault, rel) == [], rel


def test_every_file_of_a_private_thread_must_say_private(vault: Path) -> None:
    """I4: the privacy layer labels each file by its own frontmatter; a private thread's file without it would
    be shown to a delegate."""
    _private_thread(vault)
    bare = _text(vault, TIMELINE).split("---\n", 2)[2]  # the timeline without its frontmatter
    [f] = _lint(vault, TIMELINE, bare)
    assert f.blocking and "visibility: private" in f.message
    normal_note = _text(vault, E2).replace("visibility: private", "visibility: normal")
    [f] = _lint(vault, E2, normal_note)
    assert f.blocking and "visibility: private" in f.message
    out = f"{LAB}/summary-drift/experiments/summary-drift-E2-section-hash/results.md"
    [f] = lab_findings(vault, out, "# Results\nnumbers\n")
    assert f.blocking and f.path == out
    assert lab_findings(vault, out, "---\nvisibility: private\n---\n# Results\n") == []
    # The front page names every sibling that doesn't say so (only the front page may be in the commit).
    (vault / TIMELINE).write_text(bare, "utf-8")
    [f] = _lint(vault, FRONT)
    assert f.blocking and TIMELINE in f.message


def test_lint_flags_non_markdown_in_a_private_thread(vault: Path) -> None:
    rel = f"{LAB}/summary-drift/experiments/summary-drift-E1-x/run.py"
    assert lab_findings(vault, rel, "print(1)\n") == []  # a normal thread may hold scripts
    _private_thread(vault)
    [f] = lab_findings(vault, rel, "print(1)\n")
    assert f.blocking and f.path == rel and "a private thread can't hold non-markdown files" in f.message


def test_a_staged_script_in_a_private_thread_blocks_the_commit(kb_repo) -> None:
    _stage_thread(kb_repo, _text_of_fixture().replace("visibility: normal", "visibility: private"))
    rel = f"{LAB}/summary-drift/experiments/summary-drift-E1-x/run.py"
    kb_repo.stage(rel, "print(1)\n")
    found = [f for f in _lab_findings(kb_repo) if "non-markdown" in f.message]
    assert [(f.path, f.blocking) for f in found] == [(rel, True)]


def test_a_timelines_frontmatter_holds_only_its_visibility(vault: Path) -> None:
    body = _text(vault, TIMELINE)
    assert _lint(vault, TIMELINE, "---\nvisibility: normal\n---\n" + body) == []
    for fm in ("visibility: secret", "visibility: private\nowner: alex", "- a list"):
        [f] = _lint(vault, TIMELINE, f"---\n{fm}\n---\n" + body)
        assert f.blocking and "frontmatter" in f.message, fm


def test_every_finding_uses_a_known_check_id() -> None:
    assert {"lab-format", "lab-understanding-size"} <= lint_config.KNOWN_CHECKS
    assert "lab-format" in lint_config.ALWAYS_BLOCKING
    assert "lab-understanding-size" in lint_config.WARNING_CHECKS


# ----- through the commit hook ------------------------------------------------------


def _stage_thread(kb_repo, front: str | None = None) -> None:
    root = FIXTURES / "summary-drift"
    kb_repo.stage(FRONT, front if front is not None else (root / "summary-drift.md").read_text(encoding="utf-8"))
    kb_repo.stage(TIMELINE, (root / "summary-drift-timeline.md").read_text(encoding="utf-8"))
    kb_repo.stage(E1, (root / "experiments/summary-drift-E1-baseline.md").read_text(encoding="utf-8"))
    kb_repo.stage(E2, (root / "experiments/summary-drift-E2-section-hash.md").read_text(encoding="utf-8"))
    kb_repo.stage(INDEX, INDEX_TEXT)


def _broken_front() -> str:
    return (
        (FIXTURES / "summary-drift" / "summary-drift.md").read_text(encoding="utf-8").replace("next_q: 8", "next_q: 2")
    )


def test_staged_lab_file_blocks_commit(kb_repo) -> None:
    _stage_thread(kb_repo, _broken_front())
    result = lint_staged(kb_repo.root, load_lint_config(kb_repo.root))
    [f] = [x for x in result.findings if x.check == "lab-format"]
    assert (f.path, f.blocking) == (FRONT, True)
    assert run_hook(kb_repo.root, env={}, out=io.StringIO()) == 1


def test_a_clean_staged_thread_commits(kb_repo) -> None:
    _stage_thread(kb_repo)
    result = lint_staged(kb_repo.root, load_lint_config(kb_repo.root))
    assert [f for f in result.findings if f.check.startswith("lab-")] == []


@pytest.mark.parametrize("mode", ["report", "block"])
def test_lab_format_blocks_in_every_mode(kb_repo, mode: str) -> None:
    kb_repo.write("scout-config.yaml", f"kb_lint:\n  mode: {mode}\n")
    _stage_thread(kb_repo, _broken_front())
    out = io.StringIO()
    assert run_hook(kb_repo.root, env={}, out=out) == 1
    assert "[lab-format]" in out.getvalue() and "Commit blocked" in out.getvalue()


def test_a_path_rule_cannot_turn_lab_format_off(kb_repo) -> None:
    kb_repo.write(
        "scout-config.yaml",
        "kb_lint:\n  path_modes:\n    - {glob: 'knowledge-base/lab/**', mode: report}\n",
    )
    _stage_thread(kb_repo, _broken_front())
    assert run_hook(kb_repo.root, env={}, out=io.StringIO()) == 1


def test_lint_override_applies_to_lab_format(kb_repo) -> None:
    _stage_thread(kb_repo, _broken_front())
    out = io.StringIO()
    assert run_hook(kb_repo.root, env={"SCOUT_LINT_OVERRIDE": "hand-fixing next_q"}, out=out) == 0
    assert "override accepted" in out.getvalue()


def test_the_warning_never_blocks(kb_repo) -> None:
    front = (FIXTURES / "summary-drift" / "summary-drift.md").read_text(encoding="utf-8")
    _stage_thread(kb_repo, front.replace("Hashing only the sections", "x" * 2100 + " Hashing only the sections"))
    result = lint_staged(kb_repo.root, load_lint_config(kb_repo.root))
    [f] = [x for x in result.findings if x.check == "lab-understanding-size"]
    assert not f.blocking and not enforced(f, load_lint_config(kb_repo.root))
    assert run_hook(kb_repo.root, env={}, out=io.StringIO()) == 0


# ----- scoutctl lab lint --------------------------------------------------------------


def _run(vault: Path, *args: str):
    return runner.invoke(cli.app, ["lab", "--vault", str(vault), "lint", *args])


def test_cli_lint_clean_vault_exits_zero(vault: Path) -> None:
    _clean_standing(vault)  # the fixture's 'Where it stands' predates its research run, which lab-studies names
    result = _run(vault)
    assert result.exit_code == 0, result.output
    assert result.output.strip() == ""


def test_cli_lint_prints_findings_and_exits_one(vault: Path) -> None:
    front = vault / FRONT
    front.write_text(front.read_text(encoding="utf-8").replace("next_q: 8", "next_q: 2"), encoding="utf-8")
    result = _run(vault)
    assert result.exit_code == 1
    line = result.output.strip().splitlines()[0]
    assert line.startswith(f"{FRONT}:") and ": lab-format: " in line and "next_q" in line


def test_cli_lint_paths_limit_the_files_and_warnings_exit_zero(vault: Path) -> None:
    front = vault / FRONT
    front.write_text(
        front.read_text(encoding="utf-8").replace(
            "Hashing only the sections", "x" * 2100 + " Hashing only the sections"
        ),
        encoding="utf-8",
    )
    (vault / TIMELINE).write_text("garbage\n", encoding="utf-8")
    result = _run(vault, FRONT)
    assert result.exit_code == 0, result.output
    assert "lab-understanding-size" in result.output and "summary-drift-timeline" not in result.output
    assert _run(vault, str(vault / TIMELINE)).exit_code == 1


# ----- the staged lab is judged as a whole, from the index ---------------------------


def _lab_findings(kb_repo) -> list:
    result = lint_staged(kb_repo.root, load_lint_config(kb_repo.root))
    return [f for f in result.findings if f.check.startswith("lab-")]


def test_thread_staged_without_lab_md_blocks(kb_repo) -> None:
    _stage_thread(kb_repo)
    kb_repo.git("rm", "-q", "--cached", INDEX)
    found = [f for f in _lab_findings(kb_repo) if f.path == INDEX]
    assert len(found) == 1 and found[0].blocking and "missing" in found[0].message


def _text_of_fixture() -> str:
    return (FIXTURES / "summary-drift" / "summary-drift.md").read_text(encoding="utf-8")


def test_new_thread_without_staging_lab_md_blocks(kb_repo) -> None:
    _stage_thread(kb_repo)
    kb_repo.commit()
    kb_repo.stage(f"{LAB}/other/other.md", _text_of_fixture())
    [f] = [f for f in _lab_findings(kb_repo) if f.check == "lab-format"]
    assert f.path == INDEX and "'other'" in f.message


def test_visibility_flip_with_lab_md_unchanged_blocks(kb_repo) -> None:
    _stage_thread(kb_repo)
    kb_repo.commit()
    kb_repo.stage(FRONT, _text_of_fixture().replace("visibility: normal", "visibility: private"))
    found = sorted(f.message for f in _lab_findings(kb_repo) if f.check == "lab-format" and f.path == INDEX)
    assert len(found) == 2 and "links private thread 'summary-drift'" in found[0] and "1 private thread" in found[1]
    # and the thread's other files, which still don't say private, are named on the front page
    assert {f.path for f in _lab_findings(kb_repo) if f.path != INDEX} == {FRONT}


def test_index_is_checked_once_per_commit(kb_repo) -> None:
    _stage_thread(kb_repo)
    kb_repo.git("rm", "-q", "--cached", INDEX)
    assert len([f for f in _lab_findings(kb_repo) if f.path == INDEX]) == 1


def test_untracked_thread_folder_does_not_block_a_lab_md_commit(kb_repo) -> None:
    _stage_thread(kb_repo)
    kb_repo.commit()
    kb_repo.write(f"{LAB}/draft/draft.md", _text_of_fixture())
    kb_repo.stage(INDEX, INDEX_TEXT + "\n")
    assert _lab_findings(kb_repo) == []


def test_partially_staged_front_page_is_judged_by_its_staged_text(kb_repo) -> None:
    _stage_thread(kb_repo)
    kb_repo.commit()
    front = _text_of_fixture()
    kb_repo.stage(FRONT, front)  # the index keeps a good page
    kb_repo.write(FRONT, front.replace("**Q5**", "**Q4**").replace("next_q: 8", "next_q: 1"))
    kb_repo.stage(TIMELINE, (FIXTURES / "summary-drift/summary-drift-timeline.md").read_text(encoding="utf-8") + "\n")
    assert _lab_findings(kb_repo) == []
    # and the other way: a bad staged page with a good worktree copy still blocks its timeline's IDs
    kb_repo.stage(FRONT, front.replace("- **Q5** ", "- **Q6** "))
    kb_repo.write(FRONT, front)
    assert any("Q5" in f.message for f in _lab_findings(kb_repo))


def test_lint_unhashable_model_fields_give_findings_not_a_crash() -> None:
    from scout.lab.lint import _ml_fields

    entry = {"repo": ["org", "m"], "revision": "a" * 40}
    found = _ml_fields("x.md", "models:\n", {"models": [entry, dict(entry)]})
    assert len(found) == 2 and all("repo" in f.message for f in found)


@pytest.mark.parametrize(
    ("extra", "field"),
    [
        ("models:\n  - repo: org/m\n    revision: main\n", "revision"),
        (f"models:\n  - repo: ../x\n    revision: {'a' * 40}\n", "repo"),
        ("timeout_hours: 0\n", "timeout_hours"),
        ("disk_budget_bytes: -1\n", "disk_budget_bytes"),
        (
            f'models:\n  - repo: org/m\n    revision: "{"a" * 40}"\n  - repo: org/m\n    revision: "{"a" * 40}"\n',
            "more than once",
        ),
    ],
)
def test_lint_flags_bad_ml_fields(vault: Path, extra: str, field: str) -> None:
    text = _text(vault, E2).replace("visibility: normal\n", f"visibility: normal\n{extra}", 1)
    found = _lint(vault, E2, text)
    assert len(found) == 1 and field in found[0].message and found[0].blocking


# --- study-note warnings (lab-studies) ----------------------------------------------------

PROJECTS = FIXTURES.parent / "lab-projects"
RESEARCH = "knowledge-base/projects/drift-studies/research"
T1 = f"{RESEARCH}/drift-T1-length-rule.md"
T3 = f"{RESEARCH}/drift-T3-prereg.md"
NOW = dt.datetime(2026, 11, 21, 12, 0, tzinfo=dt.UTC)


@pytest.fixture
def studies_vault(vault: Path) -> Path:
    shutil.copytree(PROJECTS, vault / "knowledge-base" / "projects")
    return vault


def _clean_standing(vault: Path) -> None:
    """A 'Where it stands' newer than every result, so only the check under test can fire."""
    front = vault / FRONT
    front.write_text(front.read_text().replace("standing_as_of: 2026-11-21T09:00", "standing_as_of: 2026-12-01"))


def _drop_standing(vault: Path) -> None:
    front = vault / FRONT
    text = front.read_text()
    start, end = text.index("## Where it stands"), text.index("## Current understanding")
    front.write_text(text[:start] + text[end:])


def _messages(vault: Path, now: dt.datetime = NOW) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for f in study_findings(vault, now):
        assert f.check == STUDY_CHECK == "lab-studies" and f.blocking is False
        out.setdefault(f.path, []).append(f.message)
    return out


def test_clean_studies_have_no_findings(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    assert study_findings(studies_vault, NOW) == []


def test_vault_without_projects_has_no_study_findings(vault: Path) -> None:
    _clean_standing(vault)
    assert not (vault / "knowledge-base" / "projects").exists()
    assert study_findings(vault, NOW) == []
    assert study_findings(vault / "empty", NOW) == []


def test_note_naming_a_missing_thread_is_unlinked(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    note = studies_vault / T1
    note.write_text(note.read_text().replace("thread: summary-drift", "thread: nowhere"))
    [f] = study_findings(studies_vault, NOW)
    assert f.path == T1 and f.line == 3
    assert f.message == (
        "study note links to thread 'nowhere', which is not a Lab thread; set thread: to the Lab slug it belongs to"
    )


def test_note_with_no_thread_names_none(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    note = studies_vault / T1
    note.write_text(note.read_text().replace("thread: summary-drift\n", ""))
    [f] = study_findings(studies_vault, NOW)
    assert f.path == T1 and f.line == 1
    assert f.message == "study note names no thread; set thread: to the Lab slug it belongs to"


def test_done_study_without_a_date_is_undated(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    note = studies_vault / T1
    note.write_text(note.read_text().replace("completed: 2026-11-21\n", ""))
    assert _messages(studies_vault) == {T1: ["done study has none of completed, date or as_of; it shows as undated"]}


def test_done_study_with_an_invalid_date_says_so(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    note = studies_vault / T1
    note.write_text(note.read_text().replace("completed: 2026-11-21\n", "completed: 2026-13-45\n"))
    expected = "done study's completed: 2026-13-45 is not a valid date; it shows as undated"
    assert _messages(studies_vault) == {T1: [expected]}


def test_stale_standing_names_how_many_results(studies_vault: Path) -> None:
    assert _messages(studies_vault) == {
        FRONT: ["'Where it stands' is older than 2 results; rewrite it with lab standing set"]
    }


def test_stale_standing_singular(studies_vault: Path) -> None:
    front = studies_vault / FRONT
    covers = 'standing_covers: ["study:T1", "run:2026-11-21T01:11"]'
    front.write_text(front.read_text().replace("standing_covers: []", covers))
    assert _messages(studies_vault) == {
        FRONT: ["'Where it stands' is older than 1 result; rewrite it with lab standing set"]
    }


def _only_answered_question(vault: Path) -> None:
    """Leaves Q1 as the thread's one result: no timeline entries, E1 abandoned."""
    (vault / TIMELINE).write_text("# Keeping cached summaries honest — timeline\n")
    front = vault / FRONT
    front.write_text(
        front.read_text().replace("· done · 2026-11-20 — length rule", "· abandoned · 2026-11-20 — length rule")
    )


def test_missing_standing_with_results(studies_vault: Path) -> None:
    _drop_standing(studies_vault)  # T1, T4, the research run, Q1 and E1
    assert _messages(studies_vault) == {
        FRONT: ["thread has 5 results but no 'Where it stands'; write one with lab standing set"]
    }


def test_an_empty_standing_section_with_results_reads_as_missing(studies_vault: Path) -> None:
    front = studies_vault / FRONT
    text = front.read_text()
    start, end = text.index("## Where it stands"), text.index("## Current understanding")
    front.write_text(text[:start] + "## Where it stands\n\n" + text[end:])
    assert _messages(studies_vault) == {
        FRONT: ["thread has 5 results but no 'Where it stands'; write one with lab standing set"]
    }


def test_missing_standing_singular(vault: Path) -> None:
    _drop_standing(vault)
    _only_answered_question(vault)
    assert _messages(vault) == {
        FRONT: ["thread has 1 result but no 'Where it stands'; write one with lab standing set"]
    }


def test_thread_with_no_results_needs_no_standing(vault: Path) -> None:
    _drop_standing(vault)
    _only_answered_question(vault)
    front = vault / FRONT
    front.write_text(front.read_text().replace("· answered · 2026-11-20", "· dropped · 2026-11-20"))
    assert study_findings(vault, NOW) == []


def test_standing_warnings_are_for_active_threads_only(studies_vault: Path) -> None:
    front = studies_vault / FRONT
    front.write_text(front.read_text().replace("status: active", "status: paused", 1))
    assert study_findings(studies_vault, NOW) == []


def test_duplicate_id_message_lands_on_the_second_note(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    twin = studies_vault / RESEARCH / "drift-T1-zzz.md"
    twin.write_text((studies_vault / T1).read_text())
    assert _messages(studies_vault) == {
        f"{RESEARCH}/drift-T1-zzz.md": [
            f"lab-experiment notes {T1} and {RESEARCH}/drift-T1-zzz.md share id T1 in thread summary-drift"
        ]
    }


def test_a_prereg_and_a_study_may_share_an_id_type_apart(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    note = studies_vault / T3
    note.write_text(note.read_text().replace("id: T3", "id: T1"))
    assert study_findings(studies_vault, NOW) == []


def test_old_prereg_asks_what_became_of_it(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    assert PREREG_STALE_DAYS == 14
    later = NOW + dt.timedelta(days=PREREG_STALE_DAYS + 1)
    assert _messages(studies_vault, later) == {
        T3: ["registered 15 days ago, no result: finished, abandoned, or still going?"]
    }


def test_prereg_at_the_limit_is_not_stale(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    assert study_findings(studies_vault, NOW + dt.timedelta(days=PREREG_STALE_DAYS)) == []


def test_old_prereg_whose_study_exists_is_not_stale(studies_vault: Path) -> None:
    _clean_standing(studies_vault)
    note = studies_vault / T3
    note.write_text(note.read_text().replace("id: T3", "id: T2"))  # T2 is a running study (ruling R4)
    assert study_findings(studies_vault, NOW + dt.timedelta(days=60)) == []


# --- the newest Found line (lab-writing) ---------------------------------------------------

FIXTURE_FOUND = (
    "- **Found:** the length rule disagrees with a manual check on most rewrites; the section-hash check is untested."
)
PLAIN_FOUND = (
    "No cheap check tried so far reliably notices when a stored summary no longer matches its page. "
    "So the thread's question stays open."
)


def _set_found(vault: Path, found: str) -> None:
    timeline = vault / TIMELINE
    lines = timeline.read_text(encoding="utf-8").split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("- **Found:**"))
    lines[at] = f"- **Found:** {found}"
    timeline.write_text("\n".join(lines), encoding="utf-8")


def test_a_found_line_that_reads_alone_has_no_writing_warning(vault: Path) -> None:
    assert writing_findings(vault) == []  # the fixture's own entry
    _set_found(vault, PLAIN_FOUND)
    assert writing_findings(vault) == []
    assert writing_findings(vault / "empty") == []


@pytest.mark.parametrize(
    ("found", "why"),
    [
        ("None do.", "opens with 'None', which answers a question the reader was never given"),
        ("None found: no study measures how often a cached summary goes stale.", "opens with 'None'"),
        ("**none** of the three checks tried caught every changed page.", "opens with 'None'"),
        ("Still unclear.", "is 2 words long"),
        ("Untested.", "is 1 word long"),
    ],
)
def test_a_thin_newest_found_line_is_a_warning(vault: Path, found: str, why: str) -> None:
    _set_found(vault, found)
    [f] = writing_findings(vault)
    assert f.check == WRITING_CHECK == "lab-writing" and f.blocking is False
    assert f.path == TIMELINE and f.line == 5
    assert f.message.startswith(f"the newest Found line {why}")
    assert f.message.endswith(
        "say in full sentences what was asked, then what was found and what it means for the thread's question"
    )


def test_a_found_line_at_the_word_limit_is_not_thin(vault: Path) -> None:
    assert FOUND_MIN_WORDS == 6
    _set_found(vault, "Nonetheless the length rule still fails.")  # six words; "Nonetheless" is not "None"
    assert writing_findings(vault) == []
    _set_found(vault, "The length rule still fails.")
    assert len(writing_findings(vault)) == 1


def test_a_first_sentence_the_page_would_cut_is_a_warning(vault: Path) -> None:
    from scout.lab.studies import HEADLINE_MAX

    words = "The fingerprint check caught most changed pages in the export and missed a few of them"
    long_first = (words + " again" * 40)[: HEADLINE_MAX + 1].rstrip() + "."
    _set_found(vault, f"{long_first} So the question stays open.")
    [f] = writing_findings(vault)
    assert f.check == WRITING_CHECK and f.blocking is False and f.line == 5
    assert f.message == (
        f"the newest Found line's first sentence is {len(long_first)} characters, and the Lab page cuts its "
        f"headline at {HEADLINE_MAX}; put the main finding in a shorter first sentence"
    )
    # At the limit the page shows it whole, and a long line of short sentences is fine.
    at_limit = long_first[: HEADLINE_MAX - 1].rstrip() + "."
    _set_found(vault, f"{at_limit} So the question stays open.")
    assert len(at_limit) <= HEADLINE_MAX and writing_findings(vault) == []
    _set_found(vault, " ".join([PLAIN_FOUND] * 3))
    assert writing_findings(vault) == []


def test_only_the_newest_research_run_entry_is_judged(vault: Path) -> None:
    timeline = vault / TIMELINE
    old = timeline.read_text(encoding="utf-8").replace(FIXTURE_FOUND, "- **Found:** None do.")
    head, entries = old.split("\n\n", 1)
    newer = (
        "### 2026-11-22 09:00 · owner\n- Paused the thread.\n\n"
        "### 2026-11-21 15:00 · experiment\n- **Did:** ran the length rule.\n- **Found:** None do.\n\n"
        f"### 2026-11-21 14:00 · research run\n- **Did:** ran the section-hash check.\n- **Found:** {PLAIN_FOUND}\n"
        "- **Questions:** Q3 still open\n\n"
    )
    timeline.write_text(f"{head}\n\n{newer}{entries}", encoding="utf-8")
    assert writing_findings(vault) == []  # the older one is history; owner and experiment entries are skipped
    timeline.write_text(f"{head}\n\n{newer.replace(PLAIN_FOUND, 'Untested.')}{entries}", encoding="utf-8")
    [f] = writing_findings(vault)
    assert f.line == 12 and "is 1 word long" in f.message


def test_writing_warnings_are_for_active_threads_only(vault: Path) -> None:
    _set_found(vault, "None do.")
    front = vault / FRONT
    front.write_text(front.read_text().replace("status: active", "status: paused", 1))
    assert writing_findings(vault) == []


def test_cli_lint_prints_the_writing_warning_and_exits_zero(vault: Path) -> None:
    _clean_standing(vault)
    _set_found(vault, "None do.")
    result = _run(vault)
    assert result.exit_code == 0, result.output
    assert result.output.strip().startswith(f"{TIMELINE}:5: lab-writing: the newest Found line opens with 'None'")
    assert "lab-writing" not in _run(vault, TIMELINE).output  # like lab-studies, only the whole-lab lint reports it


# --- private Evidence rows -------------------------------------------------------------


def _private_row(vault: Path, target: str = "private-note") -> None:
    note = vault / "knowledge-base" / "topics" / "private-note.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("---\nvisibility: private\n---\n# Hidden heading\n", encoding="utf-8")
    text = _text(vault, FRONT).replace("## Evidence\n", f"## Evidence\n- [[{target}]] — why\n")
    (vault / FRONT).write_text(text, encoding="utf-8")


def test_lint_warns_on_a_private_evidence_row_in_a_normal_thread(vault: Path) -> None:
    _private_row(vault)
    [f] = evidence_findings(vault)
    assert f.check == "lab-evidence" and not f.blocking
    assert "private" in f.message and "summary-drift" in f.message
    assert "Hidden heading" not in f.message and "private-note" not in f.message
    assert f.path == FRONT
    assert _text(vault, FRONT).split("\n")[f.line - 1] == "- [[private-note]] — why"


def test_lint_leaves_a_private_thread_and_unknown_notes_alone(vault: Path) -> None:
    _private_row(vault)
    text = _text(vault, FRONT).replace("visibility: normal", "visibility: private", 1)
    (vault / FRONT).write_text(text, encoding="utf-8")
    assert evidence_findings(vault) == []


def test_lint_leaves_an_unknown_note_in_a_normal_thread_alone(vault: Path) -> None:
    _private_row(vault, "no-such-note")
    assert evidence_findings(vault) == []


@pytest.mark.parametrize("target", ["Secret Plan", "./topics/private-note"])
def test_lint_warns_on_a_row_naming_a_private_note_another_way(vault: Path, target: str) -> None:
    _private_row(vault, target)
    note = vault / "knowledge-base" / "topics" / "private-note.md"
    note.write_text("---\nvisibility: private\naliases: [Secret Plan]\n---\n# Hidden heading\n", encoding="utf-8")
    [f] = evidence_findings(vault)
    assert f.check == "lab-evidence"
    assert target not in f.message and "Hidden heading" not in f.message


def test_lint_warns_on_an_ambiguous_row_with_one_private_candidate(vault: Path) -> None:
    _private_row(vault, "shared-name")
    for folder, head in (("topics", ""), ("people", "---\nvisibility: private\n---\n")):
        path = vault / "knowledge-base" / folder / "shared-name.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{head}# shared\n", encoding="utf-8")
    [f] = evidence_findings(vault)
    assert f.check == "lab-evidence" and "shared-name" not in f.message


def test_lab_lint_prints_the_private_evidence_warning_and_exits_0(vault: Path) -> None:
    _private_row(vault)
    result = runner.invoke(cli.app, ["lab", "--vault", str(vault), "lint"])
    assert result.exit_code == 0, result.output
    assert f"{FRONT}:" in result.output and ": lab-evidence: " in result.output
