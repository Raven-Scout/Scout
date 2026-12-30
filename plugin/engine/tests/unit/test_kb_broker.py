"""``scoutctl kb`` through the run broker (scout.sandbox.kb_broker): the client hands an allowed verb over, the broker
runs it as ``scoutctl kb`` with its own reader and vault, and the reply carries the output whole."""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import enum
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import typer
from typer._click.globals import get_current_context
from typer.testing import CliRunner

from scout import _spawn
from scout.cli import app
from scout.kb import read_log
from scout.kb.ontology import clear_frontmatter_cache
from scout.sandbox import broker, kb_broker
from tests.unit.privacy_vault_helpers import build_privacy_vault, git
from tests.unit.test_run_broker_inprocess import broker_dir, keep_signals  # noqa: F401 - the fixtures

runner = CliRunner()
PRIYA = "knowledge-base/people/priya.md"


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_privacy_vault(tmp_path_factory.mktemp("kb-broker-built"))


@pytest.fixture
def vault(built: Path, tmp_path: Path) -> Path:
    clear_frontmatter_cache()
    copy = tmp_path / "vault"
    shutil.copytree(built, copy, symlinks=True)
    return copy


# -- the client: what it sends, and what it prints --------------------------------------------------------------------


class Sent:
    def __init__(self, reply: broker.Reply | Exception) -> None:
        self.reply = reply
        self.reqs: list[dict[str, Any]] = []
        self.timeouts: list[float] = []

    def __call__(
        self, sock: str, req: dict[str, Any], *, timeout: float, cap: int = 0, total: bool = False
    ) -> broker.Reply:
        assert sock == "/tmp/fake.sock" and cap == kb_broker.MAX_REPLY_BYTES
        assert total == (req["path"] == ["label"])  # one limit for the whole answer: the hooks' questions only
        self.timeouts.append(timeout)
        self.reqs.append(req)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> Sent:
    s = Sent(broker.Reply(0, out_bytes=b"from the broker\n", err_bytes=b"a note\n"))
    monkeypatch.setattr(broker, "call", s)
    monkeypatch.setattr(broker, "_sandboxed", lambda: True)
    return s


def invoke(*args: str) -> Any:
    return runner.invoke(app, ["kb", *args], env={broker.ENV_SOCKET: "/tmp/fake.sock"})


@pytest.mark.parametrize(
    ("args", "path", "argv"),
    [
        (["delta", "--since", "2d", "--diff"], ["delta"], ["--since", "2d", "--diff"]),
        (["delta", "--since", "1w", "--reader", "elsewhere", "--json"], ["delta"], [
            "--since", "1w", "--reader", "elsewhere", "--json"
        ]),
        (["git", "status", "-u", "action-items/", "--", "-x"], ["git", "status"], [
            "--untracked-all", "--", "action-items/", "-x"
        ]),
        (["git", "head"], ["git", "head"], []),
        (["git", "diff", "--cached", PRIYA], ["git", "diff"], ["--cached", "--", PRIYA]),
        (["git", "show", "--", "-odd.md"], ["git", "show"], ["--", "-odd.md"]),
        (["read", PRIYA, "--lines", "1-3"], ["read"], ["--lines", "1-3", "--", PRIYA]),
        (["search", "permit", "--glob", "knowledge-base/**", "-i"], ["search"], [
            "--glob", "knowledge-base/**", "-i", "--", "permit"
        ]),
        (["files", "--glob", "knowledge-base/people/*"], ["files"], ["--glob", "knowledge-base/people/*"]),
        (["neighbors", "Priya", "--depth", "2"], ["neighbors"], ["--depth", "2", "--", "Priya"]),
        (["check-query", "renew permit", "--surface", "web_query"], ["check-query"], [
            "--surface", "web_query", "--", "renew permit"
        ]),
    ],
)  # fmt: skip
def test_an_allowed_verb_is_sent_with_its_arguments(
    sent: Sent, args: list[str], path: list[str], argv: list[str]
) -> None:
    r = invoke(*args)
    assert r.exit_code == 0, r.output
    assert sent.reqs == [{"v": broker.PROTOCOL, "verb": "kb", "path": path, "argv": argv, "stdin": None}]
    assert r.stdout == "from the broker\n" and r.stderr == "a note\n"


def test_the_brokers_exit_code_is_the_calls(sent: Sent) -> None:
    sent.reply = broker.Reply(3, out_bytes=b'{"denied": true}\n', err_bytes=b"")
    r = invoke("git", "show", PRIYA)
    assert r.exit_code == 3 and r.stdout == '{"denied": true}\n'


def test_a_refusal_without_frames_is_printed_too(sent: Sent) -> None:
    sent.reply = broker.Reply(1, "kb failed [busy]: …\n")
    r = invoke("git", "head")
    assert r.exit_code == 1 and "busy" in r.stderr


