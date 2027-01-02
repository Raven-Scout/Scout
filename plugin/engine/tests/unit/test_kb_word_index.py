"""``scout.kb.word_index``: the words of the notes the owner's own agent may see, and how its searches rank by them.

Every note here is made up. No test measures seconds: running out of time is a deadline that has passed, or a clock
the test moves.
"""

from __future__ import annotations

import os
import sqlite3
import subprocess
import threading
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scout.kb import agent_query as aq
from scout.kb import delegate_trust, hook_paths, listing, note_index, timing, word_index
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.privacy import load_policy

DUET = "delegate:duet"  # profile: owner, and trusted
CONFIG = """\
user:
  name: Alex
privacy:
  delegates:
    duet:
      profile: owner
    helper:
      profile: owner
      never: ["knowledge-base/people/**"]
    codex: {}
"""
WIDGET = "knowledge-base/projects/widget/widget.md"
BUDGET = "knowledge-base/projects/widget/budget.md"
PRIYA = "knowledge-base/people/priya.md"
SETTLED = time.time() - 86_400


def _note(vault: Path, rel: str, text: str, *, days_ago: int = 1) -> Path:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    when = time.time() - days_ago * 86_400
    os.utime(path, (when, when))
    return path


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    root = tmp_path / "vault"
    _note(root, "scout-config.yaml", CONFIG)
    _note(root, WIDGET, "---\nname: Widget\naliases: [Gadget Works]\n---\n# Widget\nA rollout for Northwind.\n")
    _note(root, BUDGET, "# Widget budget\n" + "The widget budget, line by line: widget, widget, widget.\n" * 5)
    _note(root, PRIYA, "---\nname: Priya\nvisibility: private\n---\n# Priya\nLeads the widget rollout.\n")
    _note(root, "knowledge-base/topics/northwind.md", "# Northwind\nA client. They bought the widget.\n")
    _note(root, "action-items/action-items-2026-11-01.md", "- [ ] widget widget widget northwind rollout priya\n")
    _note(root, "knowledge-base/session-log/2026-11-01.md", "# Log\nwidget northwind rollout priya\n")
    delegate_trust.grant(root, "duet", {})
    delegate_trust.grant(root, "helper", {})
    return root


def _search(vault: Path, text: str, scope: str = "all", reader: str = DUET, **kw: Any) -> aq.QueryResult:
    return aq.search(vault, reader, text, scope, kw.pop("limit", 10), **kw)


def _paths(result: aq.QueryResult) -> list[str]:
    return [row["path"] for row in result.results]


def _counted(run: Callable[[], aq.QueryResult]) -> tuple[aq.QueryResult, Any]:
    """The answer, and how many notes the index re-read for it (None: the index didn't answer)."""
    with timing.recording() as spent:
        out = run()
    return out, spent.counts.get("indexed")


def _file(vault: Path, reader: str = DUET) -> Path:
    return note_index.index_path(vault.resolve(), word_index.database(reader))


def _until(check: Callable[[], Any], timeout: float = 30.0) -> None:
    end = time.monotonic() + timeout
    while not check():
        assert time.monotonic() < end
        time.sleep(0.005)


# ----- the right note first ------------------------------------------------------------


@pytest.mark.parametrize(
    ("asked", "first"),
    [
        ("widget", WIDGET),  # the page about it, before the page that says the word most
        ("gadget works", WIDGET),  # an alias
        ("what is the widget budget?", BUDGET),
        ("who is priya", PRIYA),
        ("northwind", "knowledge-base/topics/northwind.md"),
    ],
)
def test_the_page_about_a_thing_comes_first(vault: Path, asked: str, first: str) -> None:
    out, indexed = _counted(lambda: _search(vault, asked))
    assert indexed is not None and _paths(out)[0] == first


def test_the_pages_named_come_before_the_lists_and_logs_that_hold_every_word(vault: Path) -> None:
    paths = _paths(_search(vault, "widget northwind rollout"))
    assert set(paths[:2]) == {WIDGET, "knowledge-base/topics/northwind.md"}


def test_daily_lists_and_logs_come_after_notes(vault: Path) -> None:
    paths = _paths(_search(vault, "widget"))
    assert {p.split("/")[0] + "/" + p.split("/")[1] for p in paths[-2:]} == {
        "action-items/action-items-2026-11-01.md",
        "knowledge-base/session-log",
    }


