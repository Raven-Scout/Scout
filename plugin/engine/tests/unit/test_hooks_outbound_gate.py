"""outbound-gate: check-outbound on a Slack / connector write tool's own input (hard-rule audit row 2b, #453).

Over the privacy fixture vault: ``task-renew-permit`` and ``sam`` (alias ``Sammy``) are private notes,
so a message naming them may not reach a shared surface. Runs are denied, the owner is warned (#504
option B; #517: any reader but exactly ``owner`` is a run).
"""

from __future__ import annotations

import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from scout.hooks import outbound_gate as gate
from scout.kb import outbound
from scout.kb.ontology import clear_frontmatter_cache
from tests.unit._prefilter_root import with_prefilter
from tests.unit.privacy_vault_helpers import build_privacy_vault

PLUGIN = Path(__file__).parent.parent.parent.parent
RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}
SEND = "mcp__claude_ai_Slack__slack_send_message"
PRIVATE = "Scout briefing ready.\n- Remember task-renew-permit before Friday."
CLEAN = "Scout briefing ready.\n- Review the PROJ-1234 rollout with Priya."


@pytest.fixture(scope="module")
def shared_vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_privacy_vault(tmp_path_factory.mktemp("outbound-gate"))


@pytest.fixture
def vault(shared_vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    clear_frontmatter_cache()
    outbound.clear_cache()
    for log in (shared_vault / ".scout-logs").glob("*.jsonl"):
        log.unlink()
    monkeypatch.setenv("SCOUT_DATA_DIR", str(shared_vault))
    return shared_vault


def _payload(tool: str, tool_input: dict, cwd: Path) -> io.StringIO:
    # cwd before the tool call, as Claude Code sends it: the shell stage reads only a top-level cwd it can
    # prove is one, and starts Python for any other.
    return io.StringIO(json.dumps({"cwd": str(cwd), "tool_name": tool, "tool_input": tool_input}))


def _decide(vault: Path, tool: str, tool_input: dict, env=RUN):
    return gate.run(stdin=_payload(tool, tool_input, vault), env=env)


def _reason(out) -> str:
    assert out is not None, "expected a deny"
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    assert spec["permissionDecisionReason"].startswith(gate.MARK)
    return spec["permissionDecisionReason"]


def _no_leak(text: str) -> None:
    for term in ("renew", "permit", "sammy"):
        assert term not in text.lower()


def _rows(vault: Path) -> list[dict]:
    log = vault / ".scout-logs" / "kb-reads.jsonl"
    return [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []


# --- which tools ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tool", "surface"),
    [
        (SEND, "slack"),
        ("mcp__claude_ai_Slack__slack_send_message_draft", "slack"),
        ("mcp__claude_ai_Slack__slack_schedule_message", "slack"),
        ("mcp__plugin_slack_slack__slack_update_canvas", "slack"),
        ("mcp__slack__slack_create_list", "slack"),
        ("mcp__slack__slack_add_list_record", "slack"),
        ("mcp__claude_ai_Gmail__create_draft", "connector_write"),
        ("mcp__claude_ai_Linear__save_comment", "connector_write"),
        ("mcp__linear__linear_create_issue", "connector_write"),
        ("mcp__calendar__gcal_update_event", "connector_write"),
    ],
)
def test_write_tools_map_to_their_shared_surface(tool, surface):
    assert gate.surface_for(tool) == surface


@pytest.mark.parametrize(
    "tool",
    [
        "mcp__claude_ai_Slack__slack_read_channel",
        "mcp__claude_ai_Slack__slack_search_public_and_private",
        "mcp__claude_ai_Slack__slack_get_file_upload_url",
        "mcp__claude_ai_Linear__list_issues",
        "mcp__claude_ai_Gmail__get_thread",
        "mcp__gcal__gcal_list_events",
        "Bash",
        "mcp__bare",
    ],
)
def test_reads_and_non_mcp_tools_are_not_gated(tool):
    assert gate.surface_for(tool) is None


# --- scheduled runs: blocked ---------------------------------------------------------------


def test_run_blocks_a_slack_send_naming_a_private_note(vault):
    reason = _reason(_decide(vault, SEND, {"channel_id": "U0123456789", "message": PRIVATE}))
    assert "`message` line 2" in reason and "slack" in reason
    _no_leak(reason)
    (row,) = _rows(vault)
    assert row["blocked"] is True and row["command"] == "hook outbound-gate" and row["surface"] == "slack"
    events = "".join(p.read_text() for p in (vault / ".scout-logs").glob("schedule-events-*.jsonl"))
    assert '"privacy.outbound_blocked"' in events and "renew" not in events


def test_run_checks_every_string_field_nested_too(vault):
    tool_input = {"channel": "C0123456789", "blocks": [{"type": "section", "text": {"text": "See [[sam]]."}}]}
    reason = _reason(_decide(vault, "mcp__claude_ai_Slack__slack_send_message_draft", tool_input))
    assert "`blocks.0.text.text` line 1" in reason


def test_run_blocks_a_connector_write(vault):
    reason = _reason(_decide(vault, "mcp__claude_ai_Linear__save_comment", {"body": "Ask Sammy first."}))
    assert "connector_write" in reason


def test_run_blocks_a_scheduled_slack_message(vault):
    _reason(_decide(vault, "mcp__claude_ai_Slack__slack_schedule_message", {"text": PRIVATE, "post_at": 1}))


# --- allowed -------------------------------------------------------------------------------


def test_run_lets_a_clean_send_through(vault):
    assert _decide(vault, SEND, {"channel_id": "U0123456789", "message": CLEAN}) is None
    assert _rows(vault) == []


def test_reads_never_start_the_check(vault, monkeypatch):
    monkeypatch.setattr(gate, "flagged_fields", lambda *a: pytest.fail("a read was checked"))
    assert _decide(vault, "mcp__claude_ai_Slack__slack_search_public", {"query": PRIVATE}) is None


def test_owner_only_surface_overlay_lets_it_through(vault, monkeypatch):
    # A vault that made Slack owner-only (policy overlay) has nothing to hold back there.
    monkeypatch.setattr(gate, "flagged_fields", lambda v, i, s: {})
    assert _decide(vault, SEND, {"message": PRIVATE}) is None


# --- the owner's own session: warned, never blocked -----------------------------------------


@pytest.mark.parametrize("env", [{}, {"SCOUT_READER": "owner"}])
def test_owner_is_warned_not_blocked(vault, env):
    out = _decide(vault, SEND, {"message": PRIVATE}, env=env)
    assert out is not None
    assert "permissionDecision" not in out["hookSpecificOutput"]
    assert out["systemMessage"].startswith(gate.MARK) and "Privacy warning" in out["systemMessage"]
    assert out["hookSpecificOutput"]["additionalContext"] == out["systemMessage"]
    _no_leak(out["systemMessage"])
    (row,) = _rows(vault)
    assert row["blocked"] is False and row["event"] == "privacy.outbound_warned" and row["reader"] == "owner"


def test_owner_clean_send_is_silent(vault):
    assert _decide(vault, SEND, {"message": CLEAN}, env={}) is None


@pytest.mark.parametrize("env", [{"SCOUT_READER": ""}, {"SCOUT_READER": "Owner"}, {"SCOUT_READER": "agent:group:ops"}])
def test_any_reader_but_exactly_owner_is_blocked(vault, env):
    _reason(_decide(vault, SEND, {"message": PRIVATE}, env=env))


# --- no vault --------------------------------------------------------------------------------


def test_owner_outside_any_vault_is_not_checked(tmp_path, monkeypatch):
    monkeypatch.delenv("SCOUT_DATA_DIR", raising=False)
    assert gate.run(stdin=_payload(SEND, {"message": PRIVATE}, tmp_path), env={}) is None


def test_run_with_no_vault_to_check_against_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(tmp_path / "not-a-vault"))
    assert "could not run" in _reason(gate.run(stdin=_payload(SEND, {"message": CLEAN}, tmp_path), env=RUN))


