"""``scoutctl github-counts``: kinds and totals from run transcripts, and nothing else from them."""

from __future__ import annotations

import json
import os
import re
import shlex
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import cli, github_counts
from scout.github_counts import KINDS, OTHER, count, kind_of, render

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC).timestamp()
DAY = 86400


@pytest.mark.parametrize(
    ("line", "kind"),
    [
        ("gh pr view 57 -R example-org/api --json state", "pr get"),
        ("gh -R example-org/api pr view 57", "pr get"),
        ("gh pr --repo=example-org/api view 57", "pr get"),
        ("gh pr view 57 --comments", "pr comments"),
        ("gh pr list -R example-org/api --state open", "pr list"),
        ("gh pr list --author @me", "pr find"),
        ("gh pr list --search 'made up'", OTHER),
        ("gh pr checks 57", "checks"),
        ("gh pr diff 57", OTHER),
        ("gh search prs --involves @me --limit 5", "pr find"),
        ("gh search prs --review-requested=@me", "pr find"),
        ("gh search prs 'made up' --author @me", OTHER),
        ("gh search prs --state open", OTHER),
        ("gh issue view 4", "issue get"),
        ("gh issue list --assignee @me", "issue find"),
        ("gh issue list", OTHER),
        ("gh search issues --assignee @me", "issue find"),
        ("gh search commits --author alex", "commits"),
        ("gh search code thing", OTHER),
        ("gh release view v1.0 -R example-org/api", "releases"),
        ("gh repo list", "repos"),
        ("gh run list --limit 3", "checks"),
        ("gh run view 9 --log", OTHER),
        ("gh api repos/example-org/api/pulls/57", "pr get"),
        ("gh api /repos/example-org/api/pulls?state=open --jq .", "pr list"),
        ("gh api repos/example-org/api/pulls/57/reviews", "pr comments"),
        ("gh api repos/example-org/api/issues/comments", "pr comments"),
        ("gh api repos/example-org/api/issues/57/comments", "pr comments"),
        ("gh api repos/example-org/api/issues/4", "issue get"),
        ("gh api issues", "issue find"),
        ("gh api -X GET repos/example-org/api/commits -f since=x", "commits"),
        ("gh api repos/example-org/api/releases/tags/v1", "releases"),
        ("gh api user/repos --paginate", "repos"),
        ("gh api repos/example-org/api/actions/runs/9/jobs", "checks"),
        ("gh api repos/example-org/api/commits/abc/check-runs", "checks"),
        ("gh api repos/example-org/api/contents/notes.md", OTHER),
        ("gh api repos/example-org/api/compare/a...b", OTHER),
        ("gh api repos/example-org/api/issues/4 -f title=x", OTHER),
        ("gh api -X DELETE repos/example-org/api/releases/4", OTHER),
        ("gh api graphql -f query='{ viewer { login } }'", OTHER),
        ("gh api", OTHER),
        ("gh pr create --title x", OTHER),
        ("gh -v pr view", OTHER),
        ("gh made-up-extension", OTHER),
        ("gh", None),
        ("gh --version", None),
        ("gh pr view --help", None),
        ("gh auth status", None),
        ("gh config list", None),
    ],
)
def test_kind_of(line: str, kind: str | None) -> None:
    assert kind_of(shlex.split(line)) == kind


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, UTC).isoformat().replace("+00:00", "Z")


def _use(command: str, uid: str, ts: float = NOW - 60, name: str = "Bash") -> dict[str, Any]:
    block = {"type": "tool_use", "id": uid, "name": name, "input": {"command": command}}
    return {"type": "assistant", "timestamp": _iso(ts), "message": {"role": "assistant", "content": [block]}}


def _write(path: Path, rows: list[dict[str, Any]], *, mtime: float = NOW) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in rows), encoding="utf-8")
    os.utime(path, (mtime, mtime))


RUN = {
    "type": "user",
    "entrypoint": "sdk-cli",
    "message": {"role": "user", "content": "Your run mode is `research`."},
}


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("SCOUT_MODE", "SCOUT_READER", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    d = tmp_path / "Scout"
    d.mkdir()
    return d


@pytest.fixture
def folder(vault: Path, tmp_path: Path) -> Path:
    d = tmp_path / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(vault))
    d.mkdir(parents=True)
    return d


def test_counts_a_runs_requests_and_its_subagents(vault: Path, folder: Path) -> None:
    _write(folder / "a.jsonl", [RUN, _use("gh pr view 1; gh pr view 2 | head", "u1"), _use("ls", "u2")])
    _write(folder / "a" / "subagents" / "agent-1.jsonl", [_use("gh release list", "u3")])
    _write(folder / "b.jsonl", [RUN, _use("echo gh", "u4")])

    got = count(vault, days=14, now=NOW)

    assert (got.runs, got.asked, got.unread) == (2, 1, 0)
    assert dict(got.kinds) == {"pr get": 2, "releases": 1}


