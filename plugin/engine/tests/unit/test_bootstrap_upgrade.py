"""Unit tests for engine/scout/scripts/bootstrap.py — upgrade pipeline."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from scout.lab import migration as lab_migration
from scout.scripts.bootstrap import (
    _INSTALL_ONLY_TEMPLATES,
    BootstrapConfig,
    UpgradeResult,
    install,
    upgrade,
)
from scout.scripts.bootstrap_doctor import run_doctor


def _config(vault: Path, *, plugin_root: Path) -> BootstrapConfig:
    return BootstrapConfig(
        vault=vault,
        plugin_root=plugin_root,
        instance_name="TestScout",
        instance_name_lower="testscout",
        user_name="Test User",
        user_email="test@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.4.0",
        enabled_connectors=set(),
        connector_inputs={},
        skip_jobs=True,
    )


def test_upgrade_refuses_when_no_vault(tmp_path):
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    with pytest.raises(FileNotFoundError, match="no vault"):
        upgrade(_config(vault, plugin_root=plugin))


def test_upgrade_idempotent_after_install(tmp_path):
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    result = upgrade(cfg)
    assert isinstance(result, UpgradeResult)
    cfg_text = (vault / "scout-config.yaml").read_text()
    new_cfg = yaml.safe_load(cfg_text)
    assert new_cfg["plugin"]["version_at_last_update"] == "0.4.1"
    assert new_cfg["plugin"]["version_at_last_setup"] == "0.4.0"  # unchanged


@pytest.mark.parametrize(
    ("section", "value"), [("user", None), ("connectors", None), ("plugin", None), ("plugin", "x"), ("plugin", [1])]
)
def test_upgrade_finishes_when_a_config_section_is_blank(tmp_path, section, value):
    """`plugin:` with nothing under it reads as None; the version stamp, the last stage, crashed on it."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    config = vault / "scout-config.yaml"
    config.write_text(yaml.safe_dump({**yaml.safe_load(config.read_text()), section: value}))
    run_doctor(vault=vault, check_jobs=False)  # crashed on a `plugin` that isn't a mapping
    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    upgrade(cfg)
    assert yaml.safe_load(config.read_text())["plugin"]["version_at_last_update"] == "0.4.1"


def test_upgrade_proposes_when_the_snapshot_was_changed_by_hand(tmp_path):
    """Vault edits + a snapshot changed outside the engine → the plugin's
    version goes to a sidecar; live is untouched."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    skill = vault / "SKILL.md"
    skill_text = skill.read_text()
    skill.write_text(skill_text.replace("BASE_DIR", "VAULT_EDITED_BASE_DIR"))

    snapshot = vault / ".scout-state" / "last-assembled" / "SKILL.md"
    snap_text = snapshot.read_text()
    snapshot.write_text(snap_text.replace("BASE_DIR", "OLD_BASE_DIR"))

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    result = upgrade(cfg)
    sidecar = vault / "SKILL.md.proposed-merge"
    assert sidecar.exists()
    assert "VAULT_EDITED_BASE_DIR" in skill.read_text()  # live untouched
    assert any("SKILL.md" in c for c in result.conflicts)


def test_upgrade_runs_with_a_pending_brain_sidecar(tmp_path):
    """A pending brain-file sidecar skips that file instead of refusing the
    whole upgrade (it used to stall unattended auto-update)."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    (vault / "SKILL.md.proposed-merge").write_text("# pending\n")
    result = upgrade(_config(vault, plugin_root=plugin))
    assert result.skipped == ["SKILL.md.proposed-merge"]
    assert (vault / "SKILL.md.proposed-merge").read_text() == "# pending\n"


