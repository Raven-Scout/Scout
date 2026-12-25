from __future__ import annotations

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scout.first_run.model import MineContext
from scout.first_run.sources.sessions import mine_sessions, session_cwds
from tests.unit.sessions_helpers import claude_home, write_transcript

CWD = "/Users/alex/code/example-repo"
ENC = "-Users-alex-code-example-repo"


def _ctx(vault: Path | None = None, days: int = 14, deadline: float | None = None) -> MineContext:
    return MineContext(
        home=Path.home(),
        claude_home=claude_home(),
        vault=vault or Path.home() / "Scout",
        now=datetime.now(tz=UTC),
        days=days,
        deadline=time.monotonic() + 60 if deadline is None else deadline,
    )


def _user(content: Any, cwd: str = CWD) -> dict[str, Any]:
    return {
        "type": "user",
        "cwd": cwd,
        "timestamp": "2026-12-18T10:00:00Z",
        "message": {"role": "user", "content": content},
    }


def _asst(text: str, cwd: str = CWD) -> dict[str, Any]:
    return {
        "type": "assistant",
        "cwd": cwd,
        "timestamp": "2026-12-18T10:01:00Z",
        "message": {"role": "assistant", "content": [{"type": "text", "text": text}]},
    }


def _filler(path: Path, lines: int) -> None:
    with path.open("a") as f:
        row = json.dumps({"type": "progress", "data": "x" * 4000}) + "\n"
        for _ in range(lines):
            f.write(row)


def test_one_item_per_session_from_first_real_prompt() -> None:
    rows = [
        _user("<command-name>/clear</command-name>"),
        _user("<system-reminder>be nice</system-reminder> and more text here"),
        _user([{"type": "tool_result", "tool_use_id": "t1", "content": "lots of output here, long enough"}]),
        _user("/compact"),
        _user("finish the uvx install path"),
        _asst("Done. The uvx path now works."),
    ]
    write_transcript(claude_home(), ENC, "s1", rows)
    report = mine_sessions(_ctx())
    assert report.name == "sessions"
    assert len(report.items) == 1
    item = report.items[0]
    assert item.kind == "session_ask"
    assert item.text == "finish the uvx install path"
    assert item.project == "example-repo"
    assert item.ref.startswith('session "finish the uvx')
    assert item.at.tzinfo is not None
    assert report.counts == {"sessions": 1, "projects": 1}


def test_text_blocks_count_as_prompt() -> None:
    rows = [_user([{"type": "text", "text": "wire up the weekly digest job"}])]
    write_transcript(claude_home(), ENC, "s1", rows)
    assert [i.text for i in mine_sessions(_ctx()).items] == ["wire up the weekly digest job"]


def test_open_question_marks_session_open() -> None:
    rows = [_user("add retries to the uploader"), _asst("Want me to also cover the downloader?")]
    write_transcript(claude_home(), ENC, "s1", rows)
    (item,) = mine_sessions(_ctx()).items
    assert item.kind == "session_open"
    assert item.text == "add retries to the uploader"


def test_repeats_counted() -> None:
    prompts = ["Fix the flaky   integration test", "fix the FLAKY integration test", "fix the flaky integration test"]
    for n, (prompt, hours) in enumerate(zip(prompts, (30.0, 20.0, 2.0), strict=True)):
        write_transcript(claude_home(), ENC, f"s{n}", [_user(prompt)], mtime_ago_hours=hours)
    report = mine_sessions(_ctx())
    (item,) = report.items
    assert item.repeats == 3
    assert item.text == "fix the flaky integration test"  # newest session's wording
    assert item.path.endswith("s2.jsonl")
    assert report.counts["sessions"] == 3


def test_window_and_exclusions() -> None:
    write_transcript(claude_home(), ENC, "fresh", [_user("a fresh prompt that is long enough")])
    write_transcript(claude_home(), ENC, "stale", [_user("an old prompt that is long enough")], mtime_ago_hours=24 * 30)
    sub = claude_home() / "projects" / ENC / "parent" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text(json.dumps(_user("a subagent prompt that is long enough")) + "\n")

    vault = Path.home() / "Scout"
    vault.mkdir()
    write_transcript(claude_home(), "-vault", "invault", [_user("a vault prompt that is long enough", str(vault))])
    marked = Path.home() / "other-vault"
    marked.mkdir()
    (marked / "scout-config.yaml").write_text("x: 1\n")
    write_transcript(claude_home(), "-marked", "marked", [_user("a marked prompt that is long enough", str(marked))])

    report = mine_sessions(_ctx(vault=vault))
    assert [i.text for i in report.items] == ["a fresh prompt that is long enough"]
    assert report.counts["sessions"] == 1


