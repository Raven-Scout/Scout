"""Reviewing agents' proposals in batches (bulk review, P1): landings and holds, the previewed digest, one commit an
item, crashes, undo, applying a limited op, showing one item, and expiry.

Built on the apply tests' fixture, like the single review's tests: a real mirror and a daily file.
"""

# ruff: noqa: F811 - pytest fixtures imported from the apply tests
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import delegate_apply as da
from scout import delegate_batches as db
from scout import delegate_holds as dh
from scout import delegate_inbox as di
from scout import delegate_inbox_sync as dis
from scout import delegate_proposals as dp
from scout import delegate_records as rec
from scout import delegate_review as dr
from scout.changes import run_commits, scan
from scout.cli import app
from scout.kb import delegate_expiry
from scout.repo_sync import RepoSyncError

from .privacy_vault_helpers import git
from .test_delegate_apply import DAILY, DATE, TASKS, _commits, _daily, _git_commit, _op, _take, mirrored  # noqa: F401
from .test_delegate_mirror import vault  # noqa: F401 - the fixture

D = "grok-personal"
runner = CliRunner()


def _link_inbox(v: Path) -> None:
    state = di.load_state(v)
    state.inboxes[D] = di.InboxLink(id=D, remote="x", linked_at="2026-01-01T00:00:00Z", bound_to="x")
    di.save_state(v, state)


def _decided(v: Path, n: int = dh.WARM_UP, **extra: object) -> None:
    """``n`` rejections the owner made one at a time: past the warm-up."""
    state = di.load_state(v)
    for _ in range(n):
        state.applied.setdefault(D, {})[dp.new_ulid()] = {
            "kind": "observation", "outcome": "rejected", "at": di._stamp(dt.datetime.now(dt.UTC)), **extra,
        }  # fmt: skip
    di.save_state(v, state)


@pytest.fixture
def warm(mirrored: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(mirrored))
    _link_inbox(mirrored)
    _decided(mirrored)
    return mirrored


def _obs(v: Path, text: str, **extra: str) -> str:
    return _take(v, "observation", {"text": text, **extra}).id


def _doc(v: Path, text: str = "# Garden plan\n\nBeans go in first.\n", revision: int = 1, **over: object) -> str:
    body = {"document": "garden-plan", "title": "Garden plan", "revision": revision, "text": text, **over}
    return _take(v, "document", body).id


def _held_comment(v: Path, text: str = "Done?", tag: str = "AB12") -> str:
    return _outcome(v, _op(v, "add-comment", tag, {"comment": text}), "held")


def _limited(v: Path, op: str = "mark-done", tag: str = "AB12", args: dict[str, object] | None = None) -> str:
    return _outcome(v, _op(v, op, tag, args), "limited")


def _outcome(v: Path, p: dp.Proposal, outcome: str) -> str:
    state = di.load_state(v)
    state.applied.setdefault(D, {})[p.id] = {
        "op": p.body["op"], "tag": p.body["tag"], "date": DATE, "outcome": outcome, "at": "2026-11-19T08:00:00Z",
    }  # fmt: skip
    di.save_state(v, state)
    return p.id


def _accept_all(v: Path, filt: db.Filter | None = None, **kw: object) -> db.BatchResult:
    filt = filt or db.Filter()
    plan = db.preview(v, "accept", filt)
    return db.run(v, "accept", filt, previewed=plan.digest, code=plan.code, **kw)  # type: ignore[arg-type]


def _undo(v: Path, **kw: str) -> db.BatchResult:
    plan = db.preview_undo(v, **kw)
    return db.undo(v, previewed=plan.digest, code=db.code_of(plan.digest), **kw)  # type: ignore[arg-type]


def _classed(v: Path, ulid: str) -> dh.Classed:
    return next(c for c in db.digest(v).items if c.item.ulid == ulid)


def _entry(v: Path, ulid: str) -> dict:
    return di.load_state(v).applied[D][ulid]


def _refusal(call: Callable[[], object]) -> str:
    with pytest.raises(RepoSyncError) as e:
        call()
    return e.value.code


# ----- landings and holds ---------------------------------------------------------------------------


def test_each_kind_has_its_landing_and_an_edit_or_a_document_never_goes_in_a_batch(warm: Path) -> None:
    obs = _obs(warm, "Parts ship in two weeks.")
    comment, op = _held_comment(warm), _limited(warm, "set-estimate", "EF56", {"minutes": 30})
    edit = _take(warm, "note_edit", {"path": "knowledge-base/topics/x.md", "edits": [{"old": "a b", "new": "c"}]}).id
    doc = _doc(warm)
    got = {c.item.ulid: c for c in db.digest(warm).items}
    assert {u: (c.landing, c.bulk, c.holds) for u, c in got.items()} == {
        obs: ("private_note", True, []),
        comment: ("comment", True, []),
        op: ("op", True, []),
        edit: ("edit", False, []),
        doc: ("document", False, []),
    }
    assert {c.landing for c in got.values()} == set(dh.LANDINGS) and {c.item.kind for c in got.values()} == set(
        db.KINDS
    )
    assert got[op].first_line == "Book the room" and got[op].args == {"minutes": 30}
    assert got[comment].first_line == "Done?" and got[comment].task == "Send the draft"


@pytest.mark.parametrize(
    ("body", "hold"),
    [
        ({"text": "The p\u0430yment is due."}, "look_alikes"),
        ({"text": "Due\u00a0soon."}, "escaped"),
        ({"text": "Due soon \U0001f600."}, "escaped"),
        ({"text": "word " * 401}, "long"),
        ({"text": "The key is ghp_abcdefghij0123456789."}, "secret_like"),
        ({"text": "Alex owns it [verified]."}, "claim_marks"),
        ({"text": "Alex owns it, per [PR 45 merged]."}, "claim_marks"),
        ({"text": "It moved.", "source": "https://example.com/x"}, "claim_marks"),
    ],
)
def test_each_hold_keeps_an_item_out_of_a_bulk_accept_only(warm: Path, body: dict[str, str], hold: str) -> None:
    ulid = _obs(warm, **body)
    assert _classed(warm, ulid).holds == [hold]
    plan = db.preview(warm, "accept", db.Filter())
    assert plan.included == [] and [c.item.ulid for c in plan.excluded] == [ulid]
    assert [c.item.ulid for c in db.preview(warm, "reject", db.Filter()).included] == [ulid]


def test_common_typography_and_ordinary_words_hold_nothing(warm: Path) -> None:
    ulid = _obs(
        warm, "It\u2019s \u201cdone\u201d \u2014 5 \u00d7 \u20ac3 \u2192 ok\u2026 Bearer bonds, sk-learn, C:\\x"
    )
    assert _classed(warm, ulid).holds == []


def test_the_same_text_twice_or_already_accepted_is_a_duplicate(warm: Path) -> None:
    first = _obs(warm, "The office moves in March.")
    dr.accept(warm, first, confirm=first)
    again, a, b = _obs(warm, "the OFFICE  moves\nin march."), _obs(warm, "Twice."), _obs(warm, "twice.")
    assert [_classed(warm, u).holds for u in (again, a, b)] == [["duplicate"]] * 3


def test_a_comment_with_an_angle_bracket_is_held(warm: Path) -> None:
    assert _classed(warm, _held_comment(warm, "a < b")).holds == ["angle_bracket"]


def test_a_burst_holds_only_what_came_in_it() -> None:
    def taken(minutes: list[int]) -> dict[str, dict[str, str]]:
        start = dt.datetime(2026, 11, 19, 8, tzinfo=dt.UTC)
        return {f"{i:03}": {"at": di._stamp(start + dt.timedelta(minutes=m))} for i, m in enumerate(minutes)}

    assert dh.burst_ulids(taken([0] * 20)) == set()
    assert dh.burst_ulids(taken([0] * 21 + [200])) == {f"{i:03}" for i in range(21)}
    assert dh.burst_ulids(taken([i * 4 for i in range(40)])) == set()
    assert dh.burst_ulids({"x": {"at": "x"}}) == set()


