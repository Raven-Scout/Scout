from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scout.replay.derive import derive_eval_result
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
        {"ts": _iso(start + 2), "event": "start", "step": "session", "run_id": run_id},
        {"ts": _iso(end - 2), "event": "end", "step": "session", "run_id": run_id, "status": "ok"},
        {"ts": _iso(end), "event": "end", "step": "run", "run_id": run_id, "status": "ok"},
    ]
    path = vault / ".scout-logs" / "run-events.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.writelines(json.dumps(r) + "\n" for r in rows)


def _use(uid: str, name: str, inp: dict, at: float, *, error: bool = False) -> str:
    asked = {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}
    got = {"content": [{"type": "tool_result", "tool_use_id": uid, "content": "ok", "is_error": error}]}
    use = json.dumps({"type": "assistant", "timestamp": _iso(T0 + at), "message": asked})
    return use + "\n" + json.dumps({"type": "user", "message": got})


def _vault(tmp_path: Path, *, commit: bool = True) -> Path:
    vault = tmp_path / "vault"
    _write(vault / ".gitignore", ".scout-logs/\n")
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
                _use("a", "mcp__claude_ai_Linear__get_issue", {"id": "PROJ-1207"}, 10),
                _use("b", "mcp__claude_ai_Linear__get_issue", {"id": "PROJ-1207"}, 11),
                _use("c", "mcp__claude_ai_Slack__slack_read_channel", {"channel_id": "C0123456789"}, 20),
                _use("d", "Write", {"file_path": limits, "content": "x"}, 40),
                _use("e", "Edit", {"file_path": str(vault / "knowledge-base/review-queue.md")}, 50),
                _use(
                    "f",
                    "mcp__claude_ai_Slack__slack_send_message",
                    {"channel_id": "U0123456789", "message": "done"},
                    95,
                ),
            ]
        )
        + "\n",
    )
    _write(result / "meta.json", json.dumps({"scenario": "widgets", "arm": "head", "today": "2026-12-18"}))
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
    assert [c.t for c in claims] == [40.0, 40.0]  # when the note was written
    assert [e.data["text"] for e in events if e.kind == "queue"] == ["Catalog quota: 500 or 1,000?"]
    (commit,) = [e for e in events if e.kind == "commit"]
    assert (commit.t, commit.data["subject"]) == (90.0, "consolidation [08:01]: catalog quota")
    assert (events[-1].data["claims"], events[-1].data["marked"]) == (2, {"contradicted": 2})
    assert events[-1].data["status"] == "ok" and events[-1].data["items"] == "no list committed for the day"


def test_reads_merge_repeats(tmp_path: Path) -> None:
    events = derive_eval_result(_eval_result(tmp_path))
    linear = [e for e in events if e.kind == "read" and e.data["what"] == "PROJ-1207"]
    assert len(linear) == 1 and linear[0].data["n"] == 2
    assert events[-1].data["reads"] == 3  # two Linear reads and one Slack read


def test_send_is_not_a_read(tmp_path: Path) -> None:
    events = derive_eval_result(_eval_result(tmp_path))
    (send,) = [e for e in events if e.kind == "send"]
    assert send.data == {"connector": "slack", "what": "send message"}
    assert "done" not in json.dumps(send.data)  # the message body never enters the file


def test_paths_are_vault_relative(tmp_path: Path) -> None:
    text = "\n".join(to_lines(derive_eval_result(_eval_result(tmp_path))))
    assert str(tmp_path) not in text and str(Path.home()) not in text


def _log(result: Path) -> Path:
    return result / "vault/.scout-logs/run-events.jsonl"


def test_a_failed_call_is_not_a_read_or_a_write(tmp_path: Path) -> None:
    result = _eval_result(tmp_path)
    limits = str(result / "vault/knowledge-base/projects/widgets/knowledge/limits.md")
    stream = result / "stream.jsonl"
    more = [
        _use("g", "mcp__claude_ai_Gmail__search_messages", {}, 60, error=True),
        _use("h", "Edit", {"file_path": limits}, 70, error=True),
        _use("i", "Bash", {"command": "gh pr list; gh pr merge 57"}, 71, error=True),
        _use("j", "mcp__claude_ai_Slack__slack_send_message", {}, 97).split("\n")[0],  # cut off
    ]
    stream.write_text(stream.read_text(encoding="utf-8") + "\n".join(more) + "\n", encoding="utf-8")
    events = derive_eval_result(result)
    end = events[-1].data
    assert (end["reads"], end["connectors"], end["failed"], end["unclear"]) == (3, 2, 1, 3)
    (gmail,) = [e for e in events if e.data.get("connector") == "gmail"]
    assert gmail.data["error"] == "failed"
    assert {e.t for e in events if e.kind == "claim"} == {40.0}  # not the edit that failed
    assert [e.data.get("error") for e in events if e.kind == "send"] == [
        "may not have run or may have failed",
        None,
        "no result",
    ]


