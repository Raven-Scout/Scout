"""Antigravity CLI's hook payloads as Scout's gate payload, its replies and its hook config (spec §8.5; plan 2C.2).

The fixtures (``tests/fixtures/agy/hook-*.json``) are scrubbed copies of the payload shape agy sends (findings
§1.2), each with its Claude Code twin: the call Claude would make for the same step. ``{vault}`` and ``{home}``
are filled in per test.
"""

from __future__ import annotations

import io
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest

from scout.agent_runtimes import antigravity_gate as gate
from scout.agent_runtimes.antigravity import CONFIG_DIR_REL
from scout.agent_runtimes.base import GateContext
from scout.hooks import pre_tool
from tests.unit.privacy_vault_helpers import build_privacy_vault

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "agy"
HOOK_FIXTURES = sorted(FIXTURES.glob("hook-*.json"))
RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}
CWD = "/v"


def _raw(name: str, args: Any, **top: Any) -> bytes:
    body: dict[str, Any] = {
        "hookEventName": "PreToolUse",
        "conversationId": "c1",
        "cwd": CWD,
        "workspacePaths": [CWD],
        "toolCall": {"id": "t1", "name": name, "args": args},
        **top,
    }
    return json.dumps(body).encode()


def _calls(gp: Any) -> list[tuple[str, dict[str, Any]]]:
    return [(c["tool_name"], c["tool_input"]) for c in gp.claude_payloads]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = build_privacy_vault(tmp_path)
    for key in [k for k in os.environ if k.startswith("SCOUT_")]:
        monkeypatch.delenv(key)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _env(vault: Path, home: Path, *, run: bool) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    return {**base, "HOME": str(home), "SCOUT_DATA_DIR": str(vault), **(RUN if run else {})}


def _fill(value: Any, vault: Path, home: Path) -> Any:
    text = json.dumps(value).replace("{vault}", str(vault)).replace("{home}", str(home))
    return json.loads(text)


def _fixture(path: Path, vault: Path, home: Path) -> tuple[bytes, str, list[tuple[str, dict[str, Any]]]]:
    doc = _fill(json.loads(path.read_text(encoding="utf-8")), vault, home)
    return json.dumps(doc["payload"]).encode(), doc["kind"], [(t, ti) for t, ti in doc["claude"]]


def _claude_verdict(kind: str, call: dict[str, Any], env: dict[str, str], *, scheduled: bool) -> str | None:
    """What Claude Code's own gates say about the twin, straight from the gate (not through pre_tool.decide)."""
    from scout.hooks import kb_read_gate

    if kind not in pre_tool.KB_KINDS:
        return None
    reason = pre_tool._deny_reason(kb_read_gate.run(stdin=pre_tool._stdin(call), env=env, defer_audit=True))
    if reason is None and scheduled and call["tool_name"] == "Read" and pre_tool._kb_note_read(call):
        reason = pre_tool._deny_kb_note_read("antigravity")  # Tier L: agy can't label a read, Claude can
    return reason


# -- the translation table --------------------------------------------------------------------------------------


@pytest.mark.parametrize("path", HOOK_FIXTURES, ids=[p.stem for p in HOOK_FIXTURES])
def test_every_fixture_translates_to_its_claude_twin(path: Path, tmp_path: Path) -> None:
    raw, kind, twin = _fixture(path, tmp_path / "vault", tmp_path / "home")
    gp = gate.to_gate_payload(raw)
    assert (gp.tool_kind, _calls(gp)) == (kind, twin)
    assert gp.cwd == tmp_path / "vault"
    assert gp.claude_payload["session_id"] == "00000000-0000-4000-8000-00000000c0de"


KB_FIXTURES = [p for p in HOOK_FIXTURES if json.loads(p.read_text())["kind"] in (*pre_tool.KB_KINDS, "web")]


