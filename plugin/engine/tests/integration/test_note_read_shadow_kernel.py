"""A run's note reads counted from the real kernel's reports (macOS; spec 2026-12-17 §8).

The run brokers' scratch world with the owner's switch on shadow. A small wrapper starts the broker, asks it for the
profile and launches a stand-in for Claude (a bash script) the way :mod:`scout.agent_runtimes.exec` does: as
a session leader. Nothing here touches the real HOME, a live vault or launchd, and no test starts a real agent.

Every read a test counts on is an Apple program's: the kernel can leave another program's first reads unreported
(:mod:`scout.sandbox.note_read_shadow`), so a test that needed one would fail now and then.
"""

# ruff: noqa: F811 - the fixture imported below is named by the tests that take it

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scout.kb import hook_paths
from scout.sandbox import launch, note_reads
from scout.sandbox import note_read_shadow as shadow
from scout.sandbox import profile as sbx
from tests.integration.test_run_brokers_kernel import World, broker_dir  # noqa: F401 - the fixture


def _log_can_be_followed() -> bool:
    if not sbx.available():
        return False
    try:
        subprocess.run([shadow.LOG, "stream", "--timeout", "1s"], capture_output=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError):
        return False
    return True


pytestmark = pytest.mark.skipif(not _log_can_be_followed(), reason="needs macOS and an account that may read its log")

OWN_S = 8  # what the broker itself may take of a start or an end on a busy machine

WRAPPER = r"""
set -u
"$SCOUTCTL" broker serve --vault "$VAULT" --dir "$BDIR" --parent $$ >"$OUT/serve.log" 2>&1 &
serve=$!
SECONDS=0
"$SCOUTCTL" broker profile --vault "$VAULT" --dir "$BDIR" <"$OUT/base.sb" >"$OUT/run.sb" 2>"$OUT/profile.err" || exit 7
echo "$SECONDS" >"$OUT/start.s"
/usr/bin/sandbox-exec -f "$OUT/run.sb" "$PYTHON" "$OUT/launcher.py" >"$OUT/run.out" 2>&1
SECONDS=0
kill "$SIGNAL" "$serve"; wait "$serve"
echo "$SECONDS" >"$OUT/end.s"
exit 0
"""
LAUNCHER = """
import subprocess, sys, os
here = os.path.dirname(os.path.abspath(__file__))
sys.exit(subprocess.Popen(["/bin/bash", os.path.join(here, "agent.sh")], start_new_session=True).wait())
"""


@pytest.fixture
def shadowed(tmp_path: Path, broker_dir: Path) -> World:
    w = World(tmp_path.resolve(), broker_dir)
    people = w.vault / "knowledge-base" / "people"
    people.mkdir(parents=True)
    for name in ("sam", "kit"):
        (people / f"{name}.md").write_text(f"# {name}\n")
    launch.set_note_reads("shadow", w.env)
    return w


def _with_log(w: World, script: str) -> Path:
    """A scoutctl whose `log` is ``script``."""
    log, ctl = w.root / "log", w.root / "scoutctl-log"
    log.write_text(f"#!/bin/sh\n{script}\n")
    code = f"from scout.sandbox import note_read_shadow as s; s.LOG = {str(log)!r}; from scout.cli import app; app()"
    ctl.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -P -c {shlex.quote(code)} "$@"\n')
    for program in (log, ctl):
        program.chmod(0o755)
    return ctl


def _run(w: World, agent: str, *, sig: str = "-TERM", scoutctl: Path | None = None) -> tuple[str, dict]:
    out = w.root / "out"
    out.mkdir()
    (out / "base.sb").write_text(w.base)
    (out / "launcher.py").write_text(LAUNCHER)
    (out / "agent.sh").write_text(agent)
    env = {
        **w.env, "SCOUTCTL": str(scoutctl or w.scoutctl), "VAULT": str(w.vault), "BDIR": str(w.broker_dir),
        "OUT": str(out), "PYTHON": sys.executable, "SIGNAL": sig,
    }  # fmt: skip
    res = subprocess.run(
        ["/bin/bash", "-c", WRAPPER], env=env, cwd=w.vault, timeout=180, capture_output=True, text=True
    )
    assert res.returncode == 0, (res.returncode, (out / "profile.err").read_text(), (out / "serve.log").read_text())
    row = json.loads((shadow.rows_dir(w.env) / f"{w.broker_dir.name}.json").read_text())
    return (out / "run.out").read_text(), row


def test_claudes_reads_and_its_commands_reads_are_counted_apart(shadowed: World) -> None:
    kb = shadowed.vault / "knowledge-base" / "people"
    agent = f"""
read -r line <'{kb / "sam.md"}'; echo "$line"
/bin/bash -c 'read -r line <"$1"' bash '{kb / "kit.md"}'  # the agent's own program, started by it
/usr/bin/head -1 '{kb / "kit.md"}'
/bin/ls '{kb}' >/dev/null
echo made >'{kb / "new.md"}'
sleep 2  # a session outlives its commands; one gone before its first report is read can't be told from them
"""
    out, row = _run(shadowed, agent)
    assert out.splitlines() == ["# sam", "# kit"]  # nothing was refused
    assert (kb / "new.md").read_text() == "made\n"
    assert (row["status"], row["reasons"]) == ("reads_seen", [])
    assert row["claude"] == {"notes": {"read": 1}}
    assert row["others"] == {
        "claude (started by the run)": {"notes": {"read": 1}},
        "head": {"notes": {"read": 1}},
        "ls": {"notes": {"list": 1}},
    }
    tests = row["test_reads"]
    assert tests["apple"] == {"made": 1, "seen": 1} and tests["python"]["made"] == 1
    assert "sam" not in json.dumps(row) and "kit" not in json.dumps(row)