def test_leaves_out_what_is_not_a_run_or_not_in_the_period(vault: Path, folder: Path) -> None:
    owner = {**RUN, "entrypoint": "cli"}
    unnamed = {**RUN, "message": {"role": "user", "content": "hello"}}
    _write(folder / "owner.jsonl", [owner, _use("gh pr view 1", "u1")])
    _write(folder / "print.jsonl", [unnamed, _use("gh pr view 1", "u2")])
    _write(folder / "old.jsonl", [RUN, _use("gh pr view 1", "u3")], mtime=NOW - 15 * DAY)
    _write(folder / "long.jsonl", [RUN, _use("gh pr view 1", "u4", NOW - 15 * DAY), _use("gh repo list", "u5")])

    got = count(vault, days=14, now=NOW)

    assert got.runs == 1
    assert dict(got.kinds) == {"repos": 1}


def test_a_resumed_sessions_copy_counts_once(vault: Path, folder: Path) -> None:
    _write(folder / "a.jsonl", [RUN, _use("gh pr view 1", "u1")])
    _write(folder / "b.jsonl", [RUN, _use("gh pr view 1", "u1"), _use("gh pr view 1", "u2")])

    assert dict(count(vault, days=14, now=NOW).kinds) == {"pr get": 2}


def test_a_transcript_it_cannot_read_is_counted_as_that(vault: Path, folder: Path) -> None:
    _write(folder / "a.jsonl", [RUN, _use("gh pr view 1", "u1")])
    os.mkfifo(folder / "b.jsonl")
    os.utime(folder / "b.jsonl", (NOW, NOW))

    got = count(vault, days=14, now=NOW)

    assert (got.runs, got.unread) == (1, 1)
    assert "Transcripts that couldn't be read: 1." in render(got)


TOKEN = "ghp_" + "MadeUp0" * 5
SECRETS = ("example-org", "secret-repo", "8675309", "made-up-words", "alex", "notes.md", TOKEN, "MadeUp0", "b.jsonl")


def test_output_holds_no_argument(vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(github_counts.time, "time", lambda: NOW)
    lines = [
        "gh pr view 8675309 -R example-org/secret-repo",
        "gh search code made-up-words --owner example-org",
        "gh api repos/example-org/secret-repo/contents/notes.md",
        "gh search prs --author alex",
        "gh alex-extension",
        f"GH_TOKEN={TOKEN} gh api -H 'Authorization: token {TOKEN}' user",
        f"gh pr view 'made-up-words {TOKEN}",  # a quote that never closes
    ]
    _write(folder / "a.jsonl", [RUN, *(_use(line, f"u{i}") for i, line in enumerate(lines))])
    os.mkfifo(folder / "b.jsonl")  # one it can't read: only counted
    os.utime(folder / "b.jsonl", (NOW, NOW))

    for args in ([], ["--json"]):
        result = CliRunner().invoke(cli.app, ["github-counts", "--data-dir", str(vault), *args])
        assert result.exit_code == 0, result.output
        assert not [s for s in SECRETS if s in result.output + result.stderr]
    doc = json.loads(result.output)
    assert doc["unread_transcripts"] == 1
    assert doc["kinds"] == {**dict.fromkeys(KINDS, 0), "pr get": 1, "pr find": 1, OTHER: 4}
    assert not list(vault.iterdir())  # nothing is stored


def test_text_says_the_total_is_a_minimum(vault: Path, folder: Path) -> None:
    _write(folder / "a.jsonl", [RUN, _use("gh pr view 1", "u1"), _use("gh search code x", "u2")])

    lines = render(count(vault, days=1, now=NOW))

    assert lines[0] == "GitHub requests in the last day: at least 2, by 1 of 1 scheduled run."
    assert re.fullmatch(r"  Any other kind +1", lines[-2])
    assert lines[-1] == "These totals are a minimum and a guide: a request made inside a script isn't counted."


def test_no_runs(vault: Path) -> None:
    assert render(count(vault, days=14, now=NOW)) == ["No scheduled runs with a transcript in the last 14 days."]


@pytest.mark.parametrize(("name", "value"), [("SCOUT_MODE", "research"), ("SCOUT_READER", "autonomous")])
def test_refused_in_a_scheduled_run(
    vault: Path, folder: Path, monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    _write(folder / "a.jsonl", [RUN, _use("gh pr view 8675309 -R example-org/secret-repo", "u1")])
    monkeypatch.setenv(name, value)

    result = CliRunner().invoke(cli.app, ["github-counts", "--data-dir", str(vault)])

    assert result.exit_code == 2
    assert result.stdout == ""
    assert "refused" in result.stderr
    assert not [s for s in SECRETS if s in result.stderr]