# --- malformed input -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw",
    ["not json", "[]", "{}", json.dumps({"tool_name": SEND}), json.dumps({"tool_name": SEND, "tool_input": "x"})],
)
def test_malformed_payload_fails_closed_in_a_run(vault, raw):
    assert "could not run" in _reason(gate.run(stdin=io.StringIO(raw), env=RUN))


@pytest.mark.parametrize("raw", ["not json", json.dumps({"tool_name": SEND})])
def test_malformed_payload_only_warns_the_owner(vault, raw):
    out = gate.run(stdin=io.StringIO(raw), env={})
    assert out is not None and "permissionDecision" not in out["hookSpecificOutput"]
    assert "could not run" in out["systemMessage"]


def test_a_check_error_fails_closed_in_a_run(vault, monkeypatch):
    def boom(*_a):
        raise RuntimeError("bug")

    monkeypatch.setattr(gate, "flagged_fields", boom)
    assert "RuntimeError" in _reason(_decide(vault, SEND, {"message": CLEAN}))


def test_a_block_stands_when_its_record_cant_be_written(vault, monkeypatch):
    from scout import error_log, jsonl_log

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr("scout.kb.read_log.log_event", boom)
    _no_leak(_reason(_decide(vault, SEND, {"channel_id": "U0123456789", "message": PRIVATE})))
    assert [r["where"] for r in jsonl_log.read(error_log.errors_path(vault))] == ["hook:outbound-gate:record"]


