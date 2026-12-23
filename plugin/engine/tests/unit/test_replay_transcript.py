from __future__ import annotations

import json

import pytest

from scout.replay.transcript import MAYBE, Call, ToolUse, calls_of, parse_tool_uses


def _use(uid: str, name: str, inp: dict, ts: str | None = None) -> str:
    entry = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": uid, "name": name, "input": inp}]}}
    if ts:
        entry["timestamp"] = ts
    return json.dumps(entry)


def _result(uid: str, *, error: bool = False) -> str:
    block = {"type": "tool_result", "tool_use_id": uid, "content": "ok", "is_error": error}
    return json.dumps({"type": "user", "message": {"content": [block]}})


def test_parses_transcript_with_timestamps() -> None:
    lines = [_use("a", "Read", {"file_path": "x.md"}, "2026-12-18T08:00:00.000Z"), _result("a")]
    (use,) = parse_tool_uses(lines)
    assert (use.seq, use.name, use.error) == (0, "Read", "")
    assert use.ts == pytest.approx(1797580800.0)


def test_parses_stream_without_timestamps() -> None:
    uses = parse_tool_uses([_use("a", "Read", {}), _result("a"), _use("b", "Write", {}), _result("b")])
    assert [(u.seq, u.name, u.ts) for u in uses] == [(0, "Read", None), (1, "Write", None)]


def test_error_result_marks_use() -> None:
    (use,) = parse_tool_uses([_use("a", "Bash", {"command": "gh pr list"}), _result("a", error=True)])
    assert use.error == "failed"


def test_unmatched_tool_use_has_no_result() -> None:
    """A call with no result at all (the run was cut off) did not complete."""
    (use,) = parse_tool_uses([_use("a", "mcp__slack__slack_read_channel", {"channel_id": "C0123456789"})])
    assert use.name.endswith("read_channel") and use.error == "no result"


def test_malformed_lines_skipped() -> None:
    lines = ["", "not json", "[1]", '{"type": "assistant", "message": "x"}', _use("a", "Read", {})]
    assert [u.name for u in parse_tool_uses(lines)] == ["Read"]


def _calls(name: str, inp: dict | None = None, error: str = "") -> list[tuple[str, str, str]]:
    return [(c.connector, c.kind, c.what) for c in calls_of(ToolUse(0, name, inp or {}, None, error))]


UUID = "mcp__1a59c906-04da-521d-bda7-7f71b9f9e01c__"


