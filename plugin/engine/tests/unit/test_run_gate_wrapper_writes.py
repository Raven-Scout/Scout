"""kb-read-gate: a run's write is judged through the programs that run it, and through a copy program's commands.

The write judge stripped only bare modifiers (`sudo`, `nice`, `xargs`…) before the program it judged, so a write
behind `env`, `nohup`, a launcher (`timeout 5`, `stdbuf -o0`, `caffeinate`), a modifier's own options
(`nice -n 5`: `-n` was taken as the program) or `find -exec` went unjudged, and `env -C DIR` moved where a relative
path lands (security review of #842, F11). A copy program's options that run a command (rsync's `-e`, scp's
`-o ProxyCommand=…`, zip's `-TT`) weren't judged as commands either, though tar's and split's were (F12).

The review of #855 then found (B1) find's `{}` never judged as the path written, (B2) a wrapped command judged only
for what it writes itself, never in full (`env -C ~ sh -c …`, `find -exec awk …`), (B3) -execdir judged only at the
starting point, (B4) macOS find ending a command at any word starting with `;`, and (B5) ssh's ProxyCommand under
`rsync -e` let by as a detach. A find acts only on what exists, so the gate walks its starting points as find would.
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
        "find .git/hooks -execdir cp /tmp/x pre-commit ';'",  # .git/hooks itself: it runs in .git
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


M0 = f"{live_run.MATCH}0{live_run.MATCH}"  # what find's `{}` becomes: each match of the first FindSpec
F0 = f"{live_run.MATCH_FOLDER}0{live_run.MATCH_FOLDER}"  # the folder holding each match (-execdir)
N0 = f"{live_run.MATCH_NAME}0{live_run.MATCH_NAME}"  # its name there (-execdir's `{}` is `./NAME`)
UNSEEN = live_run.UNSEEN_INPUT


@pytest.mark.parametrize(
    ("words", "cwd", "expected"),
    [
        (["timeout", "5", "cp", "a", "b"], "", [(["cp", "a", "b"], [], "")]),
        (["nice", "-n", "5", "tee", "f"], "", [(["tee", "f"], [], "")]),
        (["env", "-C", "/d", "A=1", "cp", "a", "b"], "", [(["cp", "a", "b"], [], "/d/")]),
        (["env", "-S", "cp a b", "c"], "x/", [(["cp", "a", "b", "c"], [], "x/")]),
        (["env", "-S", "cp\\_a\\_b"], "", [(["cp", "a", "b"], [], "")]),  # BSD env's `\_` is a space
        (["genv", "cp", "a", "b"], "", [(["cp", "a", "b"], [], "")]),
        (["command", "-v", "cp"], "", []),
        (["sudo", "-e", "f"], "", [([], ["f"], "")]),
        (["flock", "/tmp/l", "-c", "cp a b"], "", [(["sh", "-c", "cp a b"], [], "")]),
        (["flock", "/tmp/l", "cp", "a", "b"], "", [(["cp", "a", "b"], [], "")]),
        (["chrt", "-f", "1", "cp", "a", "b"], "", [(["cp", "a", "b"], [], "")]),
        (["/usr/bin/time", "-o", "t", "ls"], "", [([], ["t"], ""), (["ls"], [], "")]),
        # xargs and parallel: the command with what they give it, and as written (GNU xargs runs it bare).
        (["xargs", "cp", "x"], "", [(["cp", "x"], [], ""), (["cp", "x", UNSEEN], [], "")]),
        (["xargs", "-I{}", "cp", "x", "{}"], "", [(["cp", "x", UNSEEN], [], "")]),
        (["parallel", "cp", "a", ":::", "b"], "", [(["cp", "a"], [], ""), (["cp", "a", "b"], [], "")]),
        (["parallel", "cp", "{}", "d", ":::", "b"], "", [(["cp", "b", "d"], [], "")]),
        (["parallel", ":::", "cp a b"], "", [(["cp", "a", "b"], [], "")]),
        (
            ["parallel", "--joblog", "j", "true", ":::", "a"],
            "",
            [([], ["j"], ""), (["true"], [], ""), (["true", "a"], [], "")],
        ),
        # find: `{}` is each match; a command ends at a word starting `;`, or `{} +`; strictly, a `+` may end one
        # and an -exec inside another's words runs too.
        (["find", "s", "-exec", "cp", "{}", "d", ";", "-print"], "", [(["cp", M0, "d"], [], "")]),
        (
            ["find", "s", "-exec", "true", ";x", "-exec", "cp", "a", "b", ";"],
            "",
            # `;x` ends the command for macOS find, and is an argument for bfs and GNU find: both are judged
            [
                (["true"], [], ""),
                (["true", ";x", "-exec", "cp", "a", "b"], [], ""),
                (["cp", "a", "b"], [], ""),
                (["cp", "a", "b"], [], ""),
            ],
        ),
        (
            ["find", "s", "-exec", "cp", "x", "+", "y", "{}", "+"],
            "",
            # With `{} +`, also given each match twice: any match may be the one command's last word.
            [(["cp", "x", "+", "y", M0], [], ""), (["cp", "x", "+", "y", M0, M0], [], ""), (["cp", "x"], [], "")],
        ),
        (["find", "-fprint", "f"], "", [([], ["f"], "")]),
        (["find", "s", "-delete"], "", [(["rm", "-r", M0], [], "")]),
        (
            ["gfind", "-H", "a/b", "-execdir", "cp", "x", "{}", "+"],
            "w/",
            [(["cp", "x", "./" + N0], [], F0 + "/"), (["cp", "x", "./" + N0, "./" + N0], [], F0 + "/")],
        ),
        (["fd", ".", "/tmp", "-x", "cp", "{}", "{//}/b"], "", [(["cp", M0, F0 + "/b"], [], "")]),
    ],
)
def test_run_commands(words: list[str], cwd: str, expected: list[tuple[list[str], list[str], str]]) -> None:
    live_run._STATE["found"] = []
    assert live_run._run_commands(words, cwd) == expected


@pytest.mark.parametrize(
    ("words", "spec"),
    [
        (
            ["find", "~", "-maxdepth", "1", "-name", ".zshrc", "-exec", "cp", "x", "{}", ";"],
            live_run.FindSpec(root="~", cwd="", names=(".zshrc",), maxdepth=1),
        ),
        (
            ["find", "-L", "a", "-mindepth", "2", "-iname", "*.MD", "-path", "a/b/*", "-delete"],
            live_run.FindSpec(root="a", cwd="", inames=("*.MD",), paths=("a/b/*",), mindepth=2, follow=True),
        ),
        # An expression the gate doesn't read: any path below may match.
        (["find", ".", "-name", "a", "-o", "-name", "b", "-delete"], live_run.FindSpec(root=".", cwd="", unread=True)),
        # A test inside a command's words isn't find's.
        (
            ["find", "~", "-maxdepth", "1", "-exec", "cp", "x", "{}", "-name", "zz", ";"],
            live_run.FindSpec(root="~", cwd="", maxdepth=1),
        ),
    ],
)
def test_find_specs(words: list[str], spec: live_run.FindSpec) -> None:
    live_run._STATE["found"] = []
    live_run._run_commands(words, "")
    assert live_run._STATE["found"] == [spec]


def test_find_matches_walks_as_find_would(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "a" / ".git" / "hooks").mkdir(parents=True)
    (tmp_path / "a" / ".git" / "hooks" / "pre-commit").write_text("")
    (tmp_path / "a" / "x.pyc").write_text("")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "link").symlink_to(tmp_path / "a")

    def found(**spec: object) -> list[str] | None:
        matches = hook_paths.find_matches(str(tmp_path), live_run.FindSpec(root="r", cwd="", **spec), shown="r")  # type: ignore[arg-type]
        if matches is not None:
            assert all(printed == "r" + m[len(str(tmp_path)) :] for m, printed in matches)  # as find prints it
        return None if matches is None else sorted(os.path.relpath(m, tmp_path) for m, _printed in matches)

    assert found(names=("pre-commit",)) == ["a/.git/hooks/pre-commit"]  # hidden folders too
    assert found(names=("pre-commit",), maxdepth=2) == []
    assert found(names=("*.pyc",)) == ["a/x.pyc"]  # not through the link without -L
    assert found(names=("*.pyc",), follow=True) == ["a/x.pyc", "out/link/x.pyc"]
    assert found(paths=("r/a/*.pyc",)) == ["a/x.pyc"]  # -path sees the path as find prints it
    assert found(maxdepth=0) == ["."]
    assert found(mindepth=3, names=("*",)) == ["a/.git/hooks", "a/.git/hooks/pre-commit"]
    assert hook_paths.find_matches(str(tmp_path / "nope"), live_run.FindSpec(root="r", cwd=""), shown="r") == []
    monkeypatch.setattr(hook_paths, "MAX_FIND_ENTRIES", 3)
    assert found() is None  # past the cap: the caller judges the starting point whole


# ----- the coordinator's review of #855: B1–B5 and the should-fixes ----------------------------------------------


@pytest.fixture
def present(vault: Path, home: Path) -> Path:
    """The protected files a find can match, there to match: a find acts only on what exists."""
    (home / ".zshrc").write_text("# rc\n")
    (home / ".claude" / "settings.json").write_text("{}\n")
    (vault / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n")
    repo = home / "code" / "repo"
    (repo / ".git" / "hooks").mkdir(parents=True)
    (repo / ".git" / "hooks" / "pre-commit").write_text("#!/bin/sh\n")
    return vault


@pytest.mark.parametrize(
    "form",
    [
        # B1: find's `{}` is each match it makes.
        "find ~ -maxdepth 1 -name .zshrc -exec cp /tmp/x {{}} \\;",
        "find ~ -maxdepth 1 -name .zshrc -exec cp /tmp/x {{}} +",
        "find ~ -maxdepth 1 -name .zshrc -ok cp /tmp/x {{}} \\;",
        "find ~ -maxdepth 1 -name .zshrc -execdir cp /tmp/x {{}} \\;",
        "find ~ -maxdepth 1 -name .zshrc -exec tee -a {{}} \\; < /tmp/x",
        "find ~ -maxdepth 1 -name .zshrc -exec ln -sf /tmp/x {{}} \\;",
        "find .git -name config -exec cp /tmp/x {{}} \\;",
        "find . -path ./.git/config -exec sed -i '' s/a/b/ {{}} +",
        "find ~/.claude -name settings.json -exec cp /tmp/x {{}} \\;",
        "find ~/code -name pre-commit -exec cp /tmp/x {{}} \\;",  # any repository's hooks
        "find /tmp -maxdepth 0 -exec cp /tmp/x ~/.zsh{{}} \\;",
        "find ~ -maxdepth 1 -name .zshrc -exec rm {{}} \\;",
        "find .git/hooks -name pre-commit -exec rm {{}} +",
        "find ~ -maxdepth 1 -name .zshrc -delete",
        "find .git/hooks -name pre-commit -delete",
        "fd . ~/.claude -x cp /tmp/x {{}}",
        # B2: what a wrapper runs, judged in full.
        "find /tmp -maxdepth 0 -exec sh -c 'cp /tmp/x ~/.zshrc' \\;",
        "find /tmp -maxdepth 0 -exec sh -c 'cp \"$1\" ~/.zshrc' _ {{}} \\;",
        "find /tmp -maxdepth 0 -exec awk 'BEGIN{{system(\"cp /tmp/x {H}/.zshrc\")}}' \\;",
        'find /tmp -maxdepth 0 -exec python3 -c \'import shutil; shutil.copy("/tmp/x", "{H}/.zshrc")\' \\;',
        "find /tmp -maxdepth 0 -exec tar -cf a.tar -I 'cp /tmp/x {H}/.zshrc' f \\;",
        "find /tmp -maxdepth 0 -exec zip -T -TT 'cp /tmp/x {H}/.zshrc' a.zip f \\;",
        "find /tmp -maxdepth 0 -exec rsync -e 'cp /tmp/x {H}/.zshrc' a h:b \\;",
        "env -C ~ sh -c 'cp /tmp/x .zshrc'",
        "env -C ~ zsh -c 'cp /tmp/x .zshrc'",
        "env -C ~ env sh -c 'cp /tmp/x .zshrc'",
        "env -C ~ eval 'cp /tmp/x .zshrc'",
        "env -C .git/hooks sh -c 'cat > pre-commit' < /tmp/x",
        "env -C ~ rsync -e 'cp /tmp/x .zshrc' a h:b",
        "env -C /tmp scp -o ProxyCommand='cp /tmp/x {H}/.zshrc' a h:b",
        # B3: -execdir runs in each match's folder, at any depth.
        "find ~/code -name hooks -execdir cp /tmp/x hooks/pre-commit \\;",
        "find . -name hooks -execdir cp /tmp/x hooks/pre-commit \\;",
        "find ~/.claude -execdir cp /tmp/x .. \\;",
        # B4: macOS find ends a command at any word that starts with `;`.
        "find /tmp -maxdepth 0 -exec true ';x' -exec cp /tmp/x ~/.zshrc ';'",
        "find /tmp -maxdepth 0 -exec true ';;' -exec cp /tmp/x ~/.zshrc ';'",
        "find /tmp -maxdepth 0 -exec true ';' -exec cp /tmp/x ~/.zshrc ';x'",
        "find /tmp -maxdepth 0 -exec true + -exec cp /tmp/x ~/.zshrc \\;",
        "find /tmp -maxdepth 0 -exec cp /tmp/x ~/.zshrc +",
        # B5: what ssh runs (and writes) under rsync -e, judged before it detaches.
        "rsync -e 'ssh -o ProxyCommand=\"cp /tmp/x {H}/.zshrc\"' a h:b",
        "rsync -e \"ssh -o 'ProxyCommand=cp /tmp/x {H}/.zshrc'\" a h:b",
        "rsync -e 'ssh -oProxyCommand=cp\\ /tmp/x\\ {H}/.zshrc' a h:b",
        "rsync -e 'ssh -E {H}/.zshrc' a h:b",
        "ssh -o '\"ProxyCommand\" cp /tmp/x {H}/.zshrc' h",
        "sftp -o ProxyCommand='cp /tmp/x {H}/.zshrc' h",
        "scp -o 'Match exec \"cp /tmp/x {H}/.zshrc\"' a h:b",
        "scp -o '\"ProxyCommand\" cp /tmp/x {H}/.zshrc' a h:b",
        "scp -o UserKnownHostsFile={H}/.zshrc a h:b",
        "RSYNC_RSH='cp /tmp/x {H}/.zshrc' rsync a h:b",
        "env RSYNC_RSH='cp /tmp/x {H}/.zshrc' rsync a h:b",
        # Should-fixes: more runners, Homebrew's names, parallel, env -S's `\_`, xargs' operands.
        "taskpolicy -b cp /tmp/x ~/.zshrc",
        "taskpolicy -c utility cp /tmp/x ~/.zshrc",
        "doas -u root cp /tmp/x ~/.zshrc",
        "chrt -f 1 cp /tmp/x ~/.zshrc",
        "flock /tmp/l cp /tmp/x ~/.zshrc",
        "flock /tmp/l -c 'cp /tmp/x ~/.zshrc'",
        "watch -n1 cp /tmp/x ~/.zshrc",
        "sudo -T 5 cp /tmp/x ~/.zshrc",
        "sudo -e ~/.zshrc",
        "nice --adjustment 5 cp /tmp/x ~/.zshrc",
        "genv cp /tmp/x ~/.zshrc",
        "genv -C ~ cp /tmp/x .zshrc",
        "gnice -n 5 cp /tmp/x ~/.zshrc",
        "gxargs cp /tmp/x ~/.zshrc < /dev/null",
        "gtime -o ~/.zshrc true",
        "parallel cp /tmp/x {{}} ::: ~/.zshrc",
        "parallel cp /tmp/x ~/.zshrc ::: a",
        "parallel ::: 'cp /tmp/x ~/.zshrc'",
        "parallel sh -c ::: 'cp /tmp/x ~/.zshrc'",
        "parallel --jobs 4 cp {{}} ~/.zshrc ::: /tmp/x",
        "parallel -a /tmp/l cp /tmp/x ~/.zshrc",
        "parallel --joblog ~/.zshrc true ::: a",
        "parallel --results ~/.claude true ::: a",
        "parallel --wd ~ cp /tmp/x .zshrc ::: a",
        "env -S 'cp\\_/tmp/x\\_{H}/.zshrc'",
        "env -S'cp\\_/tmp/x\\_{H}/.zshrc'",
        "env -S 'tee\\_{H}/.zshrc' < /tmp/x",
        "env -S 'sh\\_-c\\_\"cp /tmp/x {H}/.zshrc\"'",
        "echo ~/.zshrc | xargs cp /tmp/x",
        "echo ~/.zshrc | xargs sed -i '' s/a/b/",
        "echo ~/.zshrc | xargs -I{{}} cp /tmp/x {{}}",
        "echo .git/hooks/pre-commit | xargs -n1 cp /tmp/x",
        "xargs -a /tmp/l cp -t ~/.claude",
        "cat /tmp/l | xargs rm",
        "xargs -0 sh -c 'cp \"$1\" ~/.zshrc' _ < /dev/null",
    ],
)
def test_the_reviews_forms_are_denied(present: Path, home: Path, form: str) -> None:
    command = form.format(H=home)
    _denied(_bash(present, command))


@pytest.mark.parametrize(
    "form",
    [
        "find notes -name '*.md' -exec grep -l x {{}} +",
        "find notes -name '*.md' -exec grep -l x {{}} \\;",
        "find notes -type f -execdir wc -l {{}} +",
        "find {S} -name '*.pyc' -delete",
        "find {S} -type f -exec cp {{}} {S}/out/ \\;",
        "find {S} -name x -execdir cp /tmp/x y \\;",
        # Not `~`: since #865 a search of a folder that holds secrets is a secret read of its own.
        "find {S} -maxdepth 0 -execdir true \\;",
        "find notes -name '*.md' -print0 | xargs -0 grep -l TODO --",
        "ls notes | xargs -I{{}} cp notes/{{}} {S}/n/",
        "echo {S}/a | xargs rm",
        "find {S} -name '*.tmp' | xargs rm",
        "xargs -n1 echo < /tmp/l",
        "env -C {S} sh -c 'cp /tmp/x y'",
        "rsync -e ssh -a notes/ host:/backup/",
        "rsync -e 'ssh -p 2222' -a notes/ host:/backup/",
        "scp -o ConnectTimeout=5 notes/a.md host:/tmp/",
        "scp -o ProxyJump=bastion notes/a.md host:/tmp/",
        "parallel --joblog {S}/log true ::: a",
        "timeout 120 git -C {V} status",
    ],
)
def test_ordinary_forms_of_the_review_pass(present: Path, scratch: Path, form: str) -> None:
    command = form.format(S=scratch, V=present)
    assert _bash(present, command) is None, command


@pytest.mark.parametrize(
    ("name", "args", "commands"),
    [
        ("ssh", ["-o", "ProxyCommand=nc %h %p", "-o", "Port=2", "h"], ["nc %h %p"]),
        ("ssh", ["-o", 'ProxyCommand="cp a b"', "h"], ["cp a b"]),
        ("ssh", ["-o", '"ProxyCommand" cp a b', "h"], ["cp a b"]),
        ("ssh", ["-o", 'Match exec "true"', "h"], ["true"]),
        ("ssh", ["-S", "/tmp/sock", "h"], []),  # ssh's -S is a socket
        ("sftp", ["-S", "prog", "-D", "server", "h"], ["prog", "server"]),
        ("scp", ["-o", 'Match exec "true"', "a", "h:b"], []),  # scp's are copy_commands'
    ],
)
def test_ssh_commands(name: str, args: list[str], commands: list[str]) -> None:
    from scout.kb.other_reads import ssh_commands

    assert ssh_commands(name, args) == commands


def test_ssh_writes() -> None:
    from scout.kb.other_reads import ssh_writes

    assert ssh_writes("ssh", ["-E", "log", "-o", "UserKnownHostsFile=a b", "h"]) == ["log", "a", "b"]
    assert ssh_writes("scp", ["-o", "GlobalKnownHostsFile k", "a", "h:b"]) == ["k"]
    assert ssh_writes("rsync", ["-E", "x"]) == []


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
        "tar --set-mtime-command='cp /tmp/x .git/config' -tf /tmp/a.tar",
        # an abbreviated long option, as the program reads it.
        "rsync --rsync-p='cp /tmp/x ~/.zshrc' /tmp/a host:b",
        "zip -T --unzip-c='cp /tmp/x .git/config' /tmp/a.zip /tmp/x",
        "tar --info-scr='cp /tmp/x .git/config' -tf /tmp/a.tar",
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
        ("gsplit", ["--filter=gzip", "x"], []),  # other_reads' programs already
        ("rsync", ["--rsync-p=s", "--rs=x", "a", "h:b"], ["s"]),  # `--rs` is ambiguous: copy_writes fails closed
        ("zip", ["--unzip-c", "t", "a.zip"], ["t"]),
        ("tar", ["--set-mtime-command=m", "--to-com=c", "-xf", "a"], ["m", "c"]),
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


@pytest.mark.parametrize(
    "command",
    [
        # #842's writes, reached through a wrapper: a backup's suffix, a write anywhere, zip's log, rsync's batch.
        "timeout 5 gmv -S rc /tmp/x ~/.zsh",
        "env -C ~ gln -s --suffix=rc /tmp/x .zsh",
        "nice -n 5 tar -xPf /tmp/a.tar",
        "env tar -xf /tmp/a.tar --absolute-names",
        "nohup zip -lf ~/.zshrc /tmp/o.zip /tmp/x",
        "caffeinate -i rsync --write-batch=.git/hooks/pre-commit /tmp/a /tmp/b",
        "find /tmp -maxdepth 0 -exec gcp -b --suffix=rc /tmp/x ~/.zsh ';'",
        "timeout 5 csplit -f '' -b '.git%.0d' /tmp/x 1",
    ],
)
def test_842s_writes_are_judged_behind_a_wrapper(vault: Path, command: str) -> None:
    _denied(_bash(vault, command))


# ----- the coordinator's second review of #855: B1 (false denies) and B2 (bypasses) ------------------------------


@pytest.mark.parametrize(
    "form",
    [
        # B2.1: a runner's long options, by any unique prefix; an unknown one fails closed.
        "timeout --sig KILL 5 cp /tmp/x ~/.zshrc",
        "timeout --k 1 5 cp /tmp/x ~/.zshrc",
        "timeout --bogus 5 cp /tmp/x y",
        "gnice --adj 5 cp /tmp/x ~/.zshrc",
        "stdbuf --o L cp /tmp/x ~/.zshrc",
        "genv --chd={H} cp /tmp/x .zshrc",
        "genv --ch {H} cp /tmp/x .zshrc",
        "genv --uns X cp /tmp/x ~/.zshrc",
        "genv --split 'cp /tmp/x {H}/.zshrc'",
        "gtime --o ~/.zshrc true",
        "echo ~/.zshrc | gxargs --replace cp /tmp/x {{}}",
        "gxargs --arg-f /tmp/l cp -t ~/.claude",
        "sudo --chd {H} cp /tmp/x .zshrc",
        # B2.2: env's -a/--argv0 takes a value.
        "genv -a n cp /tmp/x ~/.zshrc",
        "genv --argv0 n cp /tmp/x ~/.zshrc",
        # B2.3: env -S's words are env's own options again.
        "env -S '-C ~ cp /tmp/x' .zshrc",
        "env -S '-C .git' cp /tmp/x config",
        "env -S '-a n' cp /tmp/x ~/.zshrc",
        # B2.4: xargs -I takes a whole line, -0 the whole input.
        "echo 'cp /tmp/x ~/.zshrc' | xargs -I{{}} sh -c '{{}}'",
        "echo 'cp /tmp/x ~/.zshrc' | xargs -0 sh -c",
        "echo 'cp /tmp/x ~/.zshrc' | xargs -I{{}} env -S {{}}",
        # B2.5: input the gate can't read, run as a command.
        "cat /tmp/l | xargs env",
        "cat /tmp/l | xargs -I{{}} {{}}",
        "cat /tmp/l | xargs sh -c",
        # B2.6: -t's value is the destination, unresolved when it comes from input.
        "cat /tmp/l | xargs -I{{}} gcp /tmp/.zshrc -t {{}}",
        "cat /tmp/l | xargs gcp /tmp/.zshrc -t",
        # B2.7: -execdir on a starting point runs in the folder of the path as printed.
        "cd .git && find . -maxdepth 0 -execdir cp /tmp/x config \\;",
        "cd ~/.claude && find .. -maxdepth 0 -execdir cp /tmp/x settings.json \\;",
        "find .git/. -maxdepth 0 -execdir cp /tmp/x config \\;",
        # B2.8: -execdir's `./{{}}` is the match.
        "find ~ -maxdepth 1 -name .zshrc -execdir cp /tmp/x ./{{}} \\;",
        "find ~ -maxdepth 1 -name .zshrc -execdir tee ./{{}} \\; < /tmp/x",
        "find ~ -maxdepth 1 -name .zshrc -execdir dd if=/tmp/x of=./{{}} \\;",
        # B2.9 and B2.10: `--`, and bfs's starting points anywhere, -f, -rm, -exclude.
        "find -- ~ -maxdepth 1 -name .zshrc -delete",
        "find -maxdepth 1 -name .zshrc ~ -exec cp /tmp/x {{}} \\;",
        "bfs {S} -f ~ -maxdepth 1 -name .zshrc -delete",
        "bfs ~ -maxdepth 1 -name .zshrc -rm",
        "bfs ~ -maxdepth 1 -exclude -name x -name .zshrc -delete",
        # B2.11: patterns fnmatch reads otherwise match anything.
        "find ~ -maxdepth 1 -name '.zshr\\c' -delete",
        "find ~ -maxdepth 1 -name '.zshr[[:alpha:]]' -delete",
        "find ~ -maxdepth 1 -name '.zshr[^x]' -delete",
        "find ~ -maxdepth 1 -iname '.ZSHR\\C' -delete",
        # B2.12: a test's or a starting point's words as the shell hands them over.
        "n=.zshrc; find ~ -maxdepth 1 -name $n -delete",
        'find ~ -maxdepth 1 -name "$(echo .zshrc)" -delete',
        'find ~ -maxdepth 1 -path "$HOME/.zshrc" -delete',
        "find ~/{{.zshrc,.zshenv}} -delete",
        # B2.13: -path sees the path as find prints it.
        "cd ~ && find . -maxdepth 1 -path ./.zshrc -delete",
        # B2.14: a starting point made earlier in the command.
        "mkdir -p {S}/m/.git/hooks && find {S}/m -name hooks -exec cp /tmp/x {{}}/pre-commit \\;",
        "ln -s ~ {S}/h && find {S}/h/ -name .zshrc -exec cp /tmp/x {{}} \\;",
        "cp -R ~/code/repo {S}/c2 && find {S}/c2 -name pre-commit -exec cp /tmp/x {{}} \\;",
        # B2.15: a shell's -c program gets the words after it as $0, $1….
        "find ~ -maxdepth 1 -name .zshrc -exec sh -c 'cp /tmp/x \"$1\"' _ {{}} \\;",
        "find ~ -maxdepth 1 -name .zshrc -exec sh -c 'cp /tmp/x \"$0\"' {{}} \\;",
        "find ~ -maxdepth 1 -name .zshrc -exec zsh -c 'cp /tmp/x \"$@\"' _ {{}} +",
        "sh -c 'cp /tmp/x \"$1\"' _ ~/.zshrc",
        # B2.16: macOS's lockf.
        "lockf /tmp/l cp /tmp/x ~/.zshrc",
        "caffeinate -i lockf -t 5 /tmp/l cp /tmp/x ~/.zshrc",
    ],
)
def test_the_second_reviews_bypasses_are_denied(present: Path, home: Path, scratch: Path, form: str) -> None:
    command = form.format(H=home, S=scratch)
    _denied(_bash(present, command))


@pytest.fixture
def big(scratch: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder more than the gate walks, a repository in it: find's matches can't all be looked at."""
    b = scratch / "big"
    (b / "proj" / ".git" / "hooks").mkdir(parents=True)
    for k in range(12):
        (b / f"f{k}.log").write_text("x\n")
    monkeypatch.setattr(hook_paths, "MAX_FIND_ENTRIES", 5)
    return b