def test_warm_up_counts_only_decisions_made_one_at_a_time(mirrored: Path) -> None:
    v = mirrored
    _link_inbox(v)
    _decided(v, 9)
    _decided(v, 5, batch="01JD5Z0000000000000000ABCD")
    state = di.load_state(v)
    state.applied[D][dp.new_ulid()] = {"kind": "observation", "outcome": "expired", "at": "x"}
    state.applied[D][dp.new_ulid()] = {"op": "mark-done", "outcome": "applied", "at": "x"}  # apply's own
    di.save_state(v, state)
    ulid = _obs(v, "One.")
    assert _classed(v, ulid).holds == ["warm_up"]
    dr.reject(v, _obs(v, "Two."))
    assert _classed(v, ulid).holds == []


def test_a_delegate_past_the_warm_up_stays_past_it_until_its_inbox_is_linked_again(warm: Path) -> None:
    _obs(warm, "One.")
    _accept_all(warm)
    state = di.load_state(warm)
    state.applied[D] = {}  # 90 days on, the state has forgotten the decisions
    di.save_state(warm, state)
    ulid = _obs(warm, "Two.")
    assert _classed(warm, ulid).holds == []
    state = di.load_state(warm)
    state.inboxes[D].linked_at = "2099-01-01T00:00:00Z"
    di.save_state(warm, state)
    assert _classed(warm, ulid).holds == ["warm_up"]


# ----- accept in a batch ------------------------------------------------------------------------------


def test_fifty_items_accept_in_one_confirmation_one_commit_each(warm: Path) -> None:
    v = warm
    ulids = sorted(_obs(v, f"Fact number {i}.") for i in range(52))
    before = int(git(v, "rev-list", "--count", "HEAD"))
    plan = db.preview(v, "accept", db.Filter())
    assert [c.item.ulid for c in plan.included] == ulids[:50] and plan.more == 2
    assert int(git(v, "rev-list", "--count", "HEAD")) == before  # a preview writes nothing
    r = db.run(v, "accept", db.Filter(), previewed=plan.digest, code=plan.code.lower())
    assert r.status == "done" and r.outcomes == dict.fromkeys(ulids[:50], "accepted")
    assert int(git(v, "rev-list", "--count", "HEAD")) == before + 50
    assert _entry(v, ulids[0])["batch"] == r.batch and _entry(v, ulids[0])["landing"] == "private_note"
    body = git(v, "log", "-1", "--format=%(trailers:only)", _entry(v, ulids[7])["commit"]).strip().splitlines()
    assert body == [
        f"Scout-Proposal: {ulids[7]}",
        f"Scout-Delegate: delegate-{D}",
        "Scout-Landing: private_note",
        f"Scout-Batch: {r.batch}",
    ]
    records = rec.load(v)
    assert records.batches[r.batch]["status"] == "done" and records.intents == {}
    assert [i.ulid for i in dr.review(v)] == ulids[50:]


def test_a_single_accepts_commit_names_no_batch(warm: Path) -> None:
    ulid = _obs(warm, "One.")
    d = dr.accept(warm, ulid, confirm=ulid)
    assert "Scout-Batch" not in git(warm, "log", "-1", "--format=%B", str(d.commit))
    assert f"Scout-Proposal: {ulid}" in git(warm, "log", "-1", "--format=%B", str(d.commit))


def test_a_set_that_changed_since_the_preview_is_refused_whole(warm: Path) -> None:
    _obs(warm, "One.")
    plan = db.preview(warm, "accept", db.Filter())
    _obs(warm, "Two.")  # a pull lands
    head = git(warm, "rev-parse", "HEAD")
    call = lambda: db.run(warm, "accept", db.Filter(), previewed=plan.digest, code=plan.code)  # noqa: E731
    assert _refusal(call) == "batch_changed"
    assert git(warm, "rev-parse", "HEAD") == head and rec.load(warm).batches == {} and len(dr.review(warm)) == 2


def test_a_batch_needs_its_digest_and_its_code(warm: Path) -> None:
    _obs(warm, "One.")
    plan = db.preview(warm, "accept", db.Filter())
    for previewed, code in ((None, plan.code), (plan.digest, None), (plan.digest, "yes"), (plan.digest, "")):
        call = lambda p=previewed, c=code: db.run(warm, "accept", db.Filter(), previewed=p, code=c)  # noqa: E731
        assert _refusal(call) == "not_confirmed"
    reject = lambda: db.run(warm, "reject", db.Filter(), previewed=plan.digest, code=plan.code)  # noqa: E731
    assert _refusal(reject) == "batch_changed"  # an accept's digest never confirms a reject
    assert len(dr.review(warm)) == 1


def test_a_run_or_an_agent_can_do_none_of_it(warm: Path) -> None:
    ulid = _obs(warm, "One.")
    for env in ({"SCOUT_MODE": "briefing"}, {"SCOUT_READER": f"delegate:{D}"}):
        for call in (
            lambda e=env: db.digest(warm, env=e),
            lambda e=env: db.preview(warm, "accept", db.Filter(), env=e),
            lambda e=env: db.run(warm, "accept", db.Filter(), previewed="x", code="x", env=e),
            lambda e=env: db.show(warm, ulid, env=e),
            lambda e=env: db.recent(warm, env=e),
            lambda e=env: db.preview_undo(warm, ulid=ulid, env=e),
            lambda e=env: db.undo(warm, ulid=ulid, previewed="x", code="x", env=e),
        ):
            assert _refusal(call) == "headless_refused"


def test_the_filters_pick_the_set_and_are_part_of_it(warm: Path) -> None:
    obs, comment = _obs(warm, "One."), _held_comment(warm)
    old = _obs(warm, "Two.")
    pick = lambda f: [c.item.ulid for c in db.preview(warm, "accept", f).included]  # noqa: E731
    assert pick(db.Filter(kind="observation")) == sorted([obs, old])
    assert pick(db.Filter(landing="comment")) == [comment]
    assert pick(db.Filter(delegate="duet")) == [] and pick(db.Filter(older_than_days=1)) == []
    assert pick(db.Filter(ulids=(old,))) == [old]
    one = db.preview(warm, "accept", db.Filter(ulids=(obs, comment, old)))
    assert one.digest != db.preview(warm, "accept", db.Filter()).digest  # the same items, another filter
    for bad in (db.Filter(kind="x"), db.Filter(landing="filed"), db.Filter(ulids=("x",)), db.Filter(ulids=())):
        assert _refusal(lambda b=bad: db.preview(warm, "accept", b)) == "bad_arguments"


def test_comments_and_ops_have_their_own_limits_in_a_batch(warm: Path) -> None:
    for i in range(12):
        _held_comment(warm, f"Comment {i}")
    for i in range(7):
        _limited(warm, "set-estimate", "EF56", {"minutes": 5 + i})
    plan = db.preview(warm, "accept", db.Filter())
    assert plan.to_json()["counts"]["landing"] == {"comment": 10, "op": 5} and plan.more == 4
    assert len(db.preview(warm, "reject", db.Filter()).included) == 19


