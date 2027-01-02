"""Which sections of its brain file a run read, from its transcript (#930; scout/brain_reads.py)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
import time
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from scout import brain_reads, brain_shell, cli, jsonl_log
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

    def bash(self, command: str, output: str = "output", **kw: Any) -> None:
        self.use("Bash", {"command": command}, output, **kw)

    def run(self, command: str, **kw: Any) -> None:
        """Run ``command`` in the vault, and put it and what it printed in the transcript as Claude Code does."""
        env = {
            "PATH": os.environ["PATH"],
            "HOME": str(self.home),
            "LC_ALL": "en_US.UTF-8",
            "SCOUT_DIR": str(self.vault),
        }
        done = subprocess.run(["bash", "-c", command], cwd=self.vault, env=env, capture_output=True, text=True)
        output = (done.stdout + done.stderr).rstrip()
        if done.returncode:
            output = f"Exit code {done.returncode}\n{output}".rstrip()
        self.bash(command, output or "(Bash completed with no output)", error=done.returncode != 0, **kw)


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
        ("grep -c ';' SKILL.md", 0, 1),  # a count: none of the file's text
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
def test_shell_reads_are_counted_apart_and_not_placed_when_the_output_shows_no_lines(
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
    assert file["lines_read"] is file["sections"] is file["other"] is None
    assert (file["lines"], file["lines_read_at_least"]) == (len(LINES), 4)
    (ledger,) = brain_reads.for_ledger(session.vault, since=STARTED)[RUN_ID]["files"]
    assert ledger["lines_read"] is None and ledger["reason"] == "unplaced"
    assert ledger["lines_read_at_least"] == 4 and "sections_at_least" not in ledger

    doc = brain_reads.summary(session.vault, phases=phases)
    (summed,) = doc["modes"][0]["files"]
    assert (summed["runs_opened"], summed["runs_left_out"], summed["runs_known_in_part"]) == (1, {"unplaced": 1}, 1)
    assert summed["median_lines_read"] is None and summed["median_lines_read_at_least"] == 4
    weekend = next(s for s in summed["sections"] if s["name"] == "core/rules › Weekend Scope")
    assert (weekend["runs"], weekend["runs_read"], weekend["median_share_read"]) == (0, 0, None)
    assert weekend["more_runs_read"] == 1 and sum(s["more_runs_read"] for s in summed["sections"]) == 1
    text = brain_reads.describe(doc)
    assert "SKILL.md: opened in 1 of 1, lines read not known" in text
    assert "1 run left out of the line and section figures: read it, or may have, through a shell command" in text
    assert "known in part in 1 of them: median at least 4 lines read" in text
    assert "0/1" not in text and "0/0" not in text


def test_a_full_read_settles_every_section_whatever_else_the_run_did(session: Session, phases: Path) -> None:
    session.read()
    session.bash("cat SKILL.md")
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"]) == (None, len(LINES)) and file["session"]["shell_reads"] == 1


# ----- the lines a shell command returned -------------------------------------------------------------------------


def _reads(file: dict[str, Any], phases: Path, key: str = "sections") -> Counter[str]:
    return Counter({name: read for name, _, read, _ in file[key] if read})


def _in_sections(lines: Iterable[int], phases: Path) -> Counter[str]:
    where = brain_reads.outline(BRAIN, brain_reads.shipped_headings(phases)).where
    return Counter(name for n in lines if (name := where[n - 1]) is not None)


ALL = range(1, len(LINES) + 1)


@pytest.mark.parametrize(
    ("command", "lines"),
    [
        ("sed -n '5,8p' SKILL.md", range(5, 9)),
        ("sed -n 5,8p ./SKILL.md", range(5, 9)),
        ("sed -n '5p; 14,16p' SKILL.md", [5, 14, 15, 16]),
        ("sed -n -e 5,6p -e 14p SKILL.md", [5, 6, 14]),
        ("sed -n '29,$p' SKILL.md", [29, 30, 31]),
        ("sed -n 25,99p SKILL.md", range(25, 32)),
        ("sed -n 99,120p SKILL.md", []),
        ("sed -n 6p SKILL.md", [6]),  # a blank line: nothing to see in the output
        ("sed 5q SKILL.md", range(1, 6)),
        ("sed -n '5,8p;8q' SKILL.md", range(5, 9)),
        ("head -8 SKILL.md", range(1, 9)),
        ("head -n 8 SKILL.md", range(1, 9)),
        ("head -n8 -- SKILL.md", range(1, 9)),
        ("head SKILL.md", range(1, 11)),
        ("head -n 400 SKILL.md", ALL),
        ("head -5 < SKILL.md", range(1, 6)),
        ("tail -3 SKILL.md", [29, 30, 31]),
        ("tail -n 3 SKILL.md", [29, 30, 31]),
        ("tail -n +29 SKILL.md", [29, 30, 31]),
        ("cat SKILL.md", ALL),
        ("cat SKILL.md 2>/dev/null | head -5", range(1, 6)),
        ("sed -n 5,20p SKILL.md | tail -4", range(17, 21)),
        ("sed -n 5,20p SKILL.md | sed -n 2,4p", range(6, 9)),
        ("sed -n 5,8p SKILL.md | cut -c1-200", range(5, 9)),
        ("awk 'NR>=5 && NR<=8' SKILL.md", range(5, 9)),
        ("grep -n Rules SKILL.md", [29]),
        ("grep -n '^## ' SKILL.md", [5, 11, 14, 22, 27]),
        ("grep -n '^## ' SKILL.md | head -2", [5, 11]),
        ("grep -n '^## ' SKILL.md | tail -n 1", [27]),
        ("grep -n '^## ' SKILL.md | sed -n '2,3p'", [11, 14]),
        ("grep -n '^## ' SKILL.md | awk -F: '$1>20'", [22, 27]),
        ("grep -n '^## ' SKILL.md | grep -v Slack", [5, 11, 14, 22]),
        ("grep -n '^## ' SKILL.md | grep -n Slack", [27]),
        ("grep -n '^## ' SKILL.md | cut -c1-200", [5, 11, 14, 22, 27]),
        ("grep -n -A2 Move SKILL.md", [14, 15, 16]),
        ("grep -nB2 Move SKILL.md", [12, 13, 14]),
        ("grep -n -C 1 five -- SKILL.md", []),
        ("grep -n -C 1 'one\\|four' SKILL.md", [6, 7, 8, 19, 20, 21]),
        ("grep -nE --context=1 'one|four' SKILL.md | head -20", [6, 7, 8, 19, 20, 21]),
        ("grep -n -i RULE -m 1 SKILL.md", [24]),
        ("grep -nH Rules SKILL.md", [29]),
        ("grep -n '^#' SKILL.md notes.md", [1, 5, 11, 14, 18, 22, 27, 29]),
        ("grep -rn Rules SKILL.md 2>/dev/null", [29]),
        # several commands in one call
        ("wc -l SKILL.md && grep -n '^## ' SKILL.md | head -3; echo \"MODE=$MODE\"; date", [5, 11, 14]),
        ("sed -n 5,6p SKILL.md && sed -n 27,29p SKILL.md", [5, 6, 27, 28, 29]),
        ("cd knowledge-base; grep -n Rules ../SKILL.md", [29]),
        ("cd knowledge-base && head -2 note.md\ncd .. && head -2 SKILL.md", [1, 2]),
        ("mkdir -p x && (true > x/y 2>/dev/null || true); sed -n 5,6p SKILL.md", [5, 6]),
        ("grep -n zebra SKILL.md | head; grep -n '^#' notes.md", []),
        ('TZ="$(echo UTC)" date; head -2 SKILL.md  # it\'s the title', [1, 2]),
        ("python3 - <<'EOF'\nprint('12:it is')\nEOF\ngrep -n Rules SKILL.md", [29]),
        ("echo '# SKILL.md has'; sed -n 7,8p SKILL.md", [7, 8]),
        ("sed -n 7,8p \\\n  SKILL.md", [7, 8]),
        # a command that failed still returned what it printed
        ("grep -n Rules SKILL.md; ls no-such-file", [29]),
        ("grep -n zebra SKILL.md", []),
    ],
)
def test_a_command_is_placed_by_the_lines_its_output_shows(
    session: Session, phases: Path, command: str, lines: Iterable[int]
) -> None:
    (session.vault / "notes.md").write_text("# Notes\n\n# SKILL\n", encoding="utf-8")
    (session.vault / "knowledge-base").mkdir()
    (session.vault / "knowledge-base" / "note.md").write_text("# SKILL\nnothing\n", encoding="utf-8")
    session.run(command)
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"]) == (None, len(list(lines)))
    assert _reads(file, phases) == _in_sections(lines, phases)
    assert file["session"]["shell_reads"] == 1 and file["lines_read_at_least"] is None


@pytest.mark.parametrize(
    ("command", "output", "lines"),
    [
        ("rg -n '^### ' SKILL.md", "29:### Rules", [29]),
        ("rg -n -i rules SKILL.md notes.md | head -5", "notes.md:2:### Rules\nSKILL.md:31:outbound rules", [31]),
        ("grep -n Rules SKILL.md", "29:### Rules\n\n", [29]),
    ],
)
def test_output_of_programs_this_machine_may_not_have(
    session: Session, phases: Path, command: str, output: str, lines: list[int]
) -> None:
    session.bash(command, output)
    (file,) = _record(session, phases)["files"]
    assert file["lines_read"] == len(lines) and _reads(file, phases) == _in_sections(lines, phases)


@pytest.mark.parametrize(
    "command",
    [
        "wc -l SKILL.md; head -1 notes.md",
        "wc -c < SKILL.md; head -1 notes.md",
        "grep -c Rules SKILL.md",
        "grep -ci rules SKILL.md notes.md",
        "grep -l Rules SKILL.md",
        "grep -q Rules SKILL.md && echo yes",
        "grep --count Rules SKILL.md",
        "ls -l SKILL.md | head",
        "stat SKILL.md | head -3",
        "shasum -a 256 SKILL.md | cut -c1-12",
        "cksum SKILL.md | head",
        "cat SKILL.md | wc -l",
        "grep -n Rules SKILL.md | wc -l",
        "sed -n 5,20p SKILL.md | grep -c one",
        "cat SKILL.md > /dev/null",
        "grep -n Rules SKILL.md >/dev/null 2>&1 && echo yes",
        'for w in one two; do grep -o "$w" SKILL.md | wc -l; done',
        "echo 'SKILL.md is read with cat'",
        "git add SKILL.md; git commit -q -m 'less SKILL.md' | head",
    ],
)
def test_a_command_that_returns_none_of_the_text_reads_no_lines(session: Session, phases: Path, command: str) -> None:
    (session.vault / "notes.md").write_text("# Notes\n", encoding="utf-8")
    session.run(command)
    (file,) = _record(session, phases)["files"]
    assert (file["session"]["shell_reads"], file["session"]["shell_mentions"]) == (0, 1)
    assert (file["reason"], file["lines_read"]) == (None, 0)


@pytest.mark.parametrize(
    "command",
    [
        # a pipe that reshapes the text
        "grep -n Rules SKILL.md | awk '{print $2}'",
        "grep -n '^#' SKILL.md | sed 's/^/x/'",
        "sed -n 14,16p SKILL.md | tr a-z A-Z",
        "sed -n 14,16p SKILL.md | sort",
        "sed -n 14,16p SKILL.md | grep -n Move",
        # lines the command doesn't number
        "grep Rules SKILL.md",
        "grep -on Rules SKILL.md",
        "sed -n '/Move/,/Slack/p' SKILL.md",
        "sed 's/a/b/' SKILL.md",
        "head -c 100 SKILL.md",
        "cat -n SKILL.md",
        # a loop, a condition, a variable
        'for i in 14 16; do sed -n "${i}p" SKILL.md; done',
        "if true; then sed -n 14,16p SKILL.md; fi",
        'N=14; sed -n "${N},16p" SKILL.md',
        'sed -n 14,16p "$SCOUT_DIR/SKILL.md"',
        "cd $SCOUT_DIR; sed -n 14,16p SKILL.md",
        # several files, another file of the same name
        "cat SKILL.md notes.md",
        "sed -n 1,3p notes.md SKILL.md",
        "head -3 notes.md SKILL.md",
        "grep -n Rules old/SKILL.md; grep -n Rules SKILL.md",
        # a shell in a shell, and quotes that don't close
        'echo "$(sed -n 14,16p SKILL.md)"',
        "echo `sed -n 14,16p SKILL.md`",
        "bash -c 'sed -n 14,16p SKILL.md'",
        "(sed -n 14,16p SKILL.md) | head -2",
        "{ sed -n 14,16p SKILL.md; } | head -2",
        "echo SKILL.md | xargs sed -n 14,16p",
        "sed -n 14,16p <(cat SKILL.md)",
        "sed -n 14,16p SKILL.md; echo 'unclosed",
        # the text went somewhere it can be read from later
        "cat SKILL.md > copy.md",
        "sed -n 14,16p SKILL.md | tee copy.md",
        "cp SKILL.md copy.md; cat copy.md",
        # no newline before the match, so its number can't be told
        "printf x; grep -n Rules SKILL.md",
    ],
)
def test_a_command_it_cannot_place_leaves_the_known_lines_as_at_least(
    session: Session, phases: Path, command: str
) -> None:
    (session.vault / "notes.md").write_text("# Notes\n\nx\n", encoding="utf-8")
    (session.vault / "old").mkdir()
    (session.vault / "old" / "SKILL.md").write_text(BRAIN, encoding="utf-8")
    session.read(5, 8)
    session.run(command)
    (file,) = _record(session, phases)["files"]
    assert file["session"]["shell_reads"] == 1
    assert (file["reason"], file["lines_read"], file["sections"]) == ("unplaced", None, None)
    assert (file["lines"], file["lines_read_at_least"]) == (len(LINES), 4)
    assert _reads(file, phases, "sections_at_least") == _in_sections(range(5, 9), phases)


def test_reads_and_placed_commands_add_up(session: Session, phases: Path) -> None:
    session.read(5, 8)
    session.run("wc -c SKILL.md && grep -n '^#' SKILL.md | head -3")  # 1, 5, 11
    session.run("sed -n 8,14p SKILL.md", path=session.subagent())
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"], file["lines_read_by_subagents_only"]) == (None, 11, 5)
    assert file["sections_at_least"] is None
    session.run("sed -n 24p SKILL.md")
    session.run("grep Rules SKILL.md")
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"], file["lines_read_at_least"]) == ("unplaced", None, 12)


@pytest.mark.parametrize(
    ("command", "output"),
    [
        ("sed -n 14,16p SKILL.md", "## Another Move\n\nthree"),
        ("sed -n 14,16p SKILL.md", "(Bash completed with no output)"),
        ("grep -n Rules SKILL.md", "28:### Rules"),
        ("grep -n Rules SKILL.md", "29:### Rules\n... [12 lines truncated] ..."),
        ("grep -n Rules SKILL.md; date", "29:### Rules\n... [12 lines truncated] ...\nMon"),
    ],
)
def test_the_output_must_agree_with_the_command(session: Session, phases: Path, command: str, output: str) -> None:
    session.bash(command, output)
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"]) == ("unplaced", None)


def test_a_line_cut_short_is_not_a_line_read(session: Session, phases: Path) -> None:
    session.run("sed -n 22,25p SKILL.md | cut -c1-11")  # 22 and 24 are longer; 25 is 11 characters
    session.run("grep -n 'Move\\|four' SKILL.md | cut -c1-9")
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read_at_least"]) == ("unplaced", 3)  # 20, 23 and 25


def test_a_command_that_was_refused_or_runs_in_the_background(session: Session, phases: Path) -> None:
    session.bash("sed -n 5,8p SKILL.md", "PreToolUse:Bash hook error: no", error=True)
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"]) == (None, 0) and not any(file["session"].values())
    given = {"command": "grep -n Rules SKILL.md", "run_in_background": True}
    session.use("Bash", given, "Command running in background with ID: b1.")
    assert _record(session, phases)["files"][0]["reason"] == "unplaced"


def _saved(session: Session, output: str, shown: int) -> tuple[str, str]:
    """What Claude Code returns for an output over its limit: where it put it, and the start of it."""
    path = f"{session.folder}/session-a/tool-results/b7x.txt"
    head = f"<persisted-output>\nOutput too large (38.1KB). Full output saved to: {path}\n\nPreview (first 2KB):\n"
    return path, f"{head}{output[:shown]}\n...\n</persisted-output>"


@pytest.mark.parametrize(
    ("command", "output", "in_preview", "lines"),
    [
        ("sed -n 5,31p SKILL.md", "\n".join(LINES[4:]), 5, range(5, 32)),
        ("grep -n '^#' SKILL.md", "1:# SKILL\n5:## Weekend Scope\n14:## Alex's Move\n29:### Rules", 2, [1, 5, 14, 29]),
    ],
)
def test_an_output_too_long_to_show_counts_as_far_as_the_session_saw_it(
    session: Session, phases: Path, command: str, output: str, in_preview: int, lines: Iterable[int]
) -> None:
    shown = len("\n".join(output.split("\n")[:in_preview])) + 2  # cut in the middle of the next line
    path, result = _saved(session, output, shown)
    session.bash(command, result)
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read_at_least"]) == ("unplaced", in_preview)

    rows = output.split("\n")
    some = "\n".join(f"{n}\t{row}" for n, row in enumerate(rows[:3], 1))
    session.use("Read", {"file_path": path, "limit": 3}, some, detail={"file": {"totalLines": len(rows)}})
    assert _record(session, phases)["files"][0]["reason"] == "unplaced"
    full = "\n".join(f"{n}\t{row}" for n, row in enumerate(rows, 1))
    session.use("Read", {"file_path": path}, full, detail={"file": {"totalLines": len(rows)}})
    (file,) = _record(session, phases)["files"]
    assert (file["reason"], file["lines_read"]) == (None, len(list(lines)))
    assert _reads(file, phases) == _in_sections(lines, phases)


def test_two_brain_files_in_one_command(session: Session, phases: Path) -> None:
    """A numbered line that both files have at that number says nothing of which one it came from."""
    other = session.vault / "RESEARCH.md"
    other.write_text("# RESEARCH\n\n**BASE_DIR:** `/vault`\n\n## Slack\n", encoding="utf-8")
    os.utime(other, (STARTED.timestamp() - 60,) * 2)
    session.run("grep -n '^#' SKILL.md | head -3; grep -n '^#' RESEARCH.md")
    skill, research = _record(session, phases)["files"]
    assert (skill["lines_read"], research["file"], research["lines_read"]) == (3, "RESEARCH.md", 2)
    session.run("grep -n zebra SKILL.md; grep -n BASE RESEARCH.md")
    skill, research = _record(session, phases)["files"]
    assert (skill["reason"], skill["lines_read_at_least"]) == ("unplaced", 3)
    assert (research["reason"], research["lines_read_at_least"]) == ("unplaced", 2)


def test_a_command_on_a_brain_that_changed_since_is_counted_only(session: Session, phases: Path) -> None:
    session.run("sed -n 5,8p SKILL.md")
    (file,) = _record(session, phases, brain_sha256="0" * 64)["files"]
    assert file["reason"] == "changed" and file["session"]["shell_reads"] == 1
    assert file["lines"] is file["lines_read"] is file["lines_read_at_least"] is file["sections_at_least"] is None


def test_every_way_a_command_can_end_is_read_without_an_error(session: Session) -> None:
    """Cut anywhere, a command is placed or it isn't; it never stops the run from being recorded."""
    vault = brain_reads.Vault.at(session.vault)
    command = 'wc -l SKILL.md && X="$(a \'b\')" grep -n -A2 "o\\"${X}" SKILL.md 2>&1 | head -n 3 <<E; '
    command += "(cat \\\na)\nE\n`x` $'a' ;;"
    for end in range(len(command) + 1):
        for text in (command[:end], command[end:], shlex.quote(command[:end])):
            brain_shell.parts(f"{text} SKILL.md", str(session.vault), vault.brain)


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


