"""PROTOTYPE (spike, spec 2026-12-17): the kernel refuses a run's note reads; the broker reads them for ``kb read``.

A scratch vault and HOME with made-up notes that exist (and are committed), the run's 1c profile from
:func:`scout.sandbox.launch.prepare` with :func:`scout.sandbox.note_reads.with_rules` appended, and a real
``scoutctl broker serve`` outside the sandbox. Nothing here touches the real HOME, a live vault, launchd or any agent
CLI: the "agent" of the exemption test is ``/bin/bash`` standing in for one.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from scout.kb import hook_paths
from scout.sandbox import broker, launch, note_reads
from scout.sandbox import profile as sbx

pytestmark = pytest.mark.skipif(not sbx.available(), reason="macOS sandbox-exec only")

GIT_ID = {
    "GIT_AUTHOR_NAME": "Scout Bot",
    "GIT_AUTHOR_EMAIL": "alex@example.com",
    "GIT_COMMITTER_NAME": "Scout Bot",
    "GIT_COMMITTER_EMAIL": "alex@example.com",
    "GIT_CONFIG_NOSYSTEM": "1",
}
DEMO = "knowledge-base/projects/demo/demo.md"
JOURNAL = "knowledge-base/personal/journal.md"
CONTEXT = "action-items/context/OPS-1.md"
BODY = {
    DEMO: "Demo front page: the widget pilot starts in March (made up).",
    JOURNAL: "Priya's made-up private journal line.",
    CONTEXT: "OPS-1 context: ask Sam about the widget invoice (made up).",
}


class World:
    def __init__(self, root: Path, broker_dir: Path) -> None:
        self.home = root / "home"
        self.vault = root / "vault"
        self.broker_dir = broker_dir
        (self.home / ".claude").mkdir(parents=True)
        (self.home / ".claude" / "settings.json").write_text("{}\n")
        (self.home / ".gitconfig").write_text("[user]\n\tname = Scout Bot\n\temail = alex@example.com\n")
        for d in (".scout-logs", ".scout-state", "scripts"):
            (self.vault / d).mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("SCOUT_", "GIT_", "CLAUDE_"))}
        env.update(HOME=str(self.home), XDG_CONFIG_HOME=str(self.home / ".config"), **GIT_ID)
        env.update(SCOUT_DATA_DIR=str(self.vault), SCOUT_MODE="consolidation")
        self.env = env
        (self.vault / "scout-config.yaml").write_text("# made-up test vault\n")
        (self.vault / ".gitignore").write_text(".scout-cache/\n.scout-logs/\n.scout-state/\n")
        (self.vault / "knowledge-base.md").write_text("# Index\n\n- [[demo]]\n")
        for rel, body in BODY.items():
            (self.vault / rel).parent.mkdir(parents=True, exist_ok=True)
            front = "---\nvisibility: private\n---\n" if rel == JOURNAL else ""
            (self.vault / rel).write_text(f"{front}{body}\n")
        self.scoutctl = self.vault / "scripts" / "scoutctl"
        self.scoutctl.write_text(f'#!/bin/sh\nexec "{sys.executable}" -P -m scout "$@"\n')
        self.scoutctl.chmod(0o755)
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "seed", "--no-verify")
        hook_paths._ROOTS_CACHE.clear()
        result = launch.prepare(self.vault, env)
        assert result.status == "enforced", result.reason
        self.base = result.profile
        self.profile = note_reads.with_rules(self.base, self.vault, env)

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.vault), *args], env=self.env, check=True, capture_output=True, text=True
        ).stdout

    def run(
        self, argv: list[str], *, profile: str | None = None, extra: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {**self.env, broker.ENV_SOCKET: str(self.broker_dir / broker.SOCKET_NAME), "GIT_OPTIONAL_LOCKS": "0"}
        return subprocess.run(
            ["/usr/bin/sandbox-exec", "-p", profile or self.profile, *argv],
            cwd=self.vault, env={**env, **(extra or {})}, capture_output=True, text=True, timeout=120,
            stdin=subprocess.DEVNULL,
        )  # fmt: skip

    def sh(self, command: str, **kw: object) -> subprocess.CompletedProcess[str]:
        return self.run(["/bin/bash", "-c", command], **kw)  # type: ignore[arg-type]

    def serve(self) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [str(self.scoutctl), "broker", "serve", "--vault", str(self.vault), "--dir", str(self.broker_dir)],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, text=True,
        )  # fmt: skip


@pytest.fixture
def broker_dir() -> Iterator[Path]:
    d = Path(tempfile.mkdtemp(prefix="scout-broker.", dir="/tmp")).resolve()
    d.chmod(0o700)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def world(tmp_path: Path, broker_dir: Path) -> Iterator[World]:
    w = World(tmp_path.resolve(), broker_dir)
    proc = w.serve()
    try:
        assert broker.wait_for(broker_dir / broker.SOCKET_NAME, timeout=60.0), "the broker didn't come up"
        yield w
    finally:
        proc.terminate()
        proc.wait(timeout=60)


def _leaked(proc: subprocess.CompletedProcess[str]) -> list[str]:
    return [rel for rel, body in BODY.items() if body in proc.stdout or body in proc.stderr]


# -- the kernel refuses every direct read --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        f"cat {DEMO}",
        f"head -n 5 {CONTEXT}",
        f"{sys.executable} -c 'print(open(\"{JOURNAL}\").read())'",
        # A Read-tool-style read: the agent's own process reading the file in-process, no child program.
        f'x="$(<{DEMO})" && printf "%s" "$x"',
        "grep -r widget knowledge-base action-items",
        "ls knowledge-base/projects/demo",
        "cat knowledge-base.md",
    ],
)
def test_direct_reads_are_refused(world: World, command: str) -> None:
    proc = world.sh(command)
    assert proc.returncode != 0, proc.stdout
    assert _leaked(proc) == []
    assert "not permitted" in proc.stderr.lower()


def test_the_vaults_history_is_refused_too(world: World) -> None:
    proc = world.sh(f"git cat-file -p HEAD:{DEMO}")
    assert proc.returncode != 0
    assert _leaked(proc) == []


def test_a_note_cant_be_moved_or_linked_out_of_the_tree(world: World, tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    for command in (
        f"mv {DEMO} {out}/a.md",
        f"mv knowledge-base/projects {out}/p",
        f"ln {DEMO} {out}/b.md",
        f"mv {world.vault} {tmp_path}/vault2",
    ):
        proc = world.sh(command)
        assert proc.returncode != 0, command
    assert (world.vault / DEMO).is_file()
    assert list(out.iterdir()) == []


def test_writes_are_unchanged(world: World) -> None:
    proc = world.sh(f"echo '- a new line' >> {DEMO} && echo 'new note' > knowledge-base/projects/demo/new.md")
    assert proc.returncode == 0, proc.stderr
    assert (world.vault / DEMO).read_text().endswith("- a new line\n")
    assert (world.vault / "knowledge-base/projects/demo/new.md").is_file()


# -- the broker reads for `scoutctl kb read` -----------------------------------------------------------------------


def test_kb_read_goes_through_the_broker(world: World) -> None:
    proc = world.run([str(world.scoutctl), "kb", "read", DEMO])
    assert proc.returncode == 0, proc.stderr
    assert BODY[DEMO] in proc.stdout
    log = (world.vault / ".scout-logs" / "kb-reads.jsonl").read_text().splitlines()
    assert json.loads(log[-1])["command"] == "read"
    assert json.loads(log[-1])["reader"] == "autonomous"


def test_the_broker_keeps_the_privacy_label(world: World) -> None:
    proc = world.run([str(world.scoutctl), "kb", "read", JOURNAL])
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.startswith("[private] ")
    proc = world.run([str(world.scoutctl), "kb", "read", JOURNAL, "--json"])
    assert json.loads(proc.stdout)["label"]["visibility"] == "private"
    proc = world.run([str(world.scoutctl), "kb", "read", CONTEXT, "--lines", "1:1"])
    assert proc.returncode == 0 and BODY[CONTEXT] in proc.stdout


def test_the_broker_keeps_the_runs_reader(world: World) -> None:
    widened = world.run([str(world.scoutctl), "kb", "read", JOURNAL, "--reader", "owner"])
    assert widened.returncode != 0 and _leaked(widened) == []
    narrowed = world.run([str(world.scoutctl), "kb", "read", DEMO, "--reader", "agent:person:sam@example.com"])
    assert narrowed.returncode == 3 and _leaked(narrowed) == []
    # The client's own environment can't widen it either: the broker reads with the reader it was started with.
    env_widened = world.run([str(world.scoutctl), "kb", "read", JOURNAL], extra={"SCOUT_READER": "owner"})
    log = (world.vault / ".scout-logs" / "kb-reads.jsonl").read_text().splitlines()
    assert env_widened.returncode == 0 and json.loads(log[-1])["reader"] == "autonomous"


def test_no_broker_no_read(world: World) -> None:
    proc = world.run(
        [str(world.scoutctl), "kb", "read", DEMO], extra={broker.ENV_SOCKET: str(world.broker_dir / "gone.sock")}
    )
    assert proc.returncode == 1
    assert _leaked(proc) == []


# -- the agent's own process can be spared ------------------------------------------------------------------------


def test_the_spared_agent_reads_but_its_children_dont(world: World) -> None:
    profile = note_reads.with_rules(world.base, world.vault, world.env, agent=Path("/bin/bash"))
    own = world.sh(f'x="$(<{DEMO})" && printf "%s" "$x"', profile=profile)
    assert own.returncode == 0 and BODY[DEMO] in own.stdout
    for command in (f"/bin/cat {DEMO}", f"/bin/bash -c 'cat {DEMO}'", f"{sys.executable} -c 'open(\"{DEMO}\")'"):
        proc = world.sh(command, profile=profile)
        assert proc.returncode != 0, command
        assert _leaked(proc) == []


# -- the rules (no kernel needed) -----------------------------------------------------------------------------------


def test_rules_text(tmp_path: Path) -> None:
    vault = tmp_path.resolve() / "vault"
    vault.mkdir()
    text = note_reads.rules(vault, {"HOME": str(tmp_path)})
    assert f'(subpath "{vault}/knowledge-base")' in text
    assert f'(subpath "{vault}/action-items/context")' in text
    assert f'(subpath "{vault}/.git")' in text
    assert f'(literal "{vault}")' in text
    assert "process-exec" not in text
    spared = note_reads.rules(vault, {"HOME": str(tmp_path)}, agent=Path("/bin/bash"))
    assert '(require-not (process-path "/bin/bash"))' in spared
    assert "(deny process-exec" in spared
