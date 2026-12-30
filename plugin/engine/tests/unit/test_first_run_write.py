from __future__ import annotations

import hashlib
import json
import re
import shutil
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from importlib.resources import files
from pathlib import Path
from typing import Any

import pytest
import yaml

from scout.action_items.parser import parse_file
from scout.first_run import write
from scout.first_run.claude import Briefing, Entry
from scout.first_run.model import Item, SourceReport
from scout.first_run.write import MARKER, TargetRefused, TargetState, WriteResult, target_state, write_vault
from scout.scripts.bootstrap_auto import AutoAction, detect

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
    todo_refs = " ".join(next(i for t, i in by_title.items() if t.startswith("Why")).details)
    assert "Refs: session abc · branch feat/login" in todo_refs  # R11: the spec's ` · ` separator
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
    pages = sorted((vault / "knowledge-base" / "work" / "projects").glob("*/*.md"))
    assert {p.parent.name for p in pages} == {"example-org-app", "notes", "docs"}
    for p in pages:
        fm = _frontmatter(p)
        assert set(required) <= set(fm)
        assert fm["type"] == "project" and fm["status"] == "active" and fm["priority"] == "medium"
        assert p.stem == p.parent.name
    assert (
        _frontmatter(vault / "knowledge-base/work/projects/example-org-app/example-org-app.md")["repo"]
        == "example-org/app"
    )
    assert "repo" not in _frontmatter(vault / "knowledge-base/work/projects/notes/notes.md")  # not from a git item
    assert "repo" not in _frontmatter(vault / "knowledge-base/work/projects/docs/docs.md")
    assert not list(vault.rglob("index.md"))
    app = (vault / "knowledge-base/work/projects/example-org-app/example-org-app.md").read_text(encoding="utf-8")
    assert "## What it is\n\nThe app. It has a retry bug." in app
    assert "## Open threads" in app and "app/src/x.py:12" in app and "## Sources" in app
    docs = (vault / "knowledge-base/work/projects/docs/docs.md").read_text(encoding="utf-8")
    assert "Seen in your recent work; Scout will fill this in once it runs." in docs
    index = (vault / "knowledge-base/work/projects/projects.md").read_text(encoding="utf-8")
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
    dirs = sorted(p.name for p in (vault / "knowledge-base" / "work" / "projects").iterdir() if p.is_dir())
    assert dirs == ["app", "app-2", "misc", "projects-2"]
    stems = [p.stem for p in vault.rglob("*.md")]
    assert stems.count("projects") == 1  # bare [[projects]] stays unambiguous


def test_only_a_valid_marker_makes_a_folder_ours(tmp_path: Path) -> None:
    cases = {
        "valid": ('{"schema_version": 1}', TargetState.OURS),
        "empty": ("{}", TargetState.FOREIGN),
        "list": ("[1]", TargetState.FOREIGN),
        "garbage": ("not json", TargetState.FOREIGN),
    }
    for name, (body, state) in cases.items():
        d = tmp_path / name
        d.mkdir()
        (d / MARKER).write_text(body, encoding="utf-8")
        assert write.target_state(d) is state, body
        assert write.is_try_marker(d / MARKER) is (state is TargetState.OURS)
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / MARKER).symlink_to(tmp_path / "valid" / MARKER)
    assert write.target_state(linked) is TargetState.FOREIGN


def test_every_seeded_page_stem_is_reserved() -> None:
    templates = Path(__file__).resolve().parents[3] / "templates"
    assert templates.is_dir()
    stems = set()
    for p in templates.rglob("*"):
        name = p.name.removesuffix(".tmpl")
        if p.is_file() and name.endswith((".md", ".yaml")):
            stems.add(name.rsplit(".", 1)[0])
    assert stems, "no seeded pages found"
    assert stems <= write.RESERVED_SLUGS, sorted(stems - write.RESERVED_SLUGS)
    slugs = write._slug_map({"People", "schema", "Session Log"})
    assert slugs == {"People": "people-2", "schema": "schema-2", "Session Log": "session-log-2"}


