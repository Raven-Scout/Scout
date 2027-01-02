"""Ready-made connectors (#321): Microsoft 365 needs no drafting, and one step adds it."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from scout import custom_connectors as cc
from scout.cli import app
from scout.sandbox import broker
from scout.scripts import connector_connect, connector_ready_made
from scout.scripts import connector_draft as cd
from scout.scripts import connector_uncovered as cu
from scout.scripts import custom_connector_ops as ops
from scout.scripts.bootstrap import BootstrapConfig, install

PLUGIN = Path(__file__).parent.parent.parent.parent
M365 = "claude.ai Microsoft 365"
T = "mcp__claude_ai_Microsoft_365__"
OTHER = "claude.ai Example Suite"
KEYS = ["outlook_mail", "outlook_calendar", "teams", "sharepoint"]
MCP_LIST = f"{M365}: https://mcp.example.com/m365 - ✔ Connected\n"

# Every read tool Anthropic documents for the connector (see the YAML's header).
DOCUMENTED_READ_TOOLS = {
    "sharepoint_search",
    "sharepoint_folder_search",
    "outlook_email_search",
    "outlook_calendar_search",
    "find_meeting_availability",
    "outlook_find_available_time",
    "chat_message_search",
    "teams_list_chats",
    "teams_list_teams",
    "teams_list_channels",
    "teams_list_channel_messages",
    "search_people",
    "get_me",
    "get_granted_scopes",
    "read_resource",
}


@pytest.fixture(autouse=True)
def _the_owner(monkeypatch):
    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: None)


@pytest.fixture
def vault(tmp_path: Path) -> Path:
    v = tmp_path / "Scout"
    install(
        BootstrapConfig(
            vault=v,
            plugin_root=PLUGIN,
            instance_name="TestScout",
            instance_name_lower="testscout",
            user_name="Alex",
            user_email="alex@example.com",
            timezone="America/New_York",
            platform="macos",
            plugin_version="0.0.0",
            enabled_connectors={"slack"},
            connector_inputs={},
            skip_jobs=True,
        )
    )
    return v


class Account:
    """A fake `claude`: ``absent`` tools don't load, ``failing`` ones answer with an error."""

    def __init__(self, absent=(), failing=(), draft=None, silent=False):
        self.absent = {T + t for t in absent}
        self.failing = {T + t for t in failing}
        self.draft = draft
        self.silent = silent
        self.asks: list[str] = []
        self.argvs: list[list[str]] = []

    def __call__(self, argv, stdin, timeout):
        self.argvs.append(argv)
        if "haiku" not in argv:
            assert self.draft is not None, "Claude was asked to draft"
            return _reply(self.draft)
        self.asks.append(stdin)
        if self.silent:
            return None
        if "`missing`" not in stdin:  # the drafted path's own probe
            return _reply({"ok": True})
        asked = set(re.search(r"select:([^)]+)\)", stdin)[1].split(","))
        probe = argv[-1]
        ok = probe not in self.absent | self.failing
        return _reply({"missing": sorted(asked & self.absent), "ok": ok, "error": "" if ok else "403"})


def _reply(structured):
    return cd.ClaudeResult(0, json.dumps({"type": "result", "structured_output": structured}))


def _draft(vault, account, server=M365):
    return cd.draft(server, plugin_root=PLUGIN, vault=vault, claude_bin="claude", runner=account)


def _connect(vault, account, server=M365, **kw):
    kw.setdefault("env", {})
    return connector_connect.connect(
        vault, server, plugin_root=PLUGIN, plugin_version="0.0.0", claude_bin="claude", runner=account, **kw
    )


def _keys(payload):
    return [d["key"] for d in payload["definitions"]]


# --- the shipped file -------------------------------------------------------


def test_every_shipped_definition_is_accepted_and_only_reads():
    presets = cc.load_presets(PLUGIN)
    reserved = cc.reserved_keys(PLUGIN)
    files = sorted(connector_ready_made.READY_MADE_DIR.glob("*.yaml"))
    assert files
    for path in files:
        for server in yaml.safe_load(path.read_text())["servers"]:
            ready = connector_ready_made.for_server(server)
            for c in ready.connectors:
                body = {k: v for k, v in c.definition.items() if k != "key"}
                connector, issues = cc.parse_connector(c.key, body, reserved=reserved, presets=presets)
                assert connector is not None, issues
                assert c.scans and c.looks_up
                for tool in connector_ready_made.tools_of(c.definition) | {c.probe}:
                    assert cd.is_read_tool(tool), tool


def test_microsoft_365_names_only_documented_read_tools_and_is_restricted():
    ready = connector_ready_made.for_server(M365)
    assert [c.key for c in ready.connectors] == KEYS
    for c in ready.connectors:
        names = {t.removeprefix(T) for t in connector_ready_made.tools_of(c.definition) | {c.probe}}
        assert names <= DOCUMENTED_READ_TOOLS
        assert c.definition["restrict_tools"] is True