@pytest.mark.parametrize("step", ["run", "session"])
def test_a_run_that_did_not_end_ok_says_so(tmp_path: Path, step: str) -> None:
    result = _eval_result(tmp_path)
    rows = [json.loads(line) for line in _log(result).read_text(encoding="utf-8").split("\n") if line]
    for row in rows:
        if row["step"] == step and row["event"] == "end":
            row["status"] = "timeout"
    _log(result).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    assert derive_eval_result(result)[-1].data["status"] == "timeout"


def test_no_finished_run_or_more_than_one_is_refused(tmp_path: Path) -> None:
    result = _eval_result(tmp_path)
    _run_events(result / "vault", "RUN2", T0 + 200, T0 + 300)
    with pytest.raises(LookupError, match="expected one finished run .* found 2"):
        derive_eval_result(result)
    _log(result).unlink()
    with pytest.raises(LookupError, match="found 0"):
        derive_eval_result(result)


def test_a_sample_without_its_session_is_refused(tmp_path: Path) -> None:
    """What the run read is then unknown, which is not the same as nothing."""
    result = _eval_result(tmp_path)
    stream = result / "stream.jsonl"
    text = stream.read_text(encoding="utf-8")
    stream.write_text(text.replace('"timestamp"', '"at"'), encoding="utf-8")
    with pytest.raises(LookupError, match="doesn't say when each call was made"):
        derive_eval_result(result)
    stream.write_text("", encoding="utf-8")
    with pytest.raises(LookupError, match="no recorded session"):
        derive_eval_result(result)
    stream.unlink()
    with pytest.raises(LookupError, match="no recorded session"):
        derive_eval_result(result)


def test_work_the_run_never_committed_is_refused(tmp_path: Path) -> None:
    """It wrote something, so "0 claims" would be wrong."""
    result = _eval_result(tmp_path)
    _write(result / "vault/action-items/action-items-2026-12-18.md", "# Action Items\n")
    with pytest.raises(LookupError, match="left 1 file uncommitted"):
        derive_eval_result(result)


@pytest.mark.parametrize("at", [T0 - 60, T0 + 101])
def test_a_commit_from_outside_the_run_is_refused(tmp_path: Path, at: float) -> None:
    result = _eval_result(tmp_path)
    _git(result / "vault", "commit", "-q", "--allow-empty", "-m", "by hand", at=at)
    with pytest.raises(LookupError, match="commit made outside the run"):
        derive_eval_result(result)


def test_only_a_harness_sample_is_recorded(tmp_path: Path) -> None:
    """Any other folder with a vault in it is somebody's own, and never gets the "invented data" label."""
    result = _eval_result(tmp_path)
    assert derive_eval_result(result)[0].data["label"] == "demo vault · invented data"
    meta = result / "meta.json"
    good = json.loads(meta.read_text(encoding="utf-8"))
    for bad in ({}, [], {**good, "arm": None}, {**good, "today": "../x"}, {"today": "2026-12-18"}):
        meta.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(LookupError, match="not a sample from the eval harness"):
            derive_eval_result(result)
    meta.write_text("[" * 100_000, encoding="utf-8")
    with pytest.raises(LookupError, match="not a sample from the eval harness"):
        derive_eval_result(result)
    meta.write_text(json.dumps(good), encoding="utf-8")
    _git(result / "vault", "checkout", "-q", "--orphan", "own")
    _git(result / "vault", "commit", "-q", "-m", "my vault")
    with pytest.raises(LookupError, match="not a sample from the eval harness"):
        derive_eval_result(result)
    (result / "vault/.git").rename(result / "vault/.git-gone")
    with pytest.raises(LookupError, match="not a sample from the eval harness"):
        derive_eval_result(result)


def test_a_tracker_the_run_read_makes_its_keys_sources(tmp_path: Path) -> None:
    events = derive_eval_result(_eval_result(tmp_path))
    assert [e.data["sources"] for e in events if e.kind == "claim"] == [1, 0]