def test_a_word_comes_before_a_longer_word_that_holds_it(vault: Path) -> None:
    for name, line in {"inside": "a megacogwheel", "starts": "a cogwheel", "whole": "a cog", "none": "a clog"}.items():
        _note(vault, f"knowledge-base/topics/{name}.md", f"# Topic\n{line} here\n")
    assert _paths(_search(vault, "cog")) == ["knowledge-base/topics/whole.md", "knowledge-base/topics/starts.md"]
    # nothing starts with it: the notes with it inside a word are found after all, as a scan finds them
    assert _paths(_search(vault, "gacog")) == ["knowledge-base/topics/inside.md"]


def test_who_leads_finds_the_lead(vault: Path) -> None:
    _note(vault, "knowledge-base/projects/beacon/beacon.md", "---\nname: Beacon\n---\n# Beacon\nLead: Sam Okoye.\n")
    _note(vault, "knowledge-base/projects/beacon/plan.md", "# Beacon plan\nBeacon, beacon, beacon.\n")
    top = _search(vault, "Who leads Beacon?").results[0]
    assert top["path"] == "knowledge-base/projects/beacon/beacon.md" and "leads" in top["matched_terms"]
    assert {"line": 5, "text": "Lead: Sam Okoye."} in top["snippets"]


def test_a_nickname_finds_its_page_before_the_pages_that_use_it(vault: Path) -> None:
    _note(
        vault, "knowledge-base/people/samuel-okoye.md", "---\nname: Samuel Okoye\naliases:\n  - Okky\n---\n# Samuel\n"
    )
    for i in range(5):
        _note(vault, f"knowledge-base/projects/p{i}/p{i}.md", f"# P{i}\nOkky said yes. Okky again. Okky leads.\n")
    assert _paths(_search(vault, "Okky"))[0] == "knowledge-base/people/samuel-okoye.md"
    assert _paths(_search(vault, "who is Okky?"))[0] == "knowledge-base/people/samuel-okoye.md"


def test_a_heading_is_a_title_when_the_note_has_no_other(vault: Path) -> None:
    """Most notes have no name:, title: or aliases:, only a heading, and a file name that need not say the same."""
    _note(
        vault,
        "knowledge-base/topics/n1.md",
        "---\n# kept by hand\ntype: topic\n---\n# Turbine leasing terms\nSee below.\n",
    )
    for i in range(5):
        _note(
            vault, f"knowledge-base/projects/p{i}/p{i}.md", f"# P{i}\nTurbine leasing, turbine terms, leasing terms.\n"
        )
    assert _paths(_search(vault, "turbine leasing terms"))[0] == "knowledge-base/topics/n1.md"
    with sqlite3.connect(_file(vault)) as con:
        names = {n for (n,) in con.execute("SELECT name FROM names JOIN notes USING (id) WHERE path LIKE '%/n1.md'")}
    assert names == {"n1", "turbine leasing terms"}  # not the comment in its frontmatter


def test_equal_notes_come_latest_updated_first(vault: Path) -> None:
    _note(vault, "knowledge-base/topics/a.md", "---\nlast_updated: 2026-03-01\n---\nthe turbine\n", days_ago=1)
    _note(vault, "knowledge-base/topics/b.md", "---\nlast_updated: 2026-09-01\n---\nthe turbine\n", days_ago=90)
    _note(vault, "knowledge-base/topics/c.md", "---\nlast_updated: 2026-06-01\n---\nthe turbine\n", days_ago=30)
    names = [Path(p).stem for p in _paths(_search(vault, "turbine"))]
    assert names == ["b", "c", "a"]  # by what the note says, not its file's date


def test_words_most_notes_hold_dont_count_in_a_large_vault(vault: Path) -> None:
    for i in range(word_index._COMMON_FROM):
        _note(vault, f"knowledge-base/sources/s{i}.md", f"# Source {i}\nwho is the lead on this and that\n")
    out = _search(vault, "who is the lead on the widget")
    assert _paths(out)[0] == WIDGET and out.extra["total_matching_notes"] < 10


def test_accents_and_scripts_without_spaces_are_found(vault: Path) -> None:
    _note(vault, "knowledge-base/people/zoe.md", "# Zoë Müller\nMet in Kraków.\n")
    _note(vault, "knowledge-base/topics/tokyo.md", "# Offices\n来年は東京都庁の近くに引っ越す予定です。\n")
    assert _paths(_search(vault, "zoe muller"))[0] == "knowledge-base/people/zoe.md"
    assert _paths(_search(vault, "Kraków")) == ["knowledge-base/people/zoe.md"]
    assert _paths(_search(vault, "東京")) == ["knowledge-base/topics/tokyo.md"]


