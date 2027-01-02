"""``lab sources backfill``: the Evidence bullet of past findings, from git (:mod:`scout.lab.backfill`)."""

from __future__ import annotations

import dataclasses
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli
from scout.errors import LabError
from scout.lab import backfill, paths

FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"
SLUG = "summary-drift"


@pytest.fixture(autouse=True)
def _own_git_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def _git(vault: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=vault, check=True, capture_output=True)


def _commit(vault: Path) -> None:
    _git(vault, "add", "-A")
    _git(vault, "commit", "-q", "--allow-empty", "-m", "research run")


def _note(vault: Path, name: str, *, private: bool = False, more: str = "") -> None:
    path = vault / "knowledge-base" / "topics" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    head = "---\nvisibility: private\n---\n" if private else ""
    old = path.read_text(encoding="utf-8") if path.exists() else f"{head}# {name}\n"
    path.write_text(f"{old}{more}\n", encoding="utf-8")


def _thread(vault: Path, *evidence: str, slug: str = SLUG, status: str = "active", visibility: str = "normal") -> None:
    front = paths.front_page(vault, slug)
    front.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy(FIXTURES / SLUG / f"{SLUG}.md", front)
    text = front.read_text(encoding="utf-8").replace("status: active", f"status: {status}", 1)
    text = text.replace("visibility: normal", f"visibility: {visibility}", 1)
    head, _, tail = text.partition("## Evidence\n")
    rows = "".join(f"- [[{name}]] — why\n" for name in evidence)
    front.write_text(f"{head}## Evidence\n{rows}\n## Comments\n{tail.partition('## Comments')[2]}", encoding="utf-8")

    if not _timeline(vault, slug).exists():
        _timeline(vault, slug).write_text(f"# {slug} — timeline\n", encoding="utf-8")


def _timeline(vault: Path, slug: str = SLUG) -> Path:
    return paths.timeline_path(vault, slug)


def _run(
    vault: Path,
    stamp: str,
    *changed: str,
    slug: str = SLUG,
    tag: str = "research run",
    bullets: tuple[str, ...] = ("**Did:** read", "**Found:** a thing"),
    commit: bool = True,
) -> None:
    """One run: its timeline entry, newest first, and the notes it changed, in one commit."""
    timeline = _timeline(vault, slug)
    old = timeline.read_text(encoding="utf-8") if timeline.is_file() else f"# {slug} — timeline\n"
    head, _, rest = old.partition("\n")
    entry = "".join([f"### {stamp} · {tag}\n", *(f"- {b}\n" for b in bullets)])
    timeline.write_text(f"{head}\n\n{entry}{rest}", encoding="utf-8")
    for name in changed:
        _note(vault, name, more=f"seen {stamp}")
    if commit:
        _commit(vault)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.name", "alex")
    _git(tmp_path, "config", "user.email", "alex@example.invalid")
    for name in ("a", "b", "c", "d", "other"):
        _note(tmp_path, name)
    _thread(tmp_path, "a", "b", "c", "d")
    _commit(tmp_path)
    return tmp_path


def _snapshot(vault: Path) -> dict[str, bytes]:
    return {p.relative_to(vault).as_posix(): p.read_bytes() for p in (vault / "knowledge-base").rglob("*.md")}


def _by_stamp(vault: Path) -> dict[str, backfill.Match]:
    return {m.stamp: m for m in backfill.plan(vault)}


def _cli(vault: Path, *args: str):
    return CliRunner().invoke(cli.app, ["lab", "--vault", str(vault), "sources", "backfill", *args])


