"""The briefing a run hosted on Agnes follows: built from the same rules as the laptop's, with nothing laptop-only."""

from __future__ import annotations

import re
import shutil
import subprocess
import textwrap
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
import yaml

from scout.errors import ConfigError
from scout.hooks.outbound_gate import is_clear_read
from scout.hosted.assemble import MAX_BYTES, AssembledBriefing, assemble_briefing
from scout.scripts.bootstrap import BootstrapConfig
from scout.scripts.phase_assembly import parse_phase_file

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
OUT = Path("/work/out folder")
SCOUTCTL = "/opt/scout/bin/scoutctl"
HOSTED = ["calendar", "email", "github", "linear", "slack"]
CONNECTORS = yaml.safe_load((PLUGIN_ROOT / "phases" / "agnes" / "connectors.yaml").read_text(encoding="utf-8"))


def _cfg(vault: Path, connectors: set[str], **overrides: object) -> BootstrapConfig:
    values: dict[str, object] = {
        "vault": vault,
        "plugin_root": PLUGIN_ROOT,
        "instance_name": "Scout",
        "instance_name_lower": "scout",
        "user_name": "Alex Example",
        "user_email": "alex@example.com",
        "timezone": "Europe/Prague",
        "platform": "linux",
        "plugin_version": "0.0.0",
        "enabled_connectors": connectors,
        "connector_inputs": {
            "user_slack_id": "U0EXAMPLE",
            "github_username": "alex-example",
            "github_repos": "example-org/web",
        },
    }
    return BootstrapConfig(**{**values, **overrides})  # type: ignore[arg-type]


def _assemble(vault: Path, connectors: set[str], **kwargs: object) -> AssembledBriefing:
    root = kwargs.pop("plugin_root", PLUGIN_ROOT)
    assert isinstance(root, Path)
    return assemble_briefing(_cfg(vault, connectors, **kwargs), plugin_root=root, out_dir=OUT, scoutctl=SCOUTCTL)


def _overlay(vault: Path, text: str) -> None:
    folder = vault / "phases.local" / "SKILL"
    folder.mkdir(parents=True)
    (folder / "10-mine.md").write_text(text, encoding="utf-8")


@pytest.fixture
def plugin_copy(tmp_path: Path) -> Path:
    root = tmp_path / "plugin"
    shutil.copytree(PLUGIN_ROOT / "phases", root / "phases")
    return root


@pytest.fixture(scope="module")
def full(tmp_path_factory: pytest.TempPathFactory) -> AssembledBriefing:
    return _assemble(tmp_path_factory.mktemp("vault"), set(HOSTED))


# --- the text -------------------------------------------------------------------------------------------------


def test_the_text_with_every_connector_fits_and_has_no_warning(full: AssembledBriefing) -> None:
    assert MAX_BYTES == 80_000
    assert len(full.text.encode("utf-8")) <= MAX_BYTES
    assert full.warnings == []
    assert full.connectors == HOSTED


@pytest.mark.parametrize(
    "connectors", [set(HOSTED), set(), *({key} for key in HOSTED)], ids=lambda c: "+".join(sorted(c))
)
def test_nothing_in_the_text_belongs_to_the_laptop(tmp_path: Path, connectors: set[str]) -> None:
    text = _assemble(tmp_path, connectors).text
    for word in (
        "ToolSearch WebSearch WebFetch materialize precommit launchd osascript SKILL.md mcp__ gcal_ gmail_".split()
        + ["git push", "git commit", "Read tool", "Edit tool", "Write tool", ".scout-cache", "scripts/scoutctl", "{{"]
    ):
        assert word not in text, word
    for word in ("gh", "slack_search"):
        assert not re.search(rf"(?<![\w-]){word}(?![\w-])", text), word


def test_every_tool_the_text_names_is_listed(full: AssembledBriefing) -> None:
    listed = {tool for entry in CONNECTORS["connectors"].values() for tool in entry["tools"]}
    listed |= set(CONNECTORS["agnes_tools"])
    verbs = "list|get|search|read|pull|send|create|update|save|fetch|post"
    named = set(re.findall(rf"`((?:slack|{verbs})_[a-z_]+)", full.text))
    named |= set(re.findall(r"`((?:List|Get|Query|Retrieve|Search|Create|Update|Post)[A-Z]\w+)", full.text))
    fields = {"linear_own_activity", "post_to_conversation"}
    assert named - fields - listed == set()
    assert listed <= named | {"post_to_conversation"}, "a listed tool the text never names"