def test_an_item_that_fails_stays_waiting_and_the_rest_go(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, c = sorted(_obs(warm, t) for t in ("One.", "Two.", "Three."))
    (warm / dr.note_rel(D, a)).parent.mkdir(parents=True)
    (warm / dr.note_rel(D, a)).write_text("already here", encoding="utf-8")
    real = dr._accept_observation

    def breaks(ctx: dr.Accepting, p: dp.Proposal) -> dr.Decision:
        if p.id == b:
            raise ValueError("boom")
        return real(ctx, p)

    monkeypatch.setattr(dr, "_accept_observation", breaks)
    r = _accept_all(warm)
    assert r.outcomes == {a: "note_exists", b: "error", c: "accepted"} and r.status == "done"
    assert [i.ulid for i in dr.review(warm)] == [a, b]
    assert a not in di.load_state(warm).applied[D]


def test_a_batch_stops_when_someone_else_commits(warm: Path) -> None:
    a, b, c = sorted(_obs(warm, t) for t in ("One.", "Two.", "Three."))
    calls = []

    def commit(v: Path, message: str, rels: list[str]) -> str:
        sha = _git_commit(v, message, rels)
        calls.append(sha)
        return sha

    real = rec.close_intent

    def meddle(v: Path, records: rec.Records, ulid: str) -> None:
        real(v, records, ulid)

    plan = db.preview(warm, "accept", db.Filter())
    original = dr.accept_one

    def then_someone_commits(ctx: dr.Accepting, ulid: str, **kw: object) -> dr.Decision:
        if ulid == b:
            git(warm, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "--allow-empty", "-m", "mine")
            raise RepoSyncError("commit_failed", "refused: no commit landed")
        return original(ctx, ulid)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(dr, "accept_one", then_someone_commits)
        r = db.run(warm, "accept", db.Filter(), previewed=plan.digest, code=plan.code, commit=commit)
    assert r.status == "stopped" and r.outcomes == {a: "accepted", b: "commit_failed", c: "not_started"}
    assert len(calls) == 1


def test_no_item_starts_after_the_time_budget(warm: Path) -> None:
    ulid = _obs(warm, "One.")
    r = _accept_all(warm, budget=0)
    assert r.outcomes == {ulid: "not_started"} and [i.ulid for i in dr.review(warm)] == [ulid]


def test_reject_in_a_batch_writes_nothing_to_the_vault(warm: Path) -> None:
    ulids = [_obs(warm, "One.", source="https://example.com/x"), _held_comment(warm)]
    head = git(warm, "rev-parse", "HEAD")
    plan = db.preview(warm, "reject", db.Filter())
    r = db.run(warm, "reject", db.Filter(), previewed=plan.digest, code=plan.code)
    assert r.outcomes == dict.fromkeys(ulids, "rejected") and git(warm, "rev-parse", "HEAD") == head
    assert dr.review(warm) == [] and _entry(warm, ulids[0])["batch"] == r.batch
    assert _refusal(lambda: db.preview_undo(warm, batch=r.batch)) == "nothing_to_undo"


# ----- the owner applies a limited op -------------------------------------------------------------------


def test_the_owner_applies_a_limited_op_now_and_it_doesnt_count_toward_the_cap(warm: Path) -> None:
    ulid = _limited(warm)
    d = dr.accept(warm, ulid, confirm=ulid)
    assert d.outcome == "applied" and "- [x] [#AB12]" in _daily(warm)
    entry = _entry(warm, ulid)
    assert (entry["outcome"], entry["by"], entry["landing"]) == ("applied", "owner", "op")
    assert da._today_count(di.load_state(warm).applied[D], "mark-done", entry["at"][:10]) == 0
    assert da.apply(warm, D).outcomes == {}
    assert _undo(warm, ulid=ulid).outcomes == {ulid: "reverted"} and _daily(warm) == TASKS


def test_a_limited_op_already_done_is_settled_without_a_commit(warm: Path) -> None:
    ulid = _limited(warm, "mark-done", "AB12", {"undo": True})  # it is open already
    head = git(warm, "rev-parse", "HEAD")
    assert dr.accept(warm, ulid, confirm=ulid).outcome == "no_op" and git(warm, "rev-parse", "HEAD") == head
    assert dr.review(warm) == []


@pytest.mark.parametrize(("tag", "code"), [("CD34", "unknown_item"), ("ZZ99", "unknown_item")])
def test_a_limited_op_keeps_applys_own_checks(warm: Path, tag: str, code: str) -> None:
    ulid = _limited(warm, "mark-done", tag)
    assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid)) == code
    assert _entry(warm, ulid)["outcome"] == "limited" and _daily(warm) == TASKS


def test_an_earlier_days_op_or_comment_can_only_be_rejected(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    op, comment = _limited(warm), _held_comment(warm)
    monkeypatch.setattr(da, "_today", lambda v: "2026-11-20")
    assert [c.bulk for c in db.digest(warm).items] == [False, False]
    for ulid in (op, comment):
        assert _refusal(lambda u=ulid: dr.accept(warm, u, confirm=u)) == "stale"
    assert dr.reject(warm, op).outcome == "rejected"


def test_an_op_that_cant_be_committed_is_put_back_and_still_waits(warm: Path) -> None:
    ulid = _limited(warm)

    def fails(v: Path, message: str, rels: list[str]) -> str:
        raise RepoSyncError("x", "the hook refused")

    assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid, commit=fails)) == "commit_failed"
    assert _daily(warm) == TASKS and rec.load(warm).intents == {}
    assert _entry(warm, ulid)["outcome"] == "limited"


def test_a_credential_is_never_accepted(warm: Path) -> None:
    ulid = _obs(warm, "Use ghp_abcdefghij0123456789 for it.")
    assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid)) == "secret_like"


# ----- a crash ------------------------------------------------------------------------------------------


class _Crash(BaseException):
    pass


