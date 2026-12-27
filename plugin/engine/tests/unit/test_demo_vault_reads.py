"""The engine reads the demo vault (docs/demo) without errors.

``docs/demo/build-demo-vault.sh`` builds a vault of invented data for demos and screenshots. These
tests build the same vault and run the engine's own readers and checks over it, so a note the
engine can't parse, a link that goes nowhere or a page off the KB standard fails here and not in
front of an audience. ``test_demo_vault_scrub.py`` holds the same notes to the name allowlist.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from scout.action_items.parser import parse_action_items
from scout.action_items.precommit import FAIL, PASS, WARN, run_precommit
from scout.action_items.render import render
from scout.kb.agent_query import get, search
from scout.kb.frontmatter import frontmatter_block
from scout.kb.lint import lint_staged
from scout.kb.lint_config import load_lint_config
from scout.kb.ontology import KnowledgeGraph
from scout.kb.paths import resolve_schema_path
from scout.kb.structure import structure_rows
from tests.eval.harness.demo import EVAL_ONLY, REPO_ROOT, build_demo_vault

# The notes' dates are relative to the build day, so build on the awkward ones too.
DAYS = {
    "midweek": date(2026, 10, 14),
    "monday": date(2026, 10, 19),
    "weekend": date(2026, 10, 18),
    "new-year": date(2027, 1, 1),
}


@pytest.fixture(scope="module", params=list(DAYS), ids=list(DAYS))
def built(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, date]:
    day = DAYS[request.param]
    return build_demo_vault(tmp_path_factory.mktemp("demo") / "vault", today=day), day


def _notes(vault: Path) -> list[Path]:
    return [p for p in sorted(vault.rglob("*.md")) if ".git" not in p.relative_to(vault).parts]


def test_the_graph_loads_with_no_errors(built: tuple[Path, date]) -> None:
    vault, _ = built
    graph = KnowledgeGraph(str(resolve_schema_path(vault)), str(vault / "knowledge-base"), vault=vault).load()
    assert graph.parse_errors == []
    assert graph.validate() == []
    kinds = [e["type"] for e in graph.entities.values()]
    assert (kinds.count("person"), kinds.count("project")) == (3, 4)
    # An edge from a role note (layout v2) also carries that note's label.
    edges = {(r["source"], r["type"], r["target"]) for r in graph.relationships}
    assert ("Alex Example", "manages", "Sam") in edges


def test_every_link_resolves_and_every_note_passes_the_lint(built: tuple[Path, date], tmp_path: Path) -> None:
    """The pre-commit lint over the whole vault, as if one commit added all of it."""
    vault = tmp_path / "v"
    shutil.copytree(built[0], vault, ignore=shutil.ignore_patterns(".git"))
    for args in (["init", "-q"], ["add", "-A"]):
        subprocess.run(["git", *args], cwd=vault, check=True, capture_output=True)
    findings = lint_staged(vault, load_lint_config(vault)).findings
    # An index note's intro cites nothing; the seeded topics.md has the same one.
    indexes = {"knowledge-base/work/topics/topics.md", "knowledge-base/work/topics/platform/platform.md"}
    assert [f for f in findings if not (f.check == "citation" and f.path in indexes)] == []


def test_every_project_page_meets_the_standard(built: tuple[Path, date]) -> None:
    rows = structure_rows(built[0])
    assert len(rows) == 4
    assert [r for r in rows if not r["conforms"]] == []


def test_the_day_of_action_items_parses_and_passes_its_checks(built: tuple[Path, date]) -> None:
    vault, day = built
    path = vault / "action-items" / f"action-items-{day}.md"
    tags = re.findall(r"^- \[[ x]\] \[#(\w+)\]", path.read_text(encoding="utf-8"), re.M)
    items = {i.short_prefix for i in parse_action_items(path)}
    assert len(tags) == 13 and set(tags) <= items
    report = run_precommit(data_dir=vault, day=day.isoformat())
    assert [r.output for r in report.results if r.status in (FAIL, WARN)] == []
    # The rest need a live run's pre-fetched connector data, which this vault doesn't have.
    assert {"tags", "layout", "continuity", "titles", "size"} <= {
        r.spec.name for r in report.results if r.status == PASS
    }
    html = render(path)
    assert "Send the gateway capacity numbers" in html
    row = re.search(r"<tr><td>15:00</td>.*?</tr>", html)
    assert row is not None and row.group().count("<td>") == 4 and f">{day}<" in row.group()


def test_every_meeting_in_the_list_has_its_notes(built: tuple[Path, date]) -> None:
    vault, day = built
    listed = set(
        re.findall(
            r"\[\[work/meetings/([\w-]+)/\1\\\|", (vault / "knowledge-base/meetings.md").read_text(encoding="utf-8")
        )
    )
    assert (
        listed == {p.name for p in (vault / "knowledge-base/work/meetings").iterdir() if p.is_dir()}
        and len(listed) == 3
    )
    for slug in listed:
        home = (vault / "knowledge-base/work/meetings" / slug / f"{slug}.md").read_text(encoding="utf-8")
        assert "calendar_match:" in (frontmatter_block(home.splitlines()) or [])
    today = (vault / "knowledge-base/work/meetings/platform-sync" / f"{day}.md").read_text(encoding="utf-8")
    last = (vault / "knowledge-base/work/meetings/platform-sync" / f"{day - timedelta(days=7)}.md").read_text(
        encoding="utf-8"
    )
    assert "### Suggested Talking Points" in today and "### Decisions Made" in last


def test_another_agent_can_search_and_open_it(built: tuple[Path, date]) -> None:
    vault, _ = built
    found = search(vault, "elsewhere", "catalog quota", "kb", 5).results
    assert found[0]["path"] == "knowledge-base/work/projects/widgets/knowledge/catalog-quota.md"
    note = get(vault, "elsewhere", "catalog-quota", 60_000).results
    assert "[contradicted]" in str(note)


def test_nothing_left_of_the_evals_or_of_this_machine(built: tuple[Path, date]) -> None:
    vault, _ = built
    assert [rel for rel in EVAL_ONLY if (vault / rel).exists()] == []
    local = [str(vault), str(REPO_ROOT)]
    for path in (p for p in vault.rglob("*") if p.is_file() and ".git" not in p.relative_to(vault).parts):
        text = path.read_text(encoding="utf-8", errors="replace")
        assert not [s for s in local if s in text], path
    assert not [p for p in _notes(vault) if "{{" in p.name]
    done = subprocess.run(["git", "status", "--porcelain"], cwd=vault, capture_output=True, text=True, check=True)
    assert done.stdout == ""


def test_the_script_builds_it(tmp_path: Path) -> None:
    env = {**os.environ, "SCOUT_PYTHON": sys.executable}
    script = REPO_ROOT / "docs/demo/build-demo-vault.sh"
    done = subprocess.run([str(script), str(tmp_path / "demo")], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert (Path(done.stdout.strip()) / "knowledge-base/meetings.md").is_file()
    again = subprocess.run([str(script), str(tmp_path / "demo")], env=env, capture_output=True, text=True)
    assert again.returncode == 1 and "not empty" in again.stderr
