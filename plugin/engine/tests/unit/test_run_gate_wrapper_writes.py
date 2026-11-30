"""kb-read-gate: a run's write is judged through the programs that run it, and through a copy program's commands.

The write judge stripped only bare modifiers (`sudo`, `nice`, `xargs`…) before the program it judged, so a write
behind `env`, `nohup`, a launcher (`timeout 5`, `stdbuf -o0`, `caffeinate`), a modifier's own options
(`nice -n 5`: `-n` was taken as the program) or `find -exec` went unjudged, and `env -C DIR` moved where a relative
path lands (security review of #842, F11). A copy program's options that run a command (rsync's `-e`, scp's
`-o ProxyCommand=…`, zip's `-TT`, split's `--filter`) weren't judged as commands either, though tar's were (F12).
"""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from scout.kb import hook_paths, live_run
from scout.kb.other_reads import COPY_PROGRAMS, copy_commands, other_reads

RUN = {"SCOUT_MODE": "morning-briefing", "SCOUT_READER": "autonomous"}


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = tmp_path / "home"
    (h / ".claude" / "plugins").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(h))
    for var in ("XDG_CONFIG_HOME", "GIT_CONFIG_GLOBAL", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(var, raising=False)
    return h.resolve()


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    prefix = tmp_path / "brew"
    (prefix / "bin").mkdir(parents=True)
    monkeypatch.setattr(hook_paths, "BREW_PREFIXES", (str(prefix),))
    monkeypatch.setattr(hook_paths, "_ROOTS_CACHE", {})
    v = tmp_path / "vault"
    (v / "knowledge-base").mkdir(parents=True)
    (v / "notes").mkdir()
    (v / "scripts").mkdir()
    (v / ".git" / "hooks").mkdir(parents=True)
    (v / ".git" / "config").write_text("[core]\n")
    (v / ".claude").mkdir()
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v.resolve()


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    s = tmp_path / "scratch"
    s.mkdir()
    return s.resolve()


def _bash(vault: Path, command: str):
    body = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(vault), "session_id": "s1"}
    base = {k: v for k, v in os.environ.items() if k not in ("SCOUT_MODE", "SCOUT_READER")}
    return gate.run(stdin=io.StringIO(json.dumps(body)), env={**base, **RUN})


def _denied(out) -> str:
    assert out is not None, "expected a deny"
    spec = out["hookSpecificOutput"]
    assert spec["permissionDecision"] == "deny"
    return spec["permissionDecisionReason"]


# ----- F11: the programs that run a write ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        # The review's forms.
        "env cp /tmp/x ~/.zshrc",
        "timeout 5 cp /tmp/x .git/hooks/pre-commit",
        "nice -n 5 tee .git/config",
        "stdbuf -o0 cp /tmp/x .git/hooks/pre-commit",
        "timeout 5 tar -xf a.tar -C .git/hooks",
        "env -C ~ cp /tmp/x .zshrc",
        "find /tmp -maxdepth 0 -exec cp /tmp/x ~/.zshrc ';'",
        # env: assignments, -u, -C (here and spelled long), -S's string, with launchers in between.
        "env FOO=1 cp /tmp/x .git/config",
        "env -u FOO cp /tmp/x .git/config",
        "env --chdir=.git cp /tmp/x config",
        "env -C .git/hooks cp /tmp/x pre-commit",
        "env -S 'cp /tmp/x .git/config'",
        "env --split-string='timeout 5 cp /tmp/x .git/config'",
        "nice -n 5 env -C ~ timeout 5 cp /tmp/x .zshrc",
        "/usr/bin/env cp /tmp/x .git/config",
        # nohup and the other launchers, with their values.
        "nohup cp /tmp/x .git/hooks/pre-commit",
        "timeout -s KILL 5 cp /tmp/x .git/config",
        "timeout --kill-after=2 5 cp /tmp/x .git/config",
        "gtimeout 5 cp /tmp/x .git/config",
        "stdbuf -o 0 -e 0 tee .git/config",
        "caffeinate -i cp /tmp/x .git/config",
        "caffeinate -t 5 cp /tmp/x .git/config",
        "arch -arm64 cp /tmp/x .git/config",
        "arch -arch arm64 cp /tmp/x .git/config",
        "sandbox-exec -n no-network cp /tmp/x .git/config",
        "unbuffer cp /tmp/x .git/config",
        "ionice -c 3 cp /tmp/x .git/config",
        "setsid cp /tmp/x .git/config",
        "chronic cp /tmp/x .git/config",
        "parallel -j 2 cp /tmp/x .git/config ::: a",
        # A modifier's own options.
        "nice -n5 tee .git/config",
        "sudo -u root cp /tmp/x .git/config",
        "sudo -uroot cp /tmp/x .git/config",
        "xargs -I{} cp {} .git/hooks/pre-commit",
        "xargs -n 1 cp -t .git/hooks",
        "exec -a name cp /tmp/x .git/config",
        "command -p cp /tmp/x .git/config",
        "time -p cp /tmp/x .git/config",
        # Their own output files.
        "/usr/bin/time -o .git/config true",
        "find /tmp -maxdepth 0 -fprint .git/config",
        "find /tmp -maxdepth 0 -fls .git/hooks/pre-commit",
        # find's commands, each cut at its terminator; -execdir runs in a starting point's folder or its parent's.
        "find /tmp -maxdepth 0 -exec cp /tmp/x .git/config \\;",
        "find /tmp -name x -exec true {} ';' -exec cp /tmp/x .git/config ';'",
        "find /tmp -type f -exec cp -t .git/hooks {} +",
        "find /tmp -maxdepth 0 -ok cp /tmp/x .git/config ';'",
        "find .git/hooks -maxdepth 0 -execdir cp /tmp/x hooks/pre-commit ';'",
        "find .git/hooks -name x -execdir cp /tmp/x pre-commit ';'",
        "find -L /tmp -maxdepth 0 -exec env -C ~ cp /tmp/x .zshrc ';'",
        "gfind /tmp -maxdepth 0 -exec cp /tmp/x .git/config ';'",
    ],
)
def test_a_write_through_a_wrapper_is_denied(vault: Path, command: str) -> None:
    _denied(_bash(vault, command))


