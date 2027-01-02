"""Which sections of its brain file a run read, from its transcript (#930; scout/brain_reads.py)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import brain_reads, cli, jsonl_log
from scout.scripts.bootstrap import BootstrapConfig, _assemble
from scout.scripts.phase_assembly import parse_phase_file

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
RUN_ID = "run-0001-test"
NAME = "scout-morning-briefing-2026-12-22"
STARTED = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)

CORE = """\
---
phase: core
name: rules
slot: setup
---

## Weekend Scope

one
two

```bash
## not a heading
```

## {{USER_NAME}}'s Move

three

#### Detail

four
"""
SLACK = """\
---
phase: connector
name: slack
slot: query
---

## Slack

### Rules

query rules

---
phase: connector
name: slack
slot: outbound-scan
---

## Slack Outbound

### Rules

outbound rules
"""
BRAIN = """\
# SKILL

**BASE_DIR:** `/vault`

## Weekend Scope

one
two

```bash
## not a heading
```

## Alex's Move

three

#### Detail

four

## Secret Project Falcon

the owner's own rule
and another

## Slack Outbound

### Rules

outbound rules
"""
LINES = BRAIN.rstrip("\n").split("\n")


@pytest.fixture()
def phases(tmp_path: Path) -> Path:
    root = tmp_path / "phases"
    (root / "core").mkdir(parents=True)
    (root / "connectors").mkdir()
    (root / "core" / "rules.md").write_text(CORE, encoding="utf-8")
    (root / "connectors" / "slack.md").write_text(SLACK, encoding="utf-8")
    (root / "connectors" / "zz-broken.md").write_text("---\nphase: [\n---\nx\n", encoding="utf-8")
    return root


class Session:
    """A vault with a brain file, and a transcript written a row at a time."""

    def __init__(self, tmp_path: Path) -> None:
        self.home = tmp_path / "home"
        self.vault = tmp_path / "Scout"
        self.vault.mkdir()
        self.brain = self.vault / "SKILL.md"
        self.brain.write_text(BRAIN, encoding="utf-8")
        self.folder = self.home / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(self.vault))
        self.folder.mkdir(parents=True)
        self.path = self.folder / "session-a.jsonl"
        self.n = 0
        self.title()

    @property
    def sha(self) -> str:
        return hashlib.sha256(self.brain.read_bytes()).hexdigest()

    def subagent(self) -> Path:
        path = self.folder / self.path.stem / "subagents" / "agent-1.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def add(self, row: dict[str, Any], path: Path | None = None) -> None:
        path = path or self.path
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        os.utime(path, (STARTED.timestamp() + 600,) * 2)

    def title(self, name: str = NAME) -> None:
        self.add({"type": "custom-title", "customTitle": name})

    def use(
        self,
        tool: str,
        given: dict[str, Any],
        result: Any = "ok",
        *,
        detail: Any = None,
        error: bool = False,
        answered: bool = True,
        path: Path | None = None,
        **row: Any,
    ) -> None:
        self.n += 1
        block = {"type": "tool_use", "id": f"toolu_{self.n}", "name": tool, "input": given}
        self.add({"type": "assistant", "cwd": str(self.vault), "message": {"content": [block]}, **row}, path)
        if answered:
            block = {"type": "tool_result", "tool_use_id": f"toolu_{self.n}", "content": result, "is_error": error}
            self.add({"type": "user", "message": {"content": [block]}, "toolUseResult": detail, **row}, path)

    def read(self, start: int = 1, end: int | None = None, *, file: str | None = None, **kw: Any) -> None:
        last = end or len(LINES)
        text = "\n".join(f"{n}\t{LINES[n - 1]}" for n in range(start, last + 1))
        self.use("Read", {"file_path": file or str(self.brain)}, text, **kw)

    def bash(self, command: str, **kw: Any) -> None:
        self.use("Bash", {"command": command}, "output", **kw)


@pytest.fixture()
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Session:
    monkeypatch.setenv("SCOUT_RUN_ID", RUN_ID)
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    return Session(tmp_path)


def _record(s: Session, phases: Path, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "name": NAME,
        "started": STARTED,
        "mode": "morning-briefing",
        "runner": "scout",
        "brain_sha256": s.sha if s.brain.exists() else None,
        "home": s.home,
        "phases": phases,
    }
    row = brain_reads.record(s.vault, **{**args, **kw})
    assert row is not None
    assert list(jsonl_log.read(brain_reads.log_path(s.vault)))[-1] == row
    return row


def _sections(row: dict[str, Any], file: int = 0) -> dict[str, list[int]]:
    return {name: counts for name, *counts in row["files"][file]["sections"]}


# ----- headings ---------------------------------------------------------------------------------------------------


def _config() -> BootstrapConfig:
    connectors = {
        s.requires
        for f in (PLUGIN_ROOT / "phases" / "connectors").glob("*.md")
        for s in parse_phase_file(f)
        if s.requires
    }
    return BootstrapConfig(
        vault=Path("/tmp/does-not-matter"),
        plugin_root=PLUGIN_ROOT,
        instance_name="TestScout",
        instance_name_lower="testscout",
        user_name="Test User",
        user_email="test@example.com",
        timezone="America/New_York",
        platform="macos",
        plugin_version="0.0.0",
        enabled_connectors=connectors,
        connector_inputs={},
        skip_jobs=True,
    )


@pytest.mark.parametrize("file", brain_reads.FILES)
def test_every_heading_of_a_stock_brain_file_gets_its_own_shipped_name(file: str) -> None:
    """Assembly keeps the phases' order, so a heading matched to the wrong phase would break it."""
    names = [h.name for h in brain_reads.shipped_headings()]
    assert len(names) == len(set(names))
    text = _assemble(_config(), file.removesuffix(".md"), custom={})
    got = brain_reads.outline(text, brain_reads.shipped_headings())
    assert got.others == 0 and None not in got.where
    order = [names.index(n) for n in dict.fromkeys(got.where) if n is not None][1:]  # the title is assembly's own
    assert order == sorted(order) and len(order) >= 20
    assert not any("Test User" in str(n) for n in got.where)