def test_reads_through_scoutctl_kb_are_not_counted(shadowed: World) -> None:
    w = shadowed
    (w.vault / "scout-config.yaml").write_text("instance_name: Scout\n")  # kb edit writes only in a Scout vault
    note = "knowledge-base/people/sam.md"
    (w.vault / note).write_text("---\ntitle: Sam\ntype: person\n---\n\n# Sam\n\nWorks on the launch.\n")
    agent = f"""
export SCOUT_RUN_BROKER='{w.broker_dir / "b.sock"}' GIT_OPTIONAL_LOCKS=0
'{w.scoutctl}' kb read {note} || exit 1
'{w.scoutctl}' kb edit {note} --ops - <<'OPS' || exit 1
[{{"op": "replace", "old": "the launch", "new": "the landing"}}]
OPS
"""
    out, row = _run(w, agent)
    assert "Works on the launch." in out
    assert "Works on the landing." in (w.vault / note).read_text(), out
    assert (row["status"], row["others"]) == ("none_seen", {}), (row, out)


def test_a_log_that_never_says_anything_costs_the_run_only_its_counts(shadowed: World) -> None:
    w = shadowed
    out, row = _run(w, "/usr/bin/head -1 knowledge-base/people/sam.md", scoutctl=_with_log(w, "exec sleep 300"))
    assert out == "# sam\n"
    assert (row["status"], row["reasons"]) == ("not_recorded", ["the system log couldn't be followed"])
    assert "(with report)" not in (w.root / "out" / "run.sb").read_text()
    assert int((w.root / "out" / "start.s").read_text()) <= shadow.START_LIMIT_S + OWN_S
    assert int((w.root / "out" / "end.s").read_text()) <= OWN_S


def test_a_log_that_falls_silent_during_the_run_is_said_in_time(shadowed: World) -> None:
    w = shadowed
    quiet = w.root / "quiet"
    log = f"""{shadow.LOG} "$@" & p=$!
trap 'kill "$p"; exit' TERM
until [ -e '{quiet}' ]; do sleep 0.1; done
kill "$p"; wait "$p"
exec sleep 300"""
    out, row = _run(w, f"touch '{quiet}'; sleep 2; echo done", scoutctl=_with_log(w, log))
    assert out == "done\n" and "(with report)" in (w.root / "out" / "run.sb").read_text()
    assert row["status"] == "not_recorded"
    assert row["reasons"] == ["the test read at the end of the run was missing from the log"]
    assert int((w.root / "out" / "end.s").read_text()) <= shadow.END_LIMIT_S + OWN_S


def test_a_killed_broker_leaves_a_not_recorded_row_and_no_log_stream(shadowed: World) -> None:
    _out, row = _run(shadowed, "true", sig="-KILL")
    assert row["status"] == "not_recorded"
    tag = (shadowed.broker_dir / shadow.TAG_FILE).read_text().strip()
    deadline = time.monotonic() + 15
    while True:
        listed = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True, check=True).stdout
        left = [line for line in listed.splitlines() if tag in line]
        if not left or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    for line in left:  # this test's own, never left behind
        os.kill(int(line.split()[0]), signal.SIGKILL)
    assert left == []


def test_every_read_the_run_was_refused_stays_refused(shadowed: World) -> None:
    """One file in each store the run's profile closes, read with the reports on."""
    w = shadowed
    text = w.base
    closed: list[Path] = []
    for form in note_reads._forms_of(text):
        ops, _ = note_reads._filters(form)
        if form[0] != "deny" or note_reads.READ not in ops:
            continue
        for kind, *quoted in (f for f in form[1:] if isinstance(f, list)):
            path = Path(json.loads(quoted[0])) if kind in ("subpath", "literal") else None
            if path is None or not path.is_relative_to(w.root):
                continue
            target = path / "probe" if kind == "subpath" and not path.is_file() else path
            if not target.exists():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("closed\n")
            closed.append(target)
    assert len(closed) >= 3 and any(hook_paths.NOTE_INDEX_NAME in str(p) for p in closed)
    where = note_reads.stores(w.vault, w.env)[0]
    # Every closed store is reported too, so only the profile's own denies can be what refuses it.
    where += [note_reads.Store("notes", "subpath", str(w.root))]
    reported = note_reads.with_reports(text, where, "scout-0123456789abcdef")
    for path in closed:
        for profile in (text, reported):
            res = subprocess.run(
                ["/usr/bin/sandbox-exec", "-p", profile, "/bin/dd", f"if={path}", "of=/dev/null"], capture_output=True
            )
            assert res.returncode != 0, (path, profile is reported)