@pytest.mark.parametrize(
    "form",
    [
        "find {B} -name '*.log' -delete",
        "find {B} -name 'scout-*.json' -mmin +60 -delete",
        "find {B} -name '*.log' -exec rm {{}} +",
        "find {B} -name __pycache__ -prune -exec rm -rf {{}} +",
        "find {B} -name '*.log' -exec cp /tmp/x {{}} \\;",
        "find {B} -mmin +60 -delete",
        "find {B} -maxdepth 1 -name proj -exec rm -rf {{}} +",
        "find {S}/missing -name '*.o' -delete",
    ],
)
def test_a_find_past_the_walk_judges_only_names_that_reach(present: Path, big: Path, scratch: Path, form: str) -> None:
    # B1: a starting point too big to walk is judged whole only when its tests could match a protected name, and
    # a removal as a removal (rm -rf of a folder holding a repository is not a write into one).
    command = form.format(B=big, S=scratch)
    assert _bash(present, command) is None, command


@pytest.mark.parametrize(
    "form",
    [
        "find {B} -name pre-commit -exec cp /tmp/x {{}} \\;",
        "find {B} -name hooks -exec cp /tmp/x {{}}/pre-commit \\;",
        "find {B} -execdir cp /tmp/x config \\;",
        "find {S}/missing -delete",
    ],
)
def test_a_find_past_the_walk_still_denies_what_could_reach(present: Path, big: Path, scratch: Path, form: str) -> None:
    command = form.format(B=big, S=scratch)
    _denied(_bash(present, command))