def test_upgrade_keeps_a_runner_hand_edit_in_place(tmp_path):
    """A runner hand edit used to be moved to run-scout.sh.bak.<date> and the
    template installed over it, so the live runner lost it. It now stays live."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    runner = vault / "run-scout.sh"
    runner.write_text(runner.read_text() + "\n# hand edit\n")
    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    result = upgrade(cfg)
    assert "# hand edit" in runner.read_text()
    assert [(e.path, e.outcome) for e in result.vault_edits] == [("run-scout.sh", "kept")]
    assert list(vault.glob("run-scout.sh.bak.*")) == []


def test_upgrade_seeds_missing_schedule_yaml(tmp_path):
    """Upgrade must write .scout-state/schedule.yaml if it's missing.

    Regression: pre-fix upgrade() never called _stage_seed_schedule, so
    vaults whose initial install predated explicit schedule seeding
    stayed on the silent packaged-defaults fallback and the doctor's
    schedule check stayed red."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    # Simulate the legacy state: a vault without an explicit schedule file.
    schedule = vault / ".scout-state" / "schedule.yaml"
    schedule.unlink()
    assert not schedule.exists()

    upgrade(_config(vault, plugin_root=plugin))
    assert schedule.exists()
    assert "schema_version" in schedule.read_text()


@pytest.mark.parametrize("vault_rel", [rel for rel, _ in _INSTALL_ONLY_TEMPLATES])
def test_upgrade_seeds_a_missing_cat2_file(tmp_path, vault_rel):
    """A vault installed before a cat-2 (vault-owned) file shipped receives it on
    upgrade. Regression (#197): only install() seeded them, so a file added to
    _INSTALL_ONLY_TEMPLATES never reached an existing vault."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    target = vault / vault_rel
    target.unlink()  # simulate a vault that predates this file

    upgrade(_config(vault, plugin_root=plugin))
    assert target.exists()
    assert "{{" not in target.read_text()  # rendered, not copied raw


def test_upgrade_never_overwrites_an_edited_cat2_file(tmp_path):
    """Cat-2 seeding is create-only: the vault's own content survives upgrade."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    edited = {rel: f"# mine: {rel}\n" for rel, _ in _INSTALL_ONLY_TEMPLATES}
    for rel, text in edited.items():
        (vault / rel).write_text(text)
    empty = vault / "inbox.md"
    empty.write_text("")  # emptied on purpose is still the vault's choice
    edited["inbox.md"] = ""

    upgrade(_config(vault, plugin_root=plugin))
    assert {rel: (vault / rel).read_text() for rel in edited} == edited


def test_upgrade_leaves_an_existing_dreaming_proposals_untouched(tmp_path):
    """An older vault keeps its dreaming-proposals.md (earlier proposals are still applied from it); upgrade neither
    rewrites it nor seeds one into a vault that has none."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    proposals = vault / "dreaming-proposals.md"
    assert not proposals.exists()
    upgrade(_config(vault, plugin_root=plugin))
    assert not proposals.exists()
    mine = "# mine\n### 2026-11-01 — an old one\n**Status:** Approved\n"
    proposals.write_text(mine)
    upgrade(_config(vault, plugin_root=plugin))
    assert proposals.read_text() == mine


def test_upgrade_leaves_a_dangling_cat2_symlink_alone(tmp_path):
    """A symlink at a cat-2 path is the vault's, even when its target is gone:
    Path.exists() follows it and reads False, but seeding must not replace it."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    link = vault / "inbox.md"
    link.unlink()
    link.symlink_to(tmp_path / "elsewhere" / "inbox.md")

    upgrade(_config(vault, plugin_root=plugin))
    assert link.is_symlink()
    assert not (tmp_path / "elsewhere").exists()


