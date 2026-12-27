"""scout.questions.inbox: the answers inbox file (design D4)."""

from __future__ import annotations

import multiprocessing
from pathlib import Path

import pytest

from scout.errors import QuestionError
from scout.questions import inbox
from scout.questions.inbox import Entry

SAMPLE = """# Answers

<!-- scout:answers v1 - written by `scoutctl questions`; a run removes an entry once it has acted on it -->

## q-3f9a1c2b7d10 · answer · 2026-12-14 10:32
- file: knowledge-base/work/projects/client-renewals.md
- reason: ambiguous-record
- question: Who owns the renewal thread now: Priya or Sam?

> Priya, since 3 Dec.

## q-77c01de4a9b2 · decide · 2026-12-14 10:40
- file: knowledge-base/svj/projects/reserve-account.md
- reason: pick-one
- question: Which bank should hold the new reserve account?

## q-0b5e6a1f33c8 · dismiss · 2026-12-14 10:41
- file: action-items/context/TAXDUE.md
- reason: private-channel
- question: Did you already pay the older balance?
"""


def _vault(tmp_path: Path, v2: bool = True) -> Path:
    v = tmp_path / "vault"
    if v2:
        (v / "scout" / "brain").mkdir(parents=True)
        (v / "scout" / "brain" / "SKILL.md").write_text("brain\n", encoding="utf-8")
    else:
        v.mkdir()
        (v / "SKILL.md").write_text("brain\n", encoding="utf-8")
    return v


def _entry(i: str = "q-aaaaaaaaaaaa", verb: str = "answer", text: str = "", at: str = "2026-12-14 10:32") -> Entry:
    return Entry(i, verb, at, "knowledge-base/work/a.md", "pick-one", "Which one, Alex?", text)


def _path(v: Path) -> Path:
    return v / "inbox" / "answers.md"


def test_render_then_read_round_trips_three_verbs() -> None:
    entries = [
        _entry("q-000000000001", "answer", "Priya, since 3 Dec."),
        _entry("q-000000000002", "decide"),
        _entry("q-000000000003", "dismiss"),
    ]
    assert inbox.parse(inbox.render(entries)) == entries


def test_sample_parses_to_three_entries(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    _path(v).parent.mkdir(parents=True)
    _path(v).write_text(SAMPLE, encoding="utf-8")
    got = inbox.read(v)
    assert [(e.id, e.verb, e.at) for e in got] == [
        ("q-3f9a1c2b7d10", "answer", "2026-12-14 10:32"),
        ("q-77c01de4a9b2", "decide", "2026-12-14 10:40"),
        ("q-0b5e6a1f33c8", "dismiss", "2026-12-14 10:41"),
    ]
    assert got[0].text == "Priya, since 3 Dec."
    assert got[0].reason == "ambiguous-record"
    assert got[1].text == ""
    assert inbox.render(got) == SAMPLE


def test_answer_cannot_forge_an_entry() -> None:
    text = "one\n## q-x · answer\n- file: z\n\nlast"
    out = inbox.render([_entry(text=text)])
    got = inbox.parse(out)
    assert len(got) == 1 and got[0].text == text


def test_missing_file_is_empty(tmp_path: Path) -> None:
    assert inbox.read(_vault(tmp_path)) == []


def test_put_replaces_same_id_and_keeps_other_bytes(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    _path(v).parent.mkdir(parents=True)
    _path(v).write_text(SAMPLE, encoding="utf-8")
    new = Entry("q-77c01de4a9b2", "dismiss", "2026-12-14 11:00", "f.md", "pick-one", "Which bank?", "")
    assert inbox.put(v, new) == _path(v)
    text = _path(v).read_text(encoding="utf-8")
    first, rest = SAMPLE.split("## q-77c01de4a9b2", 1)
    last = "## q-0b5e6a1f33c8" + rest.split("## q-0b5e6a1f33c8", 1)[1]
    assert text.startswith(first) and text.endswith(last)
    assert [(e.id, e.verb) for e in inbox.read(v)] == [
        ("q-3f9a1c2b7d10", "answer"),
        ("q-77c01de4a9b2", "dismiss"),
        ("q-0b5e6a1f33c8", "dismiss"),
    ]


def test_put_creates_file_and_appends(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    inbox.put(v, _entry("q-000000000001"))
    inbox.put(v, _entry("q-000000000002", "decide"))
    assert [e.id for e in inbox.read(v)] == ["q-000000000001", "q-000000000002"]
    assert _path(v).read_text(encoding="utf-8").startswith("# Answers\n")


def test_drop(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    inbox.put(v, _entry("q-000000000001"))
    assert inbox.drop(v, "q-000000000002") is False
    assert inbox.drop(v, "q-000000000001") is True
    text = _path(v).read_text(encoding="utf-8")
    assert text.startswith("# Answers") and "scout:answers v1" in text and "## q-" not in text
    assert inbox.read(v) == []


def test_unreadable_section_survives_put(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    inbox.put(v, _entry("q-000000000001"))
    path = _path(v)
    junk = "## my own notes\nthis is not an entry\n- file\n\n"
    path.write_text(path.read_text(encoding="utf-8") + junk, encoding="utf-8")
    inbox.put(v, _entry("q-000000000002"))
    assert junk in path.read_text(encoding="utf-8")
    inbox.drop(v, "q-000000000001")
    assert junk in path.read_text(encoding="utf-8")
    assert [e.id for e in inbox.read(v)] == ["q-000000000002"]


def test_v1_vault_refuses_put_but_reads(tmp_path: Path) -> None:
    v = _vault(tmp_path, v2=False)
    with pytest.raises(QuestionError, match="upgrade the vault first"):
        inbox.put(v, _entry())
    with pytest.raises(QuestionError, match="upgrade the vault first"):
        inbox.drop(v, "q-aaaaaaaaaaaa")
    (v / "answers.md").write_text(SAMPLE, encoding="utf-8")
    assert len(inbox.read(v)) == 3


def _worker(vault: str, start: int, barrier: multiprocessing.synchronize.Barrier) -> None:
    barrier.wait(60)
    for i in range(start, start + 15):
        inbox.put(Path(vault), _entry(f"q-{i:012x}"))


def test_two_processes_both_land(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    ctx = multiprocessing.get_context("spawn")
    barrier = ctx.Barrier(2)
    procs = [ctx.Process(target=_worker, args=(str(v), s, barrier)) for s in (0, 100)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(120)
        assert p.exitcode == 0
    assert len(inbox.read(v)) == 30


@pytest.mark.parametrize(
    ("verb", "qid", "at"),
    [
        ("approve", "q-3f9a1c2b7d10", "2026-12-14 10:32"),
        ("answer", "q-3F9A1C2B7D10", "2026-12-14 10:32"),
        ("answer", "q-3f9a1c2b7d1", "2026-12-14 10:32"),
        ("answer", "q-3f9a1c2b7d10\n## q-0000000000aa", "2026-12-14 10:32"),
        ("answer", "q-3f9a1c2b7d10", "2026-12-14"),
        ("answer", "q-3f9a1c2b7d10", "2026-12-14 10:32\n## forged"),
    ],
)
def test_put_refuses_a_bad_verb_id_or_time(tmp_path: Path, verb: str, qid: str, at: str) -> None:
    vault = _vault(tmp_path)
    with pytest.raises(QuestionError):
        inbox.put(vault, Entry(qid, verb, at, "f.md", "pick-one", "Which one, Alex?", ""))
    assert inbox.read(vault) == []