def test_only_sections_of_a_run_on_this_computer_are_named(phases: Path) -> None:
    """A section for a run on Agnes only can carry the same heading as the one a run here gets (#1209)."""
    before = [h.name for h in brain_reads.shipped_headings(phases)]
    for name, runs_in, body in (("aa", "[agnes]", "## Slack\n\n### Elsewhere"), ("zz", "[laptop, agnes]", "## Both")):
        text = f"---\nphase: {name}\nslot: rules\nruns_in: {runs_in}\n---\n\n{body}\n"
        (phases / "connectors" / f"{name}.md").write_text(text, encoding="utf-8")
    after = [h.name for h in brain_reads.shipped_headings(phases)]
    assert set(after) - set(before) == {"connectors/zz › Both"} and len(after) == len(before) + 1


def test_headings_skip_code_fences_and_deeper_levels() -> None:
    text = ["# A", "````md", "```", "# no", "````", "## B ", "#### deep", "#no space", "~~~", "# no", "~~~", "### C"]
    assert list(brain_reads.headings(text)) == [(1, 1, "A"), (6, 2, "B"), (12, 3, "C")]


def _named(text: str, phases: Path) -> tuple[list[str], int]:
    got = brain_reads.outline(text, brain_reads.shipped_headings(phases))
    return [str(n).split(" › ")[-1] for n in dict.fromkeys(got.where) if n], got.others


def test_a_heading_under_the_owners_own_is_the_owners_too(phases: Path) -> None:
    """Review of #1207: an owner's "### Rules" was counted as the shipped "Rules"."""
    mine = "# SKILL\n## Mine\n### Rules\na\n#### b\n### Rules\n"
    assert _named(mine, phases) == (["SKILL"], 3)
    assert _named(mine + "## Slack\n### Rules\n", phases) == (["SKILL", "Slack", "Rules"], 3)
    # one inside a shipped section ends at the next heading of its level
    assert _named("# SKILL\n## Slack\n### Mine\n### Rules\n", phases) == (["SKILL", "Slack", "Rules"], 1)
    # a renamed title doesn't make the file the owner's
    assert _named("# My Scout\n## Slack\n", phases) == (["Slack"], 1)


def test_an_owners_level_one_heading_ends_at_a_shipped_section(phases: Path) -> None:
    """Second review of #1207: "# My notes" near the top hid 2,225 of a file's 2,230 lines."""
    text = "# SKILL\n# My notes\nx\n## Mine\n### Rules\n## Slack\n### Rules\n"
    got = brain_reads.outline(text, brain_reads.shipped_headings(phases))
    slack = ["connectors/slack (query) › Rules" if "Rules" in str(n) else n for n in got.where[5:]]
    assert got.where[1:5] == (None,) * 4 and got.others == 3
    assert slack == ["connectors/slack › Slack", "connectors/slack (query) › Rules"]


def test_an_owners_level_one_heading_anywhere_hides_little_of_a_stock_file() -> None:
    lines = _assemble(_config(), "SKILL", custom={}).split("\n")
    shipped = brain_reads.shipped_headings()
    for at, _, _ in list(brain_reads.headings(lines))[1::8]:
        got = brain_reads.outline("\n".join([*lines[: at - 1], "# My notes", *lines[at - 1 :]]), shipped)
        assert got.where.count(None) < got.lines / 4, lines[at - 1]


def test_everything_after_the_vaults_own_rules_is_the_owners(phases: Path) -> None:
    text = "# SKILL\n## Local Rules (phases.local/SKILL/)\nx\n### Rules\n## Slack\n# SKILL\n"
    assert _named(text, phases) == (["SKILL", "Local Rules (phases.local/SKILL/)"], 3)


def test_a_placeholder_alone_is_never_a_name(tmp_path: Path) -> None:
    (tmp_path / "core").mkdir()
    (tmp_path / "core" / "x.md").write_text(
        "---\nphase: core\nname: x\nslot: s\n---\n\n## {{ANYTHING}}\n\n## Real {{ONE}}\n", encoding="utf-8"
    )
    names = [h.name for h in brain_reads.shipped_headings(tmp_path) if h.name.startswith("core/")]
    assert names == ["core/x › Real {{ONE}}"]


# ----- one run ----------------------------------------------------------------------------------------------------


def test_a_full_read_covers_every_section(session: Session, phases: Path) -> None:
    session.read()
    row = _record(session, phases)
    assert (row["run_id"], row["mode"], row["status"], row["reason"]) == (RUN_ID, "morning-briefing", "ok", None)
    (file,) = row["files"]
    assert file["file"] == "SKILL.md" and file["given"] is True and file["reason"] is None
    assert file["session"] == {
        "full_reads": 1, "partial_reads": 0, "unplaced_reads": 0, "shell_reads": 0, "shell_mentions": 0,
    }  # fmt: skip
    assert file["lines"] == file["lines_read"] == len(LINES)
    assert all(lines == read and not sub for lines, read, sub in _sections(row).values())


