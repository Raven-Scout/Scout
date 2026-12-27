"""Edges of scout.questions the feature tests do not reach: a held lock, damaged files, odd inbox entries."""

from __future__ import annotations

import fcntl
from datetime import date
from pathlib import Path

import pytest

from scout.errors import QuestionError
from scout.questions import inbox, lock, report, state
from scout.questions.inbox import Entry

TODAY = date(2026, 12, 14)


def _vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    (v / "scout" / "brain").mkdir(parents=True)
    (v / "scout" / "brain" / "SKILL.md").write_text("brain\n", encoding="utf-8")
    return v


def test_a_held_lock_gives_up_after_the_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    v = _vault(tmp_path)
    monkeypatch.setattr(lock, "LOCK_TIMEOUT_S", 0.05)
    (v / ".scout-state").mkdir()
    with open(v / ".scout-state" / "questions.lock", "a") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX)
        with pytest.raises(QuestionError, match="another questions write holds"):
            with lock.questions_lock(v):
                pass


def _state_file(v: Path, text: str | bytes) -> None:
    p = v / ".scout-state" / "questions.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))


@pytest.mark.parametrize(
    ("raw", "why"),
    [
        ('{"schema_version": 2}', "not a schema_version 1 document"),
        ("[]", "not a schema_version 1 document"),
        ('{"schema_version": 1, "snoozed": [], "stoplist": []}', "wrong shape"),
        ('{"schema_version": 1, "snoozed": {}, "stoplist": {}}', "wrong shape"),
        ('{"schema_version": 1, "snoozed": {}, "stoplist": [{"file": "a.md"}]}', "a stoplist row has no id"),
        ('{"schema_version": 1, "snoozed": {}, "stoplist": ["q-aaaaaaaaaaaa"]}', "a stoplist row has no id"),
    ],
)
def test_a_damaged_state_file_is_refused(tmp_path: Path, raw: str, why: str) -> None:
    v = _vault(tmp_path)
    _state_file(v, raw)
    with pytest.raises(QuestionError, match=why):
        state.load(v)


def test_a_state_file_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    _state_file(v, b"\xff\xfe{}")
    with pytest.raises(QuestionError, match="not UTF-8"):
        state.load(v)