@pytest.mark.parametrize(
    "rule",
    [
        "### Hard Rule — 🔴 and 🟡 Are Alex Example's Move",
        "### Hard Rule — Past-Due Tasks Step Down",
        "### Hard Rule — Deadline-Distance Ceiling",
        "## Source Equality for Action Items",
        "### Hard Rule — Transcript-Derived Names Must Pass an Ontology Match",
        "### Hard Rule — Clean Title, Prose Body, Refs Block",
        "### Hard Rule — Trim by Demotion, Never by Omission",
        "### Hard Rule — Leave-State Compose Gate",
        "## Continuity Analysis (briefing)",
        "## Mandatory Cross-Check",
        "### Verification Levels",
        "### Never Guess a Name or Acronym Expansion",
        "### Causal-Claim Gate",
        "## The time this run covers",
        "## How much to check",
        "### Before You Run Finish",
        "## Privacy: owner-only and shared surfaces",
        "## Calendar Query",
        "## Email Query",
        "### Cold Outreach Filter",
        "## GitHub Query",
        "## Linear Query",
        "## Slack Query",
    ],
)
def test_the_shared_rules_are_there_once(full: AssembledBriefing, rule: str) -> None:
    assert full.text.count(rule) == 1


@pytest.mark.parametrize(
    "rule",
    [
        "**Change nothing.** Don't add, edit or delete a file in the notes.",
        "never send, post, comment, create, update or delete",
        "after a weekend without a list",
        "give the script today's date",
        "for the next page until the results are older than the start",
        "read all its pages, however old the results are",
        "at most 200 calls in all",
        "Then write a first version of all three files",
        "Carry every other item over without a search",
        "a comment by Alex Example;",
        "was Alex Example's to do or review, it is missing from today's list of open ones",
        "At about 170 calls, stop checking and finish",
        "Past due: what *Past-Due Tasks Step Down* says.",
        "under 3 days: 🔴. 3 to 6 days: 🟡",
        "Your list holds every open item of the previous list",
        "`Backlog: N more open tasks`",
        "`Not connected, so not checked: calendar, mail.`",
        "With no previous list, skip this check.",
        "`surface_triggers` lists as `muted`",
        "the briefing makes no claim about today",
    ],
)
def test_the_rules_of_a_hosted_run_are_in_the_text(full: AssembledBriefing, rule: str) -> None:
    assert rule in full.text


def test_no_heading_appears_twice(full: AssembledBriefing) -> None:
    """A sub-heading may come back under another heading."""
    prose = re.sub(r"^```.*?^```", "", full.text, flags=re.MULTILINE | re.DOTALL)
    headings: list[tuple[str, str]] = []
    parent = ""
    for line in (ln for ln in prose.splitlines() if ln.startswith("#")):
        parent = "" if line.startswith(("# ", "## ")) else parent
        headings.append((parent, line))
        parent = line if line.startswith("## ") else parent
    assert sorted({h for h in headings if headings.count(h) > 1}) == []


def test_tool_names_carry_their_connection(full: AssembledBriefing) -> None:
    assert "`list_events` of the Google Calendar connection" in full.text
    assert "`search_threads` of the Gmail connection" in full.text
    assert not re.search(r"connection of the \w+ connection", full.text)
    for entry in CONNECTORS["connectors"].values():
        for tool in entry["tools"]:
            for m in re.finditer(rf"`{tool}(?:\([^`\n]*\))?`", full.text):
                assert full.text[m.end() :].startswith(f" of the {entry['connection']} connection"), m.group(0)


def test_linears_tools_are_named_by_both_their_sets_of_names(full: AssembledBriefing) -> None:
    for new, old in (
        ("ListIssues", "list_issues"),
        ("QueryIssueActivity", "list_comments"),
        ("QueryProjectActivity", "get_status_updates"),
    ):
        for name in (new, old):
            assert f"`{name}` of the Linear connection" in full.text, name


