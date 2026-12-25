from __future__ import annotations

import queue
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

from scout.first_run import mine as mine_mod
from scout.first_run.model import Item, MineContext, SourceReport
from scout.first_run.rank import ranked, recent, score, top_by_project

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)


def _item(kind="todo", project="p", text="t", days=1.0, repeats=1, id="") -> Item:
    return Item(
        project=project,
        kind=kind,  # type: ignore[arg-type]
        text=text,
        ref="r",
        at=NOW - timedelta(days=days),
        path="/x",
        repeats=repeats,
        id=id,
    )


def test_score_orders_by_recency_kind_and_repeats() -> None:
    assert score(_item("session_open"), NOW) > score(_item("todo"), NOW)
    assert score(_item(repeats=3), NOW) > score(_item(repeats=1), NOW)
    assert score(_item(days=1), NOW) > score(_item(days=5), NOW)
    assert abs(score(_item("todo", days=3), NOW) - 0.5) < 1e-9
    assert abs(score(_item("todo", days=-2), NOW) - 1.0) < 1e-9  # future dates floor at age 0
    a, b = _item(text="a"), _item(text="b")
    assert [i.text for i in ranked([b, a], NOW)] == ["a", "b"]  # ties are stable (text)
    assert [i.text for i in ranked([a, b], NOW)] == ["a", "b"]


def test_top_by_project_caps() -> None:
    items = [_item(project=f"p{p}", text=f"{p}-{n}", days=p + n * 0.1) for p in range(10) for n in range(5)]
    out = top_by_project(items, NOW)
    assert len(out) == 6
    assert all(len(v) == 3 for _, v in out)
    assert [name for name, _ in out] == [f"p{i}" for i in range(6)]


def test_recent_filters_by_days() -> None:
    items = [_item(days=1), _item(days=8, text="old")]
    assert [i.text for i in recent(items, NOW, days=7)] == ["t"]


def _ctx(deadline_in: float = 30) -> MineContext:
    return MineContext(
        home=Path("/h"),
        claude_home=Path("/h/.claude"),
        vault=Path("/h/Scout"),
        now=NOW,
        days=14,
        deadline=time.monotonic() + deadline_in,
    )


def _sessions(ctx):
    return SourceReport("sessions", [_item("session_open", text="s-new", days=1), _item(text="s-old", days=4)], {})


def _patch(monkeypatch, git=None, notes=None) -> None:
    monkeypatch.setattr(mine_mod, "mine_sessions", _sessions)
    monkeypatch.setattr(mine_mod, "session_cwds", lambda ctx: [])
    monkeypatch.setattr(mine_mod, "discover_repos", lambda ctx, extra_roots: [])
    monkeypatch.setattr(
        mine_mod, "mine_git", git or (lambda ctx, repos, roots: SourceReport("git", [_item("branch")], {}))
    )
    monkeypatch.setattr(
        mine_mod, "mine_notes", notes or (lambda ctx, roots: SourceReport("notes", [_item("note_line")], {}))
    )


def test_mine_assigns_ids_in_ranked_order(monkeypatch) -> None:
    _patch(monkeypatch)
    res = mine_mod.mine(_ctx())
    assert [r.name for r in res.reports] == ["sessions", "git", "notes"]
    by_text = {i.text: i.id for i in res.items}
    assert by_text["s-new"] == "s1" and by_text["s-old"] == "s2"
    assert {i.id for i in res.items} == {"s1", "s2", "g1", "n1"}
    assert [i.id for i in res.reports[0].items] == ["s1", "s2"]


def test_mine_isolates_failing_source(monkeypatch) -> None:
    def boom(ctx, repos, roots):
        raise RuntimeError("x")

    _patch(monkeypatch, git=boom)
    res = mine_mod.mine(_ctx())
    git_report = res.reports[1]
    assert git_report.skipped == "error: RuntimeError" and git_report.items == []
    assert {i.id for i in res.items} == {"s1", "s2", "n1"}