def test_only_shipped_headings_are_named_and_no_text_is_kept(session: Session, phases: Path) -> None:
    session.read()
    session.bash("grep Falcon SKILL.md")
    row = _record(session, phases)
    assert list(_sections(row)) == [
        "assembly › SKILL",
        "core/rules › Weekend Scope",
        "core/rules › {{USER_NAME}}'s Move",
        "connectors/slack › Slack Outbound",
        "connectors/slack (outbound-scan) › Rules",
    ]
    assert row["files"][0]["other"] == {"sections": 1, "lines": 5, "read": 5}
    raw = brain_reads.log_path(session.vault).read_text(encoding="utf-8")
    for private in ("Falcon", "Alex", "owner's own", "grep", str(session.vault), NAME):
        assert private not in raw


def test_partial_reads_are_placed_by_the_lines_they_returned(session: Session, phases: Path) -> None:
    session.read(5, 8)  # Weekend Scope is lines 5 to 13
    session.read(7, 10)
    row = _record(session, phases)
    assert row["files"][0]["session"]["partial_reads"] == 2 and row["files"][0]["session"]["full_reads"] == 0
    assert row["files"][0]["lines_read"] == 6
    sections = _sections(row)
    assert sections["core/rules › Weekend Scope"] == [9, 6, 0]
    assert sections["core/rules › {{USER_NAME}}'s Move"][1] == 0


def test_a_read_from_the_middle_to_the_end_is_partial(session: Session, phases: Path) -> None:
    session.read(20)
    (file,) = _record(session, phases)["files"]
    assert (file["session"]["full_reads"], file["session"]["partial_reads"]) == (0, 1)


def test_lines_past_the_end_are_not_lines_read(session: Session, phases: Path) -> None:
    text = "\n".join(f"{n}\tx" for n in range(20, len(LINES) + 6))
    session.use("Read", {"file_path": str(session.brain)}, text)
    (file,) = _record(session, phases)["files"]
    assert file["lines_read"] == len(LINES) - 19


def test_a_read_of_everything_but_the_last_blank_line_is_full(session: Session, phases: Path) -> None:
    session.brain.write_text(BRAIN + "\n\n", encoding="utf-8")
    session.read()
    assert _record(session, phases)["files"][0]["session"]["full_reads"] == 1


@pytest.mark.parametrize(
    ("result", "detail", "counted"),
    [
        ("<system-reminder>note</system-reminder>\n     5→## Weekend Scope\n     6→", None, "partial_reads"),
        ([{"type": "text", "text": "5\tx\n6\ty"}, "junk"], None, "partial_reads"),
        ("x", {"file": {"startLine": 5, "numLines": 2, "totalLines": 30}}, "partial_reads"),
        ("File unchanged since last read.", {"type": "file_unchanged"}, "unplaced_reads"),
        (None, "text", "unplaced_reads"),
        ("x", {"file": {"startLine": True, "numLines": 2}}, "unplaced_reads"),
    ],
)
def test_the_lines_come_from_the_result(session: Session, phases: Path, result: Any, detail: Any, counted: str) -> None:
    session.use("Read", {"file_path": str(session.brain)}, result, detail=detail)
    (file,) = _record(session, phases)["files"]
    assert {k for k, v in file["session"].items() if v} == {counted}
    assert (file["lines_read"], file["reason"]) == ((2, None) if counted == "partial_reads" else (None, "unplaced"))


def test_a_read_that_failed_or_never_finished_is_not_a_read(session: Session, phases: Path) -> None:
    session.read(error=True)
    session.read(answered=False)
    (file,) = _record(session, phases)["files"]
    assert file["lines_read"] == 0 and not any(file["session"].values())


def test_other_files_of_the_same_name_are_not_the_brain(session: Session, phases: Path, tmp_path: Path) -> None:
    session.read(file=str(session.vault / ".scout-state" / "last-assembled" / "SKILL.md"))
    session.read(file=str(tmp_path / "SKILL.md"))
    session.use("Read", {"file_path": 5}, "SKILL.md")
    session.use("Task", {"prompt": "read SKILL.md"})
    (file,) = _record(session, phases)["files"]
    assert file["lines_read"] == 0 and not any(file["session"].values())