# ----- the command alone -------------------------------------------------------------------------------------------


def _parts(command: str) -> brain_shell.Parts:
    def brain(path: str, folder: str) -> str | None:
        return "SKILL.md" if os.path.join(folder, path) == "/vault/SKILL.md" else None

    return brain_shell.parts(command, "/vault", brain)


@pytest.mark.parametrize(
    "command",
    [
        # shell syntax it does not follow
        """echo "${x:-"a"}"; cat SKILL.md""",
        "echo ${x:-$(cat <<A\nSKILL.md\nA\n)}",
        'x=$(printf "a\\"b" `pwd` ${y} (cat SKILL.md))',
        "echo $(echo 'a",
        "echo $(cat 'SKILL.md'",
        "x=$(cat SKILL.md",
        "echo $'a'; cat SKILL.md",
        "cat <<A\n$(cat SKILL.md)\nA",
        "cat <<A\nSKILL.md",
        "cat <<A",
        'cat <<"\nSKILL.md',
        "cat SKILL.md \\",
        'echo "SKILL.md',
        "cat SKILL.md > ; ls",
        "f() { cat SKILL.md; }",
        "cat SKILL.md)",
        "(cat SKILL.md",
        "case a in a) cat SKILL.md;; esac",
        # options it does not know, or that lack their value
        "grep -n $x SKILL.md",
        'grep -n "-$x" a SKILL.md',
        "grep -n a SKILL.md --after-context",
        "grep -n a SKILL.md -A",
        "grep -nZ a SKILL.md",
        "grep -n --null a SKILL.md",
        "grep -n a --include=SKILL.md -r .",
        "head -n SKILL.md",
        "head -n +3 SKILL.md",
        "sed -n --posix 1,3p SKILL.md",
        'sed -n "" SKILL.md',
        "awk '/a/' SKILL.md",
        # a pipe that changes the lines
        "grep -n a SKILL.md | cut -d: -f1",
        "grep -n a SKILL.md | cut -c1-$N",
        "grep -n a SKILL.md | sort -k2",
        "grep -n a SKILL.md | grep -n b | grep -n c",
        "tee SKILL.md <<A\nSKILL.md\nA",
    ],
)
def test_a_command_that_cannot_be_followed_may_print_any_of_the_file(command: str) -> None:
    got = _parts(command)
    assert "SKILL.md" in got.unknown and got.sources == ()