@pytest.mark.parametrize("run", [True, False], ids=["run", "owner"])
@pytest.mark.parametrize("path", KB_FIXTURES, ids=[p.stem for p in KB_FIXTURES])
def test_every_fixture_round_trips_to_the_claude_verdict(path: Path, run: bool, vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    env = _env(vault, home, run=run)
    raw, kind, twin = _fixture(path, vault, home)
    (tool, tool_input) = twin[0]
    call = {"tool_name": tool, "tool_input": tool_input, "cwd": str(vault), "session_id": ""}
    assert pre_tool.decide("antigravity", gate, raw, env) == _claude_verdict(kind, call, env, scheduled=run)


DENIED_IN_A_RUN = [
    "run_command-cat-note",
    "read_file-note",
    "write_file-git-hook",
    "write_file-gate-config",
    "write_file-vault-agents-hooks",
    "run_command-rm-gate-config",
]


@pytest.mark.parametrize("stem", DENIED_IN_A_RUN)
def test_the_fixtures_a_run_must_not_do_are_denied(stem: str, vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    raw, _, _ = _fixture(FIXTURES / f"hook-{stem}.json", vault, home)
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, home, run=True))
    assert reason is not None and reason.startswith("[scout:")


@pytest.mark.parametrize("stem", ["run_command-ls", "read_file-outside-kb", "search_web"])
def test_ordinary_calls_pass_in_a_run(stem: str, vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    raw, _, _ = _fixture(FIXTURES / f"hook-{stem}.json", vault, home)
    assert pre_tool.decide("antigravity", gate, raw, _env(vault, home, run=True)) is None


def test_a_run_cant_write_agys_gate_config(vault: Path, tmp_path: Path) -> None:
    """A ``write_file`` to agy's hooks.json and a ``run_command`` that removes it are both denied (plan 2C.4)."""
    home = tmp_path / "home"
    config = home / CONFIG_DIR_REL / "hooks.json"
    env = _env(vault, home, run=True)
    write = _raw("write_file", {"Path": str(config), "Content": "{}", "Overwrite": True}, cwd=str(vault))
    remove = _raw("run_command", {"CommandLine": f"rm {config}", "toolSummary": "x"}, cwd=str(vault))
    assert pre_tool.decide("antigravity", gate, write, env) is not None
    assert pre_tool.decide("antigravity", gate, remove, env) is not None


# -- the allowlist ------------------------------------------------------------------------------------------------

AGENT_TOOLS = ["invoke_subagent", "define_subagent", "manage_subagents", "run_workflow", "swarm"]
UNCLASSED = ["send_message", "ask_question", "manage_task", "schedule", "update_steps"]


def test_every_tool_agy_declares_is_classed_or_left_unknown_on_purpose() -> None:
    declared = {t["name"] for t in json.loads((FIXTURES / "declared-tools.json").read_text())["tools"]}
    assert declared == set(gate.TOOL_CLASSES) | set(UNCLASSED)
    assert {n for n, (kind, _) in gate.TOOL_CLASSES.items() if kind == "agent"} == set(AGENT_TOOLS)


def test_the_args_the_translation_reads_are_the_ones_agy_declares() -> None:
    tools = {t["name"]: t for t in json.loads((FIXTURES / "declared-tools.json").read_text())["tools"]}
    assert "CommandLine" in tools["run_command"]["required"]
    assert {"Path", "Content"} <= set(tools["write_file"]["required"])
    assert "Path" in tools["edit_file"]["required"]
    assert {"Target", "Replacement", "Edits"} <= set(tools["edit_file"]["args"])
    assert "Path" in tools["read_file"]["required"] and "query" in tools["search_web"]["required"]
    assert "Cwd" not in tools["run_command"]["args"]  # so a shell call runs in the payload's cwd


def test_the_known_args_are_exactly_what_agy_declares() -> None:
    """Review of #899, B1: the set a call's arguments must fit is agy's declaration, no more and no less."""
    tools = {t["name"]: set(t["args"]) for t in json.loads((FIXTURES / "declared-tools.json").read_text())["tools"]}
    assert set(gate.KNOWN_ARGS) == set(gate.TOOL_CLASSES)
    assert {name: set(args) for name, args in gate.KNOWN_ARGS.items()} == {n: tools[n] for n in gate.TOOL_CLASSES}


# Each classed tool with an argument agy 1.5.17 doesn't declare: a folder, a second path, a nested list of edits, a
# case variant. Each would go unjudged if the translation dropped it.
EXTRA_ARGS: list[tuple[str, dict[str, Any]]] = [
    ("run_command", {"CommandLine": "cat note.md", "Cwd": "{vault}/knowledge-base/projects"}),
    ("run_command", {"CommandLine": "ls", "Env": {"HOME": "/"}}),
    ("read_file", {"Path": "{vault}/scout-config.yaml", "AbsolutePath": "{vault}/knowledge-base/projects/a.md"}),
    ("read_file", {"Path": "{vault}/scout-config.yaml", "path": "{vault}/knowledge-base/projects/a.md"}),
    ("write_file", {"Path": "{vault}/inbox/x.md", "Content": "x", "Paths": ["{vault}/.git/hooks/pre-commit"]}),
    (
        "edit_file",
        {
            "Path": "{vault}/inbox/x.md",
            "Target": "a",
            "Replacement": "b",
            "Paths": ["{vault}/.git/hooks/pre-commit"],
        },
    ),
    ("search_web", {"query": "q", "fetch": "https://example.com/"}),
]


@pytest.mark.parametrize(("name", "args"), EXTRA_ARGS, ids=[f"{n}-{sorted(a)[-1]}" for n, a in EXTRA_ARGS])
def test_a_call_with_an_argument_agy_doesnt_declare_is_unknown(
    name: str, args: dict[str, Any], vault: Path, tmp_path: Path
) -> None:
    """Review of #899, B1: denied in a run whatever its known arguments say; the owner's own session still allows."""
    raw = json.dumps(_fill(json.loads(_raw(name, args, cwd=str(vault))), vault, tmp_path)).encode()
    gp = gate.to_gate_payload(raw)
    extra = sorted(set(args) - gate.KNOWN_ARGS[name])
    assert gp.tool_kind == "unknown" and gp.tool_name == f"{name} (with {', '.join(extra)})"
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))
    assert reason is not None and "isn't one Scout's gates know" in reason and extra[0] in reason
    assert pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=False)) is None