@pytest.mark.parametrize(
    ("command", "reads", "mentions"),
    [
        ("sed -n '1,40p' SKILL.md", 1, 0),
        ("cat ./SKILL.md | head -5", 1, 0),
        ("LC_ALL=C grep -n Rules -- SKILL.md", 1, 0),
        ("cd /tmp && head SKILL.md", 1, 0),  # not the vault's, but not worth telling apart
        ("cd knowledge-base; /usr/bin/tail ../SKILL.md", 1, 0),
        ("git log\nwc -l x; cat 'SKILL.md'", 1, 0),
        ("git diff SKILL.md", 0, 1),
        ("git diff SKILL.md | head -50", 1, 0),
        ("git add SKILL.md; sort -o x x", 0, 1),
        ("sed -i '' s/a/b/ SKILL.md", 1, 0),
        ("cat notes.md > SKILL.md", 1, 0),
        ('cat "$SCOUT_DIR/SKILL.md"', 1, 0),
        ("echo 'unclosed SKILL.md", 1, 0),
        # what the words can't settle
        ("awk -F '|' '{print $2}' SKILL.md", 1, 0),
        ("grep -n '|' SKILL.md", 1, 0),
        ("grep -c ';' SKILL.md", 1, 0),
        ("cat SKILL.md # it's here", 1, 0),
        ("timeout 5 cat SKILL.md", 1, 0),
        ("bash -c 'cat SKILL.md'", 1, 0),
        ('echo "$(cat SKILL.md)"', 1, 0),
        ("xargs cat < SKILL.md", 1, 0),
        ("find . -name SKILL.md -exec cat {} +", 1, 0),
        ("cat OLD-SKILL.md SKILL.md.bak /elsewhere/SKILL.md", 0, 0),
        ("ls", 0, 0),
        # one variable and the name: taken for the vault's, so the run is left out rather than said to skip it
        ("cat ${SCOUT_DATA_DIR}/SKILL.md", 1, 0),
        ('cd "$SCOUT_DATA_DIR" && cat SKILL.md', 1, 0),
        ("cat $HOME/vault/SKILL.md", 1, 0),
        ("for i in 1 2; do time cat SKILL.md; done", 1, 0),
        ("tr a b < SKILL.md", 1, 0),
        # the name as a pattern or a script
        ('grep -rn "SKILL.md" knowledge-base/', 0, 1),
        ("git log | grep SKILL.md", 0, 1),
        ("rg 'SKILL.md' .", 0, 1),
        ("grep -A 5 SKILL.md notes.md", 0, 1),
        ("grep -nA5 --include '*.md' SKILL.md .", 0, 1),
        ("grep --max-count=2 -- SKILL.md .", 0, 1),
        ("sed SKILL.md notes.md", 0, 1),
        ("awk -F : SKILL.md notes.md", 0, 1),
        ("grep -f SKILL.md notes.md", 0, 1),
        ("grep -ne SKILL.md notes.md", 0, 1),
        ("grep --regexp=SKILL.md notes.md", 0, 1),
        ("grep -rl 'SKILL.md' . | head -5", 0, 1),
        ("find . -name '*.md' | xargs grep -l SKILL.md", 0, 1),
        ("git grep -n SKILL.md", 0, 1),
        ("awk '$2 == \"SKILL.md\"' notes.md", 0, 1),
        # the name as the file
        ("grep -rnA 5 Rules SKILL.md", 1, 0),
        ("grep -ne Rules SKILL.md", 1, 0),
        ("grep -eRules SKILL.md", 1, 0),
        ("grep --regexp=Rules SKILL.md", 1, 0),
        ("rg --glob '*.md' --regexp Rules SKILL.md", 1, 0),
        ("sed -n -e 1,5p SKILL.md", 1, 0),
        ("awk -v n=3 'NR<n' SKILL.md", 1, 0),
        ("grep SKILL.md SKILL.md", 1, 0),
        ("grep SKILL.md notes.md; cat SKILL.md", 1, 0),
        ("grep SKILL.md notes.md; cd knowledge-base && cat ../SKILL.md", 1, 0),
        ("cd knowledge-base; cat ../SKILL.md # it's here", 1, 0),
        ("cd knowledge-base; cat /elsewhere/SKILL.md # it's here", 0, 0),
        ("grep --regex=Rules SKILL.md", 1, 0),
        ("grep -r Rules --include SKILL.md .", 1, 0),
        ("sed -l p SKILL.md", 1, 0),
        ("awk 'BEGIN{while((getline l < \"SKILL.md\")>0) print l}'", 1, 0),
        ("head -n 40 -- SKILL.md", 1, 0),
    ],
)
def test_shell_reads_are_counted_apart_and_never_placed(
    session: Session, phases: Path, command: str, reads: int, mentions: int
) -> None:
    session.bash(command)
    (file,) = _record(session, phases)["files"]
    assert (file["session"]["shell_reads"], file["session"]["shell_mentions"]) == (reads, mentions)
    assert (file["lines_read"], file["reason"]) == ((None, "unplaced") if reads else (0, None))


@pytest.mark.parametrize("how", ["shell", "search", "no lines", "subagent"])
def test_a_run_that_read_lines_we_cannot_name_is_not_said_to_have_read_none(
    session: Session, phases: Path, how: str
) -> None:
    """Review of #1207: after only ``cat SKILL.md`` the summary listed every section as unread."""
    session.read(5, 8)
    if how == "search":
        session.use("Grep", {"pattern": "x", "path": "SKILL.md"})
    elif how == "no lines":
        session.use("Read", {"file_path": str(session.brain)}, "File unchanged since last read.")
    else:
        session.bash("cat SKILL.md", path=session.subagent() if how == "subagent" else None)
    (file,) = _record(session, phases)["files"]
    assert file["reason"] == "unplaced" and file["session"]["partial_reads"] == 1
    assert file["lines"] is file["lines_read"] is file["sections"] is file["other"] is None
    (ledger,) = brain_reads.for_ledger(session.vault, since=STARTED)[RUN_ID]["files"]
    assert ledger["lines_read"] is None and ledger["reason"] == "unplaced"

    doc = brain_reads.summary(session.vault, phases=phases)
    (summed,) = doc["modes"][0]["files"]
    assert (summed["runs_opened"], summed["runs_left_out"], summed["sections"]) == (1, {"unplaced": 1}, [])
    text = brain_reads.describe(doc)
    assert "SKILL.md: opened in 1 of 1, lines read not known" in text
    assert "1 run left out of the line and section figures: read it, or may have, through a shell command" in text
    assert "0/1" not in text