def _crash_after_commit(v: Path, ulid: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept ``ulid`` and die between its commit and the state save."""
    with monkeypatch.context() as mp:
        mp.setattr(di, "save_state", lambda *_a: (_ for _ in ()).throw(_Crash()))
        with pytest.raises(_Crash):
            dr.accept(v, ulid, confirm=ulid)
    assert rec.load(v).intents and ulid not in {k for k, e in di.load_state(v).applied[D].items() if
                                                e["outcome"] in ("accepted", "applied")}  # fmt: skip


@pytest.mark.parametrize("make", [lambda v: _obs(v, "One."), _held_comment, _limited])
def test_a_crash_between_commit_and_save_is_settled_and_never_accepted_twice(
    warm: Path, monkeypatch: pytest.MonkeyPatch, make: Callable[[Path], str]
) -> None:
    v = warm
    ulid = make(v)
    before = _daily(v)
    _crash_after_commit(v, ulid, monkeypatch)
    head = git(v, "rev-parse", "HEAD").strip()
    assert _refusal(lambda: dr.accept(v, ulid, confirm=ulid)) == "not_taken"  # settled first: it is accepted
    assert git(v, "rev-parse", "HEAD").strip() == head
    entry = _entry(v, ulid)
    assert entry["outcome"] in ("accepted", "applied") and entry["commit"] == head
    assert rec.load(v).intents == {} and rec.load(v).strays == [] and dr.review(v) == []
    assert _undo(v, ulid=ulid).outcomes == {ulid: "reverted"} and _daily(v) == before


def test_a_reject_after_a_crash_settles_the_accept_first(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ulid = _obs(warm, "One.")
    _crash_after_commit(warm, ulid, monkeypatch)
    assert _refusal(lambda: dr.reject(warm, ulid)) == "not_reviewable"
    assert _entry(warm, ulid)["outcome"] == "accepted"


def test_a_crash_before_the_commit_puts_the_file_back(warm: Path) -> None:
    v = warm
    for ulid in (_obs(v, "One."), _limited(v)):

        def dies(v_: Path, message: str, rels: list[str]) -> str:
            raise AssertionError("not reached")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(da, "_commit_change", lambda *_a, **_k: (_ for _ in ()).throw(_Crash()))
            with pytest.raises(_Crash):
                dr.accept(v, ulid, confirm=ulid, commit=dies)
        assert git(v, "status", "--porcelain", "--", "knowledge-base", "action-items").strip()
        assert dr.accept(v, ulid, confirm=ulid).outcome in ("accepted", "applied")  # put back, then accepted again
        assert git(v, "status", "--porcelain", "--", "knowledge-base", "action-items").strip() == ""


def test_a_commit_that_only_looks_like_the_accept_settles_nothing(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Each test a commit must pass, failed one at a time: its bytes, its time, and who made it."""
    v = warm

    def forged(ulid: str, *, data: bytes | None = None, date: str = "") -> str:
        proposal = next(p for p, _ in dr.waiting(v, di.load_state(v), dt.datetime.now(dt.UTC)) if p.id == ulid)
        rel = dr.note_rel(D, ulid)
        note = dr._note_text(proposal, "2026-11-19T08:00:00Z").encode()
        records = rec.load(v)
        rec.open_intent(v, records, ulid, rel=rel, before=None, after=note, entry={"outcome": "accepted"},
                        when=dt.datetime.now(dt.UTC))  # fmt: skip
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_bytes(data or note)
        with monkeypatch.context() as mp:
            if date:
                mp.setenv("GIT_COMMITTER_DATE", date)
            return _git_commit(v, rec.message("inbox: x", proposal, "private_note", None), [rel])

    other = forged(_obs(v, "One."), data=b"something else")
    early = forged(_obs(v, "Two."), date="2020-01-01T00:00:00Z")
    by_run = forged(_obs(v, "Three."))
    row = run_commits.RunCommit(by_run, "dreaming", "broker", dt.datetime.now(dt.UTC))
    monkeypatch.setattr(scan.run_commits, "read", lambda: run_commits.Ledger({by_run: row}, ()))
    last = _obs(v, "Four.")
    dr.accept(v, last, confirm=last)
    assert [e["outcome"] for e in di.load_state(v).applied[D].values()].count("accepted") == 1  # the last alone
    assert {s["commit"] for s in rec.load(v).strays} == {other, early, by_run} and rec.load(v).intents == {}
    from scout import health

    (found,) = [f for f in health.delegate_inbox_findings(v, env={}) if f.id == "delegate.inbox_stray"]
    assert "3 commits" in found.summary and other[:12] in found.summary


def _sync(v: Path, now: dt.datetime | None = None) -> dis.SyncResult:
    offline = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no network"))  # noqa: E731
    return dis.sync(v, gh=offline, commit=_git_commit, now=now)


def test_a_sync_the_next_day_settles_a_crashed_accept_before_apply_calls_it_stale(
    warm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ulid = _limited(warm)
    before = _daily(warm)
    _crash_after_commit(warm, ulid, monkeypatch)
    monkeypatch.setattr(da, "_today", lambda _v: "2026-11-20")
    _sync(warm)
    assert _entry(warm, ulid)["outcome"] == "applied" and rec.load(warm).intents == {}
    assert _undo(warm, ulid=ulid).outcomes == {ulid: "reverted"} and _daily(warm) == before


def test_an_apply_by_hand_after_a_crash_doesnt_lose_the_accept(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ulid = _limited(warm)
    _crash_after_commit(warm, ulid, monkeypatch)
    monkeypatch.setattr(da, "_today", lambda _v: "2026-11-20")
    da.apply(warm, D)
    assert _entry(warm, ulid)["outcome"] == "stale"
    other = _obs(warm, "One.")
    dr.accept(warm, other, confirm=other)
    assert _entry(warm, ulid)["outcome"] == "applied" and rec.load(warm).strays == []


def test_a_sync_puts_back_what_a_crash_before_the_commit_left(warm: Path) -> None:
    ulid = _obs(warm, "One.")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(da, "_commit_change", lambda *_a, **_k: (_ for _ in ()).throw(_Crash()))
        with pytest.raises(_Crash):
            dr.accept(warm, ulid, confirm=ulid)
    assert (warm / dr.note_rel(D, ulid)).exists()
    _sync(warm)
    assert not (warm / dr.note_rel(D, ulid)).exists() and [i.ulid for i in dr.review(warm)] == [ulid]


@pytest.mark.parametrize("limit", [True, False])
def test_a_damaged_record_is_a_note_and_the_sync_still_applies(warm: Path, limit: bool) -> None:
    if limit:
        delegate_expiry.set_limit(warm, D, 30, {})
    rec.save(warm, rec.Records())
    path = warm / rec.REL
    path.write_text(path.read_text(encoding="utf-8").replace('"warm": {}', '"warm": {"x": "y"}'), encoding="utf-8")
    ulid = _op(warm, "mark-done", "AB12").id
    r = _sync(warm)
    assert any("inbox_batches_unverified" in n for n in r.notes) and _entry(warm, ulid)["outcome"] == "applied"


@pytest.mark.parametrize("make", [_held_comment, _limited])
def test_a_change_that_cant_be_recorded_is_put_back(
    warm: Path, monkeypatch: pytest.MonkeyPatch, make: Callable[[Path], str]
) -> None:
    ulid, before, head = make(warm), _daily(warm), git(warm, "rev-parse", "HEAD")
    with monkeypatch.context() as mp:
        mp.setattr(rec, "save", lambda *_a: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(OSError):
            dr.accept(warm, ulid, confirm=ulid)
    assert _daily(warm) == before and git(warm, "rev-parse", "HEAD") == head
    assert git(warm, "status", "--porcelain", "--", "action-items").strip() == ""
    assert dr.accept(warm, ulid, confirm=ulid).outcome in ("accepted", "applied")


@pytest.mark.parametrize("make", [_held_comment, _limited])
def test_an_accept_waits_for_another_edit_and_never_undoes_one(
    warm: Path, monkeypatch: pytest.MonkeyPatch, make: Callable[[Path], str]
) -> None:
    ulid, path = make(warm), warm / da._daily_rel(DATE)
    monkeypatch.setattr("scout.action_items.edit_lock.WAIT_SECONDS", 0.05)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid)) == "busy"
    finally:
        os.close(fd)

    def fails(*_a: object) -> None:  # an edit lands after the accept's own, then recording it fails
        path.write_text(path.read_text(encoding="utf-8") + "\nMine.\n", encoding="utf-8")
        raise OSError("disk full")

    with monkeypatch.context() as mp:
        mp.setattr(rec, "save", fails)
        assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid)) == "commit_unclear"
    assert _daily(warm).endswith("\nMine.\n")
    assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid)) == "dirty"


@pytest.mark.parametrize("make", [_held_comment, _limited])
@pytest.mark.parametrize("commits", [True, False])
def test_an_edit_while_the_accept_is_recorded_is_never_committed_or_lost(
    warm: Path, monkeypatch: pytest.MonkeyPatch, make: Callable[[Path], str], commits: bool
) -> None:
    ulid, path, head = make(warm), warm / da._daily_rel(DATE), git(warm, "rev-parse", "HEAD")
    save = rec.save

    def then_edit(v: Path, records: rec.Records) -> None:
        save(v, records)
        if records.intents:
            path.write_text(path.read_text(encoding="utf-8") + "\nMine.\n", encoding="utf-8")

    def fails(v: Path, message: str, rels: list[str]) -> str:
        raise RepoSyncError("x", "the hook refused")

    with monkeypatch.context() as mp:
        mp.setattr(rec, "save", then_edit)
        with pytest.raises(RepoSyncError) as e:
            dr.accept(warm, ulid, confirm=ulid, commit=_git_commit if commits else fails)
    assert e.value.code == "commit_unclear" and "changed again before the commit" in e.value.message
    assert _daily(warm).endswith("\nMine.\n") and git(warm, "rev-parse", "HEAD") == head
    _sync(warm)  # settles the intent, and leaves both changes in the file
    assert _daily(warm).endswith("\nMine.\n") and rec.load(warm).intents == {}


@pytest.mark.parametrize("fails_at", ["record", "commit"])
def test_a_change_another_edit_keeps_from_being_put_back_is_said_to_be_there(
    warm: Path, monkeypatch: pytest.MonkeyPatch, fails_at: str
) -> None:
    ulid, path = _held_comment(warm), warm / da._daily_rel(DATE)
    monkeypatch.setattr("scout.action_items.edit_lock.WAIT_SECONDS", 0.05)
    fd = os.open(path.parent, os.O_RDONLY)

    def fails(*_a: object) -> str:  # another edit takes the lock, then this step fails
        fcntl.flock(fd, fcntl.LOCK_EX)
        raise OSError("disk full")

    try:
        with monkeypatch.context() as mp:
            if fails_at == "record":
                mp.setattr(rec, "save", fails)
            with pytest.raises(RepoSyncError) as e:
                dr.accept(warm, ulid, confirm=ulid, commit=fails)
    finally:
        os.close(fd)
    assert e.value.code == "commit_unclear" and "git diff" in e.value.message
    assert "nothing was changed" not in e.value.message and "Done?" in _daily(warm)