@pytest.mark.parametrize(
    "form",
    [
        "env FOO=1 cp /tmp/x {S}/y",
        "env -C {S} cp /tmp/x y",
        "env -S 'cp /tmp/x {S}/y'",
        "timeout 60 cp /tmp/x {S}/y",
        "timeout -s KILL 5 tar -xf /tmp/a.tar -C {S}",
        "nice -n 5 tee {S}/log",
        "stdbuf -oL tee {S}/log",
        "xargs -n 1 cp -t {S}",
        "find {S} -name '*.md' -exec cp {{}} {S}/out ';'",
        "find {S} -type f -exec grep -l x {{}} +",
        "find {S} -name '*.md' -execdir cp {{}} {{}}.bak ';'",
        "find {S} -maxdepth 1 -fprint {S}/list",
        "/usr/bin/time -o {S}/timing true",
        "command -v cp",
    ],
)
def test_an_ordinary_write_through_a_wrapper_passes(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    ("words", "cwd", "expected"),
    [
        (["timeout", "5", "cp", "a", "b"], "", [(["cp", "a", "b"], [], "")]),
        (["nice", "-n", "5", "tee", "f"], "", [(["tee", "f"], [], "")]),
        (["env", "-C", "/d", "A=1", "cp", "a", "b"], "", [(["cp", "a", "b"], [], "/d/")]),
        (["env", "-S", "cp a b", "c"], "x/", [(["cp", "a", "b", "c"], [], "x/")]),
        (["command", "-v", "cp"], "", []),
        (["parallel", "cp", "a", ":::", "b"], "", [(["cp", "a"], [], "")]),
        (["/usr/bin/time", "-o", "t", "ls"], "", [([], ["t"], ""), (["ls"], [], "")]),
        (["find", "s", "-exec", "cp", "{}", "d", ";", "-print"], "", [(["cp", "{}", "d"], [], "")]),
        (["find", "s", "-exec", "cp", "x", "+", "y", "{}", "+"], "", [(["cp", "x", "+", "y", "{}"], [], "")]),
        (["find", "-fprint", "f"], "", [([], ["f"], "")]),
        (
            ["find", "-H", "a/b", "-execdir", "cp", "x", "{}", "+"],
            "w/",
            [(["cp", "x", "{}"], [], "w/a/b/"), (["cp", "x", "{}"], [], "w/a/")],
        ),
        (
            ["find", "-execdir", "cp", "x", "y", ";"],
            "w/",
            [(["cp", "x", "y"], [], "w/"), (["cp", "x", "y"], [], "w/../")],
        ),
    ],
)
def test_run_commands(words: list[str], cwd: str, expected: list[tuple[list[str], list[str], str]]) -> None:
    assert live_run._run_commands(words, cwd) == expected


def test_runner_options_are_read_getopt_style() -> None:
    # `sudo -uroot cmd`: the value is in the same word; the old last-letter rule took `cmd` as -t's value.
    assert live_run._command_word_indexes(["sudo", "-uroot", "cp", "a", "b"]) == [0, 2]
    assert live_run._command_word_indexes(["caffeinate", "-t", "5", "cp"]) == [0, 3]
    assert live_run._command_word_indexes(["arch", "-arch", "arm64", "cp"]) == [0, 3]
    assert live_run._command_word_indexes(["command", "-v", "cp"]) == [0]


# ----- F12: the commands a copy program's options run --------------------------------------------------------


