from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

from scout.first_run.model import MineContext
from scout.first_run.sources import notes as notes_source
from scout.first_run.sources.notes import mine_notes, note_roots
from scout.sessions.cli_home import encode_dirname
from tests.unit.first_run_helpers import count_calls, own_repo


def _ctx(deadline_in: float = 60) -> MineContext:
    return MineContext(
        home=Path.home(),
        claude_home=Path.home() / ".claude",
        vault=Path.home() / "Scout",
        now=datetime.now(tz=UTC),
        days=14,
        deadline=time.monotonic() + deadline_in,
    )


def _obsidian(*vaults: Path) -> None:
    cfg = Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        json.dumps({"vaults": {f"id{n}": {"path": str(v), "ts": 1, "open": True} for n, v in enumerate(vaults)}})
    )


def _write(path: Path, text: str, *, days_ago: float = 1) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    stamp = time.time() - days_ago * 86400
    os.utime(path, (stamp, stamp))
    return path


def test_extracts_open_items() -> None:
    vault = Path.home() / "Alex Vault"
    lines = ["filler"] * 11 + [
        "- [ ] book the dentist",  # line 12
        "- [x] done thing",
        "TODO: call Sam",
        "Next: ship it",
        "> [!todo] renew domain",
        "",
        "## Next",
        "- draft the post",
        "",
        "## Other",
        "- not an item",
    ]
    _write(vault / "Daily" / "2026-12-17.md", "\n".join(lines))
    _obsidian(vault)

    report = mine_notes(_ctx(), [])

    assert report.name == "notes"
    by_text = {i.text: i for i in report.items}
    assert set(by_text) == {"book the dentist", "call Sam", "ship it", "renew domain", "draft the post"}
    box = by_text["book the dentist"]
    assert box.kind == "checkbox"
    assert box.project == "Alex Vault"
    assert box.ref == "Alex Vault/Daily/2026-12-17.md:12"
    assert box.path == "~/Alex Vault/Daily/2026-12-17.md"
    assert by_text["call Sam"].kind == "note_line"
    assert by_text["call Sam"].ref.endswith(":14")
    assert by_text["draft the post"].ref.endswith(":19")
    assert box.at.tzinfo is not None
    assert report.counts == {"roots": 1, "folders": 1, "files": 1, "items": 5}


def test_checkbox_under_next_heading_counted_once() -> None:
    vault = Path.home() / "v"
    _write(vault / "a.md", "## Next\n- [ ] one\n- two\n")
    _obsidian(vault)
    items = mine_notes(_ctx(), []).items
    assert sorted((i.text, i.kind) for i in items) == [("one", "checkbox"), ("two", "note_line")]


def test_code_fences_ignored() -> None:
    vault = Path.home() / "v"
    _write(vault / "a.md", "```\n- [ ] in code\nTODO: in code\n```\n- [ ] real\n")
    _obsidian(vault)
    assert [i.text for i in mine_notes(_ctx(), []).items] == ["real"]


def test_obsidian_json_roots() -> None:
    vault = Path.home() / "Vault One"
    vault.mkdir()
    gone = Path.home() / "missing-vault"
    _obsidian(vault, gone)
    assert note_roots(_ctx(), []) == [("Vault One", vault)]


def test_obsidian_json_malformed_does_not_crash() -> None:
    cfg = Path.home() / "Library" / "Application Support" / "obsidian" / "obsidian.json"
    cfg.parent.mkdir(parents=True)
    for bad in ("{not json", json.dumps({"vaults": []}), json.dumps({"vaults": {"a": "x", "b": {"path": 3}}}), "[]"):
        cfg.write_text(bad)
        assert note_roots(_ctx(), []) == []
    assert mine_notes(_ctx(), []).items == []