def test_another_microsoft_365_server_is_left_to_claude():
    for name in ("ms365", "Microsoft 365", "claude.ai Microsoft 365 Beta", OTHER):
        assert connector_ready_made.for_server(name) is None


# --- draft ------------------------------------------------------------------


def test_drafts_without_asking_claude_to_draft(vault):
    account = Account()
    out = _draft(vault, account)
    assert (out["status"], out["source"], out["skipped"]) == ("drafted", "ready_made", [])
    assert _keys(out) == KEYS == [s["key"] for s in out["summary"]]
    assert len(account.asks) == 4


def test_a_check_session_may_call_only_its_own_main_tool(vault):
    account = Account()
    _draft(vault, account)
    allowed = sorted(argv[argv.index("--allowedTools") + 1 :] for argv in account.argvs)
    assert allowed == sorted(
        ["ToolSearch", T + t]
        for t in ("outlook_email_search", "outlook_calendar_search", "chat_message_search", "sharepoint_search")
    )


def test_a_personal_account_gets_everything_but_teams(vault):
    out = _draft(vault, Account(absent=["chat_message_search"]))
    assert _keys(out) == ["outlook_mail", "outlook_calendar", "sharepoint"]
    assert out["skipped"] == [{"key": "teams", "display_name": "Microsoft Teams", "reason": "not_offered"}]


def test_a_missing_second_tool_is_left_out_of_the_definitions(vault):
    out = _draft(vault, Account(absent=["read_resource"]))
    assert _keys(out) == KEYS
    assert out["definitions"][0]["inbound"]["tools"] == [T + "outlook_email_search"]
    assert "read_resource" not in json.dumps(out["definitions"])


def test_one_part_that_does_not_answer_does_not_cost_the_rest(vault):
    out = _draft(vault, Account(failing=["sharepoint_search"]))
    assert _keys(out) == KEYS[:3]
    assert [s["reason"] for s in out["skipped"]] == ["no_answer"]


MAIN_TOOLS = ["outlook_email_search", "outlook_calendar_search", "chat_message_search", "sharepoint_search"]


def test_nothing_answering_is_a_sign_in_problem_and_silence_a_timeout(vault):
    out = _draft(vault, Account(failing=MAIN_TOOLS))
    assert (out["status"], out["message"], out["definitions"]) == ("needs_auth", "403", [])
    assert _draft(vault, Account(silent=True))["status"] == "timeout"


def test_renamed_tools_fall_back_to_a_draft_by_claude(vault):
    drafted = {
        "definitions": [
            {
                "key": "outlook",
                "display_name": "Outlook",
                "probe": T + "search_mail",
                "preset": "mail",
                "inbound": {"tools": [T + "search_mail"]},
            }
        ],
        "summary": [],
    }
    account = Account(absent=MAIN_TOOLS, draft=drafted)
    out = _draft(vault, account)
    assert (out["status"], out["source"], _keys(out)) == ("drafted", "claude", ["outlook"])
    # Whoever wrote the definition, sessions still can't send mail through this server.
    assert out["definitions"][0]["restrict_tools"] is True
    assert _connect(vault, account)["status"] == "added"
    assert cc.tool_gate(vault) == {"claude_ai_Microsoft_365": {T + "search_mail"}}


def test_a_draft_for_any_other_server_is_not_restricted(vault):
    out = _draft(vault, Account(draft={"definitions": [CRM], "summary": []}), server=OTHER)
    assert "restrict_tools" not in out["definitions"][0]


def test_an_account_without_the_rest_never_gets_a_second_draft_of_what_it_has(vault):
    personal = Account(absent=["chat_message_search"])
    assert _connect(vault, personal)["status"] == "added"
    before = (vault / cc.CUSTOM_FILE).read_text()
    out = _connect(vault, personal)  # only Teams is left, and this account has none
    assert (out["status"], [s["key"] for s in out["skipped"]]) == ("unchanged", ["teams"])
    assert (vault / cc.CUSTOM_FILE).read_text() == before


def _own_outlook(vault, **extra):
    """A definition Claude drafted before Scout shipped these: same mail, own key, one more tool."""
    body = {
        "key": "teams",
        "display_name": "My Outlook",
        "server": "claude_ai_Microsoft_365",
        "probe": T + "get_me",
        "preset": "mail",
        "inbound": {"tools": [T + "outlook_email_search", T + "search_people"]},
        **extra,
    }
    out = ops.add(vault, body, plugin_root=PLUGIN, plugin_version="0.0.0", inputs={})
    assert out.status == "applied", out


def test_what_an_older_definition_reads_is_not_added_twice_and_its_key_is_kept(vault):
    _own_outlook(vault)
    out = _draft(vault, Account())
    assert _keys(out) == ["outlook_calendar", "teams_2", "sharepoint"]


def test_no_restriction_is_added_beside_an_unrestricted_definition(vault):
    # tool_gate is per server: restricting it here would cut off `search_people`.
    _own_outlook(vault)
    assert _connect(vault, Account())["status"] == "added"
    assert cc.tool_gate(vault) == {}


