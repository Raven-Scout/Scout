"""KB usage extractor: reads and writes from one transcript, resumed from a byte checkpoint."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from scout.kb.usage import extract as extract_mod
from scout.kb.usage.extract import Extract, FileMark, Read, Write, extract_file, reason_line

TS = "2026-11-20T10:00:00.000Z"
TS2 = "2026-11-20T10:05:00.000Z"
NOTE = "knowledge-base/projects/atlas/atlas.md"


def _vault(tmp_path: Path) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base/projects/atlas").mkdir(parents=True)
    return v


def _row(
    blocks: list[dict[str, Any]], *, ts: str | None = TS, cwd: str | None = "/work", kind: str = "assistant"
) -> str:
    row: dict[str, Any] = {"type": kind, "message": {"role": kind, "content": blocks}}
    if ts is not None:
        row["timestamp"] = ts
    if cwd is not None:
        row["cwd"] = cwd
    return json.dumps(row, separators=(",", ":"))


def _text(t: str) -> dict[str, Any]:
    return {"type": "text", "text": t}


def _tool(tid: str, name: str, **inp: Any) -> dict[str, Any]:
    return {"type": "tool_use", "id": tid, "name": name, "input": inp}


def _write(path: Path, *rows: str) -> Path:
    path.write_text("".join(r + "\n" for r in rows), encoding="utf-8")
    return path


def _run(path: Path, vault: Path, mark: FileMark | None = None, **kw: Any) -> Extract:
    return extract_file(
        path,
        session=kw.pop("session", "s1"),
        subagent=kw.pop("subagent", False),
        origin_cwd=kw.pop("origin_cwd", vault),
        roots=[vault],
        mark=mark,
        **kw,
    )


def test_read_of_kb_note_recorded_with_preceding_text(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(
        tmp_path / "t.jsonl",
        _row([_text("Checking the atlas page first."), _tool("tu1", "Read", file_path=str(v / NOTE))]),
    )
    ex = _run(t, v)
    assert ex.reads == [Read("s1", "tu1", NOTE, TS, False, "Checking the atlas page first.")]
    assert ex.first_at == TS
    assert ex.mark is not None and ex.mark.last_text == "Checking the atlas page first."


def test_user_rows_with_text_are_not_decoded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    v = _vault(tmp_path)
    result = {"type": "tool_result", "tool_use_id": "tu1", "content": [{"type": "text", "text": "big output"}]}
    user = json.dumps({"type": "user", "message": {"role": "user", "content": [result]}})
    t = _write(tmp_path / "t.jsonl", _row([_text("Look."), _tool("tu1", "Read", file_path=str(v / NOTE))]), user)
    decoded: list[bytes] = []
    real = extract_mod._decode
    monkeypatch.setattr(extract_mod, "_decode", lambda line: decoded.append(line) or real(line))
    ex = _run(t, v)
    assert len(decoded) == 1 and [r.reason for r in ex.reads] == ["Look."]


def test_bash_description_wins_over_text(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    cmd = f"scoutctl kb read {NOTE} --repo {v}"
    t = _write(
        tmp_path / "t.jsonl",
        _row([_text("Some text."), _tool("tu1", "Bash", command=cmd, description="Read the atlas front page")]),
    )
    ex = _run(t, v)
    assert [r.page for r in ex.reads] == [NOTE]
    assert ex.reads[0].reason == "Read the atlas front page"


def test_bash_without_description_uses_text_and_multiple_pages(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    other = "knowledge-base/projects/atlas/notes.md"
    cmd = f"scoutctl kb related {NOTE} {other} --repo {v}"
    t = _write(tmp_path / "t.jsonl", _row([_text("Looking."), _tool("tu1", "Bash", command=cmd)]))
    ex = _run(t, v)
    assert [r.page for r in ex.reads] == [NOTE, other]
    assert {r.reason for r in ex.reads} == {"Looking."}


def test_read_outside_vault_ignored(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    other = tmp_path / "eval-vault" / NOTE
    t = _write(tmp_path / "t.jsonl", _row([_tool("tu1", "Read", file_path=str(other))]))
    assert _run(t, v).reads == []


def test_kb_search_is_not_a_read(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(tmp_path / "t.jsonl", _row([_tool("tu1", "Bash", command=f"scoutctl kb search atlas {NOTE}")]))
    assert _run(t, v).reads == []


def test_edit_is_a_write_not_a_read(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    p = str(v / "knowledge-base/projects/atlas/notes.md")
    outside = "/elsewhere/repo/a.py"
    t = _write(
        tmp_path / "t.jsonl",
        _row([_tool("tu1", "Edit", file_path=p), _tool("tu2", "Write", file_path=outside), _tool("tu3", "MultiEdit")]),
    )
    ex = _run(t, v)
    assert ex.reads == []
    assert [w.path for w in ex.writes] == ["knowledge-base/projects/atlas/notes.md", outside]
    assert ex.writes[0] == Write("s1", "tu1", "knowledge-base/projects/atlas/notes.md", TS)


def test_relative_write_outside_roots_made_absolute(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(tmp_path / "t.jsonl", _row([_tool("tu1", "Write", file_path="src/a.py")], cwd="/work/repo"))
    assert [w.path for w in _run(t, v).writes] == ["/work/repo/src/a.py"]


def test_a_tilde_name_that_is_no_home_is_a_relative_path(tmp_path: Path) -> None:
    # ``~$report.docx`` (an Office lock file) and ``~5`` are no user's home. ``Path.expanduser`` raises
    # RuntimeError on them, which used to end the whole collection before its checkpoint was saved.
    v = _vault(tmp_path)
    t = _write(
        tmp_path / "t.jsonl",
        _row(
            [
                _tool("tu1", "Write", file_path="~$report.docx"),
                _tool("tu2", "Bash", command=f"scoutctl kb read {NOTE} --repo {v} | head -n ~5"),
                _tool("tu3", "Read", file_path="~no-such-user-918/notes.md"),
            ],
            cwd="/work/repo",
        ),
    )
    ex = _run(t, v)
    assert ex.writes == [Write("s1", "tu1", "/work/repo/~$report.docx", TS)]
    assert [(r.tool_use_id, r.page) for r in ex.reads] == [("tu2", NOTE)]


def test_relative_path_uses_row_cwd(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(
        tmp_path / "t.jsonl",
        _row([_tool("tu1", "Read", file_path="projects/atlas/atlas.md")], cwd=str(v / "knowledge-base")),
    )
    assert _run(t, v).reads[0].page == NOTE


def test_origin_cwd_used_when_row_has_none(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(tmp_path / "t.jsonl", _row([_tool("tu1", "Read", file_path=NOTE)], cwd=None))
    assert _run(t, v).reads[0].page == NOTE


def test_resume_reads_only_appended_rows(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    _write(t, _row([_text("one"), _tool("tu1", "Read", file_path=str(v / NOTE))]))
    first = _run(t, v)
    with t.open("a", encoding="utf-8") as f:
        f.write(_row([_tool("tu2", "Read", file_path=str(v / NOTE))], ts=TS2) + "\n")
    second = _run(t, v, first.mark)
    assert len(first.reads) == 1 and len(second.reads) == 1
    assert second.reads[0].tool_use_id == "tu2"
    assert second.reads[0].reason == "one"  # last_text carried in the mark
    assert second.first_at == TS2
    assert first.mark is not None and second.mark is not None
    assert second.mark.offset > first.mark.offset


def test_unchanged_file_returns_nothing(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(tmp_path / "t.jsonl", _row([_tool("tu1", "Read", file_path=str(v / NOTE))]))
    first = _run(t, v)
    again = _run(t, v, first.mark)
    assert again.reads == [] and again.writes == [] and again.mark == first.mark
    assert again.first_at is None


def test_rewritten_file_rereads_from_zero(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    _write(t, _row([_tool("tu1", "Read", file_path=str(v / NOTE))]))
    first = _run(t, v)
    st = t.stat()
    _write(t, _row([_tool("tu9", "Read", file_path=str(v / NOTE))]))  # same size, different bytes
    os.utime(t, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000))
    again = _run(t, v, first.mark)
    assert [r.tool_use_id for r in again.reads] == ["tu9"]


def test_grown_file_with_different_head_rereads_from_zero(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    _write(t, _row([_tool("tu1", "Read", file_path=str(v / NOTE))]))
    first = _run(t, v)
    _write(
        t,
        _row([_tool("tuA", "Read", file_path=str(v / NOTE))]),
        _row([_tool("tuB", "Read", file_path=str(v / NOTE))], ts=TS2),
    )
    again = _run(t, v, first.mark)
    assert [r.tool_use_id for r in again.reads] == ["tuA", "tuB"]


def test_partial_last_line_not_consumed(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    complete = (_row([_tool("tu1", "Read", file_path=str(v / NOTE))]) + "\n").encode()
    partial = _row([_tool("tu2", "Read", file_path=str(v / NOTE))]).encode()[:40]
    t.write_bytes(complete + partial)
    ex = _run(t, v)
    assert ex.mark is not None and ex.mark.offset == len(complete)
    assert len(ex.reads) == 1


def test_no_complete_line_gives_zero_offset(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    t.write_bytes(b'{"type":"assistant"')
    ex = _run(t, v)
    assert ex.mark is not None and ex.mark.offset == 0 and ex.reads == []


def test_bad_json_line_skipped(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    t.write_text(
        '{"type":"assistant","text": broken\n'
        + '[1,2,"tool_use"]\n'
        + _row([_tool("tu1", "Read", file_path=str(v / NOTE))])
        + "\n",
        encoding="utf-8",
    )
    assert len(_run(t, v).reads) == 1


def test_non_assistant_and_malformed_rows_ignored(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    bad_content = json.dumps({"type": "assistant", "timestamp": TS, "message": {"content": "text tool_use"}})
    bad_blocks = _row(
        [
            "tool_use",  # type: ignore[list-item]
            {"type": "tool_use", "id": "x", "name": "Read", "input": "nope"},
            {"type": "tool_use", "id": "g", "name": "Grep", "input": {"pattern": "atlas"}},
            {"type": "tool_use", "id": "y", "name": "Bash", "input": {"command": 5}},
            {"type": "text", "text": 5},
            {"type": "tool_use", "name": "Read", "input": {"file_path": str(v / NOTE)}},
        ]
    )
    t = _write(
        tmp_path / "t.jsonl",
        _row([_tool("tu1", "Read", file_path=str(v / NOTE))], kind="user"),
        bad_content,
        bad_blocks,
        _row([_tool("tu2", "Read", file_path=str(v / NOTE))], ts="not a time"),
    )
    ex = _run(t, v)
    assert ex.reads == [] and ex.first_at == TS


def test_reason_line_trims_to_200() -> None:
    assert len(reason_line("x" * 500) or "") == 200 and reason_line("a\n\n b ") == "a"
    assert reason_line("\n\n  \t") is None and reason_line(None) is None
    assert reason_line("  \n  two   words\nnext") == "two words"


def test_fallback_reason_for_subagent(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(tmp_path / "t.jsonl", _row([_tool("tu1", "Read", file_path=str(v / NOTE))]))
    ex = _run(t, v, subagent=True, fallback_reason="Survey the atlas notes")
    assert ex.reads[0].reason == "Survey the atlas notes" and ex.reads[0].subagent


def test_no_reason_is_none(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(tmp_path / "t.jsonl", _row([_tool("tu1", "Read", file_path=str(v / NOTE))]))
    assert _run(t, v).reads[0].reason is None


def test_unreadable_file_has_no_mark(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    ex = _run(tmp_path / "missing.jsonl", v)
    assert ex == Extract([], [], None, None)


def test_open_failure_after_stat_has_no_mark(tmp_path: Path, monkeypatch: Any) -> None:
    v = _vault(tmp_path)
    t = _write(tmp_path / "t.jsonl", _row([_text("x")]))
    real = Path.open

    def boom(self: Path, *a: Any, **k: Any) -> Any:
        if self == t:
            raise OSError("denied")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, "open", boom)
    assert _run(t, v).mark is None


def test_long_head_uses_4096_byte_check(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = tmp_path / "t.jsonl"
    _write(t, _row([_text("y" * 5000)]))
    first = _run(t, v)
    with t.open("a", encoding="utf-8") as f:
        f.write(_row([_tool("tu1", "Read", file_path=str(v / NOTE))]) + "\n")
    second = _run(t, v, first.mark)
    assert [r.tool_use_id for r in second.reads] == ["tu1"]
    assert second.mark is not None and len(second.mark.head_sha1) == 40


def test_first_at_is_first_timestamped_row_of_any_kind(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    early = "2026-11-20T09:00:00.000Z"
    t = _write(
        tmp_path / "t.jsonl",
        json.dumps({"type": "summary", "summary": "no stamp"}),
        _row([{"type": "tool_result", "content": "ok"}], ts=early, kind="user"),
        _row([{"type": "thinking", "thinking": "hmm"}], ts="2026-11-20T09:30:00.000Z"),
        _row([_tool("tu1", "Read", file_path=str(v / NOTE))]),
    )
    ex = _run(t, v)
    assert ex.first_at == early
    assert [r.at for r in ex.reads] == [TS]


def test_first_at_skips_invalid_timestamp(tmp_path: Path) -> None:
    v = _vault(tmp_path)
    t = _write(
        tmp_path / "t.jsonl",
        _row([{"type": "thinking", "thinking": "x"}], ts="not a time", kind="user"),
        _row([{"type": "thinking", "thinking": "y"}], ts=TS2),
        _row([_tool("tu1", "Read", file_path=str(v / NOTE))]),
    )
    assert _run(t, v).first_at == TS2