def test_a_crashed_accept_isnt_put_back_during_another_edit(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ulid = _limited(warm)
    before = _daily(warm)
    with monkeypatch.context() as mp:
        mp.setattr(da, "_commit_change", lambda *_a, **_k: (_ for _ in ()).throw(_Crash()))
        with pytest.raises(_Crash):
            dr.accept(warm, ulid, confirm=ulid)
    monkeypatch.setattr("scout.action_items.edit_lock.WAIT_SECONDS", 0.05)
    fd = os.open((warm / da._daily_rel(DATE)).parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert _sync(warm).skipped == "busy" and rec.load(warm).intents
    finally:
        os.close(fd)
    dr.reject(warm, ulid)
    assert _daily(warm) == before and rec.load(warm).intents == {}


def test_health_stops_naming_an_old_stray(warm: Path) -> None:
    from scout import health

    now = dt.datetime.now(dt.UTC)
    ages = ((1, "a" * 40), (31, "b" * 40))
    strays = [{"ulid": "x", "commit": c, "at": di._stamp(now - dt.timedelta(days=d))} for d, c in ages]
    rec.save(warm, rec.Records(strays=strays))
    (found,) = [f for f in health.delegate_inbox_findings(warm, env={}) if f.id == "delegate.inbox_stray"]
    assert "a" * 12 in found.summary and "b" * 12 not in found.summary


def test_a_batch_cut_short_reads_as_interrupted(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = sorted([_obs(warm, "One."), _obs(warm, "Two.")])
    real = dr.accept_one

    def dies(ctx: dr.Accepting, ulid: str, **kw: object) -> dr.Decision:
        if ulid == b:
            raise _Crash
        return real(ctx, ulid)

    with monkeypatch.context() as mp, pytest.raises(_Crash):
        mp.setattr(dr, "accept_one", dies)
        _accept_all(warm)
    (batch,) = db.recent(warm)["batches"]
    assert batch["status"] == "interrupted" and [i["ulid"] for i in batch["items"]] == [a]
    dr.accept(warm, b, confirm=b)  # the next review settles the record
    assert rec.load(warm).batches[batch["id"]]["outcomes"] == {a: "accepted", b: "not_started"}


# ----- the records ----------------------------------------------------------------------------------------


def test_neither_files_signature_passes_for_the_others(warm: Path) -> None:
    _obs(warm, "One.")
    _accept_all(warm)
    state = di.state_path(warm)
    batches = state.with_name(rec.NAME)
    good = batches.read_bytes()
    batches.write_bytes(state.read_bytes())
    assert _refusal(lambda: rec.load(warm)) == "inbox_batches_unverified"
    doc = json.loads(good)
    doc["warm"] = {"duet": "2099-01-01T00:00:00Z"}
    batches.write_text(json.dumps(doc), encoding="utf-8")
    assert _refusal(lambda: rec.load(warm)) == "inbox_batches_unverified"
    state.write_bytes(good)
    assert _refusal(lambda: di.load_state(warm)) == "inbox_state_unverified"


def test_an_older_engine_carries_a_newer_decision_through(warm: Path) -> None:
    ulid = _obs(warm, "One.")
    r = _accept_all(warm)
    before = _entry(warm, ulid)
    di.save_state(warm, di.load_state(warm))  # what any engine does with entries whose keys it doesn't know
    assert _entry(warm, ulid) == before and before["batch"] == r.batch


def test_an_accept_commit_never_outranks_the_run_ledger() -> None:
    p = dp.Proposal(id="01JD5Z0000000000000000ABCD", delegate=D, made_at="x", kind="observation", body={})
    subject = rec.message("inbox: x", p, "private_note", None).splitlines()[0]
    run = run_commits.RunCommit("a" * 40, "dreaming", "broker", None)
    assert scan.lane_of(subject) == "agent_accepted" and scan.lane_of(subject, run) == "dreaming"


# ----- undo -----------------------------------------------------------------------------------------------


def test_undoing_a_batch_skips_what_changed_since(warm: Path) -> None:
    v = warm
    kept, gone = sorted([_obs(v, "One."), _obs(v, "Two.")])
    r = _accept_all(v)
    note = v / dr.note_rel(D, kept)
    note.write_text(note.read_text(encoding="utf-8") + "\nMine.\n", encoding="utf-8")
    _git_commit(v, "mine", [dr.note_rel(D, kept)])
    plan = db.preview_undo(v, batch=r.batch)
    assert {i["ulid"]: i["code"] for i in plan.items} == {kept: "revert_conflict", gone: None}
    assert plan.to_json()["counts"] == {"undo": 1, "skip": 1}
    assert _undo(v, batch=r.batch).outcomes == {gone: "reverted", kept: "revert_conflict"}
    assert note.exists() and not (v / dr.note_rel(D, gone)).exists()
    (batch,) = db.recent(v)["batches"]
    assert batch["undone_at"] and batch["can_undo"]  # one is still there


def test_several_changes_to_one_task_undo_in_reverse(warm: Path) -> None:
    ulids = [_held_comment(warm, "First"), _limited(warm), _held_comment(warm, "Second")]
    r = _accept_all(warm)
    assert set(r.outcomes.values()) == {"accepted", "applied"}
    plan = db.preview_undo(warm, batch=r.batch)
    assert [i["ulid"] for i in plan.items] == sorted(ulids, reverse=True)
    assert all(i["code"] is None for i in plan.items)  # each judged as the undo before it leaves the task
    _undo(warm, batch=r.batch)
    assert _daily(warm) == TASKS


def test_undo_works_when_the_batch_file_is_lost(warm: Path) -> None:
    ulid = _obs(warm, "One.")
    r = _accept_all(warm)
    di.state_path(warm).with_name(rec.NAME).unlink()
    (batch,) = db.recent(warm)["batches"]
    assert batch["id"] == r.batch and batch["action"] == "accept" and batch["can_undo"]
    assert _undo(warm, batch=r.batch).outcomes == {ulid: "reverted"}


def test_undo_is_for_the_owners_decisions_and_asks_again_when_something_changed(warm: Path) -> None:
    applied = _op(warm, "mark-done").id
    da.apply(warm, D)
    assert _refusal(lambda: db.preview_undo(warm, ulid=applied)) == "nothing_to_undo"  # inbox revert's
    ulid = _obs(warm, "One.")
    dr.accept(warm, ulid, confirm=ulid)
    plan = db.preview_undo(warm, ulid=ulid)
    dr.promote(warm, ulid, confirm=ulid, previewed=dr.preview_promote(warm, ulid).sha256)
    call = lambda: db.undo(warm, ulid=ulid, previewed=plan.digest, code=db.code_of(plan.digest))  # noqa: E731
    assert _refusal(call) == "batch_changed"
    for bad in ({}, {"ulid": ulid, "batch": ulid}, {"ulid": "x"}):
        assert _refusal(lambda b=bad: db.preview_undo(warm, **b)) == "bad_arguments"


# ----- one item's exact change ----------------------------------------------------------------------------


NOTE = "knowledge-base/topics/parts.md"
NOTE_TEXT = "---\ntitle: Parts\nvisibility: normal\n---\n\nThe part ships in March.\nPriya owns it.\n"


@pytest.fixture
def noted(vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The vault with a note only ``grok-personal`` reads, in its mirror."""
    from .test_delegate_mirror import _bare, _commit, _link

    config = vault / "scout-config.yaml"
    config.write_text(re.sub(r"(?m)^    duet:\n(      .*\n)+", "", config.read_text()), encoding="utf-8")
    git(vault, "commit", "-q", "--no-verify", "-am", "one delegate")
    _commit(vault, NOTE, NOTE_TEXT, "note")
    _commit(vault, DAILY, TASKS, "daily")
    _link(vault, D, _bare(tmp_path, "grok"))
    return vault


def _edit(v: Path, old: str, new: str) -> str:
    return _take(v, "note_edit", {"path": NOTE, "edits": [{"old": old, "new": new}]}).id


def test_show_gives_an_edits_exact_result_and_accept_can_be_pinned_to_it(noted: Path) -> None:
    v = noted
    ulid = _edit(v, "ships in March", "ships in April [verified]")
    s = db.show(v, ulid)
    assert s.state == "clean" and s.refusal is None and s.warnings == ["[verified]"]
    assert s.diff is not None and "-The part ships in March." in s.diff
    assert "+The part ships in April [verified]." in s.diff and s.diff[0].startswith("@@")
    assert (v / NOTE).read_text(encoding="utf-8") == NOTE_TEXT
    (v / NOTE).write_text(NOTE_TEXT + "More.\n", encoding="utf-8")
    assert db.show(v, ulid).state == "dirty"
    _git_commit(v, "mine", [NOTE])
    stale = lambda: dr.accept(v, ulid, confirm=ulid, previewed=s.result_sha256)  # noqa: E731
    assert _refusal(stale) == "note_changed"
    again = db.show(v, ulid).result_sha256
    dr.accept(v, ulid, confirm=ulid, previewed=again)
    assert rec.sha256((v / NOTE).read_bytes()) == again
    assert _undo(v, ulid=ulid).outcomes == {ulid: "reverted"}


def test_show_says_when_an_edit_no_longer_applies(noted: Path) -> None:
    ulid = _edit(noted, "ships in March", "ships in April")
    (noted / NOTE).write_text(NOTE_TEXT.replace("March", "May"), encoding="utf-8")
    _git_commit(noted, "mine", [NOTE])
    s = db.show(noted, ulid)
    assert s.state == "conflict" and s.refusal is not None and s.refusal["code"] == "note_edit_refused"
    assert s.diff is None and s.result_sha256 is None
    git(noted, "rm", "-q", NOTE)
    git(noted, "commit", "-q", "--no-verify", "-m", "gone")
    assert db.show(noted, ulid).state == "missing"


def test_show_gives_the_note_an_observation_becomes(warm: Path) -> None:
    ulid = _obs(warm, "Look\u00a0here.")
    s = db.show(warm, ulid)
    assert s.diff is not None and "+> Look\\u{00A0}here." in s.diff and all(line[0] == "+" for line in s.diff)
    assert s.result_sha256 is None  # it carries the time it is accepted
    assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid, previewed="0" * 64)) == "bad_arguments"
    assert _refusal(lambda: db.show(warm, "01JD5Z0000000000000000ABCD")) == "not_reviewable"


# ----- a document ---------------------------------------------------------------------------------------

DOC_NOTE = dr.document_rel(D, "garden-plan")


def test_no_filter_puts_a_document_in_a_bulk_accept(warm: Path) -> None:
    obs, doc = _obs(warm, "One."), _doc(warm)
    for filt in (db.Filter(), db.Filter(kind="document"), db.Filter(landing="document"), db.Filter(ulids=(doc,))):
        plan = db.preview(warm, "accept", filt)
        assert doc not in [c.item.ulid for c in plan.included] and doc in [c.item.ulid for c in plan.excluded]
    alone = db.preview(warm, "accept", db.Filter(ulids=(doc,)))
    run = lambda: db.run(warm, "accept", db.Filter(ulids=(doc,)), previewed=alone.digest, code=alone.code)  # noqa: E731
    assert _refusal(run) == "empty_batch"
    assert _accept_all(warm).outcomes == {obs: "accepted"}
    assert [i.ulid for i in dr.review(warm)] == [doc] and not (warm / DOC_NOTE).exists()


def test_a_document_accepted_alone_is_shown_recorded_and_undone(warm: Path) -> None:
    v = warm
    one = _doc(v)
    s = db.show(v, one)
    assert s.diff is not None and "+> Beans go in first." in s.diff and all(line[0] == "+" for line in s.diff)
    assert (s.state, s.result_sha256, s.refusal) == (None, None, None)
    assert not (v / DOC_NOTE).parent.exists()  # showing it makes nothing, not even the folder
    assert _refusal(lambda: dr.accept(v, one, confirm=one, previewed="0" * 64)) == "bad_arguments"
    dr.accept(v, one, confirm=one)
    first = (v / DOC_NOTE).read_bytes()
    assert {f"Scout-Proposal: {one}", "Scout-Landing: document"} <= set(git(v, "log", "-1", "--format=%B").split("\n"))

    two = _doc(v, "# Garden plan\n\nPeas go in first.\n", 2)
    s = db.show(v, two)
    assert s.diff is not None and {"-> Beans go in first.", "+> Peas go in first."} <= set(s.diff)
    assert (v / DOC_NOTE).read_bytes() == first
    dr.accept(v, two, confirm=two)
    rows = {r["ulid"]: r for r in db.recent(v)["single"]}
    assert (rows[two]["landing"], rows[two]["path"], rows[two]["can_undo"]) == ("document", DOC_NOTE, True)

    before = (v / DOC_NOTE).read_bytes()
    assert [i["code"] for i in db.preview_undo(v, ulid=one).items] == ["revert_conflict"]  # revision 2 is there now
    assert [i["code"] for i in db.preview_undo(v, ulid=two).items] == [None] and (v / DOC_NOTE).read_bytes() == before
    assert _undo(v, ulid=two).outcomes == {two: "reverted"} and (v / DOC_NOTE).read_bytes() == first
    assert _undo(v, ulid=one).outcomes == {one: "reverted"} and not (v / DOC_NOTE).exists()


def test_show_says_why_a_document_cant_be_accepted(warm: Path) -> None:
    v = warm
    one, same = _doc(v, revision=3), _doc(v, revision=3)
    dr.accept(v, one, confirm=one)
    s = db.show(v, same)
    assert s.refusal is not None and s.refusal["code"] == "older_revision" and s.diff is None
    newer = _doc(v, revision=4)
    (v / DOC_NOTE).write_text((v / DOC_NOTE).read_text(encoding="utf-8") + "Mine.\n", encoding="utf-8")
    s = db.show(v, newer)
    assert s.refusal is not None and s.refusal["code"] == "dirty"
    _git_commit(v, "mine", [DOC_NOTE])
    s = db.show(v, newer)
    assert s.refusal is not None and s.refusal["code"] == "note_changed"


@pytest.mark.parametrize("over", [{"title": "ghp_abcdefghij0123456789"}, {"text": "Use ghp_abcdefghij0123456789."},
                                  {"url": "https://example.com/?k=ghp_abcdefghij0123456789"}])  # fmt: skip
def test_a_document_that_holds_a_key_is_never_accepted(warm: Path, over: dict[str, object]) -> None:
    ulid = _doc(warm, **over)
    assert "secret_like" in _classed(warm, ulid).holds
    assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid)) == "secret_like"


@pytest.mark.parametrize("revision", [1, 2])
def test_a_crash_while_accepting_a_document_is_settled(
    warm: Path, monkeypatch: pytest.MonkeyPatch, revision: int
) -> None:
    v = warm
    if revision == 2:
        one = _doc(v)
        dr.accept(v, one, confirm=one)
    before = (v / DOC_NOTE).read_bytes() if revision == 2 else None
    ulid = _doc(v, "New text.\n", revision)
    with monkeypatch.context() as mp:  # before the commit: put back, and it still waits
        mp.setattr(da, "_commit_change", lambda *_a, **_k: (_ for _ in ()).throw(_Crash()))
        with pytest.raises(_Crash):
            dr.accept(v, ulid, confirm=ulid)
    _crash_after_commit(v, ulid, monkeypatch)
    assert _refusal(lambda: dr.accept(v, ulid, confirm=ulid)) == "not_taken"  # settled: it is accepted
    assert _undo(v, ulid=ulid).outcomes == {ulid: "reverted"}
    assert ((v / DOC_NOTE).read_bytes() if (v / DOC_NOTE).exists() else None) == before


def test_a_document_is_rejected_or_expires_by_its_id_never_its_text(warm: Path) -> None:
    v = warm
    old, new = _doc(v), _doc(v, revision=2)
    _age(v, old, 31)
    delegate_expiry.set_limit(v, D, 30, {})
    assert db.expire(v) == {D: 1}
    dr.reject(v, new)
    for ulid, revision, outcome in ((old, 1, "expired"), (new, 2, "rejected")):
        assert _entry(v, ulid) == {"kind": "document", "document": "garden-plan", "revision": revision,
                                   "outcome": outcome, "at": _entry(v, ulid)["at"]}  # fmt: skip


def test_the_list_shows_a_long_documents_start_and_why_no_batch_takes_it(warm: Path) -> None:
    ulid = _doc(warm, "\n".join(f"Line {n}" for n in range(1, 61)))
    listed = runner.invoke(app, ["inbox", "review"]).output
    assert "| Line 40\n" in listed and "Line 41" not in listed and "20 more lines" in listed
    assert "not in a batch: a document is accepted one at a time" in listed
    assert "| Line 60\n" in runner.invoke(app, ["inbox", "review", "show", ulid]).output


# ----- expiry -----------------------------------------------------------------------------------------------


def _age(v: Path, ulid: str, days: float) -> None:
    state = di.load_state(v)
    state.taken[D][ulid]["at"] = di._stamp(dt.datetime.now(dt.UTC) - dt.timedelta(days=days))
    di.save_state(v, state)


def test_a_limit_rejects_what_waited_too_long_and_nothing_else(warm: Path) -> None:
    v = warm
    old, held, new, undated = _obs(v, "One."), _held_comment(v), _obs(v, "Two."), _obs(v, "Three.")
    for ulid, days in ((old, 31.0), (held, 30.0), (new, 29.0)):
        _age(v, ulid, days)
    head = git(v, "rev-parse", "HEAD")
    assert db.expire(v) == {}  # no limit until the owner sets one
    delegate_expiry.set_limit(v, D, 30, {})
    assert db.expire(v) == {D: 2}
    assert _entry(v, old) == {"kind": "observation", "outcome": "expired", "at": _entry(v, old)["at"]}
    assert _entry(v, held)["outcome"] == "expired" and _entry(v, held)["tag"] == "AB12"
    assert {i.ulid for i in dr.review(v)} == {new, undated} and git(v, "rev-parse", "HEAD") == head
    assert not di.copy_path(v, D, old).exists()
    assert da.apply(v, D).outcomes == {} and _refusal(lambda: dr.accept(v, old, confirm=old)) == "not_taken"
    delegate_expiry.set_limit(v, D, None, {})
    assert delegate_expiry.limits(v) == {}


def test_only_the_owner_sets_a_limit_and_a_broken_record_expires_nothing(warm: Path) -> None:
    with pytest.raises(PermissionError):
        delegate_expiry.set_limit(warm, D, 30, {"SCOUT_MODE": "dreaming"})
    for days in (0, 366, True):
        with pytest.raises(ValueError):
            delegate_expiry.set_limit(warm, D, days, {})
    delegate_expiry.set_limit(warm, D, 1, {})
    _age(warm, _obs(warm, "One."), 40)
    good = delegate_expiry._path().read_text(encoding="utf-8")
    for bad in ("{", "[]", good.replace('"days": 1', '"days": 0'), good.replace('"days": 1', '"days": "1"')):
        delegate_expiry._path().write_text(bad, encoding="utf-8")
        assert db.expire(warm) == {}


def test_the_sync_expires(warm: Path) -> None:
    delegate_expiry.set_limit(warm, D, 30, {})
    ulid = _obs(warm, "One.")
    _age(warm, ulid, 31)
    r = dis.sync(warm, gh=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no network")), commit=_git_commit)
    assert r.expired == {D: 1} and _entry(warm, ulid)["outcome"] == "expired"
    assert dis.summary(warm)[D]["expired"] == 1


# ----- what health and a run are told -------------------------------------------------------------------------


def test_health_names_what_waits_and_how_much_goes_together(warm: Path) -> None:
    from scout import health

    ulids = [_obs(warm, "One."), _obs(warm, "Two."), _obs(warm, "Look\u00a0here."), _held_comment(warm)]
    for u in ulids:
        _age(warm, u, 9)
    box = dis.summary(warm)[D]
    assert (box["kinds"], box["bulk_ready"], box["held"]) == ({"observation": 3, "comment": 1}, 3, 1)
    (found,) = [f for f in health.delegate_inbox_findings(warm, env={}) if f.id == "delegate.inbox_waiting"]
    assert "4 proposals wait" in found.summary and "3 observations, 1 comment" in found.summary
    assert "3 can be accepted together" in found.summary


def test_a_run_is_told_what_the_owner_accepted_never_the_text(warm: Path) -> None:
    from scout.scripts import pre_session_data as psd

    ulid = _obs(warm, "A secret plan.")
    r = _accept_all(warm)
    today = psd._decided_on(warm, _entry(warm, ulid)["at"])
    assert today is not None
    for day in (today, today + dt.timedelta(days=1)):
        (row,) = psd.get_delegate_changes(warm, day)
        assert row["review"] is True and row["batch"] == r.batch and row["path"] == dr.note_rel(D, ulid)
        assert (
            row["landing"] == "private_note" and row["visibility"] == "private" and "secret plan" not in json.dumps(row)
        )
    assert psd.get_delegate_changes(warm, today + dt.timedelta(days=2)) == []
    _undo(warm, batch=r.batch)
    assert psd.get_delegate_changes(warm, today) == []


# ----- the commands ---------------------------------------------------------------------------------------------


def _cli(*args: str, ok: bool = True) -> dict:
    out = runner.invoke(app, ["inbox", "review", *args, "--json"])
    assert out.exit_code == (0 if ok else 2), out.output
    return json.loads(out.output)


def test_the_commands_preview_accept_list_and_undo_a_batch(warm: Path) -> None:
    a, b = sorted([_obs(warm, "One."), _obs(warm, "Look\u00a0here.")])
    listed = runner.invoke(app, ["inbox", "review"]).output
    assert "Observations, each kept as a private note (1):" in listed and "One at a time (1):" in listed
    assert "not in a batch: unusual characters" in listed
    assert _cli("--digest")["counts"]["bulk_ready"] == 1
    plan = _cli("accept", "--all", "--preview")
    assert len(plan["included"]) == 1 and plan["excluded"][0]["holds"] == ["escaped"]
    assert _cli("accept", "--all", ok=False)["code"] == "not_confirmed"
    done = _cli("accept", "--all", "--previewed", plan["digest"], "--confirm-batch", plan["code"])
    assert done["counts"] == {"accepted": 1}
    assert _cli("batches")["batches"][0]["by"] == "app"
    back = _cli("undo", "--batch", done["batch"], "--preview")
    assert _cli("undo", "--batch", done["batch"], ok=False)["code"] == "not_confirmed"
    undone = _cli("undo", "--batch", done["batch"], "--previewed", back["digest"], "--confirm-batch", back["code"])
    assert undone["counts"] == {"reverted": 1}
    held = plan["excluded"][0]["ulid"]
    assert held in (a, b) and _cli("show", held)["holds"] == ["escaped"]
    plan = _cli("reject", "--all", "--older-than", "0d", "--ulids", held, "--preview")
    text = runner.invoke(app, ["inbox", "review", "reject", "--all", "--older-than", "0d", "--ulids", held,
                               "--previewed", plan["digest"], "--confirm-batch", plan["code"]]).output  # fmt: skip
    assert "rejected 1" in text
    for name in ("batches", "undo"):
        assert runner.invoke(app, ["inbox", "review", name]).exit_code == (0 if name == "batches" else 2)


@pytest.mark.parametrize(
    "args",
    [
        ("accept",),
        ("accept", "--all", "X"),
        ("accept", "X", "--kind", "op"),
        ("accept", "--all", "--confirm", "X"),
        ("reject", "X", "--previewed", "x"),
        ("reject", "X", "--preview"),
        ("accept", "--all", "--older-than", "soon"),
    ],
)
def test_a_mix_of_one_and_all_is_refused(warm: Path, args: tuple[str, ...]) -> None:
    assert runner.invoke(app, ["inbox", "review", *args]).exit_code == 2


def test_the_limit_is_set_from_the_command_line(warm: Path) -> None:
    assert runner.invoke(app, ["delegate", "inbox", D, "--expire-after", "30d"]).exit_code == 0
    assert delegate_expiry.limits(warm) == {D: 30}
    for bad in (["--expire-after", "soon"], ["--expire-after", "0d"], ["--expire-after", "30d", "--no-expiry"]):
        assert runner.invoke(app, ["delegate", "inbox", D, *bad]).exit_code == 2
    assert runner.invoke(app, ["delegate", "inbox", "duet", "--expire-after", "30d"]).exit_code == 2
    assert runner.invoke(app, ["delegate", "inbox", D, "--no-expiry"]).exit_code == 0
    assert delegate_expiry.limits(warm) == {}


def _says(*args: str, code: int = 0) -> str:
    out = runner.invoke(app, ["inbox", "review", *args])
    assert out.exit_code == code, out.output
    return out.output


def test_the_terminal_shows_a_batch_before_it_asks_and_says_what_it_did(
    noted: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    v = noted
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    _link_inbox(v)
    _decided(v)
    a, b = _obs(v, "One.", about="Office"), _obs(v, "Look\u00a0here.")
    op, edit = _limited(v, "set-estimate", "EF56", {"minutes": 30}), _edit(v, "March", "April [verified]")
    listed = _says()
    assert "Accept what is listed first together: scoutctl inbox review accept --all" in listed
    assert "set-estimate [#EF56] (minutes 30) Book the room" in listed and "Office: One." in listed

    shown = _says("accept", "--all", "--preview")
    assert "Accept 2:" in shown and "Not included, to look at one at a time (2):" in shown
    plan = db.preview(v, "accept", db.Filter())
    assert f"digest: {plan.digest}" in shown and f"code: {plan.code}" in shown
    assert "refused" in _says("accept", "--all", code=2) and len(dr.review(v)) == 4  # no code, nothing done
    done = _says("accept", "--all", "--confirm-batch", plan.code)
    assert "accepted 1, applied 1" in done and "Undo the whole batch with:" in done
    assert "Nothing here can be accepted together." in _says("accept", "--all")

    exact = _says("show", edit)
    assert "ADDS A MARK RUNS TRUST: [verified]" in exact and f"accept {edit} --previewed " in exact
    dr.accept(v, b, confirm=b)
    history = _says("batches")
    assert "  accept  " in history and "One at a time:" in history and f"  {b}  delegate-{D}  private_note  " in history

    batch = db.recent(v)["batches"][0]["id"]
    (v / dr.note_rel(D, a)).write_text("Mine.\n", encoding="utf-8")
    _git_commit(v, "mine", [dr.note_rel(D, a)])
    back = _says("undo", "--batch", batch, "--preview")
    assert "left alone (revert_conflict)" in back and "action-items" in back and ": put back" in back
    undone = _says("undo", "--batch", batch, "--confirm-batch", db.code_of(db.preview_undo(v, batch=batch).digest))
    assert f"  {a}: revert_conflict" in undone and "1 left as they are" in undone
    assert _entry(v, op)["outcome"] == "reverted" and ", undone " in _says("batches")


def test_the_terminal_says_why_an_item_cant_be_taken(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert "Nothing accepted yet." in _says("batches")
    one, same = _doc(warm), _doc(warm)
    dr.accept(warm, one, confirm=one)
    assert "can't be accepted now: refused: Scout already has revision 1" in _says("show", same)
    dr.reject(warm, same)
    comment = _held_comment(warm)
    assert "task: Send the draft" in _says("show", comment)
    monkeypatch.setattr(da, "_today", lambda _v: "2026-11-20")
    assert "can only be rejected: it is for an earlier day's file" in _says()
    rec.save(warm, rec.Records())
    (warm / rec.REL).write_text("{}", encoding="utf-8")
    assert "inbox review" not in _says("show", comment, code=2)
    assert "wasn't written by Scout" in _says("batches", code=2)


# ----- what goes wrong ------------------------------------------------------------------------------------


def test_arguments_that_name_nothing_are_refused(warm: Path) -> None:
    assert _refusal(lambda: db.preview(warm, "accept", db.Filter(older_than_days=-1))) == "bad_arguments"
    assert _refusal(lambda: db.show(warm, "x")) == "bad_arguments"
    with pytest.raises(ValueError):
        db.preview(warm, "promote", db.Filter())


def test_a_batch_stops_when_a_commit_cant_be_accounted_for(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b = sorted([_obs(warm, "One."), _obs(warm, "Two.")])

    def unclear(*_a: object, **_k: object) -> None:
        raise RepoSyncError("commit_unclear", "refused: the commit can't be found")

    with monkeypatch.context() as mp:
        mp.setattr(dr, "accept_one", unclear)
        r = _accept_all(warm)
    assert (r.status, r.outcomes) == ("stopped", {a: "commit_unclear", b: "not_started"})
    assert "refused: the commit can't be found" in r.notes and len(dr.review(warm)) == 2


def test_an_undo_goes_on_past_an_error_and_stops_when_the_vault_isnt_as_it_was(
    warm: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    a, b = sorted([_obs(warm, "One."), _obs(warm, "Two.")])
    batch = _accept_all(warm).batch
    real = da.revert_entry

    def failing(error: Exception) -> Callable[..., None]:
        def go(*args: object, dry: dict[str, str] | None = None) -> None:
            if dry is None and args[3] == b:  # b is newer, so it goes first
                raise error
            real(*args, dry=dry)  # type: ignore[arg-type]

        return go

    with monkeypatch.context() as mp:
        mp.setattr(da, "revert_entry", failing(RepoSyncError("head_moved", "refused: HEAD moved")))
        r = _undo(warm, batch=batch)
        assert (r.status, r.outcomes) == ("stopped", {b: "head_moved", a: "not_started"})
        assert "1 not started; undo again for them." in r.notes
        mp.setattr(da, "revert_entry", failing(ValueError("x")))
        assert _undo(warm, batch=batch).outcomes == {b: "error", a: "reverted"}
    assert _undo(warm, batch=batch).outcomes == {b: "reverted"}


def test_an_unreadable_record_is_refused_by_name(warm: Path) -> None:
    rec.save(warm, rec.Records())
    path = warm / rec.REL
    path.write_text("{", encoding="utf-8")
    assert _refusal(lambda: rec.load(warm)) == "inbox_batches_unreadable"
    path.unlink()
    path.symlink_to(warm / "scout-config.yaml")
    assert _refusal(lambda: rec.load(warm)) == "inbox_batches_unreadable"
    path.unlink()
    path.mkdir()
    assert _refusal(lambda: rec.load(warm)) == "inbox_batches_unreadable"
    from scout import health

    (found,) = [f for f in health.delegate_inbox_findings(warm, env={}) if f.id == "delegate.inbox_batches"]
    assert "can't be trusted" in found.summary


def test_a_decision_whose_intent_outlived_it_stands(warm: Path) -> None:
    ulid = _obs(warm, "One.")
    dr.accept(warm, ulid, confirm=ulid)
    entry, records = _entry(warm, ulid), rec.load(warm)
    rec.open_intent(warm, records, ulid, rel=entry["note"], before=None, after=b"x", entry={"outcome": "accepted"},
                    when=dt.datetime.now(dt.UTC))  # fmt: skip
    _sync(warm)
    assert rec.load(warm).intents == {} and _entry(warm, ulid) == entry


def test_a_task_change_that_fails_halfway_is_put_back(warm: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ulid, before = _limited(warm), _daily(warm)

    def breaks(v: Path, _body: object) -> None:
        (v / da._daily_rel(DATE)).write_text("half", encoding="utf-8")
        raise ValueError("x")

    with monkeypatch.context() as mp:
        mp.setattr(da, "_run_op", breaks)
        assert _refusal(lambda: dr.accept(warm, ulid, confirm=ulid)) == "refused"
    assert _daily(warm) == before and [i.ulid for i in dr.review(warm)] == [ulid]


def test_health_says_how_many_expired_unread(warm: Path) -> None:
    from scout import health

    delegate_expiry.set_limit(warm, D, 30, {})
    for days in (31, 9):
        _age(warm, _obs(warm, f"Waited {days}."), days)
    assert db.expire(warm) == {D: 1}
    (found,) = [f for f in health.delegate_inbox_findings(warm, env={}) if f.id == "delegate.inbox_waiting"]
    assert "1 expired unread" in found.summary