@pytest.mark.parametrize(
    ("name", "inp", "want"),
    [
        ("mcp__slack__slack_read_channel", {}, ("slack", "read", "read channel")),
        ("mcp__claude_ai_Linear__list_issues", {}, ("linear", "read", "list issues")),
        ("mcp__claude_ai_Google_Calendar__gcal_list_events", {}, ("calendar", "read", "list events")),
        ("mcp__claude_ai_Gmail__gmail_search_messages", {"q": "from:zed"}, ("gmail", "read", "search messages")),
        ("mcp__claude_ai_Notion__notion-search", {}, ("notion", "read", "search")),
        (
            "mcp__claude_ai_Atlassian__searchJiraIssuesUsingJql",
            {},
            ("atlassian", "read", "search jira issues using jql"),
        ),
        ("mcp__claude_ai_Granola__query_granola_meetings", {}, ("granola", "read", "query granola meetings")),
        ("mcp__plugin_slack_slack__slack_read_channel", {}, ("slack", "read", "read channel")),
        ("mcp__plugin_linear_linear__list_issues", {}, ("linear", "read", "list issues")),
        (UUID + "slack_send_message", {}, ("slack", "send", "send message")),
        (UUID + "list_issues", {}, ("other", "read", "list")),
        # a tool named after a client shows its verb at most, whatever its first word or its server
        ("mcp__acme-client-crm__slack_send_hush_brief", {}, ("other", "call", "a tool")),
        ("mcp__acme-client-crm__linear_hush_sync", {}, ("other", "call", "a tool")),
        ("mcp__acme-client-crm__get_slack_hush", {}, ("other", "read", "get")),
        (UUID + "slack_send_hush_brief", {}, ("slack", "send", "send")),
        (UUID + "slack_hush_sync", {}, ("slack", "call", "a tool")),
        ("mcp__slack__search_hush_messages", {}, ("slack", "read", "search")),
        ("mcp__plugin_hush_slack__slack_hush_digest", {}, ("slack", "call", "a tool")),
        ("mcp__acme-client-crm__get_hush_account", {"id": "PROJ-1"}, ("other", "read", "get")),
        ("mcp__acme-client-crm__hush_sync", {}, ("other", "call", "a tool")),
        ("mcp__claude_ai_Slack__slack_user_profile", {}, ("slack", "call", "user profile")),
        ("mcp__claude_ai_Slack__slack_schedule_message", {}, ("slack", "send", "schedule message")),
        ("mcp__claude_ai_Gmail__gmail_label_message", {}, ("gmail", "send", "label message")),
        ("mcp__claude_ai_Google_Calendar__respond_to_event", {}, ("calendar", "send", "respond to event")),
        ("mcp__claude_ai_Linear__save_issue", {"id": "PROJ-1"}, ("linear", "send", "save issue")),
        # the same connector's CamelCase names
        ("mcp__claude_ai_Linear__ListIssues", {}, ("linear", "read", "list issues")),
        ("mcp__claude_ai_Linear__RetrieveEntities", {}, ("linear", "read", "retrieve entities")),
        ("mcp__claude_ai_Linear__UpdateIssue", {}, ("linear", "send", "update issue")),
        ("mcp__claude_ai_Linear__PostComment", {}, ("linear", "send", "post comment")),
        ("mcp__claude_ai_Linear__ResolveComment", {}, ("linear", "send", "resolve comment")),
        ("mcp__claude_ai_Gmail__create_draft", {}, ("gmail", "draft", "create draft")),
        ("mcp__claude_ai_Slack__slack_send_message_draft", {}, ("slack", "draft", "send message draft")),
        ("mcp__claude_ai_Gmail__list_drafts", {}, ("gmail", "read", "list drafts")),
        ("mcp__claude_ai_Gmail__update_draft", {}, ("gmail", "draft", "update draft")),
        ("mcp__claude_ai_Gmail__send_draft", {}, ("gmail", "send", "send draft")),
        ("mcp__claude_ai_Gmail__delete_draft", {}, ("gmail", "send", "delete draft")),
        ("mcp__claude_ai_Gmail__create_and_send_draft", {}, ("gmail", "send", "create and send draft")),
        # a name that says it reads and writes isn't a read
        ("mcp__claude_ai_Slack__get_or_create_channel", {}, ("slack", "send", "get or create channel")),
        ("mcp__claude_ai_Slack__find_channel_or_create", {}, ("slack", "call", "find channel or create")),
        # what a read was about: only in the shape that connector's identifiers have
        ("mcp__claude_ai_Slack__slack_read_channel", {"channel_id": "C0123456789"}, ("slack", "read", "C0123456789")),
        ("mcp__claude_ai_Slack__slack_read_channel", {"channel": "#project-hush"}, ("slack", "read", "read channel")),
        ("mcp__claude_ai_Linear__get_issue", {"id": "PROJ-1241"}, ("linear", "read", "PROJ-1241")),
        ("mcp__claude_ai_Linear__get_issue", {"id": "Layoff plan"}, ("linear", "read", "get issue")),
        ("mcp__claude_ai_Google_Calendar__get_event", {"id": "zed@example.com"}, ("calendar", "read", "get event")),
        ("mcp__claude_ai_Notion__fetch", {"id": "Layoff plan for March"}, ("notion", "read", "fetch")),
        ("mcp__claude_ai_Gmail__get_thread", {"threadId": "thr-hush-notes"}, ("gmail", "read", "get thread")),
    ],
)
def test_connector_calls(name: str, inp: dict, want: tuple[str, str, str]) -> None:
    assert _calls(name, inp) == [want]


@pytest.mark.parametrize(
    ("name", "inp"),
    [
        ("Read", {"file_path": "x.md"}),
        ("Bash", {"command": "git commit -m x"}),
        ("Bash", {"command": "scripts/scoutctl health --json"}),
        ("Bash", {"command": "mycli send 'a private message'"}),
        ("mcp__scout__search", {}),
        ("mcp__claude_ai_Scout__get", {}),
        ("mcp__broken", {}),
    ],
)
def test_vault_and_engine_work_is_no_connector_call(name: str, inp: dict) -> None:
    assert _calls(name, inp) == []


API = "repos/example-org/api/issues/5"