def test_main_prints_the_decision(vault, monkeypatch, capsys):
    for k, v in RUN.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("sys.stdin", _payload(SEND, {"message": PRIVATE}, vault))
    assert gate.main() == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecision"] == "deny"
    monkeypatch.setattr("sys.stdin", _payload(SEND, {"message": CLEAN}, vault))
    assert gate.main() == 0
    assert capsys.readouterr().out == ""


# --- hooks.json wiring -----------------------------------------------------------------------


def _entry() -> dict:
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    (entry,) = [h for h in hooks if "outbound-gate" in h["hooks"][0]["command"]]
    return entry


def _sh(env: dict, payload: str, cwd: Path, root: Path = PLUGIN) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER", "SCOUT_DATA_DIR")}
    full = {**clean, **env, "CLAUDE_PLUGIN_ROOT": str(with_prefilter(root))}
    cmd = _entry()["hooks"][0]["command"]
    return subprocess.run(
        ["sh", "-c", cmd], env=full, cwd=cwd, input=payload, capture_output=True, text=True, timeout=60
    )


# --- which names are checked: the matcher, the shell filter and the Python rule --------------
# One table for all three. A name is checked unless it says that it only reads.

READS = """
    list_issues get_issue list_teams list_comments get_status_updates list_issue_labels get_project search get fetch
    search_threads get_thread list_drafts get_draft list_events search_files list_recent_files
    slack_read_channel slack_search_public_and_private slack_get_file_upload_url slack_list_channel_members
    gcal_list_events google_calendar_list_events linear_get_issue get_pull_request_reviews get_schedule
    list_edited_files get_updates list_updates
    ListIssues ListTeams RetrieveEntities SearchEntities DescribeEntityTypes ListProjectUpdates GetProjectUpdateDraft
    ListCreatedIssues ListIssueLabels QueryIssueActivity ViewImage AggregateProjects ReadFile ListReleaseNotes
    listFolders getMessage searchJiraIssuesUsingJql getURL GETIssue SlackReadChannel
    list-issues get-issue-statuses notion-search notion-get-users List-Issues List_Issues
    LIST_ISSUES GMAIL_FETCH_EMAILS _get_thread
    asana_get_task asana-search-tasks hubspot-list-objects clickup_get_task ClickupGetTask
    retrieve_page retrieve-page aggregate_projects BrowseFolders RetrieveComments
    related links info
""".split()