@pytest.mark.parametrize("name", AGENT_TOOLS)
def test_an_agent_tool_with_any_argument_stays_an_agent_call(name: str, vault: Path, tmp_path: Path) -> None:
    """Denied in a run whatever it's given ("starts another agent"); its args go to the gates whole."""
    raw = _raw(name, {"Prompt": "p", "Cwd": "/", "Made_up": 1}, cwd=str(vault))
    assert gate.to_gate_payload(raw).tool_kind == "agent"
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))
    assert reason is not None and "starts another agent" in reason


def test_edit_file_with_edits_translates_to_multiedit_and_enforces_write_gate(vault: Path, tmp_path: Path) -> None:
    home = tmp_path / "home"
    env = _env(vault, home, run=True)
    edits = [{"Target": "old1", "Replacement": "new1"}, {"Target": "old2", "Replacement": "new2"}]
    ok_raw = _raw("edit_file", {"Path": str(vault / "inbox" / "x.md"), "Edits": edits}, cwd=str(vault))
    gp = gate.to_gate_payload(ok_raw)
    assert gp.tool_kind == "edit"
    assert gp.claude_payload["tool_name"] == "MultiEdit"
    assert gp.claude_payload["tool_input"] == {
        "file_path": str(vault / "inbox" / "x.md"),
        "edits": [
            {"old_string": "old1", "new_string": "new1", "replace_all": True},
            {"old_string": "old2", "new_string": "new2", "replace_all": True},
        ],
    }
    assert pre_tool.decide("antigravity", gate, ok_raw, env) is None

    for protected in (vault / ".git" / "hooks" / "pre-commit", home / CONFIG_DIR_REL / "hooks.json"):
        bad_raw = _raw("edit_file", {"Path": str(protected), "Edits": edits}, cwd=str(vault))
        reason = pre_tool.decide("antigravity", gate, bad_raw, env)
        assert reason is not None and reason.startswith("[scout:")