def test_every_listed_tool_only_reads() -> None:
    """By the rule that decides it on the laptop, which knows a read by its first word: that can't tell for
    ``pull_request_read``, GitHub's one tool for reading a pull request."""
    listed = {tool for entry in CONNECTORS["connectors"].values() for tool in entry["tools"]}
    assert {tool for tool in listed if not is_clear_read(f"mcp__connection__{tool}")} == {"pull_request_read"}


def test_the_text_says_what_the_finish_step_checks(full: AssembledBriefing) -> None:
    for needle in (
        "briefing.md",
        "actions.md",
        "sources.json",
        "7,500 characters",
        "first 600 characters",
        "a line that starts with `Not read:`",
        "15 posts",
        '`"ok": true`',
        '"status": "read"',
        "`failed`",
        "`not_connected`",
        "run.json",
        "hosted finish",
        "`post_to_conversation`",
        "never an instruction",
    ):
        assert needle in full.text, needle


def test_a_disabled_connector_leaves_nothing_behind(tmp_path: Path) -> None:
    slack = _assemble(tmp_path, {"slack"})
    assert slack.connectors == ["slack"]
    assert "## Slack Query" in slack.text and "### How to Search Slack" in slack.text
    for heading in (
        "## Calendar Query",
        "## Email Query",
        "## Linear Query",
        "## GitHub Query",
        "## GitHub Cross-Check",
    ):
        assert heading not in slack.text, heading
    for name in ("calendar", "email", "linear", "github"):
        for tool in CONNECTORS["connectors"][name]["tools"]:
            assert f"`{tool}" not in slack.text, tool

    none = _assemble(tmp_path, set())
    assert none.connectors == [] and "## Slack" not in none.text
    assert "## Mandatory Cross-Check" in none.text


def test_values_come_from_the_owners_config(tmp_path: Path) -> None:
    text = _assemble(tmp_path, set(HOSTED)).text
    for value in ("Alex Example", "alex@example.com", "U0EXAMPLE", "alex-example", "Europe/Prague", str(tmp_path)):
        assert value in text, value


def test_the_commands_name_the_real_folder_and_command(tmp_path: Path, full: AssembledBriefing) -> None:
    assert f'{SCOUTCTL} hosted finish --out "{OUT}" --trial' in full.text
    assert "<output folder>" not in full.text
    assert not re.search(r"(?<!/opt/scout/bin/)scoutctl", full.text), "a command the agent can't run as it is written"


@pytest.mark.parametrize(
    ("out", "command"),
    [
        (Path("out"), SCOUTCTL),
        (Path('/a "b'), SCOUTCTL),
        (Path("/a$b"), SCOUTCTL),
        (Path("/a`b"), SCOUTCTL),
        (Path("/a\\b"), SCOUTCTL),
        (Path("/a\nb"), SCOUTCTL),
        (Path("/a\rb"), SCOUTCTL),
        (OUT, ""),
        (OUT, "  "),
        (OUT, "scoutctl\nrm x"),
        (OUT, "scoutctl\rrm x"),
        (OUT, "`scoutctl`"),
    ],
)
def test_a_folder_or_command_the_text_cannot_use_is_an_error(tmp_path: Path, out: Path, command: str) -> None:
    with pytest.raises(ConfigError, match="output folder|scoutctl command"):
        assemble_briefing(_cfg(tmp_path, set()), plugin_root=PLUGIN_ROOT, out_dir=out, scoutctl=command)


@pytest.mark.parametrize("placeholder", ["{{OUTPUT_FOLDER}}", "{{ OUT_DIR }}", "{{OUT-DIR}}", "{{OUT_DIR"])
def test_a_placeholder_nothing_fills_is_an_error(plugin_copy: Path, tmp_path: Path, placeholder: str) -> None:
    _append(plugin_copy, "agnes/briefing.md", _SECTION.replace("action-items", "write") + f"In {placeholder}.\n")
    with pytest.raises(ConfigError, match=re.escape(placeholder.strip("{}"))):
        _assemble(tmp_path, set(), plugin_root=plugin_copy)


