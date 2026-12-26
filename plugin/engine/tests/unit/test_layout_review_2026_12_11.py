"""The review of de-scout-next on #1002 (2026-12-11): each finding reproduced on a synthetic vault.

Every test here failed before its fix. Numbers follow the review: 1-5 "fix before main", s1-s9 "smaller".
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scout import layout_migrate
from scout.kb import privacy
from scout.layout_rewrite import Ref, rewrite
from tests.unit.layout_v1_vault import _w, build_v1_vault

SPACES = "spaces:\n  - key: work\n    default: true\n  - key: personal\n    visibility: private\n"


@pytest.fixture(autouse=True)
def _no_installed_plugin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))


def _git(vault: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(vault), *args], check=True, capture_output=True, text=True).stdout


def _commit_all(vault: Path) -> None:
    _git(vault, "add", "-A")
    _git(vault, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "more")


def _label(vault: Path, rel: str) -> privacy.Label:
    return privacy.label_file(vault, rel, privacy.load_policy(vault))


# ---- 1a
def test_1a_local_only_runner(tmp_path: Path) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES + "privacy:\n  local_only_add:\n    - run-mine.sh\n")
    assert _label(vault, "run-mine.sh").local_only
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "applied", out.reason
    assert _label(vault, "scout/runners/run-mine.sh").local_only


# ---- 1b
def test_1b_local_only_people_glob(tmp_path: Path) -> None:
    vault = build_v1_vault(
        tmp_path / "v", spaces=SPACES + "privacy:\n  local_only_add:\n    - knowledge-base/people/**\n"
    )
    assert _label(vault, "knowledge-base/people/alex-example.md").local_only
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "applied", out.reason
    assert _label(vault, "knowledge-base/people/alex-example.md").local_only
    assert _label(vault, "knowledge-base/work/people/alex-example-work.md").local_only


# ---- 1c
def test_1c_visibility_default_split_per_space(tmp_path: Path) -> None:
    overlay = "privacy:\n  visibility_defaults:\n    - glob: knowledge-base/topics/**\n      visibility: normal\n"
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES + overlay, dirty=False)
    _w(vault, "knowledge-base/personal/topics/diary.md", "# Diary\n")
    _commit_all(vault)
    assert _label(vault, "knowledge-base/personal/topics/diary.md").visibility == "private"
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "applied", out.reason
    assert _label(vault, "knowledge-base/personal/topics/diary.md").visibility == "private"


def test_1c_federation_ceiling_split_per_space(tmp_path: Path) -> None:
    overlay = "privacy:\n  federation_ceilings:\n    - glob: knowledge-base/topics/**\n      ceiling: org\n"
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES + overlay, dirty=False)
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "applied", out.reason
    text = (vault / "scout-config.yaml").read_text()
    assert "knowledge-base/personal/topics" not in text, text


# ---- 1d
def test_1d_private_registry_merged_into_normal(tmp_path: Path) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    root_reg = vault / "meetings/meetings.md"  # the smaller registry, so it is the one merged into the other
    root_reg.write_text("---\nvisibility: private\n---\n# M\n\nSECRET-NOTE about Priya\n")
    _commit_all(vault)
    assert _label(vault, "meetings/meetings.md").visibility == "private"
    assert layout_migrate.plan(vault).registry_sources[1] == "meetings/meetings.md"
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "applied", out.reason
    merged = (vault / "knowledge-base/meetings.md").read_text()
    assert "SECRET-NOTE" in merged
    assert _label(vault, "knowledge-base/meetings.md").visibility == "private"


# ---- 2
REFS = [
    Ref("scripts", "scout/scripts", True),
    Ref("hooks", "scout/hooks", True),
    Ref("meetings", "knowledge-base/work/meetings", True),
    Ref("drop", "inbox/drop", True),
    Ref("docs/wishlist", "scout/records/wishlist", True),
]


@pytest.mark.parametrize(
    "text",
    [
        "In the other repo run `scripts/run-local-dev.sh` first.",
        "the bash hooks/scripts were renamed",
        "example-org/api has docs/wishlist/x.md too",
        "cd ~/code/api && ./scripts/build.sh",
        "see example-org/api: meetings/2026.md",
    ],
)
def test_2_note_prose_other_repo_paths(text: str) -> None:
    assert rewrite(text, REFS, kind="note") == text


# ---- 4a
def test_4a_recover_overwrites_v1_writes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)

    class Killed(BaseException):
        pass

    def boom(*a: object, **k: object) -> None:
        raise Killed

    monkeypatch.setattr(layout_migrate, "_index_renames", boom)
    with pytest.raises(Killed):
        layout_migrate.apply(vault, layout_migrate.plan(vault))
    monkeypatch.undo()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    # an old-engine run writes at v1 paths while the journal is there
    _w(vault, "knowledge-base/session-log.md", "# Session log\n\nFRESH RUN ENTRY\n")
    _w(vault, "inbox.md", "# Inbox\n\nFRESH INBOX\n")
    assert layout_migrate.recover(vault) == "reversed"
    # The runs' files stay at the v1 paths; the moved copies are parked, and doctor says so.
    assert "FRESH RUN ENTRY" in (vault / "knowledge-base/session-log.md").read_text()
    assert "FRESH INBOX" in (vault / "inbox.md").read_text()
    assert {"knowledge-base/session-log.md", "inbox.md"} <= set(layout_migrate.recovered_copies(vault))
    from scout.scripts import bootstrap_doctor

    _errors, warnings = bootstrap_doctor._check_layout(vault=vault)
    assert any("layout-v2-recovered" in w for w in warnings)


# ---- 4b
def test_4b_index_reset_failure_is_silent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)

    class Killed(BaseException):
        pass

    real = layout_migrate._commit

    def boom(v: Path, message: str, **k: object) -> str:
        if "move the vault" in message:
            raise Killed
        return real(v, message, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(layout_migrate, "_commit", boom)
    with pytest.raises(Killed):
        layout_migrate.apply(vault, layout_migrate.plan(vault))
    (vault / ".git/index.lock").write_text("")
    try:
        how = layout_migrate.recover(vault)
    except Exception:  # noqa: BLE001 - raising is fine: not silent
        return
    finally:
        (vault / ".git/index.lock").unlink(missing_ok=True)
    staged = _git(vault, "diff", "--cached", "--name-only")
    assert not (how == "reversed" and staged.strip()), staged[:300]


# ---- 5
def test_5_links_removed_while_custom_job_uses_them(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    (home / "Library/LaunchAgents").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: home)
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    assert layout_migrate.migrate_layout(vault).state == "applied"
    (home / "Library/LaunchAgents/com.me.custom.plist").write_text(f"<string>{vault}/run-mine.sh</string>")
    monkeypatch.setattr(layout_migrate.subprocess, "run", subprocess.run)
    removed = layout_migrate.remove_compat_links_if_unused(vault)
    assert removed == [], removed


def test_s1_page_standard_base_rewritten_like_live(tmp_path: Path) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    body = "# KB page standard\n\nSee [[projects/apollo/apollo]] and SKILL.md.\n"
    _w(vault, "docs/kb-page-standard.md", body)
    _w(vault, ".scout-state/last-rendered/docs/kb-page-standard.md", body)
    _commit_all(vault)
    assert layout_migrate.migrate_layout(vault).state == "applied"
    live = (vault / "scout/kb-page-standard.md").read_text()
    base = (vault / ".scout-state/last-rendered/scout/kb-page-standard.md").read_text()
    assert live == base


def test_s2_conflict_markers_in_unmoved_file(tmp_path: Path) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    _w(vault, "knowledge-base/review-queue.md", "# Review\n<<<<<<< HEAD\na\n=======\nb\n>>>>>>> other\n")
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "deferred", out.state


def test_s4_relative_symlink_in_moved_folder(tmp_path: Path) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    os.symlink("../../inbox.md", vault / "knowledge-base/topics/inbox-link.md")
    os.symlink("../scripts/my-own.py", vault / "hooks/tool.py")
    _commit_all(vault)
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "applied", out.reason
    for rel in ("knowledge-base/work/topics/inbox-link.md", "scout/hooks/tool.py"):
        p = vault / rel
        assert p.is_symlink() and p.exists(), (rel, os.readlink(p))


def test_s5_gitignore_per_space_pattern(tmp_path: Path) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    with (vault / ".gitignore").open("a") as fh:
        fh.write("knowledge-base/projects/*/scratch/\nknowledge-base/topics/*.local.md\n")
    _w(vault, "knowledge-base/projects/apollo/scratch/x.md", "scratch\n")
    _w(vault, "knowledge-base/topics/t.local.md", "local\n")
    _commit_all(vault)
    out = layout_migrate.migrate_layout(vault)
    assert out.state == "applied", out.reason


def test_s7_registry_clash_names_loser(tmp_path: Path) -> None:
    """The kb side holds standup's newest dated file, so its row wins and the root registry's row is the loser."""
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    p = layout_migrate.plan(vault)
    assert p.newest_side["standup"] == "kb-meetings"
    assert p.registry_sources[1] == "knowledge-base/meetings/meetings.md"  # what the old note always named
    assert layout_migrate.migrate_layout(vault).state == "applied"
    report = next((vault / "reports").glob("*-layout-v2.md")).read_text()
    line = next(ln for ln in report.splitlines() if ln.startswith("- `standup`"))
    assert "`meetings/meetings.md`" in line and "knowledge-base/meetings/meetings.md" not in line


def test_s9_report_appendix(tmp_path: Path) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)
    assert layout_migrate.migrate_layout(vault).state == "applied"
    report = next((vault / "reports").glob("*-layout-v2.md")).read_text()
    assert "```json" not in report
    log = next((vault / ".scout-logs").glob("*-layout-v2-moves.json"))
    assert ["inbox.md", "inbox/inbox.md"] in json.loads(log.read_text())
    assert ".scout-logs/" not in _git(vault, "ls-files")


def test_s8_crash_before_cleanup_makes_no_third_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, dirty=False)

    class Killed(BaseException):
        pass

    def boom(v: Path) -> None:
        raise Killed

    monkeypatch.setattr(layout_migrate, "_finish", boom)
    with pytest.raises(Killed):
        layout_migrate.migrate_layout(vault)
    monkeypatch.undo()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude-config"))
    head = _git(vault, "rev-parse", "HEAD")
    assert layout_migrate.recover(vault) == "finished"
    assert _git(vault, "rev-parse", "HEAD") == head
    assert not (vault / ".scout-state/migrations/layout-v2/journal.json").exists()
    assert "- [[meetings]]" in (vault / "knowledge-base/knowledge-base.md").read_text()


# ---- 3
def _deferring_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str]) -> dict[str, object]:
    from scout.scripts import bootstrap, bootstrap_auto

    vault = build_v1_vault(tmp_path / "v", spaces=SPACES, git=False)
    outcome = layout_migrate.LayoutOutcome("deferred", "a brain merge sidecar is pending")

    def deferred(cfg: object) -> None:
        raise bootstrap.LayoutDeferred(outcome, outcome.reason)

    monkeypatch.setattr(bootstrap_auto, "upgrade", deferred)
    for k in ("SCOUTCTL_BIN", bootstrap_auto.DEFERRAL_OK_ENV):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    cfg = bootstrap.config_from_vault(
        vault, plugin_root=Path(__file__).resolve().parents[3], plugin_version="0.19.0", skip_jobs=True
    )
    out, code = bootstrap_auto.run(cfg, plan=bootstrap_auto.Plan(bootstrap_auto.AutoAction.UPGRADE, "v1 vault"))
    assert code == 0
    return out


def test_3_an_older_self_update_reads_a_deferral_as_a_busy_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What main's self_update_run._vault_step maps to `deferred`: refused, mutated false, the lock-busy mark."""
    from scout.scripts import bootstrap_auto, self_update_run

    out = _deferring_run(monkeypatch, tmp_path, {"SCOUTCTL_BIN": "/old/engine/bin/scoutctl"})
    assert out["action"] == "refused" and out["mutated"] is False
    assert self_update_run._LOCK_BUSY_MARK in str(out["error"]) and "sidecar" in str(out["error"])
    assert bootstrap_auto.LOCK_BUSY_COMPAT_MARK == self_update_run._LOCK_BUSY_MARK
    assert out["migration"]["state"] == "deferred"  # type: ignore[index]


