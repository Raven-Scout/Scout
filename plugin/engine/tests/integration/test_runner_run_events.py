"""Integration test: every runner carries one run id and writes a start and an end event per step (#941).

Renders each runner with its real ``scripts/scout-lock.sh`` and ``scripts/run-outcome.sh``, a stub
``scripts/claude-with-retry.sh`` (records the run id it inherited) and a stub ``scoutctl``. The run id the
spawner hands over with ``SCOUT_RUN_ID_FRESH=1`` must reach the session and land on the ledger row and on
every ``run-events.jsonl`` row; without the flag the runner mints its own. A step that fails ends ``failed``
with its exit code, and a skipped run's ``run`` event ends with the skip.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from scout import run_steps

REPO_ROOT = Path(__file__).resolve().parents[3]  # …/plugin
TEMPLATES = REPO_ROOT / "templates"

RUNNERS = [
    ("run-scout.sh.tmpl", "midday-consolidation"),
    ("run-dreaming.sh.tmpl", "dreaming-nightly"),
    ("run-research.sh.tmpl", "research"),
    ("run-respond.sh.tmpl", "respond"),
]
RUN_ID = "01KCRUNIDFORTHETESTS00000A"


def _render_text(tmpl: Path, scout_dir: Path, scoutctl: Path) -> str:
    text = tmpl.read_text(encoding="utf-8")
    for placeholder, value in {
        "{{SCOUT_DIR}}": str(scout_dir),
        "{{CLAUDE_BIN}}": "/usr/bin/true",
        "{{SCOUTCTL_BIN}}": str(scoutctl),
        "{{INSTANCE_NAME_LOWER}}": "scout",
        "{{INSTANCE_NAME}}": "Scout",
        "{{MAX_BUDGET}}": "25",
        "{{USER_NAME}}": "Alex",
        "{{USER_SLACK_ID}}": "U0123456789",
    }.items():
        text = text.replace(placeholder, value)
    assert "{{" not in text, f"unrendered placeholder left in {tmpl.name}"
    return text


def _write_exec(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _setup(tmp_path: Path, name: str, *, gate_rc: int = 0) -> tuple[Path, Path, Path]:
    scout_dir = tmp_path / "Scout"
    scout_dir.mkdir()
    scoutctl = tmp_path / "bin" / "scoutctl"
    _write_exec(
        scoutctl,
        "#!/bin/bash\n"
        'if [ "$1" = model ] && [ "$2" = resolve ]; then echo opus; exit 0; fi\n'
        'if [ "$1" = agent-runtime ] && [ "$2" = resolve ]; then echo claude-code; exit 0; fi\n'
        'if [ "$1" = agent-runtime ] && [ "$2" = check ]; then exit 2; fi\n'
        f'if [ "$1" = gates ] && [ "$2" = probe ]; then exit {gate_rc}; fi\n'
        "exit 0\n",
    )
    script = scout_dir / name.removesuffix(".tmpl")
    _write_exec(script, _render_text(TEMPLATES / name, scout_dir, scoutctl))
    for helper in ("scout-lock.sh", "run-outcome.sh"):
        _write_exec(
            scout_dir / "scout" / "scripts" / helper,
            _render_text(TEMPLATES / "scripts" / f"{helper}.tmpl", scout_dir, scoutctl),
        )
    seen = scout_dir / "session.env"
    _write_exec(
        scout_dir / "scout" / "scripts" / "claude-with-retry.sh",
        f'#!/bin/bash\nprintf "%s|%s\\n" "${{SCOUT_RUN_ID-}}" "${{SCOUT_RUN_ID_FRESH-unset}}" > "{seen}"\nexit 0\n',
    )
    return scout_dir, script, seen


def _run(script: Path, slot_key: str, **extra: str) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SCOUT_")}
    env["SCOUT_RUN_SANDBOX"] = "off"  # the runners' write sandbox needs a real engine (tests/conftest.py)
    env["SCOUT_FORCE_MODE"] = slot_key
    env["SCOUT_LOCK_WAIT_SECS"] = "0"
    env.update(extra)
    return subprocess.run([str(script)], env=env, capture_output=True, text=True, timeout=60)


def _events(scout_dir: Path) -> list[dict]:
    return list(run_steps.read(scout_dir))


def _ledger(scout_dir: Path) -> list[dict]:
    path = scout_dir / ".scout-logs" / "run-outcomes.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


@pytest.mark.parametrize(("name", "slot_key"), RUNNERS)
def test_the_spawners_run_id_reaches_every_row(tmp_path: Path, name: str, slot_key: str) -> None:
    scout_dir, script, seen = _setup(tmp_path, name)

    result = _run(script, slot_key, SCOUT_RUN_ID=RUN_ID, SCOUT_RUN_ID_FRESH="1")

    assert result.returncode == 0, result.stderr
    # The session has the id, and not the flag: a runner it starts mints its own.
    assert seen.read_text(encoding="utf-8") == f"{RUN_ID}|unset\n"
    (row,) = _ledger(scout_dir)
    assert row["run_id"] == RUN_ID
    events = _events(scout_dir)
    assert events and {e["run_id"] for e in events} == {RUN_ID}
    steps = run_steps.pairs(events)
    names = [s.name for s in steps]
    for expected in ("run", "lock", "lease", "gate_probe", "model_resolve", "session", "outcome"):
        assert expected in names, (expected, names)
    assert all(s.end is not None for s in steps), [s.name for s in steps if s.end is None]
    assert all(isinstance(s.duration_ms, int) and s.duration_ms >= 0 for s in steps)
    by_name = {s.name: s for s in steps}
    assert by_name["session"].status == "ok" and by_name["session"].end["exit_code"] == 0  # type: ignore[index]
    assert by_name["run"].status == "ok"
    # The run's start and end bracket every other step.
    assert names[0] == "run" and events[-1]["step"] == "run" and events[-1]["event"] == "end"
    assert {e["runner"] for e in events} == {name.removeprefix("run-").removesuffix(".sh.tmpl")}
    assert f"=== run id: {RUN_ID} ===" in "".join(p.read_text() for p in (scout_dir / ".scout-logs").glob("*.log"))


@pytest.mark.parametrize("fresh", [None, "0"])
def test_a_run_started_by_hand_or_from_inside_a_run_mints_its_own(tmp_path: Path, fresh: str | None) -> None:
    scout_dir, script, seen = _setup(tmp_path, "run-scout.sh.tmpl")
    extra = {"SCOUT_RUN_ID": RUN_ID} | ({"SCOUT_RUN_ID_FRESH": fresh} if fresh is not None else {})

    assert _run(script, "manual", **extra).returncode == 0

    own = seen.read_text(encoding="utf-8").split("|")[0]
    assert own != RUN_ID and len(own) >= 8
    assert _ledger(scout_dir)[0]["run_id"] == own
    assert {e["run_id"] for e in _events(scout_dir)} == {own}


def test_a_bad_run_id_is_never_kept(tmp_path: Path) -> None:
    scout_dir, script, seen = _setup(tmp_path, "run-scout.sh.tmpl")

    assert _run(script, "manual", SCOUT_RUN_ID='x"; rm -rf /', SCOUT_RUN_ID_FRESH="1").returncode == 0

    own = seen.read_text(encoding="utf-8").split("|")[0]
    assert own[0].isdigit() and '"' not in own
    assert _ledger(scout_dir)[0]["run_id"] == own


def test_a_failing_gate_ends_failed_and_the_run_ends_as_the_skip(tmp_path: Path) -> None:
    scout_dir, script, seen = _setup(tmp_path, "run-scout.sh.tmpl", gate_rc=1)

    assert _run(script, "manual", SCOUT_RUN_ID=RUN_ID, SCOUT_RUN_ID_FRESH="1").returncode == 0

    assert not seen.exists(), "a run whose gate probe failed never starts its session"
    by_name = {s.name: s for s in run_steps.pairs(_events(scout_dir))}
    assert by_name["gate_probe"].status == "failed"
    assert by_name["gate_probe"].end["exit_code"] == 1  # type: ignore[index]
    assert "session" not in by_name
    assert by_name["outcome"].status == "ok"  # the skip's ledger row
    assert by_name["run"].status == "skipped_gates"
    assert _ledger(scout_dir)[0]["outcome"] == "skipped_gates"


def test_the_shell_writer_never_writes_through_a_link(tmp_path: Path) -> None:
    scout_dir, script, _seen = _setup(tmp_path, "run-scout.sh.tmpl")
    logs = scout_dir / ".scout-logs"
    logs.mkdir()
    target = tmp_path / "protected.txt"
    target.write_text("keep\n")
    (logs / run_steps.FILENAME).symlink_to(target)

    assert _run(script, "manual").returncode == 0

    assert target.read_text() == "keep\n"
    assert not (logs / run_steps.FILENAME).is_symlink()
    assert run_steps.pairs(_events(scout_dir))


def test_the_shell_writer_starts_its_own_line_and_rotates_at_the_cap(tmp_path: Path) -> None:
    """Sourced alone: the lock library's event writer, as the runners call it."""
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    events = logs / run_steps.FILENAME
    events.write_text('{"torn": ')  # a writer killed mid-row
    lib = tmp_path / "scout-lock.sh"
    lib.write_text((TEMPLATES / "scripts" / "scout-lock.sh.tmpl").read_text().replace("{{INSTANCE_NAME}}", "Scout"))
    script = (
        f'set -euo pipefail\nSCOUT_DIR="{tmp_path}"\nLOG_DIR="{logs}"\nLOG_FILE="{logs}/run.log"\n'
        f'LOCK_FILE="{logs}/.scout-session.lock"\nMODE=m\nRUNNER_KIND=scout\nRUN_START=0\n. "{lib}"\n'
        "scout_step one true\n"
    )
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}

    subprocess.run(["/bin/bash", "-c", script], env=env, check=True, timeout=120)

    lines = events.read_text().splitlines()
    assert lines[0] == '{"torn": '
    assert [json.loads(line)["event"] for line in lines[1:]] == ["start", "end"]

    events.write_bytes(b"x" * run_steps.MAX_BYTES + b"\n")
    subprocess.run(["/bin/bash", "-c", script], env=env, check=True, timeout=120)

    assert (logs / "run-events.1.jsonl").stat().st_size == run_steps.MAX_BYTES + 1
    assert [json.loads(line)["step"] for line in events.read_text().splitlines()] == ["one", "one"]


def test_the_shell_writer_still_writes_with_stderr_closed(tmp_path: Path) -> None:
    """``3>&2`` fails when stderr is closed, which would lose the row: fd 3 is then /dev/null."""
    logs = tmp_path / ".scout-logs"
    logs.mkdir()
    lib = tmp_path / "scout-lock.sh"
    lib.write_text((TEMPLATES / "scripts" / "scout-lock.sh.tmpl").read_text().replace("{{INSTANCE_NAME}}", "Scout"))
    script = (
        f'set -euo pipefail\nSCOUT_DIR="{tmp_path}"\nLOG_DIR="{logs}"\nLOG_FILE="{logs}/run.log"\n'
        f'LOCK_FILE="{logs}/.scout-session.lock"\nMODE=m\nRUNNER_KIND=scout\nRUN_START=0\n. "{lib}"\n'
        "scout_step closed true 2>&-\n"
    )
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}

    subprocess.run(["/bin/bash", "-c", script], env=env, check=True, timeout=120)

    rows = [json.loads(line) for line in (logs / run_steps.FILENAME).read_text().splitlines()]
    assert [(r["event"], r["step"]) for r in rows] == [("start", "closed"), ("end", "closed")]
