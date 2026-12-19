from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path

import pytest
import yaml

from scout.action_items.parser import parse_file
from scout.first_run import write
from scout.first_run.claude import Briefing, Entry
from scout.first_run.model import Item, SourceReport
from scout.first_run.write import MARKER, TargetRefused, TargetState, WriteResult, write_vault

TZ = timezone(timedelta(hours=1), "CET")
DAY1 = datetime(2026, 12, 18, 23, 30, tzinfo=UTC)  # 00:30 CET on the 19th: the local date wins
DAY3 = datetime(2026, 12, 21, 10, 0, tzinfo=UTC)
WIKILINK = re.compile(r"\[\[([^\]]*)\]\]")


def _item(id_: str, project: str, kind: str, text: str, ref: str, days: float = 1.0) -> Item:
    return Item(
        project=project,
        kind=kind,  # type: ignore[arg-type]
        text=text,
        ref=ref,
        at=DAY1 - timedelta(days=days),
        path=f"/x/{id_}",
        id=id_,
    )


def _items() -> list[Item]:
    return [
        _item("g1", "example-org/app", "todo", "Fix the retry loop", "app/src/x.py:12"),
        _item("g2", "example-org/app", "branch", "Finish feat/login", "branch feat/login"),
        _item("s1", "notes", "session_ask", "Why [[Evil]] ](x) `tick` | bar **bold** ~~strike~~ ?", "session abc"),
        _item("n1", "notes", "note_line", "Call Alex about the plan", "notes/plan.md:3", days=20),
        _item("c1", "Docs", "checkbox", "Update the README", "docs/README.md:9"),
    ]


def _briefing(by: str = "claude") -> Briefing:
    return Briefing(
        focus=[Entry("Fix the retry loop", "It fails on timeout.", ("g1",))],
        todo=[
            Entry("Why [[Evil]] ](x) `tick` | bar **bold** ~~strike~~ ?", "see [[also]] | here", ("s1", "g2")),
            Entry("Update the README", "", ("c1",)),
        ],
        watching=[Entry("Call Alex about the plan", "Old note.", ("n1",))],
        summaries={"example-org/app": "The app. It has a retry bug.", "notes": "Scratch notes."},
        by=by,  # type: ignore[arg-type]
    )


def _reports() -> list[SourceReport]:
    return [
        SourceReport("sessions", [], {"files": 3, "items": 1}),
        SourceReport("git", [], {"repos": 1, "items": 2}),
    ]


def _write(vault: Path, now: datetime = DAY1, items: list[Item] | None = None, briefing: Briefing | None = None):
    return write_vault(
        vault,
        briefing or _briefing(),
        items if items is not None else _items(),
        _reports(),
        now=now,
        tz=TZ,
        engine_version="9.9.9",
    )