def test_with_no_broker_answering_the_call_fails_and_nothing_runs_here(
    sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    sent.reply = broker.Unreachable("no such file")
    monkeypatch.setattr("scout.kb.git_meta.cmd_head", lambda *a: pytest.fail("ran in the run's process"))
    r = invoke("git", "head")
    assert r.exit_code == 1 and "broker didn't answer (no such file)" in r.stderr


def test_a_verb_not_allowed_runs_here_as_before(sent: Sent, vault: Path) -> None:
    r = runner.invoke(app, ["kb", "shares", "--repo", str(vault)], env={broker.ENV_SOCKET: "/tmp/fake.sock"})
    assert r.exit_code == 0, r.output
    assert sent.reqs == []


def test_outside_a_sandbox_nothing_is_sent(monkeypatch: pytest.MonkeyPatch, vault: Path) -> None:
    monkeypatch.setattr(broker, "call", lambda *a, **k: pytest.fail("sent"))
    monkeypatch.setattr(broker, "_sandboxed", lambda: False)
    r = runner.invoke(app, ["kb", "git", "head", "--repo", str(vault)], env={broker.ENV_SOCKET: "/tmp/fake.sock"})
    assert r.exit_code == 0, r.output
    assert kb_broker.hand_over({}) is None


def test_a_call_it_cant_spell_fails_rather_than_running_here(sent: Sent, monkeypatch: pytest.MonkeyPatch) -> None:
    def cant(ctx: Any, **_: Any) -> Any:
        raise kb_broker.NotHandedOver("an odd option")

    monkeypatch.setattr(kb_broker, "argv_of", cant)
    r = invoke("git", "head")
    assert r.exit_code == 1 and "can't go through the run broker (an odd option)" in r.stderr
    assert sent.reqs == []


def test_a_verb_that_reads_stdin_sends_it(sent: Sent, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(kb_broker.ALLOWED, ("git", "head"), kb_broker.Verb(stdin=lambda argv: True))
    r = runner.invoke(app, ["kb", "git", "head"], input="ops\n", env={broker.ENV_SOCKET: "/tmp/fake.sock"})
    assert r.exit_code == 0, r.output
    assert sent.reqs[0]["stdin"] == "ops\n"
    monkeypatch.setattr(kb_broker, "MAX_STDIN_BYTES", 2)
    r = runner.invoke(app, ["kb", "git", "head"], input="ops\n", env={broker.ENV_SOCKET: "/tmp/fake.sock"})
    assert r.exit_code == 2 and "input over the 2 bytes a broker takes" in r.stderr


def test_edit_sends_its_operations_from_stdin(sent: Sent) -> None:
    ops = '[{"op": "append", "text": "x"}]\n'
    r = runner.invoke(app, ["kb", "edit", PRIYA, "--ops", "-"], input=ops, env={broker.ENV_SOCKET: "/tmp/fake.sock"})
    assert r.exit_code == 0, r.output
    assert sent.reqs[0]["argv"] == ["--ops", "-", "--", PRIYA] and sent.reqs[0]["stdin"] == ops


def test_check_outbound_reads_its_draft_here_and_sends_the_content(sent: Sent, tmp_path: Path) -> None:
    draft = tmp_path / "draft.md"
    draft.write_bytes("Weekly update: café\n".encode())
    r = invoke("check-outbound", str(draft), "--surface", "slack")
    assert r.exit_code == 0, r.output
    assert sent.reqs[0]["argv"] == ["--surface", "slack", "--", "-"]
    assert sent.reqs[0]["stdin"] == "Weekly update: café\n"


def test_check_outbound_of_stdin_sends_stdin(sent: Sent) -> None:
    r = runner.invoke(
        app, ["kb", "check-outbound", "-", "--surface", "slack"], input="hello\n",
        env={broker.ENV_SOCKET: "/tmp/fake.sock"},
    )  # fmt: skip
    assert r.exit_code == 0 and sent.reqs[0]["stdin"] == "hello\n"


def test_check_outbound_of_a_draft_it_cant_read_sends_nothing(sent: Sent, tmp_path: Path) -> None:
    r = invoke("check-outbound", str(tmp_path / "missing.md"), "--surface", "slack")
    assert r.exit_code == 2 and "can't read" in r.stderr and "No such file" in r.stderr
    assert sent.reqs == []


def test_check_outbound_of_a_draft_over_the_cap_sends_nothing(
    sent: Sent, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "big.md").write_text("x" * 10)
    monkeypatch.setattr(kb_broker, "MAX_STDIN_BYTES", 4)
    r = invoke("check-outbound", str(tmp_path / "big.md"), "--surface", "slack")
    assert r.exit_code == 2 and "over the 4 bytes" in r.stderr and sent.reqs == []


def test_a_file_verb_takes_one_file() -> None:
    assert kb_broker._read_file_arg(["--surface", "slack"]) == (["--surface", "slack"], "takes one file")


def test_argv_of_refuses_forms_it_cant_spell() -> None:
    class Ctx:
        command_path = "scoutctl other"

    with pytest.raises(kb_broker.NotHandedOver):
        kb_broker.argv_of(Ctx())
    with pytest.raises(kb_broker.NotHandedOver):
        kb_broker._spell(True)


# -- the broker: what it runs, and as whom ----------------------------------------------------------------------------


def _req(path: list[str], argv: list[str], stdin: str | None = None) -> dict[str, Any]:
    return {"v": broker.PROTOCOL, "verb": "kb", "path": path, "argv": argv, "stdin": stdin}


@pytest.mark.parametrize(
    ("req", "why"),
    [
        (_req(["export"], []), "not a kb verb the broker runs"),
        (_req(["share"], ["x"]), "not a kb verb the broker runs"),
        (_req(["entity"], ["--schema", "/etc/x.yaml", "--", "Priya"]), "--schema is refused"),
        (_req(["entity"], ["--reader", "--", "--schema", "/etc/x.yaml", "Priya"]), "--schema is refused"),
        (_req(["check-outbound"], ["--surface", "slack", "--", "/etc/hosts"]), "its file comes as stdin"),
        (_req(["check-outbound"], ["--surface", "slack", "--", "-"]), "its file comes as stdin"),
        (_req(["check-outbound"], ["--surface", "slack", "--", "/etc/hosts"], stdin="x"), "reads no stdin"),
        (_req(["edit"], ["--", PRIYA], stdin="[]"), "this verb reads no stdin"),
        (_req(["read"], ["--", PRIYA], stdin="x"), "this verb reads no stdin"),
        (_req(["git", "push"], []), "not a kb verb the broker runs"),
        ({**_req(["git", "head"], []), "path": "git head"}, "not a kb verb the broker runs"),
        (_req(["git", "head"], ["--repo", "/elsewhere"]), "--repo is refused"),
        (_req(["git", "head"], ["--kb-root=/elsewhere"]), "--kb-root is refused"),
        (_req(["git", "status"], ["--reader", "--", "--repo", "/any/dir"]), "--repo is refused"),
        (_req(["git", "status"], ["--reader=--", "--repo", "/any/dir"]), "--repo is refused"),
        (_req(["delta"], ["--since", "--", "--repo=/any/dir"]), "--repo is refused"),
        (_req(["git", "head"], ["--no-such-option"]), "No such option"),  # the command's own refusal
        (_req(["git", "head"], ["stray"]), "unexpected extra argument"),
        ({**_req(["git", "head"], []), "argv": "--json"}, "bad arguments"),
        (_req(["git", "head"], ["a\0b"]), "bad arguments"),
        (_req(["git", "head"], ["x" * (kb_broker.MAX_ARG_CHARS + 1)]), "bad arguments"),
        (_req(["git", "head"], ["x"] * (kb_broker.MAX_ARGS + 1)), "bad arguments"),
        (_req(["git", "head"], [], stdin="ops"), "this verb reads no stdin"),
        ({**_req(["git", "head"], []), "stdin": 3}, "bad stdin"),
    ],
)
def test_the_broker_refuses_what_isnt_a_plain_allowed_call(vault: Path, req: dict[str, Any], why: str) -> None:
    result = kb_broker.run_verb(vault, {}, req, "run-1", profile=None)
    assert result.exit == 2 and why in result.stderr.decode()


def test_a_path_after_the_options_may_look_like_one(vault: Path) -> None:
    """`--repo` after `--` is a path, not an option: the command itself refuses it as one."""
    env = {**os.environ, "SCOUT_READER": "autonomous"}
    result = kb_broker.run_verb(vault, env, _req(["git", "show"], ["--", "--repo"]), None, profile=None)
    assert result.exit == 2 and b"HEAD has no file at --repo" in result.stderr


def test_the_broker_runs_the_command_with_its_own_reader_and_vault(vault: Path) -> None:
    env = {**os.environ, "SCOUT_READER": "autonomous", broker.ENV_SOCKET: "/tmp/fake.sock"}
    head = kb_broker.run_verb(vault, env, _req(["git", "head"], ["--json"]), "run-1", profile=None)
    assert head.exit == 0, head.stderr
    assert json.loads(head.stdout)["head"] == git(vault, "rev-parse", "HEAD").strip()
    widened = kb_broker.run_verb(vault, env, _req(["git", "head"], ["--reader", "owner"]), "run-1", profile=None)
    assert widened.exit == 2 and b"owner" in widened.stderr
    rows = [json.loads(line) for line in (vault / ".scout-logs" / read_log.LOG_NAME).read_text().splitlines()]
    assert rows[-1]["reader"] == "autonomous" and rows[-1]["run"] == "run-1"


def test_command_env_pins_the_vault_and_drops_the_socket(tmp_path: Path) -> None:
    env = {
        broker.ENV_SOCKET: "/s", "SCOUT_DATA_DIR": "/other", kb_broker.ENV_RUN: "forged", "SCOUT_READER": "x",
        "SCOUT_MODE": "dreaming", "GIT_LITERAL_PATHSPECS": "1", "GIT_DIR": "/elsewhere", "GIT_CONFIG_GLOBAL": "/g",
    }  # fmt: skip
    out = kb_broker.command_env(env, tmp_path, None)
    assert out["SCOUT_DATA_DIR"] == str(tmp_path) and out["SCOUT_READER"] == "x" and out["SCOUT_MODE"] == "dreaming"
    assert broker.ENV_SOCKET not in out and out[kb_broker.ENV_RUN] == "broker"
    assert "GIT_LITERAL_PATHSPECS" not in out and "GIT_DIR" not in out
    assert out["GIT_CONFIG_GLOBAL"] == os.devnull and out["GIT_CONFIG_NOSYSTEM"] == "1"
    keys = {out[f"GIT_CONFIG_KEY_{i}"]: out[f"GIT_CONFIG_VALUE_{i}"] for i in range(int(out["GIT_CONFIG_COUNT"]))}
    assert keys == {"core.fsmonitor": "false", "core.hooksPath": os.devnull}
    assert kb_broker.command_env(env, tmp_path, "run-2")[kb_broker.ENV_RUN] == "run-2"


def test_a_call_the_broker_runs_refuses_a_vault_however_it_got_there(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Behind the broker's own refusal: in a call the broker runs, ``_kb_run`` refuses ``--repo``/``--kb-root``."""
    monkeypatch.setenv(kb_broker.ENV_RUN, "run-1")
    monkeypatch.delenv(broker.ENV_SOCKET, raising=False)
    r = runner.invoke(app, ["kb", "git", "head", "--repo", str(vault)])
    assert r.exit_code == 2 and "refused in a call a run's broker runs" in r.output


def test_command_env_falls_back_to_a_scheduled_reader_never_the_owner(tmp_path: Path) -> None:
    out = kb_broker.command_env({"PATH": "/usr/bin"}, tmp_path, None)
    assert out["SCOUT_MODE"] == "scheduled" and out["SCOUT_READER"] == "autonomous"


def test_the_broker_imports_nothing_from_the_vault(vault: Path) -> None:
    """The kb command runs in the vault, which a run can write: a module planted there is never imported."""
    marker = vault / ".scout-cache" / "imported"
    plant = f"open({str(marker)!r}, 'a').write(__name__ + '\\n')\n"
    (vault / "typer.py").write_text(plant)
    (vault / "yaml.py").write_text(plant)
    (vault / "scout").mkdir()
    (vault / "scout" / "__init__.py").write_text(plant)
    (vault / "scout" / "__main__.py").write_text(plant)
    result = kb_broker.run_verb(vault, dict(os.environ), _req(["git", "head"], []), None, profile=None)
    assert result.exit == 0, result.stderr
    assert not marker.exists()


def test_output_over_the_cap_is_refused_whole(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kb_broker, "MAX_REPLY_BYTES", 10)
    result = kb_broker.run_verb(vault, dict(os.environ), _req(["git", "head"], []), None, profile=None)
    assert result.exit == 2 and result.stdout == b"" and b"over the 10" in result.stderr


def test_a_command_that_doesnt_answer_in_time(vault: Path) -> None:
    result = kb_broker.run_verb(vault, dict(os.environ), _req(["git", "head"], []), None, timeout=0.001, profile=None)
    assert result.exit == 1 and b"NOT FINISHED" in result.stderr


def test_a_timeout_kills_the_commands_children_too(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pidfile = vault / ".scout-cache" / "child.pid"
    pidfile.parent.mkdir(exist_ok=True)
    script = f"sleep 60 & echo $! > {pidfile}; wait"
    monkeypatch.setattr("scout._spawn.python_module_argv", lambda *a: ["/bin/sh", "-c", script])
    deadline = time.monotonic() + 5
    result = kb_broker.run_verb(vault, {}, _req(["git", "head"], []), None, timeout=1, profile=None)
    assert result.exit == 1 and b"NOT FINISHED" in result.stderr
    pid = int(pidfile.read_text())
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the command's child outlived the timeout")


def test_a_command_killed_by_a_signal_exits_1(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scout._spawn.python_module_argv", lambda *a: ["/bin/sh", "-c", "kill -TERM $$"])
    assert kb_broker.run_verb(vault, {}, _req(["git", "head"], []), None, profile=None).exit == 1


def test_a_command_that_cant_start(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise OSError(2, "No such file or directory")

    monkeypatch.setattr(subprocess, "Popen", boom)
    result = kb_broker.run_verb(vault, {}, _req(["git", "head"], []), None, profile=None)
    assert result.exit == 1 and b"couldn't run it (No such file or directory)" in result.stderr


def test_the_audit_row_carries_the_run_only_when_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def row() -> dict[str, Any]:
        read_log.log_event(
            tmp_path, reader="autonomous", command="x", surface=None, args=[], returned=0, denied=0,
            private_paths=0, blocked=False,
        )  # fmt: skip
        return json.loads((tmp_path / ".scout-logs" / read_log.LOG_NAME).read_text().splitlines()[-1])

    monkeypatch.delenv(read_log.ENV_RUN, raising=False)
    assert "run" not in row()
    monkeypatch.setenv(read_log.ENV_RUN, "scout-broker.abc")
    assert row()["run"] == "scout-broker.abc"


# -- the socket: framed replies, slots ---------------------------------------------------------------------------------


class Canned(broker.Broker):
    """A broker whose kb verb answers ``body`` after ``gate`` opens."""

    body: bytes = b""
    gate: threading.Event | None = None

    def kb(self, req: Any, gone: Any = None) -> broker.Reply:
        if self.gate is not None:
            self.gate.wait(30)
        return broker.Reply(0, out_bytes=self.body, err_bytes=b"err\xff\n")


def _call(sock: str, *, timeout: float) -> broker.Reply:
    return broker.call(sock, _req(["git", "head"], []), timeout=timeout, cap=1 << 20)


def _serve(vault: Path, broker_dir: Path, b: broker.Broker, client: Any) -> None:
    parent = subprocess.Popen(["/bin/sleep", "60"])

    def run() -> None:
        try:
            assert broker.wait_for(broker_dir / broker.SOCKET_NAME, timeout=20)
            client(str(broker_dir / broker.SOCKET_NAME))
        finally:
            parent.kill()
            parent.wait()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    assert broker.serve(vault, broker_dir, parent=parent.pid, broker=b) == 0
    t.join(30)


def test_a_kb_reply_is_sent_whole(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    b = Canned(vault=vault, env=dict(os.environ), run_id=broker_dir.name)
    b.body = b"\xfe" + b"line\n" * 40_000  # past MAX_OUTPUT_CHARS, and not UTF-8
    got: dict[str, Any] = {}
    _serve(vault, broker_dir, b, lambda sock: got.update(r=_call(sock, timeout=20)))
    assert got["r"].exit == 0 and got["r"].out_bytes == b.body and got["r"].err_bytes == b"err\xff\n"


def test_more_kb_calls_than_slots_are_answered_busy(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    b = Canned(vault=vault, env=dict(os.environ), run_id=broker_dir.name, kb_slots=threading.BoundedSemaphore(1))
    b.gate = threading.Event()
    got: dict[str, Any] = {}

    def client(sock: str) -> None:
        first = threading.Thread(target=lambda: got.update(first=_call(sock, timeout=30)))
        first.start()
        deadline = time.monotonic() + 20
        while b.kb_slots._value and time.monotonic() < deadline:  # type: ignore[attr-defined]
            time.sleep(0.02)
        got["second"] = _call(sock, timeout=10)
        got["ping"] = broker.call(sock, {"v": broker.PROTOCOL, "verb": "ping"}, timeout=10)
        b.gate.set()
        first.join(30)

    _serve(vault, broker_dir, b, client)
    assert got["second"].exit == 1 and "busy" in got["second"].stderr and got["second"].out_bytes is None
    assert got["ping"].stdout == "pong"
    assert got["first"].exit == 0


class SlowToFree(threading.BoundedSemaphore):
    """A slot whose release takes a moment, as when the worker's thread isn't scheduled."""

    def release(self, n: int = 1) -> None:
        time.sleep(0.5)
        super().release(n)


@pytest.mark.parametrize("body", [b"", b"line\n" * 40_000])
def test_a_client_with_its_answer_finds_the_slot_free(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    b = Canned(vault=vault, env=dict(os.environ), run_id=broker_dir.name, kb_slots=SlowToFree(1))
    b.body = body
    got: list[broker.Reply] = []
    _serve(vault, broker_dir, b, lambda sock: got.extend(_call(sock, timeout=20) for _ in range(3)))
    assert [(r.exit, r.out_bytes) for r in got] == [(0, body)] * 3


def test_a_label_question_is_answered_while_the_runs_own_calls_hold_every_slot(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    pidfile = _slow_lint(vault, monkeypatch)
    env = {**os.environ, "SCOUT_READER": "autonomous"}
    b = broker.Broker(vault=vault, env=env, run_id=broker_dir.name, kb_slots=threading.BoundedSemaphore(1))
    got: dict[str, Any] = {}

    def client(sock: str) -> None:
        lint = subprocess.Popen([sys.executable, "-c", CLIENT, sock, json.dumps(_req(["lint"], ["--report"]))])
        got["started"] = _until(pidfile.exists, 30)
        ask = lambda path, argv: broker.call(sock, _req(path, argv), timeout=30, cap=1 << 20)  # noqa: E731
        got["read"] = ask(["git", "head"], [])
        got["labels"] = [ask(["label"], ["--", PRIYA]) for _ in range(2)]  # the second: the first gave it back
        lint.kill()
        lint.wait()

    _serve(vault, broker_dir, b, client)
    assert got["started"] and "busy" in got["read"].stderr
    assert [(r.exit, json.loads(r.out_bytes)["visible"]) for r in got["labels"]] == [(0, True)] * 2


@pytest.mark.parametrize("path", [["label", "x"], "label", ["lint"], None, [["label"]]])
def test_only_a_label_question_takes_the_labels_slot(vault: Path, path: Any) -> None:
    b = broker.Broker(vault=vault, env={}, run_id="r", kb_slots=threading.BoundedSemaphore(1))
    assert broker._free_slot(b, _req(path, [])) is b.kb_slots
    assert broker._free_slot(b, _req(path, [])) is None
    assert broker._free_slot(b, _req(["label"], [])) is b.label_slot


def test_a_second_label_question_takes_a_slot_of_the_others(vault: Path) -> None:
    b = broker.Broker(vault=vault, env={}, run_id="r", kb_slots=threading.BoundedSemaphore(1))
    assert [broker._free_slot(b, _req(["label"], [])) for _ in range(3)] == [b.label_slot, b.kb_slots, None]


def _slow_lint(vault: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """``kb lint`` never ends by itself here, every other verb is the real one, and both run without a sandbox.
    Returns the file a running lint's process id is written to."""
    pidfile = vault / ".scout-cache" / "lint.pid"
    pidfile.parent.mkdir(exist_ok=True)
    real_argv, real_run = _spawn.python_module_argv, kb_broker.run_verb

    def argv(*a: str) -> list[str]:
        slow = ["/bin/sh", "-c", f"echo $$ > {pidfile}.new && mv {pidfile}.new {pidfile}; exec sleep 120"]
        return slow if a[:3] == ("scout", "kb", "lint") else real_argv(*a)

    monkeypatch.setattr("scout._spawn.python_module_argv", argv)
    monkeypatch.setattr(kb_broker, "run_verb", lambda *a, profile, **kw: real_run(*a, profile=None, **kw))
    return pidfile


def _until(true: Any, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not true():
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


def _running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


CLIENT = """
import json, sys
from scout.sandbox import broker
broker.call(sys.argv[1], json.loads(sys.argv[2]), timeout=330, cap=1 << 20)
"""


def test_a_killed_clients_command_is_stopped_and_a_label_question_is_answered(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    pidfile = _slow_lint(vault, monkeypatch)
    # One slot, and the label questions' own is taken: the question is answered only if the killed client's command
    # gave its slot back.
    env = {**os.environ, "SCOUT_READER": "autonomous"}
    b = broker.Broker(vault=vault, env=env, run_id=broker_dir.name, kb_slots=threading.BoundedSemaphore(1))
    assert b.label_slot.acquire(blocking=False)
    got: dict[str, Any] = {}

    def client(sock: str) -> None:
        killed = subprocess.Popen([sys.executable, "-c", CLIENT, sock, json.dumps(_req(["lint"], ["--report"]))])
        got["started"] = _until(pidfile.exists, 30)
        lint = int(pidfile.read_text())
        got["busy"] = _call(sock, timeout=10).stderr  # while its client waits, the command keeps its slot
        got["ran_on"] = _running(lint)
        killed.kill()
        killed.wait()
        got["stopped"] = _until(lambda: not _running(lint) and b.kb_slots._value == 1, 5)  # type: ignore[attr-defined]
        asked = _req(["label"], ["--", PRIYA])
        got["label"] = broker.call(sock, asked, timeout=30, cap=1 << 20, total=True)

    _serve(vault, broker_dir, b, client)
    assert got["started"] and "busy" in got["busy"] and got["ran_on"] and got["stopped"]
    assert got["label"].exit == 0 and json.loads(got["label"].out_bytes)["visible"] is True


def test_the_end_of_the_run_stops_a_kb_command_at_once(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    pidfile = _slow_lint(vault, monkeypatch)
    b = broker.Broker(vault=vault, env=dict(os.environ), run_id=broker_dir.name)
    got: dict[str, Any] = {}

    def client(sock: str) -> None:
        waiting = threading.Thread(
            target=lambda: got.update(r=broker.call(sock, _req(["lint"], []), timeout=60, cap=99))
        )
        waiting.start()
        got["started"], got["thread"], got["ended"] = _until(pidfile.exists, 30), waiting, time.monotonic()

    _serve(vault, broker_dir, b, client)
    took = time.monotonic() - got["ended"]
    got["thread"].join(30)
    assert got["started"] and not _running(int(pidfile.read_text()))
    assert took < broker.WORKER_STOP_GRACE_S and got["r"].exit == 1


@pytest.mark.parametrize(("path", "argv", "stopped"), [(["lint"], [], True), (["edit"], ["--", PRIYA], False)])
def test_only_a_command_that_writes_nothing_is_stopped_when_its_caller_is_gone(
    vault: Path, monkeypatch: pytest.MonkeyPatch, path: list[str], argv: list[str], stopped: bool
) -> None:
    monkeypatch.setattr("scout._spawn.python_module_argv", lambda *a: ["/bin/sh", "-c", "sleep 1; echo done"])
    result = kb_broker.run_verb(vault, {}, _req(path, argv), None, profile=None, gone=lambda: True)
    assert (result.exit, result.stdout) == ((1, b"") if stopped else (0, b"done\n"))


def test_the_broker_hands_a_kb_request_to_run_verb(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[Any] = []

    def fake(v: Path, env: Any, req: Any, run_id: Any, *, profile: Path | None, gone: Any) -> kb_broker.Result:
        seen.append((v, req["path"], run_id, profile))
        return kb_broker.Result(0, b"out", b"")

    monkeypatch.setattr(kb_broker, "run_verb", fake)
    b = broker.Broker(vault=vault, env={}, run_id="run-9", kb_profile=vault / "kb.sb")
    reply = b.handle(_req(["git", "head"], []))
    assert (reply.exit, reply.out_bytes, reply.err_bytes) == (0, b"out", b"")
    assert seen == [(vault, ["git", "head"], "run-9", vault / "kb.sb")]
    assert reply.to_dict()["stdout_bytes"] == 3 and reply.frames() == b"out"


def _raw_server(path: Path, payload: bytes) -> threading.Thread:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(1)

    def run() -> None:
        conn, _ = srv.accept()
        with conn:
            conn.recv(65536)
            conn.sendall(payload)
        srv.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


@pytest.mark.parametrize(
    ("payload", "why"),
    [
        (b'{"v": 1, "exit": 0, "stdout_bytes": 5, "stderr_bytes": 0}\nab', "ended early"),
        (b'{"v": 1, "exit": 0, "stdout_bytes": 99, "stderr_bytes": 0}\n', "over the 10 bytes"),
        (b'{"v": 1, "exit": 0, "stdout_bytes": -1, "stderr_bytes": 0}\n', "wasn't one"),
        (b'{"v": 1, "exit": 0, "stdout_bytes": 1}\n', "wasn't one"),
        (b"", "without a reply"),
        (b"not json\n", "Expecting value"),
    ],
)
def test_a_bad_framed_reply_is_no_answer(broker_dir: Path, payload: bytes, why: str) -> None:
    sock = broker_dir / "raw.sock"
    t = _raw_server(sock, payload)
    with pytest.raises(broker.Unreachable, match=why):
        broker.call(str(sock), {"v": 1, "verb": "kb"}, timeout=5, cap=10)
    t.join(5)


def test_a_framed_reply_read_in_pieces(broker_dir: Path) -> None:
    sock = broker_dir / "raw.sock"
    t = _raw_server(sock, b'{"v": 1, "exit": 3, "stdout_bytes": 3, "stderr_bytes": 2}\nabcde')
    reply = broker.call(str(sock), {"v": 1, "verb": "kb"}, timeout=5, cap=10)
    assert (reply.exit, reply.out_bytes, reply.err_bytes) == (3, b"abc", b"de")
    t.join(5)


class _Color(enum.Enum):
    RED = "red"


_spelled: dict[str, Any] = {}
_root = typer.Typer()
_kb_app = typer.Typer()
_root.add_typer(_kb_app, name="kb")


@_kb_app.command("spell")
def _spell_cmd(
    names: list[str] = typer.Argument(None),  # noqa: B008
    color: _Color = typer.Option(_Color.RED, "--color"),  # noqa: B008
    tags: list[str] = typer.Option([], "--tag"),  # noqa: B008
    pair: tuple[str, str] = typer.Option((None, None), "--pair"),
    loud: bool = typer.Option(True, "--loud/--quiet"),
    left: str = typer.Option("x", "--left"),
) -> None:
    _spelled["argv"] = kb_broker.argv_of(get_current_context())


@_kb_app.command("count")
def _count_cmd(v: int = typer.Option(0, "-v", count=True)) -> None:
    kb_broker.argv_of(get_current_context())


def test_argv_of_spells_each_kind_of_parameter_back() -> None:
    argv = ["kb", "spell", "--color", "red", "--tag", "a", "--tag", "b", "--pair", "p", "q", "--quiet", "n"]
    r = runner.invoke(_root, argv)
    assert r.exit_code == 0, r.output
    assert _spelled["argv"] == (
        ("spell",),
        ["--color", "red", "--tag", "a", "--tag", "b", "--pair", "p", "q", "--quiet", "--", "n"],
    )
    r = runner.invoke(_root, ["kb", "count", "-vv"])
    assert isinstance(r.exception, kb_broker.NotHandedOver) and "counted option" in str(r.exception)
    assert kb_broker._spell(_Color.RED) == "red"

    class Odd:
        name = "odd"

    class Ctx:
        command_path = "scoutctl kb odd"
        command = type("C", (), {"params": [Odd()]})()
        params = {"odd": 1}

        def get_parameter_source(self, name: str) -> Any:
            from typer._click.core import ParameterSource

            return ParameterSource.COMMANDLINE

    with pytest.raises(kb_broker.NotHandedOver, match="can't spell parameter odd"):
        kb_broker.argv_of(Ctx())


def test_a_request_its_parser_cant_read_is_refused(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.main import get_command

    cmd = get_command(app).commands["kb"].commands["git"].commands["head"]  # type: ignore[attr-defined]

    def broken(*a: Any, **k: Any) -> Any:
        raise RuntimeError("parser broke")

    monkeypatch.setattr(type(cmd), "make_context", broken)
    result = kb_broker.run_verb(vault, {}, _req(["git", "head"], []), None, profile=None)
    assert result.exit == 2 and b"bad arguments" in result.stderr


def test_killing_falls_back_to_the_process_when_its_group_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    proc = subprocess.Popen(["/bin/sleep", "30"])

    def gone(*a: Any) -> None:
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", gone)
    kb_broker._kill_group(proc)
    assert proc.returncode is not None


def _waiting() -> bool:
    return False  # somebody still waits for the answer


def test_a_long_draft_is_checked_whole_while_the_caller_waits(vault: Path, tmp_path: Path) -> None:
    """More than a pipe holds, to a command that takes longer than one look at the caller to start reading."""
    from scout.kb.outbound import cmd_check_outbound

    env = {**os.environ, "SCOUT_READER": "autonomous"}
    draft = tmp_path / "draft.md"
    for end in ("All good.\n", "See [[sam]].\n"):  # what is held back is at the very end
        text = "Nothing to see here.\n" * 20_000 + end
        draft.write_text(text)
        req = _req(["check-outbound"], ["--surface", "slack", "--json", "--", "-"], stdin=text)
        got = kb_broker.run_verb(vault, env, req, "run-1", profile=None, timeout=60, gone=_waiting)
        here = cmd_check_outbound(vault, "autonomous", str(draft), "slack")
        assert got.exit == here.code and json.loads(got.stdout) == here.data, got.stderr
    assert got.exit != 0


def test_every_byte_of_the_input_reaches_a_command_that_reads_it_late(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("scout._spawn.python_module_argv", lambda *a: ["/bin/sh", "-c", "sleep 0.8; wc -c"])
    for size in (0, 1_000, 60_000, 300_000, kb_broker.MAX_STDIN_BYTES):
        req = _req(["check-outbound"], ["--surface", "slack", "--", "-"], stdin="x" * size)
        got = kb_broker.run_verb(vault, {}, req, None, profile=None, timeout=20, gone=_waiting)
        assert (got.exit, got.stdout.strip()) == (0, str(size).encode()), got.stderr


def test_a_long_drafts_check_is_stopped_when_its_caller_goes_away(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("scout._spawn.python_module_argv", lambda *a: ["/bin/sh", "-c", "sleep 60"])  # reads nothing
    req = _req(["check-outbound"], ["--surface", "slack", "--", "-"], stdin="x" * 300_000)
    began = time.monotonic()
    got = kb_broker.run_verb(
        vault, {}, req, None, profile=None, timeout=50, gone=lambda: time.monotonic() > began + 0.6
    )
    assert got.exit == 1 and b"nobody waits" in got.stderr and time.monotonic() - began < 20


def test_a_large_edit_finishes_though_its_caller_is_gone(vault: Path) -> None:
    ops = json.dumps([{"op": "append", "text": "A line of the large edit.\n" * 12_000 + "The last line.\n"}])
    env = {**os.environ, "SCOUT_READER": "autonomous"}
    req = _req(["edit"], ["--ops", "-", "--", PRIYA], stdin=ops)
    got = kb_broker.run_verb(vault, env, req, "run-1", profile=None, timeout=60, gone=lambda: True)
    assert got.exit == 0, got.stderr
    assert "The last line." in (vault / PRIYA).read_text()


def test_check_outbound_through_the_broker_answers_as_in_session(vault: Path, tmp_path: Path) -> None:
    from scout.kb.outbound import cmd_check_outbound

    env = {**os.environ, "SCOUT_READER": "autonomous"}
    for text, code in (("Weekly update: all good.\n", 0), ("Lunch with [[sam]] went well.\n", 1)):  # sam.md is private
        draft = tmp_path / "draft.md"
        draft.write_text(text)
        here = cmd_check_outbound(vault, "autonomous", str(draft), "slack")
        assert here.code == code
        req = _req(["check-outbound"], ["--surface", "slack", "--json", "--", "-"], stdin=text)
        result = kb_broker.run_verb(vault, env, req, "run-1", profile=None)
        assert result.exit == here.code and json.loads(result.stdout) == here.data, result.stderr


def test_edit_through_the_broker_writes_the_note(vault: Path) -> None:
    (vault / "scout-config.yaml").exists() or (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n")
    env = {**os.environ, "SCOUT_MODE": "dreaming", "SCOUT_READER": "autonomous"}
    ops = json.dumps([{"op": "append", "text": "BROKER-EDIT\n"}])
    result = kb_broker.run_verb(
        vault, env, _req(["edit"], ["--ops", "-", "--", PRIYA], stdin=ops), "run-1", profile=None
    )
    assert result.exit == 0, result.stderr
    assert "BROKER-EDIT" in (vault / PRIYA).read_text()


def test_check_outbound_reads_a_draft_from_stdin(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import io

    from scout.kb.outbound import cmd_check_outbound

    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(b"all good\n")))
    assert cmd_check_outbound(vault, "owner", "-", "slack").data == {"ok": True, "lines": []}


# -- the broker's profile --------------------------------------------------------------------------------------------


def test_a_broker_with_no_profile_refuses_kb_calls(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(kb_broker, "run_verb", lambda *a, **k: pytest.fail("ran without a profile"))
    reply = broker.Broker(vault=vault, env={}, run_id="run-9").handle(_req(["read"], ["--", PRIYA]))
    assert reply.exit == broker.EXIT_REFUSED and "kb read refused by the run broker: it has no profile" in reply.stderr


def test_serve_gives_the_broker_its_profile_beside_the_socket(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = tmp_path / "scout-broker.x"
    folder.mkdir(mode=0o700)
    b = broker.Broker(vault=tmp_path, env={})

    class Stop(Exception):
        pass

    def stop(*a: Any, **k: Any) -> None:
        raise Stop

    monkeypatch.setattr(broker, "sweep_stale", stop)
    with pytest.raises(Stop):
        broker.serve(tmp_path, folder, broker=b)
    assert b.kb_profile == folder / broker.KB_PROFILE


def test_a_kb_call_runs_inside_the_profile(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    profile = vault.parent / "kb.sb"
    profile.write_text("(version 1)\n(allow default)\n")
    seen: list[list[str]] = []
    real = subprocess.Popen

    def popen(cmd: list[str], **kw: Any) -> Any:
        seen.append(cmd)
        return real(cmd[3:], **kw)  # the command it wraps, run bare here: sandbox-exec is what's under test elsewhere

    monkeypatch.setattr(kb_broker.backend, "current", lambda: kb_broker.backend.SandboxExec())
    monkeypatch.setattr(subprocess, "Popen", popen)
    result = kb_broker.run_verb(vault, dict(os.environ), _req(["git", "head"], []), None, profile=profile)
    assert result.exit == 0, result.stderr
    assert seen[0][:3] == [str(kb_broker.backend.SANDBOX_EXEC), "-f", str(profile)]
    assert seen[0][3:6] == [seen[0][3], "-P", "-m"]


@pytest.mark.parametrize("how", ["missing", "no sandbox"])
def test_a_kb_call_it_cant_sandbox_is_refused(vault: Path, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    profile = vault.parent / "kb.sb"
    if how == "no sandbox":
        profile.write_text("(version 1)\n")
        monkeypatch.setattr(kb_broker.backend, "current", lambda: kb_broker.backend.NoSandbox("linux"))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("ran outside the sandbox"))
    result = kb_broker.run_verb(vault, {}, _req(["read"], ["--", PRIYA]), None, profile=profile)
    assert (
        result.exit == 2 and b"kb read refused by the run broker: it can't run it in the run's sandbox" in result.stderr
    )


def test_the_saved_profile_is_the_runs_text_owner_only(tmp_path: Path) -> None:
    broker.save_kb_profile(tmp_path, "(version 1)\n;; first\n")
    broker.save_kb_profile(tmp_path, "(version 1)\n;; second\n")  # a retry replaces it
    saved = tmp_path / broker.KB_PROFILE
    assert saved.read_text() == "(version 1)\n;; second\n" and (saved.stat().st_mode & 0o777) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == [broker.KB_PROFILE]
    with pytest.raises(broker.BrokerError, match="couldn't be saved"):
        broker.save_kb_profile(tmp_path / "gone", "x")


def test_build_profile_saves_exactly_the_text_the_run_gets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.sandbox import profile as sbx

    monkeypatch.setattr(broker, "helper_has_client", lambda v: True)
    monkeypatch.setattr(broker, "wait_for", lambda *a, **k: True)
    monkeypatch.setattr(sbx, "self_test", lambda text: None)
    monkeypatch.setattr(broker, "python_starts", lambda *a, **k: None)
    monkeypatch.setattr(sbx, "broker_rules", lambda *a, **k: [])
    text = broker.build_profile(tmp_path, tmp_path, "(version 1)\n(allow default)\n", {})
    assert (tmp_path / broker.KB_PROFILE).read_text() == text


@pytest.mark.parametrize(
    ("path", "name"),
    [(["read"], "kb read"), (["git", "show"], "kb git show"), ("read", "kb"), (["a\nb"], "kb"), ([], "kb")],
)
def test_the_broker_names_the_verb(path: Any, name: str) -> None:
    assert kb_broker.verb_name(path) == name


# -- input ------------------------------------------------------------------------------------------------------------


def test_edit_operations_that_arent_utf8_are_refused_here(sent: Sent) -> None:
    r = runner.invoke(
        app, ["kb", "edit", PRIYA, "--ops", "-"], input=b'[{"op": "append", "text": "\xff"}]',
        env={broker.ENV_SOCKET: "/tmp/fake.sock"},
    )  # fmt: skip
    assert r.exit_code == 2 and "isn't UTF-8 text" in r.stderr and sent.reqs == []


def test_a_draft_that_isnt_utf8_is_refused_here(sent: Sent, tmp_path: Path) -> None:
    (tmp_path / "d.md").write_bytes(b"caf\xe9\n")
    r = invoke("check-outbound", str(tmp_path / "d.md"), "--surface", "slack")
    assert r.exit_code == 2 and "isn't UTF-8 text" in r.stderr and sent.reqs == []


def test_a_schema_is_refused_in_a_brokered_call_whatever_the_parser_saw(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scout.kb import read as kb_read
    from scout.kb.read import UsageError

    monkeypatch.setenv(read_log.ENV_RUN, "run-1")
    for call in (
        lambda: kb_read.load_graph(vault, "autonomous", schema="/etc/x.yaml"),
        lambda: kb_read._open_cmd_backend(vault, "autonomous", schema="/etc/x.yaml"),
    ):
        with pytest.raises(UsageError, match="--schema is refused"):
            call()


# -- what a brokered verb serves -------------------------------------------------------------------------------------

AGENT_TEXT = ".scout-inbox/agents/d1/01J000.json"


def _agent_text(vault: Path) -> None:
    (vault / AGENT_TEXT).parent.mkdir(parents=True, exist_ok=True)
    (vault / AGENT_TEXT).write_text('{"text": "AGENT-PROPOSAL-TEXT"}\n')


@pytest.mark.parametrize(
    ("path", "argv"),
    [
        (["read"], ["--", AGENT_TEXT]),
        (["search"], ["--glob", ".scout-inbox/agents/**", "--", "AGENT-PROPOSAL"]),
        (["files"], ["--glob", ".scout-inbox/agents/**"]),
        (["stat"], ["--", AGENT_TEXT]),
    ],
)
def test_no_brokered_verb_serves_the_agent_text_folder(vault: Path, path: list[str], argv: list[str]) -> None:
    _agent_text(vault)
    env = {**os.environ, "SCOUT_READER": "autonomous", "SCOUT_MODE": "dreaming"}
    result = kb_broker.run_verb(vault, env, _req(path, argv), "run-1", profile=None)
    assert b"AGENT-PROPOSAL-TEXT" not in result.stdout + result.stderr
    if path in (["read"], ["stat"]):  # the path asked for, refused by name
        assert result.exit == 3 and b"not visible to autonomous" in result.stdout
    else:
        assert AGENT_TEXT.encode() not in result.stdout


def test_the_owner_still_reads_the_agent_text_folder(vault: Path) -> None:
    from scout.kb.read import read_file

    _agent_text(vault)
    assert b"AGENT-PROPOSAL-TEXT" in read_file(vault, "owner", AGENT_TEXT)[1]


def _edit(vault: Path, rel: str, ops: list[dict[str, Any]]) -> kb_broker.Result:
    (vault / "scout-config.yaml").exists() or (vault / "scout-config.yaml").write_text("user:\n  name: Alex\n")
    env = {**os.environ, "SCOUT_MODE": "dreaming", "SCOUT_READER": "autonomous"}
    req = _req(["edit"], ["--ops", "-", "--", rel], stdin=json.dumps(ops))
    return kb_broker.run_verb(vault, env, req, "run-1", profile=None)


def test_a_brokered_edit_of_a_protected_file_is_refused(vault: Path) -> None:
    (vault / "CLAUDE.md").write_text("# brain\n")
    result = _edit(vault, "CLAUDE.md", [{"op": "append", "text": "x\n"}])
    assert result.exit != 0 and (vault / "CLAUDE.md").read_text() == "# brain\n", result.stdout


def test_a_brokered_edit_of_an_unaccepted_agent_note_is_refused(vault: Path) -> None:
    rel = "knowledge-base/from-agents/d1/01J000.md"
    (vault / rel).parent.mkdir(parents=True)
    (vault / rel).write_text("---\nsource: delegate:d1\n---\nproposed\n")
    result = _edit(vault, rel, [{"op": "append", "text": "x\n"}])
    assert result.exit != 0 and (vault / rel).read_text().endswith("proposed\n")


def test_a_brokered_edit_that_widens_a_label_is_refused(vault: Path) -> None:
    rel = "knowledge-base/people/sam.md"
    before = (vault / rel).read_text()
    result = _edit(vault, rel, [{"op": "frontmatter", "field": "visibility", "value": "normal"}])
    assert result.exit == 3 and b"privacy label" in result.stdout and (vault / rel).read_text() == before


def test_a_brokered_edit_through_a_symlink_out_of_the_vault_is_refused(vault: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.md"
    outside.write_text("outside\n")
    (vault / "knowledge-base/people/out.md").symlink_to(outside)
    result = _edit(vault, "knowledge-base/people/out.md", [{"op": "append", "text": "x\n"}])
    assert result.exit != 0 and outside.read_text() == "outside\n"


def test_the_saved_profile_never_has_the_run_only_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The note-read rules go after the saved text, on the run's copy alone: a kb call must still read notes."""
    from scout.sandbox import profile as sbx

    tested: list[str] = []
    monkeypatch.setattr(broker, "helper_has_client", lambda v: True)
    monkeypatch.setattr(broker, "wait_for", lambda *a, **k: True)
    monkeypatch.setattr(sbx, "self_test", lambda text: tested.append(text))
    monkeypatch.setattr(broker, "python_starts", lambda *a, **k: None)
    monkeypatch.setattr(sbx, "broker_rules", lambda *a, **k: [])
    monkeypatch.setattr(broker, "run_only_rules", lambda v, e: ";; RUN-ONLY-SENTINEL\n")
    text = broker.build_profile(tmp_path, tmp_path, "(version 1)\n(allow default)\n", {})
    saved = (tmp_path / broker.KB_PROFILE).read_text()
    assert text == saved + ";; RUN-ONLY-SENTINEL\n" and "RUN-ONLY-SENTINEL" not in saved
    assert tested == [text]  # the run's whole text is what's self-tested


def test_no_run_only_rules_yet(tmp_path: Path) -> None:
    assert broker.run_only_rules(tmp_path, {}) == ""