@pytest.mark.parametrize(
    ("command", "numbered"),
    [
        ("grep -n -- a SKILL.md", True),
        ("grep -n --max-count=2 a SKILL.md", True),
        ("grep -n --regexp a SKILL.md", True),
        ("grep -n a SKILL.md | sort -rn", True),
        ("sed -n -- 1,2p SKILL.md", False),
        ("head -n 3 -- SKILL.md", False),
    ],
)
def test_a_command_that_can_be_followed_names_the_file_it_prints(command: str, numbered: bool) -> None:
    got = _parts(command)
    assert [(s.file, s.numbered) for s in got.sources] == [("SKILL.md", numbered)] and not got.unknown


def test_the_number_of_a_blank_line_counts_only_beside_a_line_it_belongs_to() -> None:
    texts = {"SKILL.md": ["# A", "", "a rule", ""]}
    got = _parts("make report; grep -n '' SKILL.md")

    def lines(output: str) -> tuple[set[int], bool]:
        return brain_shell.returned(got, "SKILL.md", texts, brain_shell.Output(output))

    assert lines("1:# A\n2:\n3:a rule\n4:") == ({1, 2, 3, 4}, True)
    assert lines("1:# A\n4:") == ({1}, False)  # "4:" can be the report's own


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


def test_a_row_recorded_before_the_lower_bound_still_reads(session: Session, phases: Path) -> None:
    """Rows from before shell commands were placed have neither of the two new keys."""
    counts = {"full_reads": 0, "partial_reads": 3, "unplaced_reads": 0, "shell_reads": 1, "shell_mentions": 0}
    old = {"file": "SKILL.md", "given": True, "reason": "unplaced", "lines": None, "lines_read": None}
    old |= {"lines_read_by_subagents_only": None, "session": counts, "sections": None, "other": None}
    _write(session.vault, {"run_id": RUN_ID, "mode": "morning-briefing", "status": "ok", "files": [old]})
    (ledger,) = brain_reads.for_ledger(session.vault, since=STARTED - timedelta(days=9999))[RUN_ID]["files"]
    assert ledger["reason"] == "unplaced" and ledger["session"] == counts
    assert ledger["lines"] is ledger["lines_read"] is ledger["lines_read_at_least"] is None
    doc = brain_reads.summary(session.vault, phases=phases)
    (file,) = doc["modes"][0]["files"]
    assert (file["runs_left_out"], file["runs_known_in_part"], file["sections"]) == ({"unplaced": 1}, 0, [])
    assert file["median_lines_read_at_least"] is None and "known in part in " not in brain_reads.describe(doc)