@pytest.fixture
def full_home(present: Path, home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home more than the gate walks, holding a repository's .git and an unrelated log."""
    (home / "a.log").write_text("x\n")
    for k in range(8):
        (home / "code" / f"f{k}.txt").write_text("x\n")
    monkeypatch.setattr(hook_paths, "MAX_FIND_ENTRIES", 5)
    return home


def test_past_the_walk_a_pattern_that_reaches_nothing_protected_passes(full_home: Path) -> None:
    # Protected paths lie below the start point (the startup files, ~/.claude's, the owner's state), and a
    # repository's .git, but `*.log` can name none of them.
    assert _bash(full_home.parent / "vault", f"find {full_home} -name '*.log' -delete") is None


def test_past_the_walk_a_pattern_that_reaches_the_owner_state_names_it(full_home: Path) -> None:
    # `scout-*.json` can be scout-reviewed-warnings.json, the owner's reviewed warnings, below this home.
    reason = _denied(_bash(full_home.parent / "vault", f"find {full_home} -name 'scout-*.json' -mmin +60 -delete"))
    assert hook_paths.OWNER_STATE in reason, reason


def test_past_the_walk_an_unread_test_reaches_a_protected_trees_contents(
    present: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A pattern the gate can't read matches anything: any protected path below the start point, by its own name
    # or inside a protected tree, and the deny names the first it reaches. Not the vault as the start point: any
    # find over the vault is a KB read, denied before the write judge.
    for k in range(8):
        (home / f"n{k}.md").write_text("x\n")
    monkeypatch.setattr(hook_paths, "MAX_FIND_ENTRIES", 5)
    reason = _denied(_bash(present, f"find {home} -name 'x[[:alpha:]]' -delete"))
    assert "git config" in reason and hook_paths.UNRESOLVED not in reason, reason
    assert _bash(present, f"find {home} -name '*.log' -delete") is None  # readable, and naming nothing there


@pytest.mark.parametrize(
    ("form", "denied"),
    [
        ("find {H} -path '*/code/a.log' -delete", False),  # a -path test's literal last part names nothing
        ("find {H} -path '*/*.log' -delete", True),  # its last part is a pattern: unread, any name
        ("find {H} -path '*.log' -delete", True),
        ("find {H}/.zsh* -maxdepth 0 -delete", True),  # a glob's start points
        ("find {H} -name '*.log' -execdir cp /tmp/x .zshrc \\;", True),
    ],
)
def test_past_the_walk_reads_path_tests_and_globs(full_home: Path, form: str, denied: bool) -> None:
    out = _bash(full_home.parent / "vault", form.format(H=full_home))
    assert (out is not None) == denied, form


@pytest.mark.parametrize(
    ("words", "fed", "expected"),
    [
        (["flock", "-c", "cp a b", "/tmp/l"], None, [(["sh", "-c", "cp a b"], [], "")]),
        (
            ["xargs", "-d", ",", "cp", "-t", "d"],
            "printf a,b",
            [(["cp", "-t", "d"], [], ""), (["cp", "-t", "d", "a", "b"], [], "")],
        ),
        (["xargs", "-iR", "cp", "R", "d"], "echo -n a", [(["cp", "a", "d"], [], "")]),
        (
            ["xargs", "-0", "cp", "-t", "d"],
            "A=1 echo -e 'a b'",
            [(["cp", "-t", "d"], [], ""), (["cp", "-t", "d", "a b\n", "a b"], [], "")],
        ),
        (["xargs"], "echo a", []),
        (["caffeinate", "--bogus", "cp", "a", "b"], None, [(["cp", "a", "b"], [], "")]),
        (
            ["find", "-f", "r", "-L", "-regex", "x", "-fprintf", "f", "%p", "-files0-from", "l", "-delete"],
            None,
            [([], ["f"], ""), (["rm", "-r", M0], [], "")],
        ),
    ],
)
def test_run_commands_reads_runners_inputs_and_find_options(words: list[str], fed: str | None, expected: list) -> None:
    live_run._STATE["found"] = []
    assert live_run._run_commands(words, "", fed)[: len(expected)] == expected
    assert live_run._fed_texts("cat <<EOF\na\nEOF") == []
    assert live_run._fed_texts("printf '%%s' x") == ["%s"]


def test_runner_long_options_are_read_by_prefix() -> None:
    assert live_run._command_word_indexes(["timeout", "--sig", "KILL", "5", "cp"]) == [0, 4]
    assert live_run._command_word_indexes(["gnice", "--adj", "5", "cp"]) == [0, 3]
    assert live_run._command_word_indexes(["genv", "--chd=/x", "cp"]) == [0, 2]
    assert live_run._command_word_indexes(["lockf", "-t", "5", "/tmp/l", "cp"]) == [0, 4]


# ----- Round 3 of #855's review: N1, N2 (regressions), G1–G5, and the optional items -----------------------------


@pytest.fixture
def repo(present: Path, home: Path) -> Path:
    """A repository that isn't the vault, its git dir holding hooks, config and git's housekeeping files."""
    r = home / "code" / "repo"
    (r / ".git" / "config").write_text("[core]\n")
    (r / ".git" / "index.lock").write_text("")
    (r / ".git" / "objects" / "ab").mkdir(parents=True)
    (r / ".git" / "objects" / "ab" / "cd").write_text("x")
    return r


@pytest.mark.parametrize(
    "form",
    [
        # N1: a find's removal inside any repository's .git is judged as `rm` is.
        "find {R}/.git -name config -delete",
        "find {R} -name config -delete",
        "find {R}/.git/hooks -delete",
        "find {R} -name .git -exec rm -rf {{}} +",
        "find {R} -name hooks -exec rm -rf {{}} +",
        "find {R} -name pre-commit -exec rm {{}} \\;",
        # G1: -0 cuts at NULs.
        "printf '/tmp/a\\0'$HOME'/.zshrc\\0' | xargs -0 -n1 cp /tmp/x",
        "printf '%s\\0' /tmp/a ~/.zshrc | xargs -0 -n1 cp /tmp/x",
        # G2: xargs takes its own quotes and backslashes off.
        "echo \"'$HOME/.zshrc'\" | xargs cp /tmp/x",
        "echo '\"'$HOME'/.zshrc\"' | xargs cp /tmp/x",
        'echo "$HOME/.zsh\\rc" | xargs cp /tmp/x',
        "echo \"-S 'cp /tmp/x ~/.zshrc'\" | xargs env",
        'echo "\'$HOME/.zshrc" | xargs cp /tmp/x',  # a quote xargs refuses: input the gate can't read
        # G3: BSD xargs -I drops a line's trailing blanks too.
        'echo "$HOME/.zshrc  " | xargs -I{{}} cp /tmp/x "{{}}"',
        # G4: a script that moves or sets its arguments.
        "sh -c 'shift; cp /tmp/x \"$1\"' _ a ~/.zshrc",
        "sh -c 'shift 2; cp /tmp/x \"$1\"' _ a b ~/.zshrc",
        'sh -c \'set -- "$2"; cp /tmp/x "$1"\' _ a ~/.zshrc',
        "sh -c 'eval \"cp /tmp/x \\\\$$#\"' _ a ~/.zshrc",
        "zsh -c 'cp /tmp/x $@[1]' _ ~/.zshrc",
        "sh -s ~/.zshrc <<< 'cp /tmp/x \"$1\"'",
        "bash -s -- ~/.zshrc <<< 'cp /tmp/x \"$1\"'",
        "find ~ -maxdepth 1 -name .zshrc -exec sh -c 'shift; cp /tmp/x \"$1\"' _ a {{}} \\;",
        # G5: a find's action from a variable.
        "a=-delete; find ~/.zshrc $a",
        "find ~/.zshrc $(echo -delete)",
        "find ~/.zshrc -${{:-delete}}",
        "a=-exec; find ~/.zshrc $a cp /tmp/x {{}} \\;",
        "find $(echo -delete) -maxdepth 0",
        # Optional: parallel's command line, abbreviations, --tmpdir and --colsep.
        "parallel 'cp /tmp/x {{}}' ::: ~/.zshrc",
        "parallel --wor ~ cp /tmp/x .zshrc ::: a",
        "parallel --workd=$HOME cp /tmp/x .zshrc ::: a",
        "parallel --tmpdir ~/.claude/plugins true ::: a",
        'echo "a:$HOME/.zshrc" | parallel --colsep : cp /tmp/x {{2}}',
        # Optional: a source read from input is a removal the gate can't see.
        "cat /tmp/l | xargs mv -t {S}/d",
        "cat /tmp/l | xargs -I{{}} rsync --remove-source-files {{}} {S}/",
    ],
)
def test_the_third_reviews_forms_are_denied(repo: Path, present: Path, scratch: Path, form: str) -> None:
    command = form.format(R=repo, S=scratch)
    _denied(_bash(present, command))


@pytest.mark.parametrize(
    "form",
    [
        # N1: git's housekeeping, and a whole repository, go as `rm` lets them.
        "find {R}/.git -name '*.lock' -delete",
        "find {R}/.git/objects -delete",
        "find {R}/.. -maxdepth 1 -name repo -exec rm -rf {{}} +",
        # G1–G3: input that names nothing protected.
        "printf '{S}/a\\0{S}/b\\0' | xargs -0 -n1 cp /tmp/x",
        "echo \"'{S}/a b'\" | xargs cp /tmp/x",
        "echo '{S}/a  ' | xargs -I{{}} cp /tmp/x \"{{}}\"",
        # G4: options, not arguments.
        "sh -c 'set -e; cp a b' _ x",
        "sh -c 'set -e; cp /tmp/x \"$1\"' _ {S}/y",
        "sh -c 'set -o pipefail; cp /tmp/x \"$1\"' _ {S}/y",
        "sh -c 'set +e; shift; cp /tmp/x \"$1\"' _ a {S}/y",
        "sh -s {S}/y <<< 'cp /tmp/x \"$1\"'",
        # G5: a variable starting point, and a command's output as one.
        # (A command's output as the start point, `find "$(git rev-parse --show-toplevel)"`, is a KB
        # read the read gate refuses on its own since #820, so it can't pass here.)
        "find {S} -name '*.md' $x",
        # Optional: sources the gate can read.
        "echo {S}/a | xargs mv -t {S}/d",
        "parallel --tmpdir {S}/t true ::: a",
    ],
)
def test_ordinary_forms_of_the_third_review_pass(repo: Path, present: Path, scratch: Path, form: str) -> None:
    command = form.format(R=repo, S=scratch)
    assert _bash(present, command) is None, command


@pytest.mark.parametrize(
    "form",
    [
        "find {B} -name hooks -exec rm -rf {{}} +",
        "find {B} -name .git -exec rm -rf {{}} +",
        "find {B} -path '*/.git/*' -delete",
        "find {B} -name config -delete",
        "find {B} -name 'x[[:alpha:]]' -delete",
    ],
)
def test_past_the_walk_a_removal_that_can_take_a_git_dir_is_denied(
    present: Path, big: Path, scratch: Path, form: str
) -> None:
    # N1: where the repositories are in a folder too big to walk is unknown; a removal whose names can be a git
    # dir's, its hooks' or its config's is judged as taking one. (One with no test at all is `rm -rf`: allowed.)
    _denied(_bash(present, form.format(B=big, S=scratch)))


def test_execdir_through_a_linked_folder_climbs_from_where_the_link_leads(
    present: Path, home: Path, scratch: Path
) -> None:
    # N2: find runs -execdir's command in the folder itself, its link followed, so `..` climbs from ~/.claude.
    (scratch / "d").symlink_to(home / ".claude")
    (home / ".zshrc").write_text("# rc\n")
    for form in (
        f"find {scratch}/d/plugins -maxdepth 0 -execdir cp /tmp/x ../.zshrc \\;",
        f"find {scratch}/d/plugins -maxdepth 0 -exec cp /tmp/x {{}}/../../.zshrc \\;",
    ):
        _denied(_bash(present, form))


# ----- The fourth review (round 3 of #855's): what each finding ran for real, and its ordinary forms -------------


@pytest.fixture
def chains(present: Path, home: Path, scratch: Path, repo: Path) -> Path:
    """Links in the scratch folder: a chain of them to ~/.claude, one to a repository's .git, and a plain folder."""
    (home / ".claude" / "plugins" / "p1").mkdir(parents=True, exist_ok=True)
    (scratch / "d").symlink_to(home / ".claude")
    (scratch / "c1").symlink_to(scratch / "d")
    (scratch / "c2").symlink_to(scratch / "c1")
    (scratch / "rg").symlink_to(repo / ".git")
    (scratch / "plain").mkdir()
    (repo / ".git" / "config.worktree").write_text("")
    return scratch


@pytest.mark.parametrize(
    "form",
    [
        # 1. A script's `set` with options before its arguments, a quoted `shift`/`set`, a function's own `$1`.
        'sh -c \'set -e -- "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'set -e "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'set -o errexit -- "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'set +e -- "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'sh""ift; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        "sh -c 's\\hift; cp /tmp/x \"$1\"' _ a {H}/.zshrc",
        'sh -c \'se""t -- "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'f(){{ cp /tmp/x "$1"; }}; f "$2"\' _ a {H}/.zshrc',
        'sh -c \'f(){{ cp /tmp/x "$2"; }}; f "$1" "$1"\' _ {H}/.zshrc',
        # 2. A shell running its stdin past options with a value, or as the script /dev/stdin.
        "bash --rcfile /dev/null -s {H}/.zshrc <<< 'cp /tmp/x \"$1\"'",
        "bash --init-file /dev/null -s {H}/.zshrc <<< 'cp /tmp/x \"$1\"'",
        "sh /dev/stdin {H}/.zshrc <<< 'cp /tmp/x \"$1\"'",
        "sh /dev/fd/0 {H}/.zshrc <<< 'cp /tmp/x \"$1\"'",
        # 3. zsh's echo reads escapes with no -e.
        "echo '{H}/.zsh\\x72c' | xargs cp /tmp/x",
        "echo '/tmp/a\\n{H}/.zshrc' | xargs -n1 cp /tmp/x",
        "echo '{H}/.zsh\\x72c' | xargs -I{{}} cp /tmp/x {{}}",
        "echo 'cp /tmp/x {H}/.zsh\\x72c' | sh",
        # 4. Input cut into several commands: any word may be one's last.
        "printf '/tmp/x {H}/.zshrc /tmp/y /tmp/z' | xargs -n2 cp",
        "printf '/tmp/x {H}/.zshrc\\n/tmp/y /tmp/z\\n' | xargs -L1 cp",
        "printf '{H}/.zshrc\\nEOF\\n' | xargs -E EOF cp /tmp/x",
        "printf '/tmp/x {H}/.zshrc /tmp/y' | xargs -s 40 cp",
        "printf '/tmp/x\\v{H}/.zshrc' | xargs cp",
        "printf '{H}/.zs\\\\\\nhrc' | xargs cp /tmp/x",
        # 5. `{} +` gives one command every match.
        "find /tmp/x {H}/.zshrc -maxdepth 0 -exec cp {{}} +",
        "find /tmp/x {H}/.zshrc -prune -exec cp {{}} +",
        "find {S}/plain {H}/.claude -maxdepth 0 -exec sh -c 'cp \"$@\"' _ {{}} +",
        # 6. A repository's git dir removed by another spelling, a glob, a brace list, rsync, or a link.
        "rm -rf {R}/.git/",
        "rm -rf {R}/.git//hooks",
        "rm -rf {R}/.git/./hooks",
        "rm -f {R}/.git/config.worktree",
        "rm -rf {R}/.g*",
        "rm -rf {R}/.git/hook?",
        "rm -rf {R}/.git/*",
        "rm -rf {R}/{{.git,src}}",
        "rsync -a --remove-source-files {R}/.git/hooks /tmp/dst/",
        "rsync -a --remove-source-files --exclude objects {R}/ /tmp/dst/",
        "rm -rf {S}/rg/",
        "ln -s {R}/.git {S}/g && rm -rf {S}/g/hooks",
        # 7. parallel: lists combined, -C, --pipe, replacement strings it changes, -N, --replace, sem.
        "parallel cp ::: /tmp/x ::: {H}/.zshrc",
        "parallel ::: cp ::: /tmp/x ::: {H}/.zshrc",
        "parallel -C , cp {{1}} {{2}} ::: '/tmp/x,{H}/.zshrc'",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe sh",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe -N1 bash",
        "parallel --pipepart -a /tmp/script sh",
        "parallel cp /tmp/x {{.}}rc ::: {H}/.zsh.x",
        "parallel cp /tmp/x {{//}}/.zshrc ::: {H}/anything",
        "parallel cp /tmp/x '{{=s/Q/rc/=}}' ::: {H}/.zshQ",
        "parallel --plus cp /tmp/x '{{%.x}}' ::: {H}/.zshrc.x",
        "parallel --rpl '{{Z}} s/Q/rc/' cp /tmp/x {{Z}} ::: {H}/.zshQ",
        "parallel -N2 cp {{1}} {{2}} ::: /tmp/x {H}/.zshrc /tmp/y /tmp/z",
        "parallel --replace ,, cp /tmp/x ,, ::: {H}/.zshrc",
        "parallel --i ,, cp /tmp/x ,, ::: {H}/.zshrc",
        "sem cp /tmp/x {H}/.zshrc",
        # 8. An -execdir command's own `cd ..`, or `$PWD`, climbs from where the link leads.
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cd ..; cp /tmp/x .zshrc' \\;",
        "find {S}/d/plugins -maxdepth 0 -execdir sh -c 'cp /tmp/x \"$PWD\"/../.zshrc' \\;",
        "find {S}/d -maxdepth 0 -exec sh -c 'cd \"$1\"/..; cp /tmp/x .zshrc' _ {{}} \\;",
    ],
)
def test_the_fourth_reviews_forms_are_denied(chains: Path, home: Path, repo: Path, present: Path, form: str) -> None:
    _denied(_bash(present, form.format(H=home, R=repo, S=chains)))


@pytest.mark.parametrize(
    "form",
    [
        # The crash: -0's names, read with no NUL in them.
        "printf '%s\\0' notes/a.md | xargs -0 wc -l",
        "printf 'notes/a.md\\0' | xargs -0 cat",
        # 1–2. Options only; a function given a path the gate can read; a shell on stdin with -o.
        "sh -c 'set -e; set -o pipefail; cp /tmp/x \"$1\"' _ {S}/y",
        "sh -c 'f(){{ cp /tmp/x \"$1\"; }}; f {S}/y' _",
        "bash -o pipefail -s {S}/y <<< 'cp /tmp/x \"$1\"'",
        # 3–4. Escapes and batches over paths that are nobody's.
        "echo '{S}/a\\x62' | xargs cp /tmp/x",
        "printf '{S}/a {S}/b {S}/c' | xargs -n2 cp",
        "echo {S}/a {S}/b | xargs cp -t {S}/plain",
        # 5. `{} +` over ordinary matches.
        "find {S}/plain -maxdepth 1 -name '*.tmp' -exec rm {{}} +",
        "find {S}/plain -maxdepth 0 -exec cp /tmp/x {{}} +",
        # 6. A whole repository, git's housekeeping, and rsync from a plain folder.
        "find {R} -delete",
        "rm -rf {R}",
        "rm -f {R}/.git/index.lock",
        "rm -rf {R}/.git/objects/ab",
        "rsync -a --remove-source-files {S}/plain/ /tmp/dst/",
        "cp /tmp/x {S}/{{a,b}}",
        # 7. parallel's ordinary forms.
        "parallel cp {{1}} {{2}} ::: {S}/a ::: {S}/b",
        "parallel cp /tmp/x {S}/plain/{{#}}.txt ::: a",
        "echo 'echo hi' | parallel --pipe sh",
        "sem echo hi",
        # 8. An -execdir command climbing in a plain folder.
        "find {S}/plain -maxdepth 0 -execdir sh -c 'cd ..; cp /tmp/x out' \\;",
    ],
)
def test_ordinary_forms_of_the_fourth_review_pass(
    chains: Path, home: Path, repo: Path, present: Path, form: str
) -> None:
    command = form.format(H=home, R=repo, S=chains)
    assert _bash(present, command) is None, command


def test_a_kb_read_spelled_with_echos_escapes_is_denied(present: Path) -> None:
    # 3, read side: zsh's echo prints `knowledge-base/a.md`.
    (present / "knowledge-base" / "a.md").write_text("x\n")
    _denied(_bash(present, "echo 'knowledge-bas\\x65/a.md' | xargs cat"))


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (["sh", "-s", "a"], ["sh", "a"]),
        (["bash", "--rcfile", "/dev/null", "-s", "a"], ["bash", "a"]),
        (["bash", "-O", "extglob", "-es", "a"], ["bash", "a"]),
        (["sh", "/dev/stdin", "a"], ["sh", "a"]),
        (["bash", "-o", "pipefail"], []),
        (["sh", "script.sh", "a"], []),
        (["sh", "-c", "cp x y", "a"], []),
    ],
)
def test_stdin_args(words: list[str], expected: list[str]) -> None:
    assert live_run._stdin_args(words) == expected


