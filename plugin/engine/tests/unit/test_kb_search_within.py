"""``kb.read.search_within``: a search that stops on time, the Python scan's whole-file check,
and one label pass per vault when calls run side by side (``scoutctl mcp serve``)."""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

import pytest

from scout.kb import agent_query as aq
from scout.kb import read as kb_read
from scout.kb import timing
from scout.kb.ontology import clear_frontmatter_cache

LINES = [
    "plain needle here",
    "Needle at the start",
    "ends with needle",
    "ends with needle and a CR\r",
    "needle\r",
    "two\r\r",
    "café needle",
    "nothing to see",
    "",
]


def _vault(root: Path) -> Path:
    root.mkdir(parents=True)
    (root / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    for folder in ("knowledge-base/projects", "knowledge-base/topics", "action-items", "notes"):
        (root / folder).mkdir(parents=True)
    (root / "knowledge-base/projects/widget.md").write_text("# Widget\nthe needle project\n", encoding="utf-8")
    (root / "knowledge-base/topics/pricing.md").write_text("# Pricing\nno match\n", encoding="utf-8")
    for i in range(30):
        (root / f"action-items/action-items-2026-11-{i + 1:02d}.md").write_text("- needle task\n", encoding="utf-8")
    (root / "notes/mixed.md").write_text("\n".join(LINES), encoding="utf-8", newline="")
    (root / "notes/crlf.md").write_bytes(b"first\r\nneedle line\r\nlast needle\r\n")
    return root


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    return _vault(tmp_path / "vault")


def _per_line(vault: Path, rels: list[str], pattern: str, ignore_case: bool) -> list[tuple[str, int, str]]:
    """The plain scan: each line alone, as rg splits them (no empty line after a final line break)."""
    regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    out = []
    for rel in rels:
        text = (vault / rel).read_bytes().decode("utf-8", errors="replace")
        lines = text.split("\n")
        if lines[-1] == "":
            lines.pop()
        for n, line in enumerate(lines, 1):
            line = line.removesuffix("\r")
            if regex.search(line):
                out.append((rel, n, line))
    return out


@pytest.mark.parametrize(
    "pattern",
    [
        "needle",
        "^needle",
        "needle$",
        "^$",
        r"\bneedle\b",
        "needle(?=$)",  # a lookaround: checked line by line only
        r"\Aends",
        "e.d",
        "[^a-z]needle",
        "CR$",
        "\r$",
        "café",
        # #926: a literal the byte test looks for, matches that run across a line break, empty matches
        "needle and",
        "(needle|nothing) (here|to)",
        r"needle\s+\w+",
        "[^z]+",
        "x*",
        "^",
        "two",
    ],
)
@pytest.mark.parametrize("ignore_case", [False, True])
def test_the_python_scan_finds_what_a_line_by_line_scan_finds(vault: Path, pattern: str, ignore_case: bool) -> None:
    rels = ["notes/mixed.md", "notes/crlf.md", "knowledge-base/projects/widget.md"]
    found, searched = kb_read._search_python(vault, rels, pattern, False, ignore_case)
    assert found == _per_line(vault, rels, pattern, ignore_case) and searched == 3


class _Counting:
    """A compiled pattern that counts the match objects it makes."""

    def __init__(self, regex: re.Pattern[str]) -> None:
        self.regex, self.made = regex, 0

    def search(self, text: str, pos: int = 0) -> re.Match[str] | None:
        m = self.regex.search(text, pos)
        self.made += m is not None
        return m

    def finditer(self, text: str) -> object:
        for m in self.regex.finditer(text):
            self.made += 1
            yield m


@pytest.mark.parametrize("pattern", ["e", r"\w+", "[a-z]{3}", "^", "x*"])
def test_a_broad_pattern_costs_one_match_per_line_not_one_per_hit(pattern: str) -> None:
    """#926 review: a pattern that matches all over a line made a match object per hit, not per line."""
    lines = ["eee eee eee " * 20 + f"line {n}" for n in range(2_000)]
    text = "\n".join(lines)
    counting = _Counting(re.compile(pattern, re.MULTILINE))
    found = kb_read._lines_matching("f.md", text, re.compile(pattern), counting)  # type: ignore[arg-type]
    assert [n for _, n, _ in found] == list(range(1, len(lines) + 1))
    assert counting.made <= len(lines)


def test_a_fixed_pattern_with_regex_characters_is_found_literally(vault: Path) -> None:
    (vault / "notes/odd.md").write_text("a (?= b\nx \\A y\n", encoding="utf-8")
    assert kb_read._search_python(vault, ["notes/odd.md"], "(?=", True, False)[0] == [("notes/odd.md", 1, "a (?= b")]
    assert kb_read._search_python(vault, ["notes/odd.md"], "\\A", True, False)[0] == [("notes/odd.md", 2, "x \\A y")]


@pytest.mark.parametrize("engine", ["rg", "python"])
def test_a_search_out_of_time_has_looked_at_canonical_notes_first(
    vault: Path, engine: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if engine == "python":
        monkeypatch.setattr(kb_read, "find_rg", lambda: None)
    elif kb_read.find_rg() is None:
        pytest.skip("rg is not installed")
    monkeypatch.setattr(kb_read, "SEARCH_BATCH", 1)
    seen: list[str] = []
    real_run = kb_read.subprocess.run
    real_read = Path.read_bytes

    def run(cmd: list[str], **kw: object) -> object:
        seen.append(cmd[-1])
        return real_run(cmd, **kw)  # type: ignore[call-overload]

    def read_bytes(self: Path) -> bytes:
        seen.append(self.name)
        return real_read(self)

    monkeypatch.setattr(kb_read.subprocess, "run", run)
    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    whole = kb_read.search_within(vault, "owner", "needle", ("**/*.md",), first=aq._search_order)
    assert whole.complete and whole.searched == whole.files
    assert seen[0].endswith("widget.md")  # projects before topics, notes, and the daily lists last
    assert all("action-items" in s for s in seen[-30:])

    gone = kb_read.search_within(vault, "owner", "needle", ("**/*.md",), deadline=time.monotonic() - 1)
    assert not gone.complete and gone.searched == 0 and gone.matches == []


def test_a_search_stopped_before_its_first_note_is_an_error_not_nothing_found(vault: Path) -> None:
    with pytest.raises(aq.QueryError) as caught:
        aq.search(vault, "owner", "needle", "all", 5, deadline=time.monotonic() - 1)
    assert (caught.value.kind, caught.value.code) == ("timed_out", 2)
    empty = aq.search(vault, "owner", "needle", "people", 5, deadline=time.monotonic() - 1)
    assert empty.code == 1 and empty.extra["notes_in_scope"] == 0  # nothing in scope is still nothing found


def test_daily_lists_rank_below_a_note_with_the_same_words(vault: Path) -> None:
    out = aq.search(vault, "owner", "needle", "all", 5)
    assert out.results[0]["path"] == "knowledge-base/projects/widget.md"
    assert all(not r["path"].startswith("action-items/") for r in out.results[:3])
    assert out.extra["partial"] is False and out.extra["searched_notes"] == out.extra["notes_in_scope"]
    only = aq.search(vault, "owner", "needle", "action-items", 5)  # in their own scope they still come back
    assert len(only.results) == 5


def test_a_cold_index_is_built_once_when_two_calls_list_the_vault_together(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    heads: list[str] = []
    real = kb_read.read_head
    gate = threading.Barrier(2)

    def read_head(path: Path) -> tuple[str, bool]:
        heads.append(path.name)
        time.sleep(0.002)
        return real(path)

    monkeypatch.setattr(kb_read, "read_head", read_head)
    monkeypatch.setattr(kb_read, "_RACY_WINDOW_NS", -(10**12))  # store every entry, however new

    def listing() -> None:
        gate.wait(5)
        kb_read.visible_files(vault, "owner", ("**/*.md",))

    threads = [threading.Thread(target=listing) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(10)
    assert heads and len(heads) == len(set(heads))  # once each: the second call waited and read it warm


def test_a_timing_line_names_a_cold_index_and_why(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    with timing.recording() as cold:
        kb_read.visible_files(vault, "owner", ())
    assert cold.counts["index"] == "missing" and cold.counts["reread"] == cold.counts["files"]
    assert "labels" in cold.phases
    monkeypatch.setattr(kb_read, "_RACY_WINDOW_NS", -(10**12))
    kb_read.visible_files(vault, "owner", ())  # stores every entry
    with timing.recording() as warm:
        kb_read.visible_files(vault, "owner", ())
    assert warm.counts["index"] == "kept" and warm.counts["reread"] == 0
    monkeypatch.setattr(kb_read, "__version__", "0.0.0-other")
    with timing.recording() as other:
        kb_read.visible_files(vault, "owner", ())
    assert str(other.counts["index"]).startswith("other-engine:")


def test_no_recording_costs_nothing_and_records_nothing(vault: Path) -> None:
    assert not timing.active()
    timing.note(files=3)  # outside a recording: ignored
    with timing.phase("x"):
        pass
    with timing.recording() as t:
        timing.note(files=1)
        timing.note(files=2, grep="rg")
        timing.note(grep="python")
    assert t.counts == {"files": 3, "grep": "python"}
