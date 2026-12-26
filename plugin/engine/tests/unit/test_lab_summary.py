from __future__ import annotations

import datetime as dt
import json
import shutil
from pathlib import Path

import pytest

from scout.errors import LabError
from scout.lab import paths, summary
from scout.lab.model import CLOSE_PREFIX, Comment, Thread
from scout.scripts import session_context_kb as kbs
from tests.unit.lab_vouch_helpers import vouch_owner_comments

FIXTURES = Path(__file__).parent.parent / "fixtures" / "lab"
BEFORE = dt.datetime(2026, 11, 21, 12, 0, tzinfo=dt.UTC)
AFTER = dt.datetime(2026, 11, 21, 13, 30, tzinfo=dt.UTC)
REL = "knowledge-base/lab/summary-drift/summary-drift.md"
E1_REL = "knowledge-base/lab/summary-drift/experiments/summary-drift-E1-baseline.md"
E2_REL = "knowledge-base/lab/summary-drift/experiments/summary-drift-E2-section-hash.md"
# What a delegate sees of the fixture thread: the front page and both (normal) experiment notes.
SEEN = {REL: "normal", E1_REL: "normal", E2_REL: "normal"}


def _vault(tmp_path: Path) -> Path:
    shutil.copytree(FIXTURES / "summary-drift", paths.thread_dir(tmp_path, "summary-drift"))
    vouch_owner_comments(tmp_path, "summary-drift")  # as if the owner had posted them through the app
    return tmp_path


def _edit_front(vault: Path, old: str, new: str) -> None:
    front = paths.front_page(vault, "summary-drift")
    text = front.read_text(encoding="utf-8")
    assert old in text
    front.write_text(text.replace(old, new, 1), encoding="utf-8")


def _thread(doc: dict) -> dict:
    assert len(doc["threads"]) == 1
    return doc["threads"][0]


NOW = BEFORE
STUDY_NOTES = tuple(
    f"knowledge-base/projects/drift-studies/research/{name}.md"
    for name in ("drift-T1-length-rule", "drift-T2-cited-hash", "drift-T3-prereg")
)
STUDY_SEEN = (*SEEN, *STUDY_NOTES)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    """The fixture thread plus its study notes (T1-T3 visible, T4 private, one topic note ignored)."""
    root = _vault(tmp_path)
    shutil.copytree(FIXTURES.parent / "lab-projects", root / "knowledge-base" / "projects")
    return root


def test_show_carries_feed_and_standing(vault: Path) -> None:
    doc = summary.lab_thread(vault, "summary-drift", now=NOW)
    assert doc["standing"]["as_of"] == "2026-11-21T09:00" and doc["standing"]["results_since"] == 2
    # T4 (Nov 22) and T1 (Nov 21, no time); the 01:11 run came before the 09:00 stamp
    assert doc["feed"][0]["id"] == "T4"  # a full reader sees T4 (2026-11-22)
    assert {r["id"] for r in doc["in_progress"]} == {"T2", "T3"} and doc["private_results"] == 0


def test_partial_reader_never_sees_a_private_study(vault: Path) -> None:
    labels = {rel: "normal" for rel in STUDY_SEEN}
    doc = summary.lab_thread(vault, "summary-drift", labels=labels, full=False, now=NOW)
    text = json.dumps(doc) + json.dumps(summary.lab_list(vault, labels, full=False, now=NOW))
    assert "T4" not in text and "drift-T4" not in text and doc["private_results"] == 1
    assert doc["standing"]["results_since"] == 1  # counted over what this reader can see: T1


def test_list_row_latest(vault: Path) -> None:
    [row] = summary.lab_list(vault, None, full=True, now=NOW)["threads"]
    assert row["latest"]["id"] == "T4" and row["in_progress"] == 2
    assert set(row["latest"]) == {"kind", "id", "headline", "verdict", "date"}
    assert row["standing_as_of"] == "2026-11-21T09:00" and row["results_since_standing"] == 2


def test_empty_standing_reads_as_none_in_show_and_list(vault: Path) -> None:
    front = paths.front_page(vault, "summary-drift")
    text = front.read_text(encoding="utf-8")
    start, end = (
        text.index("## Where it stands\n") + len("## Where it stands\n"),
        text.index("## Current understanding"),
    )
    front.write_text(text[:start] + "\n" + text[end:], encoding="utf-8")
    assert summary.lab_thread(vault, "summary-drift", now=NOW)["standing"] is None
    [row] = summary.lab_list(vault, None, full=True, now=NOW)["threads"]
    assert row["standing_as_of"] is None and row["results_since_standing"] is None