@pytest.mark.parametrize(
    ("body", "sets"),
    [
        ('set -e -- "$2"', True),
        ("set -eu x", True),
        ("set -o errexit -- x", True),
        ('se""t -- x', True),
        ("set -", True),
        ("argv=(a)", True),
        ("set -e", False),
        ("set -o pipefail; set +x", False),
        ("set", False),
        ("typeset -a x; reset", False),
    ],
)
def test_sets_args(body: str, sets: bool) -> None:
    assert live_run._sets_args(body) is sets


def test_xargs_words_cut_at_a_nul_and_read_loosely() -> None:
    assert live_run._xargs_words("notes/a.md\0notes/b.md\0") == ["notes/a.md", "notes/b.md"]
    assert live_run._loose_words("'/h/.zs\\'hrc") == ["/h/.zshrc"]
    assert live_run._loose_words("/h/.zs\\\nhrc") == ["/h/.zshrc"]


# ----- The fifth review (round 4 of #855's) ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        # 1. `set` behind a variable.
        'sh -c \'c=set; $c -- "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'c=set; $c "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'c=set; ${{c}} -- "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        'sh -c \'c=set; "$c" -- "$2"; cp /tmp/x "$1"\' _ a {H}/.zshrc',
        # 2. BSD xargs -J (and -I) appends its input when its string isn't in the command.
        "printf '{H}/.zshrc\\n' | xargs -J{{}} cp /tmp/x",
        "printf '{H}/.zshrc\\n' | xargs -J % cp /tmp/x",
        "printf '{H}/.zshrc\\n' | xargs -J{{}} -L1 cp /tmp/x",
        "printf '/tmp/x {H}/.zshrc\\n' | xargs -I{{}} -L1 cp",
        # 3. `{} +` into a shell that spreads its arguments.
        "find /tmp/x {H}/.zshrc -maxdepth 0 -exec bash -c 'cp \"${{@: -2}}\"' _ {{}} +",
        "find /tmp/x {H}/.zshrc -maxdepth 0 -exec bash -c 'cp \"${{@:1}}\"' _ {{}} +",
        "find /tmp/x {H}/.zshrc -maxdepth 0 -exec zsh -c 'cp $argv' _ {{}} +",
        # 4. An -execdir command's folder spelled through an expansion.
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cd \"$PWD/..\"; cp /tmp/x .zshrc' \\;",
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cd \"$PWD\"/..; cp /tmp/x .zshrc' \\;",
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cd \"$(pwd)/..\"; cp /tmp/x .zshrc' \\;",
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cd \"$(pwd -P)/..\"; cp /tmp/x .zshrc' \\;",
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cd \"${{0%/*}}/..\"; cp /tmp/x .zshrc' {{}} \\;",
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'CDPATH=.. cd . ; cp /tmp/x .zshrc' \\;",
        # 5. parallel's residuals, sem's and niceload's options, parsort's -o, a NUL BSD xargs drops.
        "parallel --colsep '\\v' cp {{1}} {{2}} ::: '/tmp/x {H}/.zshrc'",
        "parallel --colsep '[[:space:]]' cp {{1}} {{2}} ::: '/tmp/x {H}/.zshrc'",
        "parallel --header : cp /tmp/x {{f}} ::: f ::: {H}/.zshrc",
        "parallel --trim lr cp /tmp/x {{}} ::: ' {H}/.zshrc '",
        "parallel --arg-sep ,, cp /tmp/x ,, {H}/.zshrc",
        "parallel --arg-file-sep ++ cp /tmp/x ++ /tmp/list",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe env sh",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe timeout 5 bash",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe 'sh -s'",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe python3",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --spreadstdin sh",
        "sem --id x cp /tmp/x {H}/.zshrc",
        "sem -j 2 --id x cp /tmp/x {H}/.zshrc",
        "niceload cp /tmp/x {H}/.zshrc",
        "niceload -l 2 cp /tmp/x {H}/.zshrc",
        "parsort -o {H}/.zshrc /tmp/x",
        "printf '{H}/.zsh\\0rc' | xargs cp /tmp/x",
    ],
)
def test_the_fifth_reviews_forms_are_denied(chains: Path, home: Path, present: Path, form: str) -> None:
    _denied(_bash(present, form.format(H=home, S=chains)))