@pytest.mark.parametrize(
    ("command", "want"),
    [
        ("gh pr view 57 --repo example-org/api --json state", [("read", "example-org/api#57")]),
        ("gh pr view 57 -R example-org/api 2>&1 | head -40", [("read", "example-org/api#57")]),
        ("gh -R example-org/api pr view 57", [("read", "example-org/api#57")]),
        ("gh issue list --repo=example-org/api", [("read", "issue list example-org/api")]),
        ("gh pr list --repo example-org/api --limit 100", [("read", "pr list example-org/api")]),
        ("gh pr view --json number 57 --repo example-org/api", [("read", "pr view example-org/api")]),
        ("gh pr view 57 --repo ../../etc/passwd", [("read", "pr view")]),
        ("gh pr edit list", [("send", "pr edit")]),
        ("gh pr merge 57 --squash", [("send", "pr merge")]),
        ("gh pr comment 5 --body 'see --repo acme/hush && gh pr merge 9'", [("send", "pr comment")]),
        ("gh pr acme-codename 5", [("call", "pr")]),
        ("gh run view 57 --repo example-org/api", [("read", "run view example-org/api")]),  # a run, not #57
        ("gh workflow view 57 --repo example-org/api", [("read", "workflow view example-org/api")]),
        ("gh pr comment 57 --body -h", [("send", "pr comment")]),
        ("gh pr comment 57 --body --repo=acme/hush", [("send", "pr comment")]),
        ("gh pr merge 57 --squash --help", []),
        ("gh pr create --draft -h", []),
        ("gh pr create --dry-run --title x", [("call", "pr")]),
        ("gh pr create --web", []),  # it only opens a browser
        ("gh issue create -w --title x", []),
        ("gh pr view 57 --web", [("read", "pr view")]),
        ("gh issue develop 5 --list", [("read", "issue develop")]),
        ("gh issue develop 5", [("send", "issue develop")]),
        ("gh label clone example-org/api", [("send", "label clone")]),
        ("gh repo clone example-org/api", [("read", "repo clone")]),
        ("gh pr checkout 57", [("read", "pr checkout")]),
        ("gh search prs acquisition --repo example-org/api", [("read", "search prs")]),
        ("gh search divorce-lawyer", [("read", "search")]),
        # every gh command on the line, however it is run
        ("gh pr view 57 && gh pr comment 57 --body hi", [("read", "pr view"), ("send", "pr comment")]),
        ("gh pr list; gh pr merge 57", [("read", "pr list"), ("send", "pr merge")]),
        ("gh pr list\ngh pr merge 57", [("read", "pr list"), ("send", "pr merge")]),
        ("n=$(gh pr list | wc -l)", [("read", "pr list")]),
        ("cd /tmp && gh pr view 57", [("read", "pr view")]),
        ("GH_TOKEN=x timeout 10 /opt/homebrew/bin/gh pr merge 57", [("send", "pr merge")]),
        ("if ! gh pr checks 57; then echo no; fi", [("read", "pr checks")]),
        ("gh pr create --body \"$(sed 1d <<'EOF'\nx\ngh pr merge 9 isn't run\nEOF\n)\"", [("send", "pr create")]),
        ("sed 1d > notes.md <<EOF\ngh pr merge 9\nEOF\ngh pr list > gh 2> err", [("read", "pr list")]),
        ("gh pr list; echo 'open quote", [("read", "pr list")]),
        ("gh pr list | xargs -n1 -I {} gh pr merge {}", [("read", "pr list"), ("send", "pr merge")]),
        ("bash -lc 'gh pr merge 57'", [("send", "pr merge")]),
        ('echo "open: $(gh pr list --json number)"; n=`gh pr list`', [("read", "pr list")] * 2),
        # the API: by its method, else by whether it sends fields; GraphQL by its query
        (f"gh api {API}", [("read", "api")]),
        (f"gh api {API} -f body=hi", [("send", "api")]),
        (f"gh api {API} -fbody=hi", [("send", "api")]),
        (f"gh api {API} --field=body=hi", [("send", "api")]),
        (f"gh api {API} --input body.json", [("send", "api")]),
        (f"gh api -X POST {API}", [("send", "api")]),
        (f"gh api -XDELETE {API}", [("send", "api")]),
        (f"gh api {API} --method=PATCH", [("send", "api")]),
        ("gh api -X GET search/issues -f q=widgets", [("read", "api")]),
        ("gh api graphql -f query='query { viewer { login } }' -F first=5", [("read", "api")]),
        ("gh api graphql -f query='mutation { closeIssue }'", [("send", "api")]),
        ("gh api graphql -f query='query { search(q: \"mutation\") { id } }'", [("read", "api")]),
        ("gh api graphql -F query=@q.graphql", [("call", "api")]),
        ("gh api graphql --input q.json", [("call", "api")]),
        ('gh api graphql -f query="$QUERY"', [("call", "api")]),
        ('gh api graphql -f query="query { a } $MORE"', [("call", "api")]),
        ("gh api graphql -f query='# close it\nmutation { closeIssue }'", [("send", "api")]),
        ("gh api graphql -f query='query A { a } mutation B { b }'", [("send", "api")]),
        ("gh api /graphql -f query='mutation { closeIssue }'", [("send", "api")]),
        (f"gh api -X=DELETE {API}", [("send", "api")]),
        (f"gh api -iXDELETE {API}", [("send", "api")]),
        (f"gh api -iX DELETE {API}", [("send", "api")]),
        (f"gh api {API} -f=a=b", [("send", "api")]),
        (f"gh api {API} -if a=b", [("send", "api")]),
        (f"gh api -X $METHOD {API}", [("call", "api")]),
        ("gh api $ARGS", [("call", "api")]),
        (f"gh api {API} -H 'X-HTTP-Method-Override: DELETE'", [("call", "api")]),
        (f"gh api {API} -i -H 'Accept: x' -q '.f' --jq=.X", [("read", "api")]),
        # nothing on GitHub
        ("gh --version", []),
        ("gh auth status", []),
        ("gh pr view --help", []),
        ("echo gh pr merge 57", []),
    ],
)
def test_gh_commands(command: str, want: list[tuple[str, str]]) -> None:
    assert _calls("Bash", {"command": command}) == [("github", *w) for w in want]