CHECKED = """
    send_message create_draft save_issue save_comment linear_create_issue gcal_update_event slack_send_message
    slack_schedule_message slack_create_list slack_add_list_record slack_update_list slack_add_reaction
    CreateIssue UpdateIssue BulkUpdateIssue PostComment ResolveComment PinDocument UpsertProjectUpdateDraft
    UpsertInitiativeUpdateDraft SubmitPullRequestReview EnablePullRequestAutoMerge PrepareFileUpload RunAutomation
    AddTeamMember BulkAddTeamMember RestoreIssue RetireIssueLabel DeleteComment EditComment MergeIssueLabels
    SaveReviewCriterion ShareDocument SetReminder RemoveTeamMember CreateInitiativeUpdate UpdateRelease
    CreateDocument UpdateDocument RerunPullRequestReview RetryPullRequestCheck UpdateIssueView
    createIssue sendMessage addCommentToJiraIssue SendHTTPRequest XMLUpload SlackSendMessage
    create-issue notion-create-pages notion-update-page Create-Issue Create_Issue CREATE_ISSUE GMAIL_SEND_EMAIL
    issue_create issue-write IssueCreate bulk_label
    get_or_create_channel GetOrCreateChannel find_and_modify search_and_replace fetch_and_frobnicate
    get_thread_and_reply GetThreadAndArchive list_item_add ListAddItem list_update ViewUpdate view_update_history
    query_execute get_issues_mark_read
    list_item_remove list_item_replace list_rename get_file_and_upload search_and_label find_or_assign
    get-issue-set-status list-x-archive get-issue_set getIssue_set_status _get_draft
    get-saved-filter list-saved-filters notion-get-comments google_calendar_list_reviews asana_list_comments
    retrieve_post retrieve-and-share RetrievePost AggregateThenShare browse_page_comment BrowsePageComment
    issue_read conversations_history tavily_search open_issue OpenIssue related_add add_links information my_links
    frobnicate Frobnicate frobnicate_issue wrap_up getaway_plan listen_channel Listissues reader_sync readable
    lister counter_reset searchlight purge_search_history knowledge_search run_query mark_read
    get_ get- get__issue foo__get_issue _ - 9 ge-t
""".split()

SERVERS = (
    "claude_ai_Linear",
    "plugin_linear_linear",
    "2eb6c542-9e1f-4711-be6b-bc177724ca18",
    "Create_App",
)