def _tree(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _frontmatter(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    return yaml.safe_load(text.split("---\n", 2)[1])


def test_daily_file_parses_and_has_refs(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    daily = vault / "action-items" / "action-items-2026-12-19.md"
    text = daily.read_text(encoding="utf-8")
    assert text.startswith("# Action Items — 2026-12-19\n")
    heads = [ln for ln in text.splitlines() if ln.startswith("## ")]
    assert heads == ["## 💡 Today's Focus", "## 🟡 To Do", "## 🟢 Watching", "## 🪵 Run notes & connector availability"]
    parsed = parse_file(daily)
    tasks = [i for i in parsed if "Run notes" not in i.section]
    assert len(tasks) == 1 + 2 + 1  # focus + todo + watching, nothing else
    assert all(i.raw_line.lstrip().startswith("- [ ] [#") for i in tasks)
    tags = [i.short_prefix for i in tasks]
    assert all(tags) and len(set(tags)) == len(tags)
    assert all(any(d.startswith("- Refs:") for d in i.details) for i in tasks)
    assert {i.status for i in tasks} <= {"open", "watching"}
    by_title = {i.title.split(" — ")[0]: i for i in tasks}
    refs = " ".join(by_title["Fix the retry loop"].details)
    assert "app/src/x.py:12" in refs
    # item-derived text can't smuggle markdown: the only wikilinks are the renderer's own slugs
    slugs = {"example-org-app", "notes", "docs"}
    assert set(WIKILINK.findall(text)) <= slugs
    assert "~~" not in text and "](" not in text and "`" not in text
    notes = [i for i in parsed if "Run notes" in i.section]
    assert len(notes) == 1
    assert "(first look) — 5 items from your Mac" in notes[0].raw_line
    assert "2026-12-19 00:30 CET" in notes[0].raw_line
    assert "Connectors: none yet — run scoutctl setup to connect calendar, email, Slack and tickets." in text


def test_empty_sections_keep_headings_without_placeholders(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    b = Briefing(focus=[Entry("Only one", "", ("g1",))], todo=[], watching=[], summaries={}, by="local")
    _write(vault, briefing=b)
    text = (vault / "action-items" / "action-items-2026-12-19.md").read_text(encoding="utf-8")
    assert "## 🟡 To Do\n\n## 🟢 Watching\n\n## 🪵" in text
    assert text.count("- [ ]") == 1
    assert "(none)" not in text and "Nothing" not in text


def test_project_pages_have_schema_frontmatter(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    schema = yaml.safe_load(files("scout").joinpath("kb", "schema.yaml").read_text(encoding="utf-8"))
    required = schema["entity_types"]["project"]["properties"]["required"]
    pages = sorted((vault / "knowledge-base" / "projects").glob("*/*.md"))
    assert {p.parent.name for p in pages} == {"example-org-app", "notes", "docs"}
    for p in pages:
        fm = _frontmatter(p)
        assert set(required) <= set(fm)
        assert fm["type"] == "project" and fm["status"] == "active" and fm["priority"] == "medium"
        assert p.stem == p.parent.name
    assert (
        _frontmatter(vault / "knowledge-base/projects/example-org-app/example-org-app.md")["repo"] == "example-org/app"
    )
    assert "repo" not in _frontmatter(vault / "knowledge-base/projects/notes/notes.md")  # not from a git item
    assert "repo" not in _frontmatter(vault / "knowledge-base/projects/docs/docs.md")
    assert not list(vault.rglob("index.md"))
    app = (vault / "knowledge-base/projects/example-org-app/example-org-app.md").read_text(encoding="utf-8")
    assert "## What it is\n\nThe app. It has a retry bug." in app
    assert "## Open threads" in app and "app/src/x.py:12" in app and "## Sources" in app
    docs = (vault / "knowledge-base/projects/docs/docs.md").read_text(encoding="utf-8")
    assert "Seen in your recent work; Scout will fill this in once it runs." in docs
    index = (vault / "knowledge-base/projects/projects.md").read_text(encoding="utf-8")
    assert "- [[example-org-app]] — The app." in index and "- [[notes]] — Scratch notes." in index
    for p in vault.rglob("*.md"):
        assert set(WIKILINK.findall(p.read_text(encoding="utf-8"))) <= {"example-org-app", "notes", "docs"}


def test_slug_collisions_and_reserved_names(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    items = [
        _item("a", "App", "todo", "one", "r1"),
        _item("b", "app", "todo", "two", "r2"),
        _item("c", "projects", "todo", "three", "r3"),
        _item("d", "???", "todo", "four", "r4"),
    ]
    b = Briefing(focus=[Entry("Four things", "", ("a", "b", "c", "d"))], todo=[], watching=[], summaries={}, by="local")
    _write(vault, items=items, briefing=b)
    dirs = sorted(p.name for p in (vault / "knowledge-base" / "projects").iterdir() if p.is_dir())
    assert dirs == ["app", "app-2", "misc", "projects-2"]
    stems = [p.stem for p in vault.rglob("*.md")]
    assert stems.count("projects") == 1  # bare [[projects]] stays unambiguous


def test_rerun_keeps_edits_and_removes_stale(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    first = _write(vault)
    old_daily = vault / "action-items" / "action-items-2026-12-19.md"
    assert old_daily.exists() and "action-items/action-items-2026-12-19.md" in first.written
    notes_page = vault / "knowledge-base/projects/notes/notes.md"
    app_page = vault / "knowledge-base/projects/example-org-app/example-org-app.md"
    app_page.write_text(app_page.read_text(encoding="utf-8") + "\nMy own note.\n", encoding="utf-8")
    keep = [i for i in _items() if i.project != "notes"]
    b = Briefing(focus=[Entry("Fix the retry loop", "", ("g1",))], todo=[], watching=[], summaries={}, by="local")
    second = _write(vault, now=DAY3, items=keep, briefing=b)
    assert not old_daily.exists()
    assert (vault / "action-items" / "action-items-2026-12-21.md").exists()
    assert "action-items/action-items-2026-12-19.md" in second.removed
    assert not notes_page.exists() and not notes_page.parent.exists()
    assert "knowledge-base/projects/notes/notes.md" in second.removed
    assert "My own note." in app_page.read_text(encoding="utf-8")
    assert second.kept_edited == ["knowledge-base/projects/example-org-app/example-org-app.md"]
    marker = json.loads((vault / MARKER).read_text(encoding="utf-8"))
    assert "action-items/action-items-2026-12-21.md" in marker["files"]
    assert "action-items/action-items-2026-12-19.md" not in marker["files"]
    assert "knowledge-base/projects/notes/notes.md" not in marker["files"]
    # the kept page keeps its old recorded hash, so it is still seen as edited next time
    third = _write(vault, now=DAY3, items=keep, briefing=b)
    assert third.kept_edited == ["knowledge-base/projects/example-org-app/example-org-app.md"]


def test_unrecorded_file_is_never_overwritten(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    (vault / MARKER).unlink()
    # a marker-less dir is foreign; put the marker back without the page's record
    marker_text = json.dumps({"schema_version": 1, "files": {}, "engine_version": "1", "created_at": "x"})
    (vault / MARKER).write_text(marker_text, encoding="utf-8")
    page = vault / "knowledge-base/projects/example-org-app/example-org-app.md"
    page.write_text("mine\n", encoding="utf-8")
    res = _write(vault)
    assert page.read_text(encoding="utf-8") == "mine\n"
    assert "knowledge-base/projects/example-org-app/example-org-app.md" in res.kept_edited
    assert (
        "knowledge-base/projects/example-org-app/example-org-app.md"
        not in json.loads((vault / MARKER).read_text())["files"]
    )


def test_write_refuses_foreign_targets(tmp_path: Path) -> None:
    installed = tmp_path / "installed"
    installed.mkdir()
    (installed / MARKER).write_text("{}", encoding="utf-8")
    (installed / "scout-config.yaml").write_text("x: 1\n", encoding="utf-8")
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / MARKER).write_text("{}", encoding="utf-8")
    (state_dir / ".scout-state").mkdir()
    stray = tmp_path / "stray"
    stray.mkdir()
    (stray / "notes.txt").write_text("hi", encoding="utf-8")
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    afile = tmp_path / "afile"
    afile.write_text("x", encoding="utf-8")
    bad_marker = tmp_path / "bad_marker"
    bad_marker.mkdir()
    (bad_marker / MARKER).write_text("not json", encoding="utf-8")
    cases = [
        (installed, TargetState.INSTALLED),
        (state_dir, TargetState.INSTALLED),
        (stray, TargetState.FOREIGN),
        (link, TargetState.FOREIGN),
        (afile, TargetState.FOREIGN),
        (bad_marker, TargetState.FOREIGN),
    ]
    for target, state in cases:
        before = _tree(tmp_path)
        with pytest.raises(TargetRefused) as ei:
            _write(target)
        assert ei.value.state is state, target
        assert _tree(tmp_path) == before, target
        assert not any(real.iterdir())


def test_target_state_new_ignores_finder_metadata(tmp_path: Path) -> None:
    assert write.target_state(tmp_path / "missing") is TargetState.NEW
    d = tmp_path / "d"
    d.mkdir()
    assert write.target_state(d) is TargetState.NEW
    for name in (".DS_Store", ".localized", "Icon\r"):
        (d / name).write_text("", encoding="utf-8")
    assert write.target_state(d) is TargetState.NEW
    _write(d)
    assert write.target_state(d) is TargetState.OURS
    _write(d)  # a second run on our own folder is fine


def test_planted_symlinked_subfolder_is_refused(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    outside = tmp_path / "outside"
    outside.mkdir()
    (vault / "knowledge-base" / "projects" / "docs").rename(tmp_path / "moved")
    (vault / "knowledge-base" / "projects" / "docs").symlink_to(outside, target_is_directory=True)
    with pytest.raises(TargetRefused):
        _write(vault, now=DAY3)
    assert not any(outside.iterdir())


def test_marker_shape(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    res = _write(vault, briefing=_briefing("local"))
    assert isinstance(res, WriteResult)
    marker = json.loads((vault / MARKER).read_text(encoding="utf-8"))
    assert marker["schema_version"] == 1
    assert marker["engine_version"] == "9.9.9"
    assert marker["local_only"] is True
    assert marker["created_at"].startswith("2026-12-18T23:30")
    assert marker["counts"] == {"sessions": {"files": 3, "items": 1}, "git": {"repos": 1, "items": 2}}
    assert sorted(marker["files"]) == sorted(res.written)
    for rel, digest in marker["files"].items():
        assert digest == hashlib.sha256((vault / rel).read_bytes()).hexdigest()
    assert MARKER not in marker["files"]
    assert json.loads(_write(tmp_path / "v2").written and (tmp_path / "v2" / MARKER).read_text())["local_only"] is False


def test_render_project_caps_threads_and_neutralises() -> None:
    items = [_item(f"i{n}", "p", "note_line", f"thread {n} [[x]] `c`", f"f.md:{n}", days=n) for n in range(15)]
    text = write.render_project("p", None, items, day=DAY1.date())
    assert text.count("\n- thread ") == 10
    assert "[[" not in text and "`" not in text
    assert "f.md:0" in text and "f.md:14" not in text  # newest first
