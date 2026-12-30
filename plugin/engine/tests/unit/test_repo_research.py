"""``repo_research.pull``: research notes an agent commits to the hosted copy come home, and nothing else.

Same harness as ``test_repo_sync``: a fake host over a local bare repository and the anonymised privacy fixture
vault, so git runs for real. The vault's allowlist covers ``knowledge-base/**``, the research folder included.
"""

# ruff: noqa: F811  (every test takes the vault and host fixtures imported below)

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout import delegate_apply as da
from scout import repo_sync as rs
from scout.cli import app
from scout.health import research_pull_findings
from scout.kb import agent_git
from scout.repo_research import FOLDER, SUBJECT, due, load, mark_started, pull, record
from scout.research_review import reject, waiting_paths

from .privacy_vault_helpers import git, git_env
from .test_repo_sync import PERSONAL, _bare_git, _commit, _commit_on_mirror, mirror_history_paths
from .test_repo_sync import host as host  # noqa: F401  (fixture)
from .test_repo_sync import vault as vault  # noqa: F401  (fixture)
from .test_repo_sync_only import _linked
from .test_research_review import accept, commit, killed


def note(**fm: str) -> str:
    fields = {
        "title": "A sample question",
        "type": "agent-research",
        "source": "delegate:agnes",
        "visibility": "private",
        "agent_name": "Research helper",
        "agnes_run": "https://agnes.example.com/runs/1",
        "note_id": "0123456789abcdef0123456789abcdef",
        "created_at": "2026-12-15T10:00:00Z",
        **fm,
    }
    head = "".join(f"{key}: {value}\n" for key, value in fields.items())
    return f"---\n{head}---\n# A sample question\n\nAn agent wrote this; nobody has checked it.\n"


def NAME(c: str) -> str:
    return f"{FOLDER}2026-12-15-{c * 32}.md"


def _raise(*_a: Any, **_k: Any) -> None:
    raise RuntimeError("stopped here")


@pytest.fixture
def pulling(vault: Path, host: Any, tmp_path: Path) -> SimpleNamespace:
    _linked(vault, host, "knowledge-base/**")
    return SimpleNamespace(vault=vault, host=host, mirror=(tmp_path, host))


def _head(v: Path) -> str:
    return git(v, "rev-parse", "HEAD")


def test_a_research_commit_comes_home_and_nothing_goes_up(pulling: SimpleNamespace) -> None:
    tip = _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    _commit(pulling.vault, "knowledge-base/topics/mine.md", "Mine.\n", "a local note")
    result = pull(pulling.vault, pulling.host)
    assert (pulling.vault / NAME("a")).read_text() == note() and len(result.pulled) == 1
    assert _bare_git(pulling.host.bare, "rev-parse", "main").strip() == tip
    assert git(pulling.vault, "log", "-1", "--format=%s").strip() == SUBJECT


def test_a_fetch_that_stalls_gives_up(pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, str]] = []
    fetch = rs.fetch_remote

    def watching(vault: Path, host: Any, clone_url: str) -> str:
        seen.append(host.git_env())
        return fetch(vault, host, clone_url)

    monkeypatch.setattr(rs, "fetch_remote", watching)
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    assert len(pull(pulling.vault, pulling.host).pulled) == 1
    env = seen[0]
    config = {env[f"GIT_CONFIG_KEY_{i}"]: env[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(env["GIT_CONFIG_COUNT"]))}
    assert config["http.lowSpeedLimit"] == "1000" and config["http.lowSpeedTime"] == "60"
    assert all(env[k] == v for k, v in pulling.host.git_env().items() if k != "GIT_CONFIG_COUNT")


