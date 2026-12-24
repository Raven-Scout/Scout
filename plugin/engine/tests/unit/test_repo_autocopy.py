"""``repo_autocopy``: the linked vault goes up to Agnes on the tick, sends only, and says how old the copy is.

Same harness as ``test_repo_sync``: a fake host over a local bare repository and the anonymised privacy fixture
vault, so git runs for real.
"""

# ruff: noqa: F811  (every test takes the vault and host fixtures imported below)

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout import repo_autocopy as rac
from scout import repo_lease as rl
from scout import repo_research as rr
from scout import repo_sync as rs
from scout.cli import app
from scout.health import auto_copy_findings
from scout.scripts import schedule_tick as st

from .privacy_vault_helpers import git
from .test_repo_research import NAME, note
from .test_repo_sync import TRADING, _bare_git, _commit, _commit_on_mirror, _link, mirror_history_paths
from .test_repo_sync import host as host  # noqa: F401  (fixture)
from .test_repo_sync import vault as vault  # noqa: F401  (fixture)

MINE = "knowledge-base/topics/mine.md"


@pytest.fixture
def linked(vault: Path, host: Any) -> Path:
    _link(vault, host)
    rac.enable(vault)
    git(vault, "add", "-A")  # link and enable add lines to .gitignore
    git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "--no-verify", "-m", "ignore the state files")
    return vault


def cli(vault: Path, *args: str, **env: str) -> Result:
    return CliRunner().invoke(app, ["repo", *args], env={"SCOUT_DATA_DIR": str(vault), **env})


def _head(vault: Path) -> str:
    return git(vault, "rev-parse", "HEAD")


def _tip(host: Any) -> str:
    return _bare_git(host.bare, "rev-parse", "main").strip()


def _fresh(host: Any) -> bool:
    """Agnes was last told that its tip holds everything written up to the start of that sync."""
    head, age = host.synced[-1]
    return head == _tip(host) and age < 60


def test_it_is_off_until_the_owner_turns_it_on(vault: Path, host: Any) -> None:
    assert cli(vault, "auto-copy", "--enable").exit_code == 2  # not linked
    _link(vault, host)
    assert rac.status(vault).state == "off" and not rac.due(vault)
    assert cli(vault, "auto-copy", "--enable", SCOUT_MODE="research").exit_code == 2
    shown = cli(vault, "auto-copy", "--enable")
    assert shown.exit_code == 0 and "every 15 minutes" in shown.output and rac.due(vault)
    assert git(vault, "check-ignore", rac.STATE_REL).strip() == rac.STATE_REL  # so no run commits it
    assert cli(vault, "auto-copy", "--disable").exit_code == 0 and not rac.due(vault)


def test_new_commits_go_up_and_an_unchanged_vault_still_says_the_copy_is_current(linked: Path, host: Any) -> None:
    _commit(linked, MINE, "Mine.\n", "a note")
    assert rac.run(linked, host).sent == 2
    assert _bare_git(host.bare, "show", f"main:{MINE}") == "Mine.\n"
    assert TRADING not in mirror_history_paths(host.bare)
    assert _fresh(host)
    host.synced.clear()
    assert rac.run(linked, host).sent == 0
    assert len(host.synced) == 1 and _fresh(host) and rac.status(linked).last_ok


def test_an_edit_nobody_committed_is_not_sent_and_ages_the_copy(linked: Path, host: Any) -> None:
    _commit(linked, MINE, "Mine.\n", "a note")
    (linked / MINE).write_text("Changed by hand.\n")
    an_hour_ago = time.time() - 3600
    os.utime(linked / MINE, (an_hour_ago, an_hour_ago))
    (linked / TRADING).write_text("stays home\n")
    os.utime(linked / TRADING, (0, 0))  # never uploads, so it says nothing about the copy
    assert rac.run(linked, host).uncommitted
    head, age = host.synced[-1]
    assert head == _tip(host) and 3600 <= age < 3700
    assert _bare_git(host.bare, "show", f"main:{MINE}") == "Mine.\n"