def test_upgrade_backfills_missing_version_at_last_setup(tmp_path):
    """Upgrade must fill in version_at_last_setup if the existing config
    lost it — happens for vaults whose scout-config.yaml had a duplicate
    `plugin:` block (PyYAML keeps only the last on safe_load)."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    config_path = vault / "scout-config.yaml"
    config = yaml.safe_load(config_path.read_text())
    del config["plugin"]["version_at_last_setup"]
    config_path.write_text(yaml.safe_dump(config, sort_keys=False))

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.2"
    upgrade(cfg)

    after = yaml.safe_load(config_path.read_text())
    # Backfilled to the upgrading version (best-available stamp; we don't
    # know what the original setup version was).
    assert after["plugin"]["version_at_last_setup"] == "0.4.2"
    assert after["plugin"]["version_at_last_update"] == "0.4.2"


_PARSER_REL = "knowledge-base/ontology/parser.py"
_PARSER_SNAP = ".scout-state/last-rendered/knowledge-base/ontology/parser.py"
_PARSER_PARKED = ".scout-state/drift/knowledge-base/ontology/parser.py.plugin"


def test_install_seeds_parser_merge_snapshot(tmp_path):
    """parser.py is a 3-way-merged managed file: install must write it live AND
    record a snapshot baseline (otherwise upgrades have no merge base)."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    live = vault / _PARSER_REL
    snap = vault / _PARSER_SNAP
    assert live.exists()
    assert snap.exists()
    assert snap.read_text() == live.read_text()
    assert live.read_text() == (plugin / "templates" / _PARSER_REL).read_text()


def test_upgrade_preserves_vault_edit_to_parser(tmp_path):
    """Pattern #68 regression: a vault-side edit to parser.py must SURVIVE an
    upgrade (clean 3-way merge), not be clobbered by an always-overwrite."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    parser = vault / _PARSER_REL
    parser.write_text(parser.read_text() + "\n# VAULT_CUSTOM_MARKER = 1\n")

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    result = upgrade(cfg)

    assert "# VAULT_CUSTOM_MARKER = 1" in parser.read_text(), "vault edit clobbered!"
    assert not (vault / f"{_PARSER_REL}.proposed-merge").exists()
    assert not any("parser.py" in c for c in result.conflicts)


def test_upgrade_parser_conflict_parks_the_update_live_untouched(tmp_path):
    """Overlapping plugin + vault edits to parser.py → conflict → the plugin's
    version is parked under .scout-state/drift/; the working parser.py is left
    untouched (never a broken .py in place) and no blocking sidecar is written."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    parser = vault / _PARSER_REL
    snap = vault / _PARSER_SNAP
    lines = parser.read_text().splitlines(keepends=True)
    n = len(lines) // 2
    # base (snapshot), ours (plugin = current parser), theirs (live) all differ
    # at line n → unresolvable overlap.
    snap.write_text("".join(lines[:n] + ["# BASE_MARKER\n"] + lines[n + 1 :]))
    parser.write_text("".join(lines[:n] + ["# VAULT_MARKER\n"] + lines[n + 1 :]))

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    result = upgrade(cfg)

    assert not (vault / f"{_PARSER_REL}.proposed-merge").exists()
    assert (vault / _PARSER_PARKED).exists()
    assert "# VAULT_MARKER" in parser.read_text(), "live parser.py must be untouched on conflict"
    assert [(e.path, e.outcome) for e in result.vault_edits] == [(_PARSER_REL, "conflict")]
    upgrade(cfg)  # a conflict never blocks the next upgrade


def test_upgrade_parser_migration_no_snapshot_keeps_the_vault_edit(tmp_path):
    """Vaults predating the merge-managed parser have no snapshot. First
    upgrade with a vault-edited parser must keep the edit live (not overwrite
    it) and park the plugin's version for review."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    (vault / _PARSER_SNAP).unlink()  # simulate pre-change vault: no baseline
    parser = vault / _PARSER_REL
    parser.write_text(parser.read_text() + "\n# LEGACY_VAULT_EDIT = 1\n")

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    upgrade(cfg)

    assert (vault / _PARSER_PARKED).exists()
    assert not (vault / f"{_PARSER_REL}.proposed-merge").exists()
    assert "# LEGACY_VAULT_EDIT = 1" in parser.read_text(), "legacy vault edit must survive"


def test_upgrade_refuses_with_pending_parser_sidecar(tmp_path):
    """A parser.py sidecar an older engine left behind must still block the
    next upgrade, same as the brain-file sidecars: it may hold a half-done merge."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    (vault / f"{_PARSER_REL}.proposed-merge").write_text("# pending\n")
    with pytest.raises(RuntimeError, match="proposed-merge"):
        upgrade(_config(vault, plugin_root=plugin))