@pytest.mark.parametrize("env", [{}, {"SCOUTCTL_BIN": "/x/scoutctl", "SCOUT_BOOTSTRAP_DEFERRAL_OK": "1"}])
def test_3_a_caller_that_knows_deferred_gets_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, env: dict[str, str]
) -> None:
    out = _deferring_run(monkeypatch, tmp_path, env)
    assert out["action"] == "deferred"


def test_3_this_self_update_says_it_knows_deferred(tmp_path: Path) -> None:
    from scout.scripts import bootstrap_auto, self_update_run

    assert self_update_run._vault_env(tmp_path)[bootstrap_auto.DEFERRAL_OK_ENV] == "1"


# ---- s3
def test_s3_plugin_registry(tmp_path: Path) -> None:
    cfg = tmp_path / "claude"
    env = {"CLAUDE_CONFIG_DIR": str(cfg)}
    assert layout_migrate.installed_old_plugins(env) == ()  # no file: no plugin installed
    (cfg / "plugins").mkdir(parents=True)
    (cfg / "plugins/installed_plugins.json").write_text("{not json")
    assert layout_migrate.installed_old_plugins(env)  # there but unreadable: fail closed
    (cfg / "plugins/installed_plugins.json").write_text('{"version": 9}')
    assert layout_migrate.installed_old_plugins(env) == ()  # a format with no plugins map
