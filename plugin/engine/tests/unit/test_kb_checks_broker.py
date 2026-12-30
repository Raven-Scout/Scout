"""``kb lint``, ``kb check-fact-check`` and the hooks' label questions through the run broker
(scout.sandbox.kb_broker, scout.kb.hook_labels), and what they do when a note or a folder can't be read."""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import os
import socket
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from scout import safe_write
from scout.cli import app
from scout.hooks import kb_read_gate, kb_read_label
from scout.kb import hook_labels, unaccepted
from scout.kb.privacy import load_policy, read_head
from scout.sandbox import broker, kb_broker
from tests.unit import unaccepted_vault_helpers as agent_notes
from tests.unit.privacy_vault_helpers import git
from tests.unit.test_kb_broker import PRIYA, Sent, _req, built, invoke, runner, sent, vault  # noqa: F401
from tests.unit.unaccepted_vault_helpers import NOTE, accept, build_unaccepted_vault

PRIVATE = "knowledge-base/personal/task-renew-permit.md"
RUN = {"SCOUT_MODE": "dreaming", "SCOUT_READER": "autonomous"}
pytestmark = pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")


@pytest.fixture
def in_run(sent: Sent, vault: Path, monkeypatch: pytest.MonkeyPatch) -> Sent:
    """This process is a sandboxed run's, in its own vault, with a broker."""
    monkeypatch.chdir(vault)
    for key in ("GIT_INDEX_FILE", "GIT_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    return sent


def _served(vault: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """The broker's answer to each request, from the real command over ``vault``, as a call the hooks make gets it."""
    asked: list[dict[str, Any]] = []

    def call(_sock: str, req: dict[str, Any], *, timeout: float, cap: int = 0, total: bool = False) -> broker.Reply:
        asked.append(req)
        res = kb_broker.run_verb(vault, {**os.environ, **RUN}, req, "r1", profile=None)
        return broker.Reply(res.exit, out_bytes=res.stdout, err_bytes=res.stderr)

    monkeypatch.setattr(broker, "call", call)
    monkeypatch.setattr(broker, "_sandboxed", lambda: True)
    monkeypatch.setenv(broker.ENV_SOCKET, "/tmp/fake.sock")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    return asked


def _refuse_here(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every note is refused to this process, as a run's sandbox would; the broker's process still reads them."""

    def refuse(owner: Any, name: str) -> None:
        real = getattr(owner, name)

        def refused(path: Path, *args: Any, **kw: Any) -> Any:
            if "knowledge-base" in path.parts and path.suffix == ".md":
                raise PermissionError(1, "Operation not permitted", str(path))
            return real(path, *args, **kw)

        monkeypatch.setattr(owner, name, refused)

    refuse(Path, "open")
    refuse(safe_write, "open_read")


# -- kb lint ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "argv"),
    [
        ([], []),
        (["--staged"], ["--staged"]),
        (["--report", "--top", "5"], ["--report", "--top", "5"]),
        (["--lossless-rev", "HEAD", "--lossless-path", PRIYA], ["--lossless-rev", "HEAD", "--lossless-path", PRIYA]),
    ],
)
def test_lint_of_the_runs_vault_goes_through_the_broker(in_run: Sent, args: list[str], argv: list[str]) -> None:
    r = invoke("lint", *args)
    assert r.exit_code == 0, r.output
    assert [(q["path"], q["argv"]) for q in in_run.reqs] == [(["lint"], argv)]


def test_lint_in_a_git_hook_runs_where_git_started_it(in_run: Sent, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_INDEX_FILE", ".git/index.lock")  # the commit's own index, which the broker can't see
    assert invoke("lint", "--staged").exit_code == 0
    assert in_run.reqs == []


def test_lint_of_another_repository_runs_here(in_run: Sent, tmp_path: Path) -> None:
    other = tmp_path / "other"
    other.mkdir()
    git(other, "init", "-q")
    r = invoke("lint", "--report", "--repo", str(other))
    assert r.exit_code == 0 and "over budget" in r.output and in_run.reqs == []


def test_lint_outside_a_run_asks_no_broker(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(broker, "call", lambda *a, **k: pytest.fail("asked the broker"))
    r = runner.invoke(app, ["kb", "lint", "--report", "--repo", str(vault)])
    assert r.exit_code == 0 and "over budget" in r.output


def test_the_broker_runs_lints_report(vault: Path) -> None:
    res = kb_broker.run_verb(vault, {**os.environ, **RUN}, _req(["lint"], ["--report"]), "r1", profile=None)
    assert res.exit == 0 and b"over budget" in res.stdout, res


@pytest.mark.parametrize(
    ("path", "argv", "why"),
    [
        (["lint"], ["--lossless-rev", "HEAD~1", "--lossless-path", PRIYA], "--lossless-rev is refused: in a run"),
        (["lint"], ["--lossless-rev=--output=x", "--lossless-path", PRIYA], "--lossless-rev is refused"),
        (["lint"], ["--report", "--repo", "/"], "--repo is refused"),
        (["check-fact-check"], ["--data-dir", "/"], "--data-dir is refused"),
        (["check-fact-check"], ["--context", "x.json"], "--context is refused"),
    ],
)
def test_the_broker_refuses_what_it_holds_fixed(vault: Path, path: list[str], argv: list[str], why: str) -> None:
    res = kb_broker.run_verb(vault, {**os.environ, **RUN}, _req(path, argv), "r1", profile=None)
    assert res.exit == 2 and why in res.stderr.decode()


def test_the_lossless_check_against_head_runs_in_the_broker(vault: Path) -> None:
    argv = ["--lossless-rev", "HEAD", "--lossless-path", PRIYA]
    res = kb_broker.run_verb(vault, {**os.environ, **RUN}, _req(["lint"], argv), "r1", profile=None)
    assert res.exit == 0 and b"lossless: 0 tokens missing" in res.stdout, res


@pytest.mark.parametrize(
    "args", [["lint", "--report", "--repo", "/"], ["check-fact-check", "--data-dir", "/"],
             ["check-fact-check", "--context", "/x"],
             ["lint", "--lossless-rev", "HEAD~1", "--lossless-path", PRIYA],
             ["lint", "--lossless-rev", "", "--lossless-path", PRIYA]],
)  # fmt: skip
def test_a_served_call_refuses_them_itself_too(vault: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]) -> None:
    env = {kb_broker.ENV_RUN: "r1", "SCOUT_DATA_DIR": str(vault)}
    r = runner.invoke(app, ["kb", *args], env=env)
    assert r.exit_code == 2 and "refused in a call a run's broker runs" in r.stderr


def test_a_served_lossless_check_against_head_still_runs(vault: Path) -> None:
    env = {kb_broker.ENV_RUN: "r1", "SCOUT_DATA_DIR": str(vault)}
    args = ["kb", "lint", "--lossless-rev", "HEAD", "--lossless-path", PRIYA]
    cwd = os.getcwd()
    os.chdir(vault)
    try:
        r = runner.invoke(app, args, env=env)
    finally:
        os.chdir(cwd)
    assert r.exit_code == 0 and "0 tokens missing" in r.stdout, r.output


@pytest.mark.parametrize("path", ["../../etc", "knowledge-base/no-such.md", "knowledge-base/blob.md"])
def test_a_lossless_path_with_no_old_text_is_refused_in_words(vault: Path, path: str) -> None:
    (vault / "knowledge-base" / "blob.md").write_bytes(b"\xff\xfe\x00")
    git(vault, "add", "knowledge-base/blob.md")
    git(vault, "commit", "-qm", "blob")
    r = runner.invoke(app, ["kb", "lint", "--repo", str(vault), "--lossless-rev", "HEAD", "--lossless-path", path])
    assert r.exit_code == 2 and r.stderr.strip() == f"--lossless-path: HEAD has no text file {path}"


# -- kb check-fact-check ----------------------------------------------------------------------------------------------


def test_the_fact_check_of_the_runs_vault_goes_through_the_broker(in_run: Sent, vault: Path) -> None:
    """The phase names the vault; the broker knows it, so the path isn't sent. Nor is its default context."""
    context = vault / ".scout-cache" / "session-context.json"
    r = invoke("check-fact-check", "--data-dir", str(vault), "--context", str(context), "--skipped", "no source up")
    assert r.exit_code == 0, r.output
    assert [(q["path"], q["argv"]) for q in in_run.reqs] == [(["check-fact-check"], ["--skipped", "no source up"])]


def test_another_context_is_sent_for_the_broker_to_refuse(in_run: Sent, vault: Path) -> None:
    invoke("check-fact-check", "--context", str(vault / "mine.json"))
    assert in_run.reqs[0]["argv"] == ["--context", str(vault / "mine.json")]


def test_the_fact_check_of_another_vault_runs_here(in_run: Sent, tmp_path: Path) -> None:
    r = invoke("check-fact-check", "--data-dir", str(tmp_path), "--date", "2026-12-20")
    assert r.exit_code == 2 and "cannot check" in r.output and in_run.reqs == []


def test_the_broker_runs_the_fact_check(vault: Path) -> None:
    cache = vault / ".scout-cache"
    cache.mkdir(exist_ok=True)
    row = {"path": PRIYA, "changed": "2026-12-19", "visibility": "normal"}
    (cache / "session-context.json").write_text(
        json.dumps({"generated_at": "2026-12-20T09:00", "fact_check_targets": [row]})
    )
    req = _req(["check-fact-check"], ["--date", "2026-12-20"])
    res = kb_broker.run_verb(vault, {**os.environ, **RUN}, req, "r1", profile=None)
    assert res.exit == 1 and f"· {PRIYA}" in res.stdout.decode(), res


# -- a check that takes too long --------------------------------------------------------------------------------------

BASH_MAX_S = 600  # the longest a session lets one command run (Claude Code's own maximum)


@pytest.mark.parametrize(
    "call", [["lint"], ["lint", "--report"], ["lint", "--lossless-rev", "HEAD", "--lossless-path", PRIYA],
             ["check-fact-check"]],
)  # fmt: skip
def test_a_check_that_is_stopped_never_looks_like_a_result(
    vault: Path, monkeypatch: pytest.MonkeyPatch, call: list[str]
) -> None:
    verb = kb_broker.ALLOWED[(call[0],)]
    monkeypatch.setitem(kb_broker.ALLOWED, (call[0],), dataclasses.replace(verb, timeout=0.05))
    _served(vault, monkeypatch)
    monkeypatch.chdir(vault)
    for key in ("GIT_INDEX_FILE", "GIT_DIR"):
        monkeypatch.delenv(key, raising=False)
    r = runner.invoke(app, ["kb", *call])
    assert r.exit_code == 1 and r.stdout == ""
    assert r.stderr == f"kb {call[0]}: NOT FINISHED, stopped after 0 s. It has no result, good or bad.\n"


@pytest.mark.parametrize("call", [["lint", "--report"], ["check-fact-check"], ["read", PRIYA]])
def test_the_run_waits_longer_than_the_broker_lets_the_command_run(in_run: Sent, call: list[str]) -> None:
    invoke(*call)
    limit = kb_broker.CHECK_TIMEOUT_S if call[0] != "read" else kb_broker.TIMEOUT_S
    assert kb_broker.ALLOWED[(call[0],)].timeout == limit
    assert in_run.timeouts == [limit + kb_broker.CLIENT_SLACK_S] and in_run.timeouts[0] < BASH_MAX_S


# -- the hooks' labels ------------------------------------------------------------------------------------------------


def _read_label(vault: Path, rel: str) -> str:
    payload = {"tool_name": "Read", "tool_input": {"file_path": str(vault / rel)}, "cwd": str(vault)}
    out = kb_read_label.run(stdin=io.StringIO(json.dumps(payload)), env=RUN)
    assert out is not None
    return str(out["hookSpecificOutput"]["additionalContext"])


def test_a_note_the_hook_can_read_is_labelled_here(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _served(vault, monkeypatch)
    assert f"{PRIYA} is normal" in _read_label(vault, PRIYA) and asked == []


def test_a_note_the_hook_is_refused_is_labelled_by_the_broker(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    here = {rel: _read_label(vault, rel) for rel in (PRIYA, PRIVATE)}
    asked = _served(vault, monkeypatch)
    _refuse_here(monkeypatch)
    assert {rel: _read_label(vault, rel) for rel in here} == here  # word for word
    assert [q["argv"] for q in asked] == [["--json", "--", PRIYA], ["--json", "--", PRIVATE]]


@pytest.mark.parametrize(
    "answer",
    [
        broker.Unreachable("gone"),
        broker.Reply(1, "kb failed [busy]\n"),
        broker.Reply(0, out_bytes=b"not json"),
        broker.Reply(0, out_bytes=b'{"denied": true}'),
        broker.Reply(0, out_bytes=b'{"private": 0, "why": "x", "mark": null, "unaccepted": 0, "visible": 1}'),
    ],
)
def test_no_label_from_the_broker_is_private(
    vault: Path, monkeypatch: pytest.MonkeyPatch, answer: broker.Reply | Exception
) -> None:
    _served(vault, monkeypatch)
    monkeypatch.setattr(broker, "call", Sent(answer))
    _refuse_here(monkeypatch)
    assert "could not label" in _read_label(vault, PRIYA) and "[private]" in _read_label(vault, PRIYA)


def test_a_reader_that_isnt_a_full_one_gets_no_label(vault: Path) -> None:
    env = {**os.environ, "SCOUT_READER": "agent:person:alex@example.com"}
    res = kb_broker.run_verb(vault, env, _req(["label"], ["--", PRIVATE]), "r1", profile=None)
    assert json.loads(res.stdout) == {"denied": True}


def test_a_front_pages_notes_come_from_the_broker_too(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    folder = vault / "knowledge-base" / "projects" / "gizmo"
    (folder / "knowledge").mkdir(parents=True)
    (folder / "gizmo.md").write_text("---\ntitle: Gizmo\n---\n\n# Gizmo\n")
    (folder / "knowledge" / "plan.md").write_text("---\ntitle: Plan\nas_of: 2026-12-01\n---\n\n# Plan\n")
    front = "knowledge-base/projects/gizmo/gizmo.md"
    asked = _served(vault, monkeypatch)
    here = hook_labels.project_knowledge_notes(vault, front, "autonomous")
    assert here == [{"path": f"{front[:-8]}knowledge/plan.md", "as_of": "2026-12-01", "visibility": "normal"}]
    assert asked == []
    _refuse_here(monkeypatch)
    assert hook_labels.project_knowledge_notes(vault, front, "autonomous") == here and len(asked) == 1
    for bad in (b"{}", b"[1]"):
        monkeypatch.setattr(broker, "call", Sent(broker.Reply(0, out_bytes=bad)))
        with pytest.raises(hook_labels.Unavailable):
            hook_labels.project_knowledge_notes(vault, front, "autonomous")
    monkeypatch.setattr(broker, "call", Sent(broker.Reply(0, out_bytes=b"null")))
    assert hook_labels.project_knowledge_notes(vault, front, "autonomous") is None


def test_a_note_is_read_from_a_regular_file_only(vault: Path) -> None:
    pipe = "knowledge-base/people/pipe.md"
    os.mkfifo(vault / pipe)
    start = time.monotonic()
    assert read_head(vault / pipe) == (None, True) and not hook_labels._refused(vault / pipe)
    res = kb_broker.run_verb(vault, {**os.environ, **RUN}, _req(["label"], ["--", pipe]), "r1", profile=None)
    assert res.exit == 0 and json.loads(res.stdout)["private"] is True, res
    assert time.monotonic() - start < 60  # the verb's own limit is 120 s


def _slow_broker(monkeypatch: pytest.MonkeyPatch, folder: Path, seconds: float) -> threading.Thread:
    """A broker that keeps sending its reply for ``seconds``, a byte at a time, and then finishes it."""
    monkeypatch.chdir(folder)  # a socket's path has a length limit
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind("s")
    srv.listen(1)

    def answer() -> None:
        with srv, contextlib.suppress(OSError):  # the client may be gone
            conn, _ = srv.accept()
            with conn:
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    conn.sendall(b" ")
                    time.sleep(0.05)
                conn.sendall(b'{"v": 1, "exit": 0, "stdout_bytes": 5, "stderr_bytes": 0}\ndone\n')

    t = threading.Thread(target=answer, daemon=True)
    t.start()
    return t


def test_a_hooks_question_has_one_limit_for_the_whole_answer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t = _slow_broker(monkeypatch, tmp_path, 3)
    monkeypatch.setattr(hook_labels, "TIMEOUT_S", 0.5)
    start = time.monotonic()
    with pytest.raises(hook_labels.Unavailable):
        hook_labels._ask({broker.ENV_SOCKET: "s"}, ["--json", "--", PRIYA])
    assert time.monotonic() - start < 3
    t.join(10)


def test_a_command_that_keeps_sending_past_the_hooks_limit_finishes(
    vault: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hooks' limit is theirs alone: a run's own call may send for longer, and is never cut off for it."""
    seconds = hook_labels.TIMEOUT_S + 0.5
    t = _slow_broker(monkeypatch, tmp_path, seconds)
    for key in ("GIT_INDEX_FILE", "GIT_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(broker, "_sandboxed", lambda: True)
    monkeypatch.setenv(broker.ENV_SOCKET, "s")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(vault))
    start = time.monotonic()
    r = runner.invoke(app, ["kb", "lint", "--report", "--repo", str(vault)])
    assert (r.exit_code, r.stdout) == (0, "done\n"), r.output
    assert time.monotonic() - start >= seconds
    t.join(10)


def test_a_reply_may_take_longer_than_one_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    t = _slow_broker(monkeypatch, tmp_path, 1.5)
    assert broker.call("s", {"v": broker.PROTOCOL, "verb": "kb"}, timeout=1, cap=10).out_bytes == b"done\n"
    t.join(10)


# -- an agent's note the owner hasn't accepted ----------------------------------------------------------------------


@pytest.fixture
def agents(tmp_path: Path) -> Path:
    return build_unaccepted_vault(tmp_path / "agents").resolve()


def _gate_read(vault: Path, rel: str, tool: str = "Read", **tool_input: str) -> str | None:
    given = tool_input or {"file_path": str(vault / rel)}
    return kb_read_gate.decide(
        {"tool_name": tool, "tool_input": given, "cwd": str(vault)}, reader="autonomous", env=RUN
    )


def test_the_gate_asks_the_broker_about_an_agents_note(agents: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked = _served(agents, monkeypatch)
    _refuse_here(monkeypatch)
    assert "until the owner accepts it" in " ".join((_gate_read(agents, NOTE) or "").split())
    _accept(agents)
    assert _gate_read(agents, NOTE) is None
    assert len(asked) == 2 and _gate_read(agents, agent_notes.LINKED) is None and len(asked) == 2  # only of such a note


def _accept(vault: Path) -> None:
    """:func:`accept`, without :meth:`Path.open`, which this process is refused here."""
    with open(vault / NOTE, encoding="utf-8") as f:
        text = f.read()
    with open(vault / NOTE, "w", encoding="utf-8") as f:
        f.write(text.replace("accepted_at: null", "accepted_at: 2026-12-12T09:00:00+00:00"))


def test_a_note_hidden_from_the_run_gets_no_more_than_that(agents: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    res = kb_broker.run_verb(agents, {**os.environ, **RUN}, _req(["label"], ["--", NOTE]), "r1", profile=None)
    assert json.loads(res.stdout) == {"unaccepted": True, "visible": False}
    _served(agents, monkeypatch)
    _refuse_here(monkeypatch)
    text = _read_label(agents, NOTE)  # what the label hook says, should such a read ever go through
    assert "[private] (hidden from this session)" in text and "the owner hasn't accepted" in text
    _accept(agents)
    res = kb_broker.run_verb(agents, {**os.environ, **RUN}, _req(["label"], ["--", NOTE]), "r1", profile=None)
    assert json.loads(res.stdout)["visible"] is True and "why" in json.loads(res.stdout)


def test_an_agents_note_is_read_from_a_regular_file_only(agents: Path) -> None:
    pipe = f"{NOTE.rpartition('/')[0]}/pipe.md"
    os.mkfifo(agents / pipe)
    assert pipe in unaccepted.unaccepted_paths(agents, "autonomous")
    assert unaccepted.unaccepted_keys(agents, "autonomous")


def test_with_no_answer_the_gate_refuses_an_agents_note(agents: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    accept(agents)
    _served(agents, monkeypatch)
    _refuse_here(monkeypatch)
    monkeypatch.setattr(broker, "call", Sent(broker.Unreachable("gone")))
    assert _gate_read(agents, NOTE) is not None


def _refuse_listing(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    real = os.scandir

    def refused(path: Any = ".") -> Any:
        if Path(os.fspath(path)).is_relative_to(folder):
            raise PermissionError(1, "Operation not permitted", str(path))
        return real(path)

    monkeypatch.setattr(os, "scandir", refused)


def test_a_folder_that_cant_be_listed_counts_as_there(agents: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    accept(agents)
    listed = unaccepted.agent_folders(agents)
    _refuse_listing(monkeypatch, agents / "knowledge-base")
    assert unaccepted.agent_folders(agents) == listed
    with pytest.raises(unaccepted.Unlistable):
        unaccepted.unaccepted_paths(agents, "autonomous", load_policy(agents))
    assert unaccepted.unaccepted_paths(agents, "owner") == frozenset()
    may = unaccepted.may_hold_unaccepted
    assert may(agents, "autonomous") and may(agents, "autonomous", "knowledge-base/")
    assert may(agents, "autonomous", "Knowledge-Base/from-agents/agnes")
    assert not may(agents, "autonomous", "knowledge-base/people") and not may(agents, "autonomous", "action-items")
    assert not may(agents, "owner")


@pytest.mark.parametrize(("ignores_case", "there"), [(True, False), (False, True)])
def test_a_missing_folder_in_a_kb_that_cant_be_listed(
    vault: Path, monkeypatch: pytest.MonkeyPatch, ignores_case: bool, there: bool
) -> None:
    """Its own name is missing, but on a disk that tells letter case apart it could be there in another one."""
    _refuse_listing(monkeypatch, vault / "knowledge-base")
    monkeypatch.setattr(unaccepted, "_ignores_case", lambda _p: ignores_case)
    assert bool(unaccepted.agent_folders(vault)) is there


def test_the_disk_says_whether_it_ignores_case(tmp_path: Path) -> None:
    (tmp_path / "Abc").mkdir()
    if (tmp_path / "abc").exists():
        assert unaccepted._ignores_case(tmp_path) is True
    else:
        assert unaccepted._ignores_case(tmp_path) is False
    assert unaccepted._ignores_case(tmp_path / "gone") is False


def test_the_vaults_listing_says_what_may_be_hidden(agents: Path) -> None:
    may = unaccepted.may_hold_unaccepted
    assert may(agents, "autonomous") and not may(agents, "autonomous", "knowledge-base/people")
    for rel in (NOTE, agent_notes.BROKEN):
        (agents / rel).unlink()
    assert not may(agents, "autonomous")
