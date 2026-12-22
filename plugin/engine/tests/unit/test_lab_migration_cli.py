"""``scoutctl lab migration status|sources|finish`` and ``lab propose --migration`` (Lab plan 4, Task 2)."""

from __future__ import annotations

import datetime as dt
import json
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout import cli
from scout.lab import migration, ops, paths

NOW = dt.datetime(2026, 11, 29, 9, 30, tzinfo=dt.UTC)
QUEUE = "knowledge-base/research-queue"
NORMAL_ITEM = f"{QUEUE}/2026-04-02-summary-drift.md"
PRIVATE_ITEM = f"{QUEUE}/2026-04-04-hidden-thing.md"
DRIFT = "knowledge-base/topics/ml/drift.md"
PROBES = "knowledge-base/topics/ml/probes.md"
SECRET = "knowledge-base/topics/ml/secret.md"


def _git(vault: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=vault, check=True, capture_output=True)


def _write(vault: Path, rel: str, text: str) -> None:
    path = vault / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git vault with an open, a private in-progress and a done queue item, research topic notes (one
    private, two index pages) and ``lab.max_open_proposals`` at 5. Not migrated yet."""
    root = tmp_path / "vault"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.name", "alex")
    _git(root, "config", "user.email", "alex@example.com")
    _git(root, "config", "commit.gpgsign", "false")
    _write(root, NORMAL_ITEM, '---\ntitle: "Summary drift"\nstatus: open\n---\nBody.\n')
    _write(root, PRIVATE_ITEM, '---\ntitle: "Hidden thing"\nstatus: in-progress\nvisibility: private\n---\nBody.\n')
    _write(root, f"{QUEUE}/2026-04-03-cache-warmup.md", '---\ntitle: "Cache warmup"\nstatus: done\n---\nBody.\n')
    _write(root, DRIFT, "# Drift\n")
    _write(root, PROBES, "# Probes\n")
    _write(root, SECRET, "---\nvisibility: private\n---\n# Secret\n")
    _write(root, "knowledge-base/topics/ml/ml.md", "# ML\n")
    _write(root, "knowledge-base/topics/topics.md", "# Topics\n")
    _git(root, "add", "-A", "--", "knowledge-base")
    _git(root, "commit", "-q", "-m", "research [01:11]: notes")
    _write(root, "scout-config.yaml", "lab:\n  max_open_proposals: 5\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(root))
    monkeypatch.delenv("SCOUT_READER", raising=False)
    monkeypatch.delenv("SCOUT_MODE", raising=False)
    return root


def _run(*args: str) -> object:
    """One invocation on a fresh runner (a new process, as far as the engine can tell)."""
    return CliRunner().invoke(cli.app, ["lab", *args])


def _main(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    """Run through ``cli.main`` (which maps ``LabError`` to exit 2); returns (code, stdout, stderr)."""
    monkeypatch.setattr("sys.argv", ["scoutctl", "lab", *args])
    code = 0
    try:
        cli.main()
    except SystemExit as exc:
        code = int(exc.code or 0)
    out = capsys.readouterr()
    return code, out.out, out.err


def _propose_args(slug: str, *extra: str) -> list[str]:
    return ["propose", "--slug", slug, "--title", slug.title(), "--question", f"What about {slug}?", "--open", "Why?",
            *extra]  # fmt: skip


def _ok(*args: str) -> str:
    result = _run(*args)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    return str(result.stdout).strip()  # type: ignore[attr-defined]


def _state(vault: Path) -> migration.MigrationState:
    state = migration.read_state(vault)
    assert state is not None
    return state


# --- status ----------------------------------------------------------------------------


def test_status_lines(vault: Path) -> None:
    assert _ok("migration", "status") == "not started"
    migration.migrate(vault, now=NOW)
    assert _ok("migration", "status") == "grouping pending: 0 of 8 proposals made"
    _ok(*_propose_args("drift-groups", "--migration"))
    assert _ok("migration", "status") == "grouping pending: 1 of 8 proposals made"
    _ok("migration", "finish")
    assert _ok("migration", "status") == "done"


def test_status_is_done_for_a_vault_with_nothing_to_move(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path))
    migration.migrate(tmp_path, now=NOW)
    assert _ok("migration", "status") == "done"


# --- sources ---------------------------------------------------------------------------


def test_sources_lists_open_items_and_research_notes(vault: Path) -> None:
    migration.migrate(vault, now=NOW)

    owner = json.loads(_ok("migration", "sources", "--json"))
    assert owner == {
        "schema_version": 1,
        "state": "grouping-pending",
        "queue_items": [
            {"path": NORMAL_ITEM, "title": "Summary drift", "status": "open", "visibility": "normal"},
            {"path": PRIVATE_ITEM, "title": "Hidden thing", "status": "in-progress", "visibility": "private"},
        ],
        "topic_notes": [
            {"path": DRIFT, "visibility": "normal"},
            {"path": PROBES, "visibility": "normal"},
            {"path": SECRET, "visibility": "private"},
        ],
        "topic_notes_omitted": 0,
        "already_in_threads": [],
    }

    elsewhere = _ok("migration", "sources", "--json", "--reader", "elsewhere")
    doc = json.loads(elsewhere)
    assert [i["path"] for i in doc["queue_items"]] == [NORMAL_ITEM]
    assert doc["topic_notes"] == [{"path": DRIFT, "visibility": "normal"}, {"path": PROBES, "visibility": "normal"}]
    assert "hidden" not in elsewhere.lower() and "secret" not in elsewhere.lower()


def test_sources_leave_out_index_pages(vault: Path) -> None:
    migration.migrate(vault, now=NOW)
    doc = migration.sources(vault, None, full=True)
    listed = [n["path"] for n in doc["topic_notes"]] + doc["already_in_threads"]
    assert "knowledge-base/topics/topics.md" not in listed
    assert "knowledge-base/topics/ml/ml.md" not in listed


def test_a_queue_index_page_is_not_an_open_item(vault: Path) -> None:
    _write(vault, f"{QUEUE}/research-queue.md", "# Research queue\n")  # no status: it would read as open
    migration.migrate(vault, now=NOW)
    assert [i["path"] for i in migration.sources(vault, None, full=True)["queue_items"]] == [NORMAL_ITEM, PRIVATE_ITEM]
    assert "research-queue]]" not in paths.index_path(vault).read_text(encoding="utf-8")


def test_sources_state_before_the_migration(vault: Path) -> None:
    assert migration.sources(vault, None, full=True)["state"] == "not-started"


def test_sources_leaves_out_notes_already_in_a_thread(vault: Path) -> None:
    ops.propose(vault, "early", "Early", "Is drift real?", ["Why?"], [("drift", "seen before"), ("ml/probes", "too")])
    migration.migrate(vault, now=NOW)

    doc = json.loads(_ok("migration", "sources", "--json"))
    assert [n["path"] for n in doc["topic_notes"]] == [SECRET]
    assert doc["already_in_threads"] == [DRIFT, PROBES]
    assert paths.front_page(vault, "early").is_file()


def test_already_in_threads_matches_stems_whatever_their_case(vault: Path) -> None:
    ops.propose(vault, "early", "Early", "Is drift real?", ["Why?"], [("Drift", "seen"), ("ml/PROBES.MD", "too")])
    migration.migrate(vault, now=NOW)
    doc = migration.sources(vault, None, full=True)
    assert doc["already_in_threads"] == [DRIFT, PROBES]
    assert [n["path"] for n in doc["topic_notes"]] == [SECRET]


def test_a_hidden_thread_does_not_show_through_already_in_threads(vault: Path) -> None:
    ops.propose(vault, "early", "Early", "Is drift real?", ["Why?"], [("drift", "seen")], visibility="private")
    migration.migrate(vault, now=NOW)

    owner = json.loads(_ok("migration", "sources", "--json"))
    assert owner["already_in_threads"] == [DRIFT]
    elsewhere = json.loads(_ok("migration", "sources", "--json", "--reader", "elsewhere"))
    assert elsewhere["already_in_threads"] == []
    assert [n["path"] for n in elsewhere["topic_notes"]] == [DRIFT, PROBES]


def test_sources_hides_a_private_note_already_in_a_thread_from_a_reader_who_isnt_full(vault: Path) -> None:
    ops.propose(vault, "early", "Early", "Is it secret?", ["Why?"], [("secret", "seen")], visibility="private")
    migration.migrate(vault, now=NOW)
    doc = json.loads(_ok("migration", "sources", "--json", "--reader", "elsewhere"))
    assert doc["already_in_threads"] == []


# --- propose --migration -----------------------------------------------------------------


def test_migration_proposals_bypass_the_open_cap_up_to_8(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    migration.migrate(vault, now=NOW)
    slugs = [f"group-{n}" for n in range(1, 9)]
    for slug in slugs:
        assert _ok(*_propose_args(slug, "--migration")) == f"ok {slug} propose"

    code, _out, err = _main(monkeypatch, capsys, *_propose_args("group-9", "--migration"))

    assert code == 2
    assert err.strip() == "the migration batch is full (8 proposals)"
    assert not paths.thread_dir(vault, "group-9").exists()
    assert _state(vault).proposals == slugs
    assert _state(vault).state == "grouping-pending"


def test_plain_propose_still_hits_the_cap(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    migration.migrate(vault, now=NOW)
    for n in range(1, 6):
        _ok(*_propose_args(f"plain-{n}"))

    code, _out, err = _main(monkeypatch, capsys, *_propose_args("plain-6"))

    assert code == 2
    assert err.strip() == "5 open proposals already (limit 5); the owner must decide some first"
    assert _state(vault).proposals == []
    # The open-proposal cap doesn't apply to the migration batch ...
    assert _ok(*_propose_args("group-1", "--migration")) == "ok group-1 propose"
    # ... but a migration proposal is still an open proposal, so plain ones stay refused.
    code, _out, err = _main(monkeypatch, capsys, *_propose_args("plain-6"))
    assert code == 2
    assert err.strip() == "6 open proposals already (limit 5); the owner must decide some first"


def test_migration_propose_is_refused_before_the_migration(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _out, err = _main(monkeypatch, capsys, *_propose_args("group-1", "--migration"))
    assert code == 2
    assert err.strip() == "the lab migration has not started"
    assert not paths.thread_dir(vault, "group-1").exists()


def test_migration_propose_is_refused_after_finish(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    migration.migrate(vault, now=NOW)
    _ok(*_propose_args("group-1", "--migration"))
    _ok(*_propose_args("group-2", "--migration"))

    assert _ok("migration", "finish") == "ok lab migration finished (2 proposals)"
    state = _state(vault)
    assert state.state == "done"
    assert state.finished is not None
    assert state.proposals == ["group-1", "group-2"]

    code, _out, err = _main(monkeypatch, capsys, *_propose_args("group-3", "--migration"))
    assert code == 2
    assert err.strip() == "the lab migration is finished"
    assert not paths.thread_dir(vault, "group-3").exists()

    code, _out, err = _main(monkeypatch, capsys, "migration", "finish")
    assert code == 2
    assert err.strip() == "the lab migration is not pending"
    assert _state(vault) == state


def test_finish_before_the_migration_is_not_pending(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _out, err = _main(monkeypatch, capsys, "migration", "finish")
    assert code == 2
    assert err.strip() == "the lab migration is not pending"
    assert migration.read_state(vault) is None


def test_resume_after_a_cut_short_run(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    migration.migrate(vault, now=NOW)
    for n in range(1, 4):
        _ok(*_propose_args(f"group-{n}", "--migration"))

    code, _out, err = _main(monkeypatch, capsys, *_propose_args("group-2", "--migration"))
    assert code == 2
    assert err.strip() == "thread 'group-2' already exists"
    assert _state(vault).proposals == ["group-1", "group-2", "group-3"]

    for n in range(4, 9):  # a later run: each call is a new process
        _ok(*_propose_args(f"group-{n}", "--migration"))

    code, _out, err = _main(monkeypatch, capsys, *_propose_args("group-9", "--migration"))
    assert code == 2
    assert err.strip() == "the migration batch is full (8 proposals)"
    assert _state(vault).proposals == [f"group-{n}" for n in range(1, 9)]


def test_private_evidence_needs_a_private_proposal(
    vault: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    migration.migrate(vault, now=NOW)
    refusal = "a proposal built from private material must be --visibility private"

    for target in (
        "secret",
        "2026-04-04-hidden-thing",
        "knowledge-base/topics/ml/secret",
        "Secret",
        "secret.MD",
        "2026-04-04-Hidden-Thing.md",
    ):
        code, _out, err = _main(
            monkeypatch, capsys, *_propose_args("group-1", "--migration", "--evidence", f"{target}=why")
        )
        assert code == 2
        assert err.strip() == refusal
        assert not paths.thread_dir(vault, "group-1").exists()
    assert _state(vault).proposals == []

    private = _propose_args("group-1", "--migration", "--evidence", "secret=why", "--visibility", "private")
    _ok(*private)
    queue_stem = Path(NORMAL_ITEM).stem
    normal = _propose_args("group-2", "--migration", "--evidence", "drift=why", "--evidence", f"{queue_stem}=why")
    _ok(*normal)
    assert _state(vault).proposals == ["group-1", "group-2"]
    front = paths.front_page(vault, "group-1").read_text(encoding="utf-8")
    assert ops.guard_headings("group-1", front).visibility == "private"


def test_a_failed_thread_write_leaves_the_marker_and_the_folder_as_they_were(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    migration.migrate(vault, now=NOW)
    ops.propose(vault, "group-1", "Group 1", "Q?", ["Why?"], [], migration=True)
    marker = (vault / migration.MARKER).read_bytes()

    def boom(_steps: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(ops, "_write_files", boom)
    with pytest.raises(OSError, match="disk full"):
        ops.propose(vault, "group-2", "Group 2", "Q?", ["Why?"], [], migration=True)

    assert (vault / migration.MARKER).read_bytes() == marker
    assert _state(vault).proposals == ["group-1"]
    assert not paths.thread_dir(vault, "group-2").exists()


def test_finish_says_one_proposal_in_the_singular(vault: Path) -> None:
    migration.migrate(vault, now=NOW)
    _ok(*_propose_args("group-1", "--migration"))

    assert _ok("migration", "finish") == "ok lab migration finished (1 proposal)"


def test_finish_with_no_proposals_says_zero_proposals(vault: Path) -> None:
    migration.migrate(vault, now=NOW)

    assert _ok("migration", "finish") == "ok lab migration finished (0 proposals)"