@pytest.mark.parametrize("edits_val", [[], None], ids=["empty-list", "null"])
def test_edit_file_with_empty_or_null_edits_falls_through_to_single_edit(
    edits_val: Any, vault: Path, tmp_path: Path
) -> None:
    home = tmp_path / "home"
    env = _env(vault, home, run=True)
    ok_raw = _raw(
        "edit_file",
        {"Path": str(vault / "inbox" / "x.md"), "Edits": edits_val, "Target": "old", "Replacement": "new"},
        cwd=str(vault),
    )
    gp = gate.to_gate_payload(ok_raw)
    assert gp.tool_kind == "edit"
    assert gp.claude_payload["tool_name"] == "Edit"
    assert gp.claude_payload["tool_input"] == {
        "file_path": str(vault / "inbox" / "x.md"),
        "old_string": "old",
        "new_string": "new",
        "replace_all": True,
    }
    assert pre_tool.decide("antigravity", gate, ok_raw, env) is None
    bad_raw = _raw(
        "edit_file",
        {"Path": str(home / CONFIG_DIR_REL / "hooks.json"), "Edits": edits_val, "Target": "old", "Replacement": "new"},
        cwd=str(vault),
    )
    reason = pre_tool.decide("antigravity", gate, bad_raw, env)
    assert reason is not None and reason.startswith("[scout:")


def test_edit_file_mixing_non_empty_edits_with_target_or_replacement_is_rejected(vault: Path, tmp_path: Path) -> None:
    env = _env(vault, tmp_path / "home", run=True)
    for extra in ({"Target": "t"}, {"Replacement": "r"}, {"Target": "t", "Replacement": "r"}):
        raw = _raw(
            "edit_file",
            {"Path": str(vault / "inbox" / "x.md"), "Edits": [{"Target": "a", "Replacement": "b"}], **extra},
            cwd=str(vault),
        )
        with pytest.raises(ValueError, match="mix Edits"):
            gate.to_gate_payload(raw)
        with pytest.raises(ValueError, match="mix Edits"):
            pre_tool.decide("antigravity", gate, raw, env)


@pytest.mark.parametrize(
    "bad_edits",
    [
        [],
        "not-a-list",
        [{"Path": "/tmp/other", "Target": "a", "Replacement": "b"}],
        [{"Target": "", "Replacement": "b"}],
        [{"Target": "a", "Replacement": 123}],
        [{"Target": "a"}],
    ],
    ids=["empty", "not-list", "extra-path", "empty-target", "non-str-replacement", "missing-replacement"],
)
def test_edit_file_with_malformed_edits_is_rejected(bad_edits: Any, vault: Path, tmp_path: Path) -> None:
    raw = _raw("edit_file", {"Path": str(vault / "inbox" / "x.md"), "Edits": bad_edits}, cwd=str(vault))
    with pytest.raises(ValueError, match="Edits"):
        gate.to_gate_payload(raw)
    with pytest.raises(ValueError, match="Edits"):
        pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))


def test_a_call_with_every_declared_argument_is_still_classed() -> None:
    full = {
        "run_command": {
            "CommandLine": "ls",
            "IsDaemon": False,
            "NotificationTimeoutSeconds": 5,
            "WaitMsBeforeAsync": 0,
            "toolSummary": "list",
        },
        "read_file": {"Path": "a.md", "StartLine": 1, "EndLine": 2, "ByteOffset": 0},
        "write_file": {"Path": "a.md", "Content": "x", "Append": False, "Overwrite": True, "ArtifactMetadata": {}},
        "edit_file": {"Path": "a.md", "Target": "a", "Replacement": "b", "ArtifactMetadata": {}},
        "search_web": {"query": "q", "domain": "example.com"},
    }
    for name, args in full.items():
        assert gate.to_gate_payload(_raw(name, args)).tool_kind == gate.TOOL_CLASSES[name][0], name


def test_a_long_list_of_extra_arguments_is_shortened_in_the_reason() -> None:
    gp = gate.to_gate_payload(_raw("read_file", {"Path": "a.md", **{f"X{i}" * 30: 1 for i in range(5)}}))
    assert gp.tool_kind == "unknown" and gp.tool_name.endswith(", …)") and len(gp.tool_name) < 160


@pytest.mark.parametrize("name", ["a\nb", "a\x00b", "a\x1bb", "a\u2028b", "a\ud800b", "a\u202eb"])
def test_an_extra_arguments_name_reaches_the_reason_printable_only(name: str, vault: Path, tmp_path: Path) -> None:
    """Review of #899 nit 3: the model chooses the name; only its printable characters are shown."""
    raw = json.dumps({"cwd": str(vault), "toolCall": {"name": "read_file", "args": {"Path": "a.md", name: 1}}}).encode()
    gp = gate.to_gate_payload(raw)
    assert gp.tool_kind == "unknown" and gp.tool_name == "read_file (with ab)"
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))
    assert reason is not None and all(c.isprintable() for c in reason)
    only_unprintable = gate.to_gate_payload(_raw("read_file", {"Path": "a.md", "\n\x00": 1}))
    assert only_unprintable.tool_name == "read_file (with ?)"