def _commit_paths_on_mirror(ns: SimpleNamespace, files: dict[str, str], subject: str) -> None:
    """One commit adding ``files`` by path alone, whatever the file system does with case or odd names."""
    tmp, host = ns.mirror
    work = tmp / "agnes-plumbing"
    subprocess.run(["git", "clone", "-q", str(host.bare), str(work)], check=True, env=git_env())
    for rel, text in files.items():
        sha = subprocess.run(
            ["git", "hash-object", "-w", "--stdin"], cwd=work, input=text, capture_output=True, text=True, check=True
        ).stdout.strip()
        git(work, "update-index", "--add", "--cacheinfo", f"100644,{sha},{rel}")
    git(work, "-c", "commit.gpgsign=false", "commit", "-q", "-m", subject)
    git(work, "push", "-q", "origin", "HEAD:main")


@pytest.mark.parametrize(
    "rel",
    [
        f"Knowledge-Base/From-Agents/agnes/2026-12-15-{'a' * 32}.md",
        f"knowledge-base/from-agents/Agnes/2026-12-15-{'a' * 32}.md",
        f"{FOLDER}\u0662\u0660\u0662\u0666-12-15-{'a' * 32}.md",
    ],
)
def test_a_path_only_like_the_folder_stops_the_pull(pulling: SimpleNamespace, rel: str) -> None:
    _commit_paths_on_mirror(pulling, {rel: note()}, SUBJECT)
    head = _head(pulling.vault)
    result = pull(pulling.vault, pulling.host)
    assert result.stopped == "not_a_research_path" and result.pulled == [] and _head(pulling.vault) == head


