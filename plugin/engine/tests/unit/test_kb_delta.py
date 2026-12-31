"""``scoutctl kb delta``: the vault's own commits since a point, each changed path labelled (#453, spec §6.1, §11.2).

The fixture vault's history (``build_privacy_vault``): the seed commit, then
``private only``, ``private and normal`` and ``normal only``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app
from scout.kb import delta as delta_mod
from scout.kb import git_io
from scout.kb.delta import Commit, delta
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.read import UsageError
from tests.unit.privacy_vault_helpers import COMMITS, SEED_SUBJECT, build_privacy_vault, git

runner = CliRunner()
AGENT = "agent:person:priya@example.com"
SAM = "knowledge-base/people/sam.md"
PERMIT = "knowledge-base/personal/task-renew-permit.md"
BILLING = "knowledge-base/topics/billing/billing.md"
ROLLOUT = "knowledge-base/topics/billing/rollout.md"
PRIYA = "knowledge-base/people/priya.md"


@pytest.fixture(scope="module")
def shared_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_privacy_vault(tmp_path_factory.mktemp("kb-delta"))


@pytest.fixture
def vault(shared_vault: Path) -> Path:
    clear_frontmatter_cache()
    return shared_vault


def kb(vault: Path, *args: str, reader: str | None = None) -> Result:
    env = {"SCOUT_READER": reader, "SCOUT_DATA_DIR": str(vault)} if reader else {}
    return runner.invoke(app, ["kb", *args, "--repo", str(vault)], env=env)


def _vis(commit: Commit) -> dict[str, str]:
    return {path: label.visibility for path, label in commit.paths}


def _commit(vault: Path, subject: str) -> None:
    git(vault, "add", "-A")
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", subject)


@pytest.mark.parametrize("reader", ["owner", "autonomous"])
def test_delta_labels_every_path_and_keeps_private_only_commit(vault: Path, reader: str) -> None:
    commits = delta(vault, reader, "HEAD~3", with_diff=False)
    assert [c.subject for c in commits] == [s for s, _ in reversed(COMMITS)]  # newest first
    normal, mixed, private = commits
    assert _vis(private) == {PERMIT: "private", SAM: "private"}
    assert _vis(mixed) == {BILLING: "private", ROLLOUT: "normal"}
    assert _vis(normal) == {PRIYA: "normal"}
    assert private.paths[0][1].path == private.paths[0][0]
    assert all(len(c.sha) == 40 and c.author == "Alex" and c.diff is None for c in commits)


def test_delta_with_diff(vault: Path) -> None:
    commits = delta(vault, "autonomous", "HEAD~3", with_diff=True)
    private = commits[-1]
    assert private.diff is not None
    assert "+Update 1." in private.diff and SAM in private.diff


def test_delta_duration_includes_seed(vault: Path) -> None:
    commits = delta(vault, "owner", "2d", with_diff=False)
    assert [c.subject for c in commits][-1] == SEED_SUBJECT
    assert len(commits) == len(COMMITS) + 1
    for spec in ("8h", "1w"):
        assert len(delta(vault, "owner", spec, with_diff=False)) == len(COMMITS) + 1


def test_delta_since_a_date(vault: Path) -> None:
    import datetime as dt

    today = dt.date.today()
    every = len(COMMITS) + 1
    assert len(delta(vault, "owner", (today - dt.timedelta(days=2)).isoformat(), with_diff=False)) == every
    assert len(delta(vault, "owner", f"{today - dt.timedelta(days=2)}T00:00Z", with_diff=False)) == every
    assert delta(vault, "owner", (today + dt.timedelta(days=2)).isoformat(), with_diff=False) == []
    commits = delta(vault, "owner", "2d", with_diff=False)
    assert all(dt.datetime.fromisoformat(c.date) for c in commits)


def test_delta_agent_gets_nothing(vault: Path) -> None:
    assert delta(vault, AGENT, "HEAD~3", with_diff=True) == []


@pytest.mark.parametrize("since", ["no-such-rev", "--all", "-1", "", "2026-02-30", "2026-13-01"])
def test_delta_bad_since(vault: Path, since: str) -> None:
    with pytest.raises(UsageError):
        delta(vault, "owner", since, with_diff=False)


def test_delta_deleted_renamed_and_binary(tmp_path: Path) -> None:
    vault = build_privacy_vault(tmp_path)
    (vault / SAM).unlink()
    _commit(vault, "delete sam")
    moved = "knowledge-base/topics/misc/permit.md"
    git(vault, "mv", PERMIT, moved)
    _commit(vault, "move permit")
    (vault / "Raw" / "photo.png").write_bytes(b"\x89PNG\x00\x01\x02\xff\xfe")
    (vault / "Raw" / "latin1.md").write_bytes(b"caf\xe9 \xff\n")
    _commit(vault, "binary")

    binary, move, delete = delta(vault, "owner", "HEAD~3", with_diff=True)
    assert _vis(delete) == {SAM: "private"}  # labelled from its last committed content
    assert delete.diff is not None and "CANARY-PRIV-2S4M" in delete.diff
    # a rename lists both sides; the source keeps its private path default
    assert _vis(move) == {PERMIT: "private", moved: "normal"}
    assert _vis(binary) == {"Raw/photo.png": "normal", "Raw/latin1.md": "normal"}
    assert binary.diff is not None and "Binary" in binary.diff


def test_delta_a_note_moved_into_a_private_folder_is_private_at_its_old_path(tmp_path: Path) -> None:
    """At the move, and in the commits before it, also when it moved twice."""
    vault = build_privacy_vault(tmp_path)
    first, second = "knowledge-base/topics/salary.md", "knowledge-base/topics/salary-talk.md"
    (vault / first).write_text("# Salary\n" + "CANARY-MOVED\n" * 5, encoding="utf-8")
    _commit(vault, "add")
    git(vault, "mv", first, second)
    _commit(vault, "rename")
    git(vault, "mv", second, "knowledge-base/personal/salary-talk.md")
    (vault / PRIYA).write_text((vault / PRIYA).read_text(encoding="utf-8") + "more\n", encoding="utf-8")
    _commit(vault, "move")

    for commit in delta(vault, "owner", "HEAD~3", with_diff=False):
        assert all(label.visibility == "private" for path, label in commit.paths if path != PRIYA)
    (move,) = delta(vault, "elsewhere", "2h", with_diff=True)[:1]
    assert [path for path, _ in move.paths] == [PRIYA]
    assert "CANARY-MOVED" not in json.dumps([c.to_json() for c in delta(vault, "elsewhere", "2h", with_diff=True)])


def test_delta_file_now_private_is_private(tmp_path: Path) -> None:
    """A path whose current label is private stays private even if it was normal at the commit."""
    vault = build_privacy_vault(tmp_path)
    clear_frontmatter_cache()
    text = (vault / PRIYA).read_text(encoding="utf-8").replace("type: person\n", "type: person\nvisibility: private\n")
    (vault / PRIYA).write_text(text, encoding="utf-8")  # uncommitted
    (normal,) = delta(vault, "owner", "HEAD~1", with_diff=False)
    assert _vis(normal) == {PRIYA: "private"}


def test_diff_is_limited_to_the_given_paths(vault: Path) -> None:
    head = git_io.log_commits(vault, since_sha=git_io.resolve_commit(vault, "HEAD~3"))
    mixed = next(c for c in head if c.subject == "private and normal")
    only_rollout = git_io.commit_diff(vault, mixed, [ROLLOUT])
    assert ROLLOUT in only_rollout and BILLING not in only_rollout
    assert BILLING in git_io.commit_diff(vault, mixed, [ROLLOUT, BILLING])
    assert git_io.commit_diff(vault, mixed, []) == ""


def test_blob_head_reads_only_the_head(tmp_path: Path) -> None:
    vault = build_privacy_vault(tmp_path)
    (vault / "big.md").write_text("x" * 200_000, encoding="utf-8")
    _commit(vault, "big")
    assert git_io.blob_head(vault, "HEAD", "big.md", 1000) == b"x" * 1000
    assert git_io.blob_head(vault, "HEAD", "no-such.md", 1000) is None
    assert git_io.blob_head(vault, "HEAD", PRIYA, 10**6) == (vault / PRIYA).read_bytes()


def test_blob_heads_answers_like_blob_head_over_one_process(tmp_path: Path) -> None:
    vault = build_privacy_vault(tmp_path)
    (vault / "big.md").write_text("x" * 200_000 + "TAIL", encoding="utf-8")
    _commit(vault, "big")
    with git_io.BlobHeads(vault) as heads:
        # the big blob's tail is drained, so the reads after it stay in step
        for rel, limit in (("big.md", 1000), ("no-such.md", 1000), (PRIYA, 10**6), ("big.md", 10**6), (SAM, 50)):
            assert heads.head("HEAD", rel, limit) == git_io.blob_head(vault, "HEAD", rel, limit), rel
        assert heads.head("HEAD~1", "big.md", 10) is None  # not there yet
        with pytest.raises(git_io.BlobUnreadable):  # a tree at that path: there, but not a file
            heads.head("HEAD", "knowledge-base/people", 10)
        assert heads.head("HEAD", PRIYA, 10**6) == (vault / PRIYA).read_bytes()  # still in step after it
        proc = heads._proc
    assert proc is not None and proc.poll() is not None  # closed with the block


def test_iter_delta_labels_only_the_commits_it_is_asked_for(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []
    real = delta_mod.commit_changes

    def counting(root: Path, commit: git_io.LogCommit) -> list[git_io.Change]:
        seen.append(commit.subject)
        return real(root, commit)

    monkeypatch.setattr(delta_mod, "commit_changes", counting)
    commits = delta_mod.iter_delta(vault, "owner", "HEAD~3", with_diff=False)
    first = next(commits)
    commits.close()  # type: ignore[attr-defined]
    assert first.subject == COMMITS[-1][0] and seen == [COMMITS[-1][0]]
    with pytest.raises(UsageError):  # a bad since is refused before the first commit, as delta() refuses it
        delta_mod.iter_delta(vault, "owner", "no-such-rev", with_diff=False)


def test_unreadable_blob_is_private(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object) -> bytes:
        raise git_io.BlobUnreadable("x")

    monkeypatch.setattr(git_io.BlobHeads, "head", boom)
    (normal, mixed, _private) = delta(vault, "owner", "HEAD~3", with_diff=False)
    assert _vis(normal) == {PRIYA: "private"}
    assert mixed.paths[1][1].visibility_source == "forced"


def test_shallow_clone_boundary_is_flagged(tmp_path: Path) -> None:
    vault = build_privacy_vault(tmp_path / "src")
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "--depth", "2", f"file://{vault}", str(clone))
    commits = delta(clone, "owner", "1w", with_diff=True)
    assert [c.subject for c in commits] == ["normal only", "private and normal"]
    top, boundary = commits
    assert _vis(top) == {PRIYA: "normal"} and not top.shallow_boundary
    # not a root that added every file: flagged, with no paths and no diff
    assert boundary.shallow_boundary and boundary.paths == [] and boundary.diff is None
    text = kb(clone, "delta", "--since", "1w").stdout
    assert "shallow clone boundary" in text


# ----- CLI -----------------------------------------------------------------------------


@pytest.mark.parametrize("reader", ["owner", "autonomous"])
def test_cli_delta_json_and_text(vault: Path, reader: str) -> None:
    result = kb(vault, "delta", "--since", "HEAD~3", "--json", reader=reader)
    assert result.exit_code == 0, result.output
    rows = json.loads(result.stdout)
    assert [r["subject"] for r in rows] == [s for s, _ in reversed(COMMITS)]
    private = rows[-1]
    assert {p["path"]: p["label"]["visibility"] for p in private["paths"]} == {PERMIT: "private", SAM: "private"}
    assert private["diff"] is None
    assert set(private) == {"sha", "subject", "author", "paths", "diff", "shallow_boundary", "date"}
    assert private["shallow_boundary"] is False

    text = kb(vault, "delta", "--since", "HEAD~3", reader=reader).stdout.splitlines()
    assert f"  [private] {SAM}" in text and f"  {PRIYA}" in text
    assert any(line.endswith(" private only") for line in text)

    with_diff = json.loads(kb(vault, "delta", "--since", "HEAD~3", "--diff", "--json", reader=reader).stdout)
    assert "+Update 1." in with_diff[-1]["diff"]


def test_cli_delta_agent(vault: Path) -> None:
    result = kb(vault, "delta", "--since", "HEAD~3", "--diff", reader=AGENT)
    assert (result.exit_code, result.stdout) == (0, "")
    as_json = kb(vault, "delta", "--since", "HEAD~3", "--json", reader=AGENT)
    assert json.loads(as_json.stdout) == []
    assert "CANARY" not in as_json.output


def test_cli_delta_bad_since(vault: Path) -> None:
    result = kb(vault, "delta", "--since", "no-such-rev")
    assert result.exit_code == 2


# ----- a reader who isn't the owner: no revision searches, no subjects that name hidden notes -----


def test_a_non_owner_since_cant_search_commit_messages(tmp_path: Path) -> None:
    """``HEAD^{/text}`` resolves only when some commit's message holds ``text``: answering it would tell a
    reader the subjects of commits it can't see. Every revision but a full ancestor sha is refused alike."""
    v = build_privacy_vault(tmp_path)
    with (v / SAM).open("a", encoding="utf-8") as fh:
        fh.write("\nOffer accepted.\n")
    _commit(v, "offer letter for ZORBLAX")
    with (v / PRIYA).open("a", encoding="utf-8") as fh:
        fh.write("\nA visible change.\n")
    _commit(v, "a visible change")
    head = git(v, "rev-parse", "HEAD").strip()
    for since in ("HEAD^{/ZORBLAX}", "HEAD^{/NOPE}", ":/ZORBLAX", ":/NOPE", "@{1}", "main", "HEAD~1", "HEAD",
                  head[:12], "0" * 40, head.upper()):  # fmt: skip
        with pytest.raises(UsageError) as found:
            delta(v, "elsewhere", since, with_diff=False)
        assert "ZORBLAX" not in str(found.value) or "ZORBLAX" in since
    unreachable = git(v, "commit-tree", "HEAD^{tree}", "-m", "off to the side").strip()
    with pytest.raises(UsageError):
        delta(v, "elsewhere", unreachable, with_diff=False)
    parent = git(v, "rev-parse", "HEAD~1").strip()
    assert [c.subject for c in delta(v, "elsewhere", parent, with_diff=False)] == ["a visible change"]
    assert [c.subject for c in delta(v, "owner", "HEAD~2", with_diff=False)] == [
        "a visible change",
        "offer letter for ZORBLAX",
    ]


