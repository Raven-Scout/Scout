from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from scout.replay.derive import derive_eval_result, derive_latest_run
from scout.replay.events import to_lines

ENV = {
    "GIT_AUTHOR_NAME": "Alex Example",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Alex Example",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_CONFIG_NOSYSTEM": "1",
    "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
}
T0 = 1797580800.0  # 2026-12-18T08:00:00Z


def _iso(ts: float) -> str:
    from datetime import UTC, datetime

    return datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _git(vault: Path, *args: str, at: float | None = None) -> None:
    env = dict(ENV)
    if at is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{int(at)} +0000"
    subprocess.run(["git", "-C", str(vault), *args], env=env, check=True, capture_output=True)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _run_events(vault: Path, run_id: str, start: float, end: float) -> None:
    rows = [
        {"ts": _iso(start), "event": "start", "step": "run", "run_id": run_id, "mode": "morning-consolidation"},
        {"ts": _iso(start + 1), "event": "start", "step": "linear_prefetch", "run_id": run_id},
        {"ts": _iso(start + 2), "event": "start", "step": "session", "run_id": run_id},
        {"ts": _iso(end - 2), "event": "end", "step": "session", "run_id": run_id, "status": "ok"},
        {"ts": _iso(end), "event": "end", "step": "run", "run_id": run_id, "status": "ok"},
    ]
    path = vault / ".scout-logs" / "run-events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def _use(uid: str, name: str, inp: dict) -> str:
    use = json.dumps(
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}}
    )
    result = {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": uid, "content": "ok"}]}}
    return use + "\n" + json.dumps(result)


def _vault(tmp_path: Path, *, commit: bool = True) -> Path:
    vault = tmp_path / "vault"
    _write(vault / "knowledge-base/projects/widgets/knowledge/limits.md", "# Limits\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(vault)], env=ENV, check=True, capture_output=True)
    _git(vault, "add", "-A")
    _git(vault, "commit", "-q", "-m", "fixture", at=T0 - 3600)
    _run_events(vault, "RUN1", T0, T0 + 100)
    _write(
        vault / "knowledge-base/projects/widgets/knowledge/limits.md",
        "# Limits\n- 500 widgets per workspace, per the tracker (PROJ-1207). [contradicted]\n"
        "- 1,000 widgets per workspace, per [[people/sam|Sam]]'s reply. [contradicted]\n",
    )
    _write(vault / "knowledge-base/review-queue.md", "### 2026-12-18 — Catalog quota: 500 or 1,000?\n")
    if commit:
        _git(vault, "add", "knowledge-base")
        _git(vault, "commit", "-q", "-m", "consolidation [08:01]: catalog quota", at=T0 + 90)
    return vault


def _eval_result(tmp_path: Path) -> Path:
    result = tmp_path
    vault = _vault(tmp_path)
    limits = str(vault / "knowledge-base/projects/widgets/knowledge/limits.md")
    _write(
        result / "stream.jsonl",
        "\n".join(
            [
                _use("a", "mcp__claude_ai_Linear__get_issue", {"id": "PROJ-1207"}),
                _use("b", "mcp__claude_ai_Linear__get_issue", {"id": "PROJ-1207"}),
                _use("c", "mcp__claude_ai_Slack__slack_read_channel", {"channel_id": "C0123456789"}),
                _use("d", "Write", {"file_path": limits, "content": "x"}),
                _use("e", "Edit", {"file_path": str(vault / "knowledge-base/review-queue.md")}),
                _use("f", "mcp__claude_ai_Slack__slack_send_message", {"channel_id": "U0123456789", "message": "done"}),
            ]
        )
        + "\n",
    )
    calls = [
        {"ts": T0 + 10, "persona": "linear", "tool": "get_issue"},
        {"ts": T0 + 11, "persona": "linear", "tool": "get_issue"},
        {"ts": T0 + 20, "persona": "slack", "tool": "slack_read_channel"},
        {"ts": T0 + 95, "persona": "slack", "tool": "slack_send_message"},
    ]
    _write(result / "calls.jsonl", "".join(json.dumps(c) + "\n" for c in calls))
    _write(result / "meta.json", json.dumps({"today": "2026-12-18"}))
    return result


def test_derive_orders_and_times_events(tmp_path: Path) -> None:
    events = derive_eval_result(_eval_result(tmp_path))
    kinds = [(e.t, e.kind) for e in events]
    assert kinds[0] == (0.0, "run") and kinds[-1] == (100.0, "end")
    assert [e.t for e in events] == sorted(e.t for e in events)
    read = next(
        e for e in events if e.kind == "read" and e.data["connector"] == "linear" and e.data["what"] == "PROJ-1207"
    )
    assert read.t == 10.0
    claims = [e for e in events if e.kind == "claim"]
    assert [c.data["tag"] for c in claims] == ["contradicted", "contradicted"]
    assert all(20.0 < c.t < 95.0 for c in claims)  # timed at the Write, between the anchored calls
    assert [e.data["text"] for e in events if e.kind == "queue"] == ["Catalog quota: 500 or 1,000?"]
    (commit,) = [e for e in events if e.kind == "commit"]
    assert (commit.t, commit.data["subject"]) == (90.0, "consolidation [08:01]: catalog quota")
    assert events[-1].data["claims"] == {"contradicted": 2}


def test_reads_merge_repeats(tmp_path: Path) -> None:
    events = derive_eval_result(_eval_result(tmp_path))
    linear = [e for e in events if e.kind == "read" and e.data["what"] == "PROJ-1207"]
    assert len(linear) == 1 and linear[0].data["n"] == 2
    assert events[-1].data["reads"] == 4  # the pre-fetch, two Linear reads and one Slack read


def test_send_is_not_a_read(tmp_path: Path) -> None:
    events = derive_eval_result(_eval_result(tmp_path))
    (send,) = [e for e in events if e.kind == "send"]
    assert send.data == {"connector": "slack", "what": "send message", "error": False}
    assert "done" not in json.dumps(send.data)  # the message body never enters the file


def test_pre_session_step_naming_a_connector_is_a_read(tmp_path: Path) -> None:
    events = derive_eval_result(_eval_result(tmp_path))
    assert any(e.kind == "read" and e.data["what"] == "pre-fetch" and e.t == 1.0 for e in events)


def test_paths_are_vault_relative(tmp_path: Path) -> None:
    text = "\n".join(to_lines(derive_eval_result(_eval_result(tmp_path))))
    assert str(tmp_path) not in text and str(Path.home()) not in text


def test_latest_run_needs_commit(tmp_path: Path) -> None:
    vault = _vault(tmp_path, commit=False)
    with pytest.raises(LookupError, match="no finished run with a commit"):
        derive_latest_run(vault, home=tmp_path / "home")


def test_latest_run_finds_transcript_by_session(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    _write(
        vault / ".scout-logs/connector-calls-2026-12-18.jsonl",
        json.dumps({"run_id": "RUN1", "session_id": "sess-1", "tool": "Read"}) + "\n",
    )
    home = tmp_path / "home"
    folder = home / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(vault.resolve()))
    entry = json.loads(_use("a", "mcp__claude_ai_Linear__get_issue", {"id": "PROJ-1207"}).splitlines()[0])
    entry["timestamp"] = _iso(T0 + 30)
    _write(folder / "sess-1.jsonl", json.dumps(entry) + "\n")
    events = derive_latest_run(vault, home=home)
    assert events[0].data["label"] == "your vault"  # never the vault's folder name
    assert any(e.kind == "read" and e.t == 30.0 for e in events)


def _transcript(folder: Path, name: str, *stamps: float) -> None:
    rows = []
    for i, ts in enumerate(stamps):
        entry = json.loads(_use(f"u{i}", "mcp__claude_ai_Linear__get_issue", {"id": "PROJ-1207"}).splitlines()[0])
        entry["timestamp"] = _iso(ts)
        rows.append(json.dumps(entry))
    _write(folder / f"{name}.jsonl", "\n".join(rows) + "\n")
    os.utime(folder / f"{name}.jsonl", (T0 + 100, T0 + 100))


def test_fallback_transcript_must_start_inside_the_run(tmp_path: Path) -> None:
    """With no session id logged, an interactive session that began earlier is not the run's."""
    vault = _vault(tmp_path)
    home = tmp_path / "home"
    folder = home / ".claude/projects" / re.sub(r"[^A-Za-z0-9]", "-", str(vault.resolve()))
    _transcript(folder, "interactive", T0 - 900, T0 + 30)
    events = derive_latest_run(vault, home=home)
    assert not any(e.kind == "read" and e.data["what"] != "pre-fetch" for e in events)
    _transcript(folder, "the-run", T0 + 20, T0 + 40)
    events = derive_latest_run(vault, home=home)
    assert [e.t for e in events if e.kind == "read" and e.data["what"] == "PROJ-1207"] == [20.0]


def test_empty_run_has_run_and_end(tmp_path: Path) -> None:
    vault = _vault(tmp_path)
    events = derive_latest_run(vault, home=tmp_path / "home")
    assert events[0].kind == "run" and events[-1].kind == "end"
    assert events[-1].data["reads"] == 1  # only the logged pre-fetch step