def test_a_full_read_settles_every_section_whatever_else_the_run_did(session: Session, phases: Path) -> None:
    session.read()
    session.bash("cat SKILL.md")
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"]) == (None, len(LINES)) and file["session"]["shell_reads"] == 1


def test_a_search_of_the_file_counts_as_a_shell_read(session: Session, phases: Path) -> None:
    session.use("Grep", {"pattern": "x", "path": "SKILL.md"})
    session.use("Grep", {"pattern": "SKILL.md", "path": "notes"})
    assert _record(session, phases)["files"][0]["session"]["shell_reads"] == 1


def test_a_subagents_reads_count_under_the_run_and_are_marked(session: Session, phases: Path) -> None:
    session.read(5, 6)
    session.read(6, 8, path=session.subagent())
    session.read(1, 1, isSidechain=True)  # an older transcript kept them in the same file
    row = _record(session, phases)
    (file,) = row["files"]
    assert file["session"]["partial_reads"] == 1 and file["subagents"]["partial_reads"] == 2
    assert (file["lines_read"], file["lines_read_by_subagents_only"]) == (5, 3)
    assert _sections(row)["core/rules › Weekend Scope"] == [9, 4, 2]
    assert row["subagents_unread"] == 0


def test_a_tool_call_counts_once_and_as_the_sessions(session: Session, phases: Path) -> None:
    """A subagent's transcript can repeat its parent's rows, and a transcript its own."""
    session.read(5, 6, isSidechain=True)
    session.read(7, 8)
    rows = session.path.read_text(encoding="utf-8").replace(', "isSidechain": true', "")
    session.subagent().write_text(rows, encoding="utf-8")
    with session.path.open("a", encoding="utf-8") as f:
        f.write(rows)
    os.utime(session.path, (STARTED.timestamp() + 600,) * 2)
    (file,) = _record(session, phases)["files"]
    assert file["session"]["partial_reads"] == 2 and not any(file["subagents"].values())
    assert (file["lines_read"], file["lines_read_by_subagents_only"]) == (4, 0)


def test_a_subagent_transcript_that_cannot_be_read_is_counted(session: Session, phases: Path, tmp_path: Path) -> None:
    session.subagent().symlink_to(tmp_path / "elsewhere")
    row = _record(session, phases)
    assert row["status"] == "ok" and row["subagents_unread"] == 1
    text = brain_reads.describe(brain_reads.summary(session.vault, phases=phases))
    assert "1 run with a subagent whose reads aren't known" in text and "run retried" not in text


def test_the_last_attempt_counts_and_the_attempts_are_counted(session: Session, phases: Path) -> None:
    session.read()
    session.path = session.folder / "session-b.jsonl"
    session.title()
    session.read(5, 5)
    os.utime(session.path, (STARTED.timestamp() + 900,) * 2)
    row = _record(session, phases)
    assert row["attempts"] == 2 and row["files"][0]["lines_read"] == 1
    text = brain_reads.describe(brain_reads.summary(session.vault, phases=phases))
    assert "1 run retried: only the last attempt counts" in text and "subagent whose" not in text


def test_another_brain_file_the_run_opened_is_listed(session: Session, phases: Path) -> None:
    """A dreaming run may open SKILL.md: it has no hash on record, so it must be older than the run."""
    (session.vault / "DREAMING.md").write_text("# DREAMING\n\nbody\n", encoding="utf-8")
    os.utime(session.brain, (STARTED.timestamp() - 60,) * 2)
    session.read(5, 8)
    sha = hashlib.sha256((session.vault / "DREAMING.md").read_bytes()).hexdigest()
    skill, dreaming = _record(session, phases, runner="dreaming", brain_sha256=sha)["files"]
    assert (skill["file"], skill["given"], skill["lines_read"]) == ("SKILL.md", False, 4)
    assert (dreaming["file"], dreaming["given"], dreaming["lines_read"]) == ("DREAMING.md", True, 0)

    os.utime(session.brain, (STARTED.timestamp() + 60,) * 2)
    assert _record(session, phases, runner="dreaming", brain_sha256=sha)["files"][0]["reason"] == "changed"


def test_a_brain_changed_since_the_run_keeps_its_counts_but_no_sections(session: Session, phases: Path) -> None:
    total = {"file": {"startLine": 1, "numLines": len(LINES), "totalLines": len(LINES)}}
    session.read(detail=total)
    session.read(1, 4)  # says nothing of the file's length, so full or partial can't be told
    row = _record(session, phases, brain_sha256="0" * 64)
    (file,) = row["files"]
    assert row["status"] == "ok" and file["reason"] == "changed"
    assert file["sections"] is file["other"] is file["lines"] is file["lines_read"] is None
    assert file["session"]["full_reads"] == 1 and file["session"]["unplaced_reads"] == 1