def test_a_forged_lower_bound_is_held_to_the_file(session: Session, phases: Path) -> None:
    name = "core/rules › Weekend Scope"
    file = {"file": "SKILL.md", "given": True, "reason": "unplaced", "lines": 9, "lines_read_at_least": 10**400}
    file |= {"sections_at_least": [[name, 2, 200, 300], ["Secret › text", 5, 2, 0], ["bad"], 7], "lines_read": 5}
    row = {"run_id": RUN_ID, "mode": "morning-briefing", "status": "ok"}
    _write(
        session.vault, {**row, "files": [file]}, {**row, "run_id": "run-0002-x", "files": [{**file, "reason": None}]}
    )
    got = brain_reads.for_ledger(session.vault, since=STARTED - timedelta(days=9999))
    assert [f["files"][0]["lines_read_at_least"] for f in got.values()] == [9, None]
    assert got[RUN_ID]["files"][0]["lines_read"] is None
    doc = brain_reads.summary(session.vault, phases=phases)
    assert "Secret" not in json.dumps(doc)
    (summed,) = doc["modes"][0]["files"]
    assert [(s["name"], s["lines"], s["more_runs_read"]) for s in summed["sections"]] == [(name, 2, 1)]


def test_the_summary_says_what_runs_known_in_part_also_read(
    session: Session, phases: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    session.read(5, 8)
    _record(session, phases)
    session.run("sed -n 27,31p SKILL.md; grep Rules SKILL.md")
    monkeypatch.setenv("SCOUT_RUN_ID", "run-0002-test")
    _record(session, phases)
    doc = brain_reads.summary(session.vault, phases=phases)
    (file,) = doc["modes"][0]["files"]
    slack = next(s for s in file["sections"] if s["name"] == "connectors/slack › Slack Outbound")
    assert (slack["runs"], slack["runs_read"], slack["more_runs_read"]) == (1, 0, 1)
    assert (file["median_lines_read"], file["median_lines_read_at_least"]) == (4, 9)
    text = brain_reads.describe(doc)
    assert "0/1 runs, and 1 of 1 known in part, 2 lines: connectors/slack › Slack Outbound" in text
    assert "known in part in 1 of them: median at least 9 lines read" in text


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
    session.run("grep Rules SKILL.md")
    part = run.invoke(cli.app, [*args, "--brain-sha256", session.sha])
    assert part.output == f"brain reads: SKILL.md: at least 13 of {len(LINES)} lines (unplaced)\n"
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