def test_a_subject_naming_a_hidden_note_is_withheld_from_a_non_owner(tmp_path: Path) -> None:
    v = build_privacy_vault(tmp_path)
    with (v / PRIYA).open("a", encoding="utf-8") as fh:
        fh.write("\nMet about the reorg.\n")
    _commit(v, f"priya: met about {SAM[:-3]}'s offer")
    with (v / PRIYA).open("a", encoding="utf-8") as fh:
        fh.write("\nShipped the widget.\n")
    _commit(v, "priya shipped the widget")
    owner = delta(v, "owner", "HEAD~2", with_diff=False)
    assert [c.subject for c in owner] == ["priya shipped the widget", f"priya: met about {SAM[:-3]}'s offer"]
    subjects = [c.subject for c in delta(v, "elsewhere", "1d", with_diff=False)]
    assert subjects[:2] == ["priya shipped the widget", delta_mod.WITHHELD_SUBJECT]
    assert all("sam" not in s for s in subjects)


def test_an_inbox_commit_reads_edited_to_any_reader_but_a_full_one(tmp_path: Path) -> None:
    """A delegate-inbox subject names the proposal and the owner's decision; no agent learns either (#1039 H7)."""
    v = build_privacy_vault(tmp_path)
    with (v / PRIYA).open("a", encoding="utf-8") as fh:
        fh.write("\nAn agent's line the owner accepted.\n")
    _commit(v, "inbox: note edit to a note from delegate-a (01J0000000000000000000000A), accepted by the owner")
    parent = git(v, "rev-parse", "HEAD~1").strip()
    [mine] = delta(v, "owner", parent, with_diff=False)
    assert mine.subject.startswith("inbox: note edit")
    [theirs] = delta(v, "elsewhere", parent, with_diff=False)
    assert theirs.subject == delta_mod.INBOX_SUBJECT and [p for p, _ in theirs.paths] == [PRIYA]


def test_a_broken_hidden_name_scanner_withholds_every_subject(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise RuntimeError("no scanner")

    monkeypatch.setattr(delta_mod, "_hidden_scanner", boom)
    other = delta(vault, "elsewhere", "1d", with_diff=False)
    assert other and {c.subject for c in other} == {delta_mod.WITHHELD_SUBJECT}
    assert {c.subject for c in delta(vault, "owner", "1d", with_diff=False)} != {delta_mod.WITHHELD_SUBJECT}


def test_iter_delta_caps_the_commits_it_walks(vault: Path) -> None:
    walk = delta_mod.iter_delta(vault, "owner", "1d", with_diff=False, max_commits=2)
    try:
        assert walk.capped and len(list(walk)) == 2
    finally:
        walk.close()
    whole = delta_mod.iter_delta(vault, "owner", "1d", with_diff=False, max_commits=50)
    assert not whole.capped and len(list(whole)) == len(COMMITS) + 1