def test_list_scans_research_folders_once(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    shutil.copytree(FIXTURES / "summary-drift", paths.thread_dir(vault, "second"))
    (paths.thread_dir(vault, "second") / "summary-drift.md").rename(paths.front_page(vault, "second"))
    (paths.thread_dir(vault, "second") / "summary-drift-timeline.md").rename(paths.timeline_path(vault, "second"))
    calls: list[Path] = []
    real = summary.studies.scan

    def counting(v: Path) -> list:
        calls.append(v)
        return real(v)

    monkeypatch.setattr(summary.studies, "scan", counting)
    assert len(summary.lab_list(vault, None, full=True, now=NOW)["threads"]) == 2
    assert len(calls) == 1


def test_feed_is_capped_at_50(vault: Path) -> None:
    research = vault / "knowledge-base" / "projects" / "drift-studies" / "research"
    for n in range(60):
        day = f"2026-10-{n % 28 + 1:02d}"
        head = f"type: lab-experiment\nthread: summary-drift\nid: B{n}\nstatus: done\ncompleted: {day}"
        (research / f"bulk-{n}.md").write_text(f"---\n{head}\n---\n# Bulk {n}\n\nDone.\n", encoding="utf-8")
    assert len(summary.lab_thread(vault, "summary-drift", now=NOW)["feed"]) == 50


def test_broken_row_has_the_new_keys(vault: Path) -> None:
    thread = summary.load_thread(vault, "summary-drift")
    row = summary._broken_summary(vault, thread, ValueError("x"), set())
    assert row["latest"] is None and row["in_progress"] == 0
    assert row["standing_as_of"] is None and row["results_since_standing"] is None


def test_visible_reads_the_label_map() -> None:
    assert summary._visible(None, True)("anything")
    seen = summary._visible({"a.md": "normal", "b.md": "private"}, False)
    assert seen("a.md") and not seen("b.md") and not seen("c.md")


def test_list_counts_fixture(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    doc = summary.lab_list(vault, SEEN, full=False, now=BEFORE)
    assert doc["schema_version"] == 1
    t = _thread(doc)
    assert t["slug"] == "summary-drift" and t["status"] == "active" and t["visibility"] == "normal"
    assert t["counts"] == {"open": 2, "answered": 1, "dropped": 1, "raised_7d": 2}
    assert t["unanswered_comments"] == 1
    assert t["experiments"]["planned"] == ["E2"] and t["experiments"]["running"] == []
    assert t["experiments"]["due"] == []
    assert t["last_run"] == "2026-11-21T01:11"
    assert t["problems"] == 0
    assert t["scout_replies"] == [
        {"target": "Q3", "stamp": "2026-11-21 01:11"},  # equal stamps keep document order
        {"target": "thread", "stamp": "2026-11-21 01:11"},
    ]
    assert doc["needs_you"] == {"proposals": 0, "close_proposals": 0, "unverified_comments": 0}
    assert t["unverified_comments"] == 0
    json.dumps(doc)  # plain json.dumps works: no dates or other Python objects


def test_one_malformed_thread_does_not_empty_the_list(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = _vault(tmp_path)
    shutil.copytree(FIXTURES / "summary-drift", paths.thread_dir(vault, "broken"))
    (paths.thread_dir(vault, "broken") / "summary-drift.md").rename(paths.front_page(vault, "broken"))
    real = summary._experiment_ids

    def flaky(v: Path, thread: summary.Thread, now: dt.datetime, hidden: set[str]) -> dict[str, list[str]]:
        if thread.slug == "broken":
            raise ValueError("a value the summary can't handle")
        return real(v, thread, now, hidden)

    monkeypatch.setattr(summary, "_experiment_ids", flaky)
    doc = summary.lab_list(vault, None, full=True, now=BEFORE)
    rows = {t["slug"]: t for t in doc["threads"]}
    assert set(rows) == {"broken", "summary-drift"}
    assert rows["summary-drift"]["problems"] == 0 and "error" not in rows["summary-drift"]
    assert rows["broken"]["problems"] == 1 and "ValueError" in rows["broken"]["error"]
    assert set(rows["broken"]) - {"error"} == set(rows["summary-drift"])  # the same keys the app reads


def test_list_row_says_when_scout_proposes_closing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.lab import ops

    vault = _vault(tmp_path)
    assert _thread(summary.lab_list(vault, SEEN, full=False, now=BEFORE))["proposes_close"] is False
    ops.propose_close(vault, "summary-drift", "nothing left to ask")
    assert _thread(summary.lab_list(vault, SEEN, full=False, now=BEFORE))["proposes_close"] is True

    def boom(*_: object) -> dict[str, list[str]]:
        raise ValueError("a value the summary can't handle")

    monkeypatch.setattr(summary, "_experiment_ids", boom)
    assert _thread(summary.lab_list(vault, SEEN, full=False, now=BEFORE))["proposes_close"] is False


def _with_comments(*comments: Comment) -> Thread:
    return Thread(
        slug="t",
        frontmatter={"status": "active"},
        title="T",
        question="?",
        understanding="",
        open=[],
        answered=[],
        experiments=[],
        evidence=[],
        comments=list(comments),
    )


def _c(author: str, text: str, *replies: Comment, verified: bool = True) -> Comment:
    """A comment as :func:`scout.lab.vouch.annotate` leaves it: an owner's is verified unless ``verified=False``."""
    return Comment(
        author=author,
        text=text,
        stamp="2026-11-21 01:11",
        line=1,
        replies=list(replies),
        verified=None if author == "scout" else verified,
    )


PROPOSAL = f"{CLOSE_PREFIX}: nothing left to ask"


def test_close_proposal_alone_proposes_close() -> None:
    assert summary._proposes_close(_with_comments(_c("alex", "early note"), _c("scout", PROPOSAL))) is True


def test_owner_comment_after_close_proposal_clears_it() -> None:
    assert summary._proposes_close(_with_comments(_c("scout", PROPOSAL), _c("alex", "keep going"))) is False


def test_owner_reply_under_close_proposal_clears_it() -> None:
    proposal = _c("scout", PROPOSAL, _c("alex", "not yet, try E3"))
    assert summary._proposes_close(_with_comments(proposal)) is False


def test_an_unverified_owner_comment_does_not_clear_a_close_proposal() -> None:
    thread = _with_comments(_c("scout", PROPOSAL), _c("alex", "keep going", verified=False))
    assert summary._proposes_close(thread) is True


def test_an_unverified_owner_reply_does_not_clear_a_close_proposal() -> None:
    proposal = _c("scout", PROPOSAL, _c("alex", "not yet, try E3", verified=False))
    assert summary._proposes_close(_with_comments(proposal)) is True


def test_scout_reply_under_close_proposal_does_not_clear_it() -> None:
    proposal = _c("scout", PROPOSAL, _c("scout", "noted"))
    assert summary._proposes_close(_with_comments(proposal)) is True


def test_new_close_proposal_after_owner_comment_proposes_again() -> None:
    thread = _with_comments(_c("scout", PROPOSAL), _c("alex", "keep going"), _c("scout", PROPOSAL))
    assert summary._proposes_close(thread) is True


def test_owner_comment_clears_close_proposal_in_list(tmp_path: Path) -> None:
    from scout.lab import ops

    vault = _vault(tmp_path)
    ops.propose_close(vault, "summary-drift", "nothing left to ask")
    ops.comment(vault, "summary-drift", "thread", "alex", "keep going")
    doc = summary.lab_list(vault, SEEN, full=False, now=BEFORE)
    assert _thread(doc)["proposes_close"] is False
    assert doc["needs_you"]["close_proposals"] == 0


@pytest.mark.parametrize(("status", "counted"), [("active", 1), ("paused", 1), ("closed", 0), ("rejected", 0)])
def test_close_proposals_count_only_threads_the_owner_can_close(tmp_path: Path, status: str, counted: int) -> None:
    from scout.lab import ops

    vault = _vault(tmp_path)
    ops.propose_close(vault, "summary-drift", "nothing left to ask")
    _edit_front(vault, "status: active", f"status: {status}")
    doc = summary.lab_list(vault, SEEN, full=False, now=BEFORE)
    assert _thread(doc)["proposes_close"] is True  # the row still says what the comments say
    assert doc["needs_you"]["close_proposals"] == counted


def test_due_depends_on_not_before_only(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    after = summary.lab_list(vault, SEEN, full=False, now=AFTER)
    assert _thread(after)["experiments"]["due"] == ["E2"]  # the owner comment on Q3 does not change `due`


def test_held_lists_due_experiments_with_unanswered_owner_comments(tmp_path: Path) -> None:
    from scout.lab import ops

    vault = _vault(tmp_path)
    before = _thread(summary.lab_list(vault, SEEN, full=False, now=BEFORE))["experiments"]
    assert before["due"] == [] and before["held"] == []  # not due yet, so nothing is held
    after = _thread(summary.lab_list(vault, SEEN, full=False, now=AFTER))["experiments"]
    assert after["due"] == ["E2"] and after["held"] == ["E2"]  # Q3, which E2 targets, has alex's open comment
    ops.reply(vault, "summary-drift", "Q3", 2, "Will report the false alarms.")
    answered = _thread(summary.lab_list(vault, SEEN, full=False, now=AFTER))["experiments"]
    assert answered["due"] == ["E2"] and answered["held"] == []


def test_raised_7d_window(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    late = dt.datetime(2026, 11, 28, 12, 0, tzinfo=dt.UTC)  # Q3 (11-20) is 8 days back, Q5 (11-21) is 7
    assert _thread(summary.lab_list(vault, SEEN, full=False, now=late))["counts"]["raised_7d"] == 1


def test_private_thread_hidden_from_delegate(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _edit_front(vault, "visibility: normal", "visibility: private")
    assert summary.lab_list(vault, {}, full=False, now=BEFORE)["threads"] == []
    # visible in the labels map but private in its own frontmatter: still hidden
    assert summary.lab_list(vault, SEEN, full=False, now=BEFORE)["threads"] == []
    full = summary.lab_list(vault, {}, full=True, now=BEFORE)
    assert _thread(full)["visibility"] == "private"


def test_thread_problems_surface(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _edit_front(vault, "## Evidence", "## Sources")
    t = _thread(summary.lab_list(vault, SEEN, full=False, now=BEFORE))
    assert t["problems"] >= 1
    detail = summary.lab_thread(vault, "summary-drift", now=BEFORE)
    assert any("Evidence" in p["message"] for p in detail["problems"])
    assert set(detail["problems"][0]) == {"line", "message"}


def test_thread_ordering_and_needs_you(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    shutil.copytree(FIXTURES / "summary-drift", paths.thread_dir(vault, "aaa"))
    (paths.thread_dir(vault, "aaa") / "summary-drift.md").rename(paths.front_page(vault, "aaa"))
    (paths.thread_dir(vault, "aaa") / "summary-drift-timeline.md").unlink()
    _edit_front(vault, "status: active", "status: proposed")  # summary-drift becomes proposed
    front = paths.front_page(vault, "aaa")
    front.write_text(front.read_text("utf-8").replace("Keeping cached", "Alpha cached", 1), "utf-8")
    front.write_text(front.read_text("utf-8") + "- scout (2026-11-21 02:00): Proposing to close: done.\n", "utf-8")
    labels = {"knowledge-base/lab/aaa/aaa.md": "normal", **SEEN}
    doc = summary.lab_list(vault, labels, full=False, now=BEFORE)
    assert [t["slug"] for t in doc["threads"]] == ["summary-drift", "aaa"]  # proposed before active
    # aaa's owner comments were never vouched for (another thread): plain text, listed apart.
    assert doc["needs_you"] == {"proposals": 1, "close_proposals": 1, "unverified_comments": 3}


def test_lab_thread_detail(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    doc = summary.lab_thread(vault, "summary-drift", now=BEFORE)
    json.dumps(doc)
    assert doc["schema_version"] == 1 and doc["slug"] == "summary-drift" and doc["problems"] == []
    assert doc["frontmatter"]["created"] == "2026-11-20"
    assert [q["qid"] for q in doc["open"]] == ["Q3", "Q5"]
    assert doc["open"][0]["comments"][0]["replies"][0]["author"] == "scout"
    e2 = next(e for e in doc["experiments"] if e["eid"] == "E2")
    assert e2["frontmatter"]["not_before"] == "2026-11-21T13:00" or "2026-11-21" in str(e2["frontmatter"]["not_before"])
    assert len(doc["timeline"]) == 2 and doc["timeline"][0]["tag"] == "research run"
    assert doc["evidence"][0]["target"] == "summary-drift-notes"


def test_unknown_slug_raises(tmp_path: Path) -> None:
    with pytest.raises(LabError):
        summary.lab_thread(tmp_path, "nope", now=BEFORE)


def test_session_context_has_lab_block(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import pre_session_data as psd

    vault = _vault(tmp_path)
    (vault / "scout-config.yaml").write_text("schema_version: 1\nuser:\n  name: Sam Rivera\n", encoding="utf-8")
    monkeypatch.setattr(psd, "get_pr_authored", lambda: [])
    monkeypatch.setattr(psd, "get_pr_review_requested", lambda: [])
    ctx = psd.gather("research", scout_dir=vault, now=dt.datetime(2026, 11, 21, 9, 0, tzinfo=dt.UTC))
    out = tmp_path / "session-context.json"
    psd.write_context(ctx, out)
    data = json.loads(out.read_text())
    assert data["lab"]["schema_version"] == 1
    assert [t["slug"] for t in data["lab"]["threads"]] == ["summary-drift"]
    assert list(data).index("lab") == list(data).index("people_context") + 1


@pytest.mark.parametrize(
    ("block", "expected"),
    [
        (None, {"experiments": False, "detached": False, "weights": False, "gpu": False}),
        ({"experiments_enabled": True, "detached_max_hours": 12}, {"experiments": True, "detached": False}),
        (
            {"detached_max_hours": 12, "max_detached": 1, "weights_max_bytes": 10**9},
            {"detached": True, "weights": True},
        ),
        ({"max_detached": 1}, {"detached": False}),
        ({"gpu": True, "experiments_enabled": "yes"}, {"gpu": True, "experiments": False}),
    ],
)
def test_the_session_contexts_lab_block_carries_the_owners_switches(
    tmp_path: Path, block: dict | None, expected: dict[str, bool]
) -> None:
    """Review of #831: a run can tell detached runs are off (the default) and doesn't plan what can't run."""
    from scout.sandbox import broker

    env = {"HOME": str(tmp_path / "home")}
    if block is not None:
        owner = broker.owner_dir(env)
        owner.mkdir(parents=True)
        (owner / broker.CONFIG_NAME).write_text(json.dumps({"lab": block}), encoding="utf-8")
    switches = summary.lab_list(_vault(tmp_path), {}, full=True, env=env)["switches"]
    assert set(switches) == {"experiments", "detached", "weights", "gpu"}
    for key, value in expected.items():
        assert switches[key] is value, key


def test_lab_block_is_trimmed_closed_first_then_oldest_run() -> None:
    def row(slug: str, status: str, last_run: str | None) -> dict:
        return {"slug": slug, "status": status, "last_run": last_run, "title": "t" * 400}

    lab = {
        "schema_version": 1,
        "threads": [
            row("a", "active", "2026-11-20T01:00"),
            row("b", "active", "2026-11-01T01:00"),
            row("c", "closed", "2026-11-21T01:00"),
            row("d", "rejected", None),
        ],
        "needs_you": {"proposals": 0, "close_proposals": 0},
    }
    full = kbs._size(lab)
    out = kbs._trim_lab(lab, full - 100)
    assert [t["slug"] for t in out["threads"]] == ["a", "b", "c"] and out["truncated"]  # rejected went first
    out = kbs._trim_lab(lab, kbs._size({**lab, "threads": lab["threads"][:2], "truncated": True}))
    assert [t["slug"] for t in out["threads"]] == ["a", "b"]
    out = kbs._trim_lab(lab, kbs._size({**lab, "threads": lab["threads"][:1], "truncated": True}))
    assert [t["slug"] for t in out["threads"]] == ["a"]  # b has the oldest last_run
    assert out["needs_you"] == lab["needs_you"]
    assert kbs.LAB_MAX_BYTES == 16_000


def test_lab_block_respects_visibility(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    assert kbs.lab_block(vault, {}, full=False)["threads"] == []
    assert len(kbs.lab_block(vault, {}, full=True)["threads"]) == 1


# --- the notes behind each finding, answer and source ------------------------------------------------------------

SLUG = "summary-drift"
COST = "knowledge-base/topics/regeneration-cost-notes.md"
DRIFT = "knowledge-base/topics/summary-drift-notes.md"
NOTES = {
    COST: "# What a refresh costs\n\nAbout a cent a page.\n",
    DRIFT: "---\nlast_verified: 2026-11-19\n---\n# Why length misleads\n\nA rewrite can keep the size.\n",
}


def add_evidence_notes(vault: Path) -> Path:
    """The two notes the fixture thread's Evidence names."""
    for rel, text in NOTES.items():
        path = vault / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return vault


@pytest.fixture
def noted(vault: Path) -> Path:
    return add_evidence_notes(vault)


@pytest.fixture
def vault_without_notes(vault: Path) -> Path:
    """The fixture thread names two Evidence notes that don't exist."""
    return vault


@pytest.fixture
def vault_with_plain_names(noted: Path) -> Path:
    """``see summary-drift-notes`` in plain text wherever ``lab show`` links plain names."""
    plain = "see summary-drift-notes"
    _edit_front(noted, "Changed length alone is a weak", f"Changed length alone ({plain}) is a weak")
    _edit_front(noted, "see [[summary-drift-notes]]. Hashing", f"{plain}. Hashing")
    _edit_front(noted, "same size; see [[summary-drift-notes]].", f"same size; {plain}.")
    _edit_front(noted, "what one refresh costs per page", f"what one refresh costs per page; {plain}")
    _edit_timeline(noted, "- **Found:** the length", f"- **Found:** ({plain}) the length")
    return noted


def _edit_timeline(vault: Path, old: str, new: str) -> None:
    path = paths.timeline_path(vault, SLUG)
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def item(vault: Path, kind: str, id_: str) -> dict:
    [found] = [i for i in summary.lab_thread(vault, SLUG)["feed"] if (i["kind"], i["id"]) == (kind, id_)]
    return found


def _run_item(vault: Path) -> dict:
    [run] = [i for i in summary.lab_thread(vault, SLUG)["feed"] if i["kind"] == "run"]
    return run


def test_run_refs_come_from_the_evidence_bullet(noted: Path) -> None:
    run = _run_item(noted)
    assert run["ref"] is None
    assert run["refs"] == [{"path": COST, "title": "What a refresh costs"}]


@pytest.mark.parametrize("label", ["Evidence:", "**Evidence:**"])
def test_run_refs_read_the_evidence_bullet_then_the_found_line(noted: Path, label: str) -> None:
    _edit_timeline(noted, "- Evidence: [[regeneration-cost-notes]]", f"- {label} regeneration-cost-notes, {SLUG}")
    _edit_timeline(noted, "- **Found:** the length", "- **Found:** (see summary-drift-notes) the length")
    run = _run_item(noted)
    assert [r["path"] for r in run["refs"]] == [COST, DRIFT]  # the thread's own front page is not one
    assert "[[" not in run["headline"]


def test_an_answer_links_its_note(noted: Path) -> None:
    assert [r["title"] for r in item(noted, "question", "Q1")["refs"]] == ["Why length misleads"]


@pytest.mark.parametrize(("kind", "id_"), [("experiment", "E1"), ("study", "T1")])
def test_an_experiment_or_study_refs_its_own_note(noted: Path, kind: str, id_: str) -> None:
    found = item(noted, kind, id_)
    assert [r["path"] for r in found["refs"]] == [found["ref"]]


def test_evidence_rows_carry_title_date_and_path(noted: Path) -> None:
    doc = summary.lab_thread(noted, SLUG)
    row = doc["evidence"][0]
    assert (row["title"], row["as_of"]) == ("Why length misleads", "2026-11-19")
    assert row["path"] == DRIFT and doc["private_evidence"] == 0
    assert set(row) == {"target", "why", "line", "title", "as_of", "path"}


def test_a_missing_note_keeps_its_row_for_a_full_reader(vault_without_notes: Path) -> None:
    doc = summary.lab_thread(vault_without_notes, SLUG)
    row = doc["evidence"][0]
    assert (row["path"], row["title"], row["as_of"]) == (None, None, None)
    assert len(doc["evidence"]) == 2 and doc["private_evidence"] == 0


def test_plain_names_come_back_as_links(vault_with_plain_names: Path) -> None:
    doc = summary.lab_thread(vault_with_plain_names, SLUG)
    for text in (
        doc["understanding"],
        doc["standing"]["text"],
        doc["answered"][0]["note"],
        doc["evidence"][1]["why"],
        doc["timeline"][0]["bullets"][1],
    ):
        assert "see [[summary-drift-notes]]" in text
    headlines = [i["headline"] + i["title"] for i in doc["feed"] if i["kind"] in ("run", "question")]
    assert "[[" not in "".join(headlines)
    front = paths.front_page(vault_with_plain_names, SLUG).read_text(encoding="utf-8")
    assert "[[summary-drift-notes]]. Hashing" not in front  # nothing is written


# --- uses ------------------------------------------------------------------------------


def _second_thread(vault: Path, slug: str, title: str) -> None:
    """A copy of the fixture thread under ``slug``, its title replaced."""
    text = paths.front_page(vault, SLUG).read_text(encoding="utf-8")
    front = paths.front_page(vault, slug)
    front.parent.mkdir(parents=True)
    front.write_text(text.replace("\n# Keeping cached summaries honest\n", f"\n# {title}\n", 1), encoding="utf-8")


def _add_note(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _used_by(doc: dict) -> dict[str, list[str]]:
    return {path: [t["slug"] for t in threads] for path, threads in doc["notes"].items()}


def test_uses_lists_threads_by_evidence_note(noted: Path) -> None:
    _second_thread(noted, "zzz", "A later slug, an earlier title")
    doc = summary.lab_uses(noted, full=True)
    assert doc["schema_version"] == 1
    assert list(doc["notes"]) == [COST, DRIFT]
    assert _used_by(doc) == {COST: ["zzz", SLUG], DRIFT: ["zzz", SLUG]}
    assert doc["notes"][COST][0] == {"slug": "zzz", "title": "A later slug, an earlier title"}


def test_uses_ignores_a_note_only_mentioned_in_an_answer(noted: Path) -> None:
    _add_note(noted, "knowledge-base/topics/answer-only-notes.md", "# Only mentioned\n")
    _edit_front(noted, "same size; see [[summary-drift-notes]].", "same size; see [[answer-only-notes]].")
    assert set(summary.lab_uses(noted, full=True)["notes"]) == {COST, DRIFT}


def test_uses_hides_private_threads_and_notes_from_a_partial_reader(noted: Path) -> None:
    _second_thread(noted, "own-private", "Private by its own frontmatter")
    _second_thread(noted, "unlisted", "Not in the map")
    front = paths.front_page(noted, "own-private")
    front.write_text(front.read_text(encoding="utf-8").replace("visibility: normal", "visibility: private", 1))
    own = "knowledge-base/lab/own-private/own-private.md"
    labels = {REL: "normal", own: "normal", DRIFT: "normal", COST: "private"}
    doc = summary.lab_uses(noted, labels, full=False)
    assert _used_by(doc) == {DRIFT: [SLUG]}
    text = json.dumps(doc)
    assert "own-private" not in text and "unlisted" not in text and "regeneration-cost" not in text
    assert set(_used_by(summary.lab_uses(noted, full=True))[DRIFT]) == {SLUG, "own-private", "unlisted"}


def test_uses_names_a_note_once_and_skips_an_ambiguous_name(noted: Path) -> None:
    _edit_front(noted, "## Evidence\n", "## Evidence\n- [[topics/summary-drift-notes]] — the same note again\n")
    _add_note(noted, "knowledge-base/notes/regeneration-cost-notes.md", "# Another of that name\n")
    assert _used_by(summary.lab_uses(noted, full=True)) == {DRIFT: [SLUG]}


def test_uses_skips_a_thread_it_cant_read(noted: Path) -> None:
    front = paths.front_page(noted, "unreadable")
    front.parent.mkdir(parents=True)
    front.write_bytes(b"\xff\xfe not text")
    assert _used_by(summary.lab_uses(noted, full=True)) == {COST: [SLUG], DRIFT: [SLUG]}


def test_uses_with_no_note_in_any_evidence_is_empty(vault_without_notes: Path) -> None:
    assert summary.lab_uses(vault_without_notes, full=True) == {"schema_version": 1, "notes": {}}