def test_a_change_made_in_agnes_stops_it_and_never_touches_the_vault(linked: Path, host: Any, tmp_path: Path) -> None:
    rac.run(linked, host)
    _commit_on_mirror(tmp_path, host, {"knowledge-base/topics/theirs.md": "Theirs.\n"}, "an agent's edit")
    _commit(linked, MINE, "Mine.\n", "a note")
    before, tip = _head(linked), _tip(host)
    for _ in range(2):
        with pytest.raises(rs.RepoSyncError) as e:
            rac.run(linked, host)
        assert e.value.code == "agnes_ahead"
    assert _head(linked) == before and _tip(host) == tip and host.synced[-1] is None
    finding = auto_copy_findings(linked)[0]
    assert finding.id == "auto_copy.stopped" and "scoutctl repo sync" in finding.fix
    rs.sync(linked, host)
    rac.run(linked, host)
    assert auto_copy_findings(linked) == [] and rac.status(linked).state == "on"
    assert _bare_git(host.bare, "show", f"main:{MINE}") == "Mine.\n"


def test_agnes_dropping_a_path_kept_home_does_not_stop_it(linked: Path, host: Any, tmp_path: Path) -> None:
    _commit(linked, MINE, "Mine.\n", "a note")
    rac.run(linked, host)
    host.local_only = (*host.local_only, MINE)
    _commit_on_mirror(tmp_path, host, {MINE: None}, "Remove Local-Only Paths")
    rac.run(linked, host)
    assert (linked / MINE).read_text() == "Mine.\n" and rac.status(linked).state == "on"