def test_upgrade_leaves_existing_version_at_last_setup_alone(tmp_path):
    """When version_at_last_setup is already present, upgrade must not
    clobber it — only version_at_last_update advances."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))  # writes both fields = 0.4.0

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.5"
    upgrade(cfg)

    after = yaml.safe_load((vault / "scout-config.yaml").read_text())
    assert after["plugin"]["version_at_last_setup"] == "0.4.0"
    assert after["plugin"]["version_at_last_update"] == "0.4.5"


def _from_before_the_lab(vault: Path) -> None:
    """Make a fresh install look like one from before this release, which had no Lab migration marker."""
    (vault / lab_migration.MARKER).unlink()


def test_upgrade_migrates_legacy_wishlist_and_research(tmp_path):
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    _from_before_the_lab(vault)

    # Simulate a pre-migration (legacy-format) vault: plant the old single files.
    (vault / "docs" / "Wishlist.md").write_text(
        "# Wishlist\n\n"
        "* **HIGH — Alpha thing** (2026-06-10 — Alex DM) do alpha.\n"
        "* **[in progress] MEDIUM — Beta thing** do beta.\n"
    )
    (vault / "knowledge-base" / "research-queue.md").write_text(
        "# Research Queue\n\n**Last verified:** 2026-06-01 — baseline.\n\n"
        "## Queue\n- [ ] 🔴 **START IMMEDIATELY — Gamma topic** research gamma.\n"
    )

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    upgrade(cfg)

    # Wishlist migrated to per-file; old file gone.
    wl = sorted((vault / "docs" / "wishlist").glob("*.md"))
    assert len(wl) == 2
    assert not (vault / "docs" / "Wishlist.md").exists()
    # Research migrated to per-file; research-queue.md reduced to thin run-log.
    rq_items = sorted((vault / "knowledge-base" / "research-queue").glob("*.md"))
    assert len(rq_items) == 1
    rq_log = (vault / "knowledge-base" / "research-queue.md").read_text()
    assert "## Queue" not in rq_log and "- [ ]" not in rq_log
    assert "run log" in rq_log  # thin run-log header
    assert "Last verified" in rq_log  # continuity note preserved
    # ... and the Lab step, which runs after the split, lists the legacy item under "Before the lab".
    before_the_lab = (
        (vault / "knowledge-base" / "lab" / "lab.md").read_text(encoding="utf-8").split("## Before the lab\n", 1)[1]
    )
    assert f"- [[{rq_items[0].stem}]] — " in before_the_lab
    assert "Gamma topic" in before_the_lab


def test_upgrade_migration_idempotent_second_run(tmp_path):
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    (vault / "docs" / "Wishlist.md").write_text("# Wishlist\n\n* **Alpha** do alpha.\n")

    cfg = _config(vault, plugin_root=plugin)
    upgrade(cfg)
    first = sorted((vault / "docs" / "wishlist").glob("*.md"))
    assert len(first) == 1
    # Second upgrade must not duplicate or alter migrated items.
    upgrade(_config(vault, plugin_root=plugin))
    second = sorted((vault / "docs" / "wishlist").glob("*.md"))
    assert [p.name for p in second] == [p.name for p in first]


def test_upgrade_runs_the_lab_migration_once(tmp_path):
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    _from_before_the_lab(vault)
    queue = vault / "knowledge-base" / "research-queue"
    queue.mkdir(parents=True, exist_ok=True)
    (queue / "2026-04-02-summary-drift.md").write_text(
        '---\ntitle: "Summary drift"\nstatus: open\n---\n# Summary drift\n'
    )
    (queue / "2026-04-03-cache-warmup.md").write_text('---\ntitle: "Cache warmup"\nstatus: done\n---\n# Cache warmup\n')

    upgrade(_config(vault, plugin_root=plugin))

    state = lab_migration.read_state(vault)
    assert state is not None and state.state == "grouping-pending"
    assert state.queue_items == ["knowledge-base/research-queue/2026-04-02-summary-drift.md"]
    index = vault / "knowledge-base" / "lab" / "lab.md"
    assert "- [[2026-04-02-summary-drift]] — Summary drift" in index.read_text(encoding="utf-8")
    before = (index.read_bytes(), (vault / lab_migration.MARKER).read_bytes())

    upgrade(_config(vault, plugin_root=plugin))

    assert (index.read_bytes(), (vault / lab_migration.MARKER).read_bytes()) == before


def test_upgrade_of_a_vault_with_nothing_to_migrate_marks_it_done(tmp_path):
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    upgrade(_config(vault, plugin_root=plugin))

    state = lab_migration.read_state(vault)
    assert state is not None and state.state == "done"
    assert not (vault / "knowledge-base" / "lab").exists()


def test_install_marks_the_lab_migration_done(tmp_path):
    """Ruling R8: a vault born on this release never had a research queue, so there is nothing to move."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))

    state = lab_migration.read_state(vault)
    assert state is not None
    assert (state.state, state.proposals, state.queue_items) == ("done", [], [])
    assert state.started == state.finished
    assert not (vault / "knowledge-base" / "lab").exists()
    # The marker and the lab lock it was written under are this host's state: never in the initial commit.
    tracked = subprocess.run(
        ["git", "ls-files", ".scout-state"], cwd=vault, check=True, capture_output=True, text=True
    ).stdout.split()
    assert lab_migration.MARKER not in tracked and ".scout-state/lab.lock" not in tracked