@pytest.mark.parametrize(
    ("asked", "line"),
    [
        ("ガイド", "開発ガイドを更新しました。"),  # voiced kana
        ("データベース", "顧客データベースの移行"),
        ("회의", "다음주 회의에서 논의"),  # a two-syllable word with its ending
        ("회의", "팀회의록 정리"),
    ],
)
def test_a_japanese_or_korean_word_inside_a_run_is_found(vault: Path, asked: str, line: str) -> None:
    rel = "knowledge-base/topics/asked.md"
    _note(vault, rel, f"# Topic\n{line}\n")
    out, indexed = _counted(lambda: _search(vault, asked))
    assert indexed is not None and _paths(out) == [rel]
    assert out.results[0]["matched_terms"] == [asked] and out.results[0]["snippets"]


def test_a_word_in_many_unspaced_runs_is_found_in_all_of_them(vault: Path) -> None:
    for i in range(80):
        _note(vault, f"knowledge-base/topics/m{i}.md", f"# Topic\n第{chr(0x4E00 + i)}回会議{chr(0x5E00 + i)}資料\n")
    assert _search(vault, "会議").extra["total_matching_notes"] == 80


@pytest.mark.parametrize(
    "asked", ["widget", "roll", "northwind rollout", "gadget-works", "priya's", "2026", "zeppelin"]
)
def test_the_index_finds_every_note_a_scan_finds(vault: Path, monkeypatch: pytest.MonkeyPatch, asked: str) -> None:
    indexed = set(_paths(_search(vault, asked)))
    monkeypatch.setattr(word_index, "search", lambda *_a, **_kw: None)
    assert indexed >= set(_paths(_search(vault, asked)))