def _started(tool: str, tmp: Path, *, shell: str = "/bin/sh", payload: str | None = None) -> bool:
    """Whether the shell filter hands a run's call of ``tool`` to Python (here a stand-in that takes note)."""
    note = tmp / "started"
    note.unlink(missing_ok=True)
    call = {"session_id": "s", "cwd": str(tmp), "tool_name": tool, "tool_input": {"query": "hello"}}
    res = subprocess.run(
        [shell, str(PLUGIN / "hooks" / "prefilter.sh"), "outbound-gate", "/usr/bin/touch", str(note)],
        env={"PATH": "/usr/bin:/bin", "SCOUT_MODE": "research"},
        input=json.dumps(call, separators=(",", ":")) if payload is None else payload,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 200 and res.stdout == "" and res.stderr == "", (tool, res)
    return note.exists()


def test_the_matcher_the_shell_filter_and_the_python_rule_agree(tmp_path):
    matcher = re.compile(_entry()["matcher"])
    table = [(name, False) for name in READS] + [(name, True) for name in CHECKED]
    assert len({name for name, _ in table}) == len(table)
    wrong = []
    for i, (name, checked) in enumerate(table):
        tool = f"mcp__{SERVERS[i % len(SERVERS)]}__{name}"
        got = {
            "matcher": bool(matcher.search(tool)) or not checked,
            "shell": _started(tool, tmp_path),
            "python": gate.surface_for(tool) is not None,
        }
        if got != {"matcher": True, "shell": checked, "python": checked}:
            wrong.append((tool, checked, got))
    assert wrong == []


def test_the_shell_and_python_go_by_the_same_patterns():
    res = subprocess.run(
        ["/bin/sh", str(PLUGIN / "hooks" / "prefilter.sh"), "print-outbound-patterns"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert res.stdout.splitlines() == [gate.CLEAR_READ, gate.DOUBT, gate.PLAIN, gate.HINT]


@pytest.mark.parametrize("shell", [s for s in ("/bin/bash", "/bin/dash") if Path(s).exists()])
def test_other_shells_agree_too(tmp_path, shell):
    for name in (*READS[::9], *CHECKED[::9]):
        tool = f"mcp__claude_ai_Linear__{name}"
        assert _started(tool, tmp_path, shell=shell) == (gate.surface_for(tool) is not None), tool


def test_the_matcher_takes_mcp_tools_only():
    assert not any(re.search(_entry()["matcher"], tool) for tool in ("Bash", "Read", "ListIssues", "mcp__bare"))


@pytest.mark.parametrize("server", ["Get", "Create_App", "claude_ai_Notes__Search_", "slack"])
def test_a_servers_own_name_makes_no_tool_a_read(tmp_path, server):
    # `claude.ai Notes (Search)` is `claude_ai_Notes__Search_`: where the tool's own name starts can't be told.
    tool = f"mcp__{server}__create_note"
    assert gate.surface_for(tool) is not None and _started(tool, tmp_path)


def test_a_server_name_that_ends_in_an_underscore(tmp_path):
    # `Notes (Search)` is `Notes__Search_`, and `Notes!` is `Notes_`: the tool's name then seems to start with `_`,
    # which isn't the usual form of a read, so a part that starts like a write word means it is checked.
    names = {"list_issues": False, "links": False, "ListIssues": False, "get_status_updates": True, "send_note": True}
    for name, checked in names.items():
        tool = f"mcp__Notes___{name}"
        assert (gate.surface_for(tool) is not None, _started(tool, tmp_path)) == (checked, checked), name


READ = '"tool_name":"mcp__s__list_issues"'
WRITE = '"tool_name":"mcp__s__create_issue"'


@pytest.mark.parametrize(
    "payload",
    [
        "{" + READ + "," + WRITE + "}",
        "{" + WRITE + "," + READ + "}",
        "{" + WRITE + ',"tool_input":{' + READ + "}}",
        "{" + READ + "," + READ + "}",
        '{"tool_name" : \n "mcp__s__create_issue","tool_input":{' + READ + "}}",
        '{"tool_name":["mcp__s__list_issues"]}',
        '{"tool_name":"a clear read"}',
        '{"tool_name":"mcp__s__list_\\u0069ssues"}',
        '{"tool_name":"mcp__s__list_issues\\n"}',
        "{" + READ + r',"tool\u005fname":"mcp__s__create_issue"}',
        r'{"tool\u005Fname":"mcp__s__create_issue",' + READ + "}",
        "{" + READ + r',"\u0074ool_name":"mcp__s__create_issue"}',
        r'{"tool\u005fname":"mcp__s__list_issues"}',
        '{"tool_name":"mcp__s__list_issués"}',
        '{"tool_name":"list_issues"}',
        '{"tool_input":{}}',
        "not json",
        "",
    ],
)
def test_a_payload_with_no_single_plain_name_goes_to_python(tmp_path, payload):
    assert _started("", tmp_path, payload=payload)


def test_a_name_inside_the_calls_own_text_changes_nothing(tmp_path):
    for name, checked in (("list_issues", False), ("create_issue", True)):
        text = json.dumps({"tool_name": "mcp__s__create_issue", "x": '"tool_name":"mcp__s__list_issues"'})
        call = json.dumps({"tool_name": f"mcp__s__{name}", "tool_input": {"query": text}})
        assert _started("", tmp_path, payload=call) is checked


# The usual form of a read (one service name at most, a read verb, then `_` or nothing), and a part that starts like
# a write word. Written out here, not taken from the gate.
_PLAIN_READ = re.compile(
    r"^(?:(?:slack|gmail|gcal|google|calendar|linear|github|gh|drive|notion|jira|confluence)_)?"
    r"(?:get|list|search|read|find|fetch|query|lookup|view|describe|count)(?:_|$)",
    re.IGNORECASE,
)
_WRITE_PART = re.compile(
    r"(?:^|[_\s-])(?:send|create|update|save|post|add|delete|remove|schedule|comment|reply|draft|upload|"
    r"edit|merge|close|reopen|set|archive|review|forward|complete|write|publish|share|invite)",
    re.IGNORECASE,
)


def _checked(name: str) -> bool:
    return gate.surface_for(f"mcp__s__{name}") is not None


def test_a_name_with_a_write_part_is_checked_unless_it_has_the_usual_form_of_a_read():
    first = (
        "get list search retrieve aggregate browse Get getIssue asana_get google_calendar_list notion-get _get".split()
    )
    second = "send create update saved posts add delete remove schedule comments reply draft upload edit merge".split()
    second += (
        "close reopen set archive review forward complete write publish share invite SEND Set issue status".split()
    )
    names = [
        f"{a}{x}{b}{y}{c}"
        for a in first
        for x in "_-"
        for b in ("issue", "x", "Issue", "and", *second)
        for y in ("_", "-", "")
        for c in ("status", "Status", *second)
    ]
    must = [n for n in names if _WRITE_PART.search(n) and not _PLAIN_READ.search(n)]
    assert len(must) > 20_000
    assert [n for n in must if not _checked(n)] == []


WRITE_WORDS = {
    "list_item_{}": (
        "create add delete remove send save edit write insert append upsert replace modify destroy publish mark"
    ),
    "get_item_and_{}": (
        "update set post reply comment share upload schedule merge close reopen archive forward move apply run "
        "label assign invite notify trash submit respond pin"
    ),
    "list_{}": "update set move rename reset clear execute",
    "Retrieve.{}": (
        "send create update save post add delete remove schedule comment reply draft upload share invite label"
    ),
}


@pytest.mark.parametrize("form", WRITE_WORDS)
def test_each_write_word_takes_a_read_back(form):
    camel = form.replace("_", ".").title().replace(".", "")
    for word in WRITE_WORDS[form].split():
        for name in (form.replace(".", "_").format(word), form.replace(".", "-").format(word)):
            assert _checked(name), name
        assert _checked(camel.format(word.title())), (camel, word)


def test_only_these_verbs_start_a_read():
    verbs = "get list search read find fetch query lookup view describe count retrieve aggregate browse".split()
    others = "open run load show check watch pull sync download export call ask execute generate analyze whoami".split()
    assert [v for v in (*verbs, *others) if not _checked(f"{v}_issue")] == verbs


def test_a_name_that_only_looks_like_a_read_to_python_is_checked():
    # The Kelvin sign lower-cases to `k`, and `$` matches before a last newline.
    for name in ("list_\u212aeys", "\u017fearch_issues", "list_issues\n", "list_issues "):
        assert _checked(name), ascii(name)


@pytest.mark.parametrize("program", ["grep", "sed"])
@pytest.mark.parametrize("fails", ["/usr/bin/false", "/nonexistent/program"])
def test_a_failing_grep_or_sed_makes_no_call_a_read(tmp_path, program, fails):
    source = (PLUGIN / "hooks" / "prefilter.sh").read_text(encoding="utf-8")
    start = source.index("names_a_clear_read() {")
    body = source[start : source.index("\n}\n", start)]
    assert body.count(f"    tool {program}\n") == 1
    script = tmp_path / "prefilter.sh"
    script.write_text(source.replace(body, body.replace(f"    tool {program}\n", f"    t={fails}\n")), encoding="utf-8")
    note = tmp_path / "started"
    for tool in ("mcp__s__list_issues", "mcp__s__create_issue"):
        note.unlink(missing_ok=True)
        res = subprocess.run(
            ["/bin/sh", str(script), "outbound-gate", "/usr/bin/touch", str(note)],
            env={"PATH": "/usr/bin:/bin", "SCOUT_MODE": "research"},
            input=json.dumps({"cwd": str(tmp_path), "tool_name": tool, "tool_input": {}}),
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 200 and note.exists(), (tool, res)


# --- tools that stay on this screen: the owner isn't warned, a run is checked --------------------


def test_the_owner_is_not_warned_about_a_tool_that_stays_on_this_screen(vault):
    text = {"text": PRIVATE}
    for tool in ("mcp__ccd_turn__wrap_up", "mcp__visualize__show_widget", "mcp__ccd_sidebar__create_group"):
        assert _decide(vault, tool, text, env={}) is None
        _reason(_decide(vault, tool, text))
        _reason(_decide(vault, tool, text, env={"SCOUT_READER": "agent:group:ops"}))


@pytest.mark.parametrize(
    "tool",
    [
        "mcp__claude-in-chrome__computer",
        "mcp__Claude_Browser__computer",
        "mcp__computer-use__app_type",
        "mcp__terminal__run_in_terminal",
        "mcp__ccd_session__start_session",
        "mcp__ccd_session_mgmt__send_message",
        "mcp__ccd_pr__bind_pr",
        "mcp__my_visualize__show_widget",
        "mcp__Visualize__show_widget",
        "mcp__crm__visualize__show_widget",
        # A name that could be cut in more than one place: the server isn't certain.
        "mcp__visualize__cloud___send_note",
        "mcp__ccd_turn__crm__send_message",
        "mcp__visualize___send_note",
    ],
)
def test_the_owner_is_still_warned_about_any_other_server(vault, tool):
    out = _decide(vault, tool, {"text": PRIVATE}, env={})
    assert out is not None and "Privacy warning" in out["systemMessage"]


def test_the_screen_list_changes_nothing_for_a_run(vault, monkeypatch):
    tools = [f"mcp__{server}__{tool}" for server in sorted(gate.ON_THIS_SCREEN) for tool in ("wrap_up", "crm__send")]
    tools += ["mcp__visualize__cloud___send_note", "mcp__claude-in-chrome__computer", "mcp__ccd_view__get_layout"]
    calls = [
        (tool, tool_input, env)
        for tool in tools
        for tool_input in ({"text": PRIVATE}, {"text": "Ask Priya first."}, "not an object")
        for env in (RUN, {"SCOUT_READER": "agent:group:ops"})
    ]
    with_the_list = [_decide(vault, tool, tool_input, env=env) for tool, tool_input, env in calls]
    monkeypatch.setattr(gate, "ON_THIS_SCREEN", frozenset())
    assert [_decide(vault, tool, tool_input, env=env) for tool, tool_input, env in calls] == with_the_list
    denied = [call for call, out in zip(calls, with_the_list, strict=True) if out is not None]
    assert denied == [call for call in calls if call[0] != "mcp__ccd_view__get_layout" and "Priya" not in str(call[1])]


def test_a_run_is_denied_a_private_name_in_a_camel_case_write(vault):
    for tool in ("CreateIssue", "PostComment", "BulkUpdateIssue", "ResolveComment", "FrobnicateIssue"):
        reason = _reason(_decide(vault, f"mcp__claude_ai_Linear__{tool}", {"body": "Ask Sammy first."}))
        assert "connector_write" in reason
        assert _decide(vault, f"mcp__claude_ai_Linear__{tool}", {"body": "Ask Priya first."}) is None
    assert _decide(vault, "mcp__claude_ai_Linear__ListIssues", {"filter": {"title": "Ask Sammy first."}}) is None


def test_a_camel_case_write_is_denied_through_the_real_cli_and_a_read_never_starts_it(vault, tmp_path):
    env = {**RUN, "SCOUT_DATA_DIR": str(vault)}
    write = _payload("mcp__claude_ai_Linear__CreateIssue", {"title": PRIVATE}, vault).getvalue()
    res = _sh(env, write, vault)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"
    read = _payload("mcp__claude_ai_Linear__ListIssues", {"query": PRIVATE}, vault).getvalue()
    res = _sh(env, read, vault, root=tmp_path / "missing")
    assert (res.returncode, res.stdout, res.stderr) == (0, "", "")


def test_owner_outside_a_vault_exits_in_the_shell_without_python(tmp_path):
    payload = _payload(SEND, {"message": PRIVATE}, tmp_path).getvalue()
    res = _sh({}, payload, tmp_path, root=tmp_path / "missing")
    assert res.returncode == 0 and res.stdout == "" and res.stderr == ""


def test_run_send_is_denied_through_the_real_cli(vault):
    payload = _payload(SEND, {"message": PRIVATE}, vault).getvalue()
    res = _sh({**RUN, "SCOUT_DATA_DIR": str(vault)}, payload, vault)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_run_fails_closed_when_scoutctl_cannot_run(vault, tmp_path):
    payload = _payload(SEND, {"message": CLEAN}, vault).getvalue()
    res = _sh({**RUN, "SCOUT_DATA_DIR": str(vault)}, payload, vault, root=tmp_path / "missing")
    assert res.returncode == 2 and gate.MARK in res.stderr


def test_owner_in_a_vault_is_only_warned_when_scoutctl_cannot_run(vault, tmp_path):
    payload = _payload(SEND, {"message": CLEAN}, vault).getvalue()
    res = _sh({}, payload, vault, root=tmp_path / "missing")
    assert res.returncode == 1 and "Warning" in res.stderr


# --- the gate's own deadline ------------------------------------------------------------------
# Claude Code lets a call through when a PreToolUse hook times out, and drops its output, so a slow
# check must decide inside hooks.json's 15 s. It runs in a child process: the deadline ends it with os._exit.

SLOW_GATE = """
import io, json, sys, time
from scout.hooks import outbound_gate as gate
gate.flagged_fields = lambda *a, **k: time.sleep(30) or {}
call = {"tool_name": "mcp__s__slack_send_message", "tool_input": {"message": "hi"}, "cwd": sys.argv[1]}
sys.stdin = io.StringIO(json.dumps(call))
gate.main(deadline_s=float(sys.argv[2]))
"""


def _slow_gate(vault: Path, env: dict[str, str], deadline_s: float, timeout: float) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    return subprocess.run(
        [sys.executable, "-c", SLOW_GATE, str(vault), str(deadline_s)],
        env={**clean, "SCOUT_DATA_DIR": str(vault), **env},
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_a_check_past_its_deadline_denies_a_run(vault):
    out = json.loads(_slow_gate(vault, RUN, 0.5, timeout=20).stdout)
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert "ran out of time" in out["hookSpecificOutput"]["permissionDecisionReason"]


def test_a_check_past_its_deadline_warns_the_owner(vault):
    assert "ran out of time" in json.loads(_slow_gate(vault, {}, 0.5, timeout=20).stdout)["systemMessage"]


def test_without_the_deadline_a_slow_check_outlasts_the_hook(vault):
    """What the deadline is for: the same slow check with no deadline in reach is still running."""
    with pytest.raises(subprocess.TimeoutExpired):
        _slow_gate(vault, RUN, 60, timeout=3)


def test_the_deadline_sits_inside_the_hooks_timeout():
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]["PreToolUse"]
    (entry,) = [e for e in hooks if "hook outbound-gate" in e["hooks"][0]["command"]]
    assert gate.DEADLINE_S + 3 <= entry["hooks"][0]["timeout"]


# --- cost: the private terms are built once per tool call, not once per field ------------


def test_many_fields_build_the_private_terms_once(vault, monkeypatch):
    """Each build walks the vault, so a call with eleven strings ran past DEADLINE_S on a real vault."""
    calls = {"terms": 0, "shared": 0}
    real_terms, real_shared = outbound.private_terms, outbound.with_shared

    def counted_terms(*a, **k):
        calls["terms"] += 1
        return real_terms(*a, **k)

    def counted_shared(*a, **k):
        calls["shared"] += 1
        return real_shared(*a, **k)

    monkeypatch.setattr(outbound, "private_terms", counted_terms)
    monkeypatch.setattr(outbound, "with_shared", counted_shared)
    tool_input = {f"field_{i}": CLEAN for i in range(11)} | {"text": PRIVATE}

    assert gate.flagged_fields(vault, tool_input, "slack") == {"text": [2]}
    assert calls == {"terms": 1, "shared": 1}


def test_an_owner_only_surface_flags_nothing_and_builds_no_terms(vault, monkeypatch):
    monkeypatch.setattr(outbound, "private_terms", lambda *a, **k: pytest.fail("terms were built"))
    assert gate.flagged_fields(vault, {"text": PRIVATE}, "vault") == {}