# --- uncovered --------------------------------------------------------------


def _uncovered(vault):
    return cu.find_uncovered(
        MCP_LIST,
        registry={},
        custom_servers=cu.custom_connector_servers(vault),
        custom_tools=cu.custom_connector_tools(vault),
    )["servers"]


def test_uncovered_says_what_is_ready_made_and_keeps_listing_the_rest(vault):
    [row] = _uncovered(vault)
    assert row["ready_made"]["name"] == "Microsoft 365"
    assert [c["key"] for c in row["ready_made"]["connectors"]] == KEYS

    assert _connect(vault, Account(), only=["outlook_mail"])["status"] == "added"
    [row] = _uncovered(vault)
    assert [c["key"] for c in row["ready_made"]["connectors"]] == KEYS[1:]

    assert _connect(vault, Account())["status"] == "added"
    assert _uncovered(vault) == []


# --- connect ----------------------------------------------------------------


def test_connect_adds_everything_in_one_step(vault):
    out = _connect(vault, Account())
    assert out["status"] == "added", out
    assert [(r["key"], r["status"]) for r in out["connectors"]] == [(k, "applied") for k in KEYS]
    skill = (vault / "SKILL.md").read_text()
    for name in ("Outlook mail", "Outlook calendar", "Microsoft Teams", "SharePoint and OneDrive"):
        assert name in skill
    # Sessions in the vault can't reach the server's send and delete tools.
    assert cc.tool_gate(vault)["claude_ai_Microsoft_365"] == {
        T + t for t in [*MAIN_TOOLS, "read_resource", "sharepoint_folder_search"]
    }


def test_connect_twice_changes_nothing_and_asks_claude_nothing(vault):
    _connect(vault, Account())
    account = Account()
    assert _connect(vault, account)["status"] == "unchanged"
    assert account.argvs == []


def test_connect_dry_run_and_an_unknown_part_write_nothing(vault):
    out = _connect(vault, Account(), dry_run=True)
    assert (out["status"], _keys(out)) == ("dry-run", KEYS)
    bad = _connect(vault, Account(), only=["nope"])
    assert (bad["status"], bad["issues"][0]["path"]) == ("invalid", "connectors.nope")
    assert not (vault / cc.CUSTOM_FILE).exists()


SUITE = "mcp__claude_ai_Example_Suite__"
CRM = {
    "key": "crm",
    "display_name": "CRM",
    "probe": SUITE + "list_accounts",
    "lookup": {"tools": [SUITE + "search_accounts"], "when": "A customer is mentioned."},
}


def test_connect_works_for_any_tool_claude_drafts(vault):
    account = Account(draft={"definitions": [CRM], "summary": []})
    out = _connect(vault, account, server=OTHER)
    assert (out["status"], out["source"]) == ("added", "claude")
    assert _connect(vault, account, server=OTHER)["status"] == "unchanged"


def test_connect_adds_nothing_when_a_value_is_needed(vault):
    crm = {**CRM, "needs_user_input": ["workspace_id"]}
    out = _connect(vault, Account(draft={"definitions": [crm], "summary": []}), server=OTHER)
    assert out["status"] == "needs_input"
    assert out["definitions"][0]["needs_user_input"] == ["workspace_id"]
    assert not (vault / cc.CUSTOM_FILE).exists()


def test_connect_reports_a_running_session_and_a_waiting_review(vault, monkeypatch):
    (vault / "SKILL.md.proposed-merge").write_text("pending\n")
    out = _connect(vault, Account())
    assert out["status"] == "saved" and "SKILL.md" in out["message"]

    monkeypatch.setattr(ops, "add", lambda *a, **k: ops.Outcome("busy", message="running"))
    busy = _connect(vault, Account(draft={"definitions": [CRM], "summary": []}), server=OTHER, wait=False)
    assert (busy["status"], busy["message"]) == ("busy", "running")
    assert connector_connect.EXIT_CODES["busy"] == 4


def test_a_scheduled_run_and_a_missing_vault_are_refused(vault, tmp_path, monkeypatch):
    account = Account()
    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: "this is a scheduled run")
    assert _connect(vault, account)["status"] == "error"
    monkeypatch.setattr(broker, "scheduled_caller", lambda env, vault: None)
    assert _connect(tmp_path / "nowhere", account)["status"] == "error"
    assert account.argvs == []


def test_every_status_the_draft_can_return_has_an_exit_code():
    assert set(cd.EXIT_CODES) - {"drafted", "already_read"} <= set(connector_connect.EXIT_CODES)


def test_cli_connect_prints_one_json_object(vault, monkeypatch):
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    monkeypatch.setattr(cd, "run_claude", Account())
    args = ["connectors", "custom", "connect", "--server", M365, "--only", "teams", "--claude-bin", "/bin/echo"]
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert [r["key"] for r in json.loads(result.output)["connectors"]] == ["teams"]
