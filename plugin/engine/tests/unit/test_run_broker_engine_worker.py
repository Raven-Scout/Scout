"""The run broker answers an engine clone or push in a worker thread (scout.sandbox.broker.serve): the run's other
requests are answered meanwhile, a second clone or push is answered at once as busy, and a broker that stops while
one runs stops its git, with everything git started, instead of making the wrapper wait for it."""

# ruff: noqa: F811 - the fixtures imported below are named by the tests that take them

from __future__ import annotations

import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from scout.sandbox import broker, engine_push
from tests._waits import has_text
from tests.unit.test_run_broker_inprocess import broker_dir, keep_signals, vault  # noqa: F401 - the fixtures


class Slow(broker.Broker):
    """A broker whose engine clone waits until the test lets it go (or runs ``work``)."""

    entered: threading.Event
    gate: threading.Event
    work: Any = None

    def engine_clone(self, req: Any) -> broker.Reply:
        self.engine_clones += 1
        self.entered.set()
        if self.work is not None:
            return self.work()
        self.gate.wait(30)
        return broker.Reply(0, "engine clone: made\n")


def _slow(vault: Path, broker_dir: Path, work: Any = None) -> Slow:
    b = Slow(vault=vault, env=dict(os.environ), run_id=broker_dir.name)
    b.entered, b.gate, b.work = threading.Event(), threading.Event(), work
    return b


def _serve(vault: Path, broker_dir: Path, b: broker.Broker, client: Any) -> tuple[int, float]:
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
    started = time.monotonic()
    code = broker.serve(vault, broker_dir, parent=parent.pid, broker=b)
    took = time.monotonic() - started
    t.join(30)
    return code, took


def _req(verb: str) -> dict[str, Any]:
    return {"v": broker.PROTOCOL, "verb": verb, "name": "tidy-wrap"}


def test_other_requests_are_answered_while_a_clone_runs(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    b = _slow(vault, broker_dir)
    got: dict[str, Any] = {}

    def client(sock: str) -> None:
        cloning = threading.Thread(target=lambda: got.update(clone=broker.call(sock, _req("engine_clone"), timeout=60)))
        cloning.start()
        assert b.entered.wait(20)
        got["ping"] = broker.call(sock, {"v": broker.PROTOCOL, "verb": "ping"}, timeout=10)
        got["push"] = broker.call(sock, _req("engine_push"), timeout=10)
        got["clone_again"] = broker.call(sock, _req("engine_clone"), timeout=10)
        assert cloning.is_alive()  # still waiting: the ping and the busy answers came first
        b.gate.set()
        cloning.join(30)

    assert _serve(vault, broker_dir, b, client)[0] == 0
    assert got["ping"].stdout == "pong"
    assert (got["push"].exit, got["clone_again"].exit) == (1, 1)
    assert got["push"].stderr.startswith("engine push failed [busy]:")
    assert got["clone_again"].stderr.startswith("engine clone failed [busy]:")
    assert got["clone"].exit == 0
    assert b.engine_clones == 1  # a busy answer is never counted against the run
    assert not b.engine_slot.locked()


def _fake_git(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """A git that starts a child, writes its pid and waits on it: what a clone's transport looks like."""
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    pidfile = tmp_path / "child.pid"
    (bin_ / "git").write_text(f"#!/bin/sh\n/bin/sleep 60 &\necho $! > {pidfile}\nwait\n")
    (bin_ / "git").chmod(0o755)
    return {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": os.environ["HOME"]}, pidfile


def _gone(pidfile: Path) -> bool:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if pidfile.exists() and pidfile.read_text().strip():
            try:
                os.kill(int(pidfile.read_text()), 0)
            except ProcessLookupError:
                return True
        time.sleep(0.1)
    return False


def test_a_broker_that_stops_mid_clone_stops_its_git(
    vault: Path, broker_dir: Path, keep_signals: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(broker, "PARENT_POLL_S", 0.2)
    env, pidfile = _fake_git(tmp_path)
    outcome: dict[str, Any] = {}

    def clone() -> broker.Reply:
        try:
            engine_push.Git(env).run("clone", timeout=120)
        except engine_push.Refusal as r:
            outcome["refusal"] = r.reason
        return broker.Reply(1, "stopped\n")

    b = _slow(vault, broker_dir, work=clone)

    def client(sock: str) -> None:
        threading.Thread(target=lambda: broker.call(sock, _req("engine_clone"), timeout=60), daemon=True).start()
        assert b.entered.wait(20)
        deadline = time.monotonic() + 10
        while not has_text(pidfile) and time.monotonic() < deadline:
            time.sleep(0.05)

    code, took = _serve(vault, broker_dir, b, client)
    assert code == 0 and took < 30  # not the git's 120 s, nor its child's 60
    assert outcome["refusal"] == "the broker is stopping"
    assert _gone(pidfile)
    assert not engine_push._STOPPING.is_set()  # git runs again in this process


def test_a_git_past_its_time_is_stopped_with_its_children(tmp_path: Path) -> None:
    env, pidfile = _fake_git(tmp_path)
    with pytest.raises(engine_push.Refusal, match="TimeoutExpired"):
        engine_push.Git(env).run("clone", timeout=1)
    assert _gone(pidfile)


def test_a_stopped_process_runs_no_new_git_until_resumed(tmp_path: Path) -> None:
    git = engine_push.Git(engine_push.git_env(dict(os.environ)))
    assert engine_push.stop_git() == 0
    try:
        with pytest.raises(engine_push.Refusal, match="stopping"):
            git.out("--version")
    finally:
        engine_push.resume_git()
    assert "git version" in git.out("--version")


def test_inline_answers_keep_engine_verbs_in_the_caller(vault: Path) -> None:
    """Without ``serve``'s workers (a test, the drain), an engine verb is answered where it is asked, as before."""
    import socket

    b = broker.Broker(vault, dict(os.environ))
    server, client = socket.socketpair()
    with server, client:
        client.sendall(b'{"v": 1, "verb": "engine_clone", "name": "../x"}\n')
        client.shutdown(socket.SHUT_WR)
        assert broker._answer(server, b) is False
        assert b'"exit": 2' in client.recv(1 << 20)