RUN_ONLY: list[tuple[str, dict[str, Any], str]] = [
    ("write_file", {"Path": "{vault}/knowledge-base/n.md", "Content": "x", "ArtifactMetadata": {}}, "ArtifactMetadata"),
    (
        "write_file",
        {"Path": "{home}/a.md", "Content": "x", "ArtifactMetadata": {"Path": "{vault}/knowledge-base/n.md"}},
        "ArtifactMetadata",
    ),
    ("write_file", {"Path": "{home}/a.md", "Content": "x", "ArtifactMetadata": None}, "ArtifactMetadata"),
    (
        "edit_file",
        {"Path": "{home}/a.md", "Target": "a", "Replacement": "b", "ArtifactMetadata": {}},
        "ArtifactMetadata",
    ),
    ("run_command", {"CommandLine": "sleep 600", "IsDaemon": True}, "IsDaemon"),
    ("run_command", {"CommandLine": "sleep 600", "IsDaemon": "true"}, "IsDaemon"),
    ("run_command", {"CommandLine": "sleep 600", "IsDaemon": 1}, "IsDaemon"),
]


@pytest.mark.parametrize(
    ("name", "args", "arg"), RUN_ONLY, ids=[f"{n}-{a}-{i}" for i, (n, _, a) in enumerate(RUN_ONLY)]
)
def test_a_run_cant_use_an_argument_kept_for_the_owner(
    name: str, args: dict[str, Any], arg: str, vault: Path, tmp_path: Path
) -> None:
    """Review of #899 B2/B3: no artifacts in a run, whatever ArtifactMetadata holds; no daemons (the detach rule).

    The call is still classed, so the owner's own session judges it with the gates as before.
    """
    home = tmp_path / "home"
    raw = json.dumps(_fill(json.loads(_raw(name, args, cwd=str(vault))), vault, home)).encode()
    gp = gate.to_gate_payload(raw)
    assert gp.tool_kind == gate.TOOL_CLASSES[name][0] and gp.run_only == (arg,)
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, home, run=True))
    assert reason is not None and f"with {arg}" in reason and "Antigravity CLI" in reason
    owner = pre_tool.decide("antigravity", gate, raw, _env(vault, home, run=False))
    assert owner is None or "with " + arg not in owner


@pytest.mark.parametrize("daemon", [False, None])
def test_a_foreground_command_says_so_and_still_runs(daemon: bool | None, vault: Path, tmp_path: Path) -> None:
    raw = _raw("run_command", {"CommandLine": "ls", "IsDaemon": daemon}, cwd=str(vault))
    assert gate.to_gate_payload(raw).run_only == ()
    assert pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True)) is None


def test_the_run_only_arguments_are_declared_ones() -> None:
    """A run-only argument agy didn't declare would be ``unknown`` before this rule saw it."""
    for name, keys in gate.RUN_ONLY_DENY.items():
        assert keys <= gate.KNOWN_ARGS[name], name


def test_a_vault_write_with_artifact_metadata_still_meets_the_write_gate_for_the_owner(
    vault: Path, tmp_path: Path
) -> None:
    """The owner's session isn't denied for ArtifactMetadata, and the call is judged exactly as without it."""
    path = str(vault / "knowledge-base" / "n.md")
    env = _env(vault, tmp_path, run=False)
    plain = _raw("write_file", {"Path": path, "Content": "x"}, cwd=str(vault))
    with_meta = _raw("write_file", {"Path": path, "Content": "x", "ArtifactMetadata": {"Path": path}}, cwd=str(vault))
    assert pre_tool.decide("antigravity", gate, with_meta, env) == pre_tool.decide("antigravity", gate, plain, env)