def _git(vault: Path, *args: str) -> None:
    # The vault's kb-lint hook isn't what these tests check: skip it via an empty hooks path, not --no-verify.
    subprocess.run(
        ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false", *args],
        cwd=vault,
        check=True,
        capture_output=True,
    )


def test_a_vault_installed_on_this_release_gets_no_grouping_run(tmp_path):
    """Lab-era research runs write topic notes too; they must never set off the one-time grouping run."""
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    note = vault / "knowledge-base" / "topics" / "ml" / "drift.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("# Drift\n", encoding="utf-8")
    _git(vault, "add", "--", "knowledge-base/topics/ml/drift.md")
    _git(vault, "commit", "-q", "-m", "research [01:11]: drift notes")

    upgrade(_config(vault, plugin_root=plugin))

    state = lab_migration.read_state(vault)
    assert state is not None and state.state == "done"
    index = vault / "knowledge-base" / "lab" / "lab.md"
    assert not index.exists() or "Before the lab" not in index.read_text(encoding="utf-8")


def test_a_broken_lab_step_never_fails_the_upgrade(tmp_path, capsys):
    plugin = Path(__file__).parent.parent.parent.parent
    vault = tmp_path / "Scout"
    install(_config(vault, plugin_root=plugin))
    marker = vault / lab_migration.MARKER
    marker.write_text("{not json", encoding="utf-8")
    capsys.readouterr()

    cfg = _config(vault, plugin_root=plugin)
    cfg.plugin_version = "0.4.1"
    upgrade(cfg)

    err = capsys.readouterr().err
    assert "lab migration skipped: " in err and "; the next scout-update retries" in err
    assert yaml.safe_load((vault / "scout-config.yaml").read_text())["plugin"]["version_at_last_update"] == "0.4.1"
    assert marker.read_text(encoding="utf-8") == "{not json"  # nothing written: the next upgrade retries