def test_mine_does_not_wait_for_a_hung_source(monkeypatch) -> None:
    """The wait is what's left of the time plus the hand-over, and no more."""
    release = threading.Event()
    waits: list[float] = []

    class Queue(queue.Queue):
        def get(self, block=True, timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                return super().get(timeout=60)  # the notes
            raise queue.Empty  # that wait is over, and git is still hung

    def hung(ctx, repos, roots):
        release.wait(60)
        return SourceReport("git", [_item("branch")], {})

    _patch(monkeypatch, git=hung)
    monkeypatch.setattr(mine_mod, "queue", SimpleNamespace(Queue=Queue, Empty=queue.Empty))
    try:
        res = mine_mod.mine(_ctx(deadline_in=30))
        workers = [t for t in threading.enumerate() if t.name == "try-mine-git"]
        assert workers and all(t.daemon for t in workers)  # interpreter exit doesn't wait for it either
    finally:
        release.set()
    assert len(waits) == 2 and all(0 < w <= 30 + mine_mod.HANDOVER_S for w in waits)
    assert res.reports[1].skipped == "timed out"
    assert res.reports[1].items == []
    assert res.reports[2].skipped is None


def test_a_source_that_stops_at_the_deadline_still_hands_over(monkeypatch) -> None:
    ctx = _ctx(deadline_in=30)
    now = [ctx.deadline - 30]

    def stops_at_deadline(ctx, repos, roots):
        now[0] = ctx.deadline + 0.2  # finishing the file it was in, sorting, a busy machine
        return SourceReport("git", [_item("branch")], {"repos": 1})

    assert mine_mod.HANDOVER_S > 0.2
    _patch(monkeypatch, git=stops_at_deadline)
    monkeypatch.setattr(mine_mod, "HANDOVER_S", 60)
    monkeypatch.setattr(mine_mod, "time", SimpleNamespace(monotonic=lambda: now[0]))
    res = mine_mod.mine(ctx)
    assert res.reports[1].skipped == "timed out (partial results)"
    assert len(res.reports[1].items) == 1


def test_mine_sessions_past_deadline_skips_rest(monkeypatch) -> None:
    ran: list[str] = []

    def slow_sessions(ctx):
        time.sleep(0.3)
        return SourceReport("sessions", [_item("session_open")], {})

    _patch(monkeypatch, git=lambda c, r, s: ran.append("g") or SourceReport("git", [], {}))
    monkeypatch.setattr(mine_mod, "mine_sessions", slow_sessions)
    res = mine_mod.mine(_ctx(deadline_in=0.1))
    assert ran == []
    assert [r.skipped for r in res.reports[1:]] == ["timed out", "timed out"]


def test_kind_weights_order_todo_checkbox_note() -> None:
    t, c, n = _item("todo"), _item("checkbox"), _item("note_line")
    assert score(t, NOW) > score(c, NOW) > score(n, NOW)


def test_repeats_clamped() -> None:
    assert score(_item(repeats=0), NOW) == score(_item(repeats=1), NOW)


def test_ranked_total_order_tiebreak() -> None:
    a = _item(project="b", text="x")
    b = _item(project="a", text="x")
    assert [i.project for i in ranked([a, b], NOW)] == ["a", "b"]


def test_sessions_overrun_flags_partial_or_plain(monkeypatch) -> None:
    for items, expected in (([_item("session_open")], "timed out (partial results)"), ([], "timed out")):

        def slow(ctx, items=items):
            time.sleep(0.2)
            return SourceReport("sessions", list(items), {})

        _patch(monkeypatch)
        monkeypatch.setattr(mine_mod, "mine_sessions", slow)
        res = mine_mod.mine(_ctx(deadline_in=0.1))
        assert res.reports[0].skipped == expected
        assert len(res.reports[0].items) == len(items)


def test_slow_discovery_skips_git_and_notes(monkeypatch) -> None:
    ran: list[str] = []

    def slow_discover(ctx, extra_roots):
        time.sleep(0.3)
        return []

    _patch(monkeypatch, git=lambda c, r, s: ran.append("g") or SourceReport("git", [], {}))
    monkeypatch.setattr(mine_mod, "discover_repos", slow_discover)
    res = mine_mod.mine(_ctx(deadline_in=0.15))
    assert ran == []
    assert [r.skipped for r in res.reports[1:]] == ["timed out", "timed out"]