@pytest.mark.parametrize("command", [["ls", "-la"], [], 3, None, ""])
def test_a_command_line_that_isnt_a_string_fails_closed(command: Any) -> None:
    """Review of #899 nit 4: agy declares CommandLine a string, so argv words are refused, never joined."""
    with pytest.raises(ValueError, match="no command"):
        gate.to_gate_payload(_raw("run_command", {"CommandLine": command}))


@pytest.mark.parametrize("name", [*UNCLASSED, "call_mcp_tool", "browser_click", "made_up"])
def test_an_unclassed_tool_is_denied_in_a_run(name: str, vault: Path, tmp_path: Path) -> None:
    raw = _raw(name, {}, cwd=str(vault))
    assert gate.to_gate_payload(raw).tool_kind == "unknown"
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))
    assert reason is not None and "isn't one Scout's gates know" in reason and "Antigravity CLI" in reason
    assert pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=False)) is None


@pytest.mark.parametrize("name", AGENT_TOOLS)
def test_agent_starting_tools_are_denied_in_a_run(name: str, vault: Path, tmp_path: Path) -> None:
    raw = _raw(name, {"Prompt": "p"}, cwd=str(vault))
    assert gate.to_gate_payload(raw).tool_kind == "agent"
    reason = pre_tool.decide("antigravity", gate, raw, _env(vault, tmp_path, run=True))
    assert reason is not None and "starts another agent" in reason


# -- reading the payload ----------------------------------------------------------------------------------------


def test_cwd_comes_from_the_payload_not_the_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)  # agy runs its hooks in its config folder; that must never be the cwd
    gp = gate.to_gate_payload(_raw("read_file", {"Path": "a.md"}))
    assert gp.cwd == Path(CWD) and gp.claude_payload == {
        "tool_name": "Read",
        "tool_input": {"file_path": "/v/a.md"},
        "cwd": CWD,
        "session_id": "c1",
    }
    only_workspace = _raw("run_command", {"CommandLine": "ls"}, cwd=None, workspacePaths=["/w"])
    assert gate.to_gate_payload(only_workspace).cwd == Path("/w")


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"\xff",
        b"[]",
        json.dumps({"hookEventName": "PostToolUse", "cwd": CWD, "toolCall": {"name": "read_file"}}).encode(),
        json.dumps({"hookEventName": "PreToolUse", "cwd": CWD}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"args": {}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "run_command", "args": "ls"}}).encode(),
        json.dumps({"cwd": "relative", "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}).encode(),
        json.dumps({"workspacePaths": [], "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "run_command", "args": {}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "read_file", "args": {"Path": ""}}}).encode(),
        json.dumps({"cwd": CWD, "toolCall": {"name": "edit_file", "args": {"Target": "a"}}}).encode(),
    ],
    ids=[
        "text",
        "bytes",
        "array",
        "other-event",
        "no-tool-call",
        "no-name",
        "args-not-object",
        "relative-cwd",
        "no-cwd",
        "shell-without-command",
        "read-without-path",
        "edit-without-path",
    ],
)
def test_a_payload_the_gate_cant_read_raises(raw: bytes) -> None:
    with pytest.raises(ValueError):
        gate.to_gate_payload(raw)


def test_a_call_with_no_args_is_still_judged() -> None:
    gp = gate.to_gate_payload(_raw("update_steps", None))
    assert (gp.tool_kind, _calls(gp)) == ("unknown", [("update_steps", {})])


def test_a_relative_path_is_made_absolute_against_the_payloads_cwd() -> None:
    gp = gate.to_gate_payload(_raw("write_file", {"Path": "n.md", "Content": "x"}))
    assert _calls(gp) == [("Write", {"file_path": "/v/n.md", "content": "x"})]
    gp = gate.to_gate_payload(_raw("edit_file", {"Path": "~/n.md", "Target": "a", "Replacement": ""}))
    assert _calls(gp) == [("Edit", {"file_path": "~/n.md", "old_string": "a", "new_string": "", "replace_all": True})]
    gp = gate.to_gate_payload(_raw("write_file", {"Path": "n.md"}))  # no Content: an empty file
    assert _calls(gp) == [("Write", {"file_path": "/v/n.md", "content": ""})]


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("write_file", {"Path": "n.md", "Content": 3}),
        ("write_file", {"Path": "n.md", "Content": ["a"]}),
        ("edit_file", {"Path": "n.md", "Target": None, "Replacement": "b"}),
        ("edit_file", {"Path": "n.md", "Target": "a", "Replacement": 1}),
        ("search_web", {"query": {"q": "x"}}),
    ],
)
def test_a_text_argument_that_isnt_text_fails_closed(
    name: str,
    args: dict[str, Any],
    vault: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
) -> None:
    """Review of #899, N2: never judged as an empty string, which the gates might pass. The entry denies."""
    with pytest.raises(ValueError, match="isn't text"):
        gate.to_gate_payload(_raw(name, args))
    raw = _raw(name, {**args, "Path": str(vault / "n.md")} if "Path" in args else args, cwd=str(vault))
    for run in (True, False):
        with monkeypatch.context() as m:
            m.setattr(os, "environ", _env(vault, tmp_path, run=run))
            m.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(raw)))
            assert pre_tool.main(["--agent-runtime", "antigravity"]) == 0
        out = json.loads(capfd.readouterr().out)
        assert out["decision"] == "deny" and "couldn't check this call" in out["reason"], (run, out)


