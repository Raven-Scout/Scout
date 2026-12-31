"""``scoutctl try`` as a real process: at a real (pseudo-)terminal, under ``curl | bash``, with a stand-in ``claude``.

The installer may send nothing to Claude without a typed yes, and what it sends must be what it showed.
"""

from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import shlex
import subprocess
import sys
import termios
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scout.first_run.run import QUESTION
from tests.unit.test_install_sh_runs_setup import INSTALL_SH, _stub, _world

CLI = [sys.executable, "-c", "from scout.cli import main; main()", "try"]
REPLY = json.dumps({"focus": [{"title": "Finish the install path", "body": "", "ids": ["s1"]}]})
STREAM = "\n".join(
    json.dumps(e)
    for e in (
        {"type": "system", "subtype": "init", "apiKeySource": "none"},
        {"type": "result", "result": REPLY, "is_error": False},
    )
)


def _seed(home: Path, *, prompt: str = "finish the install path today", cwd: str = "/Users/alex/code/app") -> None:
    stamp = datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    proj = home / ".claude" / "projects" / "-Users-alex-code-app"
    proj.mkdir(parents=True, exist_ok=True)
    row = {"type": "user", "cwd": cwd, "timestamp": stamp, "message": {"role": "user", "content": prompt}}
    (proj / "11111111-1111-1111-1111-111111111111.jsonl").write_text(json.dumps(row) + "\n")
    (home / "notes").mkdir(exist_ok=True)
    (home / "notes" / "a.md").write_text("- [ ] book the venue\n- [ ] call Priya\n")