def test_an_inbox_that_is_not_utf8_is_refused(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    (v / "inbox").mkdir()
    (v / "inbox" / "answers.md").write_bytes(b"\xff\xfe# Answers\n")
    with pytest.raises(QuestionError, match="not UTF-8"):
        inbox.read(v)


@pytest.mark.parametrize(
    "chunk",
    [
        # A field after the quoted answer: the entry was edited by hand.
        "## q-3f9a1c2b7d10 · answer · 2026-12-14 10:32\n- file: a.md\n- reason: pick-one\n> Sam\n- question: Who?\n",
        # A line that is neither a field nor the answer.
        "## q-3f9a1c2b7d10 · answer · 2026-12-14 10:32\n- file: a.md\nsomething else\n",
        # No question field.
        "## q-3f9a1c2b7d10 · decide · 2026-12-14 10:32\n- file: a.md\n- reason: pick-one\n",
        # No file field.
        "## q-3f9a1c2b7d10 · decide · 2026-12-14 10:32\n- reason: pick-one\n- question: Who?\n",
    ],
)
def test_an_entry_that_does_not_parse_is_skipped(chunk: str) -> None:
    assert inbox.parse(inbox.HEADER + "\n" + chunk) == []


def test_an_empty_inbox_file_gets_its_header_back(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    (v / "inbox").mkdir()
    (v / "inbox" / "answers.md").write_text("\n\n", encoding="utf-8")
    entry = Entry("q-3f9a1c2b7d10", "decide", "2026-12-14 10:32", "a.md", "pick-one", "Who owns it, Priya or Sam?", "")
    path = inbox.put(v, entry)
    text = path.read_text(encoding="utf-8")
    assert text.startswith(inbox.HEADER.rstrip("\n"))
    assert inbox.read(v) == [entry]


def test_a_bad_asked_time_is_never_stale() -> None:
    assert report._stale("not a time", TODAY) is False
    assert report._stale(None, TODAY) is False


def test_an_inbox_entry_with_an_unknown_reason_sorts_as_unsorted(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    e = Entry("q-3f9a1c2b7d10", "answer", "2026-12-14 10:32", "a.md", "no-such-reason", "Who?", "Sam")
    assert report._entry_row(v, e)["kind"] == "unsorted"


def test_a_reader_that_reads_nothing_is_allowed_nothing(tmp_path: Path) -> None:
    gate = report._Gate(_vault(tmp_path), "nobody-at-all")
    assert gate.reads is False
    assert gate.allows("knowledge-base/work/a.md") is False


def test_the_text_report_lists_reasked_and_malformed_markers() -> None:
    doc = {
        "counts": {"open": 0, "snoozed": 0, "waiting": 0},
        "questions": [],
        "reasked": [{"id": "q-aaaaaaaaaaaa", "file": "a.md", "line": 3, "question": "Who, Alex?"}],
        "malformed": [{"file": "b.md", "line": 9, "text": "[needs: no reason]"}],
    }
    text = report.format_text(doc)
    assert "reasked (on the stoplist, do not ask): q-aaaaaaaaaaaa\ta.md:3\tWho, Alex?" in text
    assert "malformed: b.md:9\t[needs: no reason]" in text


def test_frontmatter_without_a_closing_fence_has_no_space() -> None:
    from scout.questions import collect

    assert collect._frontmatter_space("---\nspace: work\nno closing fence\n") is None
    assert collect._frontmatter_space("no frontmatter\n") is None
    assert collect._frontmatter_space("---\nspace: 'work' # the job\n---\nbody\n") == "work"


def test_a_long_passage_is_cut_at_a_word() -> None:
    from scout.questions import collect

    # 7 characters a word, so the limit falls inside one and the cut goes back to the space before it.
    text = ("abcdef " * 100).strip()
    cut = collect._cap(text)
    assert len(cut) <= collect.PASSAGE_MAX
    assert cut.endswith(" abcdef…")


def test_a_table_row_without_a_closing_pipe_keeps_its_last_cell() -> None:
    from scout.questions import collect

    assert collect._cells("| PROJ-1234 | Who owns it, Priya or Sam?") == ["PROJ-1234", "Who owns it, Priya or Sam?"]
    assert collect._cells("| a \\| b | [[note|alias]] |") == ["a | b", "[[note|alias]]"]


def test_git_log_search_outside_a_repository_finds_nothing(tmp_path: Path) -> None:
    from scout.questions import collect

    assert collect._git_log_search(tmp_path, "a.md", "[needs:") == []


def test_git_log_search_without_git_finds_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.questions import collect

    def missing(*_a: object, **_k: object) -> None:
        raise FileNotFoundError("git")

    monkeypatch.setattr(collect.subprocess, "run", missing)
    assert collect._git_log_search(tmp_path, "a.md", "[needs:") == []


# --- review of #1086: safe reads, paths outside the vault, the ask cache and the answer cap ---------------------


def test_a_fifo_or_a_link_at_the_inbox_is_refused_not_followed(tmp_path: Path) -> None:
    import os

    v = _vault(tmp_path)
    (v / "inbox").mkdir()
    os.mkfifo(v / "inbox" / "answers.md")
    with pytest.raises(QuestionError, match="isn't a plain file"):
        inbox.read(v)  # would block forever on a plain read
    (v / "inbox" / "answers.md").unlink()
    (tmp_path / "elsewhere.md").write_text(inbox.HEADER, encoding="utf-8")
    (v / "inbox" / "answers.md").symlink_to(tmp_path / "elsewhere.md")
    with pytest.raises(QuestionError, match="can't be read as a plain file"):
        inbox.read(v)


def test_a_link_at_the_state_file_is_refused(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    (v / ".scout-state").mkdir()
    (tmp_path / "state.json").write_text('{"schema_version": 1}', encoding="utf-8")
    (v / ".scout-state" / "questions.json").symlink_to(tmp_path / "state.json")
    with pytest.raises(QuestionError, match="can't be read as a plain file"):
        state.load(v)


@pytest.mark.parametrize("file", ["../outside.md", "/etc/passwd", "knowledge-base/../../x.md", "~/notes.md"])
def test_an_inbox_entry_naming_a_place_outside_the_vault_is_skipped(file: str) -> None:
    chunk = f"## q-3f9a1c2b7d10 · decide · 2026-12-14 10:32\n- file: {file}\n- reason: pick-one\n- question: Who?\n"
    assert inbox.parse(inbox.HEADER + "\n" + chunk) == []


def test_a_path_outside_the_vault_is_never_allowed_or_given_a_space(tmp_path: Path) -> None:
    from scout.questions import collect

    v = _vault(tmp_path)
    gate = report._Gate(v, "owner")
    assert gate.allows("../outside.md") is False
    assert collect.space_of_file(v, "../outside.md") is None


def test_an_ask_cache_row_with_a_number_is_dropped(tmp_path: Path) -> None:
    import json

    from scout.questions import collect

    v = _vault(tmp_path)
    cache = v / collect.CACHE_REL
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(
        json.dumps({"entries": {"q-aaaaaaaaaaaa": {"asked_at": 5}, "q-bbbbbbbbbbbb": {"asked_at": None}}}),
        encoding="utf-8",
    )
    assert set(collect._AskedCache(v).entries) == {"q-bbbbbbbbbbbb"}