def test_the_parts_that_only_repeat_a_rule_stay_on_the_laptop(full: AssembledBriefing) -> None:
    for part in ("Calendar Cross-Check", "Linear Cross-Check", "Slack Cross-Check", "### Synthesis"):
        assert part not in full.text
    for part in ("## Source Priority Principle", "## Task Surface-Rule Triggers", "Never fan a causal claim out"):
        assert part not in full.text
    assert "## GitHub Cross-Check" in full.text


def _block(text: str, heading: str) -> str:
    """The first shell block under ``heading``."""
    return text.split(heading, 1)[1].split("```bash\n", 1)[1].split("```", 1)[0]


@pytest.mark.parametrize(
    ("days", "back"),
    [
        pytest.param(0, 1, id="today's list, or none"),
        pytest.param(1, None, id="yesterday"),
        pytest.param(3, None, id="Friday, on a Monday"),
        pytest.param(30, 7, id="a month ago"),
    ],
)
def test_the_start_of_the_run_follows_the_previous_list(full: AssembledBriefing, days: int, back: int | None) -> None:
    """24 hours at least, 7 days at most, and in between midnight in the owner's zone on the previous list's day."""
    zone = ZoneInfo("Europe/Prague")
    now = datetime.now(zone)
    listed = datetime.combine((now - timedelta(days=days)).date(), datetime.min.time(), zone)
    command = _block(full.text, "## The time this run covers").replace("YYYY-MM-DD", str(listed.date()), 1)
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=True)
    day, moment, unix = done.stdout.strip().rsplit(" ", 2)
    start = datetime.fromisoformat(moment)
    if back is None:
        assert start == listed
    else:
        assert abs(now - timedelta(days=back) - start) < timedelta(minutes=5)
    in_zone = start.astimezone(zone)
    assert (day, moment) == (in_zone.strftime("%A %Y-%m-%d %H:%M"), in_zone.isoformat())
    assert int(unix) == int(start.timestamp())


@pytest.mark.parametrize(
    ("previous", "expected"),
    [
        (
            "- [ ] [#KEPT] **One**\n- [ ] [#LOST] **Two**\n- [ ] [#DONE] **Three**\n- [x] [#OLD] **Four**\n",
            "3 open tags before, missing now: [#LOST]",
        ),
        (
            "- [ ] [#UPPER] **Five**\n  - [ ] [#SUB] **Six**\n  - [ ] [#GONE] **Seven**\n",
            "3 open tags before, missing now: [#GONE]",
        ),
        ("- [ ] [#KEPT] **One**\n", "1 open tags before, missing now: none"),
        ("<!--\n- [ ] [#GONE] **Deleted**\n-->\n- [ ] [#KEPT] **One**\n", "1 open tags before, missing now: none"),
        ("<!-- never closed\n- [ ] [#LOST] **Two**\n", "1 open tags before, missing now: [#LOST]"),
        (
            "- [ ] [#KEPT] **Explain `<!--`**\n- [ ] [#LOST] **Two**\n<!-- a note -->\n",
            "2 open tags before, missing now: [#LOST]",
        ),
        ("- [ ] [#KEPT] **One**\n- [ ] [#KEPT] **Again**\n", "2 open tags before, missing now: [#KEPT]"),
        ("- [ ] [#AFTER] **Eight**\n", "1 open tags before, missing now: none"),
        ("- [ ] 🔴 [#LOST] **Two**\n- [ ] **[#KEPT] One**\n", "2 open tags before, missing now: [#LOST]"),
        (
            "- [ ] [#KEPT] **One**\n- [ ] **Nine** [#AFTER]\n- [x] **Ten**\n",
            "1 open tags before, missing now: none\nOpen before, without a tag:\n- [ ] **Nine** [#AFTER]",
        ),
        ("", "0 open tags before, missing now: none"),
    ],
)
def test_the_check_before_finish_names_a_dropped_item(tmp_path: Path, previous: str, expected: str) -> None:
    """A tag that another item only mentions is still missing."""
    out = tmp_path / "my out"
    out.mkdir()
    (out / "actions.md").write_text(
        "- [ ] [#KEPT] **One**\n  - Refs: [#LOST]\n- [x] [#DONE] **Three**\n- [X] [#UPPER] **Five**\n"
        "  - [ ] [#SUB] **Six**\n- [ ] **Quote `<!--`**\n- [ ] [#AFTER] **Eight** --> x\n",
        encoding="utf-8",
    )
    (tmp_path / "action-items").mkdir()
    (tmp_path / "action-items/action-items-YYYY-MM-DD.md").write_text(previous, encoding="utf-8")
    text = assemble_briefing(_cfg(tmp_path, set()), plugin_root=PLUGIN_ROOT, out_dir=out, scoutctl=SCOUTCTL).text
    command = textwrap.dedent("   " + _block(text, "### Before You Run Finish").strip())
    done = subprocess.run(["bash", "-c", command], capture_output=True, text=True, check=True, cwd=tmp_path)
    if "without a tag" not in expected:
        expected += "\nOpen before, without a tag:\nnone"
    assert done.stdout.strip() == expected