def test_reads_are_bounded() -> None:
    pad = [_user(f"<pad>{n}</pad>") for n in range(25)]  # 25 user rows, none a real prompt
    rows = [*pad, _user("the only meaningful prompt, far past the head cap"), _asst("ok")]
    p = write_transcript(claude_home(), ENC, "s1", rows)
    _filler(p, 1300)
    assert p.stat().st_size > 5_000_000
    assert mine_sessions(_ctx()).items == []  # the prompt is beyond the 20-prompt head cap


def test_tail_only_sees_last_256kb() -> None:
    rows = [_user("ask something of the assistant"), _asst("Is this early question the last one?")]
    p = write_transcript(claude_home(), ENC, "s1", rows)
    _filler(p, 100)  # 400 KB of filler pushes the early question out of the tail
    (item,) = mine_sessions(_ctx()).items
    assert item.kind == "session_ask"


def test_sessions_survive_garbage_lines() -> None:
    p = claude_home() / "projects" / ENC / "s1.jsonl"
    p.parent.mkdir(parents=True)
    good = json.dumps(_user("ship the release notes draft"))
    lines = [
        b"not json at all",
        b"[1, 2, 3]",
        b'"just a string"',
        b"\xff\xfe\x00 binary junk",
        json.dumps({"type": "user", "message": "oops"}).encode(),
        json.dumps({"type": "user", "message": {"content": {"a": 1}}}).encode(),
        json.dumps({"type": "user", "message": {"content": [None, 7, {"type": "text", "text": 5}]}}).encode(),
        json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": None}]}}).encode(),
        good.encode(),
        b'{"type": "assistant", "mess',  # truncated
    ]
    p.write_bytes(b"\n".join(lines) + b"\n")
    (item,) = mine_sessions(_ctx()).items
    assert item.text == "ship the release notes draft"
    assert item.kind == "session_ask"


def test_session_with_a_secret_in_its_prompt_is_dropped() -> None:
    token = "ghp_" + "a1B2c3D4e5" * 4
    write_transcript(claude_home(), ENC, "s1", [_user(f"push using {token} to example-org/repo")])
    write_transcript(claude_home(), ENC, "s2", [_user("mail bob@example.org about the launch")])
    (item,) = mine_sessions(_ctx()).items
    assert item.text == "mail [email] about the launch"
    assert item.ref == 'session "mail [email] about the launch"'


def test_home_path_masked_in_item_path() -> None:
    write_transcript(claude_home(), ENC, "s1", [_user("something long enough to count")])
    (item,) = mine_sessions(_ctx()).items
    assert item.path.startswith("~/")
    assert str(Path.home()) not in item.path


def test_deadline_stops_reading() -> None:
    write_transcript(claude_home(), ENC, "s1", [_user("something long enough to count")])
    report = mine_sessions(_ctx(deadline=time.monotonic() - 1))
    assert report.items == []