def test_a_later_run_deletes_nothing_and_leaves_edits_alone(tmp_path: Path) -> None:
    """A project missing from a run may only be out of its window or behind a locked folder."""
    vault = tmp_path / "Scout"
    _write(vault)
    old_daily = vault / "action-items" / "action-items-2026-12-19.md"
    notes_page = vault / "knowledge-base/work/projects/notes/notes.md"
    app_page = vault / "knowledge-base/work/projects/example-org-app/example-org-app.md"
    app_page.write_text(app_page.read_text(encoding="utf-8") + "\nMy own note.\n", encoding="utf-8")
    before = {p: p.read_bytes() for p in (old_daily, notes_page, app_page)}
    keep = [i for i in _items() if i.project != "notes"]
    b = Briefing(focus=[Entry("Fix the retry loop", "", ("g1",))], todo=[], watching=[], summaries={}, by="local")
    second = _write(vault, now=DAY3, items=keep, briefing=b)
    assert {p: p.read_bytes() for p in before} == before
    assert (vault / "action-items" / "action-items-2026-12-21.md").exists()
    assert "[[notes]]" in (vault / write.PROJECTS_INDEX).read_text(encoding="utf-8")  # still reachable
    assert second.kept_edited == ["knowledge-base/work/projects/example-org-app/example-org-app.md"]
    # the edited page keeps its old recorded hash, so it is still seen as edited next time
    assert _write(vault, now=DAY3, items=keep, briefing=b).kept_edited == second.kept_edited
    # a page the user deleted is forgotten, and leaves the index
    notes_page.unlink()
    _write(vault, now=DAY3, items=keep, briefing=b)
    assert "[[notes]]" not in (vault / write.PROJECTS_INDEX).read_text(encoding="utf-8")
    assert "knowledge-base/work/projects/notes/notes.md" not in json.loads((vault / MARKER).read_text())["files"]