def test_a_merge_commit_stops_the_pull(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    work = pulling.mirror[0] / "agnes-side"
    git(work, "checkout", "-q", "-b", "side")
    (work / NAME("b")).write_text(note(), encoding="utf-8")
    git(work, "add", "-A")
    git(work, "-c", "commit.gpgsign=false", "commit", "-q", "-m", SUBJECT)
    git(work, "checkout", "-q", "main")
    git(work, "-c", "commit.gpgsign=false", "merge", "-q", "--no-ff", "-m", SUBJECT, "side")
    git(work, "push", "-q", "origin", "HEAD:main")
    result = pull(pulling.vault, pulling.host)
    assert result.stopped == "not_one_parent" and len(result.pulled) == 1
    assert not (pulling.vault / NAME("b")).exists()


def test_a_pull_brings_home_at_most_its_cap_and_the_next_goes_on(
    pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout import repo_research as rr

    monkeypatch.setattr(rr, "MAX_PER_PULL", 2)
    for c in "abc":
        _commit_on_mirror(*pulling.mirror, {NAME(c): note()}, SUBJECT)
    first = pull(pulling.vault, pulling.host)
    assert len(first.pulled) == 2 and first.waiting == 1 and first.stopped is None
    assert not (pulling.vault / NAME("c")).exists()
    second = pull(pulling.vault, pulling.host)
    assert len(second.pulled) == 1 and second.waiting == 0 and (pulling.vault / NAME("c")).exists()


def test_notes_come_home_as_agnes_whoever_the_hosted_copy_names(pulling: SimpleNamespace) -> None:
    tip = _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    assert _bare_git(pulling.host.bare, "log", "-1", "--format=%an %ae", tip).strip() == "Alex alex@example.com"
    pull(pulling.vault, pulling.host)
    who = git(pulling.vault, "log", "-1", "--format=%an|%ae|%cn|%ce").strip()
    assert who == "Agnes|noreply@agnes.invalid|Agnes|noreply@agnes.invalid"


@pytest.mark.parametrize("how", ["detached", "merging"])
def test_a_head_in_the_middle_of_something_makes_the_pull_wait(pulling: SimpleNamespace, how: str) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    head = _head(pulling.vault)
    if how == "detached":
        git(pulling.vault, "checkout", "-q", "--detach")
    else:
        (pulling.vault / ".git" / "MERGE_HEAD").write_text(head + "\n")
    result = pull(pulling.vault, pulling.host)
    assert result.skipped == "git_busy" and result.pulled == [] and _head(pulling.vault) == head
    assert pulling.host.lease is None and not (pulling.vault / NAME("a")).exists()


@pytest.mark.parametrize(
    ("edits", "subject"),
    [
        ({PERSONAL: "changed\n"}, SUBJECT),
        ({PERSONAL: None}, SUBJECT),
        ({"knowledge-base/topics/new.md": "x"}, SUBJECT),
        ({NAME("b"): note(), PERSONAL: "changed\n"}, SUBJECT),
        ({NAME("b"): note(visibility="normal")}, SUBJECT),
        ({NAME("b"): note(source="meeting")}, SUBJECT),
        ({NAME("b"): note(accepted_at="2026-12-15")}, SUBJECT),
        ({NAME("b"): note(promoted_from="delegate:agnes")}, SUBJECT),
        ({NAME("b"): "no frontmatter"}, SUBJECT),
        ({FOLDER + "sub/x.md": note()}, SUBJECT),
        ({NAME("b"): note()}, "Stop sharing in the vault's privacy policy"),
        ({NAME("b"): note() + "x" * 1_000_001}, SUBJECT),
    ],
)
def test_anything_else_stops_the_pull_and_leaves_the_vault_alone(
    pulling: SimpleNamespace, edits: dict[str, str | None], subject: str
) -> None:
    _commit_on_mirror(*pulling.mirror, edits, subject)
    _commit_on_mirror(*pulling.mirror, {NAME("c"): note()}, SUBJECT)
    head = _head(pulling.vault)
    result = pull(pulling.vault, pulling.host)
    assert result.stopped and result.waiting == 2 and result.pulled == []
    assert _head(pulling.vault) == head and not (pulling.vault / NAME("c")).exists()


def test_a_crash_after_the_replay_adds_nothing_twice(pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    with monkeypatch.context() as m, pytest.raises(RuntimeError):
        m.setattr(rs, "save_state", _raise)
        pull(pulling.vault, pulling.host)
    assert (pulling.vault / NAME("a")).exists()
    pull(pulling.vault, pulling.host)
    assert git(pulling.vault, "log", "--format=%s").splitlines().count(SUBJECT) == 1


def test_a_sync_during_the_replay_is_refused_and_the_pull_completes(
    pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    real = rs.replay_commits
    refused: list[str | None] = []

    def replay_commits(*a: Any, **k: Any) -> None:
        if not refused:
            refused.append(None)
            try:
                rs.sync(pulling.vault, pulling.host)
            except rs.RepoSyncError as e:
                refused[0] = e.code
        real(*a, **k)

    monkeypatch.setattr(rs, "replay_commits", replay_commits)
    result = pull(pulling.vault, pulling.host)
    assert refused == ["repository_lease_held"] and len(result.pulled) == 1 and result.waiting == 0
    assert pulling.host.lease is None and (pulling.vault / NAME("a")).exists()


def test_a_full_sync_after_a_pull_keeps_the_note_and_uploads_local_work(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    _commit(pulling.vault, "knowledge-base/topics/mine.md", "Mine.\n", "a local note")
    rs.sync(pulling.vault, pulling.host)
    assert NAME("a") in mirror_history_paths(pulling.host.bare)
    assert "knowledge-base/topics/mine.md" in mirror_history_paths(pulling.host.bare)
    assert pull(pulling.vault, pulling.host).pulled == []


def test_a_rejected_note_does_not_come_back(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    git(pulling.vault, "rm", "-q", NAME("a"))
    git(pulling.vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "inbox: x")
    assert pull(pulling.vault, pulling.host).pulled == [] and not (pulling.vault / NAME("a")).exists()


def test_a_decided_note_stays_decided_through_later_pulls_and_a_full_sync(
    pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(da, "_default_commit", commit)
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    _commit_on_mirror(*pulling.mirror, {NAME("b"): note(title="Another question")}, SUBJECT)
    assert len(pull(pulling.vault, pulling.host).pulled) == 2
    accepted = accept(pulling.vault, "a" * 32, confirm="a" * 32).path
    reject(pulling.vault, "b" * 32)
    _commit_on_mirror(*pulling.mirror, {NAME("c"): note()}, SUBJECT)
    assert len(pull(pulling.vault, pulling.host).pulled) == 1

    def here() -> list[str]:
        return sorted(p.relative_to(pulling.vault).as_posix() for p in (pulling.vault / FOLDER).iterdir())

    assert here() == sorted([accepted, NAME("c")])
    rs.sync(pulling.vault, pulling.host)
    assert here() == sorted([accepted, NAME("c")])
    tip = _bare_git(pulling.host.bare, "ls-tree", "-r", "--name-only", "main", "--", FOLDER).splitlines()
    assert sorted(tip) == here()
    assert "accepted_at:" in _bare_git(pulling.host.bare, "show", f"main:{accepted}")
    assert pull(pulling.vault, pulling.host).pulled == [] and here() == sorted([accepted, NAME("c")])


def test_the_pull_stops_at_the_first_commit_that_is_not_research(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    _commit_on_mirror(*pulling.mirror, {PERSONAL: "changed\n"}, SUBJECT)
    result = pull(pulling.vault, pulling.host)
    assert len(result.pulled) == 1 and result.stopped and result.waiting == 1
    assert (pulling.vault / NAME("a")).exists() and (pulling.vault / PERSONAL).read_text() != "changed\n"


def test_a_live_run_makes_the_pull_wait(pulling: SimpleNamespace) -> None:
    from scout.action_items import retitle

    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    with retitle.session_lock(pulling.vault):
        result = pull(pulling.vault, pulling.host)
    assert result.skipped == "busy" and result.pulled == [] and result.waiting == 1
    assert pulling.host.lease is None and not (pulling.vault / NAME("a")).exists()


def test_a_pull_during_an_accept_waits_and_loses_nothing(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    _commit_on_mirror(*pulling.mirror, {NAME("b"): note(title="Another question")}, SUBJECT)
    during = []

    def pulled_first(vault: Path, message: str, rels: list[str]) -> str:
        during.append(pull(vault, pulling.host))
        return commit(vault, message, rels)

    done = accept(pulling.vault, "a" * 32, confirm="a" * 32, commit=pulled_first)
    assert [r.skipped for r in during] == ["busy"] and during[0].pulled == []
    assert len(pull(pulling.vault, pulling.host).pulled) == 1
    assert (pulling.vault / done.path).exists() and (pulling.vault / NAME("b")).exists()
    assert not (pulling.vault / NAME("a")).exists()


@pytest.mark.parametrize("how", ["aside", "both", "deleted"])
def test_a_pull_puts_back_a_note_a_kill_left_under_a_hidden_name(pulling: SimpleNamespace, how: str) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    killed(pulling.vault, "both" if how == "both" else "aside", NAME("a"))
    if how == "deleted":
        git(pulling.vault, "rm", "-q", "--cached", NAME("a"))
        git(pulling.vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "a run's commit")
    pull(pulling.vault, pulling.host)
    assert os.listdir(pulling.vault / FOLDER) == [Path(NAME("a")).name] and waiting_paths(pulling.vault) == [NAME("a")]
    assert (pulling.vault / NAME("a")).read_text() == note() and (pulling.vault / NAME("a")).stat().st_nlink == 1
    status = git(pulling.vault, "status", "--porcelain", "-uall", "--", FOLDER)
    assert status == (f"?? {NAME('a')}\n" if how == "deleted" else "")


def test_a_pull_leaves_a_hidden_name_alone_while_a_run_is_live(pulling: SimpleNamespace) -> None:
    from scout.action_items import retitle

    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    aside = killed(pulling.vault, "aside", NAME("a"))
    with retitle.session_lock(pulling.vault):
        pull(pulling.vault, pulling.host)
    assert aside.exists() and not os.path.lexists(pulling.vault / NAME("a"))


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes anywhere")
def test_a_pull_goes_on_when_the_repair_can_not_take_the_lock(pulling: SimpleNamespace) -> None:
    logs = pulling.vault / ".scout-logs"
    logs.mkdir(exist_ok=True)
    logs.chmod(0o500)
    try:
        result = pull(pulling.vault, pulling.host)
    finally:
        logs.chmod(0o755)
    assert result.pulled == [] and result.stopped is None and result.skipped is None


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a chmod-000 folder anyway")
def test_a_pull_goes_on_when_the_notes_can_not_be_listed(pulling: SimpleNamespace) -> None:
    other = pulling.vault / "knowledge-base/from-agents/grok-personal"
    other.mkdir(parents=True)
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pull(pulling.vault, pulling.host)
    _commit_on_mirror(*pulling.mirror, {NAME("b"): note()}, SUBJECT)
    other.chmod(0)
    try:
        result = pull(pulling.vault, pulling.host)
    finally:
        other.chmod(0o755)
    assert len(result.pulled) == 1 and result.stopped is None and result.skipped is None
    assert (pulling.vault / NAME("b")).read_text() == note()


def test_a_held_lease_makes_the_pull_wait(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    pulling.host.lease = {"holder_ref": "agnes:run", "label": "a run in Agnes", "token": "theirs"}
    result = pull(pulling.vault, pulling.host)
    assert result.skipped == "lease_held" and result.pulled == [] and not (pulling.vault / NAME("a")).exists()


def test_an_allowlist_without_the_folder_stops_the_pull(vault: Path, host: Any, tmp_path: Path) -> None:
    _linked(vault, host, "knowledge-base/projects/**")
    _commit_on_mirror(tmp_path, host, {NAME("a"): note()}, SUBJECT)
    result = pull(vault, host)
    assert result.stopped == "folder_not_synced" and not (vault / NAME("a")).exists()


def test_an_uncommitted_edit_to_another_file_survives(pulling: SimpleNamespace) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    (pulling.vault / PERSONAL).write_text("a draft\n", encoding="utf-8")
    assert len(pull(pulling.vault, pulling.host).pulled) == 1
    assert (pulling.vault / PERSONAL).read_text() == "a draft\n" and (pulling.vault / NAME("a")).exists()


def test_a_git_that_cannot_be_hidden_stops_the_pull(pulling: SimpleNamespace, tmp_path: Path) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    attributes = pulling.vault / ".git/info/attributes"
    attributes.unlink(missing_ok=True)
    attributes.symlink_to(tmp_path / "elsewhere")
    result = pull(pulling.vault, pulling.host)
    assert result.stopped == "git_not_hidden" and not (pulling.vault / NAME("a")).exists()


def test_a_git_still_printing_notes_stops_the_pull(pulling: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    _commit_on_mirror(*pulling.mirror, {NAME("a"): note()}, SUBJECT)
    (pulling.vault / ".git/info/attributes").unlink(missing_ok=True)
    monkeypatch.setattr(agent_git, "ensure_hidden", lambda v: None)
    result = pull(pulling.vault, pulling.host)
    assert result.stopped == "git_not_hidden" and not (pulling.vault / NAME("a")).exists()


@pytest.mark.parametrize("kind", ["symlink", "executable"])
def test_a_symlink_or_executable_stops_the_pull(pulling: SimpleNamespace, kind: str) -> None:
    tmp, host = pulling.mirror
    work = tmp / "agnes-side"
    subprocess.run(["git", "clone", "-q", str(host.bare), str(work)], check=True, env=git_env())
    p = work / NAME("b")
    p.parent.mkdir(parents=True, exist_ok=True)
    if kind == "symlink":
        p.symlink_to("../../topics/elsewhere.md")
    else:
        p.write_text(note(), encoding="utf-8")
        p.chmod(0o755)
    git(work, "add", "-A")
    git(work, "-c", "commit.gpgsign=false", "commit", "-q", "-m", SUBJECT)
    git(work, "push", "-q", "origin", "HEAD:main")
    result = pull(pulling.vault, pulling.host)
    assert result.stopped and result.pulled == [] and not os.path.lexists(pulling.vault / NAME("b"))


# ----- the owner's switch, the tick and the doctor ---------------------------------------------

T = datetime(2026, 12, 15, 9, 0, tzinfo=UTC)
UNDO = "/knowledge-base/from-agents/agnes/** diff"


def cli(ns: SimpleNamespace, *args: str, env: dict[str, str] | None = None) -> Result:
    return CliRunner().invoke(app, list(args), env={"SCOUT_DATA_DIR": str(ns.vault), **(env or {})})


@pytest.fixture
def enabled(pulling: SimpleNamespace) -> SimpleNamespace:
    assert cli(pulling, "repo", "pull-research", "--enable").exit_code == 0
    record(pulling.vault, enabled_at=T)  # turned on at T
    return pulling


def _events(log_dir: Path) -> list[dict[str, Any]]:
    return [json.loads(x) for f in log_dir.glob("schedule-events-*.jsonl") for x in f.read_text().splitlines()]


def test_it_is_off_until_the_owner_turns_it_on(pulling: SimpleNamespace) -> None:
    assert not due(pulling.vault)
    assert cli(pulling, "repo", "pull-research", "--enable", env={"SCOUT_MODE": "research"}).exit_code != 0
    assert cli(pulling, "repo", "pull-research", "--enable").exit_code == 0 and due(pulling.vault)


def test_due_waits_fifteen_minutes_and_keeps_clear_of_a_slot(enabled: SimpleNamespace) -> None:
    mark_started(enabled.vault, now=T)
    assert not due(enabled.vault, now=T + timedelta(minutes=14)) and due(enabled.vault, now=T + timedelta(minutes=15))
    later = T + timedelta(minutes=20)
    assert not due(enabled.vault, now=later, slot_times=[later + timedelta(minutes=5)])


def test_the_doctor_speaks_after_a_day_unreachable_and_at_once_when_stopped(enabled: SimpleNamespace) -> None:
    record(enabled.vault, last_ok=T, last_error="unreachable")
    assert research_pull_findings(enabled.vault, now=T + timedelta(hours=23)) == []
    assert research_pull_findings(enabled.vault, now=T + timedelta(hours=25))[0].id == "research_pull.unreachable"
    record(enabled.vault, stopped="foreign_commit", waiting=3)
    finding = research_pull_findings(enabled.vault, now=T)[0]
    assert finding.id == "research_pull.stopped" and "scoutctl repo sync" in finding.fix


def test_enable_names_the_sync_only_step_and_never_widens_the_list(vault: Path, host: Any) -> None:
    _linked(vault, host, "knowledge-base/projects/**")
    ns = SimpleNamespace(vault=vault)
    r = cli(ns, "repo", "pull-research", "--enable")
    assert r.exit_code == 2 and "scoutctl repo sync-only --accept" in r.output and f"{FOLDER}**" in r.output
    assert rs.load_state(vault).sync_only == ["knowledge-base/projects/**"] and not load(vault)["enabled"]


def test_the_tick_pulls_as_the_owner_never_in_a_run_and_never_raises(
    enabled: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.scripts import schedule_tick as st

    v, log_dir = enabled.vault, enabled.vault / ".scout-logs"
    monkeypatch.setattr(st, "_load_or_default", lambda w: {})
    started: list[Path] = []
    now = datetime.now(UTC)
    monkeypatch.setattr(st, "_run_busy", lambda *a: True)
    st._pull_research(vault=v, log_dir=log_dir, now=now, spawn=lambda w, logs: started.append(w) or 1)
    monkeypatch.setattr(st, "_run_busy", lambda *a: False)
    monkeypatch.setenv("SCOUT_MODE", "morning-briefing")
    st._pull_research(vault=v, log_dir=log_dir, now=now, spawn=lambda w, logs: started.append(w) or 1)
    assert started == []  # a run in progress starts nothing
    monkeypatch.delenv("SCOUT_MODE")
    st._pull_research(vault=v, log_dir=log_dir, now=now, spawn=lambda w, logs: started.append(w) or 1)
    assert started == [v] and not due(v, now=now)

    seen: dict[str, Any] = {}

    class FakePopen:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            seen["argv"], seen["env"], seen["cwd"] = argv, kw["env"], kw["cwd"]
            self.pid = 7

    monkeypatch.setenv("SCOUT_MODE", "briefing")
    monkeypatch.setenv("SCOUT_READER", "autonomous")
    monkeypatch.setattr(st.subprocess, "Popen", FakePopen)
    assert st._spawn_research_pull(v, log_dir) == 7
    assert "SCOUT_MODE" not in seen["env"] and "SCOUT_READER" not in seen["env"]
    assert seen["env"]["SCOUT_DATA_DIR"] == str(v) and seen["cwd"] == str(Path.home())
    assert list(seen["argv"])[-2:] == ["repo", "pull-research"]
    monkeypatch.delenv("SCOUT_MODE")
    monkeypatch.delenv("SCOUT_READER")

    def broken(w: Path, logs: Path) -> int:
        raise OSError("no such program")

    record(v, last_started=None)
    st._pull_research(vault=v, log_dir=log_dir, now=now, spawn=broken)
    assert any(e["kind"] == "research_pull.spawn_failed" for e in _events(log_dir))


def test_the_tick_hides_notes_in_history_with_pulling_off(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.scripts import schedule_tick as st

    _commit(vault, NAME("a"), note(), "inbox: research note from Agnes")
    (vault / ".git/info/attributes").unlink(missing_ok=True)
    assert agent_git.in_history(vault) and not agent_git.is_hidden(vault) and not load(vault)["enabled"]
    finding = research_pull_findings(vault)[0]
    assert finding.id == "research_pull.git_not_hidden" and "scoutctl repo pull-research" in finding.fix
    started: list[Path] = []
    st._pull_research(vault=vault, log_dir=vault / ".scout-logs", now=datetime.now(UTC),
                      spawn=lambda w, logs: started.append(w) or 1)  # fmt: skip
    assert agent_git.is_hidden(vault) and started == [] and research_pull_findings(vault) == []


def test_an_undone_attribute_reaches_last_error_and_the_doctor(
    enabled: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit_on_mirror(*enabled.mirror, {NAME("a"): note()}, SUBJECT)
    attributes = enabled.vault / ".git/info/attributes"
    attributes.write_text(f"{agent_git.PATTERN}\n{UNDO}\n", encoding="utf-8")
    monkeypatch.setattr(rs, "AgnesHost", lambda url, token: enabled.host)
    monkeypatch.setattr(rs, "load_token", lambda v: "t")
    r = cli(enabled, "repo", "pull-research", "--json")
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["stopped"] == "git_not_hidden" and not (enabled.vault / NAME("a")).exists()
    state = load(enabled.vault)
    assert state["last_error"].startswith("attributes_undone: ") and "remove the line in" in state["last_error"]
    finding = next(f for f in research_pull_findings(enabled.vault) if f.id == "research_pull.stopped")
    assert "remove the line in" in finding.fix and "scoutctl repo sync" in finding.fix


def _unreachable(vault: Path, *, at: datetime) -> list[str]:
    return [f.id for f in research_pull_findings(vault, now=at) if f.id == "research_pull.unreachable"]


def test_a_tick_whose_spawn_fails_reaches_the_doctor_after_a_day(
    enabled: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.scripts import schedule_tick as st

    monkeypatch.setattr(st, "_load_or_default", lambda w: {})
    monkeypatch.setattr(st, "_run_busy", lambda *a: False)

    def broken(w: Path, logs: Path) -> int:
        raise OSError("no such program")

    st._pull_research(vault=enabled.vault, log_dir=enabled.vault / ".scout-logs", now=T, spawn=broken)
    assert load(enabled.vault)["last_error"] == "spawn_failed: OSError"
    assert _unreachable(enabled.vault, at=T + timedelta(hours=23)) == []
    assert _unreachable(enabled.vault, at=T + timedelta(hours=25)) == ["research_pull.unreachable"]


def test_a_pull_that_died_before_recording_reaches_the_doctor_after_a_day(enabled: SimpleNamespace) -> None:
    mark_started(enabled.vault, now=T)
    assert load(enabled.vault)["last_error"] is None
    assert _unreachable(enabled.vault, at=T + timedelta(hours=25)) == ["research_pull.unreachable"]


def test_any_error_a_pull_raises_is_recorded_and_reaches_the_doctor(
    enabled: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout import repo_research as rr

    def bad(*a: Any, **k: Any) -> None:
        raise ValueError("unexpected")

    monkeypatch.setattr(rr, "pull", bad)
    with pytest.raises(ValueError):
        rr.run(enabled.vault, enabled.host, env={})
    assert load(enabled.vault)["last_error"] == "ValueError"
    finding = research_pull_findings(enabled.vault, now=T + timedelta(hours=25))[0]
    assert finding.id == "research_pull.unreachable" and "ValueError" in finding.summary


def test_a_running_pull_keeps_another_from_starting_or_recording(enabled: SimpleNamespace) -> None:
    from scout import repo_research as rr

    _commit_on_mirror(*enabled.mirror, {NAME("a"): note()}, SUBJECT)
    before = load(enabled.vault)
    with rr._locked(enabled.vault, rr.PULL_LOCK_REL, wait=False) as held:
        assert held and not due(enabled.vault)
        assert rr.run(enabled.vault, enabled.host, env={}).skipped == "running"
    assert load(enabled.vault) == before and not (enabled.vault / NAME("a")).exists()
    assert due(enabled.vault)


def test_pulls_that_only_wait_reach_the_doctor_after_a_day(enabled: SimpleNamespace) -> None:
    from scout import repo_research as rr
    from scout.action_items import retitle

    _commit_on_mirror(*enabled.mirror, {NAME("a"): note()}, SUBJECT)
    for _ in range(2):
        with retitle.session_lock(enabled.vault):
            assert rr.run(enabled.vault, enabled.host, env={}).skipped == "busy"
    state = load(enabled.vault)
    assert state["skipped"] == "busy" and state["last_ok"] is None
    since = datetime.fromisoformat(state["skipped_since"])
    finding = research_pull_findings(enabled.vault, now=since + timedelta(hours=25))[0]
    assert finding.id == "research_pull.unreachable" and "a run or another command held the vault" in finding.summary
    rr.run(enabled.vault, enabled.host, env={})
    state = load(enabled.vault)
    assert state["skipped"] is None and state["skipped_since"] is None and state["last_ok"] is not None


def test_an_error_after_a_stop_is_what_the_doctor_reports(
    enabled: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout import repo_research as rr

    record(enabled.vault, stopped="not_a_research_path", stopped_at=T, waiting=1, last_ok=T)

    def unreachable(*a: Any, **k: Any) -> None:
        raise rs.RepoSyncError("unreachable", "Agnes didn't answer")

    monkeypatch.setattr(rr, "pull", unreachable)
    with pytest.raises(rs.RepoSyncError):
        rr.run(enabled.vault, enabled.host, env={})
    ids = [f.id for f in research_pull_findings(enabled.vault, now=T + timedelta(hours=25))]
    assert ids == ["research_pull.unreachable"]


def test_a_replay_refusal_keeps_its_message_for_the_doctor(
    enabled: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout import repo_research as rr

    def dirty(*a: Any, **k: Any) -> None:
        raise rs.RepoSyncError("replay_dirty", "refused: uncommitted changes here touch files Agnes changed")

    _commit_on_mirror(*enabled.mirror, {NAME("a"): note()}, SUBJECT)
    monkeypatch.setattr(rs, "replay_commits", dirty)
    result = rr.run(enabled.vault, enabled.host, env={})
    assert result.stopped == "replay_dirty" and result.refusal and "uncommitted" in result.refusal
    finding = next(f for f in research_pull_findings(enabled.vault) if f.id == "research_pull.stopped")
    assert "bringing a research note home failed" in finding.summary
    assert finding.fix.startswith("Uncommitted changes here")