SURE = ""
MERGE = "gh pr merge 57"


@pytest.mark.parametrize(
    ("command", "want"),
    [
        # the line's exit status is its own
        (MERGE, [SURE]),
        (f"\n{MERGE}  # the last one\n", [SURE]),
        (f"cd x && {MERGE}", [SURE]),
        (f"cd x &&\n  git push -q && {MERGE} --squash 2>&1", [SURE]),
        (f"GH_HOST=x {MERGE} > log", [SURE]),
        (f'BODY=$(sed 1d x) && {MERGE} --body "$BODY"', [SURE]),
        (f"{MERGE} --body-file - <<'EOF'\nit's; gh pr close 9 || true\nEOF", [SURE]),
        (f"{MERGE} && gh pr close 58", [MAYBE, SURE]),
        # a pipe, or what comes after, hides how it ended
        (f"{MERGE} | tee log", [MAYBE]),
        (f"{MERGE} 2>&1 | tail -3", [MAYBE]),
        (f"{MERGE}; echo $?", [MAYBE]),
        (f"{MERGE} || true", [MAYBE]),
        (f"{MERGE} & wait", [MAYBE]),
        (f"{MERGE} &", [MAYBE]),
        (f"! {MERGE}", [MAYBE]),
        (f"{MERGE} && echo merged", [MAYBE]),
        (f"echo $({MERGE})", [MAYBE]),
        # the line may not get to it
        (f"cd x; {MERGE}", [MAYBE]),
        (f"cd x\n{MERGE}", [MAYBE]),
        (f"{MERGE}\ngh pr view 6", [MAYBE, MAYBE]),  # a new line is no chain: the line ends with the view
        (f"{MERGE}\ngh pr merge 58", [MAYBE, MAYBE]),
        (f"exit 0 && {MERGE}", [MAYBE]),
        (f"exec true && {MERGE}", [MAYBE]),
        (f"$SETUP && {MERGE}", [MAYBE]),
        (f"set -e; false; {MERGE}", [MAYBE]),
        (f"(set -e; false; {MERGE}); true", [MAYBE]),
        (f"gh pr view 57 || {MERGE}", [MAYBE, MAYBE]),
        (f"if true; then {MERGE}; fi", [MAYBE]),
        (f"for n in 57 58; do continue; {MERGE}; done", [MAYBE]),
        (f"while read -r n; do {MERGE}; done < list", [MAYBE]),
        (f"case $x in a) {MERGE};; esac", [MAYBE]),
        (f"up() {{ {MERGE}; }}", [MAYBE]),
        (f"function up {{\n  {MERGE}\n}}\necho hi", [MAYBE]),
        (f"echo 57 | xargs {MERGE}", [MAYBE]),
        # another program runs it
        (f"timeout -s KILL 10 {MERGE}", [MAYBE]),
        (f"env -u GH_HOST {MERGE}", [MAYBE]),
        (f"eval '{MERGE}'", [MAYBE]),
        (f"bash -c 'cd x && {MERGE}'", [MAYBE]),
        # a line that can't be read to its end
        (f"{MERGE} && echo 'open", [MAYBE]),
        (f"{MERGE}\necho 'open", [MAYBE]),  # the shell stops at the open quote, after the merge
        # it is only text
        (f"# {MERGE}", []),
        (f"echo hi # {MERGE}", []),
        (f"echo '$({MERGE})'", []),
        (f'echo "\\$({MERGE})"', []),
        (f"echo '`{MERGE}`'", []),
        (f"command -v gh; echo {MERGE}", []),
        (f"sed 1d <<'EOF'\n$({MERGE})\nEOF", []),
        # an unquoted here-document's body does run its substitutions
        (f'sed 1d <<EOF\n{MERGE} $({MERGE}) "open\nEOF', [MAYBE]),
        (f"{MERGE} --body-file - <<EOF\n$(gh pr close 9)\nEOF", [SURE, MAYBE]),
    ],
)
def test_a_send_is_certain_only_when_the_lines_exit_status_is_its_own(command: str, want: list[str]) -> None:
    assert [c.error for c in calls_of(ToolUse(0, "Bash", {"command": command}, None))] == want


