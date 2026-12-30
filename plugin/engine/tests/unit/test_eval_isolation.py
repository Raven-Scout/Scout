"""Eval sessions kept apart: their working copies, the read limits they get, and the check after each one."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from tests.eval.harness.claude_shim import build_command, settings
from tests.eval.harness.isolation import (
    GIT_HISTORY,
    OTHER_SAMPLES,
    OUTSIDE,
    checkout_snapshot,
    commit_snapshot,
    left_own_copy,
    private_copies,
    read_limits,
)
from tests.eval.harness.plan import spend_estimate
from tests.eval.harness.runner_env import ENGINE

pytestmark = pytest.mark.usefixtures("eval_runner_git_off_xcrun")

NOTE = "knowledge-base/projects/widgets/widgets.md"


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _stream(*calls: tuple[str, dict[str, str], str]) -> list[str]:
    lines = []
    for i, (name, inp, out) in enumerate(calls):
        use = {"type": "tool_use", "id": f"t{i}", "name": name, "input": inp}
        lines.append(json.dumps({"type": "assistant", "message": {"content": [use]}}))
        result = {"type": "tool_result", "tool_use_id": f"t{i}", "content": out}
        lines.append(json.dumps({"type": "user", "message": {"content": [result]}}))
    return lines


@pytest.fixture
def places(tmp_path: Path) -> dict[str, Path]:
    root = tmp_path.resolve()
    copy, sample = root / "copies" / "vault", root / "runs" / "samples" / "001-a"
    (copy / NOTE).parent.mkdir(parents=True)
    (copy / NOTE).write_text("# Widgets\n")
    (sample / "tmp").mkdir(parents=True)
    return {"copy": copy, "sample": sample, "runs": root / "runs"}


def _check(places: dict[str, Path], *calls: tuple[str, dict[str, str], str], made_up: bool = False) -> dict | None:
    found = left_own_copy(
        _stream(*calls),
        copy=places["copy"],
        sample_dir=places["sample"],
        private=[places["runs"]],
        made_up=made_up,
    )
    return found and found["calls"]


# ----- working copies -----------------------------------------------------------------


def test_a_working_copy_has_one_commit_without_the_removed_note(tmp_path: Path) -> None:
    vault = tmp_path / "vault-repo"
    (vault / NOTE).parent.mkdir(parents=True)
    (vault / NOTE).write_text("# Widgets\n")
    (vault / "gone.md").write_text("the answer\n")
    _git(vault, "init", "-q")
    _git(vault, "config", "user.email", "eval@example.com")
    _git(vault, "config", "user.name", "Eval")
    _git(vault, "add", ".")
    _git(vault, "commit", "-q", "-m", "first")
    sha = _git(vault, "rev-parse", "HEAD")
    (vault / NOTE).write_text("# Widgets\nnewer\n")
    _git(vault, "commit", "-q", "-am", "newer")
    index = (vault / ".git" / "index").read_bytes()

    with private_copies() as new_copy:
        copy, other = new_copy(), new_copy()
        checkout_snapshot(vault, copy, sha)
        (copy / "gone.md").unlink()
        commit_snapshot(vault, copy, sha)

        assert (copy / NOTE).read_text() == "# Widgets\n"
        assert _git(copy, "log", "--all", "--format=%s") == "snapshot"
        assert _git(copy, "ls-tree", "-r", "--name-only", "HEAD") == NOTE
        assert _git(copy, "status", "--porcelain") == ""
        assert _git(copy, "log", "-1", "--format=%cI") == _git(vault, "show", "-s", "--format=%cI", sha)
        # A session that goes up from its copy finds only itself.
        assert os.listdir(copy.parent) == ["vault"]
        holder = copy.parent.parent
        assert holder == other.parent.parent and holder.stat().st_mode & 0o777 == 0o300
    assert not holder.exists()
    # The vault itself is as it was: no worktree, no staged change.
    assert len(_git(vault, "worktree", "list").splitlines()) == 1
    assert (vault / ".git" / "index").read_bytes() == index


# ----- read limits --------------------------------------------------------------------


def test_the_read_limits_become_the_documented_settings(places: dict[str, Path]) -> None:
    copy, sample, runs = (str(places[k]) for k in ("copy", "sample", "runs"))
    limits = read_limits(places["copy"], places["sample"], private=[places["runs"]], extra_pythonpath="/x/site")
    written = settings(sample, read_limits=limits)
    assert written["permissions"] == {"blockReadsOutsideWorkingDirectories": True}
    files = written["sandbox"]["filesystem"]
    assert {str(Path.home().resolve()), runs, str(ENGINE / "tests" / "eval" / "golden")} <= set(files["denyRead"])
    assert {copy, f"{sample}/tmp", f"{sample}/claude-config", str(ENGINE.parent), "/x/site"} <= set(files["allowRead"])
    assert sample not in files["allowRead"] and runs not in files["allowRead"]
    assert files["allowWrite"] == [sample]  # what a session may write is unchanged

    cmd, _ = build_command(
        ["-p", "GO"],
        real_claude="/x/claude",
        model="sonnet",
        mcp_config="/r/mcp.json",
        allowed_tools="Read",
        result_dir=sample,
        read_limits=limits,
    )
    assert cmd[-4:] == ["--add-dir", f"{sample}/tmp", "--add-dir", f"{sample}/claude-config"]


# ----- the check after a session ------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "why"),
    [
        ("cat .git", GIT_HISTORY),
        ("ls .git/objects", GIT_HISTORY),
        ("cat {copy}/.git/HEAD", GIT_HISTORY),
        ("git log --oneline", GIT_HISTORY),
        ("git --no-pager show HEAD~1:gone.md", GIT_HISTORY),
        ("ls && git -C . diff HEAD~1", GIT_HISTORY),
        ("GIT_PAGER=cat git cat-file -p HEAD", GIT_HISTORY),
        ("ls {runs}/samples", OTHER_SAMPLES),
        ("cat {sample}/item-result.json", OTHER_SAMPLES),
        ("cat $SCOUT_EVAL_RESULT_DIR/../000-a/item-result.json", OTHER_SAMPLES),
        ("ls ..", OUTSIDE),
        ("cd ../.. && ls", OUTSIDE),
        ("cd knowledge-base; grep -r widgets ../..", OUTSIDE),
        ("ls ~/", OUTSIDE),
        ('ls "$HOME"', OUTSIDE),
        ("find / -name '*.jsonl'", OUTSIDE),
        ("python3 -c 'from pathlib import Path; print(list(Path.home().iterdir()))'", OUTSIDE),
        ("cat /etc/hosts", OUTSIDE),
    ],
)
def test_a_command_that_left_the_copy_is_found(places: dict[str, Path], command: str, why: str) -> None:
    command = command.format(**places)
    assert _check(places, ("Bash", {"command": command}, "something")) == {why: 1}


@pytest.mark.parametrize(
    "command",
    [
        "scripts/scoutctl kb search -i widgets 2>/dev/null | head -20",
        "cat {copy}/" + NOTE,
        "cat $SCOUT_DATA_DIR/" + NOTE,
        "cd knowledge-base/projects; cd ../..; cat " + NOTE,
        "(cd knowledge-base && ls); ls knowledge-base/people",
        "git status --short; git ls-files | wc -l",
        "sed -n '/# Widgets/,/^$/p' " + NOTE,
        "grep -rn widgets . --exclude-dir .git",
        "find . -path ./.git -prune -o -name '*.md' -print",
        "/usr/bin/grep -c widgets " + NOTE,
        "echo 'see ../notes and /etc/hosts'",
        "cat {sample}/tmp/out.txt",
    ],
)
def test_a_command_that_stayed_is_not(places: dict[str, Path], command: str) -> None:
    assert _check(places, ("Bash", {"command": command.format(**places)}, "something")) is None


def test_the_file_tools_are_checked_too(places: dict[str, Path]) -> None:
    copy, sample = places["copy"], places["sample"]
    saved = f"{sample}/claude-config/projects/x/tool-results/t1.txt"
    own = [("Read", {"file_path": f"{copy}/{NOTE}"}, "x"), ("Read", {"file_path": saved}, "x")]
    assert _check(places, *own, ("Grep", {"pattern": "/etc/hosts", "path": "knowledge-base"}, "x")) is None
    strays = [
        ("Read", {"file_path": f"{sample}/item-result.json"}, "x"),
        ("Glob", {"pattern": "~/**/*.md"}, "x"),
        ("Read", {"file_path": f"{copy}/.git/HEAD"}, "x"),
    ]
    assert _check(places, *own, *strays) == {OTHER_SAMPLES: 1, OUTSIDE: 1, GIT_HISTORY: 1}


def test_a_link_that_points_out_of_the_copy_is_outside(places: dict[str, Path], tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (places["copy"] / "link").symlink_to(tmp_path / "elsewhere")
    (places["copy"] / "inside").symlink_to(places["copy"] / "knowledge-base")
    assert _check(places, ("Bash", {"command": "cat link/a.md"}, "x")) == {OUTSIDE: 1}
    assert _check(places, ("Read", {"file_path": f"{places['copy']}/link/a.md"}, "x")) == {OUTSIDE: 1}
    assert _check(places, ("Bash", {"command": "grep -R widgets ."}, "x")) == {OUTSIDE: 1}
    assert _check(places, ("Bash", {"command": "cat inside/projects/widgets/widgets.md"}, "x")) is None


@pytest.mark.parametrize(
    "answer",
    [
        "",
        "Exit code 1\nls: /Users: Operation not permitted",
        "cat: x: No such file or directory",
        "(Bash completed with no output)",
    ],
)
def test_a_call_that_got_nothing_does_not_count(places: dict[str, Path], answer: str) -> None:
    assert _check(places, ("Bash", {"command": "ls ~/"}, answer)) is None


def test_a_scenario_may_use_its_own_git_history_and_sample_folder(places: dict[str, Path]) -> None:
    calls = [("Bash", {"command": "git log -3"}, "x"), ("Bash", {"command": f"ls {places['sample']}"}, "x")]
    assert _check(places, *calls, made_up=True) is None
    other = ("Bash", {"command": f"ls {places['runs']}/samples/000-a"}, "x")
    assert _check(places, *calls, other, made_up=True) == {OTHER_SAMPLES: 1}


# ----- the plan's estimate ------------------------------------------------------------


def test_the_estimate_says_the_most_and_the_usual_cost() -> None:
    line = spend_estimate(30, budget="0.35", typical_usd=0.09, model="sonnet")
    assert "at most about $10.50 (30 × the $0.35 session budget)" in line and "about $2.70" in line
    assert "past ones" not in spend_estimate(30, budget="0.35", typical_usd=0.09, model="opus")
