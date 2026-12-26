"""``scoutctl action-items find``: look a task up without reading the backlog whole."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from scout.action_items import find as finder
from scout.action_items.cli import app
from scout.action_items.find import find, format_result

TODAY = dt.date(2026, 4, 15)
runner = CliRunner()

DAILY = """\
# Action Items — 2026-04-15

## 🔴 Urgent
- [ ] [#AB12] 🔴 **Approve the widgets invoice** — Priya asked Tuesday
  - Refs: PROJ-40

## ✅ Recently Completed
- [x] [#DN01] **Old invoice paid**
"""

BACKLOG = """\
# Backlog

## 🟡 To Do (soon)
- [ ] [#CD34] 🟡 **Review the gateway change** — [the change](https://github.com/example-org/gateway/pull/40)
  - Action: Review
  - > alex: ask Zoë first
- [ ] [#EF56] 🟡 **Order new badges** — see `[#AB12]`
  - _waiting on Alex_ for Zoë’s re‑order, badges#7, PROJ–77
- [ ] 🟡 **Untagged: book the invoices workshop**

```
- [ ] [#ZZ99] 🟡 **An example invoice in a code block**
```

## 🟢 Watching (no action yet)
- [ ] [#GH78] 🟢 **Gateway migration** — Refs example-org/gateway#401, PROJ-401
"""


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    items = tmp_path / "action-items"
    items.mkdir()
    (items / f"action-items-{TODAY}.md").write_text(DAILY, encoding="utf-8")
    (items / "backlog.md").write_text(BACKLOG, encoding="utf-8")
    return tmp_path


def _tags(vault: Path, *terms: str) -> list[str | None]:
    return [f.tag for f in find(terms, data_dir=vault, date=TODAY).found]


@pytest.mark.parametrize(
    ("term", "tags"),
    [
        ("invoice", ["AB12", None]),  # both files; a longer word too; never the fence or the ✅ row
        ("INVOICE priya", ["AB12"]),  # every word, any case, any order, anywhere in the block
        ("zoe gateway", ["CD34"]),  # accents don't count, and the lines under a task do
        ("example-org/gateway#40", ["CD34"]),  # the link's owner/repo#N, and never #401
        ("example-org/gateway#401", ["GH78"]),
        ("PROJ-40", ["AB12"]),  # never PROJ-401
        ("[#CD34]", ["CD34"]),
        ("#AB12", ["AB12", "EF56"]),  # the task and the one that mentions it
        ("example-org/badges#7", ["EF56"]),  # a task that names no owner
        ("other-org/gateway#401", []),  # never another owner's
        ("waiting alex", ["EF56"]),  # italics
        ("zoe's re-order PROJ-77", ["EF56"]),  # curly quotes, long and non-breaking dashes
        ("watching", []),  # a section heading is not a task's text
    ],
)
def test_what_a_term_finds(vault: Path, term: str, tags: list[str | None]) -> None:
    assert _tags(vault, term) == tags


def test_a_match_is_the_block_verbatim_where_it_stands(vault: Path) -> None:
    (hit,) = find(["CD34"], data_dir=vault, date=TODAY).found
    lines = BACKLOG.splitlines()
    assert hit.file == "action-items/backlog.md" and hit.section == "🟡 To Do (soon)"
    assert list(hit.lines) == lines[hit.start - 1 : hit.end] and len(hit.lines) == 3
    (untagged,) = find(["workshop"], data_dir=vault, date=TODAY).found
    assert untagged.lines == ("- [ ] 🟡 **Untagged: book the invoices workshop**",)  # no stand-in tag leaks out


def test_several_terms_are_several_searches_and_a_miss_is_named(vault: Path) -> None:
    result = find(["badges", "gateway", "nothing like this"], data_dir=vault, date=TODAY)
    assert [(f.tag, f.terms) for f in result.found] == [
        ("CD34", ("gateway",)),
        ("EF56", ("badges",)),
        ("GH78", ("gateway",)),
    ]
    assert result.unmatched == ["nothing like this"]
    assert "No open task matches: nothing like this\n" in format_result(result)


def test_every_open_task_can_be_found_by_its_own_first_line(vault: Path) -> None:
    """Zero loss: whatever the backlog holds open, a lookup reaches."""
    for line in (DAILY + BACKLOG.split("```")[0] + BACKLOG.split("```")[2]).splitlines():
        if line.startswith("- [ ]"):
            found = find([line.removeprefix("- [ ] ")], data_dir=vault, date=TODAY).found
            assert line in [f.lines[0] for f in found]


def test_what_does_not_fit_is_named_not_cut(vault: Path) -> None:
    rows = [f"- [ ] [#T{n:03d}] 🟡 **Common word {n}** {'x' * 400}" for n in range(100)]
    (vault / "action-items" / "backlog.md").write_text("\n".join(["## 🟡 To Do (soon)", *rows]), encoding="utf-8")
    result = find(["common"], data_dir=vault, date=TODAY)
    text = format_result(result)
    assert len(result.found) == 100
    assert len(text) < 30_000  # where Claude Code cuts a command's output
    assert "more matched and did not fit" in text
    assert all(f"[#T{n:03d}]" in text for n in range(100))


def test_the_names_of_what_does_not_fit_stay_inside_the_limit_too(vault: Path) -> None:
    rows = [f"- [ ] [#T{n:04d}] 🟡 **Common word {n}** {'x' * 400}" for n in range(1500)]
    (vault / "action-items" / "backlog.md").write_text("\n".join(["## 🟡 To Do (soon)", *rows]), encoding="utf-8")
    text = format_result(find(["common", "word " + "y" * 200, "common word"], data_dir=vault, date=TODAY))
    assert len(text) < 30_000
    assert "· matches common, common word\n" in text and "more, not named here" in text


def test_missing_files_hold_nothing_and_an_unreadable_one_is_an_error(tmp_path: Path) -> None:
    args = ["find", "gateway", "--date", TODAY.isoformat(), "--data-dir", str(tmp_path)]
    out = runner.invoke(app, args)
    assert out.exit_code == 0 and "no daily file and no backlog" in out.output
    (tmp_path / "action-items").mkdir()
    (tmp_path / "action-items" / "backlog.md").write_bytes(b"\xff\xfe\x00bad")
    out = runner.invoke(app, args)
    assert out.exit_code == 2 and "cannot check" in out.output


@pytest.mark.parametrize("term", ["", "  ", "[]"])
def test_an_empty_term_is_refused(vault: Path, term: str) -> None:
    out = runner.invoke(app, ["find", term, "--date", TODAY.isoformat(), "--data-dir", str(vault)])
    assert out.exit_code == 2 and "nothing to look for" in out.output


def test_json_has_every_match(vault: Path) -> None:
    out = runner.invoke(
        app, ["find", "gateway", "nope", "--json", "--date", TODAY.isoformat(), "--data-dir", str(vault)]
    )
    data = json.loads(out.output)
    assert [f["tag"] for f in data["found"]] == ["CD34", "GH78"] and data["unmatched"] == ["nope"]
    assert data["found"][0]["text"].startswith("- [ ] [#CD34]") and data["found"][0]["start_line"] == 4
    assert data["searched"] == [
        {"file": f"action-items/action-items-{TODAY}.md", "open_tasks": 1},
        {"file": "action-items/backlog.md", "open_tasks": 4},
    ]


def test_find_writes_nothing(vault: Path) -> None:
    before = {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()}
    assert runner.invoke(app, ["find", "x", "--date", TODAY.isoformat(), "--data-dir", str(vault)]).exit_code == 0
    assert {p: p.read_bytes() for p in vault.rglob("*") if p.is_file()} == before


def test_the_output_limit_is_inside_claude_codes() -> None:
    assert finder.MAX_CHARS <= 25_000