def test_a_brain_that_is_gone_or_too_big_is_unreadable(
    session: Session, phases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = session.sha
    monkeypatch.setattr(brain_reads, "BRAIN_MAX_BYTES", 10)
    assert _record(session, phases)["files"][0]["reason"] == "unreadable"
    session.brain.unlink()
    assert _record(session, phases, brain_sha256=sha)["files"][0]["reason"] == "unreadable"


# ----- unknown, never a guess -------------------------------------------------------------------------------------


def _unknown(row: dict[str, Any], reason: str) -> None:
    assert (row["status"], row["reason"], row["files"]) == ("unknown", reason, [])


def test_no_transcript_with_the_runs_name(session: Session, phases: Path) -> None:
    session.read()
    _unknown(_record(session, phases, name="another-run"), "no_transcript")
    _unknown(_record(session, phases, started=STARTED + timedelta(hours=1)), "no_transcript")


def test_a_transcript_it_cannot_open_or_parse(session: Session, phases: Path, tmp_path: Path) -> None:
    session.path.unlink()
    session.path.symlink_to(tmp_path / "elsewhere")
    _unknown(_record(session, phases, started=datetime.fromtimestamp(0, UTC)), "unreadable")
    session.path.unlink()
    session.title()
    with session.path.open("a", encoding="utf-8") as f:
        f.write('{"custom-title": broken "custom-title"}\n')
    os.utime(session.path, (STARTED.timestamp() + 600,) * 2)
    _unknown(_record(session, phases), "unreadable")


def test_another_sessions_broken_transcript_is_not_this_runs(session: Session, phases: Path) -> None:
    session.read(5, 5)
    other = session.folder / "session-z.jsonl"
    session.add({"type": "custom-title", "customTitle": "someone-elses"}, other)
    with other.open("a", encoding="utf-8") as f:
        f.write('broken "custom-title"\n')
    os.utime(other, (STARTED.timestamp() + 600,) * 2)
    row = _record(session, phases)
    assert (row["status"], row["attempts"], row["files"][0]["lines_read"]) == ("ok", 1, 1)


def test_a_transcript_that_is_a_link_or_a_pipe_is_not_read(session: Session, phases: Path, tmp_path: Path) -> None:
    session.read()
    elsewhere = tmp_path / "elsewhere.jsonl"
    session.path.rename(elsewhere)
    session.path.symlink_to(elsewhere)
    os.utime(session.path, (STARTED.timestamp() + 600,) * 2, follow_symlinks=False)
    _unknown(_record(session, phases), "unreadable")
    session.path.unlink()
    os.mkfifo(session.path)
    os.utime(session.path, (STARTED.timestamp() + 600,) * 2)
    _unknown(_record(session, phases, limit_s=5), "unreadable")


def test_a_last_line_cut_short_and_odd_rows_are_skipped(session: Session, phases: Path) -> None:
    session.read(5, 5)
    session.add(["custom-title"])  # type: ignore[arg-type]
    session.add({"message": {"content": 'SKILL.md "tool_use"'}, "x": {"type": "tool_use"}})
    session.add({"message": {"content": ["SKILL.md", {"type": "tool_use", "id": 5}]}})
    with session.path.open("a", encoding="utf-8") as f:
        f.write('{"type": "tool_use", "x": "SKILL.md')
    os.utime(session.path, (STARTED.timestamp() + 600,) * 2)
    assert _record(session, phases)["files"][0]["lines_read"] == 1


def test_a_line_over_the_limit(session: Session, phases: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(brain_reads, "MAX_LINE_BYTES", 20)
    _unknown(_record(session, phases), "too_big")


def test_other_runtimes_and_a_missing_phases_folder(session: Session, phases: Path, tmp_path: Path) -> None:
    _unknown(_record(session, phases, runtime="agy"), "other_runtime")
    _unknown(_record(session, tmp_path / "none"), "no_phase_files")


def test_it_stops_at_its_time_limit(session: Session, phases: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*_a: object, **_k: object) -> None:
        try:
            time.sleep(30)
        except Exception:  # noqa: BLE001 - the limit must not be swallowed on the way
            time.sleep(30)

    monkeypatch.setattr(brain_reads, "measure", slow)
    before = time.monotonic()
    _unknown(_record(session, phases, limit_s=0.05), "timed_out")
    assert time.monotonic() - before < 10


def test_the_time_limit_is_ten_seconds(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    limits: list[float] = []

    def noted(seconds: float) -> Any:
        limits.append(seconds)
        raise RuntimeError

    monkeypatch.setattr(brain_reads, "_time_limit", noted)
    args = ["brain-reads", "record", "--vault", str(session.vault), "--runner", "scout", "--mode", "m"]
    done = CliRunner().invoke(cli.app, [*args, "--name", NAME, "--started", "1"])
    assert done.output == "brain reads: unknown (error)\n" and limits == [10.0]


def test_an_error_makes_the_run_unknown_or_leaves_it_out(
    session: Session, phases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    kw: dict[str, Any] = {"name": NAME, "started": STARTED, "mode": "m", "runner": "scout"}
    _unknown(_record(session, phases, runner="nobody"), "error")
    # no signal handler can be set off the main thread
    got: list[Any] = []
    thread = threading.Thread(target=lambda: got.append(brain_reads.record(session.vault, **kw)))
    thread.start()
    thread.join()
    _unknown(got[0], "error")

    def full(*_a: object, **_k: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(jsonl_log, "append", full)
    assert brain_reads.record(session.vault, **kw) is None
    monkeypatch.delenv("SCOUT_RUN_ID")
    assert brain_reads.record(session.vault, **kw) is None


# ----- reading it back --------------------------------------------------------------------------------------------


def _write(vault: Path, *rows: dict[str, Any]) -> None:
    for row in rows:
        jsonl_log.append(brain_reads.log_path(vault), row, max_bytes=brain_reads.MAX_BYTES)


def test_a_row_something_else_wrote_shows_no_text_of_its_own(session: Session, phases: Path) -> None:
    evil = {
        "run_id": RUN_ID, "mode": "x\x1b[31m", "status": "ok", "attempts": -1, "subagents_unread": True,
        "files": [
            "junk",
            {"file": "/etc/passwd"},
            {"file": "SKILL.md", "given": "yes", "lines": "9", "lines_read": 4, "session": {"full_reads": "3"},
             "sections": [["Secret › text", 5, 2, 0], ["bad"], [1, 2, 3, 4]], "other": "x", "reason": "leak"},
        ],
    }  # fmt: skip
    _write(session.vault, evil, {"run_id": "no"}, {**evil, "run_id": "run-0002-x", "status": "??", "reason": "leak"})
    doc = brain_reads.summary(session.vault, phases=phases)
    text = json.dumps(doc) + brain_reads.describe(doc)
    assert not any(word in text for word in ("Secret", "leak", "passwd", "\\u001b", "\x1b"))
    (mode,) = doc["modes"]
    assert (mode["mode"], mode["runs"], mode["unknown"]) == ("other", 2, {"error": 1})
    (file,) = mode["files"]
    assert file["other"] == {"sections": 1, "lines": 5, "read": 2, "most_lines": 5}
    assert "in no section Scout ships: median 2 of 5 lines read, at most 5 lines in a run" in text
    assert file["session"]["full_reads"] == 0 and file["sections"] == []


def test_forged_figures_are_held_to_what_a_run_can_do(session: Session, phases: Path) -> None:
    huge, name = 10**400, "core/rules › Weekend Scope"
    file = {"file": "SKILL.md", "given": True, "lines": 9, "lines_read": huge, "lines_read_by_subagents_only": huge}
    file |= {"session": {"full_reads": huge}, "sections": [[name, 2, 200, 300], [name, 5, 5, 5], ["x", 1, huge, 0]]}
    row = {"run_id": RUN_ID, "mode": "Falcon-acquisition", "status": "ok", "attempts": huge}
    _write(session.vault, {**row, "files": [file, {**file, "lines": 1}, {"file": ["x"]}]})
    _write(session.vault, {**row, "run_id": "run-0002-x", "files": [{**file, "lines": huge}]})
    doc = brain_reads.summary(session.vault, phases=phases)
    text = json.dumps(doc) + brain_reads.describe(doc)
    assert "Falcon" not in text and "0" * 20 not in text
    (mode,) = doc["modes"]
    (summed,) = mode["files"]
    assert mode["mode"] == "other" and summed["runs"] == 2
    (section,) = summed["sections"]
    assert (section["lines"], section["median_share_read"], section["runs_read_by_subagents_only"]) == (2, 1.0, 2)
    assert summed["other"] == {"sections": 1, "lines": 1, "read": 1, "most_lines": 1}
    (ledger,) = brain_reads.for_ledger(session.vault, since=STARTED)[RUN_ID]["files"]
    assert (ledger["lines"], ledger["lines_read"], ledger["lines_read_by_subagents_only"]) == (9, 9, 9)


def test_a_row_too_long_to_be_ours_is_skipped(session: Session, phases: Path) -> None:
    session.read()
    _record(session, phases)
    entry = {"file": "SKILL.md"}
    _write(session.vault, {"run_id": "run-0002-x", "mode": "research", "status": "ok", "files": [entry] * 20_000})
    assert list(brain_reads.for_ledger(session.vault, since=STARTED)) == [RUN_ID]
    assert [m["mode"] for m in brain_reads.summary(session.vault, phases=phases)["modes"]] == ["morning-briefing"]


def test_the_modes_are_the_ones_a_run_can_have(session: Session) -> None:
    shipped = brain_reads.known_modes(session.vault)
    assert {"morning-briefing", "research", "respond", "manual", "briefing-oneoff", "dreaming-manual"} <= shipped
    assert "morning-consolidation" in shipped  # no longer a default slot; past runs carry its name
    state = session.vault / ".scout-state"
    state.mkdir()
    slot = "{type: briefing, runner: run-scout.sh, fires_at_local: '08:00', weekdays: [Mon], missed_window_hours: 4,"
    slot += " on_miss: fire, cooldown_minutes: 0}"
    (state / "schedule.yaml").write_text(f"slots:\n  my-slot: {slot}\n  'odd one': {slot}\n", encoding="utf-8")
    assert brain_reads.known_modes(session.vault) - shipped == {"my-slot"}
    (state / "schedule.yaml").write_text("slots: [", encoding="utf-8")
    assert brain_reads.known_modes(session.vault) == shipped


def test_the_summary_counts_the_newest_runs_of_each_mode(
    session: Session, phases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session.read()
    session.read(path=session.subagent())
    _record(session, phases)
    session.path.unlink()
    session.subagent().unlink()
    session.title()
    session.read(1, 13)
    monkeypatch.setenv("SCOUT_RUN_ID", "run-0002-test")
    _record(session, phases)
    monkeypatch.setenv("SCOUT_RUN_ID", "run-0003-test")
    _record(session, phases, brain_sha256="0" * 64)
    monkeypatch.setenv("SCOUT_RUN_ID", "run-0004-test")
    _record(session, phases, runtime="agy")
    monkeypatch.setenv("SCOUT_RUN_ID", "run-0005-test")
    _record(session, phases, mode="evening-consolidation")

    doc = brain_reads.summary(session.vault, phases=phases)
    evening, morning = doc["modes"]
    assert (evening["mode"], evening["runs"]) == ("evening-consolidation", 1)
    assert (morning["runs"], morning["unknown"], morning["retried"]) == (4, {"other_runtime": 1}, 0)
    (file,) = morning["files"]
    assert (file["runs"], file["runs_opened"], file["runs_left_out"]) == (3, 3, {"changed": 1})
    assert file["median_lines"] == len(LINES) and file["median_lines_read"] == round((13 + len(LINES)) / 2)
    by_name = {s["name"]: s for s in file["sections"]}
    weekend, rules = by_name["core/rules › Weekend Scope"], by_name["connectors/slack (outbound-scan) › Rules"]
    assert (weekend["runs"], weekend["runs_read"], weekend["median_share_read"]) == (2, 2, 1.0)
    assert (rules["runs"], rules["runs_read"], rules["median_share_read"]) == (2, 1, 0.5)

    text = brain_reads.describe(doc)
    assert "morning-briefing: 4 runs, unknown: 1 other_runtime" in text
    assert "1 run left out of the line and section figures: the file changed since" in text and "by subagents:" in text
    assert all(line in text for line in brain_reads.NOT_SEEN)
    # evening's one run read lines 1 to 13 only, so the sections after them are listed
    assert "0/1 runs, 3 lines: connectors/slack (outbound-scan) › Rules" in text
    assert "Weekend Scope" not in text

    newest = brain_reads.summary(session.vault, runs=1, phases=phases)
    assert [m["runs"] for m in newest["modes"]] == [1, 1]
    assert newest["modes"][1]["unknown"] == {"other_runtime": 1} and newest["modes"][1]["files"] == []


def test_a_file_only_some_runs_opened_counts_as_unread_in_the_rest(
    session: Session, phases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (session.vault / "DREAMING.md").write_text("# DREAMING\n", encoding="utf-8")
    os.utime(session.brain, (STARTED.timestamp() - 60,) * 2)
    sha = hashlib.sha256(b"# DREAMING\n").hexdigest()
    session.read()
    _record(session, phases, runner="dreaming", mode="dreaming-nightly", brain_sha256=sha)
    session.path.unlink()
    session.title()
    monkeypatch.setenv("SCOUT_RUN_ID", "run-0002-test")
    _record(session, phases, runner="dreaming", mode="dreaming-nightly", brain_sha256=sha)

    doc = brain_reads.summary(session.vault, phases=phases)
    skill, dreaming = doc["modes"][0]["files"]
    assert (skill["given"], skill["runs"], skill["runs_opened"]) == (False, 2, 1)
    assert all((s["runs"], s["runs_read"]) == (2, 1) for s in skill["sections"])
    assert (dreaming["given"], dreaming["runs_opened"]) == (True, 0)
    assert "SKILL.md (not this run's own file): opened in 1 of 2" in brain_reads.describe(doc)


def test_for_ledger_has_no_sections(session: Session, phases: Path) -> None:
    session.read()
    _record(session, phases)
    _write(session.vault, {"run_id": "no", "ts": "2026-12-22T09:00:00Z"})
    got = brain_reads.for_ledger(session.vault, since=STARTED)
    assert list(got) == [RUN_ID]
    (file,) = got[RUN_ID]["files"]
    assert file["lines_read"] == len(LINES) and "sections" not in file and "other" not in file


# ----- the commands -----------------------------------------------------------------------------------------------


def test_the_commands(session: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(session.home))
    monkeypatch.setenv("SCOUT_DATA_DIR", str(session.vault))
    run = CliRunner()
    empty = run.invoke(cli.app, ["brain-reads", "summary"])
    assert empty.exit_code == 0 and "No run has recorded" in empty.output

    session.read(1, 13)
    args = ["brain-reads", "record", "--vault", str(session.vault), "--runner", "scout", "--mode", "morning-briefing"]
    args += ["--name", NAME, "--started", str(int(STARTED.timestamp()))]
    done = run.invoke(cli.app, [*args, "--brain-sha256", session.sha])
    assert done.exit_code == 0 and done.output == f"brain reads: SKILL.md: 13 of {len(LINES)} lines\n"
    changed = run.invoke(cli.app, [*args, "--brain-sha256", "0" * 64])
    assert changed.exit_code == 0 and "SKILL.md: not placed (changed)" in changed.output
    other = run.invoke(cli.app, [*args, "--runtime", "agy"])
    assert other.exit_code == 0 and other.output == "brain reads: unknown (other_runtime)\n"

    doc = json.loads(run.invoke(cli.app, ["brain-reads", "summary", "--json"]).output)
    assert doc["schema_version"] == 1 and doc["not_seen"] == list(brain_reads.NOT_SEEN)
    assert run.invoke(cli.app, ["brain-reads", "summary", "--runs", "0"]).exit_code == 2

    monkeypatch.delenv("SCOUT_RUN_ID")
    none = run.invoke(cli.app, args)
    assert none.exit_code == 0 and none.output == "brain reads: not recorded\n"