def _install_world(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    """The installer's stubbed world, with the real ``try`` and a ``claude`` that keeps what it is sent."""
    env, log = _world(tmp_path)
    home = Path(env["HOME"])
    _seed(home)
    got = tmp_path / "claude-got.txt"
    listing = json.dumps([{"id": "scout@scout-plugin", "installPath": str(tmp_path / "plugin-root")}])
    _stub(
        tmp_path / "bin" / "claude",
        f"[ \"$1 $2\" = 'plugin list' ] && echo '{listing}'\n[ \"$1\" = -p ] || exit 0\n"
        f"cat > {shlex.quote(str(got))}\nprintf '%s\\n' {shlex.quote(STREAM)}\n",
    )
    env["STUB_TRY_REAL"] = sys.executable
    return env, log, got


def _at_terminal(
    argv: list[str],
    env: dict[str, str],
    *,
    answer: bytes = b"",
    typed_early: bytes = b"",
    then: tuple[str, bytes, Path] | None = None,
) -> tuple[int, str]:
    """Run ``argv`` with a new pseudo-terminal as its controlling terminal, as a shell would. ``answer`` is typed when
    the question shows, ``typed_early`` at once. ``then`` is ``(text, keys, file)``: when ``text`` shows, type ``keys``
    and create ``file``."""
    master, slave = pty.openpty()

    def take_terminal() -> None:
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(argv, env=env, stdin=slave, stdout=slave, stderr=slave, preexec_fn=take_terminal)
    os.close(slave)
    if typed_early:
        os.write(master, typed_early)
    seen, answered, end = b"", False, time.monotonic() + 60
    try:
        while time.monotonic() < end:
            if not select.select([master], [], [], 0.2)[0]:
                if proc.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            seen += chunk
            if not answered and QUESTION.encode() in seen:
                answered = True
                os.write(master, answer)
            if then and then[0].encode() in seen:
                os.write(master, then[1])
                then[2].touch()
                then = None
    finally:
        os.close(master)
        if time.monotonic() >= end:
            proc.kill()
    return proc.wait(30), seen.decode(errors="replace").replace("\r\n", "\n")


def _curl_pipe_bash(env: dict[str, str], **kw: object) -> tuple[int, str]:
    return _at_terminal(["bash", "-c", f"cat {shlex.quote(str(INSTALL_SH))} | bash"], env, **kw)  # type: ignore[arg-type]


@pytest.mark.parametrize("answer", [b"y\n", b"YES\n"])
def test_yes_sends_exactly_the_snippets_shown(tmp_path: Path, answer: bytes) -> None:
    env, log, got = _install_world(tmp_path)
    code, out = _curl_pipe_bash(env, answer=answer)
    assert code == 0, out
    sent = json.loads(re.search(r"<<<ITEMS\n(.*)\nITEMS>>>", got.read_text(), re.DOTALL).group(1))  # type: ignore[union-attr]
    shown = out.split("All it would get from this computer:\n")[1].split(f"\n\n{QUESTION}")[0].splitlines()
    assert len(sent) == 3
    assert [" ".join(line.split()) for line in shown] == [
        f"{p['id']} {p['project']} · {p['kind']} · {p['age']} · {p['text']}" for p in sent
    ]
    assert out.index("Top of your list") < out.index(QUESTION) < out.index("written by Claude")
    assert "Setup is next" in out and "scoutctl setup)" not in out
    assert log.read_text().splitlines() == ["setup", "--managed-by", "install.sh"]


@pytest.mark.parametrize(
    "answer", [b"n\n", b"\n", b"\x04", b"yep\n", b"\xff\xfe\n"], ids=["no", "enter", "end-of-input", "unclear", "junk"]
)
def test_anything_but_yes_sends_nothing_and_setup_carries_on(tmp_path: Path, answer: bytes) -> None:
    env, log, got = _install_world(tmp_path)
    code, out = _curl_pipe_bash(env, answer=answer)
    assert code == 0, out
    assert not got.exists()
    assert "Nothing was sent. Here is the local version." in out
    assert list((Path(env["HOME"]) / "Scout" / "action-items").glob("*.md"))
    assert log.read_text().splitlines() == ["setup", "--managed-by", "install.sh"]


def test_ctrl_c_at_the_question_sends_nothing_and_setup_carries_on(tmp_path: Path) -> None:
    env, log, got = _install_world(tmp_path)
    code, out = _curl_pipe_bash(env, answer=b"\x03")
    assert code == 0, out
    assert not got.exists() and "Stopped." in out
    assert not (Path(env["HOME"]) / "Scout").exists()
    assert log.read_text().splitlines() == ["setup", "--managed-by", "install.sh"]


@pytest.mark.parametrize("during", ["try --help", "try --from-installer"])
def test_ctrl_c_before_try_can_answer_it_still_runs_setup(tmp_path: Path, during: str) -> None:
    env, log, got = _install_world(tmp_path)
    env["STUB_HANG_AT"] = during
    code, out = _curl_pipe_bash(env, then=("[[try waits]]", b"\x03", tmp_path / "typed"))
    assert code == 0, out
    assert not got.exists()
    assert log.read_text().splitlines() == ["setup", "--managed-by", "install.sh"]


def test_ctrl_c_inside_setup_still_ends_it(tmp_path: Path) -> None:
    env, _log, _got = _install_world(tmp_path)
    env["STUB_HANG_AT"] = "setup --managed-by"
    code, out = _curl_pipe_bash(env, answer=b"n\n", then=("[[setup waits]]", b"\x03", tmp_path / "typed"))
    assert "[[setup waits]]" in out and code != 0


def test_a_key_pressed_while_claude_works_does_not_answer_setup(tmp_path: Path) -> None:
    env, _log, got = _install_world(tmp_path)
    typed, read = tmp_path / "typed", tmp_path / "setup-read.txt"
    stub = (tmp_path / "bin" / "claude").read_text()
    waits = f"until [ -e {shlex.quote(str(typed))} ]; do sleep 0.05; done\nprintf"
    (tmp_path / "bin" / "claude").write_text(stub.replace("\nprintf", "\n" + waits))
    env["STUB_SETUP_READS"] = str(read)
    code, out = _curl_pipe_bash(env, answer=b"y\n", then=("Writing your briefing with Claude", b"stray\n", typed))
    assert code == 0, out
    assert got.exists() and "written by Claude" in out
    assert read.read_text() == "nothing\n"


def test_a_terminal_that_is_not_utf8_gets_question_marks(tmp_path: Path) -> None:
    env, _log, _got = _install_world(tmp_path)
    env["PYTHONIOENCODING"] = "ascii"
    for extra in ([], ["--dry-run"], ["--from-installer"]):
        done = subprocess.run([*CLI, *extra], env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
        assert done.returncode == 0, done.stderr.decode()
        assert b"book the venue" in done.stdout


def test_a_closed_stdin_means_no(tmp_path: Path) -> None:
    env, _log, got = _install_world(tmp_path)
    line = " ".join(map(shlex.quote, [*CLI, "--from-installer"])) + " <&-"
    done = subprocess.run(["bash", "-c", line], env=env, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "Nothing was sent" in done.stdout and not got.exists()


def test_a_yes_typed_before_the_question_does_not_count(tmp_path: Path) -> None:
    env, _log, got = _install_world(tmp_path)
    code, out = _curl_pipe_bash(env, answer=b"\x04", typed_early=b"y\ny\ny\n")
    assert code == 0, out
    assert not got.exists()


def test_without_a_terminal_the_installer_mode_never_sends(tmp_path: Path) -> None:
    env, _log, got = _install_world(tmp_path)
    for extra in ([], ["--json"]):
        done = subprocess.run(
            [*CLI, "--from-installer", *extra], env=env, input="y\n", capture_output=True, text=True, timeout=60
        )
        assert done.returncode == 0, done.stderr
        assert not got.exists()


def test_closing_the_terminal_stops_claude_too(tmp_path: Path) -> None:
    env, _log, _got = _install_world(tmp_path)
    pid_file = tmp_path / "claude.pid"
    _stub(
        tmp_path / "bin" / "claude",
        f"cat > /dev/null\nprintf '%s\\n' {shlex.quote(STREAM.splitlines()[0])}\n"
        f"echo $$ > {shlex.quote(str(pid_file))}\necho waiting > /dev/tty 2>/dev/null\nexec sleep 45\n",
    )
    master, slave = pty.openpty()

    def take_terminal() -> None:
        os.setsid()
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(CLI, env=env, stdin=slave, stdout=slave, stderr=slave, preexec_fn=take_terminal)
    os.close(slave)
    end = time.monotonic() + 40
    while time.monotonic() < end and not (pid_file.exists() and pid_file.read_text().strip()):
        if select.select([master], [], [], 0.1)[0]:
            os.read(master, 4096)
    pid = int(pid_file.read_text())
    os.close(master)  # the window is gone: the kernel sends SIGHUP
    assert proc.wait(30) == 129
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.parametrize(
    "seed",
    [
        {"prompt": "finish the install path \ud83d today"},
        {"cwd": "/Users/alex/code/app\ud83d"},
        {"cwd": "/Users/alex/code/app\x00x"},
    ],
    ids=["prompt", "folder", "nul-in-folder"],
)
def test_half_an_emoji_in_a_transcript_does_not_stop_the_run(tmp_path: Path, seed: dict[str, str]) -> None:
    env, _log, got = _install_world(tmp_path)
    _seed(Path(env["HOME"]), **seed)
    done = subprocess.run(CLI, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=60)
    assert done.returncode == 0, done.stderr.decode(errors="replace")
    assert "written by Claude" in done.stdout.decode("utf-8") or "local ranking" in done.stdout.decode("utf-8")
    assert "book the venue" in got.read_text(encoding="utf-8")
    assert list((Path(env["HOME"]) / "Scout" / "action-items").glob("*.md"))
