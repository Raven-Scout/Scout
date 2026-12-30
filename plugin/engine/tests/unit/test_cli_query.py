"""``scoutctl query``: the read interface other agents use to ask Scout (CLI first, MCP next).

Built on the privacy fixture vault: Alex / Priya / Sam stand-ins, and every private file carries a
``CANARY-PRIV-<n>`` token that must never reach an agent that may not see it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner, Result

from scout.cli import app, delegate_write_refusal
from scout.kb import agent_query as aq
from scout.kb.ontology import clear_frontmatter_cache
from scout.kb.raw_read import raw_kb_read
from tests.unit.privacy_vault_helpers import CANARIES, build_privacy_vault, commit_files

runner = CliRunner()

PRIYA = "knowledge-base/people/priya.md"
SAM = "knowledge-base/people/sam.md"
WIDGET = "knowledge-base/projects/widget/widget.md"

DELEGATES_BLOCK = """\
  delegates:
    gemini: {}
    codex:
      include_private: true
"""


@pytest.fixture(scope="module")
def shared_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    vault = build_privacy_vault(tmp_path_factory.mktemp("query"))
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    commit_files(vault, "list the delegates")
    return vault


@pytest.fixture
def vault(shared_vault: Path) -> Path:
    clear_frontmatter_cache()
    return shared_vault


def query(vault: Path | None, *args: str, env: dict[str, str] | None = None) -> Result:
    repo = ["--repo", str(vault)] if vault is not None else []
    # A scheduled or pinned reader reads the configured vault, which --repo may only repeat.
    configured = {"SCOUT_DATA_DIR": str(vault)} if vault is not None else {}
    return runner.invoke(app, ["query", *args, *repo], env={**configured, **(env or {})})


def ok(vault: Path, *args: str, env: dict[str, str] | None = None) -> Any:
    result = query(vault, *args, env=env)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def no_canaries(text: str, *, except_for: tuple[str, ...] = ()) -> None:
    for rel, canary in CANARIES.items():
        if rel not in except_for:
            assert canary not in text, f"{rel} leaked"


def audit_rows(vault: Path) -> list[dict[str, Any]]:
    log = vault / ".scout-logs" / "kb-reads.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


# ----- who is asking --------------------------------------------------------------------


def test_an_unlisted_agent_reads_as_elsewhere(vault: Path) -> None:
    out = ok(vault, "info", "--as", "antigravity")
    assert out["schema_version"] == aq.SCHEMA_VERSION
    assert (out["command"], out["agent"], out["reader"], out["ok"]) == ("info", "antigravity", "elsewhere", True)
    assert out["results"]["view"] == {"kind": "elsewhere", "includes_private": False}
    assert out["results"]["verbs"] == list(aq.VERBS)


def test_a_listed_agent_reads_as_its_delegate(vault: Path) -> None:
    gemini = ok(vault, "info", "--as", "gemini")
    codex = ok(vault, "info", "--as", "codex")
    assert gemini["reader"] == "delegate:gemini"
    assert gemini["results"]["view"] == {"kind": "delegate", "includes_private": False}
    assert codex["reader"] == "delegate:codex"
    assert codex["results"]["view"] == {"kind": "delegate", "includes_private": True}
    # codex (include_private) sees Sam's private note; gemini doesn't
    assert codex["results"]["notes_visible"]["knowledge-base/people"] == 2
    assert gemini["results"]["notes_visible"]["knowledge-base/people"] == 1


def test_scout_agent_names_the_agent_and_case_is_folded(vault: Path) -> None:
    assert ok(vault, "info", env={"SCOUT_AGENT": "Codex"})["agent"] == "codex"
    assert ok(vault, "info", "--as", "gemini", env={"SCOUT_AGENT": "codex"})["agent"] == "gemini"


@pytest.mark.parametrize(
    ("args", "kind"),
    [
        ((), "agent_required"),
        (("--as", ""), "agent_required"),
        (("--as", "codex cli"), "bad_agent"),
        (("--as", "-codex"), "bad_agent"),
        (("--as", "x" * 41), "bad_agent"),
        (("--as", "cödex"), "bad_agent"),
        (("--as", "author"), "bad_agent"),
    ],
)
def test_a_call_must_name_a_valid_agent(vault: Path, args: tuple[str, ...], kind: str) -> None:
    result = query(vault, "info", *args)
    assert result.exit_code == 2, result.output
    out = json.loads(result.stdout)
    assert out["ok"] is False and out["error"]["kind"] == kind and out["reader"] is None


def test_a_pinned_reader_holds_against_another_agent(vault: Path) -> None:
    pinned = {"SCOUT_READER": "delegate:gemini"}
    assert ok(vault, "info", "--as", "gemini", env=pinned)["reader"] == "delegate:gemini"
    for other in ("codex", "antigravity"):
        result = query(vault, "info", "--as", other, env=pinned)
        assert result.exit_code == 3, result.output
        assert json.loads(result.stdout)["error"]["kind"] == "reader_refused"


def test_a_pinned_unlisted_agent_sees_nothing(vault: Path) -> None:
    out = ok(vault, "info", "--as", "antigravity", env={"SCOUT_READER": "delegate:antigravity"})
    assert out["reader"] == "delegate:antigravity"
    assert out["results"]["view"] == {"kind": "none", "includes_private": False}
    assert out["results"]["notes_visible"] == {}
    assert (
        query(vault, "search", "widget", "--as", "antigravity", env={"SCOUT_READER": "delegate:antigravity"}).exit_code
        == 1
    )


def test_an_elsewhere_environment_cant_reach_a_private_delegate(vault: Path) -> None:
    result = query(vault, "get", SAM, "--as", "codex", env={"SCOUT_READER": "elsewhere"})
    assert result.exit_code == 3
    no_canaries(result.stdout)
    # an unlisted agent there stays elsewhere
    assert ok(vault, "info", "--as", "antigravity", env={"SCOUT_READER": "elsewhere"})["reader"] == "elsewhere"


def test_another_persons_agent_sees_nothing(vault: Path) -> None:
    result = query(vault, "info", "--as", "codex", env={"SCOUT_READER": "agent:person:priya@example.com"})
    assert result.exit_code == 3


def test_a_scheduled_run_is_narrowed_like_the_owner(vault: Path) -> None:
    assert ok(vault, "info", "--as", "antigravity", env={"SCOUT_MODE": "briefing"})["reader"] == "elsewhere"
    assert ok(vault, "info", "--as", "codex", env={"SCOUT_MODE": "briefing"})["reader"] == "delegate:codex"


# ----- search ---------------------------------------------------------------------------


def test_search_ranks_the_canonical_note_first(vault: Path) -> None:
    out = ok(vault, "search", "widget project", "--as", "antigravity")
    paths = [r["path"] for r in out["results"]]
    assert paths[0] == WIDGET
    assert out["query"]["terms"] == ["widget", "project"]
    top = out["results"][0]
    assert top["matched_terms"] == ["project", "widget"]
    assert top["type"] == "project" and top["status"] == "active" and top["private"] is False
    assert set(top["freshness"]) == {"last_updated", "last_verified", "verified_against"}
    assert all(1 <= len(r["snippets"]) <= aq.SNIPPETS_PER_HIT for r in out["results"])


def test_search_never_returns_what_the_agent_cant_see(vault: Path) -> None:
    for words in ("Sam contractor", "CANARY", "permit renew", "positions"):
        for agent in ("antigravity", "gemini"):
            result = query(vault, "search", words, "--in", "all", "--as", agent)
            assert result.exit_code in (0, 1), result.output
            no_canaries(result.stdout)
            assert SAM not in result.stdout


def test_search_shows_private_notes_to_an_include_private_agent_marked(vault: Path) -> None:
    out = ok(vault, "search", "contractor", "--in", "people", "--as", "codex")
    sam = next(r for r in out["results"] if r["path"] == SAM)
    assert sam["private"] is True


def test_search_with_no_match_exits_1(vault: Path) -> None:
    result = query(vault, "search", "zeppelin", "--as", "codex")
    assert result.exit_code == 1
    out = json.loads(result.stdout)
    assert out["ok"] is False and out["results"] == [] and out["total_matching_notes"] == 0


def test_search_limit_reports_what_it_left_out(vault: Path) -> None:
    out = ok(vault, "search", "widget", "--limit", "1", "--as", "antigravity")
    assert len(out["results"]) == 1
    assert out["truncated"] is True and out["total_matching_notes"] > 1


def test_search_scope_narrows(vault: Path) -> None:
    out = ok(vault, "search", "widget", "--in", "people", "--as", "antigravity")
    assert [r["path"] for r in out["results"]] == [PRIYA]


@pytest.mark.parametrize(
    ("args", "kind"),
    [
        (("search", "widget", "--in", "everything"), "bad_scope"),
        (("search", "widget", "--limit", "0"), "bad_limit"),
        (("search", "widget", "--limit", "51"), "bad_limit"),
        (("search", "!!! ..."), "bad_query"),
        (("related", "priya", "--hops", "4"), "bad_hops"),
        (("get", "  "), "bad_query"),
        (("get", "priya", "--max-bytes", "0"), "bad_max_bytes"),
        (("get", "../outside.md"), "bad_path"),
    ],
)
def test_bad_arguments_exit_2(vault: Path, args: tuple[str, ...], kind: str) -> None:
    result = query(vault, *args, "--as", "codex")
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["error"]["kind"] == kind


def test_search_text_output_is_one_line_per_note(vault: Path) -> None:
    result = query(vault, "search", "contractor", "--in", "people", "--text", "--as", "codex")
    assert result.exit_code == 0
    assert f"[private] {SAM}" in result.stdout.splitlines()[0]


# ----- get ------------------------------------------------------------------------------


def test_get_resolves_a_name_and_returns_the_note(vault: Path) -> None:
    out = ok(vault, "get", "Priya", "--as", "antigravity")
    note = out["results"]
    assert note["path"] == PRIYA and note["title"] == "Priya" and note["type"] == "person"
    assert note["frontmatter"]["role"] == "Engineer"
    assert note["body"].startswith("# Priya")
    assert note["truncated"] is False and note["matched"]["by"] == "name"
    assert out["alternatives"] == []


def test_get_by_path_and_alias(vault: Path) -> None:
    assert ok(vault, "get", WIDGET, "--as", "gemini")["results"]["matched"] == {"by": "path"}
    sam = ok(vault, "get", "Sammy", "--as", "codex")["results"]
    assert sam["path"] == SAM and sam["private"] is True and sam["matched"]["by"] == "alias"


def test_get_hides_a_private_note_by_name_and_refuses_it_by_path(vault: Path) -> None:
    for agent in ("antigravity", "gemini"):
        by_name = query(vault, "get", "Sammy", "--as", agent)
        assert by_name.exit_code == 1
        by_path = query(vault, "get", SAM, "--as", agent)
        assert by_path.exit_code == 3
        assert json.loads(by_path.stdout)["error"]["kind"] == "denied"
        missing = query(vault, "get", "knowledge-base/people/nobody.md", "--as", agent)
        assert missing.exit_code == 3  # a missing note looks like a hidden one
        for result in (by_name, by_path, missing):
            no_canaries(result.stdout)


def test_get_cuts_a_long_body(vault: Path) -> None:
    note = ok(vault, "get", "priya", "--max-bytes", "10", "--as", "codex")["results"]
    assert note["truncated"] is True and len(note["body"].encode()) <= 10 and note["body_bytes"] > 10
    text = query(vault, "get", "priya", "--max-bytes", "10", "--text", "--as", "codex")
    assert "(cut at 10 bytes of" in text.stdout


def test_get_reads_freshness_from_frontmatter(tmp_path: Path) -> None:
    clear_frontmatter_cache()
    vault = build_privacy_vault(tmp_path)
    config = vault / "scout-config.yaml"
    config.write_text(config.read_text(encoding="utf-8") + DELEGATES_BLOCK, encoding="utf-8")
    rel = "knowledge-base/topics/misc/fresh.md"
    (vault / rel).write_text(
        "---\ntitle: Fresh\nlast_updated: 2026-11-20\nlast_verified: 2026-11-27\n"
        "verified_against: [slack]\n---\n\nBody.\n",
        encoding="utf-8",
    )
    commit_files(vault, "a fresh note", "scout-config.yaml", rel)  # a delegate reads what is committed
    out = ok(vault, "get", rel, "--as", "gemini")["results"]
    assert out["freshness"] == {
        "last_updated": "2026-11-20",
        "last_verified": "2026-11-27",
        "verified_against": ["slack"],
    }
    assert out["body"] == "Body.\n"


# ----- related --------------------------------------------------------------------------


def test_related_follows_typed_relationships_within_the_view(vault: Path) -> None:
    out = ok(vault, "related", "priya", "--as", "antigravity")
    assert out["entity"] == {"name": "priya", "path": PRIYA}
    rows = {r["entity"]: r for r in out["results"]}
    assert rows["widget"]["path"] == WIDGET and rows["widget"]["via"] == "works_on"
    assert all(r["hops"] == 1 for r in out["results"])
    assert not any(r["path"] == SAM for r in out["results"])
    no_canaries(json.dumps(out))


def test_related_resolves_an_alias_for_an_agent_that_sees_it(vault: Path) -> None:
    out = ok(vault, "related", "Sammy", "--as", "codex")
    assert out["entity"]["name"] == "sam"
    assert query(vault, "related", "Sammy", "--as", "gemini").exit_code == 1


# ----- vault, audit and the gates around it ---------------------------------------------


def test_the_vault_comes_from_configuration_not_the_cwd(vault: Path) -> None:
    out = json.loads(runner.invoke(app, ["query", "info", "--as", "codex"], env={"SCOUT_DATA_DIR": str(vault)}).stdout)
    assert out["vault"] == str(vault)
    result = runner.invoke(app, ["query", "info", "--as", "codex"], env={})
    assert result.exit_code == 1 and json.loads(result.stdout)["error"]["kind"] == "no_vault"


def test_every_call_is_audited_with_its_agent(vault: Path) -> None:
    before = len(audit_rows(vault)) if (vault / ".scout-logs" / "kb-reads.jsonl").exists() else 0
    ok(vault, "search", "widget", "--as", "antigravity")
    query(vault, "get", SAM, "--as", "gemini")
    query(vault, "info", "--as", "codex", env={"SCOUT_READER": "delegate:gemini"})
    rows = audit_rows(vault)[before:]
    assert [(r["command"], r["agent"], r["reader"]) for r in rows] == [
        ("query-search", "antigravity", "elsewhere"),
        ("query-get", "gemini", "delegate:gemini"),
        ("query-info", "codex", "delegate:gemini"),
    ]
    assert rows[0]["paths_returned"] >= 1
    assert rows[1]["paths_denied"] == 1 and rows[2]["paths_denied"] == 1
    assert all("widget" not in json.dumps(r) for r in rows)  # counts and a hash, never the words or paths


@pytest.mark.parametrize("verb", aq.VERBS)
def test_a_delegate_checkout_may_run_every_query_verb(verb: str) -> None:
    assert delegate_write_refusal(["query", verb, "--as", "codex"], {"SCOUT_READER": "delegate:codex"}) is None


@pytest.mark.parametrize(
    "command",
    ["cat $(scoutctl query search widget --text --as codex)", "scoutctl query related priya --text | xargs cat"],
)
def test_reading_the_paths_query_prints_counts_as_a_raw_kb_read(command: str) -> None:
    assert raw_kb_read(command)


def test_the_query_itself_isnt_a_raw_read() -> None:
    assert not raw_kb_read("scoutctl query search widget --as codex")


# ----- the helpers, directly --------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "fm", "body"),
    [
        ("---\ntitle: T\n---\n\nBody\n", {"title": "T"}, "Body\n"),
        ("---\n---\nBody\n", {}, "Body\n"),
        ("No frontmatter\n", {}, "No frontmatter\n"),
        ("---\ntitle: T\nnever closed\n", {}, "---\ntitle: T\nnever closed\n"),
        ("---\n: : bad: [yaml\n---\nBody\n", {}, "---\n: : bad: [yaml\n---\nBody\n"),
        ("---\n- a list\n---\nBody\n", {}, "---\n- a list\n---\nBody\n"),
    ],
    ids=["normal", "empty", "none", "unclosed", "bad-yaml", "not-a-mapping"],
)
def test_split_frontmatter(text: str, fm: dict[str, Any], body: str) -> None:
    assert aq._split(text) == (fm, body)


def test_title_falls_back_from_title_to_heading_to_name_to_file() -> None:
    assert aq._title({"title": " T "}, "# H", "a/b.md") == "T"
    assert aq._title({"name": "n"}, "text\n# H\n", "a/b.md") == "H"
    assert aq._title({"name": "n"}, "text", "a/b.md") == "n"
    assert aq._title({}, "text", "a/b.md") == "b"


def test_body_start_counts_the_frontmatter() -> None:
    assert aq._body_start("plain\n") == 1
    assert aq._body_start("---\na: 1\nb: 2\n---\nbody\n") == 5


def test_a_long_line_is_clipped_around_the_first_term() -> None:
    line = "x" * 500 + " widget " + "y" * 500
    clipped = aq._clip(line, ["widget"])
    assert "widget" in clipped and clipped.startswith("…") and clipped.endswith("…")
    assert len(clipped) <= aq.SNIPPET_WIDTH + 2
    assert aq._clip("z" * 500, ["widget"]).startswith("zzz")  # no term in it: from the start


def test_an_archived_or_logged_note_ranks_below_a_canonical_one() -> None:
    assert aq._folder_weight("knowledge-base/projects/archived/old/old.md") < 0
    assert aq._folder_weight("knowledge-base/session-log/2026-11.md") < 0
    assert aq._folder_weight("knowledge-base/projects/w/w.md") > aq._folder_weight("knowledge-base/misc.md")


def test_a_note_gone_between_search_and_read_is_left_out(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real = aq._read_text

    def flaky(v: Path, reader: str, rel: str) -> Any:
        if rel == WIDGET:
            raise aq.QueryError("denied", "gone", 3)
        return real(v, reader, rel)

    monkeypatch.setattr(aq, "_read_text", flaky)
    result = aq.search(vault, "elsewhere", "widget", "kb", 10)
    assert WIDGET not in [r["path"] for r in result.results] and result.results


def test_dates_in_frontmatter_come_out_as_strings() -> None:
    import datetime as dt

    assert aq._scalar({"a": [dt.date(2026, 11, 28)], 1: "x"}) == {"a": ["2026-11-28"], "1": "x"}


def test_text_output_for_people(vault: Path) -> None:
    info = query(vault, "info", "--text", "--as", "codex")
    assert info.exit_code == 0 and info.stdout.startswith("view: delegate (includes private notes)")
    for args, line in (
        (("get", "nobody"), "No note matches 'nobody'."),
        (("related", "nobody"), "Nothing related to 'nobody'."),
        (("search", "zeppelin"), "No notes matched."),
    ):
        assert query(vault, *args, "--text", "--as", "codex").stdout.strip() == line
    limited = query(vault, "search", "widget", "--limit", "1", "--text", "--as", "codex").stdout.splitlines()
    assert len(limited) == 2 and limited[1].endswith("more; raise --limit or narrow --in)")
    related = query(vault, "related", "priya", "--text", "--as", "codex")
    assert "works_on → widget" in related.stdout and "[private] [1] works_with → sam" in related.stdout
    got = query(vault, "get", "priya", "--text", "--as", "codex").stdout.splitlines()
    assert got[0] == PRIYA and got[1].startswith("last_updated: None")
    failed = query(vault, "get", SAM, "--text", "--as", "gemini")
    assert failed.exit_code == 3 and failed.stdout == ""
    assert "scoutctl query get: Scout can't share that note" in failed.stderr


def test_a_kb_error_is_a_bad_call(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.errors import KBError

    def broken(*_a: object, **_k: object) -> Any:
        raise KBError("the KB can't be read")

    monkeypatch.setattr(aq, "related", broken)
    result = query(vault, "related", "priya", "--as", "codex")
    assert result.exit_code == 2
    assert json.loads(result.stdout)["error"] == {"kind": "kb_error", "message": "the KB can't be read"}


def test_a_deleted_cwd_still_finds_the_configured_vault(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def gone() -> Path:
        raise FileNotFoundError("cwd deleted")

    monkeypatch.setattr(Path, "cwd", staticmethod(gone))
    result = runner.invoke(app, ["query", "info", "--as", "codex"], env={"SCOUT_DATA_DIR": str(vault)})
    assert result.exit_code == 0 and json.loads(result.stdout)["vault"] == str(vault)


# ----- changes, list, links ------------------------------------------------------------------


def test_changes_lists_the_commits_an_agent_may_see_newest_first(vault: Path) -> None:
    codex = ok(vault, "changes", "--as", "codex", "--since", "1w")
    gemini = ok(vault, "changes", "--as", "gemini", "--since", "1w")
    assert codex["since"] == "1w" and codex["truncated"] is False
    seen = {n["path"] for c in codex["results"] for n in c["notes"]}
    assert SAM in seen and PRIYA in seen
    assert all(c["date"] and len(c["sha"]) == 40 for c in codex["results"])
    assert all(not n["private"] for c in gemini["results"] for n in c["notes"])
    assert SAM not in json.dumps(gemini) and PRIYA in json.dumps(gemini)
    no_canaries(json.dumps(gemini))
    dates = [c["date"] for c in codex["results"]]
    assert dates == sorted(dates, reverse=True)
    one = ok(vault, "changes", "--as", "codex", "--since", "1w", "--limit", "1")
    assert len(one["results"]) == 1 and one["truncated"] is True


@pytest.mark.parametrize(("since", "code"), [("2099-01-01", 1), ("no-such-rev", 2), ("2026-02-30", 2)])
def test_changes_with_nothing_or_a_bad_since(vault: Path, since: str, code: int) -> None:
    result = query(vault, "changes", "--as", "codex", "--since", since)
    assert result.exit_code == code, result.output


def test_list_shows_a_folders_notes_and_subfolders(vault: Path) -> None:
    top = ok(vault, "list", "knowledge-base", "--as", "codex")["results"]
    folders = {f["path"]: f["notes"] for f in top["folders"]}
    assert folders["knowledge-base/people"] == 2 and "knowledge-base/projects" in folders
    people = ok(vault, "list", "knowledge-base/people", "--as", "codex")["results"]
    assert [n["path"] for n in people["notes"]] == [PRIYA, SAM] and people["folders"] == []
    assert next(n for n in people["notes"] if n["path"] == SAM)["private"] is True
    hidden = ok(vault, "list", "knowledge-base/people", "--as", "gemini")
    assert [n["path"] for n in hidden["results"]["notes"]] == [PRIYA]
    assert {f["path"]: f["notes"] for f in ok(vault, "list", "knowledge-base", "--as", "gemini")["results"]["folders"]}[
        "knowledge-base/people"
    ] == 1
    no_canaries(json.dumps(hidden))


@pytest.mark.parametrize("folder", ["../etc", "knowledge-base/../x", ".scout-state", "knowledge-base/*"])
def test_list_refuses_what_isnt_a_folder(vault: Path, folder: str) -> None:
    assert query(vault, "list", folder, "--as", "codex").exit_code == 2


def test_list_of_an_empty_folder_is_nothing(vault: Path) -> None:
    assert query(vault, "list", "knowledge-base/nothing-here", "--as", "codex").exit_code == 1


def test_links_both_ways_within_what_the_agent_sees(vault: Path) -> None:
    codex = ok(vault, "links", "priya", "--as", "codex")["results"]
    assert codex["note"]["path"] == PRIYA
    assert [n["path"] for n in codex["links_to"]] == [SAM]
    assert "knowledge-base/personal/task-buy-gift.md" in [n["path"] for n in codex["linked_from"]]
    gemini = ok(vault, "links", "priya", "--as", "gemini")
    # The line that links sam is redacted from gemini's view, as from its mirror: no link, not even unresolved.
    assert gemini["results"]["links_to"] == [] and gemini["results"]["unresolved"] == []
    assert [n["path"] for n in gemini["results"]["linked_from"]] == ["knowledge-base/personal/task-buy-gift.md"]
    no_canaries(json.dumps(gemini))
    widget = ok(vault, "links", WIDGET, "--as", "gemini")["results"]
    assert [n["path"] for n in widget["linked_from"]] == [PRIYA]
    assert widget["linked_from"][0]["lines"][0]["text"]
    assert query(vault, "links", "Nobody At All", "--as", "codex").exit_code == 1


def test_the_new_verbs_print_text_too(vault: Path) -> None:
    for args in (("changes", "--since", "1w"), ("list", "knowledge-base/people"), ("links", "priya")):
        result = query(vault, *args, "--as", "codex", "--text")
        assert result.exit_code == 0 and result.stdout.strip(), result.output