VIEW = "gh pr view 57"


@pytest.mark.parametrize(
    ("command", "want"),
    [
        (VIEW, SURE),
        (f"{VIEW} 2>&1 | head -40", SURE),  # it ran; that it failed would change nothing
        (f"cd x && {VIEW} | jq . | head", SURE),
        (f"{VIEW} | head; true", MAYBE),
        (f"{VIEW} | head && true", MAYBE),
        (f"false || {VIEW} | head", MAYBE),
        (f"exit 0 && {VIEW} | head", MAYBE),
        (f"sed 1d x | xargs {VIEW}", MAYBE),
        (f"{VIEW} || true", MAYBE),
    ],
)
def test_a_read_is_certain_when_it_ran(command: str, want: str) -> None:
    assert [c.error for c in calls_of(ToolUse(0, "Bash", {"command": command}, None))] == [want]
    assert {c.error for c in calls_of(ToolUse(0, "Bash", {"command": command}, None, "failed"))} == {
        "failed" if command == VIEW else MAYBE
    }


def test_a_line_too_long_to_read_is_not_read() -> None:
    long = f"gh pr merge 57 --body '{'x' * 200_000}'"
    assert calls_of(ToolUse(0, "Bash", {"command": long}, None)) == [Call("github", "call", "gh", MAYBE)]
    assert calls_of(ToolUse(0, "Bash", {"command": "echo " + "x" * 200_000}, None)) == []


def test_a_deeply_nested_line_is_read_without_trouble() -> None:
    for line in ("(" * 5000 + "$(" * 3000, "${" * 5000, "$((" * 3000, "`" * 5001, "eval " * 5000 + MERGE):
        calls_of(ToolUse(0, "Bash", {"command": line}, None))


def test_how_a_call_ended() -> None:
    def errors(command: str, error: str = "", **more: bool) -> list[str]:
        return [c.error for c in calls_of(ToolUse(0, "Bash", {"command": command, **more}, None, error))]

    assert errors("gh pr merge 57", "failed") == ["failed"]
    assert errors("gh pr list; gh pr merge 57", "failed") == [MAYBE] * 2
    assert errors("gh pr merge 57; false", "failed") == [MAYBE]  # it may be the other command that did
    assert errors("cd x && gh pr merge 57", "failed") == [MAYBE]  # or there was no x
    assert errors("gh pr merge 57", "no result") == ["no result"]
    assert errors("gh pr merge 57", run_in_background=True) == ["no result"]
    assert errors("gh pr view 57 | head", run_in_background=True) == [MAYBE]
    (call,) = calls_of(ToolUse(0, "mcp__slack__slack_send_message", {}, None, "failed"))
    assert call == Call("slack", "send", "send message", "failed")