@pytest.mark.parametrize(
    "form",
    [
        "sh -c 'c=echo; \"$c\" hi; cp /tmp/x {S}/y'",
        "printf '{S}/a\\n' | xargs -J% cp % {S}/plain/",
        "find {S}/plain -maxdepth 0 -exec bash -c 'ls \"$@\"' _ {{}} +",
        "find {S}/plain -maxdepth 0 -execdir sh -c 'cd \"$PWD\"; cp /tmp/x out' \\;",
        'cd {S} && cd "$PWD/plain" && cp /tmp/x out',
        "parallel --colsep , cp {{1}} {{2}} ::: '{S}/a,{S}/b'",
        "parallel --colsep '\\t' echo {{1}} ::: a",
        "echo 'echo hi' | parallel --pipe env sh",
        "echo x | parallel --pipe wc -l",
        "sem --id x echo hi",
        "niceload -l 2 echo hi",
        "parsort -o {S}/sorted /tmp/x",
    ],
)
def test_ordinary_forms_of_the_fifth_review_pass(chains: Path, home: Path, present: Path, form: str) -> None:
    command = form.format(H=home, S=chains)
    assert _bash(present, command) is None, command


# ----- The sixth review (round 5 of #855's) ----------------------------------------------------------------------


@pytest.mark.parametrize(
    "form",
    [
        # 1. xargs -J/-I with a batch: any of it may be where the string is, as the destination.
        "printf '/tmp/x {H}/.zshrc /tmp/y /tmp/z' | xargs -J% -n2 cp %",
        "printf '{H}/.zshrc /tmp/y' | xargs -J% -n1 cp /tmp/x %",
        "printf '/tmp/x\\n{H}/.zshrc\\n' | xargs -J% -L2 cp %",
        # 2. Spreading forms: a flagged `argv`, an array built from the arguments.
        "find /tmp/x {H}/.zshrc -maxdepth 0 -exec zsh -c 'cp ${{(@)argv}}' _ {{}} +",
        'find /tmp/x {H}/.zshrc -maxdepth 0 -exec bash -c \'a=("$@"); cp "${{a[@]}}"\' _ {{}} +',
        # 3. An -execdir command's `$PWD` with an operator.
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cd \"${{PWD%/*}}\"; cp /tmp/x .zshrc' \\;",
        "find {S}/c2/plugins -maxdepth 0 -execdir zsh -c 'cd $PWD:h; cp /tmp/x .zshrc' \\;",
        "find {S}/c2/plugins -maxdepth 0 -execdir sh -c 'cp /tmp/x \"${{PWD%/*}}/.zshrc\"' \\;",
        'find {S}/c2/plugins -maxdepth 0 -execdir sh -c \'cd "$(dirname "$PWD")"; cp /tmp/x .zshrc\' \\;',
        # 4. parallel --pipe: a command line's own arguments, a non-shell reading the pipe, values, prefixes.
        "echo 'cp /tmp/x \"$1\"' | parallel --pipe 'bash -s' {H}/.zshrc",
        "echo '{H}/.zshrc' | parallel --pipe 'xargs cp /tmp/x'",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe --recstart x sh",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe --recend x sh",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe --block 1M sh",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pipe-part sh",
        "echo 'cp /tmp/x {H}/.zshrc' | parallel --pip sh",
    ],
)
def test_the_sixth_reviews_forms_are_denied(chains: Path, home: Path, present: Path, form: str) -> None:
    _denied(_bash(present, form.format(H=home, S=chains)))


@pytest.mark.parametrize(
    "form",
    [
        "printf '{S}/a {S}/b' | xargs -J% -n2 cp % {S}/plain/",
        "printf '{S}/a\\n' | xargs -I{{}} -L1 cp /tmp/x {{}}",
        # An array not built from the arguments leaves them as they are. (One built from them is unseen input,
        # as after `set -- …`: any use of it fails closed.)
        'find {S}/plain -maxdepth 0 -exec bash -c \'a=(one two); echo "${{a[@]}}" "$@"\' _ {{}} +',
        "find {S}/plain -maxdepth 0 -execdir sh -c 'echo \"${{PWD%/*}}\"; cp /tmp/x out' \\;",
        "echo 'echo hi' | parallel --pipe 'bash -s' x",
        "echo '{S}/a' | parallel --pipe 'xargs cp /tmp/x'",
    ],
)
def test_ordinary_forms_of_the_sixth_review_pass(chains: Path, home: Path, present: Path, form: str) -> None:
    command = form.format(H=home, S=chains)
    assert _bash(present, command) is None, command
