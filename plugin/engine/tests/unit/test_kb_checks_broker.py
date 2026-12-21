"""``kb lint``, ``kb check-fact-check`` and the hooks' label questions through the run broker
(scout.sandbox.kb_broker, scout.kb.hook_labels), and what they do when a note or a folder can't be read."""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import io
import json
import os
from pathlib import Path
from typing import Any

import pytest

from scout.cli import app
from scout.hooks import kb_read_gate, kb_read_label
from scout.kb import hook_labels, unaccepted
from scout.kb.privacy import load_policy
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

    def call(_sock: str, req: dict[str, Any], *, timeout: float, cap: int = 0) -> broker.Reply:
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
    real = Path.open

    def refused(self: Path, *args: Any, **kw: Any) -> Any:
        if "knowledge-base" in self.parts and self.suffix == ".md":
            raise PermissionError(1, "Operation not permitted", str(self))
        return real(self, *args, **kw)

    monkeypatch.setattr(Path, "open", refused)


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
             ["check-fact-check", "--context", "/x"]],
)  # fmt: skip
def test_a_served_call_refuses_them_itself_too(vault: Path, monkeypatch: pytest.MonkeyPatch, args: list[str]) -> None:
    env = {kb_broker.ENV_RUN: "r1", "SCOUT_DATA_DIR": str(vault)}
    r = runner.invoke(app, ["kb", *args], env=env)
    assert r.exit_code == 2 and "refused in a call a run's broker runs" in r.stderr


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