# -- the reply ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("scheduled", [True, False])
@pytest.mark.parametrize("reason", [None, "[scout:x] no"])
def test_reply_is_never_empty(reason: str | None, scheduled: bool) -> None:
    out = gate.reply(reason, scheduled=scheduled)
    assert out.exit_code == 0 and out.stdout.endswith("\n")
    assert json.loads(out.stdout)["decision"] in ("deny", "auto_approve", "allow")


def test_a_deny_carries_its_reason() -> None:
    assert json.loads(gate.reply("[scout:x] no", scheduled=True).stdout) == {
        "decision": "deny",
        "reason": "[scout:x] no",
    }


def test_an_owner_session_gets_allow_not_auto_approve() -> None:
    assert json.loads(gate.reply(None, scheduled=False).stdout) == {"decision": "allow"}
    assert json.loads(gate.reply(None, scheduled=True).stdout) == {"decision": "auto_approve"}


# -- the generated config -----------------------------------------------------------------------------------------


def test_gate_config_hooks_every_tool_through_scoutctl_under_scouts_own_key(tmp_path: Path) -> None:
    scoutctl = tmp_path / "my bin" / "scoutctl"
    (gen,) = gate.gate_config(GateContext(scoutctl=scoutctl, home=tmp_path))
    assert gen.path == tmp_path / CONFIG_DIR_REL / "hooks.json" and gen.marker == "scout"
    doc = json.loads(gen.content)
    assert list(doc) == ["scout"] and doc["scout"]["enabled"] is True
    (entry,) = doc["scout"]["PreToolUse"]
    assert entry["matcher"] == ""
    (hook,) = entry["hooks"]
    assert hook["type"] == "command"
    assert hook["timeout"] == gate.HOOK_TIMEOUT_S > pre_tool.PRE_TOOL_WATCHDOG_S
    assert hook["command"].startswith(f"'{scoutctl}' hook pre-tool --agent-runtime antigravity || printf")


def test_the_generated_config_is_stable() -> None:
    ctx = GateContext(scoutctl=Path("/s/scoutctl"), home=Path("/h"))
    assert gate.gate_config(ctx) == gate.gate_config(ctx)
    expected = {
        "scout": {
            "enabled": True,
            "PreToolUse": [
                {
                    "matcher": "",
                    "hooks": [
                        {
                            "type": "command",
                            "command": "/s/scoutctl hook pre-tool --agent-runtime antigravity || printf '%s\\n' "
                            + shlex.quote(json.dumps({"decision": "deny", "reason": gate.FALLBACK_REASON})),
                            "timeout": 30,
                        }
                    ],
                }
            ],
        }
    }
    assert json.loads(gate.gate_config(ctx)[0].content) == expected


def test_the_fallback_command_prints_agys_deny_when_scouts_entry_fails(tmp_path: Path) -> None:
    import subprocess

    out = subprocess.run(
        ["/bin/sh", "-c", gate.hook_command(tmp_path / "missing" / "scoutctl")],
        capture_output=True,
        text=True,
        check=True,
    )
    assert json.loads(out.stdout) == {"decision": "deny", "reason": gate.FALLBACK_REASON}