def test_conventional_folders_and_claude_memory_and_repo_files() -> None:
    home = Path.home()
    _write(home / "notes" / "a.md", "- [ ] from notes\n")
    _write(home / "Documents" / "Notes" / "b.md", "- [ ] from documents notes\n")
    _write(home / ".claude" / "CLAUDE.md", "TODO: global rule\n")
    _write(home / ".claude" / "projects" / "p1" / "memory" / "MEMORY.md", "- [ ] remember this\n")
    repo = own_repo(home / "code" / "widgets")
    _write(repo / "TODO.md", "- [ ] ship widgets\n")
    _write(repo / "README.md", "- [ ] not a root file\n")

    report = mine_notes(_ctx(), [repo])

    by_text = {i.text: i for i in report.items}
    assert set(by_text) == {
        "from notes",
        "from documents notes",
        "global rule",
        "remember this",
        "ship widgets",
    }
    assert by_text["from notes"].project == "notes"
    assert by_text["from documents notes"].project == "notes"
    assert by_text["global rule"].project == "claude-memory"
    assert by_text["remember this"].project == "claude-memory"
    assert by_text["ship widgets"].project == "widgets"
    assert by_text["ship widgets"].ref == "~/code/widgets/TODO.md:1"
    assert by_text["ship widgets"].path == "~/code/widgets/TODO.md"


def test_skips_and_caps() -> None:
    vault = Path.home() / "v"
    _write(vault / "keep.md", "- [ ] keep\n")
    for skipped in ("archive", ".trash", ".obsidian", "node_modules", "templates", "Archive"):
        _write(vault / skipped / "x.md", f"- [ ] skip {skipped}\n")
    _write(vault / "old.md", "- [ ] too old\n", days_ago=61)
    _write(vault / "big.md", "- [ ] big\n" + "x" * 2_000_000)
    _write(vault / "other-config" / "scout-config.yaml", "x: 1\n")
    _write(vault / "other-config" / "n.md", "- [ ] in config folder\n")
    _obsidian(vault)

    report = mine_notes(_ctx(), [])

    assert [i.text for i in report.items] == ["keep"]


def test_target_vault_never_mined() -> None:
    home = Path.home()
    scout = home / "Scout"
    _write(scout / "n.md", "- [ ] scout vault item\n")
    _write(home / "notes" / "Scout" / "n.md", "- [ ] nested scout\n")  # not the vault: just a folder named Scout
    _obsidian(scout)
    texts = [i.text for i in mine_notes(_ctx(), []).items]
    assert "scout vault item" not in texts
    assert texts == ["nested scout"]

    # A folder with scout-config.yaml as a root is excluded as well.
    other = home / "Documents" / "Notes"
    _write(other / "scout-config.yaml", "x: 1\n")
    _write(other / "n.md", "- [ ] nope\n")
    assert "nope" not in [i.text for i in mine_notes(_ctx(), []).items]


def test_vault_inside_notes_mined_once() -> None:
    home = Path.home()
    vault = home / "notes" / "vault"
    _write(vault / "a.md", "- [ ] once\n")
    _obsidian(vault)
    roots = note_roots(_ctx(), [])
    assert [r for _, r in roots] == [home / "notes"]
    assert [i.text for i in mine_notes(_ctx(), []).items] == ["once"]


def test_redacts_text_and_ref() -> None:
    vault = Path.home() / "v"
    _write(vault / "a.md", "- [ ] mail priya@example.com\n- [ ] rotate token=abc123secret\n")
    _obsidian(vault)
    (item,) = mine_notes(_ctx(), []).items
    assert item.text == "mail [email]"


def test_file_cap_and_deadline(monkeypatch) -> None:
    vault = Path.home() / "v"
    for n in range(6):
        _write(vault / f"n{n}.md", f"- [ ] item {n}\n")
    _obsidian(vault)
    monkeypatch.setattr(notes_source, "MAX_FILES", 3)
    report = mine_notes(_ctx(), [])
    assert report.counts["files"] == 3
    monkeypatch.setattr(notes_source, "MAX_FILES", 2000)
    assert mine_notes(_ctx(deadline_in=-1), []).items == []


def test_old_window_is_fixed_60_days_not_ctx_days() -> None:
    vault = Path.home() / "v"
    _write(vault / "a.md", "- [ ] forty days old\n", days_ago=40)
    _obsidian(vault)
    assert [i.text for i in mine_notes(_ctx(), []).items] == ["forty days old"]
    assert notes_source.NOTES_DAYS == 60