def test_one_to_three_evidence_notes_are_written(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a", "b")
    match = backfill.plan(vault)[0]
    assert (match.slug, match.notes, match.private, match.state) == (SLUG, ("a", "b"), 0, "write")
    assert backfill.apply(vault, [match]) == 1
    assert _timeline(vault).read_text(encoding="utf-8") == (
        "# summary-drift — timeline\n\n### 2026-11-01 09:00 · research run\n- **Did:** read\n"
        "- **Found:** a thing\n- Evidence: [[a]], [[b]]\n"
    )


def test_none_and_four_or_more_are_left_alone(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00")
    _run(vault, "2026-11-02 09:00", "a", "b", "c", "d")
    before = _snapshot(vault)
    matches = _by_stamp(vault)
    assert matches["2026-11-01 09:00"].state == "none"
    assert matches["2026-11-02 09:00"].state == "many"
    assert backfill.apply(vault, list(matches.values())) == 0
    assert _snapshot(vault) == before


def test_only_notes_in_the_threads_evidence_count(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a", "other")
    assert backfill.plan(vault)[0].notes == ("a",)


@pytest.mark.parametrize("label", ["Evidence:", "**Evidence:**"])
def test_an_entry_with_an_evidence_bullet_is_never_planned(vault: Path, label: str) -> None:
    _run(vault, "2026-11-01 09:00", "a", bullets=("**Did:** read", f"{label} [[b]]"))
    assert backfill.plan(vault) == []


def test_only_research_runs_are_planned(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a", tag="owner")
    _run(vault, "2026-11-02 09:00", "a", tag="experiment")
    _run(vault, "2026-11-03 09:00", "a")
    assert list(_by_stamp(vault)) == ["2026-11-03 09:00"]


def test_private_notes_are_skipped_and_never_named(vault: Path) -> None:
    _note(vault, "hidden-plans", private=True)
    _thread(vault, "a", "hidden-plans")
    _run(vault, "2026-11-01 09:00", "a", "hidden-plans")
    _run(vault, "2026-11-02 09:00", "hidden-plans")
    matches = _by_stamp(vault)
    assert matches["2026-11-01 09:00"] == backfill.Match(
        SLUG, "2026-11-01 09:00", ("a",), 1, "write", matches["2026-11-01 09:00"].entry
    )
    assert (matches["2026-11-02 09:00"].state, matches["2026-11-02 09:00"].private) == ("none", 1)
    result = _cli(vault, "--apply")
    assert result.exit_code == 0, result.output
    assert "1 private note skipped" in result.output
    assert "hidden" not in result.output
    assert "hidden" not in _timeline(vault).read_text(encoding="utf-8")


def test_a_private_thread_may_name_its_private_notes(vault: Path) -> None:
    _note(vault, "hidden-plans", private=True)
    _thread(vault, "hidden-plans", visibility="private")
    _run(vault, "2026-11-01 09:00", "hidden-plans")
    match = backfill.plan(vault)[0]
    assert (match.notes, match.private, match.state) == (("hidden-plans",), 0, "write")


def test_a_narrower_reader_is_refused(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    monkeypatch.setenv("SCOUT_READER", "elsewhere")
    result = _cli(vault)
    assert result.exit_code != 0
    assert SLUG not in result.output


def test_the_commit_that_added_the_entry_is_used(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    _run(vault, "2026-11-02 09:00", "b")  # moves the first entry down
    text = _timeline(vault).read_text(encoding="utf-8")
    _timeline(vault).write_text(text.replace("timeline\n", "timeline\n\nA line by hand.\n"), encoding="utf-8")
    _note(vault, "c", more="later")
    _commit(vault)
    matches = _by_stamp(vault)
    assert matches["2026-11-01 09:00"].notes == ("a",)
    assert matches["2026-11-02 09:00"].notes == ("b",)


def test_an_uncommitted_entry_matches_nothing(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a", commit=False)
    assert backfill.plan(vault)[0].state == "none"


def test_two_entries_under_one_heading_match_nothing(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    _run(vault, "2026-11-01 09:00", "b")
    assert [(m.state, m.notes) for m in backfill.plan(vault)] == [("none", ()), ("none", ())]


@pytest.mark.parametrize("name", ["cost notes", "poznámky-o-driftu", "メモ"])
def test_note_names_with_spaces_or_other_letters(vault: Path, name: str) -> None:
    _note(vault, name)
    _thread(vault, name)
    _run(vault, "2026-11-01 09:00", name)
    assert backfill.plan(vault)[0].notes == (name,)


def test_the_bullet_spells_a_note_as_its_evidence_row_does(vault: Path) -> None:
    _thread(vault, "topics/a")
    _run(vault, "2026-11-01 09:00", "a")
    assert backfill.plan(vault)[0].notes == ("topics/a",)


def test_a_renamed_note_does_not_match(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    _git(vault, "mv", "knowledge-base/topics/a.md", "knowledge-base/a.md")
    _commit(vault)
    assert backfill.plan(vault)[0].state == "none"


def test_closed_threads_are_filled_too(vault: Path) -> None:
    _thread(vault, "a", status="closed")
    _run(vault, "2026-11-01 09:00", "a")
    assert backfill.apply(vault, backfill.plan(vault)) == 1
    assert "- Evidence: [[a]]\n" in _timeline(vault).read_text(encoding="utf-8")


def test_apply_twice_changes_nothing_the_second_time(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    _run(vault, "2026-11-02 09:00", "b")
    stale = backfill.plan(vault)
    assert backfill.apply(vault, stale) == 2
    after = _snapshot(vault)
    assert backfill.apply(vault, stale) == 0
    assert backfill.apply(vault, backfill.plan(vault)) == 0
    assert _snapshot(vault) == after


def test_plan_alone_writes_nothing(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    before = _snapshot(vault)
    result = _cli(vault)
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        "summary-drift  2026-11-01 09:00  a",
        "1 to write, 0 with nothing to write, 0 with too many",
        "Nothing changed. Add --apply to write.",
    ]
    assert _snapshot(vault) == before


def test_an_entry_edited_after_the_plan_is_skipped(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a", bullets=("**Did:** first",))
    _run(vault, "2026-11-02 09:00", "b", bullets=("**Did:** second",))
    matches = backfill.plan(vault)
    text = _timeline(vault).read_text(encoding="utf-8").replace("first", "first, then more")
    _timeline(vault).write_text(text, encoding="utf-8")
    assert backfill.apply(vault, matches) == 1
    assert _timeline(vault).read_text(encoding="utf-8") == text.replace("second\n", "second\n- Evidence: [[b]]\n")


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
@pytest.mark.parametrize("final", [True, False])
def test_no_other_byte_changes(vault: Path, newline: str, final: bool) -> None:
    text = "\n".join(
        [
            "\ufeff# summary-drift — timeline",
            "",
            "### 2026-11-01 09:00 · research run",
            "- **Did:** read  ",
            "- **Found:** a thing",
            "  over two lines",
            "",
            "## Older",
            "- kept by hand",
        ]
    )
    raw = (text + ("\n" if final else "")).replace("\n", newline).encode("utf-8")
    _timeline(vault).write_bytes(raw)
    _note(vault, "a", more="seen")
    _commit(vault)
    assert backfill.apply(vault, backfill.plan(vault)) == 1
    was = f"over two lines{newline}".encode()
    assert _timeline(vault).read_bytes() == raw.replace(was, was + f"- Evidence: [[a]]{newline}".encode())


def test_the_bullet_never_lands_inside_a_code_block(vault: Path) -> None:
    head = "# summary-drift\n\n### 2026-11-01 09:00 · research run\n"
    fence = "- **Did:** ran\n  ```\n  one\n\n  two\n  ```\n"
    after = "```\nby hand\n```\n"
    _timeline(vault).write_text(head + fence + after, encoding="utf-8")
    _note(vault, "a", more="seen")
    _commit(vault)
    assert backfill.apply(vault, backfill.plan(vault)) == 1
    assert _timeline(vault).read_text(encoding="utf-8") == head + fence + "- Evidence: [[a]]\n" + after
    assert backfill.plan(vault) == []


@pytest.mark.parametrize("newline", [b"\n", b"\r\n"])
def test_the_last_line_of_a_file_without_a_final_newline(vault: Path, newline: bytes) -> None:
    raw = newline.join([b"# summary-drift", b"", "### 2026-11-01 09:00 · research run".encode(), b"- **Did:** read"])
    _timeline(vault).write_bytes(raw)
    _note(vault, "a", more="seen")
    _commit(vault)
    assert backfill.apply(vault, backfill.plan(vault)) == 1
    assert _timeline(vault).read_bytes() == raw + newline + b"- Evidence: [[a]]"


def test_apply_makes_no_commit(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=vault, capture_output=True, check=True).stdout
    assert _cli(vault, "--apply").output.splitlines()[-1] == "Wrote 1 entry."
    assert subprocess.run(["git", "rev-parse", "HEAD"], cwd=vault, capture_output=True, check=True).stdout == head


def test_a_vault_without_git_is_an_error(tmp_path: Path) -> None:
    _thread(tmp_path, "a")
    _run(tmp_path, "2026-11-01 09:00", commit=False)
    with pytest.raises(LabError, match="git repository"):
        backfill.plan(tmp_path)


def test_a_git_failure_is_an_error(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    (vault / ".git" / "HEAD").write_text("ref: refs/heads/gone\n", encoding="utf-8")
    with pytest.raises(LabError, match="git"):
        backfill.plan(vault)


def test_a_run_may_not_apply(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _run(vault, "2026-11-01 09:00", "a")
    matches = backfill.plan(vault)
    before = _snapshot(vault)
    monkeypatch.setenv("SCOUT_MODE", "research")
    with pytest.raises(LabError, match="refused"):
        backfill.apply(vault, matches)
    assert _snapshot(vault) == before


@pytest.mark.parametrize(
    ("tag", "bullet"),
    [("research run, part one", "**Did:** read"), ("owner", "**Did:** quoted ### 2026-11-01 09:00 · research run")],
)
def test_an_earlier_commit_that_only_contains_the_heading_text_is_passed_over(
    vault: Path, tag: str, bullet: str
) -> None:
    _run(vault, "2026-11-01 09:00", "a", tag=tag, bullets=(bullet,))
    _run(vault, "2026-11-01 09:00", "b")
    assert [m.notes for m in backfill.plan(vault)] == [("b",)]


def test_a_renamed_timeline_is_not_newly_added(vault: Path) -> None:
    _timeline(vault).unlink()
    _timeline(vault, "old-name").parent.mkdir(parents=True)
    _timeline(vault, "old-name").write_text("# old-name — timeline\n", encoding="utf-8")
    _commit(vault)
    _run(vault, "2026-11-01 09:00", "a", slug="old-name")
    _timeline(vault, "old-name").replace(_timeline(vault))
    _note(vault, "b", more="renamed")
    _commit(vault)
    assert [(m.state, m.notes) for m in backfill.plan(vault)] == [("none", ())]


@pytest.mark.parametrize("parent", [True, False])
def test_an_imported_timeline_matches_nothing(vault: Path, parent: bool) -> None:
    _timeline(vault).unlink()
    _commit(vault)
    if not parent:
        shutil.rmtree(vault / ".git")
        _git(vault, "init", "-q")
        _git(vault, "config", "user.name", "alex")
        _git(vault, "config", "user.email", "alex@example.invalid")
    _run(vault, "2026-11-01 09:00", "a")
    assert [m.state for m in backfill.plan(vault)] == ["none"]


def test_entries_added_by_one_commit_match_nothing(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a", commit=False)
    _run(vault, "2026-11-02 09:00", "b")
    assert [(m.state, m.notes) for m in backfill.plan(vault)] == [("none", ()), ("none", ())]


def test_a_corrected_heading_matches_nothing(vault: Path) -> None:
    """The commit that corrected the time didn't add the run, so the note it also changed isn't the run's."""
    _run(vault, "2026-11-01 10:00")
    timeline = _timeline(vault)
    text = timeline.read_text(encoding="utf-8")
    timeline.write_text(text.replace("2026-11-01 10:00", "2026-11-01 11:00"), encoding="utf-8")
    _note(vault, "a", more="edited")
    _commit(vault)
    matches = backfill.plan(vault)
    assert [(m.stamp, m.state, m.notes) for m in matches] == [("2026-11-01 11:00", "none", ())]


def test_an_entry_from_a_merged_branch_is_matched(vault: Path) -> None:
    _git(vault, "checkout", "-q", "-b", "side")
    _run(vault, "2026-11-01 09:00", "a")
    _git(vault, "checkout", "-q", "-")
    _note(vault, "b", more="meanwhile")
    _commit(vault)
    _git(vault, "merge", "-q", "--no-ff", "-m", "merge", "side")
    assert backfill.plan(vault)[0].notes == ("a",)


def test_an_entry_written_in_a_merge_commit_matches_nothing(vault: Path) -> None:
    _git(vault, "checkout", "-q", "-b", "side")
    _note(vault, "c", more="side")
    _commit(vault)
    _git(vault, "checkout", "-q", "-")
    _note(vault, "b", more="meanwhile")
    _commit(vault)
    _git(vault, "merge", "-q", "--no-ff", "--no-commit", "side")
    _run(vault, "2026-11-01 09:00", "a")
    assert backfill.plan(vault)[0].state == "none"


@pytest.mark.parametrize(
    "bullets",
    [
        ("```\n  code\n  ```",),  # a fence opened on a bullet's own line
        ("**Did:** ran\n  ```\n  never closed",),
    ],
)
def test_a_bullet_that_would_not_be_read_back_is_neither_planned_nor_written(
    vault: Path, bullets: tuple[str, ...]
) -> None:
    _run(vault, "2026-11-01 09:00", "a", bullets=bullets)
    match = backfill.plan(vault)[0]
    assert (match.state, match.notes) == ("none", ())
    before = _snapshot(vault)
    assert backfill.apply(vault, [dataclasses.replace(match, state="write", notes=("a",))]) == 0
    for _ in range(2):
        assert _cli(vault, "--apply").output.splitlines()[-1] == "Wrote 0 entries."
    assert _snapshot(vault) == before


@pytest.mark.parametrize(
    "line",
    ["* Evidence: [[b]]", "* **Evidence:** [[b]]", "- **Evidence**: [[b]]", "- ```\n- Evidence: [[b]]\n  ```"],
)
def test_an_evidence_line_the_parser_does_not_read_still_counts(vault: Path, line: str) -> None:
    _run(vault, "2026-11-01 09:00", "a", bullets=(f"**Did:** read\n{line}",))
    assert backfill.plan(vault) == []


@pytest.mark.parametrize(
    "rest",
    ["\n  A second paragraph.\n", "\n      a code block\n\n      still the block\n", "\n  ```\n  x\n  ```\n"],
)
def test_the_bullet_does_not_split_another_from_its_content(vault: Path, rest: str) -> None:
    head = "# summary-drift\n\n### 2026-11-01 09:00 · research run\n- **Did:** ran\n"
    after = "\nBy hand.\n"
    _timeline(vault).write_text(head + rest + after, encoding="utf-8")
    _note(vault, "a", more="seen")
    _commit(vault)
    assert backfill.apply(vault, backfill.plan(vault)) == 1
    assert _timeline(vault).read_text(encoding="utf-8") == head + rest + "- Evidence: [[a]]\n" + after


def test_a_fence_left_open_below_the_bullets_takes_the_bullet_above_it_once(vault: Path) -> None:
    _run(vault, "2026-11-01 09:00", "a", bullets=("**Did:** ran\n```\nnever closed",))
    assert _cli(vault, "--apply").output.splitlines()[-1] == "Wrote 1 entry."
    after = _snapshot(vault)
    assert _cli(vault, "--apply").output.splitlines()[-1] == "Wrote 0 entries."
    assert _snapshot(vault) == after
    assert "- **Did:** ran\n- Evidence: [[a]]\n```\n" in _timeline(vault).read_text(encoding="utf-8")