def test_claudes_summaries_outlive_a_run_without_claude(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    said = {"example-org/app": "Claude says: the retry work.", "Docs": "Claude says: the docs."}
    _write(vault, briefing=replace(_briefing(), summaries=said))
    fewer = [i for i in _items() if i.project != "Docs"]
    counted = dict.fromkeys(("example-org/app", "notes"), "2 items found.")
    for _ in range(2):  # and the run after that
        _write(vault, now=DAY3, items=fewer, briefing=replace(_briefing("local"), summaries=counted))
    projects = vault / "knowledge-base/work/projects"
    assert "Claude says: the retry work." in (projects / "example-org-app/example-org-app.md").read_text()
    assert "2 items found." in (projects / "notes/notes.md").read_text()  # Claude never said anything about this one
    index = (vault / write.PROJECTS_INDEX).read_text()
    assert "[[docs]] — Claude says: the docs." in index and "[[example-org-app]] — Claude says" in index
    newer = replace(_briefing(), summaries={"example-org/app": "Claude says: something newer."})
    _write(vault, now=DAY3, items=fewer, briefing=newer)
    assert "something newer" in (projects / "example-org-app/example-org-app.md").read_text()


@pytest.mark.parametrize("bad", [None, [], {"notes": "text"}, {"notes": {"project": 1, "text": "x"}}, {"notes": {}}])
def test_a_damaged_record_of_summaries_is_ignored(tmp_path: Path, bad: object) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    marker = json.loads((vault / MARKER).read_text())
    (vault / MARKER).write_text(json.dumps({**marker, "claude_summaries": bad}))
    _write(vault, now=DAY3, briefing=replace(_briefing("local"), summaries={"notes": "1 item found."}))
    assert "1 item found." in (vault / "knowledge-base/work/projects/notes/notes.md").read_text()


def test_unrecorded_file_is_never_overwritten(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    (vault / MARKER).unlink()
    # a marker-less dir is foreign; put the marker back without the page's record
    marker_text = json.dumps({"schema_version": 1, "files": {}, "engine_version": "1", "created_at": "x"})
    (vault / MARKER).write_text(marker_text, encoding="utf-8")
    page = vault / "knowledge-base/work/projects/example-org-app/example-org-app.md"
    page.write_text("mine\n", encoding="utf-8")
    res = _write(vault)
    assert page.read_text(encoding="utf-8") == "mine\n"
    assert "knowledge-base/work/projects/example-org-app/example-org-app.md" in res.kept_edited
    assert (
        "knowledge-base/work/projects/example-org-app/example-org-app.md"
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
    (vault / "knowledge-base" / "work" / "projects" / "docs").rename(tmp_path / "moved")
    (vault / "knowledge-base" / "work" / "projects" / "docs").symlink_to(outside, target_is_directory=True)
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
    _write(tmp_path / "v2")
    assert json.loads((tmp_path / "v2" / MARKER).read_text())["local_only"] is False


def test_render_project_caps_threads_and_neutralises() -> None:
    items = [_item(f"i{n}", "p", "note_line", f"thread {n} [[x]] `c`", f"f.md:{n}", days=n) for n in range(15)]
    text = write.render_project("p", None, items, day=DAY1.date())
    assert text.count("\n- thread ") == 10
    assert "[[" not in text and "`" not in text
    assert "f.md:0" in text and "f.md:14" not in text  # newest first


def test_inline_strips_control_and_bidi_characters() -> None:
    out = write._inline("ok\x1b]0;pwned\x07 \x1b[2J\u202eevil\u2066x\u2069\x85")
    assert not re.search(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]", out)
    assert "ok" in out and "evil" in out


def _crash_on(monkeypatch: pytest.MonkeyPatch, nth: int) -> None:
    real = write.atomic_write_text
    calls = {"n": 0}

    def flaky(path: Path | str, text: str, **kw: object) -> None:
        if Path(path).name != MARKER:
            calls["n"] += 1
            if calls["n"] == nth:
                raise OSError("disk full")
        real(path, text, **kw)  # type: ignore[arg-type]

    monkeypatch.setattr(write, "atomic_write_text", flaky)


def _assert_complete(vault: Path, res: WriteResult) -> None:
    marker = json.loads((vault / MARKER).read_text(encoding="utf-8"))
    assert res.kept_edited == []
    assert marker["pending"] == {}
    expect = {"action-items/action-items-2026-12-19.md", "knowledge-base/work/projects/projects.md"}
    expect |= {f"knowledge-base/work/projects/{s}/{s}.md" for s in ("example-org-app", "notes", "docs")}
    assert set(marker["files"]) == expect
    for rel, digest in marker["files"].items():
        assert digest == hashlib.sha256((vault / rel).read_bytes()).hexdigest()


@pytest.mark.parametrize("nth", [1, 3, 5])
def test_crash_midway_on_new_folder_recovers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, nth: int) -> None:
    vault = tmp_path / "Scout"
    with monkeypatch.context() as m:
        _crash_on(m, nth)
        with pytest.raises(OSError):
            _write(vault)
    assert write.target_state(vault) is TargetState.OURS
    _assert_complete(vault, _write(vault))


def test_crash_midway_on_existing_folder_recovers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    changed = Briefing(
        focus=[Entry("Fix the retry loop", "", ("g1",))], todo=[], watching=[], summaries={"notes": "New."}, by="claude"
    )
    with monkeypatch.context() as m:
        _crash_on(m, 3)
        with pytest.raises(OSError):
            _write(vault, briefing=changed)
    res = _write(vault, briefing=changed)
    _assert_complete(vault, res)
    assert "New." in (vault / "knowledge-base/work/projects/notes/notes.md").read_text(encoding="utf-8")


def test_tampered_marker_paths_are_ignored(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    victim = tmp_path / "x"
    victim.write_text("keep", encoding="utf-8")
    marker = json.loads((vault / MARKER).read_text(encoding="utf-8"))
    digest = hashlib.sha256(b"keep").hexdigest()
    marker["files"]["../x"] = digest
    marker["files"]["/etc/x"] = digest
    marker["pending"] = {"../x": digest}
    (vault / MARKER).write_text(json.dumps(marker), encoding="utf-8")
    _write(vault, now=DAY3)
    assert victim.read_text(encoding="utf-8") == "keep"
    files = json.loads((vault / MARKER).read_text(encoding="utf-8"))["files"]
    assert "../x" not in files and "/etc/x" not in files


def test_recorded_file_turned_symlink_is_left_alone(tmp_path: Path) -> None:
    vault = tmp_path / "Scout"
    _write(vault)
    target = tmp_path / "secret.txt"
    target.write_text("secret", encoding="utf-8")
    page = vault / "knowledge-base/work/projects/notes/notes.md"
    page.unlink()
    page.symlink_to(target)
    # This page's link points at a byte-identical copy, so a check that followed the link would take it for the
    # recorded file and write to it.
    docs = vault / "knowledge-base/work/projects/docs/docs.md"
    twin = tmp_path / "docs-twin.md"
    twin.write_bytes(docs.read_bytes())
    docs.unlink()
    docs.symlink_to(twin)
    before = twin.read_bytes()
    res = _write(vault, now=DAY3)
    assert target.read_text(encoding="utf-8") == "secret"
    assert twin.read_bytes() == before and page.is_symlink() and docs.is_symlink()
    assert "knowledge-base/work/projects/notes/notes.md" in res.kept_edited
    assert "knowledge-base/work/projects/docs/docs.md" in res.kept_edited


def test_naive_now_is_rejected_and_caps_hold(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        _write(tmp_path / "a", now=datetime(2026, 12, 18, 12, 0))
    items = [_item(f"i{n}", "p", "todo", f"task {n}", f"r{n}") for n in range(30)]
    b = Briefing(
        focus=[Entry(f"f{n}", "", (f"i{n}",)) for n in range(8)],
        todo=[Entry(f"t{n}", "", (f"i{n + 8}",)) for n in range(15)],
        watching=[Entry(f"w{n}", "", (f"i{n + 23}",)) for n in range(6)],
        summaries={},
        by="local",
    )
    vault = tmp_path / "b"
    _write(vault, items=items, briefing=b)
    tasks = [
        i for i in parse_file(vault / "action-items" / "action-items-2026-12-19.md") if "Run notes" not in i.section
    ]
    assert len(tasks) == 5 + 10 + 3


def _tree(vault: Path) -> dict[str, bytes]:
    return {str(p.relative_to(vault)): p.read_bytes() for p in sorted(vault.rglob("*")) if p.is_file()}


def _again(vault: Path, briefing: Briefing, *, now: datetime = DAY1, **kw: Any) -> WriteResult:
    args: dict[str, Any] = {"items": _items(), "reports": _reports(), **kw}
    return write_vault(vault, briefing, args["items"], args["reports"], now=now, tz=TZ, engine_version="9.9.9")


def test_a_local_briefing_keeps_todays_claude_briefing(tmp_path: Path) -> None:
    """Whether Claude couldn't be used or --local-only was asked for: Claude's briefing of the day stays."""
    vault = tmp_path / "v"
    _write(vault)
    before = _tree(vault)
    result = _again(vault, _briefing("local"), items=_items()[:1])
    assert result.kept_briefing and not (result.written or result.kept_edited)
    assert _tree(vault) == before


@pytest.mark.parametrize(
    ("first", "second", "now"),
    [
        ("claude", "claude", DAY1),  # a newer Claude briefing
        ("local", "local", DAY1),  # nothing better to keep
        ("claude", "local", DAY3),  # another day needs its own file
    ],
    ids=["claude-again", "both-local", "next-day"],
)
def test_otherwise_a_second_run_refreshes_the_folder(tmp_path: Path, first: str, second: str, now: datetime) -> None:
    vault = tmp_path / "v"
    _write(vault, briefing=_briefing(first))
    result = _again(vault, _briefing(second), now=now)
    assert not result.kept_briefing and any(rel.startswith("action-items/") for rel in result.written)


def test_a_killed_first_marker_write_does_not_lose_the_folder(tmp_path: Path) -> None:
    vault = tmp_path / "v"
    vault.mkdir()
    temp = vault / f".{MARKER}.0123456789ab.tmp"
    temp.write_text('{"schema')
    assert target_state(vault) is TargetState.NEW
    assert detect(vault).action is AutoAction.INSTALL  # setup takes it too
    _write(vault)
    assert not temp.exists() and target_state(vault) is TargetState.OURS

    other = tmp_path / "w"
    other.mkdir()
    (other / temp.name).symlink_to(tmp_path)
    assert target_state(other) is TargetState.FOREIGN
    (other / temp.name).unlink()
    (other / ".something.0123456789ab.tmp").write_text("mine")
    assert target_state(other) is TargetState.FOREIGN


# --- a page belongs to one project ------------------------------------------------------------------------------------


def _pages(vault: Path) -> dict[str, str]:
    projects = vault / "knowledge-base" / "work" / "projects"
    return {p.parent.name: p.read_text() for p in projects.glob("*/*.md")}


@pytest.mark.parametrize("second", ["my-app", "my app"])
def test_a_page_never_passes_to_another_project(tmp_path: Path, second: str) -> None:
    vault = tmp_path / "v"
    first = [_item("s1", "my app", "session_ask", "ALPHA work", "a"), _item("s2", "my-app", "session_ask", "BETA", "b")]
    _write(vault, items=first, briefing=_briefing("local"))
    pages = _pages(vault)
    assert "ALPHA" in pages["my-app"] and "BETA" in pages["my-app-2"]
    only = [i for i in first if i.project == second]
    result = _write(vault, now=DAY3, items=only, briefing=_briefing("local"))
    pages = _pages(vault)
    assert "ALPHA" in pages["my-app"] and "BETA" in pages["my-app-2"]  # each kept its own page, neither was rewritten
    assert len(result.written) == 3  # the day, the index and the one project's own page
    marker = json.loads((vault / MARKER).read_text())
    assert marker["slugs"] == {"my app": "my-app", "my-app": "my-app-2"}


def test_a_new_project_never_takes_a_recorded_page(tmp_path: Path) -> None:
    vault = tmp_path / "v"
    _write(vault, items=[_item("s1", "Notes!", "session_ask", "ALPHA", "a")], briefing=_briefing("local"))
    _write(vault, now=DAY3, items=[_item("s2", "notes", "session_ask", "BETA", "b")], briefing=_briefing("local"))
    pages = _pages(vault)
    assert "ALPHA" in pages["notes"] and "BETA" in pages["notes-2"]


@pytest.mark.parametrize(
    "slugs",
    [
        {"Notes!": "notes", "other": "notes"},  # one page claimed twice
        {"Notes!": "../escape"},  # not a page name
        {"Notes!": "projects"},  # a reserved name
        "not a mapping",
    ],
)
def test_a_damaged_record_of_page_names_is_ignored(tmp_path: Path, slugs: object) -> None:
    vault = tmp_path / "v"
    _write(vault, items=[_item("s1", "Notes!", "session_ask", "ALPHA", "a")], briefing=_briefing("local"))
    marker = json.loads((vault / MARKER).read_text())
    marker["slugs"] = slugs
    (vault / MARKER).write_text(json.dumps(marker))
    _write(vault, now=DAY3, items=[_item("s1", "Notes!", "session_ask", "ALPHA", "a")], briefing=_briefing("local"))
    assert not (vault / "knowledge-base" / "work" / "projects" / "escape").exists()
    assert "ALPHA" in _pages(vault)["notes"]


def test_claudes_summary_stays_with_its_project(tmp_path: Path) -> None:
    vault = tmp_path / "v"
    items = [_item("s1", "my app", "session_ask", "ALPHA", "a"), _item("s2", "my-app", "session_ask", "BETA", "b")]
    said = Briefing([], [], [], {"my app": "About ALPHA.", "my-app": "About BETA."}, "claude")
    _write(vault, items=items, briefing=said)
    _write(vault, now=DAY3, items=items[1:], briefing=_briefing("local"))
    pages = _pages(vault)
    assert "About ALPHA." in pages["my-app"] and "About BETA." in pages["my-app-2"]


# --- something in the way -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("where", ["knowledge-base/work/projects/docs", "action-items", "knowledge-base"])
def test_a_file_where_a_folder_belongs_is_found_before_anything_is_written(tmp_path: Path, where: str) -> None:
    vault = tmp_path / "v"
    _write(vault, briefing=_briefing("local"))
    shutil.rmtree(vault / where)
    (vault / where).write_text("mine\n")
    before = _tree(vault)
    with pytest.raises(TargetRefused) as refused:
        write.check_target(vault, _items(), now=DAY3, tz=TZ)
    assert refused.value.blocked == where
    with pytest.raises(TargetRefused):
        _write(vault, now=DAY3)
    assert _tree(vault) == before and (vault / where).read_text() == "mine\n"