def test_idea_lines_sections_and_ideas_md() -> None:
    vault = Path.home() / "v"
    _write(vault / "a.md", "Idea: a podcast\n## Ideas\n- tiny tool\n")
    repo = own_repo(Path.home() / "code" / "widgets")
    _write(repo / "IDEAS.md", "- [ ] an idea box\n")
    _obsidian(vault)
    texts = {i.text for i in mine_notes(_ctx(), [repo]).items}
    assert texts == {"a podcast", "tiny tool", "an idea box"}


def test_prefix_rules_anchor_to_line_start_and_later_is_not_a_section() -> None:
    vault = Path.home() / "v"
    _write(
        vault / "a.md",
        "I said TODO: not at start\n- TODO: bullet todo\n> TODO: quoted\n## Later today\n- I met Sam\n",
    )
    _obsidian(vault)
    assert [i.text for i in mine_notes(_ctx(), []).items] == ["bullet todo", "quoted"]


def test_next_section_ends_at_equal_or_higher_heading() -> None:
    vault = Path.home() / "v"
    _write(vault / "a.md", "## Next\n- one\n### This week\n- two\n## Other\n- three\n# Top\n- four\n")
    _obsidian(vault)
    assert sorted(i.text for i in mine_notes(_ctx(), []).items) == ["one", "two"]


def test_deadline_passing_mid_walk_stops(monkeypatch) -> None:
    vault = Path.home() / "v"
    for n in range(5):
        (vault / f"d{n}").mkdir(parents=True)
        (vault / f"d{n}" / "x.txt").write_text("x")
    _obsidian(vault)
    ctx = _ctx()
    visited: list[str] = []
    real_walk = os.walk

    def walk(root):
        for step in real_walk(root):
            visited.append(step[0])
            monkeypatch.setattr(notes_source.time, "monotonic", lambda: ctx.deadline + 1)
            yield step

    monkeypatch.setattr(notes_source.os, "walk", walk)
    mine_notes(ctx, [])
    assert len(visited) == 1


def test_root_under_dot_folder_skipped_but_claude_home_allowed() -> None:
    home = Path.home()
    _write(home / ".hidden" / "v" / "a.md", "- [ ] hidden vault\n")
    _write(home / ".claude" / "CLAUDE.md", "TODO: claude ok\n")
    _obsidian(home / ".hidden" / "v")
    assert [i.text for i in mine_notes(_ctx(), []).items] == ["claude ok"]


def test_memory_refs_never_spell_the_encoded_home() -> None:
    home = Path.home()
    encoded = encode_dirname(str(home / "code" / "app"))
    _write(home / ".claude" / "projects" / encoded / "memory" / "MEMORY.md", "- [ ] remember this\n")
    (item,) = mine_notes(_ctx(), []).items
    assert item.ref == "~/.claude/projects/-~-code-app/memory/MEMORY.md:1"
    assert encode_dirname(str(home)) not in item.ref + item.path


def test_many_memory_files_are_linear_and_counted_once() -> None:
    home = Path.home()

    def add(numbers: range) -> None:
        for n in numbers:
            _write(home / ".claude" / "projects" / f"p{n:04d}" / "memory" / "m.md", f"- [ ] memory {n}\n")

    add(range(500))
    first = home / ".claude" / "projects" / "p0000" / "memory" / "m.md"
    # The same file reached twice: ~/.claude/CLAUDE.md is a symlink to p0000's memory file.
    (home / ".claude" / "CLAUDE.md").symlink_to(first)
    _write(home / "notes" / "a.md", "- [ ] from notes\n")
    half = count_calls(lambda: note_roots(_ctx(), []))
    add(range(500, 1000))
    whole = count_calls(lambda: note_roots(_ctx(), []))
    assert whole < 2.5 * half, f"twice the memory files took {whole / half:.1f} times the calls"  # pairwise would be 4
    roots = note_roots(_ctx(), [])
    paths = [r for _, r in roots]
    assert len(paths) == 1001  # 1,000 memory files + ~/notes; the CLAUDE.md symlink is p0000's file again
    assert len({p.resolve() for p in paths}) == len(paths)
    report = mine_notes(_ctx(), [])
    texts = [i.text for i in report.items]
    assert len(texts) == len(set(texts)) == 1001
    assert report.counts["files"] == 1001