def test_deadline_passing_before_the_tail_read_skips_it(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from scout.first_run.sources import sessions as sessions_source

    write_transcript(claude_home(), ENC, "s1", [_user("add retries to the uploader"), _asst("Shall I go on?")])
    ctx = _ctx()
    real = sessions_source._sessions
    tails: list[Path] = []

    def heads_then_expire(c: MineContext, passed_over: list[Path] | None = None):  # type: ignore[no-untyped-def]
        found = list(real(c, passed_over))
        monkeypatch.setattr(sessions_source.time, "monotonic", lambda: ctx.deadline + 1)
        yield from found

    monkeypatch.setattr(sessions_source, "_sessions", heads_then_expire)
    monkeypatch.setattr(sessions_source, "_ends_on_question", lambda p, s: tails.append(p) or True)
    (item,) = mine_sessions(ctx).items
    assert tails == []
    assert item.kind == "session_ask"


def test_session_cwds_distinct_existing_in_window(tmp_path: Path) -> None:
    real = tmp_path / "proj"
    real.mkdir()
    gone = tmp_path / "gone"
    write_transcript(claude_home(), "-a", "s1", [_user("prompt one is long enough", str(real))])
    write_transcript(claude_home(), "-a", "s2", [_user("prompt two is long enough", str(real))])
    write_transcript(claude_home(), "-b", "s3", [_user("prompt three is long enough", str(gone))])
    write_transcript(
        claude_home(), "-c", "s4", [_user("old prompt long enough", str(tmp_path))], mtime_ago_hours=24 * 60
    )
    assert session_cwds(_ctx()) == [real]


def test_missing_claude_home_is_empty() -> None:
    report = mine_sessions(_ctx())
    assert report.items == []
    assert report.counts == {"sessions": 0, "projects": 0}


def test_vault_subdirs_and_worktrees_are_excluded() -> None:
    vault = Path.home() / "Scout"
    sub = vault / "knowledge-base"
    wt = vault / ".claude" / "worktrees" / "x"
    wt.mkdir(parents=True)
    sub.mkdir(exist_ok=True)
    marked = Path.home() / "elsewhere"
    (marked / "deep" / "er").mkdir(parents=True)
    (marked / "scout-config.yaml").write_text("x: 1\n")
    write_transcript(claude_home(), "-a", "s1", [_user("subdir prompt is long enough", str(sub))])
    write_transcript(claude_home(), "-b", "s2", [_user("worktree prompt is long enough", str(wt))])
    write_transcript(claude_home(), "-c", "s3", [_user("nested prompt is long enough", str(marked / "deep" / "er"))])
    assert mine_sessions(_ctx(vault=vault)).items == []


def test_wrapper_blocks_are_dropped_per_block() -> None:
    blocks = [
        {"type": "text", "text": "<ide_opened_file>The user opened foo.py</ide_opened_file>"},
        {"type": "text", "text": "<system-reminder>be brief and nice</system-reminder>"},
        {"type": "text", "text": "refactor the config loader"},
    ]
    write_transcript(claude_home(), ENC, "s1", [_user(blocks)])
    assert [i.text for i in mine_sessions(_ctx()).items] == ["refactor the config loader"]


def test_giant_first_line_does_not_stall_head_scan() -> None:
    p = claude_home() / "projects" / ENC / "s1.jsonl"
    p.parent.mkdir(parents=True)
    giant = json.dumps({"type": "progress", "data": "x" * 3_000_000})
    p.write_text(giant + "\n" + json.dumps(_user("a prompt after the giant row")) + "\n")
    assert len(mine_sessions(_ctx()).items) <= 1  # skipped cleanly (3 MB row exhausts the byte budget) or mined
    p.unlink()
    big = json.dumps({"type": "progress", "data": "y" * 100_000})
    p.write_text(big + "\n" + json.dumps(_user("prompt after a big row")) + "\n")
    assert [i.text for i in mine_sessions(_ctx()).items] == ["prompt after a big row"]


def test_cwd_comes_from_head_rows_not_dirname() -> None:
    real = Path.home() / "my-repo-name"
    real.mkdir()
    write_transcript(claude_home(), "-lossy-dir", "s1", [_user("prompt that is long enough", str(real))])
    assert session_cwds(_ctx()) == [real]


def test_worktree_sessions_report_main_repo(tmp_path: Path) -> None:
    repo = tmp_path / "main-repo"
    (repo / ".git" / "worktrees" / "x").mkdir(parents=True)
    wt = tmp_path / "wt-x"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {repo}/.git/worktrees/x\n")
    sub = repo / "pkg"
    sub.mkdir()
    write_transcript(claude_home(), "-a", "s1", [_user("first ask from the main checkout", str(sub))])
    write_transcript(claude_home(), "-b", "s2", [_user("second ask from a worktree here", str(wt))])
    report = mine_sessions(_ctx())
    assert {i.project for i in report.items} == {"main-repo"}
    assert report.counts["projects"] == 1
    assert set(session_cwds(_ctx())) == {sub, wt}


def test_sidechain_files_and_rows_are_skipped() -> None:
    write_transcript(claude_home(), ENC, "agent-abc123", [_user("a sidechain prompt long enough")])
    side = {**_user("a sidechain row prompt long enough"), "isSidechain": True}
    write_transcript(claude_home(), ENC, "s1", [side, _user("the real ask is this one")])
    assert [i.text for i in mine_sessions(_ctx()).items] == ["the real ask is this one"]


def test_display_path_does_not_match_longer_username(tmp_path: Path) -> None:
    from scout.first_run.sources.sessions import _display_path

    home = tmp_path / "Users" / "alex"
    ctx = MineContext(
        home=home, claude_home=home / ".claude", vault=home / "Scout", now=datetime.now(tz=UTC), days=1, deadline=0
    )
    other = tmp_path / "Users" / "alexander" / ".claude" / "projects" / "-x" / "s1.jsonl"
    assert "~" not in _display_path(other, ctx)