def test_an_answer_has_the_same_shape_either_way(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    indexed = _search(vault, "priya rollout", "people")
    monkeypatch.setattr(word_index, "search", lambda *_a, **_kw: None)
    scanned = _search(vault, "priya rollout", "people")
    assert indexed.extra == scanned.extra and indexed.labels == scanned.labels
    (one,), (other,) = indexed.results, scanned.results
    assert one["private"] is True and one.keys() == other.keys()
    assert one["matched_terms"] == other["matched_terms"] == ["priya", "rollout"]
    assert one["snippets"] == [
        {"line": 2, "text": "name: Priya"},
        {"line": 5, "text": "# Priya"},
        {"line": 6, "text": "Leads the widget rollout."},
    ]


# ----- it holds and shows only what the agent may see ------------------------------------


def _indexed_paths(vault: Path, reader: str = DUET) -> set[str]:
    with sqlite3.connect(_file(vault, reader)) as con:
        return {p for (p,) in con.execute("SELECT path FROM notes")}


def test_the_index_holds_only_notes_the_agent_may_see(vault: Path) -> None:
    hidden = {
        ".scout-logs/run.md": "secretplumbing",
        "knowledge-base/from-agents/codex/n.md": "secretagent",
        ".scout-inbox/n.md": "secretinbox",
    }
    for rel, word in hidden.items():
        _note(vault, rel, f"# N\n{word} widget\n")
    _search(vault, "widget")
    assert not _indexed_paths(vault) & hidden.keys()
    assert all(word.encode() not in _file(vault).read_bytes() for word in hidden.values())


def test_each_agent_has_its_own_index(vault: Path) -> None:
    _search(vault, "priya")
    out = _search(vault, "priya", reader="delegate:helper")  # may never see knowledge-base/people/
    assert PRIYA not in _paths(out) and PRIYA not in _indexed_paths(vault, "delegate:helper")
    assert PRIYA in _indexed_paths(vault) and _file(vault) != _file(vault, "delegate:helper")
    assert b"leads" not in _file(vault, "delegate:helper").read_bytes()


def test_a_note_the_agent_may_no_longer_see_leaves_the_index_and_its_file(vault: Path) -> None:
    _note(vault, "knowledge-base/people/sam.md", "# Sam\nzebrafish and widget\n")
    assert _paths(_search(vault, "zebrafish")) == ["knowledge-base/people/sam.md"]
    assert b"zebrafish" in _file(vault).read_bytes()
    _note(
        vault,
        "scout-config.yaml",
        CONFIG.replace("    helper:", "      never: ['knowledge-base/people/sam*']\n    helper:"),
    )
    assert _paths(_search(vault, "zebrafish")) == []
    assert "knowledge-base/people/sam.md" not in _indexed_paths(vault)
    assert b"zebrafish" not in _file(vault).read_bytes()


def test_new_label_rules_need_no_rebuild(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The index stores no label: what an upgraded engine hides is not among the files it is asked about."""
    _search(vault, "widget")
    from scout.kb import read as kb_read

    real = kb_read.visible_to
    monkeypatch.setattr(kb_read, "visible_to", lambda label, *a: label.path != PRIYA and real(label, *a))
    out, indexed = _counted(lambda: _search(vault, "priya widget"))
    assert indexed == 0 and PRIYA not in _paths(out) and PRIYA not in _indexed_paths(vault)


def test_a_note_hidden_since_the_listing_gives_the_index_no_words(vault: Path) -> None:
    kept = listing.ListingCache([g for globs in aq.SCOPES.values() for g in globs])
    policy = load_policy(vault)
    before = kept.newest(vault, policy)
    assert before is not None
    path = _note(vault, PRIYA, "---\ndelegate_scope: [codex]\n---\n# Priya\nzebrafish\n")  # another agent's alone
    stats = {**before.stats, PRIYA: path.lstat()}  # its new bytes, under the label it had
    files = before.files(DUET, policy, ("**/*.md",))
    notes = word_index.Notes.listed(vault, DUET, policy, files, stats, lambda rel: rel)
    assert PRIYA in notes.keys
    found = word_index.search(notes, "zebrafish", ["zebrafish"], list(notes.keys), lambda _rel: 1.0)
    assert found is not None and found.hits == [] and b"zebrafish" not in _file(vault).read_bytes()


def test_a_changed_note_is_shown_as_it_is_now_or_left_out(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    kept = listing.ListingCache([g for globs in aq.SCOPES.values() for g in globs])
    kept.fresh_wait = 30.0
    before = _search(vault, "rollout", listings=kept)
    assert WIDGET in _paths(before) and PRIYA in _paths(before)
    monkeypatch.setattr(kept, "newest", lambda *_a, **_kw: kept._kept[str(vault.resolve())])  # no newer listing
    _note(vault, WIDGET, "# Widget\nNothing to see.\n")
    _note(vault, PRIYA, "# Priya\nNow in the open: the rollout.\n")
    rows = {row["path"]: row for row in _search(vault, "rollout", listings=kept).results}
    assert WIDGET not in rows and rows[PRIYA]["private"] is False


def test_no_other_agent_is_answered_from_the_index(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    identity = ["-c", "user.name=Alex", "-c", "user.email=alex@example.com", "-c", "commit.gpgsign=false"]
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "notes"]):
        subprocess.run(["git", "-C", str(vault), *identity, *args], check=True)
    delegate_trust.revoke(vault, "duet", {})
    monkeypatch.setattr(word_index, "search", lambda *_a, **_kw: pytest.fail("a narrower reader reached the index"))
    for reader in (DUET, "delegate:codex", "elsewhere"):
        assert PRIYA not in _paths(_search(vault, "widget", reader=reader))
    assert not _file(vault).exists()


def test_the_index_is_the_owners_alone_and_never_in_the_vault(vault: Path) -> None:
    _search(vault, "widget")
    path = _file(vault)
    assert path.stat().st_mode & 0o777 == 0o600 and path.parent.stat().st_mode & 0o777 == 0o700
    assert path.parent == hook_paths.account_home() / ".local/state/scout" / hook_paths.NOTE_INDEX_NAME
    assert not list(vault.rglob("*.sqlite*"))


def test_the_index_holds_no_sentence_of_a_note(vault: Path) -> None:
    _search(vault, "widget")
    assert b"Leads the widget" not in _file(vault).read_bytes()
    with sqlite3.connect(_file(vault)) as con:
        assert set(con.execute("SELECT names, path, body FROM words")) == {(None, None, None)}


def test_a_run_never_opens_it(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_MODE", "dreaming")
    out, indexed = _counted(lambda: _search(vault, "widget"))
    assert indexed is None and WIDGET in _paths(out) and not _file(vault).exists()


# ----- it keeps up ------------------------------------------------------------------------


def test_only_changed_notes_are_read_again(vault: Path) -> None:
    out, indexed = _counted(lambda: _search(vault, "widget"))
    assert indexed == out.extra["notes_in_scope"] == 6
    assert _counted(lambda: _search(vault, "widget"))[1] == 0
    _note(vault, PRIYA, "# Priya\nzebrafish\n", days_ago=2)
    _note(vault, "knowledge-base/topics/new.md", "# New\nzebrafish\n", days_ago=2)
    (vault / BUDGET).unlink()
    out, indexed = _counted(lambda: _search(vault, "zebrafish"))
    assert indexed == 2 and set(_paths(out)) == {PRIYA, "knowledge-base/topics/new.md"}
    assert BUDGET not in _paths(_search(vault, "budget"))


def test_a_note_still_being_written_is_read_again(vault: Path) -> None:
    _note(vault, PRIYA, "# Priya\nwidget\n", days_ago=0)
    assert _counted(lambda: _search(vault, "widget"))[1] == 6
    assert _counted(lambda: _search(vault, "widget"))[1] == 1


def test_a_scope_indexes_its_own_notes_first(vault: Path) -> None:
    out, indexed = _counted(lambda: _search(vault, "widget", "people"))
    assert indexed == 1 and _paths(out) == [PRIYA] and out.extra["partial"] is False


class Clock:
    """A clock that passes the deadline after so many notes were read."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, notes: int) -> None:
        self.left = notes
        real = word_index._words_of

        def read(*args: Any) -> Any:
            self.left -= 1
            return real(*args)

        monkeypatch.setattr(word_index, "_words_of", read)
        monkeypatch.setattr(word_index, "_left", lambda _deadline: 1.0 if self.left > 0 else 0.0)


def test_a_search_out_of_time_answers_from_what_is_indexed_and_the_next_goes_on(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = Clock(monkeypatch, 2)
    out = _search(vault, "widget")
    assert out.extra["partial"] is True and out.extra["truncated"] is True
    assert (out.extra["searched_notes"], out.extra["notes_in_scope"]) == (2, 6)
    assert set(_paths(out)) == {WIDGET, BUDGET}  # canonical notes first
    clock.left = 100
    out, indexed = _counted(lambda: _search(vault, "widget"))
    assert indexed == 4 and out.extra["partial"] is False


def test_a_search_out_of_time_before_its_first_note_says_ask_again(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    Clock(monkeypatch, 0)
    with pytest.raises(aq.QueryError, match="ask again") as e:
        _search(vault, "widget")
    assert e.value.kind == "timed_out"


def test_a_server_goes_on_indexing_by_itself(vault: Path) -> None:
    lines: list[str] = []
    kept = listing.ListingCache([g for globs in aq.SCOPES.values() for g in globs], log=lines.append)
    kept.fresh_wait = 30.0
    _search(vault, "widget", "people", listings=kept)
    _until(lambda: any(line.startswith("indexed ") for line in lines))
    assert next(line for line in lines if line.startswith("indexed ")).startswith("indexed 5 notes in ")
    assert _counted(lambda: _search(vault, "widget", "all", listings=kept))[1] == 0


def test_one_thread_at_a_time_goes_on_indexing(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    go, started = threading.Event(), []
    monkeypatch.setattr(word_index, "_with_words", lambda *_a: (started.append(1), go.wait(30), 0)[-1])
    notes = word_index.Notes(vault.resolve(), DUET, load_policy(vault), {})
    for _ in range(3):
        word_index.catch_up_later(notes)
    _until(lambda: started)
    go.set()
    _until(lambda: not word_index._later)
    assert started == [1]


def test_searches_at_once_read_each_note_once(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for i in range(3 * word_index.BATCH):
        _note(vault, f"knowledge-base/sources/s{i}.md", f"# Source {i}\nwidget\n")
    read: list[str] = []
    real = word_index._words_of
    monkeypatch.setattr(word_index, "_words_of", lambda notes, rel: (read.append(rel), real(notes, rel))[1])
    answers: list[aq.QueryResult] = []
    threads = [threading.Thread(target=lambda: answers.append(_search(vault, "widget"))) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(read) == len(set(read)) and len({tuple(_paths(a)) for a in answers}) == 1


# ----- when it can't be used -----------------------------------------------------------


def test_an_index_of_another_version_is_built_again(vault: Path) -> None:
    before = _paths(_search(vault, "widget"))
    with sqlite3.connect(_file(vault)) as con:
        con.execute("PRAGMA user_version = 99")
    out, indexed = _counted(lambda: _search(vault, "widget"))
    assert indexed == 6 and _paths(out) == before


def test_a_damaged_index_is_built_again(vault: Path) -> None:
    before = _paths(_search(vault, "widget"))
    _file(vault).write_bytes(b"not a database" * 1000)
    out, indexed = _counted(lambda: _search(vault, "widget"))
    assert indexed == 6 and _paths(out) == before


def test_the_link_index_and_the_word_index_leave_each_other_alone(vault: Path) -> None:
    _search(vault, "widget")
    assert note_index.backlinks(vault.resolve(), "owner", WIDGET) is not None
    note_index.index_path(vault.resolve()).unlink()
    assert _counted(lambda: _search(vault, "widget"))[1] == 0


def test_while_busy_or_without_fts5_a_search_reads_the_notes(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _search(vault, "widget")
    monkeypatch.setattr(note_index, "BUSY_TIMEOUT_MS", 20)
    _note(vault, PRIYA, "# Priya\nwidget again\n")  # a change: the search must write
    holder = sqlite3.connect(_file(vault), isolation_level=None)
    holder.execute("BEGIN IMMEDIATE")
    out, indexed = _counted(lambda: _search(vault, "widget"))
    holder.close()
    assert indexed is None and WIDGET in _paths(out) and out.extra["partial"] is False

    _file(vault).unlink()
    old = word_index._TABLES[-1].replace("fts5", "fts5_that_is_missing")
    monkeypatch.setattr(word_index, "_TABLES", (*word_index._TABLES[:-1], old))
    out, indexed = _counted(lambda: _search(vault, "widget"))
    assert indexed is None and WIDGET in _paths(out)


@pytest.mark.parametrize("asked", ["rollout zzyzx", "how does rollout deploy", "rollout gadget"])
def test_a_word_no_note_in_scope_holds_does_not_hide_the_notes_that_hold_the_rest(vault: Path, asked: str) -> None:
    for i in range(60):  # enough notes for "rollout" to be a word that most of them hold
        _note(vault, f"knowledge-base/topics/t{i}.md", f"# Topic {i}\nPart of the rollout.\n")
    out, indexed = _counted(lambda: _search(vault, asked, "topics", limit=50))
    assert indexed is not None and out.extra["total_matching_notes"] == 60


def test_a_search_does_not_wait_past_its_deadline_to_clear_a_deleted_note(vault: Path) -> None:
    _search(vault, "widget")
    (vault / BUDGET).unlink()
    lock = word_index._locks[(str(vault.resolve()), DUET)]
    answers: list[list[str]] = []
    with lock:  # a batch stuck on a file that can't be read holds it
        search = threading.Thread(
            target=lambda: answers.append(_paths(_search(vault, "widget", deadline=time.monotonic() + 1))), daemon=True
        )
        search.start()
        search.join(30)
        assert answers and BUDGET not in answers[0] and WIDGET in answers[0]
    _search(vault, "widget")  # the next one takes it out
    con = sqlite3.connect(_file(vault))
    assert con.execute("SELECT count(*) FROM notes WHERE path = ?", (BUDGET,)).fetchone() == (0,)
    con.close()


@pytest.mark.parametrize("asked", ["회의", "ガイド"])
def test_a_note_whose_name_and_text_are_decomposed_is_found(vault: Path, asked: str) -> None:
    """As a Mac may store a file name: each letter in parts."""
    rel = unicodedata.normalize("NFD", f"knowledge-base/topics/{asked}.md")
    _note(vault, rel, unicodedata.normalize("NFD", f"# Topic\n新{asked}書\n"))
    assert _paths(_search(vault, asked)) == [rel]


@pytest.mark.parametrize(
    ("asked", "line"),
    [
        ("strasse", "in der Straße"),
        ("mueller", "Herr Müller kommt"),
        ("Müller", "Herr Mueller kommt"),
        ("елка", "новая ёлка"),
        ("отчет", "отчёт готов"),
        ("lodz", "biuro Łódź"),
    ],
)
def test_a_word_is_found_however_its_accents_are_typed(vault: Path, asked: str, line: str) -> None:
    rel = "knowledge-base/topics/asked.md"
    _note(vault, rel, f"# Topic\n{line}\n")
    out, indexed = _counted(lambda: _search(vault, asked))
    assert indexed is not None and _paths(out) == [rel]
    assert out.results[0]["matched_terms"] == [asked.lower()] and out.results[0]["snippets"]


def test_a_page_is_found_by_its_name_with_the_umlaut_spelled_out(vault: Path) -> None:
    _note(vault, "knowledge-base/people/jm.md", "---\nname: Jürgen Müller\n---\n# J\n")
    _note(vault, "knowledge-base/topics/notes.md", "# Notes\nMüller, Müller, Müller and Jürgen.\n")
    assert _paths(_search(vault, "juergen mueller"))[0] == "knowledge-base/people/jm.md"