@pytest.mark.parametrize(
    "command",
    [
        "rsync -e 'cp /tmp/x .git/hooks/pre-commit' /tmp/a host:b",
        "rsync --rsh='cp /tmp/x .git/config' /tmp/a host:b",
        "rsync --rsh 'cp /tmp/x .git/config' /tmp/a host:b",
        "rsync --rsync-path='cp /tmp/x ~/.zshrc' /tmp/a host:b",
        "scp -o 'ProxyCommand=cp /tmp/x .git/config' /tmp/a host:b",
        "scp -o 'proxycommand cp /tmp/x .git/config' /tmp/a host:b",
        "scp '-oProxyCommand=cp /tmp/x .git/config' /tmp/a host:b",
        "scp -o 'LocalCommand=cp /tmp/x .git/config' /tmp/a host:b",
        "scp -S 'cp /tmp/x .git/config' /tmp/a host:b",
        "zip -T -TT 'cp /tmp/x .git/config' /tmp/a.zip /tmp/x",
        "zip -T --unzip-command='cp /tmp/x .git/config' /tmp/a.zip /tmp/x",
        "zip -T --unzip-command 'cp /tmp/x .git/config' /tmp/a.zip /tmp/x",
        "gsplit --filter='cp /tmp/x .git/config' /tmp/x",
        "split --filter 'cp /tmp/x .git/config' /tmp/x",
        "tar --info-script='cp /tmp/x .git/config' -tf /tmp/a.tar",
        "tar --rsh-command='cp /tmp/x .git/config' -tf /tmp/a.tar",
        "cpio -t --rsh-command='cp /tmp/x .git/config' < /tmp/a.cpio",
        # tar's, as before.
        "tar -I 'cp /tmp/x .git/config' -tf /tmp/a.tar",
        "tar --checkpoint-action=exec='cp /tmp/x .git/config' -tf /tmp/a.tar",
        # and behind a wrapper.
        "timeout 5 rsync -e 'cp /tmp/x .git/config' /tmp/a host:b",
    ],
)
def test_a_copy_programs_command_is_judged(vault: Path, command: str) -> None:
    _denied(_bash(vault, command))


@pytest.mark.parametrize(
    "form",
    [
        "rsync -e ssh /tmp/a {S}/b",
        "rsync -e 'ssh -p 2222' -a /tmp/src/ {S}/dst",
        "scp -o ConnectTimeout=5 /tmp/x {S}/",
        "scp -o 'ProxyCommand=ssh -W %h:%p jump' /tmp/x {S}/",
        "zip -T {S}/a.zip /tmp/x",
        "gsplit --filter=cat /tmp/x",
        "tar -I zstd -xf /tmp/a.tar.zst -C {S}",
    ],
)
def test_an_ordinary_copy_command_passes(vault: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch)
    assert _bash(vault, command) is None, command


@pytest.mark.parametrize(
    ("name", "args", "commands"),
    [
        ("rsync", ["-e", "ssh -p 2", "--rsync-path=sudo rsync", "a", "h:b"], ["ssh -p 2", "sudo rsync"]),
        ("rsync", ["-ave", "ssh", "a", "h:b"], ["ssh"]),
        ("scp", ["-o", "ProxyCommand=nc %h %p", "-o", "Port=2", "a", "h:b"], ["nc %h %p"]),
        ("scp", ["-oKnownHostsCommand x", "-S", "prog", "a", "h:b"], ["x", "prog"]),
        ("zip", ["-T", "-TT", "unzip -tq", "a.zip", "x"], ["unzip -tq"]),
        ("zip", ["-qTTu", "a.zip", "x"], ["u"]),
        ("zip", ["--unzip-command=t", "a.zip"], ["t"]),
        ("gsplit", ["--filter=gzip", "x"], ["gzip"]),
        ("tar", ["-I", "zstd", "--to-command=c", "--checkpoint-action=exec=e", "-xf", "a"], ["zstd", "c", "e"]),
        ("tar", ["--checkpoint-action=dot", "-xf", "a"], []),
        ("tar", ["xIf", "zstd", "a.tar"], ["zstd"]),
        ("cpio", ["-i", "--rsh-command", "r"], ["r"]),
        ("cp", ["-e", "a", "b"], []),
        ("unzip", ["-d", "x", "a.zip"], []),
    ],
)
def test_copy_commands(name: str, args: list[str], commands: list[str]) -> None:
    assert copy_commands(name, args) == commands


def test_a_copy_programs_commands_are_its_programs() -> None:
    other = other_reads("rsync", ["-e", "ssh", "a", "b"])
    assert other is not None and other.programs == ["ssh"] and other.piped


def test_every_command_option_names_an_option_its_parser_takes_a_value_for() -> None:
    # A command option the row's parser didn't know takes a value would read the command as an operand.
    for name, program in COPY_PROGRAMS.items():
        for spec in program.commands:
            flag = spec.partition("=")[0]
            assert copy_commands(name, [flag, "probe", "a", "b"]) == (["probe"] if "=" not in spec else []), name