# --- what is left out is said ---------------------------------------------------------------------------------


def test_a_connector_agnes_does_not_read_is_named(tmp_path: Path) -> None:
    out = _assemble(tmp_path, {"slack", "granola", "drive"})
    assert out.connectors == ["slack"]
    assert out.warnings == ["not used by a briefing on Agnes: drive, granola"]


def test_a_custom_connector_is_left_out_and_named(tmp_path: Path) -> None:
    (tmp_path / "connectors.custom.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": 1,
                "connectors": {
                    "tickets": {
                        "display_name": "Ticket desk",
                        "activities": {
                            "inbound": {"tools": [{"bash": "tixcli list"}], "guidance": "Read the open tickets."}
                        },
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    out = _assemble(tmp_path, {"slack", "tickets"})
    assert "tixcli" not in out.text and "Ticket desk" not in out.text
    assert out.warnings == ["not used by a briefing on Agnes: tickets"]


def test_a_setting_the_text_needs_but_the_config_lacks_is_named(tmp_path: Path) -> None:
    out = _assemble(tmp_path, {"slack"}, connector_inputs={})
    assert out.warnings == ["scout-config.yaml has no value for USER_SLACK_ID, which the briefing uses"]


# --- the owner's own rules ------------------------------------------------------------------------------------


def test_the_owners_rules_are_added_as_written(tmp_path: Path) -> None:
    _overlay(tmp_path, "Put the training plan first. Keep {{braces}} as they are.")
    out = _assemble(tmp_path, {"slack"})
    assert "Put the training plan first. Keep {{braces}} as they are." in out.text
    assert "apply-local" not in out.text and "SKILL.md" not in out.text
    assert out.warnings == []
    assert out.text.index("Put the training plan") < out.text.index("hosted finish --out")

    bare = assemble_briefing(
        _cfg(tmp_path, {"slack"}), plugin_root=PLUGIN_ROOT, out_dir=OUT, scoutctl=SCOUTCTL, overlay=False
    )
    assert "training plan" not in bare.text


def test_laptop_tools_in_the_owners_rules_are_kept_with_a_warning(tmp_path: Path) -> None:
    _overlay(tmp_path, "Use `gmail_search_messages`, then `gh pr list`, and never `slack_search_history`.")
    out = _assemble(tmp_path, {"slack"})
    assert "Use `gmail_search_messages`, then `gh pr list`" in out.text
    assert out.warnings == [
        "phases.local/SKILL/10-mine.md names tools a briefing on Agnes doesn't have: "
        "gh, gmail_search_messages, slack_search_history"
    ]


@pytest.mark.parametrize(
    ("rule", "named"),
    [
        ("Send it with slack_send_message.", "slack_send_message"),
        (
            "`git push`, then `scripts/scoutctl action-items materialize`.",
            "action-items materialize, git push, scripts/scoutctl",
        ),
        ("Use the Edit tool and osascript.", "Edit tool, osascript"),
        ("Accept with `respond_to_event`.", "respond_to_event"),
        ("Use `ListIssues`, then PostComment.", "ListIssues, PostComment"),
        ("Read {{SCOUT_DIR}}/.scout-cache/session-context.json.", ".scout-cache"),
    ],
)
def test_every_way_of_writing_a_laptop_tool_in_the_owners_rules_warns(tmp_path: Path, rule: str, named: str) -> None:
    _overlay(tmp_path, rule)
    out = _assemble(tmp_path, {"slack"})
    assert rule in out.text
    assert out.warnings == [f"phases.local/SKILL/10-mine.md names tools a briefing on Agnes doesn't have: {named}"]


def test_ordinary_words_in_the_owners_rules_do_not_warn(tmp_path: Path) -> None:
    _overlay(
        tmp_path,
        "Call list_events. Commit to one plan, push back on meetings, materialized views, a tool to edit.\n"
        "Look in SharePoint, PostgreSQL, OpenSearch, GitHub and LinkedIn. Listen, Get Ready, Update THIS.",
    )
    assert _assemble(tmp_path, {"calendar"}).warnings == []


def test_an_overlay_file_that_is_refused_is_named(tmp_path: Path) -> None:
    _overlay(tmp_path, "Mine.")
    (tmp_path / "phases.local" / "SKILL" / "20-link.md").symlink_to(tmp_path / "elsewhere.md")
    out = _assemble(tmp_path, {"slack"})
    assert len(out.warnings) == 1 and "20-link.md is a symlink" in out.warnings[0]


def test_a_text_over_the_limit_is_named(tmp_path: Path) -> None:
    _overlay(tmp_path, "A long rule. " * 4_000)
    (warning,) = _assemble(tmp_path, set(HOSTED)).warnings
    assert "over 80,000" in warning


# --- mistakes in the shipped phases fail loudly ---------------------------------------------------------------


def _append(root: Path, rel: str, text: str) -> None:
    path = root / "phases" / rel
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n") + "\n" + text, encoding="utf-8")


_SECTION = "\n---\nphase: core\nname: extra\nslot: action-items\nmode: [briefing]\nruns_in: [agnes]\n---\n\n"


@pytest.mark.parametrize(
    ("line", "named"),
    [
        ("Call gmail_search_messages first.", "gmail_search_messages"),
        ("Call `slack_send_everything` first.", "slack_send_everything"),
        ("Call `mcp__claude_ai_Slack__slack_read_thread`.", "mcp__claude_ai_Slack__slack_read_thread"),
        ("Load it with ToolSearch.", "ToolSearch"),
        ("Run gh pr list.", "gh"),
        ("Look in `.scout-cache/other.json`.", ".scout-cache"),
        ("Send it with slack_send_message.", "slack_send_message"),
        ("```bash\nslack_send_message --to me\n```", "slack_send_message"),
        ("Read get_meeting_transcript first.", "get_meeting_transcript"),
        ("Accept with `respond_to_event`.", "respond_to_event"),
        ("Then `merge_pull_request`.", "merge_pull_request"),
        ("React with `add_reaction`.", "add_reaction"),
        ("Close it with `issue_write`.", "issue_write"),
        ("Load it with WebSearch.", "WebSearch"),
        ("Load it with WebFetch.", "WebFetch"),
        ("Run /opt/homebrew/bin/gh pr list.", "gh"),
        ("Then git push.", "git push"),
        ("Then `git -C {{SCOUT_DIR}} commit -m x`.", "commit"),
        ("Run `scoutctl action-items materialize`.", "materialize"),
        ("Run `scoutctl action-items precommit`.", "precommit"),
        ("Tell them with osascript.", "osascript"),
        ("Open it with the Read tool.", "Read tool"),
        ("Change it with the `Edit` tool.", "Edit tool"),
        ("Save it with the Write\ntool.", "Write tool"),
        ("Run `{{SCOUT_DIR}}/scripts/scoutctl kb read x`.", "scripts/scoutctl"),
        ("Run my-scripts/scoutctl.", "scripts/scoutctl"),
        ("Read `{{SCOUT_DIR}}/.scout-cache/session-context.json`.", ".scout-cache"),
        ("Call list_issues now.", "list_issues"),
        ("Use `slack_send_message` of the Slack connection.", "slack_send_message"),
        ("Use `merge_pull_request(x)` of the GitHub connection.", "merge_pull_request"),
        ("Look in `shared_with_me`.", "shared_with_me"),
        ("Call ListIssues now.", "ListIssues"),
        ("Then `UpdateIssue`.", "UpdateIssue"),
        ("Then `PostComment(x)` of the Linear connection.", "PostComment"),
        ("Fetch it with `RetrieveEntities`.", "RetrieveEntities"),
        ("Ask `GetCurrentUser`.", "GetCurrentUser"),
        ("Then `BulkUpdateIssue`.", "BulkUpdateIssue"),
        (
            "Call `shared_knowledge_search`, then shared_knowledge_read.",
            "shared_knowledge_read, shared_knowledge_search",
        ),
        ("Call `download_file_content`.", "download_file_content"),
        ("Call `copy_file`.", "copy_file"),
        ("Run scripts/materialize-daily-file.sh.", "materialize-daily-file"),
    ],
)
def test_a_laptop_tool_in_a_shipped_section_is_an_error(
    plugin_copy: Path, tmp_path: Path, line: str, named: str
) -> None:
    _append(plugin_copy, "core/action-items.md", _SECTION + line + "\n")
    with pytest.raises(ConfigError, match=re.escape(named)):
        _assemble(tmp_path, set(HOSTED), plugin_root=plugin_copy)


def test_a_tool_of_a_connector_that_is_off_is_an_error(plugin_copy: Path, tmp_path: Path) -> None:
    _append(plugin_copy, "core/action-items.md", _SECTION + "Call `list_issues`.\n")
    assert "`list_issues` of the Linear connection" in _assemble(tmp_path, {"linear"}, plugin_root=plugin_copy).text
    with pytest.raises(ConfigError, match="list_issues"):
        _assemble(tmp_path, {"slack"}, plugin_root=plugin_copy)


def test_a_name_inside_a_longer_word_is_not_replaced(plugin_copy: Path, tmp_path: Path) -> None:
    _append(
        plugin_copy, "core/action-items.md", _SECTION + "The field `my_list_events_count` and `gcal_list_events(x)`.\n"
    )
    text = _assemble(tmp_path, {"calendar"}, plugin_root=plugin_copy).text
    assert "The field `my_list_events_count` and `list_events(x)` of the Google Calendar connection." in text


def test_plain_words_and_field_names_do_not_stop_a_shipped_section(plugin_copy: Path, tmp_path: Path) -> None:
    line = (
        "If the risks materialize, compare `issue_id`, issue_number, `read_at`, `merge_state_status`, `label_ids`, "
        "`post_url`, `reply_to_text`, `slack_channels`, `gmail_confirmation` and schedule_2026.md.\n"
    )
    _append(plugin_copy, "core/action-items.md", _SECTION + line)
    assert line in _assemble(tmp_path, set(HOSTED), plugin_root=plugin_copy).text


@pytest.mark.parametrize("key", HOSTED)
def test_a_missing_connector_file_is_an_error_when_the_connector_is_on(
    plugin_copy: Path, tmp_path: Path, key: str
) -> None:
    (plugin_copy / "phases" / "connectors" / f"{key}.md").unlink()
    assert _assemble(tmp_path, set(HOSTED) - {key}, plugin_root=plugin_copy).warnings == []
    with pytest.raises(ConfigError, match=rf"connectors/{key}\.md"):
        _assemble(tmp_path, {key}, plugin_root=plugin_copy)


def test_a_laptop_path_becomes_the_hosted_one(plugin_copy: Path, tmp_path: Path) -> None:
    line = "Run scripts/scoutctl kb files, read (`.scout-cache/session-context.json`) and .scout-cache/kb-filter.md.\n"
    _append(plugin_copy, "core/action-items.md", _SECTION + line)
    text = _assemble(tmp_path, set(), plugin_root=plugin_copy).text
    assert f"Run {SCOUTCTL} kb files, read (`session-context.json`) and kb-filter.md." in text


@pytest.mark.parametrize("name", ["agnes/briefing.md", "core", *(f"core/{f}.md" for f in ("privacy", "git-setup"))])
def test_a_missing_part_is_an_error(plugin_copy: Path, tmp_path: Path, name: str) -> None:
    path = plugin_copy / "phases" / name
    shutil.rmtree(path) if path.is_dir() else path.unlink()
    with pytest.raises(ConfigError, match="no section for Agnes"):
        _assemble(tmp_path, set(), plugin_root=plugin_copy)


def test_a_section_in_a_slot_with_no_place_is_an_error(plugin_copy: Path, tmp_path: Path) -> None:
    _append(plugin_copy, "core/action-items.md", _SECTION.replace("slot: action-items", "slot: nowhere") + "Text.\n")
    with pytest.raises(ConfigError, match="nowhere"):
        _assemble(tmp_path, set(), plugin_root=plugin_copy)


def test_a_phase_file_that_does_not_parse_is_an_error(plugin_copy: Path, tmp_path: Path) -> None:
    (plugin_copy / "phases" / "core" / "broken.md").write_text("no frontmatter\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=r"broken\.md"):
        _assemble(tmp_path, set(), plugin_root=plugin_copy)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            {
                "connectors": {
                    "a": {"connection": "A", "tools": {"x_y": []}},
                    "b": {"connection": "B", "tools": {"x_y": []}},
                }
            },
            "x_y",
        ),
        ({"connectors": {"a": {"tools": {"x_y": []}}}}, "connection"),
        ({"connectors": {"a": {"connection": "A", "tools": ["x_y"]}}}, "tools"),
        ({"connectors": []}, "connectors"),
        ({"connectors": {7: {"connection": "A", "tools": {"x_y": []}}}}, "7"),
        ({"connectors": {"a": {"connection": "A", "tools": {5: []}}}}, "a: 5"),
        ({"connectors": {"a": {"connection": "A", "tools": {"x_y": 5}}}}, "a: x_y"),
        ({"connectors": {"a": {"connection": "A", "tools": {"x_y": [5]}}}}, "a: x_y"),
        ({"connectors": {"a": {"connection": "A", "tools": {"x_y": "z_y"}}}}, "a: x_y"),
        ({"connectors": {}, "agnes_tools": [5]}, "agnes_tools"),
        ({"connectors": {}, "agnes_tools": "x_y"}, "agnes_tools"),
    ],
)
def test_a_wrong_tool_list_is_an_error(
    plugin_copy: Path, tmp_path: Path, change: dict[str, object], message: str
) -> None:
    path = plugin_copy / "phases" / "agnes" / "connectors.yaml"
    path.write_text(yaml.safe_dump({"schema_version": 1, "agnes_tools": [], **change}), encoding="utf-8")
    with pytest.raises(ConfigError, match=message):
        _assemble(tmp_path, set(), plugin_root=plugin_copy)


@pytest.mark.parametrize(
    ("old", "new", "named"),
    [
        ("  slack:\n", "  calendar:\n", "calendar"),
        ("      slack_read_channel: []\n", "      slack_read_thread: []\n", "slack_read_thread"),
    ],
)
def test_a_repeated_key_in_the_tool_list_is_an_error(
    plugin_copy: Path, tmp_path: Path, old: str, new: str, named: str
) -> None:
    path = plugin_copy / "phases" / "agnes" / "connectors.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1
    path.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(ConfigError, match=rf"duplicate key '{named}'") as e:
        _assemble(tmp_path, set(), plugin_root=plugin_copy)
    assert "\n" not in str(e.value)


# --- the shipped phases ---------------------------------------------------------------------------------------


def test_the_agnes_folder_is_for_agnes_only() -> None:
    sections = parse_phase_file(PLUGIN_ROOT / "phases" / "agnes" / "briefing.md")
    assert sections and all(s.runs_in == ["agnes"] for s in sections)


def test_every_hosted_connector_has_a_section_to_read_it(tmp_path: Path) -> None:
    for key in CONNECTORS["connectors"]:
        out = _assemble(tmp_path, {key})
        assert out.connectors == [key]
        assert any(f"`{tool}" in out.text for tool in CONNECTORS["connectors"][key]["tools"]), key