def test_its_own_push_that_landed_unrecorded_is_not_a_change_made_in_agnes(
    linked: Path, host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _commit(linked, MINE, "Mine.\n", "a note")
    push = rs.push

    def killed(*a: Any, **kw: Any) -> None:
        push(*a, **kw)
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(rs, "push", killed)
        with pytest.raises(KeyboardInterrupt):
            rac.run(linked, host)
    rac.run(linked, host)
    assert rac.status(linked).state == "on" and _fresh(host)


def test_a_new_trading_file_stops_it_and_health_names_no_file(linked: Path, host: Any) -> None:
    _commit(linked, "BROKERAGE.md", "numbers\n", "oops")
    with pytest.raises(rs.RepoSyncError):
        rac.run(linked, host)
    finding = auto_copy_findings(linked)[0]
    assert "BROKERAGE" not in finding.summary + finding.fix and "BROKERAGE.md" not in mirror_history_paths(host.bare)


def test_no_network_is_quiet_for_a_day(linked: Path, host: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    rac.run(linked, host)

    def down() -> None:
        raise rs.RepoSyncError("host_unreachable", "no network")

    monkeypatch.setattr(host, "status", down)
    with pytest.raises(rs.RepoSyncError):
        rac.run(linked, host)
    now = datetime.now(UTC)
    assert auto_copy_findings(linked, now=now + timedelta(hours=23)) == []
    finding = auto_copy_findings(linked, now=now + timedelta(hours=25))[0]
    assert finding.id == "auto_copy.quiet" and "can't be reached" in finding.summary


def test_it_waits_for_a_run_another_writer_and_an_unfinished_merge(linked: Path, host: Any) -> None:
    tip = _tip(host)
    lease, _ = rl.acquire_for_run(linked, host, run_id="r1", what="briefing", pid=os.getpid())
    assert rac.run(linked, host).skipped == "busy"
    rl.release(linked, host, "r1")
    host.lease_acquire("agnes:session", "Agnes")
    assert rac.run(linked, host).skipped == "lease_held"
    host.lease = None
    git(linked, "checkout", "-q", "--detach")
    assert rac.run(linked, host).skipped == "git_busy"
    with rac._locked(linked, rac.COPY_LOCK_REL, wait=False):
        assert rac.run(linked, host).skipped == "running" and not rac.due(linked)
    assert _tip(host) == tip and rac.load(linked)["skipped"] == "git_busy"


def test_with_research_on_notes_come_home_first_and_one_step_starts(
    linked: Path, host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rac.run(linked, host)
    rr.enable(linked)
    _commit_on_mirror(tmp_path, host, {NAME("a"): note()}, rr.SUBJECT)
    _commit(linked, MINE, "Mine.\n", "a note")
    monkeypatch.setattr(st, "_load_or_default", lambda w: {})
    monkeypatch.setattr(st, "_run_busy", lambda *a: False)
    started: list[str] = []
    tick = {"vault": linked, "log_dir": linked / ".scout-logs", "now": datetime.now(UTC)}
    st._auto_copy(**tick, spawn=lambda v, logs: started.append("copy") or 1)
    st._pull_research(**tick, spawn=lambda v, logs: started.append("research") or 1)
    assert started == ["copy"]
    rac.run(linked, host)
    assert (linked / NAME("a")).read_text() == note()
    assert _bare_git(host.bare, "show", f"main:{MINE}") == "Mine.\n" and _fresh(host)


def test_the_tick_starts_it_as_the_owner_never_in_a_run_and_never_raises(
    linked: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(st, "_load_or_default", lambda w: {})
    started: list[Path] = []
    logs, now = linked / ".scout-logs", datetime.now(UTC)

    def tick(when: datetime = now, spawn: Any = lambda v, logs: started.append(v) or 1) -> None:
        st._auto_copy(vault=linked, log_dir=logs, now=when, spawn=spawn)

    monkeypatch.setattr(st, "_run_busy", lambda *a: True)
    tick()
    monkeypatch.setattr(st, "_run_busy", lambda *a: False)
    monkeypatch.setenv("SCOUT_MODE", "briefing")
    tick()
    assert started == []

    seen: dict[str, Any] = {}

    class FakePopen:
        def __init__(self, argv: list[str], **kw: Any) -> None:
            seen.update(argv=list(argv), env=kw["env"])
            self.pid = 7

    with monkeypatch.context() as m:
        m.setattr(st.subprocess, "Popen", FakePopen)
        assert st._spawn_auto_copy(linked, logs) == 7
    assert seen["argv"][-2:] == ["repo", "auto-copy"] and "SCOUT_MODE" not in seen["env"]
    monkeypatch.delenv("SCOUT_MODE")
    tick()
    tick(now + timedelta(minutes=14))
    assert started == [linked]
    tick(now + timedelta(minutes=15))
    assert started == [linked, linked]

    def broken(v: Path, logs: Path) -> int:
        raise OSError("no such program")

    tick(now + timedelta(minutes=30), broken)
    assert rac.load(linked)["last_error"] == "spawn_failed: OSError"


def test_an_ended_sign_in_names_its_fix_and_a_new_token_is_checked_first(
    linked: Path, host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused() -> None:
        raise rs.RepoSyncError("host_auth", "401")

    with monkeypatch.context() as m:
        m.setattr(host, "status", refused)
        with pytest.raises(rs.RepoSyncError):
            rac.run(linked, host)
        shown = json.loads(cli(linked, "auto-copy", "--status", "--json").output)
        assert shown["state"] == "stopped" and "renew-token" in shown["fix"]
        rs.save_token(linked, "old")
        with pytest.raises(rs.RepoSyncError):
            rs.renew_token(linked, host, "new")
        assert rs.load_token(linked) == "old"
    rs.renew_token(linked, host, "new")
    assert rs.load_token(linked) == "new"


def test_unlinking_turns_it_off(linked: Path) -> None:
    rs.unlink(linked, None)
    assert not rac.state_path(linked).exists() and rac.status(linked).state == "not_linked"


def test_agnes_is_told_the_commit_and_the_age_with_the_release(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(rs.AgnesHost, "_call", lambda self, method, path, *a, **kw: calls.append((method, path)))
    agnes = rs.AgnesHost("https://agnes.example.com", "t")
    agnes.lease_release("lease", synced=("abc123", 90))
    agnes.lease_release("lease")
    assert calls == [
        ("DELETE", "/api/me/knowledge-repository/lease?synced_head=abc123&synced_age_seconds=90"),
        ("DELETE", "/api/me/knowledge-repository/lease"),
    ]


def test_the_command_says_in_words_what_a_copy_did(
    linked: Path, host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rs, "AgnesHost", lambda url, token: host)
    rs.save_token(linked, "t")
    assert "The first copy hasn't run yet" in cli(linked, "auto-copy", "--status").output
    _commit(linked, MINE, "Mine.\n", "a note")
    assert "sent 2 commits to Agnes" in cli(linked, "auto-copy").output
    assert "Last copied: " in cli(linked, "auto-copy", "--status").output
    (linked / MINE).write_text("Changed by hand.\n")
    shown = cli(linked, "auto-copy").output
    assert "Agnes already has everything" in shown and "Some edits are still only here" in shown
    assert json.loads(cli(linked, "auto-copy", "--json").output)["uncommitted"] is True
    host.lease_acquire("agnes:session", "Agnes")
    assert "waited (lease_held)" in cli(linked, "auto-copy").output
    host.lease = None
    _commit_on_mirror(tmp_path, host, {"knowledge-base/topics/theirs.md": "Theirs.\n"}, "an agent's edit")
    refused = cli(linked, "auto-copy", "--json")
    assert refused.exit_code == 2 and "agnes_ahead" in refused.output
    assert "Run scoutctl repo sync" in cli(linked, "auto-copy", "--status").output


def test_the_command_copies_nothing_when_it_is_off_or_misused(
    linked: Path, host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rs, "AgnesHost", lambda url, token: host)
    assert cli(linked, "auto-copy", "--enable", "--disable").exit_code == 2
    assert cli(linked, "auto-copy", SCOUT_MODE="briefing").exit_code == 2
    assert "repo link" in cli(linked, "auto-copy").output  # no token was saved
    tip = _tip(host)
    cli(linked, "auto-copy", "--disable")
    assert rac.TURN_ON in cli(linked, "auto-copy").output and _tip(host) == tip
    rac.record(linked, enabled=True)
    rs.state_path(linked).unlink()
    assert "isn't linked" in cli(linked, "auto-copy").output


def test_the_renew_command_takes_a_file_or_asks(
    linked: Path, host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rs, "AgnesHost", lambda url, token: host)
    new = tmp_path / "token"
    new.write_text("from-a-file\n")
    assert "accepted the new token" in cli(linked, "renew-token", "--token-file", str(new)).output
    assert rs.load_token(linked) == "from-a-file"
    typed = CliRunner().invoke(
        app, ["repo", "renew-token", "--json"], env={"SCOUT_DATA_DIR": str(linked)}, input="typed\n"
    )
    assert typed.exit_code == 0 and rs.load_token(linked) == "typed"
    new.write_text("\n")
    assert "no token given" in cli(linked, "renew-token", "--token-file", str(new)).output
    assert "can't read" in cli(linked, "renew-token", "--token-file", str(tmp_path / "none")).output
    host.exists = False
    new.write_text("another-account\n")
    assert "no repository on Agnes" in cli(linked, "renew-token", "--token-file", str(new)).output
    assert rs.load_token(linked) == "typed"
    rs.unlink(linked, None)
    assert "isn't linked" in cli(linked, "renew-token", "--token-file", str(new)).output


def test_a_link_can_turn_it_on(vault: Path, host: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rs, "AgnesHost", lambda url, token: host)
    token = tmp_path / "token"
    token.write_text("t\n")
    args = ["link", "--agnes-url", "https://agnes.example.com", "--token-file", str(token), "--auto-copy"]
    shown = cli(vault, *args, "--confirm-sync", TRADING)
    assert shown.exit_code == 0, shown.output
    assert "every 15 minutes from now on" in shown.output and rac.due(vault)


def test_a_broken_state_file_or_an_unforeseen_error_never_breaks_the_tick(
    linked: Path, host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise ValueError("not JSON")

    with monkeypatch.context() as m:
        m.setattr(host, "status", broken)
        with pytest.raises(ValueError):
            rac.run(linked, host)
    assert rac.load(linked)["last_error"] == "ValueError"
    later = datetime.now(UTC) + timedelta(days=2)
    assert "the last try failed (ValueError)" in rac.status(linked, now=later).line
    rac.record(linked, skipped="lease_held")
    assert "another writer held" in rac.status(linked, now=later).line
    with pytest.raises(ValueError):
        rac.record(linked, typo=1)
    for text in ("[]", "{"):
        rac.state_path(linked).write_text(text)
        assert not rac.due(linked) and auto_copy_findings(linked) == []
    (linked / rac.COPY_LOCK_REL).unlink(missing_ok=True)
    (linked / rac.COPY_LOCK_REL).mkdir()
    assert rac.running(linked)


def test_the_tick_and_health_go_on_when_the_state_cannot_be_used(linked: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rac.record(linked, stopped="some_new_refusal")
    assert "some_new_refusal" in auto_copy_findings(linked)[0].summary
    rs.state_path(linked).write_text("{")
    assert auto_copy_findings(linked) == []
    monkeypatch.setattr(st, "_load_or_default", lambda w: {})
    monkeypatch.setattr(st, "_run_busy", lambda *a: False)
    (linked / rac.STATE_LOCK_REL).unlink()
    (linked / rac.STATE_LOCK_REL).mkdir()
    started: list[Path] = []
    st._auto_copy(
        vault=linked,
        log_dir=linked / ".scout-logs",
        now=datetime.now(UTC),
        spawn=lambda v, logs: started.append(v) or 1,
    )
    assert started == []
