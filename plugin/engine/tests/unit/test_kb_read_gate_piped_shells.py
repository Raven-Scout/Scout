"""kb-read-gate judges text piped into a shell as that shell runs it: in the folder the command's earlier
statements left it in (``cd knowledge-base/x && printf 'cat n.md' | sh`` reads the note just as ``cd … && cat
n.md`` does), and wherever the shell sits in the pipeline's last member: a subshell, a ``{ …; }`` group, an
``if``/``while``/``for`` body, ``exec sh`` or a function defined earlier all read the pipe as ``| sh`` does.

Synthetic vault only; these tests call the gate directly.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home with a vault at ``~/Vault`` holding a stand-in note at ``knowledge-base/projects/n.md``."""
    h = tmp_path / "home"
    v = h / "Vault"
    for rel in ("knowledge-base/projects/n.md", "knowledge-base/top.md", "docs/a.md", "docs/b.txt"):
        (v / rel).parent.mkdir(parents=True, exist_ok=True)
        (v / rel).write_text("x\n")
    (v / "knowledge-base.md").write_text("# KB\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return h.resolve()


def _run(home: Path, command: str):
    full = {**RUN, "HOME": str(home)}
    return gate.run(stdin=_payload("Bash", {"command": command}, home / "Vault"), env=full)


# `cat n.md >&2` in octal, as printf prints it.
_OCTAL = r"\143\141\164\040\156\056\155\144\040\076\046\062\n"


@pytest.mark.parametrize(
    "command",
    [
        # A: the piped text runs in the folder the earlier statements left the shell in
        "cd knowledge-base/projects && printf 'cat n.md >&2\\n' | sh",
        "cd knowledge-base/projects; printf 'cat n.md >&2\\n' | sh",
        "cd knowledge-base/projects && echo 'cat n.md' | bash",
        f"cd knowledge-base/projects && printf '{_OCTAL}' | sh",
        "cd k*/p* && printf 'cat n.md >&2\\n' | sh",
        f"cd k*/p*; printf '{_OCTAL}' | sh",
        "cd knowledge-base && printf 'cat projects/n.md\\n' | sh",
        "cd knowledge-base/projects && printf 'cat n.md\\n' | sh -s",
        "cd knowledge-base/projects && printf 'cat n.md\\n' > >(sh)",
        "pushd knowledge-base/projects >/dev/null && printf 'cat n.md\\n' | sh",
        # B: a reader segment that holds a shell on the pipe's path is a piped shell
        "printf 'cat k*/p*/n.md >&2\\n' | (true; sh)",
        f"printf '{_OCTAL}' | (cd k*/p*; sh)",
        f"printf '{_OCTAL}' | (cd knowledge-base/projects && sh)",
        "printf 'cat k*/p*/n.md\\n' | { true; sh; }",
        "printf 'cat k*/p*/n.md\\n' | if true; then sh; fi",
        "printf 'cat k*/p*/n.md\\n' | while read l; do sh -c \"$l\"; done",
        "printf 'cat k*/p*/n.md\\n' | while read -r l; do eval \"$l\"; done",
        "printf 'cat k*/p*/n.md\\n' | exec sh",
        "printf 'cat k*/p*/n.md\\n' | (exec bash)",
        "printf 'cat k*/p*/n.md\\n' | for i in 1; do sh; done",
        "printf 'cat k*/p*/n.md\\n' | until false; do sh; break; done",
        "f() { sh; }; printf 'cat k*/p*/n.md\\n' | f",
        "function f { true; bash; }; printf 'cat k*/p*/n.md\\n' | f",
        "g() { sh; }; f() { g; }; printf 'cat k*/p*/n.md\\n' | f",
        "printf 'cat k*/p*/n.md\\n' | (true; (sh))",
        "printf 'cat k*/p*/n.md\\n' | { cd knowledge-base; sh; }",
        "printf 'cat n.md\\n' | (cd knowledge-base/projects; sh)",
        "printf 'cat k*/p*/n.md\\n' > >(true; sh)",
        "printf 'cat k*/p*/n.md\\n' > >({ true; sh; })",
        "printf 'cat k*/p*/n.md\\n' 2> >(sh)",
        "printf 'cat k*/p*/n.md\\n' | tee >(sh)",
        # code run with the segment's stdin: a script, eval's words, a wrapped command, a substitution
        "printf 'cat k*/p*/n.md\\n' | sh -c 'true; sh'",
        "printf 'cat k*/p*/n.md\\n' | bash -c 'sh'",
        "printf 'cat k*/p*/n.md\\n' | eval 'true; sh'",
        "printf 'cat k*/p*/n.md\\n' | timeout 5 sh",
        "printf 'cat k*/p*/n.md\\n' | env sh",
        "printf 'cat k*/p*/n.md\\n' | echo \"$(sh)\"",
        "printf 'cat k*/p*/n.md\\n' | diff <(sh) /dev/null",
        "printf 'import os; os.system(\"cat k*/p*/n.md\")\\n' | (true; python3 -)",
        "cat docs/a.md | (true; sh)",
        # ... and in the folder the shell is in: a function's body, a substitution
        "f() { cat n.md; }; cd knowledge-base/projects && f",
        "cd knowledge-base/projects && x=$(printf 'cat n.md' | sh)",
        "cd knowledge-base/projects && echo \"$(printf 'cat n.md' | sh)\"",
        "cd knowledge-base/projects && printf 'cat n.md\\n' | f() { sh; }",
        # ... from each folder a refused `cd` may have left the shell in
        "cd knowledge-base/projects; cd /nonexistent 2>/dev/null; x=$(printf 'cat n.md' | sh)",
        "cd knowledge-base/projects; cd /nonexistent 2>/dev/null; printf 'cat n.md' | (true; sh)",
        # ... and for the code `sh -c`, `eval` and `emulate` run (round 2 of #1034's review)
        "cd knowledge-base/projects && printf 'cat n.md\\n' | sh -c 'sh'",
        "cd knowledge-base/projects && printf 'cat n.md\\n' | eval sh",
        "cd knowledge-base/projects && printf 'cat n.md\\n' | eval 'true; sh'",
        "cd knowledge-base/projects && printf 'cat n.md\\n' | { true; eval sh; }",
        "cd knowledge-base/projects && printf 'cat n.md\\n' | (true; sh -c 'sh')",
        "cd knowledge-base/projects && printf 'cat n.md\\n' | emulate sh -c sh",
        "printf 'cat n.md\\n' | (cd k*/p* && sh -c sh)",
        "printf 'cat n.md\\n' | (cd k*/p* && eval sh)",
        "cd knowledge-base/projects && printf 'cat n.md\\n' > >(sh -c sh)",
        "cd knowledge-base/projects && eval \"printf 'cat n.md' | sh\"",
        # a line break (a blank or comment line too) after `|`: the next line is the pipe's reader
        "printf 'cat k*/p*/n.md\\n' |\nsh",
        f"cd knowledge-base/projects; printf '{_OCTAL}' |\nsh",
        "printf 'cat k*/p*/n.md\\n' |\n\nsh",
        "printf 'cat k*/p*/n.md\\n' | # then\nsh",
        "printf 'cat k*/p*/n.md\\n' |\nsh -s",
        "printf 'cat k*/p*/n.md\\n' |\n    bash",
        "printf 'cat k*/p*/n.md\\n' |&\nsh",
        "printf 'cat k*/p*/n.md\\n' |\n(true; sh)",
        "cd knowledge-base/projects && printf 'cat n.md\\n' |\nsh",
        "printf 'knowledge-base/top.md\\n' |\nxargs cat",
        # a folder the gate can't place still judges the code from where the shell may be (round 3 of #1034's review)
        'cd "$(pwd)" && eval "printf \'cat knowledge-base/projects/n.md\' | sh"',
        'cd "$SCOUT_TEST_UNSET" && eval "printf \'cat knowledge-base/projects/n.md\' | sh"',
        "cd `pwd` && eval \"printf 'cat knowledge-base/projects/n.md' | sh\"",
        'cd "$(pwd)" && sh -c "printf \'cat knowledge-base/projects/n.md\' | sh"',
        'cd "$(pwd)" && emulate sh -c "printf \'cat knowledge-base/projects/n.md\' | sh"',
        "cd \"$(pwd)\" && printf 'cat knowledge-base/projects/n.md' | sh",
        "cd \"$(pwd)\" && x=$(printf 'cat knowledge-base/projects/n.md' | sh)",
        'cd "$(pwd)" && timeout 5 sh -c "printf \'cat knowledge-base/projects/n.md\' | sh"',
        "cd knowledge-base/projects && cd \"$(pwd)\" && printf 'cat n.md' | sh",
        # ... and nested code keeps $OLDPWD and the pushd stack
        "cd knowledge-base/projects; cd ../../docs; x=$(cd -; cat n.md)",
        "pushd knowledge-base/projects; pushd ../../docs; x=$(popd; cat n.md)",
        "cd knowledge-base/projects; cd ../../docs; eval 'cd -; cat n.md'",
        "pushd knowledge-base/projects; pushd ../../docs; eval 'popd; cat n.md'",
        "f() { cd -; cat n.md; }; cd knowledge-base/projects; cd ../../docs; f",
        "f() { popd; cat n.md; }; pushd knowledge-base/projects; pushd ../../docs; f",
        "cd knowledge-base/projects; cd ../../docs; sh -c 'cd -; cat n.md'",
    ],
)
def test_a_piped_shell_that_reads_the_kb_is_denied(home: Path, command: str) -> None:
    assert _denied(_run(home, command)), command


@pytest.mark.parametrize(
    "command",
    [
        "echo 'ls docs' | sh",
        "git log | head",
        "ls | (cd docs && cat)",
        "printf 'b\\na\\n' | (sort; uniq)",
        "printf 'b\\na\\n' | { sort; uniq; }",
        "cd docs && printf 'cat a.md\\n' | sh",
        "cd docs; printf 'cat a.md\\n' | (true; sh)",
        "printf 'cat docs/a.md\\n' | (true; sh)",
        "printf 'cat docs/a.md\\n' | { true; sh; }",
        "printf 'cat docs/a.md\\n' | if true; then sh; fi",
        "printf 'ls docs\\n' | exec sh",
        "f() { sh; }; printf 'ls docs\\n' | f",
        'ls docs | while read l; do echo "$l"; done',
        'ls docs | while read -r f; do wc -l "docs/$f"; done',
        'ls docs | (while read l; do echo "$l"; done)',
        "printf 'x\\n' | (cd docs && sh -c 'cat a.md')",
        "cd docs && ls | head",
        "echo 'ls docs' | tee >(sh)",
        "echo 'ls docs' > >(sh)",
        "git log > >(head -3)",
        "ls docs > >(sort)",
        "printf 'a\\0' | xargs -0 sh -c 'echo'",
        "cd docs && n=$(wc -l < a.md) && echo $((n + 1))",
        'cd docs && for f in *.md; do echo "$(head -1 "$f")"; done',
        'cd docs && git log | while read l; do echo "$l"; done',
        "f() { cat a.md; }; cd docs && f",
        "cd docs && printf 'ls\\n' | sh",
        "cd docs && eval 'cat a.md'",
        "cd docs && sh -c 'cat a.md'",
        "cd docs && printf 'cat a.md\\n' | sh -c sh",
        "echo 'ls docs' |\nsh",
        "git log |\n  head -3",
        "ls docs &&\n  cat docs/a.md",
        "cd docs &&\ncat a.md",
        "cd \"$(pwd)\" && printf 'cat docs/a.md' | sh",
        'cd "$(git rev-parse --show-toplevel)" && x=$(cat docs/a.md)',
        "cd docs; cd ..; x=$(cd -; cat a.md)",
        "pushd docs; x=$(cat a.md); popd",
    ],
)
def test_a_harmless_pipe_is_allowed(home: Path, command: str) -> None:
    assert _run(home, command) is None, command


def test_nested_substitutions_after_refused_cds_are_walked_once_each(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each body is walked once, from every folder the shell may be in at once, not once per folder per level:
    4 levels of `$(…)` after 3 refused `cd`s each took 14 s (and 5 levels minutes) when every level walked its
    body again from each folder."""
    import time

    from scout.kb import live_run

    cds = "".join(f"cd /nonexistent{i} 2>/dev/null; " for i in range(3))

    def nest(n: int) -> str:
        return "true" if n == 0 else f'{cds}x=$({nest(n - 1)}); echo "$x"'

    walk = live_run._run_escape_walk
    walks = []

    def counted(*args, **kwargs):
        walks.append(1)
        return walk(*args, **kwargs)

    monkeypatch.setattr(live_run, "_run_escape_walk", counted)
    start = time.monotonic()
    assert _run(home, nest(4)) is None
    assert len(walks) <= 10  # one per level and the command's own, not 4 ** 4
    # A backstop only: the walk count is the check. A shared CI runner took 1.1 s for what takes 0.1 s here.
    assert time.monotonic() - start < 5.0
